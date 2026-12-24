"""将窗口元数据查询限制在程序路径，不查询命令行。"""
import os
import threading
import time
import psutil
import win32process
import win32gui
import pywintypes
from src.wgc_compat import install as install_wgc_compat

install_wgc_compat()

from ok import DoNothingInteraction
from ok.util import win32_window


def image_path(hwnd):
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        path = psutil.Process(pid).exe()
        return os.path.basename(path), path, ''
    except (psutil.Error, OSError, ValueError, pywintypes.error):
        return '', '', ''


class 只读(DoNothingInteraction):
    def __init__(self, capture, hwnd_window):
        # Windows 设备管理器额外传入窗口，原生空交互只需要截图对象。
        super().__init__(capture)


class 地产前台键鼠(只读):
    _fresh_task = False

    def __init__(self, capture, hwnd_window=None):
        super().__init__(capture, hwnd_window)
        self.hwnd_window = hwnd_window

    def on_run(self):
        # OK 在入队与执行前均调用。只允许执行线程为新任务打开一次重连机会。
        from ok import og
        if og.executor.is_executor_thread():
            self._fresh_task = True

    def _new_input(self, driver):
        from ok import og
        initial, self._fresh_task = self._fresh_task, False
        from src.config import host_input_ready
        if not host_input_ready(getattr(og, 'device_manager', None)):
            from src.daily_flow.actions import refused
            raise refused('当前使用子会话，或切换截图方式尚未完成，未发送宿主输入。')
        capture = self.capture
        if (initial and not _capture_ready(capture, self.hwnd_window)
                and (capture is None or getattr(og, 'device_manager', None) is not None)):
            capture = ensure_capture()
            self.capture = capture
            self.hwnd_window = getattr(capture, 'hwnd_window', self.hwnd_window)
        return driver(capture, refresh=initial)

    def foreground_input(self):
        from src.estate_live import LiveInput
        return self._new_input(LiveInput)

    def estate_input(self):
        from src.estate_input import EstateInput
        return self._new_input(EstateInput)


def prepare_desktop():
    # 与 OK 初始化时采用相同的物理像素坐标，避免绑定后客户区尺寸变化。
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)


def focus_game(hwnd):
    import ctypes
    from contextlib import ExitStack

    import win32con
    import time

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    foreground = win32gui.GetForegroundWindow()
    if foreground == hwnd:
        return
    current = ctypes.windll.kernel32.GetCurrentThreadId()
    attach = ctypes.windll.user32.AttachThreadInput
    targets = {win32process.GetWindowThreadProcessId(window)[0]
               for window in (hwnd, foreground) if window}
    with ExitStack() as cleanup:
        for thread in targets - {current}:
            if attach(current, thread, True):
                cleanup.callback(attach, current, thread, False)
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except pywintypes.error:
            if win32gui.GetForegroundWindow() != hwnd:
                raise
    time.sleep(.1)
    if win32gui.GetForegroundWindow() != hwnd:
        raise RuntimeError('游戏未保持前台，已停止输入')


def configure(config):
    if config.get('child_session'):
        from src.child_session_runtime import install as install_child_session
        install_child_session()
    win32_window.get_exe_by_hwnd = image_path
    config['windows'].setdefault('interaction', [只读])
    if config.get('oksp_start_from_ui') and not config.get('child_session'):
        # 只用于宿主窗口。子会话有自己的尺寸核对，不能沿用这里的限制。
        from src.resolution import NATIVE_SUPPORTED_RESOLUTION
        config['supported_resolution'] = dict(NATIVE_SUPPORTED_RESOLUTION)


def connect_child_session():
    """--child-session：与普通入口相同的配置，另加子会话。OK 会把 ChildSession 列在 WGC 之后供切换。"""
    from src.config import child_session_config
    config = game_config()
    config['child_session'] = child_session_config()
    config['windows']['start_exe'] = True
    return config


