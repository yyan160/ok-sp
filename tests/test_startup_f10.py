"""#227 后续：启动过程中任何时候短按 F10、取消或到时限，都不得再拉起、点击、调窗或交回任务。

F10AnywhereTest 在 _start_game_device 的每一处外部调用（窗口、进程、界面、提示、截图、锁和按键监听）时短按 F10，
以后新增的语句会自动纳入。替身与 test_launcher_start 相同，不接触真实桌面，不启动任何程序。
"""
import subprocess
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import DEFAULT, Mock, patch

from src import child_session_agent as agent, startup_resize
from src.config import GAME_EXE
from tests.test_launcher_start import (GLOBAL_EXE, NATIVE_EXE, PLAY, TAPTAP_EXE, TITLE, Element, LauncherCase,
                                       own_label, versioned_launcher)
from tests.test_startup_resize import FULL_HD, np

SMALL = (960, 540)


class StopCase(LauncherCase):
    resize = None

    def build(self, size, **options):
        return super().build(size, resize=self.resize, **options)

    def small_running_game(self, resize=FULL_HD):
        self.resize = resize
        self.start_world(timeout=20)
        self.world.game_process = self.world.game_window = True
        self.desktop.size = SMALL

    def standalone(self, exe=NATIVE_EXE):
        """已保存独立版路径，由助手打开它的启动器。"""
        self.world.exe(exe)
        self.game_path = self.desktop.path = str(self.world.exe(
            f'{Path(exe).parent.name}/Silver Palace/SilverPalace/Binaries/Win64/' + GAME_EXE))
        self.manager.config['pc_full_path'] = self.game_path


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class F10AnywhereTest(StopCase):
    # 按下 F10 之后不得再发生的动作。原生设备检查可能移动窗口，也算在内。
    ACTIONS = {'startfile', 'Invoke', 'resize', 'approve', 'check_device_error'}
    # 尚未处理：国际服鼠标点击在最后一次停止检查之后，共用点击函数还要核对光标、遮挡和按键，
    # 期间短按 F10 仍会按下。只允许这六处（逐键查询取第一次和最后一次），多一处少一处都会失败。
    # 修好后改为空列表。
    KNOWN_CLICK_GAP = ['GetAncestor', 'GetAsyncKeyState', 'GetAsyncKeyState', 'GetCursorPos', 'GetForegroundWindow',
                       'WindowFromPoint']

    def setUp(self):
        self.calls, self.press_at = None, 0
        super().setUp()

    def probe(self, name):
        if self.calls is None:
            return
        frame, lines = sys._getframe(1), []
        while frame and frame.f_code.co_name != 'traced_start':
            if frame.f_globals.get('__name__', '').startswith('src.'):
                lines.append((frame.f_globals['__name__'], frame.f_code.co_name, frame.f_lineno))
            frame = frame.f_back
        self.calls.append((name, tuple(lines)))
        if len(self.calls) == self.press_at:
            watch = self.listener.call_args.kwargs['win32_event_filter']
            for message in (0x100, 0x101):
                watch(message, SimpleNamespace(vkCode=0x79))

    def advance(self, seconds):
        self.probe('wait')
        super().advance(seconds)

    def trace(self, owner, name):
        function = getattr(owner, name)
        inner = function.side_effect if isinstance(function, Mock) else function

        def call(*args, **kwargs):
            self.probe(name)
            return inner(*args, **kwargs) if inner else DEFAULT
        if isinstance(function, Mock):
            function.side_effect = call
        else:
            setattr(owner, name, call)

    def use_mouse(self):
        """共用鼠标点击的替身，按下时触发「开始游戏」控件。"""
        self.cursor, self.mouse = (0, 0), []
        sys.modules['win32gui'].GetCursorPos = lambda: self.cursor
        sys.modules['win32api'].SetCursorPos = lambda point: setattr(self, 'cursor', tuple(point))

        def mouse_event(kind, *_args):
            self.mouse.append(kind)
            if kind == 2:
                self.button.invoke()

        def sleep(seconds):
            self.probe('sleep')
            self.desktop.now += seconds
        constants = ModuleType('win32con')
        constants.GA_ROOT = 2
        self.enterContext(patch.dict(sys.modules, {'win32con': constants}))
        self.enterContext(patch.object(agent, 'ctypes', SimpleNamespace(
            windll=SimpleNamespace(user32=SimpleNamespace(mouse_event=mouse_event)))))
        self.enterContext(patch.object(agent, 'time', SimpleNamespace(sleep=sleep)))

    def prepare(self, kind):
        self.calls = None
        if kind in ('--resize', '自动调窗'):
            self.small_running_game(FULL_HD if kind == '--resize' else None)
            self.auto = kind == '自动调窗'
        else:
            self.resize = None
            self.start_world(timeout=20)
        self.ctrl.window_stable_seconds = .5
        self.use_mouse()
        world = self.world
        if kind == '已运行':
            world.game_process = world.game_window = True
        elif kind in ('独立版', 'TapTap', '国际服'):
            exe, title, button = {
                '独立版': (NATIVE_EXE, TITLE, own_label), 'TapTap': (TAPTAP_EXE, TITLE, own_label),
                '国际服': (versioned_launcher(GLOBAL_EXE), '白银之城Global',
                        lambda: Element('', 50025, 'GameStatusButton', Element(PLAY, 50020, 'QctrlLabel'))),
            }[kind]
            if kind != 'TapTap':
                self.standalone(NATIVE_EXE if kind == '独立版' else GLOBAL_EXE)

            def opened():
                self.show(button(), exe, title=title)
                rect = self.button.CurrentBoundingRectangle
                rect.right = rect.bottom = 106      # 小按钮，减少命中测试的次数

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
                'win32api': ('SetCursorPos', 'GetAsyncKeyState'),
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
        def read(element, name):
            if name.startswith('Current') or name in ('FindAll', 'FindFirst', 'GetCurrentPattern'):
                self.probe(name)
            return object.__getattribute__(element, name)
        self.calls, self.press_at = [], press_at
        with patch.object(Element, '__getattribute__', read):
            started = self.start()
        calls, self.calls = self.calls, None
        return started, calls

    def known_gap(self, calls, index, problems):
        """国际服点击中尚未处理的空隙：只允许多按下这一次，之后仍须取消，不交回任务。"""
        _, lines = calls[index - 1]
        functions = [(module, function) for module, function, _ in lines]
        moved = any(earlier == 'SetCursorPos' for earlier, _ in calls[:index])
        return (moved and problems == ['Invoke']
                and ('src.child_session_agent', '_click_launcher_button') in functions
                and ('src.game_start', 'before_down') not in functions)

    def sweep(self, kind, *actions):
        self.prepare(kind)
        started, calls = self.traced_start()
        names = [name for name, _ in calls]
        self.assertTrue(started, self.error())
        for name in (*actions, 'approve', 'stop'):
            self.assertIn(name, names)
        sites = {}
        for index, call in enumerate(calls, 1):     # 每个调用位置取第一次和最后一次
            sites[call] = (sites.get(call, (index,))[0], index)
        first = names.index('wait') + 1             # 监听就绪之前没有锁存，由 _f10_pressed 检查是否按住
        last = names.index('stop') + 1              # 监听停止之后只剩最后一次停止检查
        moments = sorted({index for pair in sites.values() for index in pair if first < index <= last})
        self.assertGreater(len(moments), 40)
        lost, known = [], []
        for index in moments:
            self.prepare(kind)
            started, after = self.traced_start(index)
            self.assertEqual(after[:index], calls[:index], '重放须与基准一致')
            problems = [name for name, _ in after[index:] if name in self.ACTIONS]
            problems += [text for text, bad in (
                ('仍交回任务', started), ('没有取消启动', not self.ctrl.cancel_start.called),
                ('授权未撤销', self.live._startup_target), ('尺寸保持未取消', self.window._enforced_size),
                (f'鼠标没有松开或重复按下 {self.mouse}', self.mouse not in ([], [2, 4]))) if bad]
            if problems and self.known_gap(calls, index, problems):
                known.append(calls[index - 1][0])
            elif problems:
                lost.append((calls[index - 1], problems))
        self.assertEqual(lost, [], f'{len(lost)}/{len(moments)}')
        self.assertEqual(sorted(known), self.KNOWN_CLICK_GAP if kind == '国际服' else [])
        self.assertLessEqual(set(names[:first - 1]), {'is_set', '_cancelled', 'f10', 'start'})
        self.assertEqual(names[last:], ['is_set', '_cancelled', 'f10'])

    def test_running_game(self):
        self.sweep('已运行')

    def test_requested_resize(self):
        self.sweep('--resize', 'resize')

    def test_automatic_resize(self):
        self.sweep('自动调窗', 'resize')

    def test_standalone_launcher(self):
        self.sweep('独立版', 'signature', 'startfile', 'Invoke')

    def test_taptap(self):
        self.sweep('TapTap', 'startfile', 'Invoke')

    def test_international_launcher(self):
        self.sweep('国际服', 'signature', 'startfile', 'SetCursorPos', 'Invoke')


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class StopBeforeActionTest(StopCase):
    def test_deadline_during_the_signature_check_opens_nothing(self):
        self.start_world(timeout=20)
        self.standalone()
        run = self.world.run_signature

        def slow(command, **options):
            self.desktop.now += 60
            return run(command, **options)
        with patch.object(subprocess, 'run', slow):
            self.assertFalse(self.start())
        self.assertEqual(self.opened, [])
        self.assertIn('超时', self.error())

    def test_f10_while_reading_the_clock_before_opening_opens_nothing(self):
        """打开启动器前，停止检查须在时限检查之后。"""
        self.start_world(timeout=20)
        clock, pressed = self.windows.time.monotonic, []

        def read():
            if sys._getframe(1).f_code.co_name == 'dispatch' and not pressed:
                pressed.append(1)
                watch = self.listener.call_args.kwargs['win32_event_filter']
                for message in (0x100, 0x101):
                    watch(message, SimpleNamespace(vkCode=0x79))
            return clock()
        with patch.object(self.windows.time, 'monotonic', read):
            self.assertFalse(self.start())
        self.assertEqual((pressed, self.opened), ([1], []))

    def test_deadline_during_the_device_check_keeps_the_real_reason(self):
        for name in ('F10', '超时'):
            with self.subTest(name):
                self.start_world(timeout=20)
                self.world.game_process = self.world.game_window = self.window.exists = True

                def slow():
                    if name == 'F10':
                        self.pressed = True
                    else:
                        self.desktop.now += 60
                self.ctrl.check_device_error.side_effect = slow
                self.assertFalse(self.start())
                self.assertEqual(self.approved, [])
                self.assertNotIn('身份已变化', self.error())
                if name == '超时':
                    self.assertIn('超时', self.error())

    def test_game_or_launcher_started_during_the_signature_check_is_not_started_again(self):
        def launcher():
            self.world.processes[77] = SimpleNamespace(exe=self.world.exe(NATIVE_EXE), started=1.0)
        cases = {'游戏': lambda: setattr(self.world, 'game_process', True), '启动器': launcher}
        for name, change in cases.items():
            with self.subTest(name):
                self.start_world(timeout=20)
                self.standalone()
                run = self.world.run_signature

                def during(command, **options):
                    change()
                    return run(command, **options)
                with patch.object(subprocess, 'run', during):
                    self.assertFalse(self.start())
                self.assertEqual(self.opened, [])

    def test_stop_or_deadline_while_checking_the_window_does_not_resize(self):
        changes = {
            'F10': lambda: setattr(self, 'pressed', True),
            '取消': lambda: setattr(self, 'cancelled', True),
            '超时': lambda: setattr(self.desktop, 'now', self.desktop.now + 60),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.small_running_game()
                identify, changed = self.live.Window.identify, []

                def slow(hwnd):
                    if not changed and sys._getframe(2).f_code.co_name == 'resize_client':
                        changed.append(1)
                        change()
                    return identify(hwnd)
                with patch.object(self.live.Window, 'identify', slow):
                    self.assertFalse(self.start())
                self.assertEqual((changed, self.desktop.resizes), ([1], []))

    def test_stop_or_deadline_while_taking_frames_skips_the_device_check(self):
        for name in ('F10', '超时'):
            with self.subTest(name):
                self.start_world(timeout=20)
                self.world.game_process = self.world.game_window = self.window.exists = True
                confirm = startup_resize.StartupResize.confirm

                def slow(*args):
                    if name == 'F10':
                        self.pressed = True
                    else:
                        self.desktop.now += 60
                    return confirm(*args)
                with patch.object(startup_resize.StartupResize, 'confirm', slow):
                    self.assertFalse(self.start())
                self.ctrl.check_device_error.assert_not_called()
                self.ctrl.cancel_start.assert_called()

    def test_cancel_during_the_success_message_is_not_lost(self):
        """OK 收到完成通知的同时玩家取消，也不交回任务。"""
        self.world.game_process = self.world.game_window = True
        self.communicate.starting_emulator.emit.side_effect = (
            lambda done, *_args: done and setattr(self, 'cancelled', True))
        self.assertFalse(self.start())
        self.assertIsNone(self.live._startup_target)

    def test_listener_is_stopped_even_if_unlocking_fails(self):
        self.start_world(timeout=5)
        self.lock.unlock.side_effect = OSError('x')
        with self.assertRaises(OSError):
            self.start()
        self.listener.return_value.stop.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
