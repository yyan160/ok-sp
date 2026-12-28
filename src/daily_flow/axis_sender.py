"""打轴的定时按键。只执行最近一帧排好的动作，不在发送线程里读画面。"""
from collections import deque
from threading import Condition, Lock, Thread, Timer
from time import perf_counter, sleep

from src.daily_flow.axis_play import Event
from src.daily_flow.modules import combat
from src.daily_flow.reconnect import offline

TICK = .016     # Windows 上带时限的等锁要到下一个时钟刻度才醒，最多晚这么久
FRESH = .5      # 按键前核对领取记录没有待核验的，这么久以内查过就不再查
HELD = .45      # 按住的键隔这么久没有新画面就松开。4K 认一张约 0.16 秒，漏认一张也不能让长按断掉
RESUME = .1     # 防御松键后留给游戏的时间


class Cancelled(Exception):
    """等待玩家松手时，原计划已取消。"""


class Timing:
    def __init__(self):
        self.count = self.total = self.largest = 0
        self.worst = {}

    def late(self, axis, n, delay, reason):
        if delay <= 1e-7 or axis.at(n) is None:
            return
        opening = len(axis.opening)
        cell = f'启动{n+1}' if n < opening else f'循环{(n-opening)%len(axis.loop)+1}'
        if cell not in self.worst or delay > self.worst[cell][0]:
            self.worst[cell] = delay, reason

    def record(self, difference):
        self.count += 1
        self.total += difference
        self.largest = max(self.largest, difference)

    def report(self):
        mean = self.total/max(1, self.count)
        text = f'打轴计时：按下和松开共 {self.count} 次，最大偏差 {self.largest*1000:.2f} 毫秒，平均偏差 {mean*1000:.2f} 毫秒'
        top = sorted(self.worst, key=lambda k: self.worst[k][0], reverse=True)[:3]
        for cell in top:
            delay, reason = self.worst[cell]
            time = f'{delay:.2f} 秒' if delay >= .01 else f'{delay*1000:.2f} 毫秒'
            text += f'，{cell} {reason} {time}'
        return text