def connect_game(*, diagnostics=False):
    from src.config import build_config, game_window, GAME_CLASS
    from src.estate_live import bind
    hwnd, title, exe, path = game_window(win32_window.find_all_visible_windows(), win32gui.GetClassName)
    if diagnostics:
        return build_config(exe, GAME_CLASS, title, diagnostics=True)
    bind(hwnd, title, path, win32process.GetWindowThreadProcessId(hwnd)[1])
    config = build_config(exe, GAME_CLASS, title)
    config['windows'].update(capture_method=['WGC'], interaction=[地产前台键鼠])
    return config


def game_config(*, diagnostics=False):
    from src.config import build_config, GAME_CLASS, GAME_EXE, GAME_TITLE_RE
    config = build_config(GAME_EXE, GAME_CLASS, GAME_TITLE_RE, diagnostics=diagnostics)
    if not diagnostics:
        config['windows'].update(capture_method=['WGC'], interaction=[地产前台键鼠])
        config.update(game_name='白银之城', start_timeout=120, oksp_start_from_ui=True)
    return config


def _capture_ready(capture, hwnd_window=None):
    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
    if not isinstance(capture, WindowsGraphicsCaptureMethod):
        return False
    try:
        if not capture.connected():
            return False
        window = getattr(capture, 'hwnd_window', None)
        if window is None or not getattr(window, 'exists', False) or not getattr(window, 'hwnd', 0):
            return False
        if hwnd_window is not None and window is not hwnd_window:
            return False
        hwnd = window.hwnd
        return getattr(capture, 'capture_hwnd', 0) in (0, hwnd)
    except Exception:
        return False


def _find_game():
    from src.config import game_window
    try:
        return game_window(win32_window.find_all_visible_windows(), win32gui.GetClassName)
    except RuntimeError as exc:
        raise RuntimeError('未找到白银之城。请先打开游戏并保持窗口可见，然后重新运行任务。') from exc


def ensure_capture(timeout=6.0):
    """新任务开始前同步确认 WGC 已连上当前游戏窗口。"""
    from ok import og
    dm = getattr(og, 'device_manager', None)
    if dm is None:
        raise RuntimeError('设备管理器尚未就绪，请稍后重新运行任务。')
    hwnd_window = getattr(dm, 'hwnd_window', None)
    capture = getattr(dm, 'capture_method', None)
    if _capture_ready(capture, hwnd_window):
        return capture
    hwnd = _find_game()[0]
    _clear_stale_selected(dm)
    try:
        dm.refresh()
    except Exception:
        pass
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        hwnd_window = getattr(dm, 'hwnd_window', None)
        capture = getattr(dm, 'capture_method', None)
        if (_capture_ready(capture, hwnd_window)
                and getattr(hwnd_window, 'hwnd', 0) == hwnd):
            return capture
        time.sleep(0.05)
    _find_game()
    raise RuntimeError('已找到游戏窗口，但 WGC 截图尚未连接成功。请确认游戏窗口可见且未最小化，然后重新运行任务。')


_auto_lock = threading.Lock()
_auto_timer = None
_auto_last_request = 0.0
_hook_installed = False


def _task_running():
    from ok import og
    executor = getattr(og, 'executor', None)
    controller = getattr(getattr(og, 'app', None), 'start_controller', None)
    if getattr(controller, 'starting', False):
        return True
    if executor is None:
        return False
    return (getattr(executor, 'current_task', None) is not None
            or getattr(executor, 'current_job', None) is not None)


def _clear_stale_selected(dm):
    config = getattr(dm, 'config', None)
    if not (hasattr(config, 'get') and hasattr(config, '__setitem__')):
        return
    hwnd = config.get('selected_hwnd')
    valid_int = isinstance(hwnd, int) and not isinstance(hwnd, bool)
    if hwnd is None or not valid_int or (hwnd and not win32gui.IsWindow(hwnd)):
        config['selected_hwnd'] = 0


def _use_child_backend(dm):
    from src.config import child_selected
    if getattr(dm, '_ok_switch_failed', False) is True:
        raise RuntimeError('切换截图方式失败。请在连接面板点刷新重试，或换一种截图方式。')
    return child_selected(dm)


