"""#211 TapTap 或独立版启动器到游戏窗口的交接：用窗口、进程和 UI Automation 替身驱动真实的启动流程。

_start_game_device、src.game_start 和 src.launcher_check 都是真实代码，只替换 Win32、UIA、进程、签名子进程、
时钟与截图。不接触真实桌面，不启动任何程序。
"""
import contextlib
import gc
import importlib.util
import io
import logging
import os
import re
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

from src import child_session_agent as agent, game_start, startup_resize
from src.config import GAME_CLASS, GAME_EXE
from tests.test_startup_resize import FULL_HD, StartHarness, np

MAIN, GAME, TAPTAP, HELPER = 500, 42, 700, 800
QT = 'Qt693QWindowOwnDCIcon'
TITLE = '白银之城'
DEFAULT_WAY = game_start.CN_CUSTOM_WAY  # 用例里两种方式都会明确指定，改默认值只影响 test_default_way
PLAY = '开始游戏'

API = SimpleNamespace(
    UIA_NamePropertyId='CurrentName', UIA_ControlTypePropertyId='CurrentControlType',
    UIA_ClassNamePropertyId='CurrentClassName', UIA_WindowIsModalPropertyId='modal',
    UIA_ButtonControlTypeId=50000, UIA_CustomControlTypeId=50025, UIA_InvokePatternId='invoke', IUIAutomationInvokePattern='pattern',
    TreeScope_Descendants='descendants', TreeScope_Children='children', CUIAutomation8='c', IUIAutomation2='i')


class Element:
    """UIA 元素。on_read 在每次读取名称时触发，用来模拟匹配与调用之间的变化。"""

    def __init__(self, name='', kind=50033, cls='', *children, enabled=True, offscreen=False, modal=False,
                 pid=None, invokable=True):
        self.name, self.CurrentControlType, self.CurrentClassName = name, kind, cls
        self.children, self.parent = list(children), None
        self.CurrentIsEnabled, self.CurrentIsOffscreen, self.modal = enabled, offscreen, modal
        self.pid, self.invokable = pid, invokable
        self.CurrentBoundingRectangle = SimpleNamespace(left=100, top=100, right=300, bottom=150)
        self.invoked, self.on_invoke, self.on_read = 0, None, None
        for child in children:
            child.parent = self

    @property
    def CurrentName(self):
        if self.on_read:
            self.on_read()
        return self.name

    @property
    def CurrentProcessId(self):
        return self.pid or (self.parent.CurrentProcessId if self.parent else 0)

    def walk(self):
        for child in self.children:
            yield child
            yield from child.walk()

    def FindAll(self, scope, condition):
        rows = [e for e in (self.walk() if scope == 'descendants' else self.children) if condition(e)]
        return SimpleNamespace(Length=len(rows), GetElement=rows.__getitem__)

    def FindFirst(self, scope, condition):
        return next((e for e in self.walk() if condition(e)), None)

    on_query = staticmethod(lambda: None)

    def GetCurrentPattern(self, _pattern):
        def query(_interface):
            self.on_query()
            return SimpleNamespace(Invoke=self.invoke)
        return SimpleNamespace(QueryInterface=query) if self.invokable else None

    def invoke(self):
        self.invoked += 1
        if self.on_invoke:
            self.on_invoke()


def own_label(name=PLAY, **options):
    return Element(name, 50000, 'QPushButton', **options)


def child_label(name=PLAY, **options):
    return Element('', 50000, 'GameStatusButton', Element(name, 50020, 'QLabel'), **options)


def custom_button(name=PLAY, **options):
    """TapTap 实机读到的结构（#227）：自定义控件，文字在 QctrlLabel 上。"""
    return Element('', 50025, 'GameStatusButton', Element(name, 50020, 'QctrlLabel'), **options)


class Automation:
    def __init__(self, world):
        self.world = world
        self.RawViewWalker = SimpleNamespace(GetParentElement=lambda e: e.parent)

    def ElementFromHandle(self, hwnd):
        return self.world.windows[hwnd].tree

    def CreatePropertyCondition(self, prop, value):
        return lambda e: getattr(e, prop) == value

    def CompareElements(self, a, b):
        return a is b

    def CreateAndCondition(self, a, b):
        return lambda e: a(e) and b(e)

    def CreateOrCondition(self, a, b):
        return lambda e: a(e) or b(e)

    def CreateTrueCondition(self):
        return lambda e: True


class World:
    """启动器、TapTap 和其他程序的窗口与进程。"""

    def __init__(self, folder):
        self.folder, self.windows, self.processes = folder, {}, {}
        self.front, self.cover = HELPER, None
        self.unsigned, self.signature_checks = set(), []
        self.signature_error = None     # 核验没有完成：超时，或 PowerShell 自身出错时的退出码
        self.game_process = self.game_window = False

    def exe(self, relative):
        path = self.folder / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def add(self, hwnd, relative, tree=None, *, title=TITLE, cls=QT, pid=None, owner=0, front=False, **state):
        pid = pid or hwnd + 1000
        self.processes.setdefault(pid, SimpleNamespace(exe=self.exe(relative), started=5.0))
        if tree is not None:
            tree.pid = pid
        self.windows[hwnd] = SimpleNamespace(
            title=title, cls=cls, pid=pid, owner=owner, tree=tree, visible=True, iconic=False, enabled=True)
        self.windows[hwnd].__dict__.update(state)
        if front:
            self.front = hwnd
        return hwnd

    def process(self, pid):
        if pid not in self.processes or self.processes[pid].exe is None:
            raise sys.modules['psutil'].Error(pid)
        entry = self.processes[pid]
        children = [SimpleNamespace(pid=child) for child, other in self.processes.items()
                    if getattr(other, 'parent', 0) == pid]
        return SimpleNamespace(exe=lambda: str(entry.exe), create_time=lambda: entry.started,
                               ppid=lambda: getattr(entry, 'parent', 0), children=lambda: children)

    def process_iter(self, _fields):
        rows = [SimpleNamespace(info={'name': Path(e.exe).name if e.exe else None}, exe=lambda e=e: str(e.exe))
                for e in self.processes.values()]
        if self.game_process:
            rows.append(SimpleNamespace(info={'name': GAME_EXE}, exe=lambda: 'x'))
        return rows

    def run_signature(self, _command, *, env, **_options):
        path = env['OKSP_LAUNCHER_TO_VERIFY']
        self.signature_checks.append(path)
        if isinstance(self.signature_error, Exception):
            raise self.signature_error
        if self.signature_error:
            return SimpleNamespace(returncode=self.signature_error)
        return SimpleNamespace(returncode=int(Path(path) in self.unsigned))


TAPTAP_EXE = 'TapTap/PC Games/754910/taptap/Launcher.exe'
NATIVE_EXE = 'SilverPalaceLauncherCN/Launcher.exe'
GLOBAL_EXE = 'SilverPalaceLauncherGlobal/Launcher.exe'


def versioned_launcher(entry):
    """模拟独立版启动器将窗口交给版本子目录中的进程。"""
    root = Path(entry).parent
    return f'{root.name}/1.2.8.0/{root.name}.exe'


