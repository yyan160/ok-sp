"""定时请求只交给本目录的普通桌面。占用或画面不明时不排队。"""
import ctypes
from datetime import datetime
import hashlib
import os
import tempfile
from time import monotonic, sleep

from src import daily_timer as timer

BUSY = '已有任务在运行、排队或占用游戏。'
UNCLEAR = '没有确认游戏在空闲的大世界或主菜单。'
LOCKED = '屏幕已锁定或无法确认桌面。'
TOUCHED = '最近有人操作键盘或鼠标。'
QUIET = 10         # 这么多秒没有键鼠操作才接手
PATIENCE = 60      # 有人在操作时最多等这么多秒，等不到就跳过这一天


def record(reason='', window=None):
    text = '定时未开始一键日常，' + reason if reason else '已请求开始一键日常。'
    try:
        timer.LOG.parent.mkdir(exist_ok=True)
        with timer.LOG.open('a', encoding='utf-8') as stream:
            stream.write(f'{datetime.now():%Y-%m-%d %H:%M} {text}\n')
    except OSError:
        pass
    if reason and window is not None:
        from ok.ui.qt.kit import show_toast
        show_toast(window, text, tone='warning')


def _event_name():
    return 'Local\\ok-sp-daily-' + hashlib.sha256(os.getcwd().casefold().encode()).hexdigest()


def _take_or_forward():
    """与 OK 3.0.26 使用同一把锁。只尝试一次，不能走 check_mutex 结束旧进程的分支。"""
    from ok.util import process

    key = hashlib.md5(os.getcwd().encode()).hexdigest()
    handle = process._try_create_instance_lock(key)
    if handle is not None:
        owner = os.path.join(tempfile.gettempdir(), f'ok-script-{key}.pid')
        process._retain_mutex(handle, owner, gui=True)
        return True
    import win32event
    try:
        event = win32event.OpenEvent(2, False, _event_name())
        win32event.SetEvent(event)
    except Exception:
        record('助手已打开，当前窗口不能接收定时请求。')
    return False


def prepare(args):
    if (args != timer.ARGS.split() or os.getenv('OK_SP_GAME_EXE', '').strip()
            or not os.getcwd().isascii()):
        record('请检查助手的安装目录和定时任务参数。')
        return
    if not ctypes.windll.shell32.IsUserAnAdmin():
        record(timer.DENIED)
        return
    if _take_or_forward():
        state = timer.request('due')
        if state.due:
            return state.due
        record(state.text)


def unlocked():
    # 只读输入桌面的名字，不切换桌面。
    user = ctypes.windll.user32
    user.OpenInputDesktop.restype = ctypes.c_void_p
    handle = user.OpenInputDesktop(0, False, 1)  # DESKTOP_READOBJECTS
    if not handle:
        return False
    desktop = ctypes.c_void_p(handle)
    try:
        name = ctypes.create_unicode_buffer(256)
        size = ctypes.c_ulong()
        ok = user.GetUserObjectInformationW(desktop, 2, name, ctypes.sizeof(name), ctypes.byref(size))
        return bool(ok and name.value.casefold() == 'default')
    finally:
        user.CloseDesktop(desktop)


def game_reason(task):
    from src import game_start, windows
    from src.daily_flow.frame_gate import FrameGate
    from src.daily_flow.modules import combat, fight_icon

    match = windows._visible_game()
    if not match:
        return UNCLEAR if game_start._game_process_present() else ''
    target = windows._identify(match)
    capture = windows.ensure_capture()
    gate = FrameGate()
    previous = None
    for _ in range(2):
        window = capture.hwnd_window
        if window.hwnd != target.hwnd or not window.is_foreground():
            return '游戏不在前台，未接管窗口。'
        # 普通 get_frame 会向框架报告尺寸，可能触发调窗。这里仅取帧。
        raw = capture.get_frame_for_probe(1)
        if raw is None:
            return UNCLEAR
        frame = gate.accept(raw[:, :, :3], client_size=target.size)
        player = combat.Player(untimed=True)
        hit = combat.frame_hit(frame, task.executor.feature_set)
        if fight_icon.visible(frame) or player.step(frame, task, hit)['page'] != 'unknown' or player.clock:
            return '游戏可能正在战斗。'
        page = task.main_page(frame)
        if not page or previous and previous != page:
            return UNCLEAR
        previous = page
    if windows._identify(windows._visible_game()) != target or not window.is_foreground():
        return UNCLEAR
    return ''


def reason(runtime):
    from src.daily_flow.player_input import player_idle
    from src.start_queue import busy

    executor = runtime.task_executor
    controller = runtime.app.start_controller

    def blocked():
        if (controller.starting or executor.exclusive_owner is not None
                or executor.onetime_task_queue or busy(executor)):
            return BUSY
        if not unlocked():
            return LOCKED
        if player_idle() < QUIET:
            return TOUCHED
        return ''

    try:
        if problem := blocked():
            return problem
        task = runtime.get_onetime_task(timer.TASK)
        if task.first_run_alert and not task.config.get('_first_run_alert'):
            return '请先手动运行一次一键日常，确认首次提示。'
        return game_reason(task) or blocked()
    except Exception:
        return UNCLEAR


def closed_reason(runtime):
    """助手原来没开、到点才打开时用。和窗口已经开着时一样，刚好有人碰过键鼠就先等等，最多一分钟。"""
    until = monotonic() + PATIENCE
    while (problem := reason(runtime)) == TOUCHED and monotonic() < until:
        sleep(2)
    return problem


def start_open(runtime, window, state):
    if not state.due:
        return record(state.text, window)
    if runtime.config.get('oksp_timer_trigger') == state.due:
        return record('已经收到过本次定时请求。', window)
    runtime.config['oksp_timer_trigger'] = state.due
    begin(runtime, window, monotonic() + PATIENCE)


def look_again(window, action):
    from PySide6.QtCore import QTimer
    QTimer.singleShot(2000, window, action)      # 窗口关了就不再看


def begin(runtime, window, until):
    """能开就开。刚好有人碰了一下键鼠时先等等，不因此错过一整天；游戏开着时系统每 50 秒也会记一次输入。"""
    problem = reason(runtime)
    if problem == TOUCHED and monotonic() < until:
        return look_again(window, lambda: begin(runtime, window, until))
    if problem:
        return record(problem, window)
    try:
        runtime.app.start_controller.start(runtime.get_onetime_task(timer.TASK))
    except Exception:
        return record('当前窗口未能启动任务，请检查助手日志。', window)
    record()


def listen(runtime):
    """Windows 事件只传递一次提醒。收到时重新查本用户的计划，不接受外部任务名或设置。"""
    import win32event
    from PySide6.QtCore import QTimer

    try:
        event = win32event.CreateEvent(None, False, False, _event_name())
    except Exception:
        record('当前窗口不能接收定时请求。')
        return

    def poll():
        if win32event.WaitForSingleObject(event, 0) == 0:
            window = runtime.app.main_window
            timer.run_request(window, 'due', '', lambda state: start_open(runtime, window, state))

    watch = QTimer(runtime.app.app, interval=1000)
    watch.timeout.connect(poll)
    watch.start()
