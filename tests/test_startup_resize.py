"""#144 启动阶段的调窗顺序：用窗口替身驱动真实的 src.windows._start_game_device，不连接游戏。

src.windows 依赖 Windows 运行库。这里在隔离的 sys.modules 中用桩模块加载 src.windows 和
src.estate_live 的副本，因此任何系统都能运行，结束后还原，不影响其他用例。
--resize 调窗替身的语义（外框 = 客户区 + 边框、返回值、换算）由 test_native_resize_contract 与
ok-script 3.0.26 的真实 HwndWindow / StartController 对照。没有 --resize 时尺寸不对由 src.windows 自己改，
这里只替换 GetWindowRect、GetMonitorInfo、SetWindowPos 等平台函数。
"""
import importlib
import sys
import time
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

try:
    import cv2  # noqa: F401  先于 patch.dict 导入：扩展模块每个进程只能加载一次
    import numpy as np
except ModuleNotFoundError:
    np = None

import src
from src import game_start, log_overlay
from src.config import GAME_CLASS, GAME_EXE
from src.startup_resize import LOADING, StartupResize, resize_page

HWND, OTHER = 42, 99
PATH = 'D:/Game/' + GAME_EXE
SMALL, FULL_HD = (960, 540), (1920, 1080)


class Desktop:
    """一块屏幕和其中的游戏窗口，时间由测试推进。客户区左上角始终在 (0, 0)。"""

    def __init__(self, size, screen=(2560, 1440), scale=1.0, titled=True):
        self.size, self.screen, self.scale, self.titled = size, screen, scale, titled
        self.hwnd, self.pid, self.started, self.path = HWND, 7, 1.0, PATH
        self.now = 0.0
        self.iconic = self.maximized = False
        self.placed = []            # 自动改尺寸时外框的 (x, y, 宽, 高)
        self.resizes = []           # 每次真正改动窗口时的 (hwnd, 客户区)
        self.after_resize = None    # 调窗刚完成时的回调（换窗、最小化等）
        self.resize_works = True
        self.frame_size = None      # 固定为旧尺寸时模拟捕获未更新
        self.reuse_frame = None
        self.foreground = self.on_top = 0   # 默认其他程序在前台并遮住游戏
        self.events = []            # 按顺序记录调窗、取帧和授权

    @property
    def edges(self):
        """窗口边框与标题栏随系统缩放变大；客户区始终是物理像素。"""
        return tuple(round(n * self.scale) for n in (8, 31, 8, 8)) if self.titled else (0, 0, 0, 0)

    @property
    def work(self):
        return 0, 0, self.screen[0], self.screen[1] - round(48 * self.scale)

    def fits(self, size):
        left, top, right, bottom = self.edges
        return self.screen[0] >= size[0] + left + right and self.screen[1] >= size[1] + top + bottom

    def resize(self, size):
        if not self.fits(size):
            return None
        self.change(size)
        return True if self.resize_works else None

    def change(self, size):
        self.resizes.append((self.hwnd, tuple(size)))
        self.events.append(('resize', self.hwnd, tuple(size)))
        if self.resize_works:
            self.size = tuple(size)
        if self.after_resize:
            self.after_resize()

    def window_rect(self, hwnd):
        left, top, right, bottom = self.edges
        return -left, -top, self.size[0] + right, self.size[1] + bottom

    def set_window_pos(self, hwnd, after, x, y, width, height, flags):
        if self.maximized:
            raise AssertionError('最大化的窗口要先还原再改尺寸')
        left, top, right, bottom = self.edges
        self.placed.append((x, y, width, height))
        self.change((width - left - right, height - top - bottom))

    def frame(self):
        self.events.append(('frame',))
        if self.reuse_frame is not None:
            return self.reuse_frame
        w, h = self.frame_size or self.size
        return np.zeros((h, w, 3), np.uint8)

    def preview(self):
        """调窗前的画面，和调窗后核对尺寸的帧分开安排。"""
        return np.full((*self.size[::-1], 3), 80, np.uint8)


class HwndDouble:
    """HwndWindow 中启动流程用到的部分。"""

    def __init__(self, desktop):
        self.desktop = desktop
        self.pos_valid = self.exists = True
        self._enforced_size = None
        self.tracked = self.cached = None   # OK 记录的句柄、客户区与实际不同时设置
        self.frame = None                   # 最近一次取帧的 (尺寸, 时刻)
        self.mismatch_since = 0
        self.last_resize = 0
        self.interval = 2
        self.enforced_resizes = 0

    hwnd = property(lambda self: self.tracked or self.desktop.hwnd)
    width = property(lambda self: (self.cached or self.desktop.size)[0])
    height = property(lambda self: (self.cached or self.desktop.size)[1])

    def enforce_size(self, size):
        self._enforced_size = tuple(size)
        self.mismatch_since, self.last_resize = 0, self.desktop.now
        self.interval, self.frame = 2, None

    def report_frame_size(self, width, height, now=None):
        self.frame = (width, height), self.desktop.now if now is None else now

    def check_enforced_size(self, now=None):
        """尺寸保持线程的规则，由 test_native_resize_contract 与真实实现逐步对照。

        只有上次调窗后取到的帧和客户区都不对，持续 1 秒且过了间隔，才再调一次；不核实窗口身份。"""
        now = self.desktop.now if now is None else now
        wanted = self._enforced_size
        if wanted is None:
            return False
        if (self.frame is None or self.frame[1] <= self.last_resize or self.frame[0] == wanted
                or (self.width, self.height) == wanted):
            self.mismatch_since = 0
            if now - self.last_resize >= 30:
                self.interval = 2
            return False
        if not self.mismatch_since:
            self.mismatch_since = now
            return False
        if now - self.mismatch_since < 1 or now - self.last_resize < self.interval:
            return False
        self.last_resize, self.mismatch_since = now, 0
        self.interval = min(self.interval * 2, 60)
        self.enforced_resizes += 1
        return bool(self.try_resize_to([wanted], force=True))

    def try_resize_to(self, sizes, force):
        return next((self.desktop.resize(s) for s in sizes if self.desktop.fits(s)), None)


def module(name, **attrs):
    mod = ModuleType(name)
    mod.__dict__.update(attrs)
    return mod