class LauncherCase(StartHarness):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.enterContext(patch.object(game_start, 'CN_CUSTOM_WAY', 'invoke'))
        self.start_world()

    def start_world(self, timeout=120.0, shortcut=True, resize=None):
        """游戏未运行、TapTap 快捷方式存在。时间由 advance 推进，at() 安排之后的变化。"""
        self.build(FULL_HD, timeout=timeout, resize=resize)
        self.world = world = World(self.folder)
        self.com, self.pressed = [], False
        self.window.exists = False       # 截图须在游戏出现后由 OK 刷新才可用
        self.game_path = 'D:/TapTap/PC Games/754910/taptap/game/' + GAME_EXE
        self.desktop.path = self.game_path

        def refresh(_now):
            """DeviceManager.update_pc_device：找到窗口后连接并保存路径。"""
            if world.game_window:
                self.window.exists = True
                self.manager.config['pc_full_path'] = self.game_path
        self.manager.do_refresh = Mock(side_effect=refresh)

        desktop, windows = self.desktop, world.windows
        gui, process = sys.modules['win32gui'], sys.modules['win32process']
        error = sys.modules['pywintypes'].error

        def window(hwnd):
            if hwnd not in windows:
                raise error(hwnd)
            return windows[hwnd]

        def enum(callback, extra):
            for hwnd in list(windows):
                callback(hwnd, extra)
        gui.__dict__.update(
            EnumWindows=enum, IsWindow=lambda h: h in windows or (h == GAME and world.game_window),
            IsWindowVisible=lambda h: h == GAME and world.game_window or h in windows and windows[h].visible,
            IsIconic=lambda h: desktop.iconic if h == GAME else window(h).iconic,
            IsWindowEnabled=lambda h: window(h).enabled,
            GetAncestor=lambda h, flag: h, GetWindow=lambda h, flag: window(h).owner,
            GetClassName=lambda h: GAME_CLASS if h == GAME else window(h).cls,
            GetWindowText=lambda h: 'SilverPalace' if h == GAME else window(h).title,
            GetForegroundWindow=lambda: world.front,
            WindowFromPoint=lambda point: world.cover or world.front)
        process.GetWindowThreadProcessId = lambda h: (1, desktop.pid if h == GAME else window(h).pid)
        game_process = sys.modules['psutil'].Process
        sys.modules['psutil'].Process = lambda pid: game_process(pid) if pid == desktop.pid else world.process(pid)
        sys.modules['psutil'].process_iter = world.process_iter
        sys.modules['ok.util.win32_window'].find_all_visible_windows = lambda: (
            [(desktop.hwnd, 'SilverPalace', GAME_EXE, desktop.path)] if world.game_window else [])

        client = ModuleType('comtypes.client')
        client.GetModule = lambda path: API
        client.CreateObject = lambda *a, **k: Automation(world)
        comtypes = ModuleType('comtypes')
        comtypes.client, comtypes.COINIT_MULTITHREADED = client, 0
        comtypes.CoInitializeEx = lambda flag: self.com.append('init')
        comtypes.CoUninitialize = lambda: self.com.append('uninit')
        self.enterContext(patch.dict(sys.modules, {'comtypes': comtypes, 'comtypes.client': client}))
        self.enterContext(patch.object(subprocess, 'run', world.run_signature))

        if shortcut:
            (self.folder / '白银之城.url').write_text(
                '[InternetShortcut]\nURL=' + game_start.TAPTAP_URL, encoding='utf-8')
        qt = sys.modules['PySide6.QtCore']
        qt.QStandardPaths.writableLocation.return_value = str(self.folder)
        self.lock = qt.QLockFile.return_value
        self.opened = []
        self.on_open = None
        self.last_input = 0.0            # 玩家最近一次键鼠操作的时间
        sys.modules['win32api'].__dict__.update(
            GetTickCount=lambda: int(self.desktop.now * 1000), GetLastInputInfo=lambda: int(self.last_input * 1000))

        # 共用鼠标点击的替身：按下时触发光标所在的「开始游戏」控件。
        self.cursor, self.mouse = (0, 0), []
        gui.GetCursorPos = lambda: self.cursor
        sys.modules['win32api'].SetCursorPos = lambda point: setattr(self, 'cursor', tuple(point))

        def mouse_event(kind, *_args):
            self.mouse.append(kind)
            if kind == 2:
                self.last_input = self.desktop.now
                self.button.invoke()
        user32 = SimpleNamespace(mouse_event=mouse_event)
        self.enterContext(patch.dict(sys.modules, {'win32con': ModuleType('win32con')}))
        sys.modules['win32con'].GA_ROOT = 2
        self.enterContext(patch.object(agent, 'ctypes', SimpleNamespace(windll=SimpleNamespace(user32=user32))))
        self.enterContext(patch.object(agent, 'time', SimpleNamespace(sleep=self.sleep)))

        def startfile(path, **options):
            self.opened.append(path)
            if self.on_open:
                self.on_open()
        self.enterContext(patch.object(self.windows.os, 'startfile', startfile, create=True))
        self.f10.side_effect = lambda: self.pressed
        return world

    def sleep(self, seconds):
        self.desktop.now += seconds

    def show(self, button, exe=TAPTAP_EXE, *extra, front=True, hwnd=MAIN, **options):
        """打开启动器窗口。点击后 20 秒出现游戏进程，25 秒出现窗口。"""
        def clicked():
            for element in (button, *button.walk()):
                element.name = '启动中' if element.name == PLAY else element.name
            self.clicked_at = self.desktop.now
            self.at(self.desktop.now + 20, lambda: setattr(self.world, 'game_process', True))
            self.at(self.desktop.now + 25, lambda: setattr(self.world, 'game_window', True))
        button.on_invoke = clicked
        self.button = button
        return self.world.add(hwnd, exe, Element('', 50032, 'MainWindow', button, *extra), front=front, **options)

    def start(self):
        """记下这次启动写进 OK 日志的内容。"""
        records = self.logs = []
        handler = logging.Handler()
        handler.emit = lambda record: records.append(record.getMessage())
        logger = logging.getLogger('ok')
        level = logger.level
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            return super().start()
        finally:
            logger.removeHandler(handler)
            logger.setLevel(level)

    def stages(self):
        return [line.split('秒：', 1)[1] for line in self.logs if '秒：' in line]

    def assert_stages(self, *patterns):
        """依次出现，中间可以有其他阶段。"""
        rest = iter(self.stages())
        for pattern in patterns:
            self.assertTrue(any(re.search(pattern, line) for line in rest), (pattern, self.stages()))

    def assert_stop(self, source, stage, called):
        self.assertRegex(self.stages()[-1], f'^停止，来源：{source}；最后阶段：.*{stage}.*；「开始游戏」{called}$')

    def assert_started(self, clicks=1):
        self.assertTrue(self.start(), self.error())
        self.assertEqual(self.button.invoked, clicks)
        self.assertEqual([target.hwnd for target in self.approved], [GAME])

    def assert_no_click(self, pattern, button=None):
        """整个等待期间都没有点击，结束时说明原因。"""
        self.assertFalse(self.start())
        self.assertEqual((button or self.button).invoked, 0)
        self.assertRegex(self.error(), pattern)
        self.assertEqual(self.approved, [])


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class HandoverTest(LauncherCase):
    """卡面第一条：从各种起点走到游戏窗口，不重复拉起。"""

    def test_global_custom_button_needs_unique_enabled_uia_status(self):
        for button in (Element(PLAY, 50020, 'QLabel'),
                       Element('', 50025, 'GameStatusButton', Element(PLAY), enabled=False),
                       Element('', 50025, 'GameStatusButton', Element(PLAY), Element(PLAY))):
            with self.subTest(button=button):
                self.show(button, GLOBAL_EXE, title='白银之城Global')
                play = game_start.LauncherPlay()
                with patch('src.child_session_agent._click_launcher_button') as click:
                    play.poll(lambda: False)
                    click.assert_not_called()
                self.assertIn(play.state, ('disabled', 'no_button'))

    def test_global_cli_uses_uia_rectangle_and_rechecks_after_move(self):
        from src import launcher, child_session_agent as agent
        for changed in (False, True):
            with self.subTest(changed=changed):
                label = Element(PLAY, 50020, 'qctrl_components::QctrlLabel')
                self.show(Element('', 50025, 'GameStatusButton', label), GLOBAL_EXE, title='白银之城Global')
                sys.modules['win32gui'].GetCursorPos = lambda: (200, 125)
                mouse = Mock(GetAsyncKeyState=Mock(return_value=0))
                if changed:
                    mouse.SetCursorPos.side_effect = lambda point: setattr(label, 'name', '更新中')
                user32 = Mock()
                modules = {
                    'win32api': mouse, 'win32con': Mock(GA_ROOT=2),
                    'src.windows': SimpleNamespace(_f10_pressed=lambda: False, focus_game=Mock()),
                    'src.offline': None, 'ok.device.capture_methods.windows_graphics': None,
                }
                with (patch.dict(sys.modules, modules),
                      patch.object(agent, 'ctypes', Mock(windll=Mock(user32=user32))),
                      patch.object(launcher, 'game_running', side_effect=[False, True]),
                      patch.object(launcher, 'launcher_path') as locate,
                      patch.object(launcher.time, 'sleep')):
                    launcher.start_game()
                locate.assert_not_called()
                mouse.SetCursorPos.assert_called_once_with((200, 125))
                self.assertEqual([c.args[0] for c in user32.mouse_event.call_args_list], [] if changed else [2, 4])

    def test_cli_refuses_simultaneous_cn_and_global_launchers(self):
        from src import launcher

        self.show(own_label(), GLOBAL_EXE, title='白银之城Global')
        self.world.add(501, NATIVE_EXE)
        with patch.object(launcher, '_cn_launcher_control') as cn:
            with self.assertRaisesRegex(RuntimeError, '唯一'):
                launcher._launcher_control()
            cn.assert_not_called()

    def test_saved_taptap_client_rejects_global_launcher(self):
        self.manager.config['pc_full_path'] = self.game_path
        self.show(own_label(), GLOBAL_EXE, title='白银之城Global')
        self.assert_no_click('安装目录不符')
        self.assertEqual(self.opened, [])

    def test_other_client_during_global_cold_start_does_not_bind(self):
        self.world.exe(GLOBAL_EXE)
        self.manager.config['pc_full_path'] = str(self.world.exe(
            'SilverPalaceLauncherGlobal/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
        self.on_open = lambda: setattr(self.world, 'game_window', True)
        self.assertFalse(self.start())
        self.assertIn('安装目录不符', self.error())
        self.assertEqual(self.approved, [])

    def test_no_saved_path_taptap_opens_the_launcher_late(self):
        for make in (own_label, child_label, custom_button):
            with self.subTest(make.__name__):
                self.start_world()
                self.on_open = lambda: self.at(self.desktop.now + 12, lambda: self.show(make()))
                self.assert_started()
                self.assertEqual(self.opened, [game_start.TAPTAP_URL])
                self.assertEqual(self.manager.config['pc_full_path'], self.game_path)  # 由 OK 刷新保存

    def test_saved_taptap_path(self):
        saved = self.world.exe('TapTap/PC Games/754910/taptap/game/' + GAME_EXE)
        self.manager.config['pc_full_path'] = str(saved)
        self.on_open = lambda: self.at(self.desktop.now + 3, lambda: self.show(child_label()))
        self.assert_started()
        self.assertEqual(self.opened, [game_start.TAPTAP_URL])

    def test_open_launcher_is_used_without_launching_anything(self):
        for exe in (TAPTAP_EXE, NATIVE_EXE, 'Elsewhere/Launcher.exe', versioned_launcher(NATIVE_EXE)):
            with self.subTest(exe):
                self.start_world(shortcut=False)
                self.show(child_label(), exe)
                self.assert_started()
                self.assertEqual(self.opened, [])

    def test_standalone_path_opens_its_signed_launcher_once(self):
        for entry, exe, title, make in (
                (NATIVE_EXE, NATIVE_EXE, TITLE, own_label),
                (NATIVE_EXE, NATIVE_EXE, TITLE, child_label),
                (NATIVE_EXE, NATIVE_EXE, TITLE, custom_button),
                (GLOBAL_EXE, GLOBAL_EXE, '白银之城Global', child_label),
                (GLOBAL_EXE, versioned_launcher(GLOBAL_EXE), '白银之城Global', child_label),
                (GLOBAL_EXE, versioned_launcher(GLOBAL_EXE), '白银之城Global', custom_button)):
            with self.subTest(exe=exe, label=make.__name__):
                self.start_world()
                launcher = self.world.exe(entry)
                self.game_path = str(self.world.exe(
                    f'{Path(entry).parent.name}/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
                self.manager.config['pc_full_path'] = self.desktop.path = self.game_path
                self.on_open = lambda: self.at(self.desktop.now + 4, lambda: self.show(make(), exe, title=title))
                self.assert_started()
                self.assertEqual(self.opened, [str(launcher)])

    def test_running_game_connects_directly(self):
        self.world.game_process = self.world.game_window = True
        self.show(own_label())
        self.assert_started(clicks=0)
        self.assertEqual((self.opened, self.world.signature_checks), ([], []))
        self.lock.tryLock.assert_not_called()

    def test_game_process_without_window_is_waited_for(self):
        self.world.game_process = True
        self.show(own_label())
        self.at(40, lambda: setattr(self.world, 'game_window', True))
        self.assert_started(clicks=0)
        self.assertEqual((self.opened, self.world.signature_checks), ([], []))
        self.assertTrue(any('游戏进程已启动' in text for text in self.notices()))

    def test_blocked_launcher_is_not_opened_a_second_time(self):
        """启动器已打开但暂不能操作，且进程名不足以判断时，也不再拉起。"""
        for name in ('popup', 'unreadable'):
            with self.subTest(name):
                self.start_world(timeout=20)
                self.show(own_label(), 'Elsewhere/Launcher.exe')
                if name == 'popup':
                    self.world.add(501, 'Elsewhere/Launcher.exe', pid=MAIN + 1000, title='登录')
                else:
                    self.world.processes[MAIN + 1000].exe = None
                self.assertFalse(self.start())
                self.assertEqual((self.opened, self.button.invoked), ([], 0))

    def test_game_process_alone_is_reported_at_the_end(self):
        self.world.game_process = True
        self.assertFalse(self.start())
        self.assertRegex(self.error(), '超时.*游戏进程已启动')

    def test_late_button_is_checked_again(self):
        button = child_label('设备校验中')
        self.show(button)
        self.at(30, lambda: setattr(button.children[0], 'name', PLAY))
        self.assert_started()
        self.assertGreaterEqual(self.clicked_at, 30)

    def test_wrapped_button_counts_once(self):
        inner = own_label()
        self.show(inner)
        root = self.world.windows[MAIN].tree
        wrapper = Element('', 50026, 'GameStatusButton', inner)
        root.children[:] = [wrapper]
        wrapper.parent = root
        self.assert_started()

    def test_nested_controls_of_one_action_count_once(self):
        cases = {
            '自定义控件包着按钮': (lambda inner: Element('', 50025, 'GameStatusButton', inner), own_label, 'inner'),
            '按钮包着自定义控件': (lambda inner: Element(PLAY, 50000, 'QPushButton', inner), custom_button, 'outer'),
            '两层自定义控件': (lambda inner: Element('', 50025, 'GameStatusButton', inner), custom_button, 'outer'),
        }
        for name, (wrap, make, expected) in cases.items():
            with self.subTest(name):
                self.start_world()
                inner = make()
                outer = wrap(inner)
                self.show(inner if expected == 'inner' else outer)
                root = self.world.windows[MAIN].tree
                root.children[:] = [outer]
                outer.parent = root
                self.assert_started()
                self.assertEqual((inner if expected == 'outer' else outer).invoked, 0)

    def test_two_separate_controls_in_one_parent_are_refused(self):
        for make in (own_label, custom_button):
            for wrapper in (50025, 50000):
                with self.subTest(make.__name__, wrapper=wrapper):
                    self.start_world(timeout=20)
                    pair = make(), make()
                    outer = Element('', wrapper, 'GameStatusButton', *pair)
                    self.show(outer)
                    self.assert_no_click('没有读到唯一')
                    self.assertEqual([e.invoked for e in pair], [0, 0])

    def test_second_start_does_not_reopen_or_click_again_soon(self):
        self.show(own_label())
        self.button.on_invoke = None
        self.cancel_at(5)
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.cancelled = False
        self.cancel_at(15)
        self.assertFalse(self.start())
        self.assertEqual((self.button.invoked, self.opened), (1, []))

    def test_second_start_right_after_opening_does_not_open_again(self):
        self.cancel_at(5)
        self.assertFalse(self.start())
        self.cancelled = False
        self.cancel_at(15)
        self.assertFalse(self.start())
        self.assertEqual(self.opened, [game_start.TAPTAP_URL])

    def cancel_at(self, when):
        self.at(when, lambda: setattr(self, 'cancelled', True))

    def test_other_helper_holding_the_lock_stops_this_one(self):
        self.show(own_label())
        self.lock.tryLock.return_value = False
        self.assert_no_click('另一个助手')
        self.assertEqual(self.opened, [])
        self.lock.unlock.assert_not_called()

    def test_handover_needs_two_fresh_frames(self):
        self.show(own_label())
        self.assert_started()
        self.assertEqual([event[0] for event in self.desktop.events], ['frame', 'frame', 'approve'])

    def test_repeated_or_missing_frames_never_hand_over(self):
        for frame in (np.zeros((1080, 1920, 3), np.uint8), None):
            with self.subTest(frame=type(frame).__name__):
                self.start_world()
                self.show(own_label())
                self.desktop.frame = lambda: frame
                self.assertFalse(self.start())
                self.assertEqual((self.approved, self.button.invoked), ([], 1))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class RefusalTest(LauncherCase):
    """身份、前台、遮挡、弹窗和按钮状态有任何一项不符都不点击，并说明原因。"""

    def test_other_labels_are_never_clicked(self):
        for text in ('登录', '更新', '修复', '下载中 35%', '游戏运行中', '开始游戏…', '验证码'):
            for make in (own_label, child_label, custom_button):
                with self.subTest(text, make=make.__name__):
                    self.start_world(timeout=20)
                    self.show(make(text))
                    self.assert_no_click(f'当前显示「{text}」' if make is not own_label else '没有读到唯一')

    def test_conflicting_labels_are_not_ready(self):
        self.start_world(timeout=20)
        button = child_label('更新中')
        button.name = PLAY
        self.show(button)
        self.assert_no_click('当前显示「更新中」')

    def test_label_beside_a_named_button_blocks_it(self):
        for kind in (50000, 50025, 50026):
            with self.subTest(kind):
                self.start_world(timeout=20)
                other = child_label('更新中')
                other.CurrentControlType = kind
                self.show(own_label(), TAPTAP_EXE, other)
                self.assert_no_click('当前显示「更新中」')

    def test_button_state(self):
        cases = {
            '暂时不可用': dict(enabled=False), '被遮挡': dict(offscreen=True),
            '不支持自动点击': dict(invokable=False), '没有读到唯一': dict(pid=9),
        }
        for pattern, options in cases.items():
            for make in (own_label, child_label, custom_button):
                with self.subTest(pattern, make=make.__name__):
                    self.start_world(timeout=20)
                    self.show(make(**options))
                    self.assert_no_click(pattern)

    def test_window_element_of_another_process(self):
        self.start_world(timeout=20)
        self.show(own_label(pid=MAIN + 1000))
        self.world.windows[MAIN].tree.pid = 9
        self.assert_no_click('暂时读不到')

    def test_not_a_button_two_buttons_or_modal(self):
        cases = {
            'text only': (Element(PLAY, 50020, 'QLabel'), (), '没有读到唯一'),
            'plain custom': (Element(PLAY, 50025, 'QWidget', Element(PLAY, 50020)), (), '没有读到唯一'),
            'similar class': (Element(PLAY, 50025, 'GameStatusButton2'), (), '没有读到唯一'),
            'group': (Element('', 50026, 'GameStatusButton', Element(PLAY, 50020)), (), '没有读到唯一'),
            'two': (own_label(), (child_label(),), '没有读到唯一'),
            'two custom': (custom_button(), (custom_button(),), '没有读到唯一'),
            'custom and button': (custom_button(), (own_label(),), '没有读到唯一'),
            'no text': (child_label(''), (), '没有读到唯一'),
            'modal': (own_label(), (Element('登录', 50032, 'Login', modal=True),), '有弹窗'),
        }
        for name, (button, extra, pattern) in cases.items():
            with self.subTest(name):
                self.start_world(timeout=20)
                self.show(button, TAPTAP_EXE, *extra)
                self.assert_no_click(pattern)
                self.assertEqual([e.invoked for e in extra], [0] * len(extra))

    def test_window_state(self):
        def cover():
            self.world.cover = TAPTAP
        cases = {
            '不在前台': lambda: setattr(self.world, 'front', TAPTAP),
            '最小化': lambda: setattr(self.world.windows[MAIN], 'iconic', True),
            '有弹窗': lambda: setattr(self.world.windows[MAIN], 'enabled', False),
            '被遮挡': cover,
        }
        for pattern, change in cases.items():
            with self.subTest(pattern):
                self.start_world(timeout=20)
                self.world.add(TAPTAP, 'TapTap/TapTap.exe', title='TapTap', cls='Chrome_WidgetWin_1')
                self.show(own_label())
                change()
                self.assert_no_click(pattern)

    def test_untrusted_or_unrelated_windows(self):
        cases = {
            '签名': dict(unsigned=True), '没有发现': dict(exe='Other/Notepad.exe'),
            '没有发现.*启动器': dict(cls='Chrome_WidgetWin_1'), '没有发现白银之城': dict(cls='Qt693QWindowPopupSaveBits'),
            '没有发现白银之城官方': dict(visible=False), '无法核对来源': dict(unreadable=True),
        }
        for pattern, options in cases.items():
            with self.subTest(options):
                self.start_world(timeout=20)
                unsigned, unreadable = options.pop('unsigned', 0), options.pop('unreadable', 0)
                self.show(own_label(), options.pop('exe', TAPTAP_EXE), **options)
                entry = self.world.processes[MAIN + 1000]
                if unsigned:
                    self.world.unsigned.add(entry.exe)
                if unreadable:
                    entry.exe = None
                self.assert_no_click(pattern)

    def test_failed_signature_is_checked_once(self):
        self.show(own_label())
        self.world.unsigned.add(self.world.processes[MAIN + 1000].exe)
        self.assert_no_click('签名')
        self.assertEqual(len(self.world.signature_checks), 1)

    UNFINISHED = (subprocess.TimeoutExpired('powershell', 8), OSError('no shell'), 2)

    def test_unfinished_signature_check_is_retried_later(self):
        for error in self.UNFINISHED:
            with self.subTest(repr(error)):
                self.start_world(shortcut=False)
                self.show(own_label(), 'Elsewhere/Launcher.exe')
                self.world.signature_error = error
                self.at(25, lambda: setattr(self.world, 'signature_error', None))
                self.assert_started()
                self.assertGreaterEqual(self.clicked_at, 25)
                self.assertEqual(self.opened, [])

    def test_unfinished_signature_checks_are_bounded_and_never_click(self):
        for error in self.UNFINISHED:
            with self.subTest(repr(error)):
                self.start_world()
                self.show(own_label())
                self.world.signature_error = error
                times = []
                check = self.world.signature_checks
                self.world.signature_checks = SimpleNamespace(
                    append=lambda path: (check.append(path), times.append(self.desktop.now)))
                self.assert_no_click('没能完成启动器的签名核验')
                self.assertNotIn('未通过', self.error())
                self.assertEqual(len(times), 4)
                self.assertTrue(all(b - a >= 10 for a, b in zip(times, times[1:])), times)

    def test_unchecked_second_launcher_blocks_the_verified_one(self):
        self.start_world(timeout=20)
        self.show(own_label())
        self.world.add(501, NATIVE_EXE)
        run = self.world.run_signature

        def partly(command, *, env, **options):
            if 'SilverPalaceLauncherCN' in env['OKSP_LAUNCHER_TO_VERIFY']:
                raise subprocess.TimeoutExpired(command, 8)
            return run(command, env=env, **options)
        with patch.object(subprocess, 'run', partly):
            self.assert_no_click('没能完成')

    def test_unfinished_check_of_the_saved_launcher_opens_nothing(self):
        self.world.exe(NATIVE_EXE)
        saved = self.world.exe('SilverPalaceLauncherCN/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE)
        self.manager.config['pc_full_path'] = str(saved)
        self.world.signature_error = 2
        self.assertFalse(self.start())
        self.assertRegex(self.error(), '没能完成.*签名核验')
        self.assertEqual(self.opened, [])

    def test_another_game_of_the_same_publisher_is_never_clicked(self):
        """签名和进程文件名都相同，只有标题不同。"""
        for exe in ('Other/Launcher.exe', 'Other/SilverPalaceLauncherCN.exe'):
            with self.subTest(exe):
                self.start_world(timeout=20)
                self.show(own_label(), exe, title='别的游戏')
                self.assert_no_click('没有发现')

    def test_another_game_does_not_stop_ours(self):
        for already_open in (True, False):
            with self.subTest(already_open=already_open):
                self.start_world()
                other = own_label()
                self.world.add(501, 'Other/Launcher.exe', Element('', 50032, '', other), title='别的游戏', front=True)
                if already_open:
                    self.show(own_label())
                else:
                    self.on_open = lambda: self.at(self.desktop.now + 5, lambda: self.show(own_label()))
                self.assert_started()
                self.assertEqual(other.invoked, 0)
                self.assertEqual(len(self.opened), 0 if already_open else 1)

    def test_title_may_have_spaces_or_a_suffix(self):
        for title in ('白银之城  ', ' 白银之城 启动器'):
            with self.subTest(title):
                self.start_world()
                self.show(own_label(), title=title)
                self.assert_started()

    def test_replaced_file_is_verified_again(self):
        """同一路径换成未签名的文件后，不沿用原来的核验结果。"""
        self.start_world(timeout=30)
        self.show(child_label('更新中'))
        exe = self.world.processes[MAIN + 1000].exe

        def replace():
            exe.write_bytes(b'other')
            self.world.unsigned.add(exe)
            self.button.children[0].name = PLAY
        self.at(10, replace)
        self.assert_no_click('签名')

    def test_several_launchers_or_extra_windows(self):
        cases = {
            '多个官方启动器': dict(pid=None),
            '有弹窗': dict(pid=MAIN + 1000, title='登录'),
            '有弹窗.*没有操作': dict(pid=MAIN + 1000, title='更新', owner=MAIN),
        }
        for pattern, options in cases.items():
            with self.subTest(pattern):
                self.start_world(timeout=20)
                self.show(own_label())
                other = own_label()
                self.world.add(501, NATIVE_EXE, Element('', 50032, '', other), **options)
                self.assert_no_click(pattern)
                self.assertEqual((other.invoked, self.opened), (0, []))

    def test_owned_popup_alone_is_not_a_main_window(self):
        self.start_world(timeout=20)
        self.show(own_label(), owner=TAPTAP)
        self.assert_no_click('有弹窗')

    def test_helper_windows_do_not_block(self):
        self.show(own_label())
        self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='')
        self.world.add(502, TAPTAP_EXE, pid=MAIN + 1000, visible=False)
        self.world.add(503, 'Other/Launcher.exe', title='别的游戏')
        self.world.unsigned.add(self.folder / 'Other/Launcher.exe')
        self.assert_started()


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class LastMomentTest(LauncherCase):
    """匹配之后、调用之前发生的变化。change 在第 n 次读取按钮文字时执行，覆盖每一个读取时刻。"""

    def interleave(self, change, pattern=None):
        clicks = []
        for moment in range(1, 5):
            self.start_world(timeout=20)
            self.show(own_label())
            reads = []

            def on_read():
                reads.append(1)
                if len(reads) == moment:
                    change()
            self.button.on_read = on_read
            self.assertFalse(self.start())
            self.assertGreaterEqual(len(reads), moment)
            clicks.append(self.button.invoked)
            self.assertEqual(self.approved, [])
            if pattern:
                self.assertRegex(self.error(), pattern)
        self.assertEqual(clicks, [0] * 4)

    def test_f10(self):
        self.interleave(lambda: setattr(self, 'pressed', True))

    def test_short_f10_tap(self):
        def tap():
            watch = self.listener.call_args.kwargs['win32_event_filter']
            for message in (0x100, 0x101):
                watch(message, SimpleNamespace(vkCode=0x79))
        self.interleave(tap)

    def test_cancel(self):
        self.interleave(lambda: setattr(self, 'cancelled', True))

    def test_focus_loss(self):
        self.interleave(lambda: setattr(self.world, 'front', HELPER), '不在前台|被遮挡')

    def test_launcher_closing(self):
        self.interleave(self.close, '没有发现|暂时读不到')

    def close(self):
        self.world.windows.clear()
        self.world.processes.clear()

    def test_window_handed_to_another_process(self):
        def swap():
            other = self.world.exe('Other/Launcher.exe')
            self.world.unsigned.add(other)
            self.world.processes[MAIN + 1000] = SimpleNamespace(exe=other, started=9.0)
        self.interleave(swap, '签名')

    def test_custom_control_changes_class(self):
        """最后一次核对也按同一条规则检查控件类型。"""
        for moment in (1, 2, 3):
            with self.subTest(moment):
                self.start_world(timeout=20)
                self.show(custom_button())
                reads = []

                def on_read():
                    reads.append(1)
                    if len(reads) == moment:
                        self.button.CurrentClassName = 'QWidget'
                self.button.children[0].on_read = on_read
                self.assert_no_click('没有读到唯一')
                self.assertGreaterEqual(len(reads), moment)

    def test_class_changes_just_before_the_last_check(self):
        self.start_world(timeout=20)
        self.show(custom_button())
        real, calls = game_start._cover, []

        def cover(*args):
            calls.append(1)
            result = real(*args)
            if len(calls) == 1:
                self.button.CurrentClassName = 'QWidget'
            return result
        with patch.object(game_start, '_cover', cover):
            self.assert_no_click('没有读到唯一')
        self.assert_stages('停在「调用前复核」：no_button（控件的进程或类型不符）')

    def test_label_changes(self):
        self.interleave(lambda: setattr(self.button, 'name', '更新'), '没有读到唯一|当前显示')

    def test_covered(self):
        self.interleave(lambda: setattr(self.world, 'cover', TAPTAP), '被遮挡')

    def test_modal_opens(self):
        self.interleave(lambda: self.world.windows[MAIN].tree.children.append(Element(modal=True)), '有弹窗')

    def test_popup_window_opens(self):
        self.interleave(lambda: self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='登录'), '有弹窗')

    def test_second_launcher_opens(self):
        self.interleave(lambda: self.world.add(501, NATIVE_EXE), '多个')

    def test_game_starts_by_itself(self):
        self.interleave(lambda: setattr(self.world, 'game_process', True), '游戏进程已启动')

    def test_checks_after_the_last_read(self):
        """最后一次命中测试之后才发生的变化，由调用前最后的检查挡住。"""
        changes = {
            'f10': lambda: setattr(self, 'pressed', True),
            'cancel': lambda: setattr(self, 'cancelled', True),
            'focus': lambda: setattr(self.world, 'front', HELPER),
            'game': lambda: setattr(self.world, 'game_process', True),
        }
        real = game_start._cover
        for name, change in changes.items():
            with self.subTest(name):
                self.start_world(timeout=20)
                self.show(own_label())
                calls = []

                def exposed(*args):
                    result = real(*args)
                    calls.append(1)
                    if len(calls) == 2:
                        change()
                    return result
                with patch.object(game_start, '_cover', exposed):
                    self.assertFalse(self.start())
                self.assertGreaterEqual(len(calls), 2)
                self.assertEqual(self.button.invoked, 0)
                self.assertFalse(any('进入「开始游戏」调用' in line for line in self.stages()), self.stages())

    def test_f10_right_after_opening_taptap(self):
        self.on_open = lambda: (self.show(own_label()), setattr(self, 'pressed', True))
        self.assertFalse(self.start())
        self.assertEqual((self.button.invoked, len(self.opened)), (0, 1))
        self.ctrl.cancel_start.assert_called()

    def test_f10_during_the_first_signature_check_opens_nothing(self):
        self.show(own_label())
        self.world.unsigned.add(self.world.processes[MAIN + 1000].exe)
        self.world.processes[MAIN + 1000].exe = self.world.exe('Elsewhere/Launcher.exe')
        self.world.unsigned.add(self.world.processes[MAIN + 1000].exe)
        run = self.world.run_signature

        def press(command, **options):
            self.pressed = True
            return run(command, **options)
        with patch.object(subprocess, 'run', press):
            self.assertFalse(self.start())
        self.assertEqual(self.opened, [])

    def test_f10_during_a_later_signature_check_reads_nothing(self):
        run = self.world.run_signature

        def press(command, **options):
            self.pressed = True
            return run(command, **options)
        self.on_open = lambda: self.at(self.desktop.now + 5, lambda: self.show(own_label()))
        with patch.object(subprocess, 'run', press):
            self.assertFalse(self.start())
        self.assertEqual((len(self.world.signature_checks), self.com, self.button.invoked), (1, [], 0))

    def test_closing_launcher_during_a_read_recovers(self):
        """读取时出错不会让本次启动放弃，启动器重新出现后继续。"""
        self.show(own_label())
        first = self.button

        def fail():
            raise OSError('element not available')
        first.on_read = fail
        self.at(10, lambda: (self.close(), self.show(own_label(), hwnd=510)))
        self.assert_started()
        self.assertEqual(first.invoked, 0)


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class NoSlowStepBeforeTheCallTest(LauncherCase):
    """最后核对与调用之间不能有慢操作：期间按 F10、取消、失焦等都不得再调用（#227）。"""

    def tap_f10(self):
        watch = self.listener.call_args.kwargs['win32_event_filter']
        for message in (0x100, 0x101):
            watch(message, SimpleNamespace(vkCode=0x79))

    def replace_window(self):
        self.world.processes[9999] = SimpleNamespace(exe=self.world.exe(TAPTAP_EXE), started=9.0)
        self.world.windows[MAIN].pid = 9999

    CHANGES = {
        'F10 短按': tap_f10,
        '取消': lambda self: setattr(self, 'cancelled', True),
        '超时': lambda self: setattr(self.desktop, 'now', self.desktop.now + 500),
        '失焦': lambda self: setattr(self.world, 'front', HELPER),
        '换窗': replace_window,
        '游戏启动': lambda self: setattr(self.world, 'game_process', True),
    }

    def test_change_inside_each_slow_step(self):
        related, write = game_start._visible_windows, game_start.StartLog.write
        for make in (own_label, custom_button):
            for name, change in self.CHANGES.items():
                for place in ('窗口采样', '取得接口', '写日志'):
                    with self.subTest(name, place=place, make=make.__name__):
                        self.start_world(timeout=20)
                        self.show(make())
                        done = []

                        def once():
                            if not done:
                                done.append(1)
                                change(self)

                        def scan():
                            result = related()
                            if place == '窗口采样':
                                once()
                            return result

                        def log(log, text):
                            write(log, text)
                            if place == '写日志' and '进入「开始游戏」调用' in text:
                                once()
                        if place == '取得接口':
                            self.button.on_query = once
                        with patch.object(game_start, '_visible_windows', scan), \
                             patch.object(game_start.StartLog, 'write', log):
                            self.assertFalse(self.start())
                        self.assertEqual((done, self.button.invoked), ([1], 0))
                        self.assertRegex(self.stages()[-1], '「开始游戏」未调用$')
                        self.assertFalse(any('结果不明' in line or '正常返回' in line for line in self.stages()))
                        if place == '写日志':
                            self.assert_stages('进入「开始游戏」调用', '最后核对未通过，没有调用')

    def test_game_or_launcher_starting_during_the_signature_check_opens_nothing(self):
        for name in ('游戏', '启动器', '取消', 'F10 短按'):
            with self.subTest(name):
                self.start_world(timeout=20)
                self.world.exe(NATIVE_EXE)
                self.manager.config['pc_full_path'] = str(self.world.exe(
                    'SilverPalaceLauncherCN/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
                run = self.world.run_signature

                def during(command, **options):
                    if name == '启动器':
                        self.world.processes[77] = SimpleNamespace(exe=self.world.exe(NATIVE_EXE), started=1.0)
                    else:
                        self.CHANGES.get(name, self.CHANGES['游戏启动'])(self)
                    return run(command, **options)
                with patch.object(subprocess, 'run', during):
                    self.assertFalse(self.start())
                self.assertEqual(self.opened, [])

    def test_focus_loss_in_the_scan_allows_a_later_call(self):
        related, done = game_start._visible_windows, []

        def scan():
            if not done:
                done.append(1)
                self.world.front = HELPER
                self.at(self.desktop.now + 5, lambda: setattr(self.world, 'front', MAIN))
            return related()
        self.show(custom_button())
        with patch.object(game_start, '_visible_windows', scan):
            self.assert_started()
        self.assertGreaterEqual(self.clicked_at, 5)

    # 每种变化最后一次核对之后，到触发之前，只允许这些很快的查询。
    QUICK = {'IsIconic', 'IsWindowEnabled', 'GetForegroundWindow', 'GetWindowThreadProcessId', 'GetCursorPos', 'stop'}
    # 鼠标点击时，最后一次读取按钮文字和位置之后，还有共用点击函数的遮挡、按键检查和一次进程查询。
    AFTER_READING = QUICK | {'process_iter', 'WindowFromPoint', 'GetAncestor', 'GetAsyncKeyState'}

    def test_change_at_every_call_before_the_button(self):
        """在每一次 Win32、UIA、进程、日志和停止查询时触发变化。以后新增慢操作也会在这里失败。"""
        calls, armed = [], []

        def probe(name):
            calls.append(name)
            if armed == [len(calls)]:
                armed.clear()
                self.change()

        def traced(name, function):
            def call(*args, **kwargs):
                probe(name)
                return function(*args, **kwargs)
            return call

        def read(element, name):
            if name.startswith('Current') or name in ('FindAll', 'FindFirst', 'GetCurrentPattern'):
                probe(name)
            return object.__getattribute__(element, name)
        flags = SimpleNamespace(stop=False)
        changes = {
            '停止': (lambda: setattr(flags, 'stop', True), lambda: setattr(flags, 'stop', False)),
            '失焦': (lambda: setattr(self.world, 'front', HELPER), lambda: setattr(self.world, 'front', MAIN)),
            '换窗': (self.replace_window, lambda: setattr(self.world.windows[MAIN], 'pid', MAIN + 1000)),
            '游戏启动': (lambda: setattr(self.world, 'game_process', True),
                     lambda: setattr(self.world, 'game_process', False)),
        }
        rect = lambda: object.__getattribute__(self.button, 'CurrentBoundingRectangle')
        reading = {
            '文字': (lambda: setattr(self.button.children[0], 'name', '更新'),
                   lambda: setattr(self.button.children[0], 'name', PLAY)),
            '位置': (lambda: rect().__dict__.update(left=110, right=116), lambda: rect().__dict__.update(left=100, right=106)),
            '光标': (lambda: setattr(self, 'cursor', (5, 5)), lambda: None),
        }
        self.sleep = lambda seconds: probe('sleep')
        for module, names in (('win32gui', ('EnumWindows', 'IsWindowVisible', 'IsIconic', 'IsWindowEnabled',
                                            'GetAncestor', 'GetWindow', 'GetClassName', 'GetWindowText',
                                            'GetForegroundWindow', 'WindowFromPoint', 'GetCursorPos')),
                              ('win32api', ('SetCursorPos', 'GetAsyncKeyState')),
                              ('win32process', ('GetWindowThreadProcessId',)), ('psutil', ('Process', 'process_iter'))):
            for name in names:
                setattr(sys.modules[module], name, traced(name, getattr(sys.modules[module], name)))
        for make, way in ((own_label, 'invoke'), (custom_button, 'invoke'), (custom_button, 'click')):
            self.enterContext(patch.object(game_start, 'CN_CUSTOM_WAY', way))
            self.enterContext(patch.object(agent, 'time', SimpleNamespace(sleep=self.sleep)))
            self.world.windows.clear()
            self.show(make())
            button = self.button
            button.on_invoke = lambda: probe('Invoke')
            button.CurrentBoundingRectangle.right, button.CurrentBoundingRectangle.bottom = 106, 106
            Element.on_query = staticmethod(lambda: probe('QueryInterface'))
            self.addCleanup(setattr, Element, 'on_query', staticmethod(lambda: None))

            def attempt(change=None, at=0):
                """新的一次启动，在第 at 次查询时触发变化；返回启动对象。"""
                calls.clear()
                button.invoked = 0
                if change:
                    self.change = change
                    armed[:] = [at]
                play = game_start.LauncherPlay(log=lambda text, important=False: probe('log'))
                play._signed = signed
                play.poll(stop)
                armed.clear()
                return play

            def stop():
                probe('stop')
                return flags.stop
            signed = {}
            with patch.object(Element, '__getattribute__', read):
                attempt()
                total = calls.index('Invoke')
                self.assertGreater(total, 60)
                self.assertIn('QueryInterface' if way == 'invoke' else 'SetCursorPos', calls)
                for name, (change, undo) in {**changes, **(reading if way == 'click' else {})}.items():
                    quick = self.AFTER_READING if name in ('文字', '位置') else self.QUICK
                    missed = []
                    for at in range(1, total + 1):
                        play = attempt(change, at)
                        place = rect()
                        if button.invoked and name in ('位置', '光标') and self.cursor == (
                                (place.left + place.right) // 2, (place.top + place.bottom) // 2):
                            pass  # 移动鼠标之前就已变化，最后仍点在按钮中心
                        elif button.invoked:
                            missed.append(calls[at - 1:calls.index('Invoke')])
                            self.assertLessEqual(set(missed[-1][1:]), quick, (make.__name__, way, name, at))
                        else:
                            self.assertFalse(play.attempted, (name, at))
                            self.assertNotIn(play.state, ('uncertain', 'invoked'))
                        undo()
                        if not button.invoked:      # 恢复正常后，同一次启动仍可调用一次
                            self.desktop.now += 6
                            play.poll(stop)
                            self.assertEqual(button.invoked, 1, (way, name, at))
                    self.assertEqual(self.mouse.count(2), self.mouse.count(4))
                    if name == '停止':
                        self.assertEqual(missed, [])
                    self.assertLessEqual(len(missed), 40 if name in reading else 8, (way, name, missed))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class ClickTest(LauncherCase):
    """国际服自定义控件，以及 CN_CUSTOM_WAY 为 'click' 时的国服自定义控件，共用同一套核验和鼠标点击。"""

    KINDS = ('国际服', '国服')

    def open(self, kind, button=None, timeout=20, front=True):
        self.start_world(timeout=timeout)
        self.enterContext(patch.object(game_start, 'CN_CUSTOM_WAY', 'click'))
        exe, title = (versioned_launcher(GLOBAL_EXE), '白银之城Global') if kind == '国际服' else (TAPTAP_EXE, TITLE)
        self.show(button or custom_button(), exe, title=title, front=front)

    def refuse(self, pattern, stage):
        self.assertFalse(self.start())
        self.assertEqual((self.mouse, self.button.invoked), ([], 0))
        self.assertRegex(self.error(), pattern)
        self.assert_stop('超时', stage, '未调用')

    def test_way_is_chosen_in_one_place(self):
        for setting in ('invoke', 'click'):
            for exe, title, make, click in (
                    (TAPTAP_EXE, TITLE, own_label, False), (TAPTAP_EXE, TITLE, child_label, False),
                    (TAPTAP_EXE, TITLE, custom_button, setting == 'click'),
                    (GLOBAL_EXE, '白银之城Global', own_label, False), (GLOBAL_EXE, '白银之城Global', custom_button, True)):
                with self.subTest(setting, exe=exe, make=make.__name__):
                    self.start_world()
                    self.enterContext(patch.object(game_start, 'CN_CUSTOM_WAY', setting))
                    self.show(make(), exe, title=title)
                    self.assert_started()
                    self.assertEqual(self.mouse, [2, 4] if click else [])
                    self.assert_stages('进入「开始游戏」鼠标点击（控件类型 50025' if click else '进入「开始游戏」调用（',
                                       '点击已发出（用时' if click else '调用已正常返回（用时')

    def test_default_way(self):
        self.assertEqual(DEFAULT_WAY, 'invoke')

    def test_refused_before_moving_the_mouse(self):
        cases = {
            '禁用': (lambda: custom_button(enabled=False), None, '暂时不可用', '「可用」：disabled'),
            '两处文字': (lambda: Element('', 50025, 'GameStatusButton', Element(PLAY, 50020), Element(PLAY, 50020)),
                     None, '没有读到唯一', '「点击位置」：no_button（「开始游戏」控件或文字不唯一）'),
            '两层控件': (lambda: Element('', 50025, 'GameStatusButton', custom_button()),
                     None, '没有读到唯一', '「点击位置」：no_button（「开始游戏」控件或文字不唯一）'),
            '文字不直属': (lambda: Element('', 50025, 'GameStatusButton', Element('', 50033, 'x', Element(PLAY, 50020))),
                      None, '没有读到唯一', '「点击位置」：no_button（按钮直属文字不是「开始游戏」）'),
            '其他文字': (lambda: custom_button('更新'), None, '当前显示「更新」', '「按钮文字」：label'),
            '后台': (custom_button, lambda: setattr(self.world, 'front', TAPTAP), '不在前台', '「前台」：background'),
            '遮挡': (custom_button, lambda: setattr(self.world, 'cover', TAPTAP), '被遮挡', '「可见且未被遮挡」：covered'),
            '弹窗': (custom_button, lambda: self.world.windows[MAIN].tree.children.append(Element(modal=True)),
                   '有弹窗', '「弹窗」：popup'),
        }
        for kind in self.KINDS:
            for name, (make, change, message, stage) in cases.items():
                with self.subTest(kind, name=name):
                    self.open(kind, make())
                    self.world.add(TAPTAP, 'TapTap/TapTap.exe', title='x', cls='x')
                    if change:
                        change()
                    self.refuse(message, stage)
                    self.assertEqual(self.cursor, (0, 0))

    def test_change_after_moving_the_mouse(self):
        """鼠标已移到按钮上，按下之前发生变化：不按下，写明原因，恢复后仍可点击一次。"""
        label = lambda: self.button.children[0]
        rect = lambda: self.button.CurrentBoundingRectangle
        keys = lambda vk: 0x8000 if self.key == vk else 0
        cases = {
            '文字变化': (lambda: setattr(label(), 'name', '更新'), lambda: setattr(label(), 'name', PLAY), '：label'),
            '位置变化': (lambda: rect().__dict__.update(left=140), lambda: rect().__dict__.update(left=100), '按钮位置有变化'),
            '鼠标移开': (lambda: setattr(self, 'cursor', (5, 5)), lambda: None, '鼠标没有停在按钮上'),
            '手动按键': (lambda: setattr(self, 'key', 0x41), lambda: setattr(self, 'key', 0), '点击前有手动按键'),
            '失焦': (lambda: setattr(self.world, 'front', HELPER), lambda: setattr(self.world, 'front', MAIN),
                   'covered|background|点击前启动器不在前台'),
            '遮挡': (lambda: setattr(self.world, 'cover', HELPER), lambda: setattr(self.world, 'cover', None), 'covered'),
            '新窗口': (lambda: self.world.add(501, NATIVE_EXE), lambda: self.world.windows.pop(501), '：changed'),
            '游戏启动': (lambda: setattr(self.world, 'game_process', True), lambda: setattr(self.world, 'game_process', False),
                     '已出现游戏进程'),
        }
        for kind in self.KINDS:
            for name, (change, undo, stage) in cases.items():
                with self.subTest(kind, name=name):
                    self.open(kind, timeout=60)
                    self.key = 0
                    sys.modules['win32api'].GetAsyncKeyState = keys
                    move, moves = sys.modules['win32api'].SetCursorPos, []

                    def moved(point):
                        move(point)
                        moves.append(self.desktop.now)
                        if len(moves) == 1:
                            change()
                            self.at(self.desktop.now + 3, undo)
                    sys.modules['win32api'].SetCursorPos = moved
                    self.assert_started()
                    self.assertEqual(self.mouse, [2, 4])
                    self.assertGreaterEqual(moves[1] - moves[0], 3)
                    self.assert_stages('进入「开始游戏」鼠标点击', '最后核对未通过，没有点击', stage, '点击已发出')

    def test_blocked_click_does_not_fight_for_the_mouse(self):
        self.open('国际服', timeout=60)
        moves = []
        sys.modules['win32api'].SetCursorPos = lambda point: moves.append(self.desktop.now)
        self.refuse('没能点击「开始游戏」', '鼠标没有停在按钮上')
        self.assertLessEqual(len(moves), 13)
        self.assertTrue(all(b - a >= 5 for a, b in zip(moves, moves[1:])))

    def test_pressed_once_and_always_released(self):
        def fail():
            raise OSError(5, 'denied')

        def fail_like_a_refusal():
            raise RuntimeError('launcher window is not in front')
        for kind in self.KINDS:
            for name, outcome, stage in (('出错', fail, '点击报错，结果不明，不再点击'),
                                         ('按下后的同类报错', fail_like_a_refusal, '点击报错，结果不明，不再点击'), ('没有反应', None, '点击已发出，按钮文字未变化')):
                with self.subTest(kind, name=name):
                    self.open(kind, timeout=90)
                    self.button.on_invoke = outcome
                    self.assertFalse(self.start())
                    self.assertEqual((self.button.invoked, self.mouse), (1, [2, 4]))
                    self.assert_stages('进入「开始游戏」鼠标点击', stage)
                    self.assertRegex(self.stages()[-1], '「开始游戏」已点击$')

    def test_f10_while_the_button_is_down_still_releases(self):
        self.open('国际服')
        self.sleep_calls = 0
        sleep = agent.time.sleep

        def hold(seconds):
            sleep(seconds)
            if self.mouse == [2]:
                self.pressed = True
        self.enterContext(patch.object(agent, 'time', SimpleNamespace(sleep=hold)))
        self.assertFalse(self.start())
        self.assertEqual(self.mouse, [2, 4])
        self.assert_stop('F10', '', '已点击')

    def test_evidence_after_the_click(self):
        self.open('国服', timeout=90)
        label = self.button.children[0]
        self.button.on_invoke = None
        self.assertFalse(self.start())
        self.assertRegex(self.stages()[-1], '最后阶段：点击已发出，按钮文字未变化，没有游戏进程（按钮显示「开始游戏」，前台是启动器，'
                                            r'距上次键鼠操作 [6-9]\d 秒）；「开始游戏」已点击$')
        self.open('国服', timeout=90)
        label = self.button.children[0]
        self.button.on_invoke = lambda: (setattr(label, 'name', '启动中'),
                                         self.at(self.desktop.now + 6, lambda: setattr(label, 'name', PLAY)))
        self.assertFalse(self.start())
        self.assert_stop('超时', '点击后有过变化（按钮显示「启动中」），现在又恢复', '已点击')

    def test_launchers_of_both_regions_or_another_install_stop(self):
        for kind in self.KINDS:
            with self.subTest(kind, case='两个启动器'):
                self.open(kind)
                other = (NATIVE_EXE, TITLE) if kind == '国际服' else (GLOBAL_EXE, '白银之城Global')
                self.world.add(501, other[0], Element('', 50032, '', custom_button()), title=other[1])
                self.refuse('多个官方启动器', 'several')
        for saved, exe, title in (('SilverPalaceLauncherGlobal', TAPTAP_EXE, TITLE),
                                  ('SilverPalaceLauncherCN', GLOBAL_EXE, '白银之城Global'),
                                  ('SilverPalaceLauncherGlobal', 'SilverPalaceLauncherGlobal/1.2.8.0/SilverPalaceLauncherCN.exe', TITLE),
                                  ('Moved/SilverPalaceLauncherGlobal', GLOBAL_EXE, '白银之城Global')):
            with self.subTest(saved, exe=exe):
                self.open('国际服')
                self.world.windows.clear()
                self.world.processes.clear()
                self.world.exe(f'{saved}/Launcher.exe')
                self.manager.config['pc_full_path'] = str(self.world.exe(
                    f'{saved}/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
                self.show(custom_button(), exe, title=title)
                self.refuse('安装目录不符', 'region')

    def test_command_line_only_uses_the_launcher_it_selected(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                self.open(kind)
                play = game_start.LauncherPlay()
                selected = play.find()
                other = replace(selected, hwnd=999)
                self.assertIsNone(play.poll(lambda: False, expected=other))
                self.assertEqual((play.state, play.attempted, self.mouse), ('region', False, []))
                self.desktop.now += 2
                self.assertEqual(play.poll(lambda: False, expected=selected), 'invoked')
                self.assertEqual(self.mouse, [2, 4])

    def test_international_title_must_match_exactly(self):
        self.open('国际服')
        self.world.windows[MAIN].title = '白银之城Global 更新'
        self.refuse('没有发现', 'missing')

    def test_diagnostic_covers_the_click_without_moving_the_mouse(self):
        from src import launcher_check
        for kind in self.KINDS:
            with self.subTest(kind):
                self.open(kind)
                text = launcher_check.report()
                self.assertIn('  通过：点击位置', text)
                self.assertIn('启动时会用鼠标点击一次「开始游戏」。本次没有触发', text)
                self.assertIn('助手会使用这个窗口：是', text)
                self.assertEqual((self.mouse, self.cursor, self.button.invoked), ([], (0, 0), 0))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class F10AnywhereTest(LauncherCase):
    """在整个启动过程的每一处调用（窗口、进程、界面、日志、提示、截图等）短按 F10：
    之后不得再拉起、点击、调窗或授权，不得交回任务，并且必须取消启动。新增的语句会自动纳入。"""

    ACTIONS = {'startfile', 'Invoke', 'resize', 'approve', 'check_device_error'}  # 原生设备检查可能移动窗口

    def setUp(self):
        self.calls, self.press_at = None, 0
        super().setUp()

    def probe(self, name):
        if self.calls is None:
            return
        frame, lines = sys._getframe(1), []
        while frame and frame.f_code.co_name != 'traced_start':
            if frame.f_globals.get('__name__', '').startswith('src.'):
                lines.append((frame.f_globals['__name__'], frame.f_lineno))
            frame = frame.f_back
        self.calls.append((name, tuple(lines)))
        if len(self.calls) == self.press_at:
            watch = self.listener.call_args.kwargs['win32_event_filter']
            for message in (0x100, 0x101):
                watch(message, SimpleNamespace(vkCode=0x79))

    def advance(self, seconds):
        self.probe('wait')
        super().advance(seconds)

    def sleep(self, seconds):
        self.probe('sleep')
        super().sleep(seconds)

    def trace(self, owner, name, label=None):
        function = getattr(owner, name)
        inner = function.side_effect if isinstance(function, Mock) else function

        def call(*args, **kwargs):
            self.probe(label or name)
            return inner(*args, **kwargs) if inner else DEFAULT
        if isinstance(function, Mock):
            function.side_effect = call
        else:
            setattr(owner, name, call)

    def prepare(self, kind):
        self.calls = None
        self.start_world(timeout=20, resize=FULL_HD if kind == 'resize' else None)
        self.ctrl.window_stable_seconds = .5
        world = self.world
        if kind in ('running', 'resize', 'auto resize'):
            world.game_process = world.game_window = True
            if kind != 'running':
                self.desktop.size = (960, 540)
                self.auto = kind == 'auto resize'
        else:
            exe, title = TAPTAP_EXE, TITLE
            if kind in ('standalone', 'global'):
                exe, title = (NATIVE_EXE, TITLE) if kind == 'standalone' else (GLOBAL_EXE, '白银之城Global')
                world.exe(exe)
                self.game_path = self.desktop.path = str(world.exe(
                    f'{Path(exe).parent.name}/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
                self.manager.config['pc_full_path'] = self.game_path
                exe = exe if kind == 'standalone' else versioned_launcher(exe)

            def opened():
                self.show(custom_button(), exe, title=title)
                rect = self.button.CurrentBoundingRectangle
                rect.right = rect.bottom = 106

                def clicked():
                    self.probe('Invoke')
                    self.at(self.desktop.now + 1, lambda: setattr(world, 'game_process', True))
                    self.at(self.desktop.now + 2, lambda: setattr(world, 'game_window', True))
                self.button.on_invoke = clicked
            self.on_open = opened
        for module, names in {
                'win32gui': ('EnumWindows', 'IsWindow', 'IsWindowVisible', 'IsIconic', 'IsWindowEnabled', 'GetAncestor',
                             'GetWindow', 'GetClassName', 'GetWindowText', 'GetForegroundWindow', 'WindowFromPoint',
                             'GetClientRect', 'GetCursorPos'),
                'win32process': ('GetWindowThreadProcessId',), 'psutil': ('Process', 'process_iter'),
                'win32api': ('GetTickCount', 'GetLastInputInfo', 'SetCursorPos', 'GetAsyncKeyState'),
                'ok.util.win32_window': ('find_all_visible_windows',)}.items():
            for name in names:
                self.trace(sys.modules[module], name)
        for owner, names in ((self.ctrl, ('_cancelled', 'check_device_error')), (self.ctrl.exit_event, ('is_set',)),
                             (self.manager, ('do_refresh',)), (self.lock, ('tryLock', 'unlock')),
                             (self.manager.capture_method, ('connected', 'get_frame')),
                             (self.communicate.notification, ('emit',)),
                             (self.communicate.starting_emulator, ('emit',)),
                             (self.listener.return_value, ('start', 'wait', 'stop'))):
            for name in names:
                self.trace(owner, name)
        for owner, name, label in ((self.desktop, 'resize', 'resize'), (self.live, 'approve_start', 'approve'),
                                   (self.windows.os, 'startfile', 'startfile'), (subprocess, 'run', 'signature')):
            function = getattr(owner, name)

            def call(*args, function=function, label=label, **kwargs):
                if label != 'approve' or args[0] is not None:   # 撤销授权不算
                    self.probe(label)
                return function(*args, **kwargs)
            self.enterContext(patch.object(owner, name, call))
        self.f10.side_effect = lambda: self.probe('f10')

    def traced_start(self, press_at=0):
        write = game_start.StartLog.write

        def log(log, text):
            self.probe('log')
            write(log, text)

        def read(element, name):
            if name.startswith('Current') or name in ('FindAll', 'FindFirst', 'GetCurrentPattern'):
                self.probe(name)
            return object.__getattribute__(element, name)
        self.calls, self.press_at = [], press_at
        with patch.object(game_start.StartLog, 'write', log), patch.object(Element, '__getattribute__', read), \
             patch.object(Element, 'on_query', staticmethod(lambda: self.probe('QueryInterface'))):
            started = self.start()
        calls, self.calls = self.calls, None
        return started, calls

    def sweep(self, kind, *actions):
        self.prepare(kind)
        started, calls = self.traced_start()
        names = [name for name, _ in calls]
        self.assertTrue(started, self.error())
        for name in (*actions, 'approve', 'log', 'stop'):
            self.assertIn(name, names)
        sites = {}
        for index, call in enumerate(calls, 1):     # 每个调用位置取第一次和最后一次
            sites[call] = (sites.get(call, (index,))[0], index)
        first = names.index('wait') + 1             # 监听就绪之前没有锁存，由 _f10_pressed 检查是否按住
        last = names.index('stop') + 1              # 监听停止之后只剩最后一次停止检查
        moments = sorted({index for pair in sites.values() for index in pair if first < index <= last})
        self.assertGreater(len(moments), 40)
        lost = []
        for index in moments:
            self.prepare(kind)
            started, after = self.traced_start(index)
            self.assertEqual(after[:index], calls[:index], '重放须与基准一致')
            problems = [name for name, _ in after[index:] if name in self.ACTIONS]
            problems += [text for text, bad in (
                ('仍交回任务', started), ('没有取消启动', not self.ctrl.cancel_start.called),
                ('授权未撤销', self.live._startup_target), ('尺寸保持未取消', self.window._enforced_size),
                ('停止来源不是 F10', not self.stages()[-1].startswith('停止，来源：F10'))) if bad]
            if self.mouse not in ([], [2, 4]):
                problems.append(f'鼠标没有松开或重复按下 {self.mouse}')
            if problems:
                lost.append((calls[index - 1], problems))
        self.assertEqual(lost, [], f'{len(lost)}/{len(moments)}')
        self.assertLessEqual(set(names[:first - 1]), {'is_set', '_cancelled', 'f10', 'start'})
        self.assertEqual(names[last:], ['is_set', '_cancelled', 'f10'])

    def test_running_game(self):
        self.sweep('running')

    def test_running_game_with_resize(self):
        self.sweep('resize', 'resize')      # --resize
        self.sweep('auto resize', 'resize')

    def test_standalone_launcher(self):
        self.sweep('standalone', 'signature', 'startfile', 'Invoke')

    def test_taptap(self):
        self.sweep('taptap', 'startfile', 'Invoke')
        self.assertEqual(self.mouse, [])

    def test_taptap_with_mouse_click(self):
        self.enterContext(patch.object(game_start, 'CN_CUSTOM_WAY', 'click'))
        self.sweep('taptap', 'startfile', 'SetCursorPos', 'Invoke')

    def test_international_launcher(self):
        self.sweep('global', 'signature', 'startfile', 'SetCursorPos', 'Invoke')

    def test_deadline_during_the_signature_check_opens_nothing(self):
        self.prepare('standalone')
        run = self.world.run_signature

        def slow(command, **options):
            self.desktop.now += 60
            return run(command, **options)
        with patch.object(subprocess, 'run', slow):
            self.assertFalse(self.start())
        self.assertEqual(self.opened, [])
        self.assert_stop('超时', '正在打开启动器', '未调用')

    def test_deadline_while_checking_the_window_does_not_resize(self):
        self.start_world(timeout=20, resize=FULL_HD)
        self.world.game_process = self.world.game_window = True
        self.desktop.size = (960, 540)
        identify, calls = self.live.Window.identify, []

        def slow(hwnd):
            if self.desktop.now > .4 and not calls:
                caller = sys._getframe(2).f_code.co_name
                if caller == 'resize_client':
                    calls.append(1)
                    self.desktop.now += 60
            return identify(hwnd)
        with patch.object(self.live.Window, 'identify', slow):
            self.assertFalse(self.start())
        self.assertEqual((calls, self.desktop.resizes), ([1], []))

    def test_cancel_while_checking_the_window_does_not_resize(self):
        for when in ('核对窗口前', '核对窗口时'):
            with self.subTest(when):
                self.start_world(timeout=20, resize=FULL_HD)
                self.world.game_process = self.world.game_window = True
                self.desktop.size = (960, 540)
                name = 'window_agrees' if when == '核对窗口前' else 'identify'
                owner = self.live.Window if name == 'identify' else startup_resize.StartupResize
                function = getattr(owner, name)

                def cancel(*args):
                    if name != 'identify' or sys._getframe(2).f_code.co_name == 'resize_client':
                        self.cancelled = True
                    return function(*args)
                with patch.object(owner, name, cancel):
                    self.assertFalse(self.start())
                self.assertTrue(self.cancelled)
                self.assertEqual(self.desktop.resizes, [])

    def test_stop_or_deadline_around_the_device_check(self):
        for source in ('F10', '超时'):
            for place in ('取帧', '设备检查'):
                with self.subTest(source, place=place):
                    self.start_world(timeout=20)
                    self.world.game_process = self.world.game_window = True
                    self.window.exists = True

                    def change():
                        if source == 'F10':
                            self.pressed = True
                        else:
                            self.desktop.now += 60
                    checks = self.ctrl.check_device_error
                    if place == '设备检查':
                        checks.side_effect = change
                    confirm = startup_resize.StartupResize.confirm

                    def slow(*args):
                        if place == '取帧':
                            change()
                        return confirm(*args)
                    with patch.object(startup_resize.StartupResize, 'confirm', slow):
                        self.assertFalse(self.start())
                    self.assertEqual(checks.call_count, int(place == '设备检查'))
                    self.assertEqual(self.approved, [])
                    self.assert_stop(source, '', '未调用')
                    self.assertFalse(any('身份有变化' in line or '准备交回' in line for line in self.stages()),
                                     self.stages())

    def test_cancel_during_the_success_message_is_not_lost(self):
        """OK 收到完成通知的同时玩家取消，也不交回任务。"""
        self.world.game_process = self.world.game_window = True
        self.communicate.starting_emulator.emit.side_effect = lambda done, *a: done and setattr(self, 'cancelled', True)
        self.assertFalse(self.start())
        self.assertIsNone(self.live._startup_target)
        self.assert_stop('用户取消', '', '未调用')

    def test_lock_and_listener_are_released_even_if_one_fails(self):
        self.show(custom_button('更新'))
        self.lock.unlock.side_effect = OSError('x')
        with self.assertRaises(OSError):
            self.start()
        self.listener.return_value.stop.assert_called_once_with()


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class OutcomeTest(LauncherCase):
    """总时限、一次调用和各阶段的说明。"""

    def test_unclear_result_is_never_retried(self):
        self.show(own_label())

        def fail():
            raise OSError('no response')
        self.button.on_invoke = fail
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assertRegex(self.error(), '超时.*无法确认结果')
        self.assertEqual(sum('无法确认' in text for text in self.notices()), 1)

    def test_process_query_failing_after_the_click_keeps_waiting(self):
        self.show(own_label())
        listing = sys.modules['psutil'].process_iter

        def broken(_fields):
            if self.button.invoked and self.desktop.now < 10:
                raise sys.modules['psutil'].Error('busy')
            return listing(_fields)
        sys.modules['psutil'].process_iter = broken
        self.assert_started()
        self.assertFalse(any('无法确认' in text for text in self.notices()))

    def test_attempt_is_recorded_before_the_call(self):
        self.show(own_label())
        seen = []
        real = game_start.LauncherPlay.poll

        def poll(play, stop):
            self.button.on_invoke = lambda: seen.append(play.attempted)
            return real(play, stop)
        with patch.object(game_start.LauncherPlay, 'poll', poll):
            self.assertFalse(self.start())
        self.assertEqual(seen, [True])

    def test_clicked_but_no_window_is_bounded(self):
        self.show(own_label())
        self.button.on_invoke = None
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assertRegex(self.error(), '超时.*按钮文字没有变化，也没有出现游戏进程')
        self.assertLess(self.desktop.now, 121)

    def test_game_closing_after_the_click_is_reported(self):
        self.show(own_label())

        def crash():
            self.at(10, lambda: setattr(self.world, 'game_process', True))
            self.at(20, lambda: setattr(self.world, 'game_process', False))
        self.button.on_invoke = crash
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assertRegex(self.error(), '超时.*游戏启动后又关闭了')
        self.assertEqual(sum('又关闭了' in text for text in self.notices()), 1)

    def test_game_window_closing_is_reported(self):
        self.show(own_label())
        self.button.on_invoke = lambda: (
            self.at(10, lambda: setattr(self.world, 'game_window', True)),
            self.at(12, lambda: setattr(self.world, 'game_window', False)))
        self.assertFalse(self.start())
        self.assertEqual((self.button.invoked, self.approved), (1, []))
        self.assertRegex(self.error(), '超时.*游戏窗口出现后又消失')

    def test_late_click_still_gets_time_for_the_game(self):
        button = child_label('设备校验中')
        self.show(button)
        self.at(115, lambda: setattr(button.children[0], 'name', PLAY))
        self.assert_started()

    def test_late_click_extends_the_wait_only_once(self):
        button = child_label('设备校验中')
        self.show(button)
        button.on_invoke = None
        self.at(115, lambda: setattr(button.children[0], 'name', PLAY))
        self.assertFalse(self.start())
        self.assertEqual(button.invoked, 1)
        self.assertLess(self.desktop.now, 180)

    def test_missing_launcher_is_explained_while_waiting_and_at_the_end(self):
        self.assertFalse(self.start())
        hints = [text for text in self.notices() if '没有发现' in text]
        self.assertEqual(len(hints), 1)
        self.assertRegex(self.error(), '超时.*没有发现白银之城官方启动器')
        self.assertLess(self.desktop.now, 121)

    def test_current_label_is_shown_once_after_a_few_seconds(self):
        button = child_label('下载中 1%')
        self.show(button)
        progress = iter(range(2, 1000))
        button.children[0].on_read = lambda: setattr(button.children[0], 'name', f'下载中 {next(progress)}%')
        shown_at = []
        notify = self.communicate.notification.emit
        notify.side_effect = lambda text, *a: '下载中' in text and shown_at.append(self.desktop.now)
        self.assertFalse(self.start())
        self.assertEqual(len(shown_at), 1)
        self.assertTrue(5 <= shown_at[0] < 8, shown_at)

    def test_short_states_are_not_announced(self):
        button = child_label('设备校验中')
        self.show(button)
        self.at(3, lambda: setattr(button.children[0], 'name', PLAY))
        self.assert_started()
        self.assertFalse(any('设备校验中' in text for text in self.notices()))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class StageLogTest(LauncherCase):
    """日志能分清停在哪一步，以及谁停止了启动（#227）。"""

    def test_full_start(self):
        self.on_open = lambda: self.at(self.desktop.now + 5, lambda: self.show(custom_button()))
        self.assert_started()
        self.assert_stages(
            '^开始（助手 v.*，以管理员身份运行：.+）$', '正在打开启动器', '已请求打开启动器', '停在「启动器签名和窗口身份」：missing', '进入「开始游戏」调用（控件类型 50025，类名 GameStatusButton）',
            r'调用已正常返回（用时 \d+\.\d\d 秒）', '启动器有变化，等待游戏进程（按钮显示「启动中」，前台是启动器，距上次键鼠操作', '已出现游戏进程',
            '已出现游戏窗口，等待稳定', '等待 WGC 就绪', '等待连续新帧', '画面已确认，准备交回任务$')
        self.assertFalse(any('停止' in line for line in self.stages()))

    def test_blocked_before_the_call(self):
        """卡面的复测项：每种情况都有自己的停止位置和界面说明。"""
        def front(owner):
            def change():
                exe = {'TapTap': 'TapTap/TapTap.exe', '其他程序': 'x/Notepad.exe'}[owner]
                self.world.add(TAPTAP, exe, title='x', cls='Chrome_WidgetWin_1', front=True)
            return change

        def helper():
            self.world.add(HELPER, 'ok/pythonw.exe', title='x', cls='Qt', pid=os.getpid(), front=True)
        cases = [
            ('后台，前台是 TapTap', {}, front('TapTap'), '「前台」：background（前台是TapTap）', '不在前台'),
            ('后台，前台是助手', {}, helper, '「前台」：background（前台是助手）', '不在前台'),
            ('后台，前台是其他程序', {}, front('其他程序'), '「前台」：background（前台是其他程序）', '不在前台'),
            ('遮挡', {}, lambda: (front('TapTap')(), self.__dict__['world'].__dict__.update(front=MAIN, cover=TAPTAP)),
             '「可见且未被遮挡」：covered（被TapTap挡住）', '被遮挡'),
            ('报告不在屏幕内', dict(offscreen=True), None, '「可见且未被遮挡」：covered（控件报告不在屏幕内）', '被遮挡'),
            ('没有位置', {}, lambda: setattr(self.button.CurrentBoundingRectangle, 'right', 100),
             '「可见且未被遮挡」：covered（按钮没有有效的位置）', '被遮挡'),
            ('模态弹窗', {}, lambda: self.world.windows[MAIN].tree.children.append(Element(modal=True)),
             '「弹窗」：popup（界面内有模态弹窗）', '有弹窗'),
            ('另一个窗口', {}, lambda: self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='登录'),
             '「启动器签名和窗口身份」：popup（启动器还有其他窗口）', '有弹窗'),
            ('主窗口被禁用', {}, lambda: setattr(self.world.windows[MAIN], 'enabled', False),
             '「前台」：popup（主窗口被禁用）', '有弹窗'),
            ('按钮禁用', dict(enabled=False), None, '「可用」：disabled', '暂时不可用'),
            ('无 Invoke', dict(invokable=False), None, '「Invoke 接口」：no_invoke', '不支持自动点击'),
            ('其他文字', dict(name='更新'), None, '「按钮文字」：label（按钮显示「更新」）', '当前显示「更新」'),
        ]
        for name, options, change, stage, message in cases:
            with self.subTest(name):
                self.start_world(timeout=20)
                self.show(custom_button(**options))
                if change:
                    change()
                self.assert_no_click('超时.*' + message)
                self.assertIn('尚未调用，停在' + stage, self.stages())
                self.assert_stop('超时', re.escape(stage), '未调用')

    def test_stage_is_written_on_change_only(self):
        self.show(custom_button('下载中 1%'))
        text, progress = self.button.children[0], iter(range(2, 9999))
        text.on_read = lambda: setattr(text, 'name', f'下载中 {next(progress)}%')
        self.assertFalse(self.start())
        self.assertEqual(sum('下载中' in line and '停在' in line for line in self.stages()[:-1]), 1)
        self.assertLess(len(self.stages()), 6)

    def test_read_error_names_type_and_code_only(self):
        self.show(custom_button())

        def fail():
            raise OSError(5, 'denied', 'D:/secret')
        self.button.children[0].on_read = fail
        self.assert_no_click('暂时读不到')
        self.assert_stages('停在「.*」：unread_ui（.*Error 0x00000005）')
        self.assertNotIn('secret', ''.join(self.logs))

    def test_call_without_any_effect(self):
        """控件报告支持 Invoke，调用也正常返回，但启动器没有反应。只提示，不再调用。"""
        self.show(custom_button())
        self.button.on_invoke = None
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assert_stages('进入「开始游戏」调用', '调用已正常返回', '按钮文字未变化')
        self.assert_stop('超时', '按钮文字未变化', '已调用')
        self.assertRegex(self.error(), '按钮文字没有变化')
        self.assertEqual(sum('按钮文字没有变化' in text for text in self.notices()), 1)

    def after_call(self, change, timeout=30):
        self.start_world(timeout=timeout)
        self.world.signature_error = None
        self.show(custom_button())
        self.button.on_invoke = change
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assertFalse(any('按钮文字未变化' in line for line in self.stages()), self.stages())

    def test_popups_after_the_call_are_not_called_unchanged(self):
        """按钮文字没变，但启动器弹出了登录、更新等窗口：不能当作调用没有效果。"""
        root = lambda: self.world.windows[MAIN]
        cases = {
            '启动器新出现 1 个窗口': lambda: self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='登录', front=True),
            '界面内有模态弹窗': lambda: root().tree.children.append(Element(modal=True)),
            '主窗口被禁用': lambda: setattr(root(), 'enabled', False),
        }
        with self.subTest('主窗口关闭，只剩更新窗口'):
            self.after_call(lambda: (self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='更新', front=True),
                                     self.world.windows.pop(MAIN)))
            self.assert_stages('正常返回', '启动器有弹窗或其他窗口（前台是.*启动器新出现 1 个窗口，原来的窗口已关闭')
        for fact, change in cases.items():
            with self.subTest(fact):
                self.after_call(change)
                self.assert_stages('正常返回', f'启动器有弹窗或其他窗口（按钮显示「开始游戏」，前台是.*{fact}')
                self.assertRegex(self.error(), '出现了弹窗或其他窗口')
                self.assertTrue(any('出现了弹窗' in text for text in self.notices()))

    def test_launcher_state_after_the_call(self):
        def close():
            self.world.windows.clear()
            self.world.processes.clear()

        def rebuild():
            close()
            self.world.add(510, TAPTAP_EXE, Element('', 50032, '', custom_button()), front=True)

        def fail():
            self.button.children[0].on_read = Mock(side_effect=OSError(5, 'D:/secret'))
        cases = [
            (close, '启动器窗口已关闭或隐藏（前台是.*原来的窗口已关闭', '启动器窗口已关闭'),
            (lambda: setattr(self.world.windows[MAIN], 'visible', False), '启动器窗口已关闭或隐藏（.*原来的窗口已隐藏',
             '启动器窗口已关闭'),
            (lambda: (self.world.add(501, 'x/Notepad.exe', title='x', cls='x', visible=False),
                      setattr(self.world.windows[MAIN], 'pid', 1501)), '启动器窗口已关闭或隐藏（.*原来的窗口已关闭',
             '启动器窗口已关闭'),
            (rebuild, '有弹窗或其他窗口（.*新出现 1 个窗口，原来的窗口已关闭', '弹窗或其他窗口'),
            (fail, '读不到启动器界面（.*界面读取出错 .*Error 0x00000005', '读不到启动器界面'),
            (lambda: self.world.windows[MAIN].tree.children.clear(), '没有相关按钮（前台是启动器', '已没有这个按钮'),
            (lambda: setattr(self.button, 'CurrentIsEnabled', False), '启动器有变化.*按钮不可用', '没有出现游戏窗口'),
            (lambda: setattr(self.world.windows[MAIN], 'iconic', True), '启动器有变化.*启动器已最小化', '没有出现游戏窗口'),
            (lambda: setattr(self.button.children[0], 'name', '更新中'), '启动器有变化.*按钮显示「更新中」', '没有出现游戏窗口'),
        ]
        for change, stage, message in cases:
            with self.subTest(stage):
                self.after_call(change)
                self.assert_stages('正常返回', stage)
                self.assertRegex(self.error(), message)
                self.assertNotIn('secret', ''.join(self.logs))

    def test_front_window_is_noted_when_the_label_stays(self):
        self.show(custom_button())
        self.world.add(TAPTAP, 'TapTap/TapTap.exe', title='x', cls='Chrome_WidgetWin_1')
        self.button.on_invoke = lambda: setattr(self.world, 'front', TAPTAP)
        self.assertFalse(self.start())
        self.assert_stages('正常返回', '启动器不在前台（按钮显示「开始游戏」，前台是TapTap')
        self.assertFalse(any('按钮文字未变化' in line for line in self.stages()))

    def test_unchanged_needs_everything_else_normal(self):
        """「按钮文字未变化」是改用鼠标点击的依据，有其他情况时写成别的阶段。"""
        def window(exe, front=False, **options):
            options = {'title': '', 'cls': 'Qt693QWindowToolSaveBits', **options}
            return lambda: self.world.add(501, exe, front=front, **options)

        def front(exe, **options):
            return window(exe, True, title='x', cls='Chrome_WidgetWin_1', **options)
        same = MAIN + 1000
        rect = lambda element: lambda: setattr(
            element(), 'CurrentBoundingRectangle', SimpleNamespace(left=0, top=0, right=0, bottom=0))
        label = lambda: self.button.children[0]

        def cover():
            self.world.add(501, 'x/Notepad.exe', title='x', cls='Notepad')
            self.world.cover = 501
        cases = {
            '前台是 TapTap': (front('TapTap/TapTap.exe'), '启动器不在前台（.*前台是TapTap'),
            '前台是助手': (front('ok/pythonw.exe', pid=os.getpid()), '启动器不在前台（.*前台是助手'),
            '前台是其他程序': (front('x/Notepad.exe'), '启动器不在前台（.*前台是其他程序'),
            '没有前台窗口': (lambda: setattr(self.world, 'front', 0), '启动器不在前台（.*前台是没有窗口'),
            '前台是启动器的弹窗': (front(TAPTAP_EXE, pid=same), '有弹窗或其他窗口（.*前台是启动器的其他窗口'),
            '无标题窗口': (window(TAPTAP_EXE, pid=same), '有弹窗或其他窗口（.*前台是启动器，启动器新出现 1 个窗口'),
            '第二个启动器': (window(NATIVE_EXE, title=TITLE, cls=QT), '有弹窗或其他窗口（.*新出现 1 个窗口'),
            '更新程序': (window('TapTap/PC Games/754910/taptap/tools/Update.exe', title='更新'),
                     '有弹窗或其他窗口（.*新出现 1 个窗口'),
            '按钮被挡住': (cover, '按钮被挡住或不可见（.*被其他程序挡住'),
            '按钮不在屏幕内': (lambda: setattr(self.button, 'CurrentIsOffscreen', True),
                        '按钮被挡住或不可见（.*控件报告不在屏幕内'),
            '按钮没有位置': (rect(lambda: self.button), '按钮被挡住或不可见（.*按钮没有有效的位置'),
            '文字不可见': (rect(label), '按钮被挡住或不可见（.*按钮上的文字不可见'),
        }
        for name, (change, stage) in cases.items():
            with self.subTest(name):
                self.after_call(change)
                self.assert_stages('正常返回', stage)
                self.assert_stop('超时', stage, '已调用')
        with self.subTest('查询恢复后才写未变化'):
            self.start_world(timeout=40)
            self.show(custom_button())
            listing = sys.modules['psutil'].process_iter
            self.button.on_invoke = lambda: setattr(
                sys.modules['psutil'], 'process_iter', Mock(side_effect=sys.modules['psutil'].Error('x')))
            self.at(20, lambda: setattr(sys.modules['psutil'], 'process_iter', listing))
            self.assertFalse(self.start())
            self.assert_stages('读不到启动器界面（进程查询出错 PsError', '按钮文字未变化')

    def test_unrelated_or_older_windows_do_not_hide_it(self):
        """调用前就有的阴影窗口，以及与启动器无关的新窗口，不影响判断。"""
        self.show(custom_button())
        self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='')
        self.world.add(502, TAPTAP_EXE, pid=MAIN + 1000, title='阴影', cls='Qt693QWindowToolSaveBits')
        self.button.on_invoke = lambda: (
            self.world.add(503, 'x/Notepad.exe', title='x', cls='Notepad'),
            self.world.add(504, TAPTAP_EXE, pid=MAIN + 1000, title='', visible=False))
        self.assertFalse(self.start())
        self.assertRegex(self.stages()[-1],
                         r'最后阶段：调用已返回，按钮文字未变化，没有游戏进程（按钮显示「开始游戏」，前台是启动器，距上次键鼠操作 \d+ 秒）；')

    def reaction(self, change, undo, begin=3, end=9):
        """调用后第 begin 秒出现变化，第 end 秒恢复。"""
        self.start_world(timeout=30)
        self.show(custom_button())
        self.button.on_invoke = lambda: (self.at(self.desktop.now + begin, change),
                                         self.at(self.desktop.now + end, undo))

    def test_reaction_that_came_and_went_is_remembered(self):
        """变化恢复后，最后阶段仍写明有过变化：这说明调用有效，不能据此改用鼠标点击。"""
        label = lambda: self.button.children[0]
        main = lambda: self.world.windows[MAIN]
        modal = Element(modal=True)

        def child():
            self.world.processes[88] = SimpleNamespace(exe=self.world.exe('x/Helper.exe'), started=9.0, parent=MAIN + 1000)
        cases = {
            '按钮显示「启动中」': (lambda: setattr(label(), 'name', '启动中'), lambda: setattr(label(), 'name', PLAY)),
            '按钮消失': (lambda: main().tree.children.clear(), lambda: main().tree.children.append(self.button)),
            '出现弹窗或其他窗口': (lambda: self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='登录'),
                          lambda: self.world.windows.pop(501)),
            '出现弹窗或其他窗口 ': (lambda: main().tree.children.append(modal), lambda: main().tree.children.remove(modal)),
            '按钮不可用': (lambda: setattr(self.button, 'CurrentIsEnabled', False),
                      lambda: setattr(self.button, 'CurrentIsEnabled', True)),
            '主窗口被禁用': (lambda: setattr(main(), 'enabled', False), lambda: setattr(main(), 'enabled', True)),
            '启动新程序': (child, lambda: self.world.processes.pop(88)),
            '窗口关闭或隐藏': (lambda: setattr(main(), 'visible', False), lambda: setattr(main(), 'visible', True)),
            '窗口最小化': (lambda: setattr(main(), 'iconic', True), lambda: setattr(main(), 'iconic', False)),
        }
        for name, (change, undo) in cases.items():
            with self.subTest(name):
                self.reaction(change, undo)
                self.assertFalse(self.start())
                self.assertEqual(self.button.invoked, 1)
                self.assertRegex(self.stages()[-1], f'最后阶段：调用后有过变化（{name.strip()}），现在又恢复（按钮显示「开始游戏」，'
                                                    r'前台是启动器，距上次键鼠操作 \d+ 秒）；')
                self.assertRegex(self.error(), '有过变化但又恢复')
                before = self.stages().index(next(line for line in self.stages() if '现在又恢复' in line))
                self.assertFalse(any('按钮文字未变化' in line for line in self.stages()[before:]))

    def test_several_reactions_and_other_final_stages(self):
        label = lambda: self.button.children[0]
        self.reaction(lambda: setattr(label(), 'name', '启动中 10%'), lambda: setattr(label(), 'name', PLAY))
        self.at(5, lambda: setattr(label(), 'name', '启动中 20%'))
        self.at(12, lambda: setattr(self.button, 'CurrentIsEnabled', False))
        self.at(15, lambda: setattr(self.button, 'CurrentIsEnabled', True))
        self.assertFalse(self.start())
        self.assert_stop('超时', '调用后有过变化（按钮显示「启动中 10%」、按钮不可用），现在又恢复', '已调用')
        for name, change, stage in (
                ('后台', lambda: setattr(self.world, 'front', HELPER), '启动器不在前台（.*'),
                ('遮挡', lambda: setattr(self.world, 'cover', HELPER), '按钮被挡住或不可见（.*'),
                ('读不到', lambda: setattr(self.world.processes[MAIN + 1000], 'exe', None), '读不到启动器界面（.*')):
            with self.subTest(name):
                self.reaction(lambda: setattr(label(), 'name', '启动中'), lambda: setattr(label(), 'name', PLAY))
                self.at(15, change)
                self.assertFalse(self.start())
                self.assert_stop('超时', stage + '调用后有过变化：按钮显示「启动中」', '已调用')

    def test_unreadable_moments_are_mentioned_but_are_no_reaction(self):
        label = lambda: self.button.children[0]

        def hide():
            self.saved = self.world.processes[MAIN + 1000].exe
            self.world.processes[MAIN + 1000].exe = None

        def back():
            self.world.processes[MAIN + 1000].exe = self.saved
        with self.subTest('只有读不到'):
            self.reaction(hide, back)
            self.assertFalse(self.start())
            self.assertRegex(self.stages()[-1], r'最后阶段：调用已返回，按钮文字未变化，.*前台是启动器，期间有 \d+ 次读不全，距上次')
        for order in ('先变化后读不到', '先读不到后变化'):
            with self.subTest(order):
                first = order == '先变化后读不到'
                self.reaction(lambda: setattr(label(), 'name', '启动中'), lambda: setattr(label(), 'name', PLAY),
                              *((3, 6) if first else (10, 13)))
                self.at(10 if first else 3, hide)
                self.at(13 if first else 6, back)
                self.assertFalse(self.start())
                self.assertRegex(self.stages()[-1], r'最后阶段：调用后有过变化（按钮显示「启动中」），现在又恢复（.*期间有 \d+ 次读不全')
        with self.subTest('进程查询出错'):
            self.start_world(timeout=30)
            self.show(custom_button())
            listing, failing = sys.modules['psutil'].process_iter, Mock(side_effect=sys.modules['psutil'].Error('x'))
            self.button.on_invoke = lambda: (
                self.at(3, lambda: setattr(sys.modules['psutil'], 'process_iter', failing)),
                self.at(9, lambda: setattr(sys.modules['psutil'], 'process_iter', listing)))
            self.assertFalse(self.start())
            self.assertRegex(self.stages()[-1], r'按钮文字未变化，.*期间有 \d+ 次读不全')

    def test_changing_labels_are_capped(self):
        play = game_start.LauncherPlay()
        for text in '甲乙丙丁戊己庚':
            play._react(f'按钮显示「{text}」')
        self.assertEqual((len(play._reactions), play._reactions[-1]), (6, '等'))

    def test_tooltip_of_the_launcher_is_no_change(self):
        for cls, stage in (('Qt693QWindowToolTipDropShadowSaveBits', '按钮文字未变化'),
                           ('Qt693QWindowPopupDropShadowSaveBits', '有弹窗或其他窗口')):
            with self.subTest(cls):
                self.start_world(timeout=30)
                self.show(custom_button())
                self.button.on_invoke = lambda: self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='', cls=cls)
                self.assertFalse(self.start())
                self.assert_stop('超时', stage, '已调用')

    def test_install_folder_never_covers_a_whole_drive(self):
        for exe, folder in {
            'D:/Launcher.exe': None, 'D:/1.2.8.0/SilverPalaceLauncherCN.exe': 'D:/1.2.8.0',
            'D:/Games/Launcher.exe': 'D:/Games', 'D:/Games/1.2.8.0/SilverPalaceLauncherCN.exe': 'D:/Games',
            '//server/share/Launcher.exe': None,
        }.items():
            with self.subTest(exe):
                self.assertEqual(game_start._install_folder(PureWindowsPath(exe)), folder and PureWindowsPath(folder))
        self.start_world(timeout=30)
        self.show(custom_button())
        self.button.on_invoke = lambda: self.world.add(501, 'x/Notepad.exe', title='x', cls='x')
        with patch.object(game_start, '_install_folder', lambda exe: None):
            self.assertFalse(self.start())
        self.assert_stop('超时', '按钮文字未变化', '已调用')

    def test_other_programs_launcher_windows_do_not_count(self):
        """只有文件名相同，与这个启动器无关。"""
        for name, options in {'别的游戏': dict(title='别的游戏'), '无标题': dict(title=''),
                              '标题相同但签名不符': dict(title=TITLE)}.items():
            with self.subTest(name):
                self.start_world(timeout=30)
                self.show(custom_button())
                self.world.unsigned.add(self.folder / 'Other/Launcher.exe')
                self.button.on_invoke = lambda: self.world.add(501, 'Other/Launcher.exe', **options)
                self.assertFalse(self.start())
                self.assertRegex(self.stages()[-1], '按钮文字未变化，没有游戏进程（按钮显示「开始游戏」，前台是启动器，距上次')
        with self.subTest('网页标题含游戏名'):
            self.start_world(timeout=30)
            self.show(custom_button())
            self.button.on_invoke = lambda: self.world.add(501, 'x/Browser.exe', title='白银之城 攻略', cls='Browser')
            self.assertFalse(self.start())
            self.assertRegex(self.stages()[-1], '按钮文字未变化')
            self.assertFalse(any('Browser' in path for path in self.world.signature_checks))
        with self.subTest('查询时已关闭'):
            self.start_world(timeout=30)
            self.show(custom_button())
            process = sys.modules['psutil'].Process

            def closing(pid):
                if pid == 1501 and self.world.windows[501].visible:
                    self.world.windows[501].visible = False
                    raise sys.modules['psutil'].Error(pid)
                return process(pid)
            sys.modules['psutil'].Process = closing
            self.button.on_invoke = lambda: self.world.add(501, 'x/Notepad.exe', title='x', cls='x')
            self.assertFalse(self.start())
            self.assertFalse(any('读不到' in line for line in self.stages()), self.stages())
        with self.subTest('在前台时写明'):
            self.after_call(lambda: self.world.add(501, 'Other/Launcher.exe', title='别的游戏', front=True))
            self.assert_stop('超时', '启动器不在前台（按钮显示「开始游戏」，前台是其他程序，', '已调用')

    def test_programs_started_by_the_launcher(self):
        def child(window):
            def start():
                self.world.processes[88] = SimpleNamespace(
                    exe=self.world.exe('Elsewhere/Helper.exe'), started=9.0, parent=MAIN + 1000)
                if window:
                    self.world.add(501, 'Elsewhere/Helper.exe', title='x', cls='x', pid=88)
            return start
        with self.subTest('调用前就有的子程序不算'):
            self.start_world(timeout=30)
            self.show(custom_button())
            child(False)()
            self.button.on_invoke = None
            self.assertFalse(self.start())
            self.assertRegex(self.stages()[-1], '按钮文字未变化')
        for window, stage in ((True, '有弹窗或其他窗口（.*新出现 1 个窗口'),
                              (False, '启动器有变化.*启动器启动了 1 个新程序')):
            with self.subTest(window=window):
                self.after_call(child(window))
                self.assert_stop('超时', stage, '已调用')

    def test_unreadable_facts_are_not_treated_as_nothing(self):
        def unreadable_launcher():
            self.world.processes[MAIN + 1000].exe = None

        def unreadable_window():
            self.world.add(501, 'x/Notepad.exe', title='x', cls='x')
            self.world.processes[1501].exe = None

        def same_title():
            self.world.add(501, 'x/Notepad.exe', title=TITLE)
            self.world.processes[1501].exe = None

        def unverified():
            self.world.signature_error = 2
            self.world.add(501, NATIVE_EXE)
        cases = {
            '启动器进程读不到': (unreadable_launcher, '读不到启动器界面（前台是启动器，.*启动器进程读不到或核对不上'),
            '窗口没有标题了': (lambda: setattr(self.world.windows[MAIN], 'title', ''), '读不到启动器界面（.*核对不上'),
            '新窗口读不到来源': (unreadable_window, '有情况读不到，不能判断有没有效果（.*有 1 个新窗口读不到来源'),
            '读不到进程，又出现了它的新窗口': (
                lambda: (self.world.add(501, TAPTAP_EXE, pid=MAIN + 1000, title='', cls='x'), unreadable_launcher()),
                '有弹窗或其他窗口（.*新出现 1 个窗口.*启动器进程读不到'),
            '同名窗口读不到来源': (same_title, '有弹窗或其他窗口（.*新出现 1 个窗口'),
            '第二个启动器签名没核完': (unverified, '有情况读不到，不能判断有没有效果（.*有 1 个新窗口读不到来源'),
        }
        for name, (change, stage) in cases.items():
            with self.subTest(name):
                self.after_call(change)
                self.assert_stop('超时', stage, '已调用')
                self.assertFalse(any('已关闭' in line for line in self.stages()), self.stages())
        with self.subTest('子程序查询出错'):
            with patch.object(game_start, '_children', lambda pid: None):
                self.after_call(None)
            self.assert_stop('超时', '有情况读不到.*启动器的子程序查询出错', '已调用')
        with self.subTest('前台程序读不到'):
            self.after_call(lambda: (unreadable_window(), setattr(self.world, 'front', 501)))
            self.assert_stop('超时', '启动器不在前台（.*前台是读不到来源的程序', '已调用')

    def test_versioned_launcher_updater_beside_the_folder(self):
        self.start_world(timeout=30)
        self.show(custom_button(), 'SilverPalaceLauncherCN/1.2.8.0/SilverPalaceLauncherCN.exe')
        self.button.on_invoke = lambda: self.world.add(
            501, 'SilverPalaceLauncherCN/Updater.exe', title='x', cls='Updater')
        self.assertFalse(self.start())
        self.assert_stages('正常返回', '有弹窗或其他窗口')

    def test_failing_process_query_after_the_call_is_noted(self):
        self.show(custom_button())
        self.button.on_invoke = lambda: setattr(
            sys.modules['psutil'], 'process_iter', Mock(side_effect=sys.modules['psutil'].Error('x')))
        self.assertFalse(self.start())
        self.assert_stages('正常返回', '读不到启动器界面（进程查询出错 PsError')
        self.assertFalse(any('按钮文字未变化' in line for line in self.stages()))

    def test_old_details_do_not_stay(self):
        """之前的拦截原因不会留在之后的阶段里。"""
        self.show(custom_button(), front=False)
        self.at(5, lambda: setattr(self.world, 'front', MAIN))
        self.button.on_invoke = lambda: self.at(5, lambda: setattr(self.world, 'game_process', True))
        self.assertFalse(self.start())
        self.assert_stages('background（前台是', '^已出现游戏进程，等待游戏窗口（距上次键鼠操作')

    def test_other_controls_do_not_count_as_the_button(self):
        """调用之后只看相关按钮，界面上别处同名的文字不算。"""
        self.start_world(timeout=30)
        self.show(custom_button(), TAPTAP_EXE, Element(PLAY, 50020, 'QLabel'), Element(PLAY, 50025, 'QWidget'))
        self.button.on_invoke = lambda: self.world.windows[MAIN].tree.children.remove(self.button)
        self.assertFalse(self.start())
        self.assert_stages('正常返回', '没有相关按钮')

    def test_manual_click_can_be_told_from_a_slow_launcher(self):
        for manual, seconds in ((True, r'[01]'), (False, r'\d\d')):
            with self.subTest(manual=manual):
                self.start_world(timeout=60)
                self.show(custom_button())
                self.button.on_invoke = None

                def react():
                    self.button.children[0].name = '启动中'
                    if manual:
                        self.last_input = self.desktop.now
                self.at(20, react)
                self.assertFalse(self.start())
                self.assert_stages('按钮文字未变化', f'按钮显示「启动中」，前台是启动器，距上次键鼠操作 {seconds} 秒')
        del sys.modules['win32api'].GetLastInputInfo
        self.assertEqual(game_start._idle(), '键鼠操作时间未知')

    def test_log_is_capped(self):
        self.show(custom_button('启动中'))
        text, dots = self.button.children[0], [0]

        def animate():
            dots[0] += 1
            text.name = '启动中' + '.' * (dots[0] % 4)
        text.on_read = animate
        self.assertFalse(self.start())
        self.assertLess(len(self.stages()), 8, self.stages())
        self.assertEqual(sum('按钮当前显示' in text for text in self.notices()), 1)
        self.start_world()
        self.show(custom_button('更新'))
        wait, flips = self.ctrl.exit_event.wait, [0]

        def flap(seconds):
            wait(seconds)
            flips[0] += 1
            self.world.front = MAIN if flips[0] // 4 % 2 else HELPER
        self.ctrl.exit_event.wait = flap
        self.assertFalse(self.start())
        self.assertLess(len(self.stages()), 12)
        self.assertGreater(int(re.search(r'省略重复 (\d+) 行$', self.stages()[-1])[1]), 50)

    def test_log_total_is_capped_but_the_call_is_always_written(self):
        log, lines = game_start.StartLog(), []
        with patch.object(game_start.StartLog, 'write', lambda self, text: lines.append(text)):
            for i in range(200):                     # 第一次出现的阶段都写
                log('阶段' + chr(0x4E00 + i))
            self.assertEqual((len(lines), log.skipped), (200, 0))
            for i in range(30):                      # 总数已满，重复的不再写
                log('阶段' + chr(0x4E00 + i))
            self.assertEqual((len(lines), log.skipped), (200, 30))
            log('调用', True)
            log('之后')
        self.assertEqual(lines[-2:], ['调用', '之后'])

    def test_new_stages_are_written_after_a_long_flapping(self):
        self.show(custom_button('更新'))
        wait, flips = self.ctrl.exit_event.wait, [0]

        def flap(seconds):
            wait(seconds)
            flips[0] += 1
            if self.desktop.now < 75:
                self.world.front = MAIN if flips[0] // 4 % 2 else HELPER
            else:
                self.world.front = MAIN
        self.ctrl.exit_event.wait = flap
        self.at(80, lambda: setattr(self.button.children[0], 'name', '修复中'))
        self.at(100, lambda: setattr(self.world.windows[MAIN], 'enabled', False))
        self.assertFalse(self.start())
        self.assert_stages('按钮显示「修复中」', '主窗口被禁用')
        self.assertRegex(self.stages()[-1], '省略重复')

    def test_skipped_lines_do_not_use_up_the_limit(self):
        log, lines = game_start.StartLog(), []
        with patch.object(game_start.StartLog, 'write', lambda self, text: lines.append(text)):
            log('新阶段')
            for _ in range(100):
                log('甲')
                log('乙')
            log('新阶段')
        self.assertEqual((lines.count('新阶段'), lines.count('甲'), lines.count('乙'), log.skipped), (2, 3, 3, 194))

    def test_last_input_is_read_before_the_clock(self):
        clock = [1000]

        def read():
            clock[0] += 5
            return clock[0]
        sys.modules['win32api'].__dict__.update(GetTickCount=read, GetLastInputInfo=read)
        self.assertEqual(game_start._idle(), '距上次键鼠操作 0 秒')

    def test_resize_timeout_has_its_own_reason(self):
        self.world.game_process = self.world.game_window = self.window.exists = True
        self.desktop.size = (960, 540)
        self.og.ok.args['resize'] = FULL_HD
        self.desktop.frame_size = (960, 540)
        self.assertFalse(self.start())
        self.assert_stop('出错（调窗后未能确认尺寸）', '', '未调用')

    def test_hidden_label_is_not_clicked(self):
        def hidden_rect(label):
            label.CurrentBoundingRectangle = SimpleNamespace(left=0, top=0, right=0, bottom=0)
        for hide in (hidden_rect, lambda label: setattr(label, 'CurrentIsOffscreen', True)):
            self.start_world(timeout=20)
            self.show(custom_button())
            hide(self.button.children[0])
            self.assert_no_click('被遮挡')
            self.assert_stages('停在「文字可见」：covered（按钮上的文字不可见）')

    def test_manual_click_after_a_call_without_effect_continues(self):
        self.show(custom_button())
        self.button.on_invoke = None
        self.at(30, lambda: self.world.__dict__.update(game_process=True, game_window=True))
        self.assert_started()

    def test_launcher_reacts_but_no_process(self):
        self.show(custom_button())
        self.button.on_invoke = lambda: setattr(self.button.children[0], 'name', '启动中')
        self.assertFalse(self.start())
        self.assertRegex(self.error(), '已点击「开始游戏」，但没有出现游戏窗口')
        self.assert_stop('超时', '启动器有变化，等待游戏进程（按钮显示「启动中」', '已调用')

    def test_unclear_call(self):
        self.show(custom_button())

        def fail():
            raise OSError(-2146233083, 'timeout')
        self.button.on_invoke = fail
        self.assertFalse(self.start())
        self.assertEqual(self.button.invoked, 1)
        self.assert_stages('进入「开始游戏」调用', '结果不明，不再调用：.*Error 0x80131505')
        self.assert_stop('超时', '', '已调用')
        self.assertRegex(self.error(), '无法确认结果')

    def test_process_without_window(self):
        self.show(custom_button())
        self.button.on_invoke = lambda: self.at(5, lambda: setattr(self.world, 'game_process', True))
        self.assertFalse(self.start())
        self.assertRegex(self.error(), '超时.*游戏进程已启动，但还没有出现可用的游戏窗口')
        self.assert_stop('超时', '已出现游戏进程，等待游戏窗口', '已调用')

    def test_window_without_picture(self):
        self.show(custom_button())
        self.manager.do_refresh = Mock()        # 截图始终连不上
        self.assertFalse(self.start())
        self.assertRegex(self.error(), '超时.*等待 WGC')
        self.assert_stop('超时', '等待 WGC 就绪', '已调用')
        self.start_world()
        self.show(custom_button())
        self.desktop.frame = lambda: None       # 连上了但没有画面
        self.assertFalse(self.start())
        self.assert_stop('超时', '等待连续新帧', '已调用')

    def test_launcher_window_rebuilt(self):
        self.show(custom_button('设备校验中'))

        def rebuild():
            self.world.windows.clear()
            self.world.processes.clear()
            self.at(self.desktop.now + 3, lambda: self.show(custom_button(), hwnd=510))
        self.at(8, rebuild)
        self.assert_started()
        self.assert_stages('按钮显示「设备校验中」', 'missing', '进入「开始游戏」调用')

    def test_running_game(self):
        self.world.game_process = self.world.game_window = True
        self.show(custom_button())
        self.assert_started(clicks=0)
        self.assertFalse(any('调用' in line for line in self.stages()))

    def test_who_stopped_it(self):
        cases = {
            '超时': lambda: None,
            'F10': lambda: setattr(self, 'pressed', True),
            '用户取消': lambda: setattr(self, 'cancelled', True),
            '程序退出': lambda: setattr(self.ctrl.exit_event, 'is_set', lambda: True),
        }
        for source, stop in cases.items():
            with self.subTest(source):
                self.start_world(timeout=30)
                self.show(custom_button('更新'))
                self.at(10, stop)
                self.assertFalse(self.start())
                self.assert_stop(source, '按钮显示「更新」', '未调用')
                self.assertEqual(sum('停止，来源' in line for line in self.stages()), 1)
        self.start_world(shortcut=False)
        (self.folder / '白银之城.url').unlink()
        self.assertFalse(self.start())
        self.assert_stop('出错（没有可用的 TapTap 桌面快捷方式）', '正在打开启动器', '未调用')

    def test_early_failures_have_their_own_reason(self):
        def native():
            self.world.exe(NATIVE_EXE)
            self.manager.config['pc_full_path'] = str(self.world.exe(
                'SilverPalaceLauncherCN/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))

        def bad_signature():
            native()
            self.world.unsigned.add(self.folder / NATIVE_EXE)

        def unfinished():
            native()
            self.world.signature_error = 2

        def refused():
            def fail():
                raise OSError(1155, 'no application', 'D:/secret')
            self.on_open = fail

        def two_games():
            path = self.game_path
            sys.modules['ok.util.win32_window'].find_all_visible_windows = lambda: [
                (hwnd, 'SilverPalace', GAME_EXE, path) for hwnd in (GAME, GAME)]
        cases = {
            '另一个助手正在启动游戏': lambda: setattr(self.lock.tryLock, 'return_value', False),
            '启动器签名未通过': bad_signature, '没能完成启动器签名核验': unfinished,
            'OSError 0x00000483': refused, '有多个游戏窗口': two_games,
        }
        for why, change in cases.items():
            with self.subTest(why):
                self.start_world()
                change()
                self.assertFalse(self.start())
                self.assertRegex(self.stages()[-1], '^停止，来源：出错（' + why)
                self.assertNotIn('secret', ''.join(self.logs))
        with self.subTest('TapTap 未接受'):
            with self.assertRaises(game_start.StartError) as caught:
                game_start.request_start(self.folder, (), lambda url: False)
            self.assertEqual(caught.exception.why, 'TapTap 未接受启动请求')

    def test_first_stop_source_is_kept(self):
        """取消之后程序又退出，仍记为用户取消。"""
        self.show(custom_button('更新'))

        def native_cancelled():
            if self.cancelled:
                self.ctrl.exit_event.is_set = lambda: True
            return self.cancelled
        self.ctrl._cancelled = native_cancelled
        real = game_start._run_uia

        def cancel(inspect):
            self.cancelled = True
            return real(inspect)
        self.button.children[0].name = PLAY
        with patch.object(game_start, '_run_uia', cancel):
            self.assertFalse(self.start())
        self.assert_stop('用户取消', '', '未调用')
        self.assertEqual(self.button.invoked, 0)

    def test_timeout_itself_asks_ok_to_cancel(self):
        """日志里的 cancel_start requested 由超时处理触发，不能当作玩家取消的证据。"""
        self.show(custom_button('更新'))
        self.assertFalse(self.start())
        self.ctrl.cancel_start.assert_called_once_with()
        self.assertTrue(120 <= self.desktop.now < 121)
        self.assert_stop('超时', '', '未调用')

    def test_no_private_text(self):
        self.show(custom_button(), title='白银之城 - 某玩家')
        self.assert_started()
        text = ''.join(self.logs)
        for private in (str(self.folder), 'taptap://', '某玩家', self.game_path, 'SilverPalace'):
            self.assertNotIn(private, text)


class ReleaseOrderTest(unittest.TestCase):
    """读取失败时，UIA 对象须在 CoUninitialize 之前释放。"""

    def run_uia(self, inspect, init_error=None):
        log = []

        class Pointer:
            def __del__(self):
                log.append('release')

        def init(_flag):
            log.append('init')
            if init_error:
                raise init_error
        client = ModuleType('comtypes.client')
        client.GetModule = lambda path: API
        client.CreateObject = lambda *a, **k: Pointer()
        comtypes = ModuleType('comtypes')
        comtypes.client, comtypes.COINIT_MULTITHREADED = client, 0
        comtypes.CoInitializeEx = init
        comtypes.CoUninitialize = lambda: log.append('uninit')

        def body(automation, api):
            element = Pointer()
            return inspect(element)
        failure = None
        with patch.dict(sys.modules, {'comtypes': comtypes, 'comtypes.client': client}):
            try:
                game_start._run_uia(body)
            except Exception as exc:
                failure = exc
                log.append('raised')
        gc.collect()
        return log, failure

    def test_released_before_uninitialize(self):
        log, failure = self.run_uia(lambda element: None)
        self.assertEqual((log, failure), (['init', 'release', 'release', 'uninit'], None))

        def fail(element):
            raise OSError('D:/secret')
        log, failure = self.run_uia(fail)
        self.assertEqual(log, ['init', 'release', 'release', 'uninit', 'raised'])
        self.assertEqual((type(failure).__name__, str(failure)), ('UiaError', 'OSError'))
        self.assertIsNone(failure.__context__)

    def test_existing_apartment_is_left_alone(self):
        error = OSError('changed mode')
        error.winerror = -2147417850
        log, failure = self.run_uia(lambda element: None, error)
        self.assertEqual((log, failure), (['init', 'release', 'release'], None))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class DiagnosticTest(LauncherCase):
    def report(self):
        from src import launcher_check
        output = io.StringIO()
        with contextlib.redirect_stdout(output), \
             patch.object(launcher_check, 'os', SimpleNamespace(name='test')):
            launcher_check.main(wait=lambda seconds: None)
        text = output.getvalue()
        self.assertNotIn(str(self.folder), text)
        self.assertNotIn('TapTap/', text)
        self.assertEqual(self.opened, [])
        return text

    def test_reports_both_structures_without_clicking(self):
        for make, own, child in ((own_label, '是', '否'), (child_label, '否', '是')):
            with self.subTest(make.__name__):
                self.start_world()
                self.show(make(), TAPTAP_EXE, title='白银之城 - 某玩家')
                text = self.report()
                self.assertIn('助手会使用这个窗口：是', text)
                self.assertIn('签名：通过；进程文件名：Launcher.exe；窗口类：相符', text)
                self.assertIn('前台：是；独立主窗口：是', text)
                self.assertIn('按钮(50000)', text)
                self.assertIn(f'自身名称是「开始游戏」：{own}；子元素文字是「开始游戏」：{child}', text)
                self.assertIn('可用：是；支持调用：是；完整可见且未被遮挡：是', text)
                self.assertNotIn('某玩家', text)
                self.assertEqual(self.button.invoked, 0)

    def test_runs_the_same_checks_as_a_start(self):
        """诊断与启动对同一界面得出同一结论，诊断自己不会触发按钮。"""
        cases = {
            '通过': (custom_button, lambda: None), '禁用': (lambda: custom_button(enabled=False), lambda: None),
            '无 Invoke': (lambda: custom_button(invokable=False), lambda: None),
            '其他文字': (lambda: custom_button('更新'), lambda: None),
            '后台': (custom_button, lambda: setattr(self.world, 'front', TAPTAP)),
            '遮挡': (custom_button, lambda: setattr(self.world, 'cover', TAPTAP)),
            '普通自定义控件': (lambda: Element(PLAY, 50025, 'QWidget'), lambda: None),
        }
        for name, (make, change) in cases.items():
            with self.subTest(name):
                self.start_world(timeout=20)
                self.world.add(TAPTAP, 'TapTap/TapTap.exe', title='x', cls='Chrome_WidgetWin_1')
                self.show(make())
                change()
                text = self.report()
                self.assertEqual(self.button.invoked, 0)
                self.button.on_invoke = None
                self.start()
                if self.button.invoked:
                    self.assertIn('结论：全部通过', text)
                    self.assertIn('  通过：调用前复核', text)
                    self.assertNotIn('停在：', text)
                else:
                    stopped = re.search('停在：(.*?)（', text)[1]
                    self.assertTrue(any(f'停在「{stopped}」' in line for line in self.stages()), (text, self.stages()))
                    self.assertNotIn('全部通过', text)
        self.assertNotIn('停在：调用前复核', text)

    def test_diagnostic_cannot_call_the_button(self):
        from src import launcher_check
        self.assertNotIsInstance(launcher_check.LauncherCheck(), game_start.LauncherPlay)
        self.assertNotIn('Invoke(', Path(launcher_check.__file__).read_text(encoding='utf-8'))
        with self.assertRaises(NotImplementedError):
            game_start.LauncherGate()._act(None, lambda: True, lambda: True)
        queried = []
        self.show(custom_button())
        self.button.GetCurrentPattern = lambda _: SimpleNamespace(
            QueryInterface=lambda _: queried.append(1) or SimpleNamespace())  # 没有 Invoke 方法
        self.assertIn('结论：全部通过', self.report())
        self.assertTrue(queried)

    def test_failing_process_query_is_reported(self):
        self.show(custom_button())
        sys.modules['psutil'].process_iter = Mock(side_effect=sys.modules['psutil'].Error('x'))
        text = self.report()
        self.assertIn('停在：查询游戏进程（PsError）', text)
        self.assertIn('游戏进程在运行：未知', text)

    def test_running_game_is_reported_first(self):
        self.world.game_process = True
        self.show(custom_button())
        self.assertIn('游戏进程已在运行，启动时不会检查', self.report())

    def test_unreadable_interface_lists_control_types_only(self):
        self.show(Element('玩家昵称', 50025, 'QQuickItem'))
        text = self.report()
        self.assertIn('没有与「开始游戏」有关的控件', text)
        self.assertIn('自定义(50025)，类名 QQuickItem × 1', text)
        self.assertNotIn('玩家昵称', text)

    def test_untrusted_window_is_not_inspected(self):
        self.show(own_label(), front=False)
        self.world.unsigned.add(self.world.processes[MAIN + 1000].exe)
        text = self.report()
        self.assertIn('签名：未通过', text)
        self.assertIn('前台：否', text)
        self.assertNotIn('UI Automation', text)

    def test_another_game_is_marked_as_not_ours(self):
        self.show(own_label(), 'Other/Launcher.exe', title='别的游戏')
        text = self.report()
        self.assertIn('助手会使用这个窗口：否', text)
        self.assertIn('标题：其他', text)
        self.assertNotIn('别的游戏', text)

    def test_unfinished_signature_check_is_shown(self):
        self.show(own_label())
        self.world.signature_error = 2
        text = self.report()
        self.assertIn('签名：未完成核验', text)
        self.assertNotIn('UI Automation', text)

    def test_read_error_and_no_window(self):
        self.show(own_label())

        def fail():
            raise OSError(str(self.folder))
        self.button.on_read = fail
        self.assertIn('读取失败：OSError', self.report())
        self.start_world()
        self.assertIn('没有找到启动器窗口', self.report())


HAS_OK = all(importlib.util.find_spec(name) for name in ('ok', 'PySide6'))


@unittest.skipUnless(HAS_OK, '需要 ok-script 与 PySide6')
class SavedPathContractTest(unittest.TestCase):
    def test_ok_writes_the_cancel_line_for_every_caller(self):
        from ok.core.start_controller import StartController
        with self.assertLogs('ok', 'INFO') as logs:
            object.__new__(StartController).cancel_start()
        self.assertIn('cancel_start requested', logs.output[0])

    def test_ok_refresh_saves_the_path_of_the_found_window(self):
        """首次使用后路径由 OK 的 DeviceManager 保存，项目不另写设置。"""
        from ok.device import DeviceManager as module
        manager = object.__new__(module.DeviceManager)
        manager.__dict__.update(
            config={'pc_full_path': '', 'selected_hwnd': 0}, device_dict={},
            windows_capture_config={'exe': [GAME_EXE], 'title': 'SilverPalace', 'hwnd_class': GAME_CLASS})
        path = 'D:/Game/' + GAME_EXE
        with patch.object(module, 'find_hwnd', create=True,
                          return_value=('SilverPalace', GAME, path, 0, 0, 1920, 1080, [])), \
             patch.object(module.DeviceManager, '_report_child_session_window', create=True), \
             patch.object(module.DeviceManager, '_replace_pc_devices', create=True):
            manager.update_pc_device()
        self.assertEqual(manager.config['pc_full_path'], path)


if __name__ == '__main__':
    unittest.main()
