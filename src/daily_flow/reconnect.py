"""只认整屏压暗后、画面中央转花下方的网络重连提示。"""
from contextlib import contextmanager
from contextvars import ContextVar
import re
from time import monotonic as wall_time

from src.daily_flow.ocr import read_region_words
from src.daily_flow.window_retry import INTERRUPTIONS


WAITING = '网络重新连接中，等它恢复'
RESUMED = '已恢复，重新核对画面'

# 只扣除当前执行线程的重连时间。按键时长、窗口租约、日期和截图时间仍用原时钟。
_spent = ContextVar('reconnect_seconds', default=0.)
_recoveries = ContextVar('reconnect_count', default=0)
_since = ContextVar('reconnect_since', default=None)
_holding = ContextVar('holding', default=False)


def task_clock(clock):
    """从本次启动起扣除等待，保留原时钟的起点。"""
    before = _spent.get()

    def now():
        start = _since.get()
        return (clock() if start is None else start) - (_spent.get() - before)
    return now


def monotonic():
    start = _since.get()
    return (wall_time() if start is None else start) - _spent.get()


def waiting():
    return _since.get() is not None


def recoveries():
    """取帧内部也可能等过重连。前后次数不同时，画面不能算连续。"""
    return _recoveries.get()


def recovered():
    """网络或截图恢复后，各入口都要重新积累连续画面。"""
    _recoveries.set(recoveries() + 1)


def offline():
    """到现在一共断线多少秒。任务时钟不含这段时间，画面上的东西却照常在变。"""
    return _spent.get()


class NetworkTimeout(RuntimeError):
    """网络重连超时。"""


class _Release(Exception):
    """先退出驱动的持键范围，再等网络。"""

    def __init__(self, resume):
        self.resume = resume


@contextmanager
def release_on_reconnect():
    """包住边走边看的一段输入。中断后由调用方重新看画面，不补按。"""
    token = _holding.set(True)
    try:
        yield
    except _Release as stop:
        _holding.set(False)  # 已经松键，等网络时再遇到旧帧可直接重取。
        stop.resume()
    finally:
        _holding.reset(token)


def after_release(resume):
    """持键中的取帧要先退出驱动，让它在 finally 里松键。"""
    if _holding.get():
        raise _Release(resume)
    return resume()


def wait_for_frame(task, capture, guard, *, clock=None):
    def probe():
        frame = capture()
        if not is_reconnecting(frame, task):
            return frame
    return wait(task, probe, guard, clock=clock)


def wait(task, probe, guard, *, clock=None):
    """probe 只读新画面，仍在重连时返回 None。每次等待最多 60 秒。"""
    clock = clock or wall_time
    return after_release(lambda: _wait(task, probe, guard, clock))


def remaining(task, elapsed):
    """实时提醒由框架逐帧调度，也按同一个上限停手。"""
    if elapsed >= 60:
        message = '网络一直在重新连接，已停下'
        INTERRUPTIONS.hard_stop = message
        task.info_set('网络', message)
        raise NetworkTimeout(message)
    return 60 - elapsed


def _wait(task, probe, guard, clock):
    start = clock()

    def check():
        guard()
        return remaining(task, clock() - start)

    token = _since.set(start)
    try:
        task.info_set('网络', WAITING)
        while True:
            task.sleep(min(.25, check()))
            check()
            frame = probe()
            check()
            if frame is not None:
                recovered()
                task.info_set('网络', RESUMED)
                return frame
    finally:
        _spent.set(_spent.get() + clock() - start)
        _since.reset(token)


class Reconnected(Exception):
    """提示已消失。放弃还没发出的点击，重新读图决定。"""


def is_reconnecting(frame, task):
    if not hasattr(frame, '__array_interface__') or not callable(getattr(task, 'ocr', None)):
        return False
    # 提示出来时整屏压暗，连牌面的白色也只有 80 上下；平时的牌桌最低也有 108。不够暗或没有亮字就不读字。
    import numpy as np
    sample = frame[::16, ::16, 1]
    # 先数亮点。只有分位点恰好落在明暗交界时才需要插值。
    bright = np.count_nonzero(sample > 100)
    limit = sample.size - 1 - int((sample.size - 1) * .97)
    if bright > limit or frame[618:666, 841:1079, 1].max() < 120:
        return False
    if bright == limit and np.percentile(sample, 97) > 100:
        return False
    words = read_region_words(frame, task, 841, 618, 1079, 666)
    # 末尾的省略号会读成冒号，或者读不出来。字要一个不差。
    return re.fullmatch(r'网络重新连接中\W*', ''.join(words)) is not None
