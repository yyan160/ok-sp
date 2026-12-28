"""周本白光扫描：整圈持续按住右键，识别并行取帧；异常一定松开右键。"""
import threading
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import win32con

import src.estate_live as live


class _Drag:
    """假鼠标：RIGHTDOWN 后只允许连续 MOVE；回中可微松再按。"""

    def __init__(self, test, *, start=(5, 540), stop_after_moves=None):
        self.test = test
        self.pos = list(start)
        self.down = False
        self.events = []
        self.moved = 0
        self.stop_event = None
        self.stop_after_moves = stop_after_moves

    def emit(self, flag, dx, dy, data, extra):
        self.test.assertEqual((dy, data, extra), (0, 0, 0))
        if flag == win32con.MOUSEEVENTF_RIGHTDOWN:
            self.test.assertFalse(self.down, '重复 RIGHTDOWN')
            self.down = True
            self.events.append(('down',))
        elif flag == win32con.MOUSEEVENTF_RIGHTUP:
            self.test.assertTrue(self.down, '未按时释放右键')
            self.down = False
            self.events.append(('up',))
        elif flag == win32con.MOUSEEVENTF_MOVE:
            self.test.assertTrue(self.down, '松开右键时仍在发位移')
            self.test.assertGreater(dx, 0)
            self.test.assertLessEqual(dx, 20)
            self.pos[0] += dx
            self.moved += dx
            self.events.append(('move', dx))
            if self.stop_after_moves is not None and self.moved >= self.stop_after_moves:
                self.stop_event.set()
        else:
            self.test.fail(f'非预期鼠标事件 {flag:#x}')

    def cursor(self):
        return tuple(self.pos)

    def recenter(self, pos):
        self.pos[:] = pos


class WeeklySmoothScanTests(TestCase):
    def _rotate(self, drag, *, guard=None, max_units=40):
        ticks = [0.0]

        def clock():
            ticks[0] += .012
            return ticks[0]

        def no_sleep(seconds):
            self.assertEqual(seconds, 0)

        live._weekly_scan_rotate(
            guard=guard or (lambda: None), max_units=max_units,
            start_pos=(5, 540), recenter_x=30, stop_event=drag.stop_event,
            state={'moved': drag.moved}, emit=drag.emit, cursor_pos=drag.cursor,
            move_cursor=drag.recenter, clock=clock, yield_thread=no_sleep)

    def test_one_held_sweep_with_only_boundary_recenter_and_release_at_end(self):
        drag = _Drag(self)
        drag.stop_event = threading.Event()
        self._rotate(drag, max_units=40)
        self.assertEqual(drag.moved, 40)
        self.assertFalse(drag.down)
        self.assertEqual(drag.events[0], ('down',))
        self.assertEqual(drag.events[-1], ('up',))
        moves = [event[1] for event in drag.events if event[0] == 'move']
        self.assertEqual(sum(moves), 40)
        self.assertTrue(all(1 <= step <= 20 for step in moves))
        # x=5+14+14=33 达右界才回中；不是每 600 单位或每次识别都松手。
        self.assertEqual(drag.events.count(('up',)), 2)
        self.assertEqual(drag.events.count(('down',)), 2)
        boundary = drag.events.index(('up',))
        self.assertEqual(drag.events[boundary:boundary + 3],
                         [('up',), ('down',), ('move', 12)])

    def test_detection_stop_event_keeps_the_sweep_short_and_releases_right(self):
        drag = _Drag(self, stop_after_moves=14)
        drag.stop_event = threading.Event()
        self._rotate(drag, max_units=18000)
        self.assertEqual(drag.moved, 14)
        self.assertEqual(drag.events, [('down',), ('move', 14), ('up',)])
        self.assertFalse(drag.down)

    def test_guard_error_releases_right_button(self):
        drag = _Drag(self)
        drag.stop_event = threading.Event()
        calls = [0]

        def guard():
            calls[0] += 1
            if calls[0] == 2:
                raise RuntimeError('前台丢失')

        with self.assertRaisesRegex(RuntimeError, '前台丢失'):
            self._rotate(drag, guard=guard, max_units=100)
        self.assertFalse(drag.down)
        self.assertEqual(drag.events[-1], ('up',))
        self.assertLess(drag.moved, 100)


