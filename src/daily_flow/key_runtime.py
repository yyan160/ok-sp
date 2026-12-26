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
    executor = task.executor
    event = getattr(executor, 'exit_event', None)
    if event is not None and event.is_set():
        raise RuntimeError('助手正在退出，已停止活动按键')
    if getattr(task, 'paused', False) or getattr(executor, 'paused', False):
        raise RuntimeError('活动已暂停，停止按键')
    executor.check_enabled(check_pause=False)
