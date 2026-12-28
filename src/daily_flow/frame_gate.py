"""基于 ok-script 的共享取帧检查与尺寸归一化。"""
from math import isfinite
from time import monotonic, sleep
from typing import Any

from src.daily_flow import reconnect


def _same_capture(frame, previous) -> bool:
    """同一次捕获：同一对象，或与上一帧共用像素内存（视图、原地更新的缓存）。

    上一帧由调用方保存引用，其内存不会被释放复用，所以共用内存只能来自同一缓冲区。
    np.may_share_memory 只比较内存范围，不读像素。内容相同的副本不在此列。"""
    if previous is None:
        return False
    if frame is previous:
        return True
    try:
        import numpy as np
    except ImportError:
        return False
    return (isinstance(frame, np.ndarray) and isinstance(previous, np.ndarray)
            and np.may_share_memory(frame, previous))


def _stamp_problem(stamp, last):
    """捕获时间有问题时返回原因：'invalid' 或 'stale'；可用时返回 None。"""
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)):
        return 'invalid'
    try:
        if not isfinite(stamp) or stamp <= 0:
            return 'invalid'
    except OverflowError:  # 超出 float 范围的整数
        return 'invalid'
    if last is not None and stamp <= last:
        return 'stale'
    return None


class _FrameGap(RuntimeError):
    """仅截图中断可重取。窗口、布局和尺寸错误仍直接上抛。"""


def fresh_frame(gate, task, native, guard, *, capture=None, release=None):
    """只重取截图，不重做动作。活动有自己的网络提示判断，也从这里取独立新帧。"""
    capture = capture or task.next_frame
    size = native.size
    started = monotonic()
    raw = capture()
    try:
        frame = gate.accept(raw, task.executor, client_size=size)
    except _FrameGap as error:
        reason = str(error)
    else:
        return raw, frame

    refused = monotonic()
    once = raw is None and refused - started >= 6
    stamp = getattr(task.executor, '_last_frame_time', None)
    if (recent := getattr(task, '_result_frames', None)) is not None:
        recent.clear()
    restart_evidence = getattr(task, 'restart_evidence', None)  # 只读核对领取记录时有：取到的画面要留着作证
    if restart_evidence:
        restart_evidence()

    def check():
        guard()
        native.check()
        window = getattr(native, 'hwnd_window', None)
        if native.size != size or window is not None and (
                task.executor.method.hwnd_window is not window or window.hwnd != native.target):
            raise RuntimeError('窗口、进程或客户区发生变化，已停止输入。')

    def recover():
        let_go = release or getattr(native, 'release_all', None)
        if let_go:
            let_go()
        previous = raw
        # 拒收的有效时间只作下一张的下限。系统校时后，两张递增的截图即可换用新时钟。
        after = stamp if raw is not None and not _stamp_problem(stamp, None) else gate._time
        retry = getattr(task.executor, 'next_frame', None)
        while True:
            check()
            left = refused + 2 - monotonic()
            if left <= 0:
                break
            # 框架直取，限制等待时间，也避免任务取帧时顺带点掉弹窗。
            timeout = left if once else min(.1, left)
            current = retry(time_out=timeout) if retry else capture()
            check()
            elapsed = monotonic() - refused
            if elapsed >= 2:
                break
            try:
                frame = gate.accept(current, task.executor, client_size=size, retry=(previous, after))
            except _FrameGap:
                if once:
                    break
                previous = current
                seen = getattr(task.executor, '_last_frame_time', None)
                if current is not None and not _stamp_problem(seen, None):
                    after = seen
                sleep(min(.02, 2 - elapsed))
                continue
            if restart_evidence:
                restart_evidence(current)
            reconnect.recovered()
            gate.resumed = True  # 持键时 read_frame 已退出，走路逻辑会立即查这个标记。
            now = monotonic()
            if hasattr(task, 'log_info') and now - getattr(task, '_frame_log_at', -10.) >= 10:
                task._frame_log_at = now
                task.log_info(f'画面停了一下，已恢复，约 {elapsed:.1f} 秒')
            return current, frame
        raise RuntimeError(reason)

    return reconnect.after_release(recover)