class Sender:
    def __init__(self, play, native, journal, timing):
        self.play, self.native, self.journal, self.timing = play, native, journal, timing
        self.play.timing = timing
        self.timer_factory = Timer
        self.wake = Condition()
        self.queue = deque()
        self.keys = {}
        self.lock = Lock()
        self.timer = self.error = self.thread = None
        self.until = 0.
        self.cleared = self.late_release = -1e9
        self.before, self.lost = offline(), 0.
        self.closed = False
        self.defending = False
        self.released = None
        self.attacks = self.presses = 0

    def start(self, guard):
        self.guard = guard
        self.thread = Thread(target=self._loop, name='AxisSender', daemon=True)
        self.thread.start()

    def check(self):
        if self.error:
            raise self.error

    def live(self):
        """上一次排的计划还没到头。"""
        return self.now() < self.until

    def now(self):
        """不含断线的时间。断线秒数只有主线程读得到，恢复时由它记下。"""
        return perf_counter()-self.lost

    def reaction(self, down):
        """玩家按住右键或 Shift 时，立即松键，不等下一帧。"""
        if down:
            self.defending = True
            self.pause()
        else:
            self.defended()
            self.defending = False

    def defended(self):
        with self.wake:
            self.released = self.now()
            self.play.defended()

    def reconnected(self):
        """断线时键已松开、计划已清空。从断线前那一刻接着走，领取记录重新核对。"""
        with self.wake:
            self.lost, self.cleared = offline()-self.before, -1e9
            if self.released is not None:  # 断线时松开的防御键，也换到不含断线的时间上
                self.released = min(self.released, self.now())
            self.play.reconnected()

    def fill(self, seen, simple, clicked, lag=0.):
        with self.wake:
            with self.lock:
                self.check()
                now = self.now()
                if self.defending:
                    return []
                keys = tuple(self.keys)
            if self.released is not None:
                if now-lag < self.released or now-self.released+1e-7 < RESUME:
                    return []
                track = self.play.track
                if (track.step and len(track.axis.team) > 1 and (seen.slot is None or
                        not track.step.switches and seen.slot != track.axis.slot(track.n))
                        and not self.play.settled(seen, now)):
                    return []
                self.released = None
            if self.play.down and 'left' not in keys:
                # 保护计时器已松键，新帧比发送线程先到，按暂停的规则记完这一下。
                self.play.pause(now)
            before = self.play.track.step
            events = self.play.plan(seen, now, simple, lag)
            step = self.play.track.step
            # 点按还没结束时保留原定松键时刻。持续按住的键每帧都要重新确认。
            keep = {e.key for e in events if e.at == now}
            if before and step is None:
                keep.clear()  # 切人失败可能跳过松手那格，先松开再普攻。
            for key in keys:
                if key == 'left' and (clicked or step and step.taps and not self.play.tapping):
                    events.insert(0, Event(now, key, False, self.play.track.n))
                    continue
                if key in keep:
                    continue
                up = next((e for e in self.queue if e.key == key and not e.down), None)
                if up and up.at <= now+.05 and up.n == self.play.track.n and not (self.play.tapping and up.at < now):
                    events.insert(0, up)
                else:
                    events.insert(0, Event(now, key, False, self.play.track.n))
            queue = deque(sorted(events, key=lambda e: e.at))
            with self.lock:
                if self.defending or keys and not self.until:  # 排键期间已经松手，不能给这份计划续期
                    self.play.pause(self.now())
                    return []
                self.queue = queue
                self.until = now+.5
                self.renew = now+HELD
            self.wake.notify()
            return events

    def _up(self, key):
        if key in self.keys:
            device, code = self.keys[key]
            device.release(code)
            del self.keys[key]
            return True

    def _release(self):
        for key in tuple(self.keys):
            try:
                self._up(key)
            except BaseException as error:
                self.error = error

    def _expire(self):
        # 后端按下或检查窗口时也可能卡住，独立松键不能等发送线程的锁。
        with self.lock:
            if not self.keys:
                self.timer = None
                return
            left = self.renew-self.now()
            if left > 0:
                try:
                    self._arm(left)
                    return
                except BaseException as error:
                    self.error = error
            self.until = 0.
            self.timer = None
            held_left = 'left' in self.keys
            self._release()
            if held_left:
                self.late_release = self.now()

    def _arm(self, seconds):
        self.timer = self.timer_factory(seconds, self._expire)
        self.timer.daemon = True
        self.timer.start()

    def _clear(self):
        self.journal.assert_clear()
        self.cleared = self.now()

    def _device(self, key):
        def guard():
            self.guard()
            if not self.until:
                raise Cancelled

        guard.tap_grace = getattr(self.guard, 'tap_grace', 0.)
        controller = combat._controller(self.native, guard, own_left='left' in self.keys)
        return controller(key)

    def _covered(self):
        return combat._cursor_covered(self.native)

    def _down(self, key):
        if key in self.keys:
            return False
        if self.now()-self.cleared > FRESH:
            self._clear()
        try:
            device, code = self._device(key)
        except Cancelled:
            return False
        self.guard()
        now = self.now()
        with self.lock:
            if now >= self.until:
                return False
            if not self.keys:
                self.renew = min(self.until, now+HELD)
            if self.timer is None:
                self._arm(self.renew-now)
            self.keys[key] = device, code
        try:
            device.press(code)
            self.presses += 1
            self.attacks += int(key == 'left')
        finally:
            # 若后端按下时卡住，计时器可能已经先松过一次。
            with self.lock:
                if key not in self.keys:
                    device.release(code)
        return True

    def _step(self):
        now = self.now()
        if not self.until or now >= self.until or self.keys and now >= self.renew:
            self.pause()
            return None
        self.guard()
        if self.keys and self._covered():
            raise combat.CursorCovered('普攻时鼠标所在位置被其他窗口遮挡')
        now = self.now()
        if not self.queue or self.queue[0].at > now:
            end = self.queue[0].at if self.queue else self.until
            if end-now > .04 and now-self.cleared > FRESH/2:
                self._clear()       # 读领取记录要几到几十毫秒，趁两次按键的空档先读
                return 0.
            return max(0., min(.025, end-now))
        event = self.queue[0]
        step = self.play.track.step
        counted = step and step.taps
        if event.down and event.key == 'left' and counted:
            # 上一格的左键也可能刚刚才松开，不能紧接着按。
            left = self.late_release + min(.05, step.seconds/step.taps/2) - now
            if left > 1e-7:
                return min(.025, left)
        self.queue.popleft()
        sent = True
        if event.key:
            if event.down:
                sent = self._down(event.key)
            else:
                with self.lock:
                    sent = self._up(event.key)
            if sent:
                delay = self.now()-event.at
                self.timing.record(abs(delay))
                self.timing.late(self.play.axis, event.n, delay, '发键晚')
                if event.key == 'left' and not event.down and not self.play.tapping:
                    # 旧格松晚了，或重排到计次格才补松。按时松开的长按仍照原计划接下一格。
                    if delay > 1e-7 or counted:
                        self.late_release = self.now()
                elif delay > 1e-7 and event.key == 'left' and counted:
                    # 按下和松开之间、松开和下一次按下之间都留足原来的间隔。旧计划不续期。
                    self.play.started += delay
                    self.queue = deque(Event(e.at+delay, e.key, e.down, e.n) for e in self.queue)
        # 按下返回前可能已经松键。普攻仍要记下这一下，暂停后才不会重按。
        if sent and (self.until or event.key == 'left' and step and step.kind == 'attack'):
            self.play.reached(event)
        return 0.

    def _doze(self, seconds):
        """快到点时放开锁，用高精度的 sleep 等。主线程换了新计划就马上回去看。"""
        end, queue = self.now()+seconds, self.queue
        self.wake.release()
        try:
            while self.queue is queue and (left := end-self.now()) > 0:
                sleep(min(left, .002))
        finally:
            self.wake.acquire()

    def _loop(self):
        with self.wake:
            try:
                while not self.closed:
                    delay = self._step()
                    if delay is None or delay > .02:
                        self.wake.wait(delay and delay-TICK)
                    elif delay:
                        self._doze(delay)
            except BaseException as error:
                self.error = error
            finally:
                with self.lock:
                    self._release()

    def pause(self):
        self.until = 0.
        # 发送线程可能还在等用户松键，已按住的键先收回。
        with self.lock:
            self._release()
        with self.wake:
            self.queue.clear()
            self.play.pause(self.now())
            self.wake.notify()
            self.check()

    def close(self):
        self.closed = True
        try:
            self.pause()
        finally:
            if self.thread:
                self.thread.join()
            if self.timer:
                self.timer.cancel()


