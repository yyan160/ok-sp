"""多个页面流程共享的取帧、确认新画面、窗口恢复和安全动作，不依赖任何玩法或地图。"""
from types import SimpleNamespace

from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.reconnect import monotonic, recoveries
from src.daily_flow.window_retry import WindowRetry, WindowTemporarilyBlocked
from src.resolution import supported_size

RETRY = 1.5  # 点了多久没反应就看看要不要再点


class PageRun:
    """共用已绑定窗口和租约；页面的识别及具体动作由调用方提供。"""

    def __init__(self, task, native, lease, journal):
        self.task, self.native, self.lease, self.journal = task, native, lease, journal
        self.gate = FrameGate()
        waiter = SimpleNamespace(info_set=task.info_set, sleep=self.pause)
        self.reading, self.acting = WindowRetry(waiter), WindowRetry(waiter)

    def guard(self):
        self.lease.assert_valid()
        check_key_runtime(self.task)
        if hasattr(self.task, 'check_exit_policy'):      # 红藤到时后也用这里看画面，它没有这一项
            self.task.check_exit_policy()
        self.native.check()
        window = self.task.executor.method.hwnd_window
        if (not supported_size(self.native.size) or window is not self.native.hwnd_window
                or window.hwnd != self.native.target):
            raise RuntimeError(f'{self.NAME}时窗口或客户区变化')

    def pause(self, seconds):
        """等窗口恢复的几秒里也一直看着 F10。窗口还不能用，其余检查留到恢复后取新画面时做。"""
        for _ in range(round(seconds*5)):
            self.native._check_binding()
            self.task.sleep(.2)

    def frame(self):
        """取一张新画面，窗口失焦时马上抛出。按着键时只能用它，先松开键才能等。"""
        self.guard()
        return read_frame(self.gate, self.task, self.native, self.guard)

    def fresh(self):
        """没按着键时取一张新画面：窗口短暂失焦就等它恢复，和其他任务一样每 2 秒看一次、最多 3 次。"""
        self.reading.clear()
        return self.reading.read(self.frame)

    def send(self, action):
        """做一次输入。窗口短暂失焦或点击位置被挡住时等 2 秒，返回 False，由调用方照新画面决定还要不要做；
        连着 3 次都这样就停下。"""
        try:
            action()
        except WindowTemporarilyBlocked as error:
            self.acting.pause(error)
            return False
        self.acting.clear()
        return True

    def _loading(self):
        return Loading(self.task, monotonic)

    def wait(self, check, seconds, missing=None, *, loader=None):
        """连续两帧结果相同才算数，读得再慢也至少看两帧。超时返回 None；给了 missing 就抛出。
        中途等窗口恢复的次数合起来算，窗口反复失焦也不会一直等下去。"""
        self.reading.clear()
        loader = loader or self._loading()
        now = loader.now
        end, previous, seen = now() + seconds, None, 0
        while seen < 2 or now() < end:
            waits = self.reading.count
            frame = self.reading.read(self.frame)
            if self.reading.count > waits:      # 刚等过窗口恢复：之前看到的不算，重新计时
                end, previous, seen = now() + seconds, None, 0
            if loader.wait(loading_percent(frame, self.task)):
                previous, seen = None, 0
                continue
            if self.gate.resumed:
                previous, seen = None, 0
            value, seen = check(frame), seen + 1
            if value and value == previous:
                return value
            previous = value
            self.task.sleep(.1)
        if missing:
            raise RuntimeError(missing)
        return None

    def act(self, action, still, check, missing, *, seconds=12.):
        """做一次动作并等结果 check。刚切页时游戏会吞掉点击：过一会儿原来的画面 still 还在就再做一次，
        已经不在就只等，免得点到下一页上。"""
        before = recoveries()
        self.send(action)
        loader = self._loading()
        now = loader.now
        end, again = now() + seconds, 3
        while now() < end:
            value = self.wait(check, RETRY, loader=loader)
            if value:
                return value
            # 等回执或复查原页时断过线或见过加载，只继续等结果。
            if loader.spent or recoveries() != before or not self.wait(still, .5, loader=loader):
                continue
            if not loader.spent and recoveries() == before and not self.send(action) and again:
                end, again = now() + seconds, again - 1   # 这次没点出去，重新计时，最多 3 次
        raise RuntimeError(missing)

    def click(self, name, point):
        self.native.click_client(f'{self.KEY}_{name}', point, self.guard)

    def world(self, frame):
        return self.task.in_world(frame, 'detective')

    def picture(self):
        """量转角用的新画面；不在大世界时为 None。"""
        frame = self.frame()
        return frame if self.world(frame) else None