def _maybe_auto_connect():
    from ok import og
    exit_event = getattr(og, 'exit_event', None)
    if exit_event is not None and exit_event.is_set():
        return
    dm = getattr(og, 'device_manager', None)
    if dm is None or _use_child_backend(dm):
        return
    hwnd_window = getattr(dm, 'hwnd_window', None)
    if (hwnd_window is None or not getattr(hwnd_window, 'exists', False)
            or not getattr(hwnd_window, 'hwnd', 0)):
        return
    if _capture_ready(getattr(dm, 'capture_method', None), hwnd_window):
        return
    if _task_running():
        return
    global _auto_last_request
    with _auto_lock:
        now = time.monotonic()
        if now - _auto_last_request < 2.0:
            return
        _auto_last_request = now
    _clear_stale_selected(dm)
    try:
        dm.refresh()
    except Exception:
        pass


def _auto_worker():
    global _auto_timer
    try:
        _maybe_auto_connect()
    except Exception:
        pass
    finally:
        with _auto_lock:
            _auto_timer = None


def _schedule_auto_connect(*_args):
    global _auto_timer
    try:
        from ok import og
        exit_event = getattr(og, 'exit_event', None)
        if exit_event is not None and exit_event.is_set():
            return
        with _auto_lock:
            if _auto_timer is not None:
                return
            timer = threading.Timer(0.25, _auto_worker)
            timer.daemon = True
            _auto_timer = timer
            timer.start()
    except Exception:
        pass


def install_auto_connect():
    """主窗口显示后监听窗口变化，游戏启动时自动刷新并建立 WGC。"""
    global _hook_installed
    if _hook_installed:
        return
    try:
        from ok.core.events import communicate
        communicate.window.connect(_schedule_auto_connect)
        _hook_installed = True
    except Exception:
        return
    try:
        from ok import og
        dm = getattr(og, 'device_manager', None)
        if dm is not None:
            _clear_stale_selected(dm)
    except Exception:
        pass
    _schedule_auto_connect()


def _visible_game():
    from src.config import game_window
    return game_window(win32_window.find_all_visible_windows(), win32gui.GetClassName, allow_missing=True)


def _start_lock():
    from pathlib import Path
    from PySide6.QtCore import QLockFile, QStandardPaths
    path = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.TempLocation))
    lock = QLockFile(str(path / 'ok-sp-taptap-754910.lock'))
    lock.setStaleLockTime(0)
    return lock


def _f10_pressed():
    """F10 是独立于 OK 可配置 Start/Stop 热键的紧急停止。"""
    import win32api
    return bool(win32api.GetAsyncKeyState(0x79) & 0x8000)


AFTER_PLAY_SECONDS = 60.0  # 点击「开始游戏」后至少再等这么久，只会延长一次
HINT_SECONDS = {'missing': 15.0, 'running': 30.0, 'no_effect': 10.0, 'after_background': 10.0, 'after_covered': 10.0}  # 持续多久才提示，默认 5 秒；打开启动器和加载游戏本身较慢