class Scheduled(Sender):
    """把发送线程的等待交给模拟时钟。"""
    def start(self, guard):
        self.guard = guard
        self.alarm = None

    def fill(self, *args):
        events = super().fill(*args)
        self.run_due()
        return events

    def run_due(self):
        if self.alarm:
            self.alarm.cancel()
        with self.wake:
            try:
                delay = self._step()
                while delay == 0:
                    delay = self._step()
                if delay is not None:
                    self.alarm = self.timer_factory(delay, self.run_due)
                    self.alarm.start()
            except BaseException as error:
                self.error = error
                self._release()

    def pause(self):
        if self.alarm:
            self.alarm.cancel()
        super().pause()


class Clock:
    """单线程离散时钟。计时器到点后按时间顺序回调，代替 threading.Timer。"""

    def __init__(self):
        self.now = 0.
        self.timers = []

    def advance(self, until):
        while True:
            self.timers = [t for t in self.timers if t.live]
            due = [t for t in self.timers if t.at <= until]
            if not due:
                break
            timer = min(due, key=lambda t: t.at)
            timer.live = False
            self.now = max(self.now, timer.at)
            timer.fn(*timer.args)
        self.now = max(self.now, until)

    def timer(self, seconds, fn, args=()):
        return self.FakeTimer(self, seconds, fn, args)

    class FakeTimer:
        daemon = False

        def __init__(self, sim, seconds, fn, args):
            self.sim = sim
            self.at, self.fn, self.args, self.live = sim.now + seconds, fn, args, False

        def start(self):
            self.live = True
            self.sim.timers.append(self)

        def cancel(self):
            self.live = False


class Replay(Scheduled):
    """只走原来的发键队列。按下和松开都记到内存，不连接窗口或输入设备。"""

    def __init__(self, play):
        super().__init__(play, None, None, Timing())
        self.clock = Clock()
        self.timer_factory = self.clock.timer
        self.events = []
        self.start(lambda: None)

    def now(self):
        return self.clock.now

    def _device(self, key):
        return self, key

    def _covered(self):
        return False

    def _clear(self):
        self.cleared = self.now()

    def press(self, key):
        self.events.append(Event(self.now(), key, True, self.play.track.n))

    def release(self, key):
        self.events.append(Event(self.now(), key, False, self.play.track.n))