def stub_modules(desktop, og, communicate, listener):
    class Capture:
        def __init__(self, window):
            self.hwnd_window, self.capture_hwnd = window, 0

        def connected(self):
            return True

        def get_frame(self, busy_wait=0):
            frame = desktop.frame() if busy_wait else desktop.preview()
            if frame is not None:
                self.hwnd_window.report_frame_size(frame.shape[1], frame.shape[0])
            return frame

    class Interaction:
        def __init__(self, *args, **kwargs):
            raise AssertionError('启动阶段不得创建输入')

    gui = module(
        'win32gui', IsWindow=lambda h: h == desktop.hwnd, IsWindowVisible=lambda h: h == desktop.hwnd,
        IsIconic=lambda h: desktop.iconic, GetWindowText=lambda h: 'SilverPalace',
        GetClientRect=lambda h: (0, 0, *desktop.size), GetClassName=lambda h: GAME_CLASS,
        GetForegroundWindow=lambda: desktop.foreground, WindowFromPoint=lambda pos: desktop.on_top,
        ClientToScreen=lambda h, point: point, GetWindowRect=desktop.window_rect,
        GetWindowPlacement=lambda h: (0, 3 if desktop.maximized else 1),
        ShowWindow=lambda h, command: setattr(desktop, 'maximized', False), SetWindowPos=desktop.set_window_pos)
    window_api = module(
        'ok.util.win32_window', WINDOWS_BUILD_NUMBER=22631,
        find_all_visible_windows=lambda: [(desktop.hwnd, 'SilverPalace', GAME_EXE, desktop.path)])
    return {
        'psutil': module('psutil', Error=type('PsError', (Exception,), {}), process_iter=lambda fields: [],
                         NoSuchProcess=type('NoSuchProcess', (Exception,), {}),
                         Process=lambda pid: SimpleNamespace(create_time=lambda: desktop.started,
                                                             exe=lambda: desktop.path)),
        'pywintypes': module('pywintypes', error=type('WinError', (Exception,), {})),
        'win32api': module('win32api', GetAsyncKeyState=lambda key: 0, MonitorFromWindow=lambda h, flags: 1,
                           GetMonitorInfo=lambda m: {'Monitor': (0, 0, *desktop.screen), 'Work': desktop.work}),
        'win32con': module('win32con', MONITOR_DEFAULTTONEAREST=2, SW_SHOWMAXIMIZED=3, SW_RESTORE=9,
                           SWP_NOZORDER=4, SWP_NOACTIVATE=16),
        'win32gui': gui,
        'win32process': module('win32process', GetWindowThreadProcessId=lambda h: (1, desktop.pid)),
        'win32security': module('win32security'),
        'pynput': module('pynput', keyboard=SimpleNamespace(Listener=listener)),
        'PySide6': module('PySide6'),
        'PySide6.QtCore': module('PySide6.QtCore', QStandardPaths=Mock(), QLockFile=Mock()),
        'ok': module('ok', og=og, DoNothingInteraction=type('DoNothing', (), {})),
        'ok.task.exceptions': module('ok.task.exceptions', FinishedException=RuntimeError,
                                     TaskDisabledException=RuntimeError),
        'ok.util': module('ok.util', win32_window=window_api),
        'ok.util.win32_window': window_api,
        'ok.core': module('ok.core'),
        'ok.core.events': module('ok.core.events', communicate=communicate),
        'ok.device': module('ok.device'),
        'ok.device.capture_methods': module('ok.device.capture_methods'),
        'ok.device.capture_methods.windows_graphics': module(
            'ok.device.capture_methods.windows_graphics', WindowsGraphicsCaptureMethod=Capture),
        'ok.device.interaction_methods': module('ok.device.interaction_methods'),
        'ok.device.interaction_methods.pynput': module(
            'ok.device.interaction_methods.pynput', PynputInteraction=Interaction),
    }


