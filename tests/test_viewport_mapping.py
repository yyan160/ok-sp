"""#44 多比例映射：客户区、有效画面、1920×1080 识别坐标之间的换算，只用合成数据。

16:10、21:9 和黑边布局只验证几何关系，尚无实机证据，因此输入层必须继续拒绝。
"""
from types import SimpleNamespace
import unittest

from src.resolution import (ANCHORS, BASE, Viewport, client_point, normalize_frame,
                            supported_size, viewport_reason)

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None

# 验收要求的画面：整块客户区，以及两块带偏移的有效画面（黑边）。
VIEWS = {
    '1366x768': Viewport.full((1366, 768)),
    '1920x1080': Viewport.full((1920, 1080)),
    '1920x1200': Viewport.full((1920, 1200)),
    '3440x1440': Viewport.full((3440, 1440)),
    '1920x1200 黑边': Viewport((1920, 1200), (0, 60, 1920, 1080)),
    '2560x1440 偏移': Viewport((2560, 1440), (100, 40, 2304, 1296)),
    '3440x1440 黑边': Viewport((3440, 1440), (37, 20, 3366, 1400)),
}
# 中心、左右边缘、底部及四角，按停靠方式取识别坐标。
TARGETS = (('center', (960, 540)), ('left', (0, 540)), ('right', (1919, 540)),
           ('bottom', (960, 1079)), ('top', (960, 0)), ('bottom-left', (0, 1079)),
           ('bottom-right', (1919, 1079)), ('top-right', (1919, 0)))
LEGACY_16_9 = ((1280, 720), (1366, 768), (1365, 768), (1600, 900), (1592, 900), (1608, 900),
               (1920, 1080), (1920, 1079), (2048, 1152), (2560, 1440), (3582, 2025), (3840, 2160))


