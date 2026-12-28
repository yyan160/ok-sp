"""只在看见加载画面时暂停当前步骤的计时。"""
import re

from src.daily_flow.reconnect import monotonic
from src.daily_flow.window_retry import hard_stop

LIMIT = 120
LOAD_TIMEOUT = f'游戏加载超过 {LIMIT} 秒，已停下'


def loading_percent(frame, task):
    """右下角金环和环内的百分比都要认出。进度可以一直不动。"""
    if not hasattr(frame, '__array_interface__'):
        return None
    b, g, r = frame[955:1016, 1819:1880, :3].astype('int16').transpose(2, 0, 1)
    y, x = ((r > 170) & (g > 140) & (r-b > 25)).nonzero()
    radius2 = (x-30)**2 + (y-30)**2
    ring = ((radius2 >= 20**2) & (radius2 <= 27**2)).sum()
    if ring < 300 or len(x)-ring > 160:
        return None
    rows = task.executor.ocr_lib('default').ocr(frame[975:996, 1829:1870, :3], det=False)[0]
    if rows and len(rows) == 1 and rows[0][1] >= .9 and re.fullmatch(r'(100|[1-9]?[0-9])%', rows[0][0]):
        return rows[0][0]


class Loading:
    """一次等待共用 120 秒，进度暂时读不出也不重新计时。"""

    def __init__(self, task, clock=monotonic):
        self.task, self.clock = task, clock
        self.reset()

    def reset(self):
        """只在下一步开始时重置。"""
        self.since, self.spent, self.delay = None, 0., 0.

    def now(self):
        return (self.clock() if self.since is None else self.since) - self.spent

    def wait(self, percent):
        """返回 True 时交回原循环检查停止条件、取新帧。恢复首帧的 delay 是这次加载用时。"""
        self.delay = 0.
        if not percent and self.since is None:
            return False
        now = self.clock()
        if self.since is None:
            self.since, self.last = now, None
        elapsed = now - self.since
        remaining = LIMIT - (self.spent + elapsed)
        if remaining <= 0:
            raise hard_stop(LOAD_TIMEOUT)
        if not percent:
            self.delay = elapsed
            self.spent, self.since = self.spent + elapsed, None
            return False
        if percent != self.last:
            self.task.info_set('加载进度', f'游戏正在加载（{percent}），等它读完')
            self.last = percent
        self.task.sleep(min(.1, remaining))
        return True
