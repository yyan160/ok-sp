"""《永恒与瞬息》冷白∞光点的合成单测（真实帧只保存在本地报告，不进仓库）。"""
import unittest

from tests.test_weekly_review_runner import runner, tr


@unittest.skipIf(tr is None, '需要 NumPy')
class EternalGlowTests(unittest.TestCase):
    def _frame(self):
        import numpy as np
        # 低亮度冷色墙地背景：不进入白光掩膜，仅作定位衬托。
        frame = np.empty((1080, 1920, 3), np.uint8)
        frame[:] = (95, 78, 64)
        return frame

    def _star(self, frame, cx, cy, half_width=160, half_height=30):
        import cv2
        white_blue = (255, 248, 238)
        cv2.ellipse(frame, (cx, cy), (half_width, half_height), 0, 0, 360,
                    white_blue, -1, cv2.LINE_AA)
        # 五像素宽的冷白竖轴穿过∞；内侧列连续段覆盖光团上下。
        cv2.line(frame, (cx, cy - 105), (cx, cy + 105), (255, 245, 235),
                 5, cv2.LINE_AA)

    def test_finds_cold_white_infinity_with_vertical_shaft(self):
        frame = self._frame()
        self._star(frame, 1240, 455)
        point = runner._eternal_glow_point(frame)
        self.assertIsNotNone(point)
        self.assertLessEqual(abs(point[0] - 1240), 3)
        self.assertLessEqual(abs(point[1] - 455), 3)

    def test_ignores_larger_warm_orange_bbox_and_picks_true_star(self):
        import cv2
        frame = self._frame()
        cv2.ellipse(frame, (430, 390), (240, 80), 0, 0, 360,
                    (40, 170, 255), -1)
        self._star(frame, 1320, 420)
        point = runner._eternal_glow_point(frame)
        self.assertIsNotNone(point)
        self.assertLessEqual(abs(point[0] - 1320), 3)
        self.assertLessEqual(abs(point[1] - 420), 3)

    def test_rejects_dim_blue_grey_snow_blob_without_saturated_white_core(self):
        import cv2
        frame = self._frame()
        cv2.ellipse(frame, (900, 500), (210, 80), 0, 0, 360,
                    (220, 214, 204), -1)
        self.assertIsNone(runner._eternal_glow_point(frame))

    def test_rejects_narrow_white_pillar_and_small_gold_butterfly(self):
        import cv2
        frame = self._frame()
        cv2.rectangle(frame, (300, 250), (345, 630), (255, 248, 238), -1)
        cv2.ellipse(frame, (1500, 600), (24, 16), 0, 0, 360,
                    (40, 220, 255), -1)
        self.assertIsNone(runner._eternal_glow_point(frame))

    def test_wrong_shape_or_non_array_is_safe_none(self):
        self.assertIsNone(runner._eternal_glow_point(object()))
        self.assertIsNone(runner._eternal_glow_point(
            __import__('numpy').zeros((900, 1600, 3), 'uint8')))


if __name__ == '__main__':
    unittest.main()
