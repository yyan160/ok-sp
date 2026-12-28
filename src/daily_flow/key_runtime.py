"""持键生命周期与非阻塞停止检查，供各任务复用。"""
from contextlib import ExitStack
from functools import wraps
from time import monotonic, sleep


def one_action(method):
    """标在驱动的每一种输入上：从第一次核对到松开都算正在操作，见各驱动的 busy。

    中途的 guard、release_when 会取新画面。那时光标已经挪到目标上，或正按着键，不能再插进别的输入。"""
    @wraps(method)
    def run(self, *args, **kwargs):
        outer, self.acting = getattr(self, 'acting', False), True
        try:
            return method(self, *args, **kwargs)
        finally:
            self.acting = outer
    return run


TAP_DURING_HOLD_KEYS = ("f", "1", "2", "3")
# 并发点按会用到的全部按键（F/1/2/3）及鼠标左/右/中键。前台点按前只要其中
# 任意一个被玩家物理按住就必须拒绝，不能只查本次要点的那个键。
ACTIVITY_TAP_VKS = (70, 49, 50, 51, 1, 2, 4)
TAP_DURING_HOLD_SECONDS = .06


def check_activity_tap(key, down_time=.06):
    """长按 W+Shift 期间点按的并发键约定（大世界与子会话驱动共用）。"""
    if key not in TAP_DURING_HOLD_KEYS or down_time != TAP_DURING_HOLD_SECONDS:
        raise RuntimeError("不支持的并发活动点按")


def activity_tap_during_hold(controller, key, guard, *, down_time=.06, before_press=None):
    """自己在长按期间点按一个独立键：共用按键许可并逐次 guard，按下后必定回收。

    before_press 由驱动在第一次 guard 之后、接触输入设备之前执行，用于仍按
    平台约定核对物理按键/前台窗口；拒绝时不能登记按下，也不能发送任何输入。
    """
    check_activity_tap(key, down_time)
    guard()
    if before_press is not None:
        before_press()
    hold_keys(controller, (key,), down_time, guard)


def hold_keys(controller, keys, seconds, guard, release_when=None):
    # 释放不要求窗口仍在前台。某一键释放异常也要继续释放其余键。
    with ExitStack() as held:
        for key in keys:
            guard()
            control, code = controller(key)
            held.callback(control.release, code)
            control.press(code)
        end = monotonic() + seconds
        while monotonic() < end:
            guard()
            if release_when and release_when():
                break
            sleep(min(.005 if release_when else .025, max(0, end-monotonic())))


def check_key_runtime(task):
    # OK 的 check_enabled() 默认会等暂停结束，持键期间必须使用非阻塞检查。
    # 松手后的 F10 也要停：小窗记下的是这一轮，不是此刻还按着没有。
    from src.daily_flow.player_input import check_f10
    check_f10(task)
    executor = task.executor
    event = getattr(executor, 'exit_event', None)
    if event is not None and event.is_set():
        raise RuntimeError('助手正在退出，已停止活动按键')
    if getattr(task, 'paused', False) or getattr(executor, 'paused', False):
        raise RuntimeError('活动已暂停，停止按键')
    executor.check_enabled(check_pause=False)