class WeeklyScanThreadTests(TestCase):
    def test_child_scan_reports_the_distance_before_interruption(self):
        from src import child_session_runtime
        from tests.test_child_session_runtime import make_adapter
        adapter, client, _ = make_adapter()
        progress = {}

        def observe():
            if progress['moved']:
                raise RuntimeError('采帧失败')

        with patch.object(child_session_runtime, '_f10_pressed', return_value=False):
            scan = adapter.foreground_input()
            with self.assertRaisesRegex(RuntimeError, '采帧失败'):
                scan.weekly_scan_for_glow(lambda: None, observe, progress=progress)
        moved = sum(args['dx'] for cmd, args in client.calls if cmd == 'move_relative')
        self.assertGreater(moved, 0)
        self.assertEqual(progress['moved'], moved)
        self.assertFalse(scan._held_buttons)

    def test_frames_are_observed_in_parallel_while_right_stays_down(self):
        target = 77
        hwnd_window = SimpleNamespace(hwnd=target)
        scan = object.__new__(live.LiveInput)
        scan.size = (1920, 1080)
        scan.target = target
        scan.hwnd_window = hwnd_window
        scan.capture = SimpleNamespace(hwnd_window=hwnd_window)
        scan.point = None
        drag = _Drag(self, start=(100, 540))
        scan.move = lambda x, y: drag.pos.__setitem__(slice(None), [x, y])
        scan._wait_keys_clear = lambda guard=None: None

        with patch.object(live.win32gui, 'ClientToScreen', side_effect=lambda h, pt: tuple(pt)), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=target), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=drag.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=drag.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=drag.recenter):
            seen = []

            def observe():
                seen.append(drag.down)
                return (960, 300) if drag.moved >= 28 else None

            result = scan.weekly_scan_for_glow(lambda: None, observe, max_units=18000)

        self.assertEqual(result, (960, 300))
        self.assertFalse(drag.down)
        self.assertTrue(any(seen), '识别应在右键仍按住时并行看到画面')
        self.assertEqual(drag.events[0], ('down',))
        self.assertEqual(drag.events[-1], ('up',))
        self.assertGreaterEqual(drag.moved, 28)
        self.assertLess(drag.moved, 18000)

    def test_observer_error_propagates_and_releases_right_button(self):
        target = 77
        hwnd_window = SimpleNamespace(hwnd=target)
        scan = object.__new__(live.LiveInput)
        scan.size = (1920, 1080)
        scan.target = target
        scan.hwnd_window = hwnd_window
        scan.capture = SimpleNamespace(hwnd_window=hwnd_window)
        scan.point = None
        drag = _Drag(self, start=(100, 540))
        scan.move = lambda x, y: drag.pos.__setitem__(slice(None), [x, y])
        scan._wait_keys_clear = lambda guard=None: None

        progress = {}

        def observe():
            if drag.moved:
                raise RuntimeError('采帧失败')

        with patch.object(live.win32gui, 'ClientToScreen', side_effect=lambda h, pt: tuple(pt)), \
                patch.object(live.win32gui, 'WindowFromPoint', return_value=target), \
                patch.object(live.win32gui, 'GetCursorPos', side_effect=drag.cursor), \
                patch.object(live.win32api, 'mouse_event', side_effect=drag.emit), \
                patch.object(live.win32api, 'SetCursorPos', side_effect=drag.recenter):
            with self.assertRaisesRegex(RuntimeError, '采帧失败'):
                scan.weekly_scan_for_glow(lambda: None, observe, max_units=18000, progress=progress)

        self.assertFalse(drag.down)
        self.assertEqual(progress['moved'], drag.moved)
        self.assertEqual(drag.events[-1], ('up',))


if __name__ == '__main__':
    import unittest
    unittest.main()
