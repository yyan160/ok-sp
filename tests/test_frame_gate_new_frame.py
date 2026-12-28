"""共享取帧检查的新帧语义（#69）：帧对象和捕获时间分别核对。

使用真实的 FrameGate、ContentAreaTracker 和 NumPy 帧。executor 只提供
_last_frame_time 这一项 FrameGate 实际读取的属性；Executor.next_frame 按
ok-script 3.0.26 TaskExecutor.next_frame 的赋值顺序记录 _frame 和时间。
"""
import itertools
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_flow.frame_gate import ContentAreaTracker, FrameGate

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover - 测试环境均装有 NumPy
    np = None


class Executor:
    """按 TaskExecutor.next_frame 的方式记录：每次取到帧都用新的时间。"""

    def __init__(self, capture):
        self._capture = capture
        self._frame = None
        self._last_frame_time = 0
        self._clock = itertools.count(100)

    def next_frame(self, time_out=6):
        frame = self._capture()
        if frame is not None:
            self._frame = frame
            self._last_frame_time = float(next(self._clock))
        return self._frame


def game_frame(value=40, size=(1920, 1080)):
    frame = np.full((size[1], size[0], 3), value, dtype=np.uint8)
    frame[100:200, 100:300] = 220  # 非全暗，可用于有效画面检测
    return frame


@unittest.skipIf(np is None, '需要 NumPy')
class FrameGateNewFrameTests(unittest.TestCase):
    def test_cached_object_with_advancing_time_rejected(self):
        # 最小复现：后端反复返回同一缓存对象，读取时间照常前进。
        cached = game_frame()
        ex = Executor(lambda: cached)
        gate = FrameGate()
        gate.accept(ex.next_frame(), ex, client_size=(1920, 1080))
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            gate.accept(ex.next_frame(), ex, client_size=(1920, 1080))

    def test_shared_buffer_view_rejected(self):
        # base.get_frame 对 4 通道帧每次切出新的视图对象；同一缓冲区的新视图仍是同一次捕获。
        bgra = np.zeros((1080, 1920, 4), dtype=np.uint8)
        ex = Executor(lambda: bgra[:, :, :3])
        gate = FrameGate()
        first = ex.next_frame()
        gate.accept(first, ex)
        second = ex.next_frame()
        self.assertIsNot(second, first)
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            gate.accept(second, ex)
        # 原地改写的缓存缓冲区同样拒绝：像素已变，但不是独立采集。
        bgra[:] = 90
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            gate.accept(ex.next_frame(), ex)

    def test_rejection_keeps_state_and_next_new_frame_accepted(self):
        cached = game_frame()
        ex = Executor(lambda: cached)
        gate = FrameGate()
        gate.accept(ex.next_frame(), ex)
        for _ in range(3):
            with self.assertRaises(RuntimeError):
                gate.accept(ex.next_frame(), ex)
        fresh = game_frame()
        ex._capture = lambda: fresh
        self.assertEqual(gate.accept(ex.next_frame(), ex).shape, (1080, 1920, 3))

    def test_identical_pixels_new_capture_accepted(self):
        # 静止画面：每次独立采集得到新对象，像素完全相同，不能因静止被拒。
        ex = Executor(game_frame)
        gate = FrameGate()
        for _ in range(5):
            gate.accept(ex.next_frame(), ex, client_size=(1920, 1080))

    def test_new_object_same_or_older_time_rejected(self):
        gate = FrameGate()
        ex = SimpleNamespace(_last_frame_time=10.0)
        gate.accept(game_frame(), ex)
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(game_frame(), ex)
        ex._last_frame_time = 9.0
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(game_frame(), ex)
        ex._last_frame_time = 10.5
        gate.accept(game_frame(), ex)

    def test_copy_of_previous_frame(self):
        # 副本无法与独立采集区分：时间不变则拒绝，时间前进则按新帧处理（见 HANDOFF）。
        gate = FrameGate()
        ex = SimpleNamespace(_last_frame_time=1.0)
        frame = game_frame()
        gate.accept(frame, ex)
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(frame.copy(), ex)
        ex._last_frame_time = 2.0
        gate.accept(frame.copy(), ex)

    def test_invalid_timestamps_rejected_without_poisoning(self):
        for bad in (0, 0.0, -1.0, float('nan'), float('inf'), float('-inf'), True, '5'):
            gate = FrameGate()
            with self.subTest(stamp=bad):
                with self.assertRaisesRegex(RuntimeError, '有效捕获时间'):
                    gate.accept(game_frame(), SimpleNamespace(_last_frame_time=bad))
                # 被拒后记录不变：正常的新帧仍可接受，旧时间仍会被拒。
                gate.accept(game_frame(), SimpleNamespace(_last_frame_time=5.0))
                with self.assertRaisesRegex(RuntimeError, '重复或过期'):
                    gate.accept(game_frame(), SimpleNamespace(_last_frame_time=5.0))

    def test_nan_after_valid_time_cannot_unlock_stale_frames(self):
        gate = FrameGate()
        gate.accept(game_frame(), SimpleNamespace(_last_frame_time=5.0))
        with self.assertRaisesRegex(RuntimeError, '有效捕获时间'):
            gate.accept(game_frame(), SimpleNamespace(_last_frame_time=float('nan')))
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(game_frame(), SimpleNamespace(_last_frame_time=4.0))

    def test_without_timestamp_identity_only(self):
        # 无 executor 或无该属性（如 hotel 的探测取帧）：只核对对象，像素相同的新对象可接受。
        for executor in (None, SimpleNamespace(), object()):
            gate = FrameGate()
            frame = game_frame()
            with self.subTest(executor=type(executor).__name__):
                gate.accept(frame, executor)
                with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
                    gate.accept(frame, executor)
                gate.accept(frame.copy(), executor)

    def test_none_frame_rejected(self):
        with self.assertRaisesRegex(RuntimeError, '未取得画面'):
            FrameGate().accept(None, SimpleNamespace(_last_frame_time=1.0))

    def test_viewport_rules_kept_with_new_frame_check(self):
        from src.resolution import Viewport
        view = Viewport.full((1920, 1080))
        gate = FrameGate()
        ex = SimpleNamespace(_last_frame_time=1.0)
        frame = game_frame()
        gate.accept(frame, ex, viewport=view)
        ex._last_frame_time = 2.0
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            gate.accept(frame, ex, viewport=view)
        # 被拒的重复帧不改变布局记录；之后旧接口给出不同尺寸仍按布局变化停止。
        ex._last_frame_time = 3.0
        with self.assertRaisesRegex(RuntimeError, '画面布局由'):
            gate.accept(game_frame(size=(1280, 720)), ex, client_size=(1280, 720))
        gate.accept(game_frame(), ex, client_size=(1920, 1080))