class StartHarness(unittest.TestCase):
    """一次开始点击。只替换平台边界，_start_game_device 与 Window.identify 都是真实代码。"""

    def build(self, size, *, resize=None, screen=(2560, 1440), scale=1.0, titled=True, timeout=60.0):
        self.desktop = desktop = Desktop(size, screen, scale, titled)
        self.window = HwndDouble(desktop)
        self.communicate = Mock()
        self.listener = Mock()
        self.advanced = {}  # 「高级」设置里存着的值
        self.og = SimpleNamespace(ok=SimpleNamespace(args={'resize': resize}),
                                  global_config=SimpleNamespace(get_config=lambda name: self.advanced))
        self.alerts, self.alert_seen = [], False  # 画面上方的提醒：(时刻, 各行)；测试里没有真正显示
        self.enterContext(patch.object(log_overlay, 'alert', self.record_alert))
        stubs = stub_modules(desktop, self.og, self.communicate, self.listener)
        saved = {name: src.__dict__.get(name) for name in ('windows', 'estate_live')}

        def restore():
            for name, value in saved.items():
                if value is None:
                    src.__dict__.pop(name, None)
                else:
                    setattr(src, name, value)
        self.addCleanup(restore)
        self.enterContext(patch.dict(sys.modules, stubs))
        for name in ('src.windows', 'src.estate_live'):
            sys.modules.pop(name, None)
        self.windows = importlib.import_module('src.windows')
        self.live = importlib.import_module('src.estate_live')
        capture = stubs['ok.device.capture_methods.windows_graphics'].WindowsGraphicsCaptureMethod(self.window)
        self.manager = SimpleNamespace(config={}, hwnd_window=self.window, capture_method=capture, do_refresh=Mock())
        self.og.device_manager = self.manager
        self.cancelled = False

        def native_request():
            """StartController.resize_to_requested_size 的替身。"""
            if not resize:
                return None
            self.window.enforce_size(resize)
            if desktop.size == tuple(resize):
                return True
            return bool(self.window.try_resize_to([resize], force=True))

        def cancel():
            self.cancelled = True

        self.ctrl = SimpleNamespace(
            start_timeout=timeout, window_stable_seconds=5, starting=False, _cancelled=lambda: self.cancelled,
            cancel_start=Mock(side_effect=cancel), check_device_error=Mock(return_value=None),
            resize_to_requested_size=Mock(side_effect=native_request),
            exit_event=SimpleNamespace(is_set=lambda: False, wait=self.advance))
        self.og.app = SimpleNamespace(start_controller=self.ctrl)
        # 只换开始流程自己用的时钟。换掉整个进程的 time，别的测试留下的后台线程（快捷键监听）一睡，
        # 模拟时间就被它推着走，开始流程会平白超时。
        clock = SimpleNamespace(time=time.time, monotonic=lambda: desktop.now, sleep=self.sleep)
        for module in (self.windows, game_start):
            self.enterContext(patch.object(module, 'time', clock))
        self.f10 = self.enterContext(patch.object(self.windows, '_f10_pressed', return_value=False))
        approve = self.live.approve_start
        self.approved = []

        def record(target):
            self.approved.append(target)
            desktop.events.append(('approve', target.hwnd, target.size))
            approve(target)
        self.enterContext(patch.object(self.live, 'approve_start', record))
        return desktop

    def advance(self, seconds):
        self.desktop.now += max(seconds, .01)
        self.window.check_enforced_size()

    def sleep(self, seconds):
        self.desktop.now += seconds

    def record_alert(self, lines, seconds=2.):
        self.alerts.append((self.desktop.now, tuple(lines)))
        return self.alert_seen

    def told(self):
        """画面上方先后出现过的提醒，每条只留文字；连续相同的算一条。"""
        shown = [tuple(text for _, text in lines) for _, lines in self.alerts]
        return [lines for i, lines in enumerate(shown) if i == 0 or lines != shown[i-1]]

    def at(self, when, change):
        """到达某一时刻后执行一次 change，模拟游戏自己的变化。"""
        wait, pending = self.ctrl.exit_event.wait, [change]

        def advance(seconds):
            wait(seconds)
            if pending and self.desktop.now >= when:
                pending.pop()()
        self.ctrl.exit_event.wait = advance

    def start(self):
        return self.windows._start_game_device(self.ctrl)

    def error(self):
        """启动失败时界面收到的文字。"""
        return next((call.args[1] for call in reversed(self.communicate.starting_emulator.emit.call_args_list)
                     if call.args[0] and call.args[1]), '')

    def notices(self):
        """主界面弹出的通知。"""
        return [call.args[0] for call in self.communicate.notification.emit.call_args_list]

    def assert_stopped(self, pattern):
        self.assertEqual(self.approved, [], '未确认尺寸时不得允许输入')
        self.ctrl.cancel_start.assert_called()
        self.assertRegex(self.error(), pattern)
        self.assertIsNone(self.window._enforced_size, '失败后不得让 OK 继续调整未核实的窗口')

    def assert_order(self, size):
        """先调窗，再取至少两张新帧，最后才允许输入。"""
        kinds = [event[0] for event in self.desktop.events]
        self.assertEqual(kinds[0], 'resize')
        self.assertEqual(kinds[-1], 'approve')
        self.assertGreaterEqual(kinds.count('frame'), 2)
        self.assertEqual((self.approved[0].hwnd, self.approved[0].size), (HWND, size))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class LoadTest(StartHarness):
    def test_progress_bar_and_text_on_different_screens(self):
        self.build(SMALL)
        task = SimpleNamespace(ocr=lambda **kwargs: words)
        for w, h in ((2560, 1600), (2520, 1080), (1440, 1080), FULL_HD, SMALL):
            with self.subTest(size=(w, h)):
                frame = np.full((h, w, 3), 45, np.uint8)
                frame[:h//2] = 120
                words = [SimpleNamespace(name='点击进入', x=900, y=665)]
                self.assertEqual(resize_page(frame, task), 'title')
                y = int(.92*h)
                frame[y:y+round(.004*h), int(.34*w):int(.66*w)] = 100
                frame[y:y+round(.004*h), int(.34*w):int(.35*w)] = 255
                self.assertEqual(resize_page(frame, task), 'loading')
                frame[y:] = 45
                for text in ('正在编译着色器，请耐心等待', '检查资源', '正在更新', '45.93％'):
                    words.append(SimpleNamespace(name=text, x=950, y=980))
                    self.assertEqual(resize_page(frame, task), 'loading')
                    words.pop()

    def test_two_independent_pictures_of_the_same_page_and_window(self):
        desktop = self.build(SMALL)
        target = self.windows._identify(self.windows._visible_game())
        sizing = StartupResize(launched=True)
        frame = desktop.preview()
        with patch('src.startup_resize.resize_page', new=lambda *_: page):
            page = 'title'
            self.assertTrue(sizing.wait_for_load(target, frame, None, 0))
            self.assertTrue(sizing.wait_for_load(target, frame.view(), None, 4))
            self.assertTrue(sizing.wait_for_load(target, frame.copy(), None, 5))
            page = 'game'
            self.assertTrue(sizing.wait_for_load(target, frame.copy(), None, 9))
            desktop.hwnd = OTHER
            other = self.windows._identify(self.windows._visible_game())
            self.assertTrue(sizing.wait_for_load(other, frame.copy(), None, 13))
            self.assertTrue(sizing.wait_for_load(other, frame.copy(), None, 15.9))
            self.assertFalse(sizing.wait_for_load(other, frame.copy(), None, 16))

    def test_running_game_waits_only_after_loading_is_seen(self):
        for loading in (False, True):
            with self.subTest(loading=loading):
                desktop = self.build((1920, 1200))
                changed = []
                desktop.after_resize = lambda: changed.append(desktop.now)
                def read(*_):
                    if not loading:
                        return 'other'
                    return 'loading' if desktop.now < 10 else 'title'
                with patch('src.startup_resize.resize_page', new=read), patch.object(log_overlay, 'push') as log:
                    self.assertTrue(self.start(), self.error())
                if loading:
                    self.assertEqual(changed, [13])
                    log.assert_called_once_with(LOADING)
                else:
                    self.assertEqual(changed, [5])
                    log.assert_not_called()

    def test_stuck_compilation_never_resizes(self):
        desktop = self.build(SMALL)
        picture = desktop.preview()
        picture[490:492, 330:630] = 245
        desktop.preview = picture.copy
        with patch.object(log_overlay, 'push') as log:
            self.assertFalse(self.start())
        self.assertEqual(desktop.resizes, [])
        self.assert_stopped('游戏还在加载，未改分辨率')
        self.assertEqual(desktop.now, 305)
        log.assert_called_once_with(LOADING)

    def test_exit_while_waiting_or_after_resize(self):
        from src.daily_flow.failure import known_cause
        for waiting in (True, False):
            with self.subTest(waiting=waiting):
                desktop = self.build(SMALL)
                def exit_game():
                    self.windows._visible_game = lambda: None
                    self.windows.psutil.Process = Mock(side_effect=self.windows.psutil.NoSuchProcess)
                if waiting:
                    desktop.preview = desktop.frame
                    self.at(7, exit_game)
                else:
                    desktop.after_resize = exit_game
                self.assertFalse(self.start())
                self.assertEqual(self.error(), '游戏自己退出了。先不开助手单独进一次游戏，进去后把分辨率改成 16:9，再开助手')
                self.assertIsNotNone(known_cause(self.error()))
                self.assertEqual(len(desktop.resizes), 0 if waiting else 1)
                self.assertLess(desktop.now, 20 if waiting else 10)    # 还没绑定时多等几秒，看是不是换成正式的窗口

    def test_temporary_window_may_hand_over_to_the_real_game(self):
        """还没绑定的小窗口关了、进程也没了，过一会儿正式的窗口才出来：接着等。一直不出来才当成退出。"""
        for gap in (1, 8, 30):
            with self.subTest(gap=gap):
                desktop = self.build(SMALL)
                desktop.preview = desktop.frame
                visible = self.windows._visible_game

                def gone():
                    self.windows._visible_game = lambda: None
                    desktop.started = 2.

                def real():
                    desktop.size, self.windows._visible_game = FULL_HD, visible
                self.at(7, gone)
                self.at(7+gap, real)
                self.assertEqual(self.start(), gap < 10, self.error())
                if gap < 10:
                    self.assertEqual([target.started for target in self.approved], [2.])
                else:
                    self.assertEqual(self.error(), game_start.GAME_EXITED)
                    self.assertLess(desktop.now, 18)

    def test_bound_game_that_exits_stops_at_once(self):
        desktop = self.build(FULL_HD)
        self.og.device_manager.capture_method = None        # 已经绑定，还在等截图

        def exit_game():
            self.windows._visible_game = lambda: None
            desktop.started = 2.
        self.at(7, exit_game)
        self.assertFalse(self.start())
        self.assertEqual(self.error(), game_start.GAME_EXITED)
        self.assertLess(desktop.now, 8)

    def test_exit_notification_just_after_handover(self):
        desktop = self.build(SMALL)
        self.windows.install_launcher_closer(self.og.app)
        notify = self.communicate.notification.connect.call_args.args[0]
        self.assertTrue(self.start(), self.error())
        notify('Game Exited')  # 窗口消失，进程还在
        self.assertEqual(self.notices(), [])
        desktop.started += 1  # 原进程已退出，进程号被复用
        notify('Game Exited')
        notify('Game Exited')
        self.assertEqual(self.notices(), [game_start.GAME_EXITED])

    def test_exit_notice_requires_a_recent_change(self):
        for size, delay in ((FULL_HD, 0), (SMALL, 31)):
            with self.subTest(size=size, delay=delay):
                desktop = self.build(size, resize=FULL_HD)
                self.windows.install_launcher_closer(self.og.app)
                notify = self.communicate.notification.connect.call_args.args[0]
                self.assertTrue(self.start(), self.error())
                desktop.now += delay
                desktop.started += 1
                notify('Game Exited')
                self.assertEqual(self.notices(), [])

    def test_f10_while_waiting_does_not_resize(self):
        desktop = self.build(SMALL, resize=FULL_HD)
        desktop.preview = desktop.frame
        self.at(8, lambda: setattr(self.f10, 'return_value', True))
        self.assertFalse(self.start())
        self.assertEqual((desktop.resizes, desktop.now, self.approved), ([], 8, []))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class SmallWindowTest(StartHarness):
    """同一个 960×540 窗口的三种情况。"""

    def test_a_explicit_request_resizes_before_size_check(self):
        self.build(SMALL, resize=FULL_HD)
        self.assertTrue(self.start(), self.error())
        self.assertEqual(self.desktop.resizes, [(HWND, FULL_HD)])
        self.assert_order(FULL_HD)
        self.assertEqual(self.window._enforced_size, FULL_HD)  # 成功后保留 OK 的尺寸保持
        self.assertEqual((self.alerts, self.desktop.placed), ([], []), '--resize 仍走原生接口，不加提醒')

    def test_a_start_in_progress_counts_as_running(self):
        """正在启动时，自动重连不得刷新截图。"""
        self.build(FULL_HD)
        self.og.app = SimpleNamespace(start_controller=SimpleNamespace(starting=True))
        self.og.executor = SimpleNamespace(current_task=None, current_job=None, onetime_tasks=[])
        self.assertTrue(self.windows._task_running())
        self.og.app.start_controller.starting = False
        self.assertFalse(self.windows._task_running())
        self.og.executor.current_task = object()  # 常驻任务
        self.assertFalse(self.windows._task_running())

    def test_normal_ui_installs_the_full_start_once(self):
        self.build(FULL_HD)
        app = SimpleNamespace(config={'oksp_start_from_ui': True}, start_controller=self.ctrl)
        with patch('src.start_queue.install_full_start') as install:
            self.windows.install_game_start(app)
            self.windows.install_game_start(app)
            install.assert_called_once_with(self.ctrl)

    def test_waits_for_a_fighting_helper_before_resizing(self):
        """实时辅助正在操作游戏时不调整窗口；让开后照常调整，一直不让开就不运行任务。"""
        from src.daily_flow.actions import acquire_window_lease
        for released in (8, None):
            with self.subTest(released=released):
                desktop = self.build(SMALL, resize=FULL_HD)
                with acquire_window_lease() as lease:
                    if released:
                        self.at(released, lambda: self.assertEqual(desktop.resizes, []) or lease.release())
                    self.assertEqual(self.start(), bool(released), self.error())
                self.assertEqual(desktop.resizes, [(HWND, FULL_HD)] if released else [])
        self.assertRegex(self.error(), '超时.*有任务正在操作游戏')

    def test_paused_task_that_holds_the_game(self):
        """暂停的任务不会让开。尺寸正确就不动窗口、直接继续；不正确就马上说明原因，不等到时限。"""
        from src.daily_flow.actions import acquire_window_lease
        task, helper = SimpleNamespace(paused=False), SimpleNamespace(paused=False, live_assist=True)
        single = SimpleNamespace(paused=True)  # 只暂停这个任务，执行器没有暂停
        for holder, paused in ((task, True), (helper, True), (single, False)):
            for size, resize in ((FULL_HD, FULL_HD), ((1280, 720), FULL_HD), (SMALL, None)):
                with self.subTest(helper=holder is helper, paused=paused, size=size), acquire_window_lease():
                    desktop = self.build(size, resize=resize)
                    self.og.executor = SimpleNamespace(paused=paused, current_task=holder, onetime_tasks=[task, single])
                    began, right = desktop.now, size == resize
                    self.assertEqual(self.start(), right, self.error())
                    self.assertEqual(desktop.resizes, [])
                    self.assertLess(desktop.now - began, 10)
                    self.assertEqual(self.window._enforced_size, FULL_HD if right else None)
                    if not right:
                        self.assertRegex(self.error(), '请先取消已暂停的任务，或关掉实时辅助，再点击开始')

    def test_f10_or_cancel_while_a_paused_task_holds_the_game(self):
        """按 F10 或取消时照常停止，不继续暂停的任务。"""
        from src.daily_flow.actions import acquire_window_lease
        task = SimpleNamespace(paused=False)
        for stop in (lambda: setattr(self.f10, 'return_value', True), lambda: setattr(self, 'cancelled', True)):
            with acquire_window_lease():
                desktop = self.build(FULL_HD, resize=FULL_HD)
                self.og.executor = SimpleNamespace(paused=True, current_task=task, onetime_tasks=[task])
                self.at(.5, stop)
                self.assertFalse(self.start())
            self.assertEqual((desktop.resizes, self.approved, self.window._enforced_size), ([], [], None))

    def test_running_task_or_other_holder_is_waited_for(self):
        """没有暂停，或占用窗口的不是执行器里的任务（例如待核验记录窗口）：等它让开。"""
        from src.daily_flow.actions import acquire_window_lease
        task, pump = Mock(paused=False), Mock(paused=False, live_assist=False)
        for current, paused in ((task, False), (None, True), (pump, True)):
            with self.subTest(current=current, paused=paused), acquire_window_lease() as lease:
                desktop = self.build(SMALL, resize=FULL_HD)
                self.og.executor = SimpleNamespace(paused=paused, current_task=current, onetime_tasks=[task])
                self.at(20, lease.release)
                self.assertTrue(self.start(), self.error())
                self.assertGreaterEqual(desktop.now, 20)

    def test_long_fight_does_not_hold_up_a_start_with_the_right_size(self):
        """实时辅助一直不让开，但尺寸已经正确：启动照常完成，任务排在它后面，不会超时丢掉。"""
        from src.daily_flow.actions import acquire_window_lease
        helper = SimpleNamespace(paused=False, live_assist=True)
        with acquire_window_lease():
            desktop = self.build(FULL_HD, resize=FULL_HD)
            self.og.executor = SimpleNamespace(paused=False, current_task=helper, onetime_tasks=[])
            self.assertTrue(self.start(), self.error())
        self.assertLess(desktop.now, 10)
        self.assertEqual((desktop.resizes, self.window._enforced_size), ([], FULL_HD))

    def test_paused_task_resumed_from_its_card_during_the_start(self):
        """启动期间从任务卡继续或又暂停：尺寸正确时照常完成；等它让开时暂停，就说明原因。"""
        from src.daily_flow.actions import acquire_window_lease
        for size, paused in ((FULL_HD, True), (SMALL, False)):
            task = SimpleNamespace(paused=False)
            with self.subTest(size=size), acquire_window_lease():
                desktop = self.build(size, resize=FULL_HD)
                executor = self.og.executor = SimpleNamespace(paused=paused, current_task=task, onetime_tasks=[task])
                self.at(.5 if paused else 20, lambda: setattr(executor, 'paused', not paused))
                self.assertEqual(self.start(), size == FULL_HD, self.error())
                self.assertEqual(desktop.resizes, [])
                if size == SMALL:
                    self.assertRegex(self.error(), '请先取消已暂停的任务')

    def test_paused_task_and_a_window_that_changes_later(self):
        """核对期间游戏自己改了尺寸：不调整，也不继续。"""
        from src.daily_flow.actions import acquire_window_lease
        desktop = self.build(FULL_HD, resize=FULL_HD)
        task, frame = SimpleNamespace(paused=False), desktop.frame
        self.og.executor = SimpleNamespace(paused=True, current_task=task, onetime_tasks=[task])

        def shrink():
            result = frame()
            desktop.size = (1280, 720)
            return result
        desktop.frame = shrink
        with acquire_window_lease():
            self.assertFalse(self.start())
        self.assertEqual(desktop.resizes, [])
        self.assertRegex(self.error(), '请先取消已暂停的任务')

    def test_a_helper_cannot_take_over_during_the_resize(self):
        """从核对窗口到调整完成都占住窗口，实时辅助中途接手会被拒绝；之后立即让出。"""
        from src.daily_flow.actions import LeaseBusy, acquire_window_lease, default_lease_manager
        from src.startup_resize import StartupResize
        desktop, tried = self.build(SMALL, resize=FULL_HD), []

        def take():
            try:
                acquire_window_lease().release()
                tried.append('taken')
            except LeaseBusy:
                tried.append('busy')
        agrees = StartupResize.window_agrees

        def checked(sizing, *args):
            if not desktop.resizes:  # 调整之后的核对不占窗口
                take()
            return agrees(sizing, *args)
        desktop.after_resize = take
        with patch.object(StartupResize, 'window_agrees', checked):
            self.assertTrue(self.start(), self.error())
        self.assertEqual(desktop.resizes, [(HWND, FULL_HD)])
        self.assertEqual(tried, ['busy', 'busy'])  # 核对时、调整刚完成时
        self.assertFalse(default_lease_manager().held)

    def test_b_no_request_picks_the_largest_size_that_fits(self):
        for screen, scale, expected in (((3840, 2160), 2, (2560, 1440)), ((2560, 1440), 1, FULL_HD),
                                        ((1920, 1080), 1, (1600, 900)), ((1920, 1080), 1.5, (1600, 900)),
                                        ((1536, 864), 1, (1366, 768))):
            with self.subTest(screen=screen, scale=scale):
                self.build(SMALL, screen=screen, scale=scale)
                self.assertTrue(self.start(), self.error())
                self.assertEqual(self.desktop.resizes, [(HWND, expected)])
                self.assert_order(expected)
                self.assertIsNone(self.window._enforced_size)

    def test_b_player_fixing_the_size_continues_the_same_start(self):
        desktop = self.build(SMALL)
        self.at(3, lambda: setattr(desktop, 'size', (1366, 768)))
        self.assertTrue(self.start(), self.error())
        self.assertEqual(desktop.resizes, [])
        self.assertEqual(self.approved[0].size, (1366, 768))
        self.assertEqual(self.told(), [('窗口太小：现在是 960×540，至少要 1280×720',), ('已改成 1366×768，继续',)])

    def test_c_window_swapped_during_resize_stops(self):
        for resize in (FULL_HD, None):
            for change in ({'hwnd': OTHER}, {'pid': 8}, {'started': 2.0}, {'path': 'D:/Other/' + GAME_EXE}):
                with self.subTest(change=change, resize=resize):
                    desktop = self.build(SMALL, resize=resize)
                    desktop.after_resize = lambda: desktop.__dict__.update(change)
                    self.assertFalse(self.start())
                    self.assert_stopped('客户端已变化')
                    self.assertEqual(len(desktop.resizes), 1)

    def test_c_window_swapped_while_waiting_for_frames_stops(self):
        desktop = self.build(SMALL, resize=FULL_HD)
        frame = desktop.frame

        def swap():
            result = frame()
            desktop.hwnd = OTHER
            return result
        desktop.frame = swap
        self.assertFalse(self.start())
        self.assert_stopped('客户端已变化')
        self.assertEqual(desktop.resizes, [(HWND, FULL_HD)])

    def test_c_capture_keeps_old_size_stops(self):
        # 起始为受支持的 1280×720 时，原流程会带着旧尺寸的截图开始任务。
        for size, resize in ((SMALL, FULL_HD), (SMALL, None), ((1280, 720), FULL_HD)):
            with self.subTest(size=size, resize=resize):
                self.build(size, resize=resize).frame_size = size
                self.assertFalse(self.start())
                self.assert_stopped(rf'调窗后.*截图尺寸 \({size[0]}, {size[1]}\).*\(1920, 1080\)')
                self.ctrl.check_device_error.assert_not_called()
                self.assertLess(self.desktop.now, 30)

    def test_c_same_frame_object_is_not_a_fresh_frame(self):
        self.build(SMALL, resize=FULL_HD).reuse_frame = np.zeros((1080, 1920, 3), np.uint8)
        self.assertFalse(self.start())
        self.assert_stopped('调窗后.*重复画面')

    def test_c_missing_or_failing_capture_stops(self):
        for frame in (Mock(return_value=None), Mock(side_effect=Exception('capture lost'))):
            with self.subTest(frame=frame):
                self.build(SMALL, resize=FULL_HD).frame = frame
                self.assertFalse(self.start())
                self.assert_stopped('调窗后.*未取得画面')

    def test_game_refusing_the_resize_stops(self):
        for size, resize, text in ((SMALL, FULL_HD, '客户区仍为 960×540'), (SMALL, None, '现在是 960×540'),
                                   ((1280, 720), FULL_HD, '客户区仍为 1280×720')):
            with self.subTest(size=size, resize=resize):
                self.build(size, resize=resize).resize_works = False
                self.assertFalse(self.start())
                self.assert_stopped(text)
                self.assertEqual(len(self.desktop.resizes), 1, '游戏拒绝后不重复调整')
                # 指定尺寸在宽限后停止；没有指定时在正常时限内继续等玩家改好。
                self.assertEqual(self.desktop.now < 30, resize is not None)

    def test_screen_too_small_stops_without_input(self):
        self.build(SMALL, resize=FULL_HD, screen=(1920, 1080))
        self.assertFalse(self.start())
        self.assert_stopped('客户区仍为')
        self.assertEqual(self.desktop.size, SMALL)

    def test_size_reverting_after_resize_stops(self):
        # 退回受支持的尺寸也不算成功：用户指定的是另一尺寸。
        for size in (SMALL, (1280, 720)):
            with self.subTest(size=size):
                desktop = self.build(size, resize=FULL_HD)
                frame = desktop.frame

                def revert():
                    result = frame()
                    desktop.size = size
                    return result
                desktop.frame = revert
                self.assertFalse(self.start())
                self.assert_stopped(f'调窗后.*{size[0]}×{size[1]}')
                self.assertLessEqual(len(desktop.resizes), 2, '不与游戏反复争夺尺寸')

    def test_alternating_frame_sizes_are_not_stable(self):
        desktop = self.build(SMALL, resize=FULL_HD)
        frame = desktop.frame

        def flicker():
            desktop.frame_size = SMALL if desktop.frame_size is None else None
            return frame()
        desktop.frame = flicker
        self.assertFalse(self.start())
        self.assert_stopped('调窗后')


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class ResizeGuardTest(StartHarness):
    def test_never_resizes_a_window_that_is_not_the_confirmed_game(self):
        for resize in (FULL_HD, None):
            for change in ('hwnd_window', 'minimized', 'path', 'swapped'):
                with self.subTest(change=change, resize=resize):
                    desktop = self.build(SMALL, resize=resize, timeout=12.0)
                    if change == 'hwnd_window':  # OK 仍跟着另一个窗口
                        self.window.tracked = OTHER
                    elif change == 'minimized':
                        desktop.iconic = True
                    elif change == 'path':       # 列举到的路径与进程路径不同
                        self.windows.win32_window.find_all_visible_windows = lambda: [
                            (HWND, 'SilverPalace', GAME_EXE, 'D:/Other/' + GAME_EXE)]
                    else:
                        wait = self.ctrl.exit_event.wait
                        self.ctrl.exit_event.wait = lambda s: (wait(s), setattr(desktop, 'pid', desktop.pid + 1))
                    self.assertFalse(self.start())
                    self.assertEqual(desktop.resizes, [])
                    self.ctrl.resize_to_requested_size.assert_not_called()
                    self.assertEqual(self.approved, [])

    def test_client_replaced_just_before_the_resize_is_not_touched(self):
        # 核实之后、调窗之前换了进程。不受支持的窗口尚未绑定：新窗口须重新核实并稳定后才调整。
        for size in (SMALL, (1280, 720)):
            with self.subTest(size=size):
                desktop = self.build(size, resize=FULL_HD)
                swapped = []

                def connected():
                    if not swapped:
                        swapped.append(desktop.now)
                        desktop.pid = 8
                    return True
                self.manager.capture_method.connected = connected
                resized_at = []
                desktop.after_resize = lambda: resized_at.append(desktop.now)
                if size == SMALL:
                    self.assertTrue(self.start(), self.error())
                    self.assertGreaterEqual(resized_at[0] - swapped[0], 5)
                    self.assertEqual(self.approved[0].pid, 8)
                else:  # 受支持的窗口一出现就绑定，与原来相同
                    self.assertFalse(self.start())
                    self.assertEqual(desktop.resizes, [])
                    self.assert_stopped('客户端已变化')

    def test_non_16_9_client_replaced_during_resize_stops(self):
        desktop = self.build((1024, 768), resize=FULL_HD)
        desktop.after_resize = lambda: setattr(desktop, 'pid', 8)
        self.assertFalse(self.start())
        self.assert_stopped('客户端已变化')

    def test_briefly_small_window_is_not_resized(self):
        desktop = self.build(SMALL)
        self.at(.5, lambda: setattr(desktop, 'size', FULL_HD))  # 只停留了 0.5 秒，未满稳定时间
        self.assertTrue(self.start(), self.error())
        self.assertEqual(desktop.resizes, [])

    def test_unsettled_window_is_not_resized(self):
        desktop = self.build(SMALL, resize=FULL_HD, timeout=12.0)
        wait = self.ctrl.exit_event.wait

        def advance(seconds):
            wait(seconds)
            desktop.size = SMALL if desktop.size != SMALL else (976, 549)
        self.ctrl.exit_event.wait = advance
        self.assertFalse(self.start())
        self.assertEqual(desktop.resizes, [])

    def test_stale_framework_size_is_not_resized(self):
        # OK 缓存的客户区还是旧值时，原生接口会误判「已是目标尺寸」。
        self.build(SMALL, resize=FULL_HD, timeout=12.0)
        self.window.cached = FULL_HD
        self.assertFalse(self.start())
        self.ctrl.resize_to_requested_size.assert_not_called()
        self.assertEqual(self.approved, [])

    def test_unsupported_request_is_refused_before_touching_the_window(self):
        for size in ((1920, 1200), (2560, 1080), SMALL, (5120, 2880)):
            for current in (SMALL, FULL_HD):
                with self.subTest(size=size, current=current):
                    self.build(current, resize=size, screen=(7680, 4320))
                    self.assertFalse(self.start())
                    self.assertEqual(self.desktop.resizes, [])
                    self.assert_stopped(f'{size[0]}×{size[1]}')

    def test_f10_during_resize_or_frame_wait_cancels(self):
        for moment in ('resize', 'frame'):
            with self.subTest(moment=moment):
                desktop = self.build(SMALL, resize=FULL_HD)
                press = lambda: setattr(self.f10, 'return_value', True)
                if moment == 'resize':
                    desktop.after_resize = press
                else:
                    frame = desktop.frame
                    desktop.frame = lambda: (frame(), press())[0]
                self.assertFalse(self.start())
                self.assertEqual(self.approved, [])
                self.ctrl.cancel_start.assert_called_once_with()
                self.ctrl.check_device_error.assert_not_called()
                self.assertIsNone(self.window._enforced_size)

    def test_short_f10_tap_during_resize_is_latched(self):
        desktop = self.build(SMALL, resize=FULL_HD)

        def tap():
            event = self.listener.call_args.kwargs['win32_event_filter']
            event(0x100, SimpleNamespace(vkCode=0x79))
            event(0x101, SimpleNamespace(vkCode=0x79))
        desktop.after_resize = tap
        self.assertFalse(self.start())
        self.assertEqual(self.approved, [])

    def test_total_timeout_covers_the_resize(self):
        desktop = self.build(SMALL, resize=FULL_HD, timeout=12.0)
        desktop.after_resize = lambda: self.advance(12)
        self.assertFalse(self.start())
        self.assert_stopped('超时')

    def test_minimized_after_resize_stops(self):
        desktop = self.build(SMALL, resize=FULL_HD)
        desktop.after_resize = lambda: setattr(desktop, 'iconic', True)
        self.assertFalse(self.start())
        self.assert_stopped('无法确认游戏窗口')

    def test_replaced_non_16_9_startup_window_is_still_followed(self):
        # 启动初期的非 16:9 窗口不绑定，正式窗口换了句柄也能继续，与原来相同。
        desktop = self.build((800, 800), timeout=20.0)
        wait = self.ctrl.exit_event.wait

        def advance(seconds):
            wait(seconds)
            if desktop.now >= 2:
                desktop.hwnd, desktop.pid, desktop.size = OTHER, 8, FULL_HD
        self.ctrl.exit_event.wait = advance
        self.assertTrue(self.start(), self.error())
        self.assertEqual(self.approved[0].hwnd, OTHER)


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class StartupWindowTest(StartHarness):
    """游戏启动初期的临时窗口：不绑定、不调整，正式窗口出现后重新核实并继续。"""

    def replace_at(self, when, size=FULL_HD):
        self.at(when, lambda: self.desktop.__dict__.update(hwnd=OTHER, pid=8, size=size))

    def test_temporary_window_is_neither_resized_nor_bound(self):
        for size in ((800, 800), SMALL):
            for resize in (FULL_HD, None):
                for when in (1, 2, 4.5):
                    with self.subTest(size=size, resize=resize, when=when):
                        desktop = self.build(size, resize=resize)
                        self.enterContext(patch.object(self.windows.time, 'time', lambda: desktop.now + 3))
                        self.replace_at(when)
                        self.assertTrue(self.start(), self.error())
                        self.assertEqual((self.desktop.resizes, self.approved[0].hwnd), ([], OTHER))
                        self.assertEqual((self.notices(), self.alerts), ([], []), '临时窗口不提示尺寸问题')

    def test_replacement_is_itself_identified_and_resized(self):
        self.build((800, 800), resize=FULL_HD)
        self.replace_at(2, SMALL)
        self.assertTrue(self.start(), self.error())
        self.assertEqual(self.desktop.resizes, [(OTHER, FULL_HD)])

    def test_replacement_from_another_path_is_not_followed_blindly(self):
        self.build((800, 800), resize=FULL_HD, timeout=12.0)
        self.at(2, lambda: self.desktop.__dict__.update(hwnd=OTHER, pid=8, size=FULL_HD))
        self.at(2, lambda: setattr(self.windows.win32_window, 'find_all_visible_windows', lambda: [
            (OTHER, 'SilverPalace', GAME_EXE, 'D:/Other/' + GAME_EXE)]))
        self.assertFalse(self.start())
        self.assertEqual((self.desktop.resizes, self.approved), ([], []))

    def test_young_process_is_not_resized_until_startup_is_over(self):
        # 加载慢时临时窗口会停留超过 5 秒，只看窗口稳定时间不够。
        for resize in (FULL_HD, None):
            with self.subTest(resize=resize):
                desktop = self.build((800, 800), resize=resize)
                self.enterContext(patch.object(self.windows.time, 'time', lambda: desktop.now + 3))
                self.replace_at(15)
                self.assertTrue(self.start(), self.error())
                self.assertEqual((desktop.resizes, self.approved[0].hwnd), ([], OTHER))
                desktop = self.build(SMALL, resize=resize)
                self.enterContext(patch.object(self.windows.time, 'time', lambda: desktop.now + 3))
                self.assertTrue(self.start(), self.error())
                self.assertGreaterEqual(desktop.now, 28)
                self.assertLess(desktop.now, 32)
                self.assertGreaterEqual(min((when for when, _ in self.alerts), default=99), 28)

    def test_wrong_system_clock_does_not_block_the_resize(self):
        self.build(SMALL, resize=FULL_HD)
        self.enterContext(patch.object(self.windows.time, 'time', lambda: -100.0))
        self.assertTrue(self.start(), self.error())
        self.assertLess(self.desktop.now, 10)


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class LateSizeTest(StartHarness):
    def revert_once(self, size):
        """游戏在调窗成功后把尺寸改回一次。"""
        self.desktop.after_resize = lambda: (
            setattr(self.desktop, 'after_resize', None),
            self.at(self.desktop.now + .3, lambda: setattr(self.desktop, 'size', size)))

    def test_game_resetting_once_is_resized_once_more(self):
        for size, resize in ((SMALL, FULL_HD), (SMALL, None), ((1280, 720), FULL_HD)):
            with self.subTest(size=size, resize=resize):
                self.build(size, resize=resize)
                self.revert_once(size)
                self.assertTrue(self.start(), self.error())
                self.assertEqual(self.desktop.resizes, [(HWND, FULL_HD)] * 2)
                # 第二次由启动流程核实身份后执行，不靠不核实身份的尺寸保持线程。
                self.assertEqual(self.window.enforced_resizes, 0)
                self.assertEqual(self.approved[0].size, FULL_HD)

    def test_startup_never_relies_on_the_unchecked_enforcement_thread(self):
        # 截图和客户区都退回旧尺寸时，保持线程本会在启动阶段再调窗。
        desktop = self.build((1280, 720), resize=FULL_HD)
        desktop.frame_size = (1280, 720)
        frame, seen = desktop.frame, []

        def revert_after_frame():
            seen.append(1)
            result = frame()
            desktop.size = (1280, 720)
            return result
        desktop.frame = revert_after_frame
        self.assertFalse(self.start())
        self.assertTrue(seen)
        self.assertEqual((len(desktop.resizes), self.window.enforced_resizes), (2, 0))

    def test_second_resize_checks_identity_again(self):
        self.build(SMALL, resize=FULL_HD)
        self.revert_once(SMALL)
        self.at(5.6, lambda: setattr(self.desktop, 'pid', 8))
        self.assertFalse(self.start())
        self.assertEqual(len(self.desktop.resizes), 1)
        self.assert_stopped('客户端已变化')

    def test_refused_resize_accepts_a_later_good_size(self):
        for size in (FULL_HD, (1366, 768)):
            with self.subTest(size=size):
                desktop = self.build(SMALL)
                desktop.resize_works = False
                self.at(30, lambda: setattr(desktop, 'size', size))
                self.assertTrue(self.start(), self.error())
                self.assertEqual(self.approved[0].size, size)
                self.assertEqual(len(desktop.resizes), 1)
                self.assertGreaterEqual(desktop.events.count(('frame',)), 2)
                self.assertEqual(self.told()[-1], (f'已改成 {size[0]}×{size[1]}，继续',))

    def test_refused_request_accepts_only_the_requested_size_in_time(self):
        for size, ok in ((FULL_HD, True), ((1366, 768), False)):
            with self.subTest(size=size):
                desktop = self.build(SMALL, resize=FULL_HD)
                desktop.resize_works = False
                self.at(8, lambda: setattr(desktop, 'size', size))
                self.assertEqual(self.start(), ok, self.error())
                self.assertEqual(len(self.approved), int(ok))

    def test_old_frames_after_a_late_size_stop_in_time(self):
        desktop = self.build(SMALL)
        desktop.resize_works, desktop.frame_size = False, SMALL
        self.at(20, lambda: setattr(desktop, 'size', FULL_HD))
        self.assertFalse(self.start())
        self.assert_stopped('截图尺寸')
        self.assertLess(desktop.now, 40)

    def test_leftover_enforcement_is_released_before_waiting(self):
        self.build((1280, 720))
        self.window.enforce_size(FULL_HD)
        self.window.report_frame_size(1280, 720, now=1.0)
        self.assertTrue(self.start(), self.error())
        for _ in range(40):
            self.advance(.25)
        self.assertEqual(self.desktop.resizes, [])


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class ConsecutiveFrameTest(StartHarness):
    """两张新帧须连续取自同一窗口、同一尺寸；中间有任何变化都重新计数。"""

    A, B = FULL_HD, (1600, 900)
    MODES = None, FULL_HD   # 尺寸不对时自动改、--resize

    def scripted(self, size, resize, on_frame, **options):
        """on_frame(n) 在第 n 次取帧之后执行，返回值不是 None 时代替画面。"""
        desktop = self.build(size, resize=resize, **options)
        frame, self.frames = desktop.frame, []

        def grab():
            shown = (desktop.hwnd, desktop.pid, desktop.size)
            result = frame()
            change = on_frame(len(self.frames) + 1)
            if change is not None:
                shown = result = None
            self.frames.append(shown)
            return result
        desktop.frame = grab
        return desktop

    def assert_two_frames_of(self, size):
        self.assertTrue(self.approved, self.error())
        self.assertEqual(self.approved[0].size, size)
        self.assertEqual(self.frames[-2:], [(HWND, 7, size)] * 2)

    def test_another_supported_size_starts_the_count_again(self):
        # 没有 --resize 时接受任何受支持的尺寸，A 的一帧不能与 B 的一帧相加。
        for changes, final, count in (({1: self.B}, self.B, 3), ({1: self.B, 2: self.A}, self.A, 4),
                                      ({1: self.B, 2: self.A, 3: self.B}, self.B, 5)):
            with self.subTest(changes=changes):
                desktop = self.scripted(
                    SMALL, None, lambda n: setattr(desktop, 'size', changes.get(n, desktop.size)))
                self.start()
                self.assert_two_frames_of(final)
                self.assertEqual(len(self.frames), count)

    def test_alternating_supported_sizes_never_start(self):
        for resize in self.MODES:
            with self.subTest(resize=resize):
                desktop = self.scripted(SMALL, resize, lambda n: setattr(
                    desktop, 'size', self.B if desktop.size == self.A else self.A))
                self.assertFalse(self.start())
                self.assert_stopped('调窗后未能确认.*(变化|不一致|客户区仍为)')
                self.assertLess(desktop.now, 60)

    def test_missing_frame_between_two_good_ones_restarts_the_count(self):
        for resize in self.MODES:
            with self.subTest(resize=resize):
                desktop = self.scripted(SMALL, resize, lambda n: False if n == 2 else None)
                self.start()
                self.assert_two_frames_of(self.A)
                self.assertEqual(len(self.frames), 4)

    def test_window_or_capture_gap_between_frames_restarts_the_count(self):
        def restore(name, value):
            return lambda desktop: self.at(desktop.now + .3, lambda: setattr(*self.holder(name), value))
        for name, broken, good in (('iconic', True, False), ('pos_valid', False, True), ('exists', False, True)):
            for resize in self.MODES:
                with self.subTest(name=name, resize=resize):
                    def gap(n):
                        if n == 1:
                            setattr(*self.holder(name), broken)
                            restore(name, good)(desktop)
                    desktop = self.scripted(SMALL, resize, gap)
                    ready = self.windows._capture_ready
                    self.windows._capture_ready = lambda c, w=None: self.window.exists and ready(c, w)
                    self.start()
                    self.assert_two_frames_of(self.A)
                    self.assertEqual(len(self.frames), 3)

    def holder(self, name):
        return (self.desktop if name == 'iconic' else self.window), name

    def test_device_error_after_confirmation_restarts_the_count(self):
        for resize in self.MODES:
            with self.subTest(resize=resize):
                self.scripted(SMALL, resize, lambda n: None)
                self.ctrl.check_device_error.side_effect = ['Capture failed', None]
                self.start()
                self.assert_two_frames_of(self.A)
                self.assertEqual(len(self.frames), 4)

    def test_long_device_error_does_not_use_up_the_resize_limit(self):
        desktop = self.scripted(SMALL, None, lambda n: None)
        self.ctrl.check_device_error.side_effect = lambda: 'busy' if desktop.now < 30 else None
        self.start()
        self.assert_two_frames_of(self.A)

    def test_request_losing_its_size_after_confirmation_stops_in_time(self):
        # 确认两帧后游戏又改成别的尺寸，再调一次后仍被改掉：按宽限时间停止，不等满总时限。
        desktop = self.scripted(SMALL, FULL_HD, lambda n: None, timeout=120.0)
        self.ctrl.check_device_error.side_effect = lambda: setattr(desktop, 'size', self.B)
        self.assertFalse(self.start())
        self.assert_stopped('调窗后.*客户区仍为 1600×900')
        self.assertEqual(len(desktop.resizes), 2)
        self.assertLess(desktop.now, 40)

    def test_size_changing_between_the_last_frame_and_the_final_check(self):
        for size, resize in ((SMALL, None), (SMALL, FULL_HD), (FULL_HD, None)):
            with self.subTest(size=size, resize=resize):
                desktop = self.scripted(size, resize, lambda n: None)
                changes = [self.B]
                self.ctrl.check_device_error.side_effect = lambda: (
                    setattr(desktop, 'size', changes.pop()) if changes else None)
                self.assertTrue(self.start(), self.error())
                if size == SMALL:
                    self.assert_two_frames_of(self.A if resize else self.B)
                    self.assertEqual(len(self.frames), 4)
                else:   # 没有调窗：不额外取帧，但新尺寸须重新稳定
                    self.assertEqual((self.approved[0].size, self.frames), (self.B, []))
                    self.assertGreaterEqual(desktop.now, .9)

    def test_no_request_never_starts_while_the_size_keeps_changing(self):
        desktop = self.build(self.A, timeout=10.0)
        wait = self.ctrl.exit_event.wait
        self.ctrl.exit_event.wait = lambda s: (
            wait(s), setattr(desktop, 'size', self.B if desktop.size == self.A else self.A))
        self.assertFalse(self.start())
        self.assert_stopped('超时')

    def test_unchanged_window_starts_after_exactly_two_frames(self):
        for resize in self.MODES:
            with self.subTest(resize=resize):
                self.scripted(SMALL, resize, lambda n: None)
                self.start()
                self.assert_two_frames_of(self.A)
                self.assertEqual(len(self.frames), 2)


class FrameCountRuleTest(unittest.TestCase):
    @unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
    def test_any_identity_or_size_change_restarts_the_count(self):
        from dataclasses import make_dataclass, replace
        Target = make_dataclass('Target', ('hwnd', 'pid', 'started', 'path', 'size'), frozen=True)
        first = Target(HWND, 7, 1.0, PATH, FULL_HD)
        for change in ({'hwnd': OTHER}, {'pid': 8}, {'started': 2.0}, {'path': 'x'}, {'size': (1600, 900)}):
            with self.subTest(change=change):
                sizing = StartupResize()
                sizing.resized(FULL_HD, 0.0, .4)

                def confirm(target):
                    window = SimpleNamespace(hwnd=target.hwnd, width=target.size[0], height=target.size[1])
                    return sizing.confirm(window, target, lambda: np.zeros((*target.size[::-1], 3), np.uint8))
                second = replace(first, **change)
                self.assertEqual([confirm(t) for t in (first, second, first, second, second)],
                                 [False, False, False, False, True])


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class FocusDuringResizeTest(StartHarness):
    def test_resize_wait_sends_nothing_and_input_layer_still_blocks(self):
        """调窗等待期间游戏在后台且被遮挡：不切前台、不创建输入；开始后由输入层拒绝。"""
        from src.daily_flow.window_retry import WindowTemporarilyBlocked
        desktop = self.build(SMALL, resize=FULL_HD)
        self.assertTrue(self.start(), self.error())   # 桩中没有切前台接口，创建输入会直接失败
        self.live.refresh_binding(self.manager.capture_method)
        driver = object.__new__(self.live.LiveInput)
        driver.identity, driver.target = self.live._selected, HWND
        driver.capture = self.manager.capture_method
        driver.capture.get_abs_cords = lambda x, y: (x, y)
        driver.hwnd_window = self.window
        self.window.top_hwnd = self.window.top_offset_x = self.window.top_offset_y = 0
        with self.assertRaisesRegex(WindowTemporarilyBlocked, '不在前台'):
            driver.check()
        desktop.foreground = HWND
        driver.check()
        with self.assertRaisesRegex(WindowTemporarilyBlocked, '遮挡'):
            driver._target_screen((100, 100))
        desktop.on_top = HWND
        self.assertEqual(driver._target_screen((100, 100)), (100, 100))


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class NativeCheckConfigTest(StartHarness):
    def test_native_size_check_is_set_for_the_host_window_only(self):
        from src.resolution import NATIVE_SUPPORTED_RESOLUTION
        self.build(FULL_HD)
        host = self.windows.game_config()
        self.assertNotIn('supported_resolution', host, '共享的基础配置不带尺寸限制')
        self.windows.configure(host)
        self.assertEqual(host['supported_resolution'], NATIVE_SUPPORTED_RESOLUTION)
        self.enterContext(patch.dict(sys.modules, {
            'src.child_session_runtime': module('src.child_session_runtime', install=lambda: None)}))
        child = {**self.windows.game_config(), 'child_session': {'resolution': FULL_HD}}
        self.windows.configure(child)
        self.assertNotIn('supported_resolution', child)


@unittest.skipIf(np is None, '需要 NumPy 与 OpenCV')
class SupportedWindowTest(StartHarness):
    SIZES = ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160))

    def test_supported_windows_start_unchanged(self):
        for size in self.SIZES:
            for scale in (1, 1.25, 1.5, 2):
                for titled in (False, True):
                    with self.subTest(size=size, scale=scale, titled=titled):
                        self.build(size, screen=(3840, 2160), scale=scale, titled=titled)
                        self.assertTrue(self.start(), self.error())
                        # 没有调窗也没有额外取帧，与原流程相同。
                        self.assertEqual(self.desktop.events, [('approve', HWND, size)])
                        self.assertEqual((self.notices(), self.alerts), ([], []))
                        self.assertGreaterEqual(self.desktop.now, .4)

    def test_requested_sizes_resize_client_at_each_dpi_scale(self):
        for size in self.SIZES:
            for scale in (1, 1.25, 1.5, 2):
                with self.subTest(size=size, scale=scale):
                    self.build(SMALL, resize=size, screen=(5120, 2880), scale=scale)
                    self.assertTrue(self.start(), self.error())
                    self.assertEqual(self.desktop.size, size)
                    self.assert_order(size)

    def test_request_equal_to_current_size_does_not_move_the_window(self):
        self.build(FULL_HD, resize=FULL_HD)
        self.assertTrue(self.start(), self.error())
        self.assertEqual(self.desktop.resizes, [])
        self.assertEqual(self.window._enforced_size, FULL_HD)

    def test_old_frames_after_a_no_op_request_still_stop(self):
        self.build(FULL_HD, resize=FULL_HD).frame_size = SMALL
        self.assertFalse(self.start())
        self.assert_stopped('截图尺寸')


if __name__ == '__main__':
    unittest.main()