class GeometryTests(unittest.TestCase):
    def test_hand_computed_layouts(self):
        # 独立手算：较短边等比缩放，再按停靠方式放进有效画面。
        wide = VIEWS['3440x1440']  # 缩放 4/3，识别范围 2560×1440，两侧共余 880
        self.assertEqual(wide.reference_rect('left'), (0, 0, 2560, 1440))
        self.assertEqual(wide.reference_rect('center'), (440, 0, 2560, 1440))
        self.assertEqual(wide.reference_rect('right'), (880, 0, 2560, 1440))
        self.assertEqual(wide.to_client((960, 540), 'center'), (1720, 720))
        self.assertEqual(wide.to_client((1919, 1079), 'bottom-right'), (3439, 1439))
        tall = VIEWS['1920x1200']  # 缩放 1，上下共余 120
        self.assertEqual(tall.reference_rect('top'), (0, 0, 1920, 1080))
        self.assertEqual(tall.reference_rect('bottom'), (0, 120, 1920, 1080))
        self.assertEqual(tall.to_client((960, 1079), 'bottom'), (960, 1199))
        self.assertEqual(tall.to_client((960, 540), 'center'), (960, 600))
        bars = VIEWS['2560x1440 偏移']  # 有效画面 16:9，整块对应识别坐标，停靠方式不影响
        for anchor in ANCHORS:
            self.assertEqual(bars.reference_rect(anchor), (100, 40, 2304, 1296))
        self.assertEqual(bars.to_client((960, 540)), (100 + 1152, 40 + 648))
        self.assertEqual(VIEWS['1920x1200 黑边'].to_client((0, 0)), (0, 60))

    def test_layout_names(self):
        self.assertEqual(VIEWS['1366x768'].layout, '16:9')
        self.assertEqual(VIEWS['1920x1200'].layout, '高屏')
        self.assertEqual(VIEWS['3440x1440'].layout, '宽屏')
        self.assertEqual(VIEWS['1920x1200 黑边'].layout, '16:9+黑边')
        self.assertEqual(VIEWS['3440x1440 黑边'].layout, '宽屏+黑边')

    def test_targets_roundtrip_within_one_client_pixel(self):
        for name, view in VIEWS.items():
            for anchor, ref in TARGETS:
                with self.subTest(view=name, anchor=anchor, ref=ref):
                    c = view.to_client(ref, anchor)
                    x, y, w, h = view.area
                    self.assertTrue(x <= c[0] < x + w and y <= c[1] < y + h)
                    q = view.to_reference(c, anchor)
                    self.assertLess(abs(q[0] - ref[0]), 1)
                    self.assertLess(abs(q[1] - ref[1]), 1)
                    again = view.to_client(tuple(min(round(v), b - 1) for v, b in zip(q, BASE)), anchor)
                    self.assertLessEqual(max(abs(a - b) for a, b in zip(again, c)), 1)

    def test_every_client_pixel_roundtrips_within_one_pixel(self):
        # 映射按轴可分，逐行、逐列穷举识别范围内的全部客户区像素。
        for name, view in VIEWS.items():
            for anchor in ('left', 'center', 'right', 'top', 'bottom'):
                rx, ry, rw, rh = view.reference_rect(anchor)
                worst = 0
                for c in [(x, ry + rh // 2) for x in range(rx, rx + rw)] + \
                         [(rx + rw // 2, y) for y in range(ry, ry + rh)]:
                    q = view.to_reference(c, anchor)
                    back = view.to_client(tuple(min(round(v), b - 1) for v, b in zip(q, BASE)), anchor)
                    worst = max(worst, abs(back[0] - c[0]), abs(back[1] - c[1]))
                with self.subTest(view=name, anchor=anchor):
                    self.assertLessEqual(worst, 1)

    def test_region_box_covers_target_inside_valid_area(self):
        box = (526, 192, 1100, 286)
        for name, view in VIEWS.items():
            for anchor in ('center', 'left', 'right', 'bottom'):
                with self.subTest(view=name, anchor=anchor):
                    l, t, r, b = view.client_box(box, anchor)
                    rx, ry, rw, rh = view.reference_rect(anchor)
                    self.assertTrue(rx <= l < r <= rx + rw and ry <= t < b <= ry + rh)
                    # 覆盖识别区域，各边多出不超过 1 个客户区像素。
                    exact = [rx + box[0] * rw / 1920, ry + box[1] * rh / 1080,
                             rx + box[2] * rw / 1920, ry + box[3] * rh / 1080]
                    self.assertTrue(l <= exact[0] < l + 1 and t <= exact[1] < t + 1)
                    self.assertTrue(r - 1 < exact[2] <= r and b - 1 < exact[3] <= b)
        self.assertEqual(VIEWS['3440x1440'].client_box((0, 0, 1920, 1080), 'right'), (880, 0, 3440, 1440))

    def test_out_of_bounds_rejected_without_clamping(self):
        for name, view in VIEWS.items():
            for point in (None, (0,), (True, 0), (0, 1.5), (-1, 0), (0, -1), (1920, 0), (0, 1080)):
                with self.subTest(view=name, point=point), self.assertRaises(RuntimeError):
                    view.to_client(point)
            for box in ((0, 0, 1921, 10), (-1, 0, 10, 10), (10, 10, 10, 20), (0, 0, 10, 1081), (0, 0, 1.5, 9)):
                with self.subTest(view=name, box=box), self.assertRaises(RuntimeError):
                    view.client_box(box)
            for anchor in ('middle', None, 'Center'):
                with self.subTest(view=name, anchor=anchor), self.assertRaises(RuntimeError):
                    view.to_client((960, 540), anchor)
        # 两侧余量、上下余量和黑边都不在识别范围内，不能反算出识别坐标。
        for view, point, anchor in ((VIEWS['3440x1440'], (439, 720), 'center'),
                                    (VIEWS['3440x1440'], (3000, 720), 'left'),
                                    (VIEWS['1920x1200'], (960, 1199), 'top'),
                                    (VIEWS['1920x1200 黑边'], (960, 59), 'center'),
                                    (VIEWS['1920x1200 黑边'], (960, 1140), 'center'),
                                    (VIEWS['2560x1440 偏移'], (99, 500), 'center'),
                                    (VIEWS['2560x1440 偏移'], (2404, 500), 'center')):
            with self.subTest(point=point, anchor=anchor), self.assertRaises(RuntimeError):
                view.to_reference(point, anchor)

    def test_invalid_viewports_refused(self):
        cases = (((1920, 1080), (0, 0, 1921, 1080), '超出'), ((1920, 1080), (-1, 0, 1920, 1080), '超出'),
                 ((1920, 1080), (0, 0, 0, 1080), '超出'), ((1920, 1080), (0, 0, 1000, 600), '过小'),
                 ((1920, 1200), (0, 1, 1920, 1200), '超出'), ((1920, 1080), (0., 0, 1920, 1080), '有效区域无效'),
                 ((1920, 1080), None, '有效区域无效'), ((0, 0), (0, 0, 0, 0), '客户区尺寸无效'),
                 ((1920, 1080.), (0, 0, 1920, 1080), '客户区尺寸无效'),
                 ((8000, 4500), (0, 0, 8000, 4500), '过大'), ((2000, 700), (0, 0, 2000, 700), '过小'))
        for client, area, reason in cases:
            with self.subTest(client=client, area=area):
                self.assertIn(reason, viewport_reason(client, area))
                with self.assertRaisesRegex(RuntimeError, reason):
                    Viewport(client, area)
        with self.assertRaisesRegex(RuntimeError, '客户区尺寸无效'):
            Viewport.full(None)


class GatingTests(unittest.TestCase):
    def test_unverified_layouts_never_send_input(self):
        for name in ('1920x1200', '3440x1440', '1920x1200 黑边', '2560x1440 偏移', '3440x1440 黑边'):
            view = VIEWS[name]
            with self.subTest(view=name):
                self.assertIn('尚未验证', view.input_reason())
                with self.assertRaisesRegex(RuntimeError, '尚未验证'):
                    view.input_point((960, 540))
        # 本卡不放宽现有尺寸规则。
        for size in ((1920, 1200), (3440, 1440), (2560, 1080), (1680, 1050)):
            self.assertFalse(supported_size(size))

    def test_full_viewport_usable_exactly_when_legacy_supported(self):
        wrong = []
        for h in range(700, 2200, 13):
            for w in range(int(h * 1.7), int(h * 1.85) + 2):
                try:
                    usable = Viewport.full((w, h)).input_reason() is None
                except RuntimeError:
                    usable = False
                if usable != supported_size((w, h)):
                    wrong.append((w, h))
        self.assertEqual(wrong, [])


class Legacy16x9Tests(unittest.TestCase):
    def test_points_identical_to_client_point(self):
        for size in LEGACY_16_9:
            view = Viewport.full(size)
            for anchor in ('center', 'left', 'right', 'bottom'):
                diff = [p for p in [(x, 540) for x in range(1920)] + [(960, y) for y in range(1080)]
                        if view.input_point(p, anchor) != client_point(p, size)]
                with self.subTest(size=size, anchor=anchor):
                    self.assertEqual(diff, [])

    @unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
    def test_frames_identical_to_normalize_frame(self):
        rng = np.random.default_rng(44)
        for size in ((1366, 768), (1920, 1080), (2560, 1440), (1280, 720)):
            frame = rng.integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)
            with self.subTest(size=size):
                got = Viewport.full(size).normalize(frame, 'right')
                np.testing.assert_array_equal(got, normalize_frame(frame))
                if size == BASE:
                    self.assertIs(got, frame)

    def test_mock_frame_passes_through_like_legacy(self):
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        self.assertIs(Viewport.full((1920, 1080)).normalize(frame), normalize_frame(frame))


@unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
class SyntheticFrameTests(unittest.TestCase):
    def render(self, view, anchor, ref, radius=12):
        """按布局在客户区原始分辨率下画一个目标圆点，返回帧和目标的客户区中心（浮点）。"""
        w, h = view.client
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        x, y, aw, ah = view.area
        frame[y:y + ah, x:x + aw] = 40  # 有效画面与黑边区分开
        rx, ry, rw, rh = view.reference_rect(anchor)
        cx, cy = rx + ref[0] * rw / 1920, ry + ref[1] * rh / 1080
        cv2.circle(frame, (round(cx), round(cy)), round(radius * rh / 1080), (16, 128, 255), -1)
        return frame, (round(cx), round(cy))

    def test_target_found_and_mapped_back_within_one_pixel(self):
        targets = (('center', (960, 540)), ('left', (20, 540)), ('right', (1899, 540)),
                   ('bottom', (960, 1059)), ('bottom-right', (1899, 1059)))
        for name, view in VIEWS.items():
            for anchor, ref in targets:
                frame, drawn = self.render(view, anchor, ref)
                normalized = view.normalize(frame, anchor)
                with self.subTest(view=name, anchor=anchor):
                    self.assertEqual(normalized.shape, (1080, 1920, 3))
                    ys, xs = np.where(normalized[:, :, 2] >= 128)
                    found = round(float(xs.mean())), round(float(ys.mean()))
                    back = view.to_client(found, anchor)
                    self.assertLessEqual(max(abs(back[0] - drawn[0]), abs(back[1] - drawn[1])), 1)
                    np.testing.assert_array_equal(frame[back[1], back[0]], (16, 128, 255))

    def test_crop_contains_whole_text_box(self):
        region, text = (526, 192, 1100, 286), (600, 215, 1000, 265)
        for name, view in VIEWS.items():
            for anchor in ('center', 'right', 'bottom'):
                w, h = view.client
                frame = np.zeros((h, w, 3), dtype=np.uint8)
                l, t, r, b = view.client_box(text, anchor)
                frame[t:b, l:r] = 255
                crop = view.crop(frame, region, anchor)
                ys, xs = np.where(crop[:, :, 0] >= 128)
                with self.subTest(view=name, anchor=anchor):
                    self.assertEqual(len(xs), (r - l) * (b - t))  # 文字没有被裁掉
                    self.assertGreater(xs.min(), 0)
                    self.assertGreater(ys.min(), 0)
                    self.assertLess(xs.max(), crop.shape[1] - 1)
                    self.assertLess(ys.max(), crop.shape[0] - 1)

    def test_frame_size_must_match_client(self):
        view = VIEWS['1920x1200 黑边']
        for shape in ((1080, 1920, 3), (1200, 1921, 3)):
            with self.subTest(shape=shape), self.assertRaisesRegex(RuntimeError, '不一致'):
                view.normalize(np.zeros(shape, dtype=np.uint8))
            with self.subTest(shape=shape), self.assertRaisesRegex(RuntimeError, '不一致'):
                view.crop(np.zeros(shape, dtype=np.uint8), (0, 0, 10, 10))


class FrameGateViewportTests(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.frame_gate import FrameGate
        self.Gate = FrameGate

    def executor(self, t):
        return SimpleNamespace(_last_frame_time=t)

    def test_unverified_layout_refused_before_reading(self):
        for name in ('1920x1200', '3440x1440', '2560x1440 偏移'):
            view = VIEWS[name]
            frame = SimpleNamespace(shape=(view.client[1], view.client[0], 3))
            with self.subTest(view=name), self.assertRaisesRegex(RuntimeError, '尚未验证.*停止输入'):
                self.Gate().accept(frame, self.executor(1.), viewport=view)

    def test_size_change_and_mismatch_refused(self):
        gate = self.Gate()
        view = Viewport.full((1920, 1080))
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        self.assertIs(gate.accept(frame, self.executor(1.), viewport=view), frame)
        with self.assertRaisesRegex(RuntimeError, '画面布局由'):
            gate.accept(SimpleNamespace(shape=(768, 1366, 3)), self.executor(2.), viewport=Viewport.full((1366, 768)))
        with self.assertRaisesRegex(RuntimeError, '截图尺寸.*不一致'):
            gate.accept(SimpleNamespace(shape=(768, 1366, 3)), self.executor(3.), viewport=view)
        with self.assertRaisesRegex(RuntimeError, '绑定客户区.*不一致'):
            gate.accept(frame, self.executor(4.), client_size=(1366, 768), viewport=view)

    def test_stale_frame_check_kept(self):
        gate = self.Gate()
        view = Viewport.full((1920, 1080))
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        gate.accept(frame, self.executor(5.), viewport=view)
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(SimpleNamespace(shape=(1080, 1920, 3)), self.executor(5.), viewport=view)
        no_stamp = self.Gate()
        no_stamp.accept(frame, viewport=view)
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            no_stamp.accept(frame, viewport=view)

    def frame(self, size):
        return SimpleNamespace(shape=(size[1], size[0], 3))

    def test_viewport_then_legacy_size_change_refused(self):
        # 维护者复核（PR #56）：先传 viewport，后改用旧接口传新尺寸，必须停止。
        gate = self.Gate()
        gate.accept(self.frame((1920, 1080)), self.executor(1.), client_size=(1920, 1080),
                    viewport=Viewport.full((1920, 1080)))
        with self.assertRaisesRegex(RuntimeError, '画面布局由'):
            gate.accept(self.frame((1280, 720)), self.executor(2.), client_size=(1280, 720))
        # 被拒的帧不改变记录的布局，原尺寸仍可继续。
        gate.accept(self.frame((1920, 1080)), self.executor(3.), client_size=(1920, 1080))

    def test_legacy_then_viewport_size_change_refused(self):
        gate = self.Gate()
        gate.accept(self.frame((1920, 1080)), self.executor(1.), client_size=(1920, 1080))
        with self.assertRaisesRegex(RuntimeError, '画面布局由'):
            gate.accept(self.frame((1280, 720)), self.executor(2.), viewport=Viewport.full((1280, 720)))

    def test_same_size_switches_accepted(self):
        gate = self.Gate()
        view = Viewport.full((1920, 1080))
        frames = [self.frame((1920, 1080)) for _ in range(4)]
        self.assertIs(gate.accept(frames[0], self.executor(1.), client_size=(1920, 1080)), frames[0])
        self.assertIs(gate.accept(frames[1], self.executor(2.), viewport=view), frames[1])
        self.assertIs(gate.accept(frames[2], self.executor(3.), client_size=[1920, 1080]), frames[2])
        self.assertIs(gate.accept(frames[3], self.executor(4.), viewport=Viewport.full((1920, 1080))), frames[3])

    def test_missing_client_size_around_viewport_refused(self):
        gate = self.Gate()
        gate.accept(self.frame((1920, 1080)), self.executor(1.), viewport=Viewport.full((1920, 1080)))
        with self.assertRaisesRegex(RuntimeError, '缺少客户区尺寸'):
            gate.accept(self.frame((1920, 1080)), self.executor(2.))
        unknown = self.Gate()
        unknown.accept(self.frame((1920, 1080)), self.executor(1.))
        with self.assertRaisesRegex(RuntimeError, '未给出客户区尺寸'):
            unknown.accept(self.frame((1920, 1080)), self.executor(2.), viewport=Viewport.full((1920, 1080)))

    def test_pure_legacy_gate_unchanged(self):
        # 从未传过 viewport 的 gate：尺寸切换、省略尺寸都照原来接受，只有原有检查会拒绝。
        gate = self.Gate()
        steps = (((1920, 1080), (1920, 1080)), ((1280, 720), (1280, 720)), ((1366, 768), None),
                 ((2560, 1440), (2560, 1440)), ((1920, 1080), None))
        for i, (shape, size) in enumerate(steps, 1):
            frame = self.frame(shape)
            with self.subTest(step=i):
                self.assertIs(gate.accept(frame, self.executor(float(i)), client_size=size), frame)
        with self.assertRaisesRegex(RuntimeError, '不一致'):
            gate.accept(self.frame((1280, 720)), self.executor(9.), client_size=(1920, 1080))
        with self.assertRaisesRegex(RuntimeError, '重复或过期'):
            gate.accept(self.frame((1920, 1080)), self.executor(5.), client_size=(1920, 1080))

    @unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
    def test_16_9_viewport_matches_legacy_accept(self):
        rng = np.random.default_rng(7)
        for size in ((1366, 768), (2560, 1440)):
            frame = rng.integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)
            legacy = self.Gate().accept(frame, client_size=size)
            new = self.Gate().accept(frame, client_size=size, viewport=Viewport.full(size))
            with self.subTest(size=size):
                np.testing.assert_array_equal(new, legacy)


if __name__ == '__main__':
    unittest.main()