@unittest.skipIf(np is None, '需要 NumPy')
class ContentAreaTrackerNewFrameTests(unittest.TestCase):
    def test_shared_buffer_views_not_counted(self):
        bgra = np.zeros((1080, 1920, 4), dtype=np.uint8)
        bgra[:, :, :3] = game_frame()
        ex = Executor(lambda: bgra[:, :, :3])
        tracker = ContentAreaTracker()
        for _ in range(5):
            self.assertIsNone(tracker.observe(ex.next_frame(), ex))
        self.assertIn('未取得新画面', tracker.reason)

    def test_nan_timestamp_not_counted(self):
        tracker = ContentAreaTracker()
        for _ in range(4):
            self.assertIsNone(tracker.observe(game_frame(), SimpleNamespace(_last_frame_time=float('nan'))))
        ex = Executor(game_frame)
        for _ in range(ContentAreaTracker.STABLE_FRAMES - 1):
            self.assertIsNone(tracker.observe(ex.next_frame(), ex))
        self.assertIsNotNone(tracker.observe(ex.next_frame(), ex))


@unittest.skipIf(np is None, '需要 NumPy')
class CallerNewFrameTests(unittest.TestCase):
    """真实调用方：同一缓存对象配递增时间，不得累计成两次确认。"""

    def test_back_in_world_needs_two_independent_frames(self):
        from src.daily_flow.modules import daily_training
        cached = game_frame()
        window = SimpleNamespace(hwnd=7)
        ex = Executor(lambda: cached)
        ex.method = SimpleNamespace(hwnd_window=window)
        ex.feature_set = Mock()
        task = SimpleNamespace(executor=ex, next_frame=ex.next_frame, sleep=Mock())
        native = SimpleNamespace(hwnd_window=window, target=7, size=(1920, 1080), check=Mock())
        gateway = SimpleNamespace(journal=SimpleNamespace(assert_clear=Mock()), expired=lambda: False)
        with patch.object(daily_training, 'check_task_runtime'), \
                patch.object(task, 'in_world', return_value=True, create=True) as read:
            with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
                daily_training._back_in_world(task, native, SimpleNamespace(assert_valid=Mock()), gateway)
        self.assertEqual(read.call_count, 1)
        # 对照：每次独立采集（像素相同）时两帧确认照常完成。
        ex._capture = game_frame
        with patch.object(daily_training, 'check_task_runtime'), \
                patch.object(task, 'in_world', return_value=True, create=True):
            self.assertTrue(daily_training._back_in_world(
                task, native, SimpleNamespace(assert_valid=Mock()), gateway))



class HugeIntTimestampTests(unittest.TestCase):
    """独立复核发现：超出 float 范围的整数时间戳应按无效处理，不能抛出 OverflowError。"""

    def test_huge_int_timestamp_is_invalid_not_overflow(self):
        from src.daily_flow.frame_gate import _stamp_problem
        self.assertEqual(_stamp_problem(10 ** 400, None), 'invalid')
        self.assertEqual(_stamp_problem(-10 ** 400, None), 'invalid')
        self.assertIsNone(_stamp_problem(5, None))

if __name__ == '__main__':
    unittest.main()