def read_frame(gate, task, native, guard, *, capture=None, release=None):
    """照常检查每张新帧。重连时先松键，只将恢复后的新画面交给调用方。"""
    before = reconnect.recoveries()

    def fresh():
        return fresh_frame(gate, task, native, guard, capture=capture, release=release)[1]

    def check():
        guard()
        native.check()

    frame = fresh()
    recent = getattr(task, '_result_frames', None)
    if reconnect.is_reconnecting(frame, task):
        gate.resumed = True
        if recent:
            recent.clear()
        if release:
            release()
        frame = reconnect.wait_for_frame(task, fresh, check)
    elif recent is not None:
        recent.append((gate, frame))
    # 持键中断时这一层会提前退出。下一次真正交给玩法的画面仍须重新确认。
    latest = reconnect.recoveries()
    gate.resumed = getattr(gate, '_last_read', before) != latest
    gate._last_read = latest
    return frame


class FrameGate:
    """复用 OK TaskExecutor 的捕获时间，拒绝重复旧帧作为独立证据（#69）。

    OK 3.0.26 的 TaskExecutor.next_frame() 每次取到帧都赋值 _last_frame_time = time.time()，
    不管后端给的是不是新对象；executor.frame 属性返回缓存的 _frame 而不更新时间。
    因此帧对象和时间戳分别核对，两项都要通过：同一对象（或共用像素内存）即使时间前进也拒绝；
    相同或倒退时间即使换了对象也拒绝。内容相同的另一对象、时间前进时视为新帧，
    静止画面不会被永久拒绝。被拒的帧不改变已确认的时间和布局。
    """

    repeat_error = '重复画面对象，停止读取。'
    stamp_error = None

    def __init__(self):
        self._frame = None
        self._time = None
        self.resumed = False
        # 一旦传过 viewport，此后每帧都比较有效布局；_legacy 记录上一次旧式调用的布局
        # （未给 client_size 时记为 'unknown'），供首次传 viewport 时比较。
        self._viewport = None
        self._legacy = None

    def accept(self, frame: Any, executor: Any = None, *, client_size=None,
               viewport=None, anchor='center', retry=None) -> Any:
        """viewport 为 src.resolution.Viewport 时，按其有效画面归一化；未验证布局、
        尺寸突变或与 client_size 不一致都停止。

        同一 gate 一旦传过 viewport，后续旧式调用须给出 client_size，按整幅 16:9 布局
        比较，布局或尺寸变化、缺少尺寸都停止；首次传 viewport 前的旧式调用也参与比较。
        从未传过 viewport 的 gate 行为与原来相同。"""
        if frame is None:
            raise _FrameGap('未取得画面，停止输入。')
        if viewport is not None:
            reason = viewport.input_reason()
            if reason:
                raise RuntimeError(f'{reason}，停止输入。')
            if client_size is not None and tuple(client_size) != viewport.client:
                raise RuntimeError(f'绑定客户区 {client_size} 与有效画面 {viewport.client} 不一致，停止输入。')
            previous = self._viewport if self._viewport is not None else self._legacy
            if previous == 'unknown':
                raise RuntimeError('此前画面未给出客户区尺寸，无法核对布局，停止输入。')
            if previous is not None and viewport != previous:
                raise RuntimeError(f'画面布局由 {previous.area}@{previous.client} 变为 {viewport.area}@{viewport.client}，停止输入。')
            raw_size = tuple(getattr(frame, 'shape', ())[:2][::-1])
            if raw_size != viewport.client:
                raise RuntimeError(f'截图尺寸 {raw_size} 与有效画面的客户区 {viewport.client} 不一致，停止输入。')
        elif client_size is not None:
            from src.resolution import unsupported_reason
            raw_size = getattr(frame, 'shape', ())[:2][::-1]
            reason = unsupported_reason(client_size)
            if reason:
                raise RuntimeError(f'{reason}，停止输入。')
            if tuple(raw_size) != tuple(client_size):
                raise RuntimeError(f'截图尺寸 {tuple(raw_size)} 与绑定客户区 {client_size} 不一致，停止输入。')
        legacy = None
        if viewport is None:
            from src.resolution import Viewport
            legacy = 'unknown' if client_size is None else Viewport.full(tuple(client_size))
            if self._viewport is not None:
                if legacy == 'unknown':
                    raise RuntimeError('已按有效画面校验的任务缺少客户区尺寸，停止输入。')
                if legacy != self._viewport:
                    old = self._viewport
                    raise RuntimeError(f'画面布局由 {old.area}@{old.client} 变为 {legacy.area}@{legacy.client}，停止输入。')
        stamp = getattr(executor, '_last_frame_time', None)
        refused, after = retry or (None, self._time)
        problem = _stamp_problem(stamp, after)
        if self.stamp_error and problem:
            raise _FrameGap(self.stamp_error)
        if _same_capture(frame, self._frame) or _same_capture(frame, refused):
            raise _FrameGap(self.repeat_error)
        if retry or self._time is not None or hasattr(executor, '_last_frame_time'):
            if problem == 'invalid':
                raise _FrameGap('画面缺少有效捕获时间，停止读取。')
            if problem == 'stale':
                raise _FrameGap('重复或过期画面，停止读取。')
            self._time = stamp
        self._frame = frame
        if legacy is not None:
            self._legacy = legacy
        if viewport is not None:
            self._viewport = viewport
            return viewport.normalize(frame, anchor)
        from src.resolution import normalize_frame
        return normalize_frame(frame)


