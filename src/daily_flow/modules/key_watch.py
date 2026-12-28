"""核对旧记录时的按键跟踪。只看事实：有没有按过键、有没有还没生效的键、连续两张新画面在哪一页。"""
from src.daily_flow.modules.reward_types import FlowError
from src.daily_flow.reconnect import recoveries
from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked


class _Tracked:
    """按下前记住这一次按键，连续两张新画面看到它的效果才划掉。"""

    def __init__(self, driver, run):
        self.driver, self.run = driver, run

    def send(self, action, boxes):
        if self.run.waiting:  # 出错后的收尾也走这里
            raise FlowError('上一次按键还没看到效果，不再按键')
        before = self.run.touched
        self.run.touched, self.run.waiting = True, (self.run.last, action)
        try:
            return self.driver.send(action, boxes)
        except WindowTemporarilyBlocked:
            # 驱动只在按下前的窗口核对里抛这一种，这一下确定没按。其余错误分不清，仍等它的效果。
            self.run.touched, self.run.waiting = before, None
            raise


class _Watched:
    """原样转交任务。取帧时可能自动点「模式切换」弹窗，中途出错就分不清点没点到，按按过键处理。"""

    def __init__(self, task, run):
        self._task, self._run = task, run

    def __getattr__(self, name):
        return getattr(self._task, name)

    def next_frame(self):
        try:
            return self._task.next_frame()
        except Exception:
            self._run.touched = True
            raise


class KeyWatch:
    """放在领奖模块前面混入。按键迟迟没有效果时不再按键，免得两次 Esc 先后生效，把菜单又打开。

    goal 是最后要确认的页面，effect(按下时的页面, 动作) 返回应当看到的页面。"""
    _roam_paged = True  # 失焦或被接管后，收尾也不按 Esc
    WAITS = 52          # 与进入页面的等待相同
    goal = None

    def __init__(self, profile=None, waiting=None):
        super().__init__(profile)
        self.waiting, self.last = waiting, None  # 还没看到效果的按键：(按下时的页面, 动作)
        self.touched = self.arrived = False      # 按过键；最近连续两张新画面都是 goal

    @property
    def confirmed(self):
        return self.arrived and self.waiting is None

    def run(self, task, lease, gateway, **options):
        return super().run(_Watched(task, self), lease, gateway, **options)

    def execute(self, task, lease, gateway, driver, read, **options):
        def look():
            self.arrived = False  # 读到一半出错时不沿用
            before = recoveries()
            view = self.simplify(read())
            if before != recoveries():
                self.last = None
            self.arrived = view.page == self.last == self.goal
            if self.waiting and view.page == self.last and view.page in self.effect(*self.waiting):
                self.waiting = None
            self.last = view.page
            self.looked(read)
            return view

        for _ in range(self.WAITS):
            if not self.waiting:
                break
            look()
            task.sleep(.15)
        if self.waiting:
            raise FlowError('上一次按键一直没有看到效果，不再按键')
        return super().execute(task, lease, gateway, _Tracked(driver, self), look, **options)

    def looked(self, read):
        pass

    def simplify(self, view):
        return view


def window_back(task, lease, gateway):
    """失焦或被遮挡时等窗口恢复。F10、接管或等不到时返回 False。"""
    if INTERRUPTIONS.blocked and not INTERRUPTIONS.hard_stop:
        wait = getattr(task, 'wait_window_ready', None)
        if not callable(wait) or not wait(lease, gateway):
            return False
        if not INTERRUPTIONS.hard_stop:
            INTERRUPTIONS.clear()
    return not INTERRUPTIONS.hard_stop
