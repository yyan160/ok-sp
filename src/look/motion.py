"""弹簧动画。会动的东西共用一个时钟，全都停稳后时钟也停，空闲时不占处理器。"""
from math import cos, exp, pi, sin, sqrt
from time import perf_counter

# (多久走一个来回, 阻尼)：阻尼小于 1 会轻轻过头再回来
PAGE, POP, OUT, LIGHT = (.40, .88), (.34, .62), (.11, 1.), (.20, 1.)
LEAD, TRAIL, SLIDE, DROP = (.25, .88), (.40, .94), (.40, .86), (.42, .78)
WINDOW, CLOSE, FLOW = (.42, .80), (.32, .95), (.90, 1.)


def mix(a, b, t):
    return a + (b - a) * t


def cut(x, low=0., high=1.):
    return low if x < low else high if x > high else x


def animations():
    """系统里关掉了动画效果时，一切直接到位。"""
    import ctypes
    enabled = ctypes.c_int()
    try:
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    except (AttributeError, OSError):
        pass
    return True


class Clock:
    def __init__(self):
        self.moving, self.later, self.jobs, self.timer = {}, [], [], None
        self.at, self.last, self.manual = 0., 0., False
        self.still = self.busy = False

    def add(self, spring):
        self.moving[spring] = None
        self._wake()

    def after(self, seconds, call):
        self.later.append((self.at + seconds, call))
        self._wake()

    def work(self, job):
        """费时的活写成生成器，隔几毫秒 yield 一次：每拍先把这一帧画出来，再接着做一小段，动画不会停住。后来的先做。"""
        self.jobs.insert(0, job)
        self._wake()

    def drop(self, job):
        if job in self.jobs:
            self.jobs.remove(job)

    def _wake(self):
        if self.manual:
            return
        if self.timer is None:
            from PySide6.QtCore import Qt, QTimer
            self.timer = QTimer(timerType=Qt.PreciseTimer)
            self.timer.timeout.connect(self._beat)
        if not self.timer.isActive():
            from PySide6.QtGui import QGuiApplication
            screen = QGuiApplication.primaryScreen()
            rate = cut(screen.refreshRate() if screen else 60., 60., 120.)
            self.last = perf_counter() - 1 / rate
            self.timer.start(max(1, int(1000 / rate)))

    def _beat(self):
        if self.manual:  # 切到手动前启动的定时器可能还在走
            self.timer.stop()
            return
        now = perf_counter()
        self.step(min(now - self.last, .05))
        self.last = now
        if self.jobs:
            from PySide6.QtCore import QCoreApplication, QEvent
            QCoreApplication.sendPostedEvents(None, QEvent.UpdateRequest)
            self.toil(perf_counter() + .008)
        if not self.moving and not self.later and not self.jobs:
            self.timer.stop()

    def toil(self, until):
        while self.jobs and not self.busy and perf_counter() < until:
            job, self.busy = self.jobs[0], True
            try:
                if self._safe(lambda: next(job, job)) is job:  # 做完了
                    self.drop(job)
            finally:
                self.busy = False

    def breathe(self):
        """搭一整页这种分不开的活，中间不时叫它一声：到点了就先画一帧。"""
        if self.busy and perf_counter() - self.last > .012:
            self._beat()

    def step(self, dt):
        self.at += dt
        due = [call for when, call in self.later if when <= self.at]
        self.later = [item for item in self.later if item[0] > self.at]
        for call in due:
            self._safe(call)
        heard = {}
        for spring in list(self.moving):
            if spring.step(dt):
                self.moving.pop(spring, None)
            for call in spring.heard:
                heard[call] = None
        for call in heard:
            self._safe(call)

    def settle(self, seconds=3.):
        """测试用：把时间往前推，直到全部停稳。"""
        end = self.at + seconds
        while (self.moving or self.later or self.jobs) and self.at < end:
            self.toil(perf_counter() + 1)
            self.step(1 / 120)

    @staticmethod
    def _safe(call):
        try:
            return call()
        except RuntimeError as error:  # 控件已经关掉，剩下的动画不用再画
            if 'already deleted' not in str(error):
                raise


clock = Clock()


class Spring:
    __slots__ = 'x', 'to', 'v', 'feel', 'eps', 'heard'

    def __init__(self, x=0., feel=PAGE, eps=.001, heard=()):
        self.x = self.to = float(x)
        self.v, self.feel, self.eps, self.heard = 0., feel, eps, list(heard)

    def aim(self, to, feel=None):
        self.feel = feel or self.feel
        self.to = float(to)
        if clock.still or not animations():
            self.jump(to)
        elif self.x != self.to or self.v:
            clock.add(self)

    def jump(self, to):
        self.x = self.to = float(to)
        self.v = 0.
        clock.moving.pop(self, None)
        for call in self.heard:
            call()

    def step(self, dt):
        """按解析解走一步，掉帧也不会发散。返回是否停稳。"""
        period, z = self.feel
        w, d, v = 2 * pi / period, self.x - self.to, self.v
        if z < 1:
            q = w * sqrt(1 - z * z)
            b = (v + z * w * d) / q
            fade, c, s = exp(-z * w * dt), cos(q * dt), sin(q * dt)
            d, v = fade * (d * c + b * s), fade * ((b * q - z * w * d) * c - (d * q + z * w * b) * s)
        else:
            b, fade = v + w * d, exp(-w * dt)
            d, v = fade * (d + b * dt), fade * (b - w * (d + b * dt))
        self.x, self.v = self.to + d, v
        if abs(d) < self.eps and abs(v) < self.eps * 12:
            self.x, self.v = self.to, 0.
            return True
        return False