class ContentAreaTracker:
    """有效画面（黑边）稳定性判断（#48）。

    每帧用 src.resolution.detect_content_area 取候选区域；同一客户区下连续
    stable_frames 个新帧得到相同区域才采用，返回 Viewport。单帧暗场、无法判断、
    区域或客户区尺寸变化都会立即作废已采用的区域并让 epoch 加一，此前取得的目标
    （记下当时的 epoch）随之失效，须重新取得连续稳定帧。返回 None 时不得输入，
    原因见 reason。本类只判断区域，是否允许输入仍由 Viewport.input_reason 决定。
    """

    STABLE_FRAMES = 3

    def __init__(self, stable_frames=STABLE_FRAMES):
        if type(stable_frames) is not int or stable_frames < 2:
            raise ValueError('stable_frames 至少为 2，单帧不能决定有效画面')
        self.stable_frames = stable_frames
        self.viewport = None
        self.epoch = 0
        self.reason = '尚未取得画面'
        self._candidate = None
        self._count = 0
        self._frame = None
        self._time = None

    def _drop(self, reason):
        if self.viewport is not None:
            self.viewport = None
            self.epoch += 1
        self.reason = reason

    def observe(self, frame: Any, executor: Any = None):
        """处理一帧新画面，返回已稳定的 Viewport 或 None。重复或过期画面不计数。"""
        # 时间戳和帧对象分别核对：截图后端可能返回同一缓存帧而时间戳仍在前进，
        # 同一帧对象不能被重复计为多个稳定帧。
        if frame is None or _same_capture(frame, self._frame):
            self.reason = '未取得新画面，不计入有效画面判断'
            return None
        stamp = getattr(executor, '_last_frame_time', None)
        if stamp is not None:
            if _stamp_problem(stamp, self._time):
                self.reason = '重复或过期画面，不计入有效画面判断'
                return None
            self._time = stamp
        self._frame = frame
        from src.resolution import Viewport, detect_content_area
        area, reason = detect_content_area(frame)
        client = tuple(int(n) for n in getattr(frame, 'shape', ())[:2][::-1])
        if area is not None:
            try:
                Viewport(client, area)
            except RuntimeError as e:
                area, reason = None, str(e)
        if area is None:
            self._candidate, self._count = None, 0
            self._drop(reason)
            return None
        key = (client, area)
        if key == self._candidate:
            self._count += 1
        else:
            self._candidate, self._count = key, 1
        waiting = f'有效画面 {area} 已连续 {self._count}/{self.stable_frames} 帧，等待稳定'
        if self.viewport is not None and (self.viewport.client, self.viewport.area) != key:
            old = self.viewport
            self._drop(f'有效画面由 {old.area}@{old.client} 变为 {area}@{client}，旧目标作废；{waiting}')
        elif self._count < self.stable_frames:
            self.reason = waiting
        if self._count < self.stable_frames:
            return None
        if self.viewport is None:
            self.viewport = Viewport(client, area)
            self.epoch += 1
        self.reason = None
        return self.viewport

    def valid(self, epoch) -> bool:
        """在 epoch 时取得的目标是否仍可使用。"""
        return self.viewport is not None and epoch == self.epoch