def _start_game_device(controller, *, initial_refresh_done=False):
    """OK 开始按钮的 Windows 启动步骤。任何交互任务仍由原控制器排队。"""
    from PySide6.QtCore import QStandardPaths
    from ok import og
    from ok.core.events import communicate
    from src.estate_live import AspectMismatch, Window, approve_start
    from pynput import keyboard
    from src.game_start import (LauncherPlay, StartError, StartLog, _error_name, check_launch_install, is_admin,
                                request_start)
    from src.config import VERSION
    from src.resolution import RESIZE_TO, supported_size, unsupported_reason
    from src.startup_resize import (BLOCKED, READY, RESIZE, StartupResize, auto_resize_enabled,
                                    release_enforced_size, requested_size)

    manager = og.device_manager
    locked = False
    lock = None
    play = None
    game_path = None
    sizing = None
    explained = False
    confirmed = None
    previous = None
    stable_since = 0.0
    next_refresh = 0.0
    reason = '未找到游戏窗口。若未自动开始或遇到登录、更新，请在官方启动器继续。'
    deadline = time.monotonic() + controller.start_timeout
    hint, hint_since, hinted = None, 0.0, set()

    emergency_stop = threading.Event()
    listener = None
    stop_requested = False
    log = StartLog()
    stopped_by = ''  # 停止来源，只记第一个
    handed = None    # 已允许开始任务的窗口

    def watch_f10(message, key):
        # 仅记录 F10 按下，松开不清除。跳过 pynput 的键名转换，不拦截系统按键。
        if message in (0x100, 0x104) and key.vkCode == 0x79:
            emergency_stop.set()
        return False

    def cancelled():
        nonlocal stop_requested, stopped_by
        if stop_requested:
            return True
        if controller.exit_event.is_set():
            stopped_by = stopped_by or '程序退出'
            return True
        if controller._cancelled():
            stopped_by = stopped_by or '用户取消'
            return True
        if _f10_pressed() or emergency_stop.is_set():  # 最后看锁存，查询按键期间的短按也算
            stop_requested = True
            stopped_by = stopped_by or 'F10'
            # 取消整次等待并丢弃排队任务；_cancelled() 负责发出结束启动状态的通知。
            controller.cancel_start()
            controller._cancelled()
            return True
        return False

    def verify_client(match):
        nonlocal confirmed, reason
        if not match:
            return None
        check_launch_install(game_path, match[3])
        changed = '游戏客户端已变化，已取消本次启动。请确认窗口后重新点击开始。'
        if confirmed and (match[0], match[3]) != (confirmed.hwnd, confirmed.path):
            raise StartError(changed, '游戏客户端已变化')
        try:
            target = Window.identify(match[0])
        except AspectMismatch as exc:
            target = exc.window  # 身份已核实，只是比例不符：可以调窗
        except (RuntimeError, OSError, psutil.Error, pywintypes.error) as exc:
            reason = str(exc)
            return None
        if confirmed and (target.pid, target.started, target.path) != (
                confirmed.pid, confirmed.started, confirmed.path):
            raise StartError(changed, '游戏客户端已变化')
        if (target.title, target.path) != (match[1], match[3]):
            return None
        # 短暂失联和尺寸变化只重置稳定计时，不解除本次启动的绑定。尺寸不受支持的可能是启动初期的
        # 临时窗口，调窗前不绑定；被正式窗口替换后重新核实。
        if confirmed is None and supported_size(target.size):
            confirmed = target
        return target

    def resize_client(target, window):
        """只调整刚核实过的窗口。开始调整后换窗一律停止。"""
        nonlocal confirmed, reason
        if cancelled():
            return
        if verify_client(_visible_game()) != target or window.hwnd != target.hwnd:
            reason = '窗口身份已变化，等待再次核验。'
            return
        if cancelled() or time.monotonic() >= deadline:  # 核对窗口期间也可能按下 F10、取消或到时限
            return
        confirmed = target
        if sizing.requested is not None:
            controller.resize_to_requested_size()
            release_enforced_size(window)  # 保持线程不核实身份，等允许开始时再开启
        else:
            window.try_resize_to(list(RESIZE_TO))
        current = verify_client(_visible_game())
        if current is None:
            raise StartError('调窗后无法确认游戏窗口，请重新点击开始。', '调窗后游戏窗口消失')
        sizing.resized(current.size, time.monotonic(), stable_for)

    def log_stop():
        called = f'已{play.verb}' if play and play.attempted else '未调用'
        skipped = f'；省略重复 {log.skipped} 行' if log.skipped else ''
        log.write(f'停止，来源：{stopped_by or "未知"}；最后阶段：{log.last}；「开始游戏」{called}{skipped}')

    def find_window():
        try:
            return _visible_game()
        except RuntimeError as exc:
            raise StartError(str(exc), '有多个游戏窗口') from exc

    def notify(message):
        communicate.notification.emit(message, '白银之城启动', False, True, 'start', None, None)

    def follow_launcher(now):
        """游戏窗口出现前检查启动器，最多调用一次「开始游戏」；同一原因持续几秒时提示一次。"""
        nonlocal reason, deadline, hint, hint_since
        result = play.poll(lambda: cancelled() or time.monotonic() >= deadline)
        if result:
            controller._oksp_last_play = time.monotonic()
            deadline = max(deadline, time.monotonic() + AFTER_PLAY_SECONDS)
            notify({'invoked': '已调用官方「开始游戏」，等待游戏窗口。',
                    'uncertain': '无法确认「开始游戏」的回执，未重复点击。请检查官方启动器。'}[result])
        reason = play.reason
        if play.hint != hint:
            hint, hint_since = play.hint, now
        elif hint and hint not in hinted and now - hint_since >= HINT_SECONDS.get(hint[0], 5.0):
            hinted.add(hint)
            notify(reason)

    def dispatch(path, **options):
        nonlocal stopped_by
        if time.monotonic() >= deadline:
            stopped_by = '超时'
            raise RuntimeError('等待白银之城超时，未打开启动器。')
        if cancelled():
            return False
        os.startfile(str(path), **options)
        controller._oksp_last_launch = time.monotonic()
        return True

    try:
        if cancelled():
            return False
        listener = keyboard.Listener(win32_event_filter=watch_f10)
        listener.start()
        listener.wait()
        log(f'开始（助手 {VERSION}，以管理员身份运行：{is_admin()}）')  # 监听就绪后才做，期间的短按不会漏掉
        release_enforced_size(getattr(manager, 'hwnd_window', None))  # 上次开始留下的尺寸保持
        original = find_window()
        sizing = StartupResize(requested_size(og), lambda: auto_resize_enabled(og), launched=original is None)
        match = original
        if original is None:
            lock = _start_lock()
            locked = lock.tryLock(0)
            if not locked:
                raise StartError('另一个助手正在等待白银之城，未重复启动。', '另一个助手正在启动游戏')
            match = find_window()
            if match is None and not cancelled():
                game_path = manager.config.get('pc_full_path')
                play = LauncherPlay(not_before=getattr(controller, '_oksp_last_play', -999.0) + 20,
                                    game_path=game_path, log=log)
                if time.monotonic() - getattr(controller, '_oksp_last_launch', -999.0) < 20:
                    message = '已发送启动请求，正在等待，未重复启动。'
                    log('20 秒内请求过打开启动器，没有重复')
                elif play.already_open():
                    message = '官方启动器已打开。'
                    log('启动器已打开，没有重复拉起')
                else:
                    log('正在打开启动器')
                    desktop = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation)
                    message = request_start(
                        desktop, lambda: psutil.process_iter(['name']), dispatch,
                        game_path=game_path,
                        open_launcher=lambda path: dispatch(path, cwd=str(path.parent)),
                    )
                    log('已请求打开启动器' if getattr(controller, '_oksp_last_launch', -999.0) >= log.began
                        else '启动器或游戏进程已在运行，没有重复拉起')
                notify(message + '会尝试点击前台官方启动器的「开始游戏」，不处理登录或更新。')

        if match:
            verify_client(match)
        stable_for = .4 if original else controller.window_stable_seconds
        while not cancelled():
            now = time.monotonic()
            if now >= deadline:
                stopped_by = '超时'
                raise RuntimeError(f'等待白银之城超时，未运行任务。{reason}')
            try:
                sizing.check_deadline(now)
            except RuntimeError as exc:
                raise StartError(str(exc), '调窗后未能确认尺寸') from exc
            match = find_window()
            if not match and play and confirmed is None:
                follow_launcher(now)
            elif not match and confirmed is not None:
                reason = '游戏窗口出现后又消失了。请确认游戏没有关闭或最小化。'
                log('游戏窗口出现后又消失')
            target = verify_client(match)
            if match and target is None:
                log('已出现游戏窗口，但身份核验未通过')
            if target is None:
                previous = None  # 再次出现时按变化处理，重新稳定并重新计帧
            elif target != previous:
                previous, stable_since = target, now
                sizing.interrupted()
                log('已出现游戏窗口，等待稳定')
                reason = unsupported_reason(target.size) or reason
            elif now - stable_since < stable_for:
                pass
            elif (step := sizing.plan(target.size, now, stable_for)) != READY and sizing.unsettled(
                    target.size, now - stable_since, controller.window_stable_seconds, time.time() - target.started):
                reason = '等待游戏启动完成、窗口稳定后再处理尺寸。'
                log('窗口尺寸不受支持，等待稳定后处理')
            elif step == BLOCKED:
                reason = sizing.reason
                log('窗口尺寸不受支持，没有调整')
                if sizing.requested is None and not explained:
                    explained = True
                    notify(reason)
            else:
                window = getattr(manager, 'hwnd_window', None)
                capture = getattr(manager, 'capture_method', None)
                if (getattr(window, 'hwnd', 0) == target.hwnd
                        and getattr(window, 'pos_valid', False)
                        and _capture_ready(capture, window)):
                    if step == RESIZE and sizing.window_agrees(window, target):
                        resize_client(target, window)
                        previous = None
                        log('已调整窗口尺寸，等待核对')
                    elif step == RESIZE or not sizing.confirm(
                            window, target, lambda: capture.get_frame(busy_wait=1)):
                        reason = sizing.reason
                        log('WGC 已就绪，等待连续新帧')
                    else:
                        # 取帧和设备检查都可能要几秒，原生设备检查还可能移动窗口。停止和超时由循环开头处理。
                        if cancelled() or time.monotonic() >= deadline:
                            continue
                        error = controller.check_device_error()
                        if cancelled() or time.monotonic() >= deadline:
                            continue
                        if not error:
                            log('画面已确认，准备交回任务')  # 日志须在最后核对之前写
                            current_window = getattr(manager, 'hwnd_window', None)
                            if (getattr(current_window, 'hwnd', 0) == target.hwnd
                                    and _capture_ready(getattr(manager, 'capture_method', None), current_window)
                                    and verify_client(find_window()) == target):
                                if time.monotonic() >= deadline:
                                    stopped_by = '超时'
                                    raise RuntimeError('等待白银之城超时，未运行任务。')
                                # 从这里到 approve_start 之间不能再加日志、提示或窗口查询。
                                if cancelled():
                                    return False
                                if sizing.requested is not None:
                                    current_window.enforce_size(sizing.requested)
                                approve_start(target)
                                communicate.starting_emulator.emit(True, None, 0)
                                handed = current_window
                                break
                        reason = error or '窗口身份已变化，等待再次核验。'
                        log('画面已确认，但设备检查未通过' if error else '画面已确认，但窗口身份有变化')
                        sizing.interrupted(reason)
                else:
                    reason = '已找到游戏窗口，等待 WGC。请保持窗口可见且未最小化。'
                    log('已出现游戏窗口，等待 WGC 就绪')
                    sizing.interrupted(reason)
                    if now >= next_refresh:
                        _clear_stale_selected(manager)
                        manager.do_refresh(True)
                        next_refresh = now + 1.0
            communicate.starting_emulator.emit(False, None, max(0, int(deadline - now)))
            controller.exit_event.wait(min(.25, max(0, deadline - time.monotonic())))
        if handed is None:
            return False
    except (RuntimeError, ValueError, OSError, psutil.Error, pywintypes.error) as exc:
        if not cancelled():
            stopped_by = stopped_by or f'出错（{getattr(exc, "why", None) or _error_name(exc)}）'
            controller.cancel_start()  # OK 在这里写 cancel_start requested，超时和出错也会写，不代表玩家取消
            communicate.starting_emulator.emit(True, str(exc), 0)
        return False
    finally:
        try:
            if locked:
                lock.unlock()
        finally:
            if listener is not None:
                listener.stop()  # 放在最后，之前的短按都还能锁存
        if handed is None:
            log_stop()
    # 发出完成通知、解锁和停止监听期间也可能按下 F10 或取消。返回 True 后 OK 才会让任务开始。
    if cancelled():
        approve_start(None)
        release_enforced_size(handed)
        log_stop()
        return False
    return True


