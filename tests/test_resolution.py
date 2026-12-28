"""离线验证识别帧和客户区坐标互相对应，不连接游戏。"""
from types import SimpleNamespace
import unittest

from src.resolution import client_point, normalize_frame, size_problem, supported_size, unsupported_reason

SIZES = ((1280, 720), (1366, 768), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160))

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None


class ResolutionTests(unittest.TestCase):
    def test_any_16_9_size_in_range(self):
        for size in SIZES + ((1920, 1079), (1365, 768), (2048, 1152)):
            with self.subTest(size=size):
                self.assertIsNone(unsupported_reason(size))
                self.assertTrue(supported_size(size))

    def test_aspect_boundary_is_inclusive_and_exact(self):
        # 0.5% 端点：200·|9w-16h| == 16h 时接受，多 1 像素即拒绝。
        for size in ((1592, 900), (1608, 900), (1990, 1125), (2388, 1350),
                     (2786, 1575), (3184, 1800), (3582, 2025)):
            with self.subTest(size=size):
                self.assertTrue(supported_size(size))
        for size in ((1591, 900), (1609, 900), (1989, 1125), (3581, 2025)):
            with self.subTest(size=size):
                self.assertIn('不是 16:9', unsupported_reason(size))

    def test_integer_rule_over_whole_size_range(self):
        wrong = [(w, h) for w in range(1280, 3841) for h in range(720, 2161)
                 if supported_size((w, h)) != (200 * abs(9 * w - 16 * h) <= 16 * h)]
        self.assertEqual(wrong, [])

    def test_unsupported_sizes_give_reason_and_never_map(self):
        cases = {None: '无效', 1920: '无效', (1920,): '无效', (1920, 1080, 3): '无效', (1920., 1080): '无效',
                 (0, 0): '无效', (1920, 1200): '不是 16:9', (1440, 1080): '不是 16:9', (1080, 1920): '不是 16:9',
                 (1920, 1050): '不是 16:9', (1024, 576): '过小', (1278, 719): '过小', (5120, 2880): '过大'}
        for size, reason in cases.items():
            with self.subTest(size=size):
                self.assertFalse(supported_size(size))
                self.assertIn(reason, unsupported_reason(size))
                with self.assertRaisesRegex(RuntimeError, reason):
                    client_point((960, 540), size)

    def test_players_get_a_plain_sentence(self):
        for size, text in (((1920, 1200), '分辨率不对：现在是 1920×1200，只认 16:9'), ((1024, 768), '分辨率不对：现在是 1024×768，只认 16:9'),
                           ((1024, 576), '窗口太小：现在是 1024×576，至少要 1280×720'),
                           ((5120, 2880), '分辨率太高：现在是 5120×2880，最高 3840×2160')):
            with self.subTest(size=size):
                self.assertEqual(size_problem(size), text)

    def test_client_center_and_edges(self):
        for w, h in SIZES:
            with self.subTest(size=(w, h)):
                self.assertTrue(supported_size((w, h)))
                self.assertEqual(client_point((960, 540), (w, h)), (w // 2, h // 2))
                self.assertEqual(client_point((0, 0), (w, h)), (0, 0))
                x, y = client_point((1919, 1079), (w, h))
                self.assertTrue(w-2 <= x < w and h-2 <= y < h)
        self.assertEqual(client_point((1151, 667), (1280, 720)), (767, 445))

    def test_never_clamp_invalid_points(self):
        for point in (None, (0,), (1, 2, 3), (True, 20), (0, 1.5), (-1, 40),
                      (20, -1), (1920, 0), (0, 1080)):
            with self.subTest(point=point), self.assertRaises(RuntimeError):
                client_point(point, (2560, 1440))

    def test_missing_and_mock_frames(self):
        for frame in (None, SimpleNamespace(shape=(1080, 1920, 3))):
            self.assertIs(normalize_frame(frame), frame)

    @unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
    def test_reject_unknown_array_size(self):
        for shape in ((1200, 1920, 3), (576, 1024, 3), (0,)):
            with self.subTest(shape=shape), self.assertRaises(RuntimeError):
                normalize_frame(np.zeros(shape, dtype=np.uint8))

    @unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
    def test_scaled_target_roundtrip_without_mutating_capture(self):
        original = np.zeros((1080, 1920, 3), dtype=np.uint8)
        target = (1151, 667)
        cv2.circle(original, target, 10, (16, 128, 255), -1)
        for size in SIZES:
            with self.subTest(size=size):
                capture = cv2.resize(original, size)
                normalized = normalize_frame(capture)
                self.assertEqual(capture.shape[:2], size[::-1])
                self.assertEqual(normalized.shape, original.shape)
                if size == (1920, 1080):
                    self.assertIs(normalized, capture)
                ys, xs = np.where(normalized[:, :, 2] >= 128)
                found = round(float(xs.mean())), round(float(ys.mean()))
                self.assertEqual(found, target)
                x, y = client_point(found, size)
                np.testing.assert_array_equal(capture[y, x], (16, 128, 255))