def install_game_start(app):
    """只为正常 GUI 运行替换此实例的启动步骤，不改 OK 包或诊断入口。"""
    from functools import partial
    if not app or not app.config.get('oksp_start_from_ui'):
        return
    controller = app.start_controller
    if getattr(controller, '_oksp_ui_start', False):
        return
    if app.config.get('child_session'):
        native_start = controller.start_device

        def start_device(initial_refresh_done=False):
            from ok import og
            if _use_child_backend(og.device_manager):
                return native_start(initial_refresh_done=initial_refresh_done)
            return _start_game_device(controller, initial_refresh_done=initial_refresh_done)

        controller.start_device = start_device
    else:
        controller.start_device = partial(_start_game_device, controller)
    controller.start_exe = True  # 保留 OK 的等待/排队分支，不启用原生直接启动 EXE。
    controller._oksp_ui_start = True


def choose(tools=False):
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
    app = QApplication([])
    app.setWindowIcon(QIcon('assets/ok-sp.ico'))
    errors = (ValueError, RuntimeError, OSError, psutil.Error, pywintypes.error)
    message = '离线工具和独立测试窗口不会操作游戏。'
    if not tools:
        try:
            config = connect_game()
        except errors as exc:
            message = str(exc)
        else:
            app.shutdown()
            return config

    dialog = QDialog()
    dialog.setWindowTitle('ok-sp助手 · 本地工具' if tools else 'ok-sp助手 · 等待游戏窗口')
    layout = QVBoxLayout(dialog)
    layout.setContentsMargins(24, 20, 24, 20)
    status = QLabel(message)
    status.setMinimumWidth(440)
    status.setWordWrap(True)
    layout.addWidget(status)
    row = QHBoxLayout()
    layout.addLayout(row)
    result = None

    def run(factory):
        nonlocal result
        try:
            result = factory()
        except errors as exc:
            status.setText(str(exc))
            return
        dialog.accept()

    def show_offline():
        from src.offline import OfflineDialog
        viewer = OfflineDialog(dialog)
        viewer.exec()
        viewer.deleteLater()

    after_check = []

    def show_check():
        # 只读自检；模态期间等待窗口暂停轮询连接（见 poll），关闭后重新计算等待时限。
        from src.connection_check import show_dialog
        check = show_dialog(dialog)
        check.exec()
        check.deleteLater()
        for hook in after_check:
            hook()

    from src.estate_local import launch
    check = QPushButton('连接自检（只读）')
    check.setAutoDefault(False)
    check.clicked.connect(show_check)
    row.addWidget(check)
    if tools:
        diagnostics = QPushButton('窗口诊断（只读）')
        diagnostics.clicked.connect(lambda: run(lambda: connect_game(diagnostics=True)))
        row.addWidget(diagnostics)
    for label, action in [('离线截图…', show_offline), ('自动地产 · 独立窗口', lambda: run(launch))]:
        button = QPushButton(label)
        button.clicked.connect(action)
        row.addWidget(button)
    if not tools:
        from PySide6.QtCore import QElapsedTimer, QStandardPaths, QTimer, QUrl
        from PySide6.QtGui import QDesktopServices
        from src.game_start import request_start

        start = QPushButton('启动游戏（TapTap）')
        start.setAutoDefault(False)
        row.addWidget(start)
        timer = QTimer(dialog)
        elapsed = QElapsedTimer()
        lock = _start_lock()

        def poll():
            if app.activeModalWidget() not in (dialog, None):
                return
            if elapsed.elapsed() >= 120000:
                timer.stop()
                status.setText('等待游戏窗口超时，未重复启动。请先完成登录或更新，再点「重试连接」。')
                return
            try:
                config = connect_game()
            except errors:
                return
            timer.stop()
            run(lambda: config)

        def start_game():
            if not start.isEnabled():
                return
            start.setEnabled(False)
            try:
                if not lock.tryLock(0):
                    raise RuntimeError('已有助手正在等待游戏或无法取得启动锁，请手动连接。')
                message = request_start(
                    QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DesktopLocation),
                    psutil.process_iter(['name']),
                    lambda url: QDesktopServices.openUrl(QUrl(url)))
            except errors as exc:
                status.setText(str(exc))
                return
            status.setText(message + '正在等待窗口。登录、验证码和更新请手动完成。')
            elapsed.start()
            timer.start(1500)

        timer.timeout.connect(poll)
        after_check.append(lambda: elapsed.restart() if timer.isActive() else None)
        start.clicked.connect(start_game)

        def finish_wait():
            timer.stop()
            if lock.isLocked():
                lock.unlock()

        dialog.finished.connect(finish_wait)
        retry = QPushButton('重试连接')
        retry.clicked.connect(lambda: run(connect_game))
        retry.setDefault(True)
        row.addWidget(retry)
    dialog.exec()
    app.shutdown()
    return result
