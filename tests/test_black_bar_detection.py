"""#48 黑边检测：单帧候选区域、多帧稳定判断和点击换算，只用合成画面。

带黑边的布局（16:9+黑边）没有实机证据，Viewport.input_reason 必须继续拒绝输入；
这里验证的是区域、预期落点和反例，不代表实机可用。
"""
import unittest

from src.resolution import (BAR_LEVEL, BAR_MIN_PX, BASE, Viewport, client_point,
                            detect_content_area, normalize_frame)

try:
    import numpy as np
except ModuleNotFoundError:
    np = None
else:
    from src.daily_flow.frame_gate import ContentAreaTracker, FrameGate


def content(w, h, seed=0, low=30, high=230):
    """块状随机纹理，最暗像素也亮于 BAR_LEVEL，模拟有效画面。"""
    rng = np.random.default_rng(seed)
    small = rng.integers(low, high, (18, 32, 3), dtype=np.uint8)
    img = small[np.arange(h) * 18 // h][:, np.arange(w) * 32 // w]
    noise = rng.integers(0, 6, img.shape, dtype=np.uint8)
    return np.minimum(img.astype(np.uint16) + noise, 255).astype(np.uint8)


def framed(client, area, seed=0, bar_noise=8, channels=3, low=30):
    """客户区 client 中只有 area 是画面，其余为带轻微噪声的黑边。"""
    w, h = client
    rng = np.random.default_rng(seed + 1000)
    frame = rng.integers(0, bar_noise + 1, (h, w, 3), dtype=np.uint8)
    x, y, aw, ah = area
    frame[y:y + ah, x:x + aw] = content(aw, ah, seed, low=low)
    if channels == 4:
        frame = np.concatenate([frame, np.full((h, w, 1), 255, np.uint8)], axis=2)
    return frame


def dot(frame, area, ref, color=(16, 128, 255)):
    """在有效画面中对应识别坐标 ref 的位置画一个 5×5 色块，返回其客户区中心。"""
    x, y, aw, ah = area
    cx, cy = x + round(ref[0] * aw / BASE[0]), y + round(ref[1] * ah / BASE[1])
    frame[max(cy - 2, y):cy + 3, max(cx - 2, x):cx + 3, :3] = color
    return cx, cy


# 有效区域 / 识别坐标 / 预期客户区落点。预期值手算：x + round(rx·宽/1920)，y 同理。
CASES = (
    ('上下黑边 1920×1200', (1920, 1200), (0, 60, 1920, 1080),
     (((960, 540), (960, 600)), ((0, 0), (0, 60)), ((1919, 1079), (1919, 1139)))),
    ('上下黑边奇数余量 1680×1050', (1680, 1050), (0, 52, 1680, 945),
     (((960, 540), (840, 524)), ((0, 0), (0, 52)), ((1919, 1079), (1679, 996)))),  # 472.5 按 round 取偶数，与 client_point 相同
    ('左右黑边 2560×1080', (2560, 1080), (320, 0, 1920, 1080),
     (((960, 540), (1280, 540)), ((0, 0), (320, 0)), ((1919, 1079), (2239, 1079)))),
    ('四周黑边 2560×1600', (2560, 1600), (320, 260, 1920, 1080),
     (((960, 540), (1280, 800)), ((0, 0), (320, 260)), ((1919, 1079), (2239, 1339)))),
    ('无黑边 1366×768', (1366, 768), (0, 0, 1366, 768),
     (((960, 540), (683, 384)), ((0, 0), (0, 0)), ((1919, 1079), (1365, 767)))),
    ('无黑边 1920×1080', (1920, 1080), (0, 0, 1920, 1080),
     (((960, 540), (960, 540)), ((1151, 667), (1151, 667)))),
)


def dark_scene(w, h, seed=0):
    """接近全黑的场景（各像素不超过 BAR_LEVEL），单看一帧无法与黑边区分。"""
    return content(w, h, seed, low=0, high=18)


def counter_examples():
    """名称 → (画面, 原因关键字)。每一项都必须得到 None，不能给出区域。"""
    out = {}
    out['整帧全黑（加载）'] = (np.zeros((1080, 1920, 3), np.uint8), '全黑')
    f = dark_scene(1920, 1080)
    f[0], f[-1], f[:, 0], f[:, -1] = 200, 200, 200, 200  # 只有一圈细边框是亮的
    out['暗场无黑边'] = (f, '过暗')
    f = content(1920, 1080, 1)
    f[:200] = 5  # 只有上方暗（夜空），下方贴边是内容
    out['单侧暗带（夜空）'] = (f, '不对称')
    f = content(1920, 1200, 14)
    f[:120] = 6  # 16:10 客户区上方 120 行暗天空：去掉后恰为 16:9，但只有一侧
    out['单侧暗带恰成 16:9'] = (f, '不对称')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 15)
    for rows in (slice(60, 64), slice(1136, 1140)):
        f[rows] = 8
        f[rows, ::200] = 200  # 内侧 4 行只有零星亮点，边界不可靠
    out['黑边内侧几乎全暗'] = (f, '内侧')
    f = framed((1920, 1080), (0, 132, 1920, 816), 2)  # 16:9 客户区内的 2.35:1 过场黑边
    out['过场电影黑边'] = (f, '不是 16:9')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 3)
    f[1160:1180, 700:1220] = 235  # 下方黑边里的白色字幕
    out['黑边内字幕'] = (f, '不对称')
    f = dark_scene(1920, 1080, 4)
    f[400:700, 700:1200] = content(500, 300, 4)
    f[1000:, 0:120] = 200  # 贴左下边缘的按钮
    out['暗场+贴边控件'] = (f, '不对称')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 5)
    f[60:70] = 10  # 有效画面最上方 10 行恰好是暗内容
    out['黑边内侧暗内容'] = (f, '不对称')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 6)
    f[60:1140] = (f[60:1140] * 0.08).astype(np.uint8)  # 很深的半透明遮罩
    out['深色遮罩+黑边'] = (f, '')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 7)
    f[60:1140] = dark_scene(1920, 1080, 7)
    f[60:1140, 0] = f[60:1140, 1919] = 200  # 只有两侧细线是亮的
    out['黑边+暗场'] = (f, '过暗')
    f = framed((1920, 1200), (0, 60, 1920, 1080), 8)
    f[60:64] = 10
    f[1136:1140] = 10
    f[64:66] = 10
    f[1134:1136] = 10  # 两侧内侧 6 行都偏暗：区域对称但变成 1920×1068
    out['对称暗内侧（区域变形）'] = (f, '不是 16:9')
    return out


@unittest.skipIf(np is None, '需要 NumPy')
class DetectionTests(unittest.TestCase):
    def test_areas_and_expected_clicks(self):
        for name, client, area, points in CASES:
            for channels in (1, 3, 4):
                with self.subTest(case=name, channels=channels):
                    frame = framed(client, area, seed=len(name), channels=max(channels, 3))
                    if channels == 1:
                        frame = frame[..., 1].copy()
                    found, reason = detect_content_area(frame)
                    self.assertIsNone(reason)
                    self.assertEqual(found, area)
                    view = Viewport(client, found)
                    for ref, expected in points:
                        c = view.to_client(ref)
                        self.assertEqual(c, expected)
                        x, y, w, h = area
                        self.assertTrue(x <= c[0] < x + w and y <= c[1] < y + h, '落点在黑边上')

    def test_counter_examples_give_no_area(self):
        for name, (frame, word) in counter_examples().items():
            with self.subTest(case=name):
                area, reason = detect_content_area(frame)
                self.assertIsNone(area)
                self.assertIn(word, reason)

    def test_moderate_overlay_keeps_true_area_or_refuses(self):
        # 半透明遮罩逐级加深：要么仍给出真实区域，要么拒绝，绝不给出别的区域。
        base = framed((1920, 1200), (0, 60, 1920, 1080), 9)
        seen = set()
        for k in range(1, 21):
            f = base.copy()
            f[60:1140] = (f[60:1140] * (k / 20)).astype(np.uint8)
            area, reason = detect_content_area(f)
            seen.add(area)
            self.assertIn(area, {(0, 60, 1920, 1080), None}, k)
        self.assertEqual(seen, {(0, 60, 1920, 1080), None})

    def test_dim_scene_without_bars_keeps_full_area(self):
        for seed in range(5):
            f = content(1920, 1080, seed, low=0, high=60)
            self.assertEqual(detect_content_area(f), ((0, 0, 1920, 1080), None))

    def test_thin_dark_border_is_not_a_bar(self):
        f = content(1920, 1080, 10)
        f[:BAR_MIN_PX - 1] = 0
        f[-(BAR_MIN_PX - 1):] = 0
        self.assertEqual(detect_content_area(f), ((0, 0, 1920, 1080), None))

    def test_edge_hugging_control_inside_bars(self):
        f = framed((1920, 1200), (0, 60, 1920, 1080), 11)
        f[60:1140] = content(1920, 1080, 11, low=0, high=60)  # 偏暗但可见的场景
        f[60:140, 0:300] = 230  # 紧贴有效画面左上角的控件
        self.assertEqual(detect_content_area(f), ((0, 60, 1920, 1080), None))

    def test_bar_noise_at_threshold(self):
        f = framed((1920, 1200), (0, 60, 1920, 1080), 12, bar_noise=BAR_LEVEL)
        self.assertEqual(detect_content_area(f)[0], (0, 60, 1920, 1080))
        f[0, 5] = BAR_LEVEL + 1  # 黑边里一个亮点：该侧暗带变短，两侧不对称而拒绝
        self.assertIsNone(detect_content_area(f)[0])

    def test_dim_content_edge_not_counted_as_bar(self):
        # 有效画面最外 12 行是暗但可见的内容（30–38），不能并入黑边。
        f = framed((1920, 1200), (0, 60, 1920, 1080), 16)
        rng = np.random.default_rng(16)
        for rows in (slice(60, 72), slice(1128, 1140)):
            f[rows] = rng.integers(30, 39, f[rows].shape, dtype=np.uint8)
        self.assertEqual(detect_content_area(f), ((0, 60, 1920, 1080), None))

    def test_invalid_inputs(self):
        for frame in (None, np.zeros((0, 0, 3), np.uint8), np.zeros((10, 10, 3), np.float32)):
            with self.subTest(frame=getattr(frame, 'shape', frame)):
                area, reason = detect_content_area(frame)
                self.assertIsNone(area)
                self.assertTrue(reason)

    def test_frame_not_modified(self):
        f = framed((1920, 1200), (0, 60, 1920, 1080), 13)
        before = f.copy()
        detect_content_area(f)
        np.testing.assert_array_equal(f, before)


@unittest.skipIf(np is None, '需要 NumPy')
class NoBarEquivalenceTests(unittest.TestCase):
    SIZES = ((1280, 720), (1365, 768), (1366, 768), (1600, 900), (1920, 1079),
             (1920, 1080), (2560, 1440), (3840, 2160))

    def test_no_bar_frames_keep_existing_coordinates(self):
        for size in self.SIZES:
            with self.subTest(size=size):
                tracker = ContentAreaTracker()
                for i in range(3):
                    view = tracker.observe(content(*size, seed=i))
                self.assertEqual(view, Viewport.full(size))
                self.assertIsNone(view.input_reason())
                for x in range(0, 1920, 97):
                    for y in range(0, 1080, 61):
                        self.assertEqual(view.input_point((x, y)), client_point((x, y), size))
                frame = content(*size, seed=99)
                np.testing.assert_array_equal(view.normalize(frame), normalize_frame(frame))


@unittest.skipIf(np is None, '需要 NumPy')
class TrackerTests(unittest.TestCase):
    CLIENT, AREA = (1920, 1200), (0, 60, 1920, 1080)

    def bars(self, seed):
        return framed(self.CLIENT, self.AREA, seed)

    def test_single_frame_never_decides(self):
        tracker = ContentAreaTracker()
        self.assertIsNone(tracker.observe(self.bars(0)))
        self.assertIn('1/3', tracker.reason)
        self.assertIsNone(tracker.observe(self.bars(1)))
        view = tracker.observe(self.bars(2))
        self.assertEqual(view, Viewport(self.CLIENT, self.AREA))
        self.assertEqual(view.layout, '16:9+黑边')
        with self.assertRaises(ValueError):
            ContentAreaTracker(stable_frames=1)

    def test_loading_transition_invalidates_and_reacquires(self):
        tracker = ContentAreaTracker()
        for i in range(3):
            tracker.observe(self.bars(i))
        epoch = tracker.epoch
        self.assertTrue(tracker.valid(epoch))
        # 淡出、全黑、淡入：期间不给区域，旧目标作废。
        base = self.bars(3)
        fade = []
        for k in (10, 4, 1, 0, 1, 4, 10):
            f = base.copy()
            f[60:1140] = (f[60:1140] * (k / 10)).astype(np.uint8)
            fade.append(f)
        view = Viewport(self.CLIENT, self.AREA)
        results = [tracker.observe(f) for f in fade]
        # 轻度变暗仍是同一区域；接近全黑起不给区域，淡入后重新计数。
        self.assertEqual(results, [view, view, None, None, None, None, None])
        self.assertFalse(tracker.valid(epoch))
        self.assertGreater(tracker.epoch, epoch)
        self.assertIn('2/3', tracker.reason)
        self.assertEqual(tracker.observe(self.bars(22)), view)
        self.assertTrue(tracker.valid(tracker.epoch))
        self.assertFalse(tracker.valid(epoch))

    def test_single_dark_frame_drops_adopted_area(self):
        tracker = ContentAreaTracker()
        for i in range(3):
            tracker.observe(self.bars(i))
        epoch = tracker.epoch
        self.assertIsNone(tracker.observe(np.zeros((1200, 1920, 3), np.uint8)))
        self.assertIn('全黑', tracker.reason)
        self.assertFalse(tracker.valid(epoch))
        self.assertIsNone(tracker.observe(self.bars(5)))

    def test_boundary_change_invalidates_old_targets(self):
        tracker = ContentAreaTracker()
        for i in range(3):
            tracker.observe(framed((2560, 1600), (320, 260, 1920, 1080), i))
        epoch = tracker.epoch
        new_area = (160, 170, 2240, 1260)  # 同一客户区，黑边变窄
        self.assertIsNone(tracker.observe(framed((2560, 1600), new_area, 10)))
        self.assertIn('旧目标作废', tracker.reason)
        self.assertFalse(tracker.valid(epoch))
        self.assertIsNone(tracker.observe(framed((2560, 1600), new_area, 11)))
        view = tracker.observe(framed((2560, 1600), new_area, 12))
        self.assertEqual(view.area, new_area)
        self.assertEqual(view.to_client((0, 0)), (160, 170))
        self.assertEqual(view.to_client((1919, 1079)), (2399, 1429))

    def test_client_size_change_invalidates(self):
        tracker = ContentAreaTracker()
        for i in range(3):
            tracker.observe(self.bars(i))
        epoch = tracker.epoch
        self.assertIsNone(tracker.observe(content(1920, 1080, 30)))
        self.assertFalse(tracker.valid(epoch))

    def test_unstable_bounds_never_adopted(self):
        tracker = ContentAreaTracker()
        areas = ((0, 60, 1920, 1080), (0, 0, 1920, 1200))  # 黑边时有时无（如淡入的边缘）
        for i in range(12):
            frame = framed(self.CLIENT, areas[i % 2], i) if i % 2 == 0 else content(1920, 1200, i)
            self.assertIsNone(tracker.observe(frame), i)
        self.assertEqual(tracker.epoch, 0)

    def test_duplicate_frames_not_counted(self):
        tracker = ContentAreaTracker()
        f = self.bars(0)
        for _ in range(5):
            self.assertIsNone(tracker.observe(f))
        self.assertIn('新画面', tracker.reason)

        class Executor:
            _last_frame_time = 10.0
        ex, tracker = Executor(), ContentAreaTracker()
        for seed in range(3):
            self.assertIsNone(tracker.observe(self.bars(seed), ex))  # 时间戳不变：只计第一帧
        ex._last_frame_time = 11.0
        self.assertIsNone(tracker.observe(self.bars(4), ex))
        ex._last_frame_time = 12.0
        self.assertIsNotNone(tracker.observe(self.bars(5), ex))

    def test_cached_frame_object_with_advancing_timestamp_is_not_counted(self):
        # PR #59 自动审查：截图后端返回同一缓存帧对象而时间戳仍前进时，不能把一帧计成多帧。
        class Executor:
            _last_frame_time = 10.0
        ex, tracker = Executor(), ContentAreaTracker()
        cached = self.bars(0)
        for step in range(5):
            ex._last_frame_time = 10.0 + step
            self.assertIsNone(tracker.observe(cached, ex))
        self.assertIn('新画面', tracker.reason)
        ex._last_frame_time = 20.0
        self.assertIsNone(tracker.observe(self.bars(1), ex))
        ex._last_frame_time = 21.0
        self.assertIsNotNone(tracker.observe(self.bars(2), ex))  # 3 个不同的新帧才采用

    def test_detected_viewport_maps_targets_but_input_stays_disabled(self):
        for name, client, area, points in CASES[:4]:
            with self.subTest(case=name):
                tracker = ContentAreaTracker()
                for i in range(2):
                    tracker.observe(framed(client, area, i))
                frame = framed(client, area, 7, low=80)  # 纹理不暗，缩放过冲不会仿出色块
                expected = dot(frame, area, (1151, 667))
                view = tracker.observe(frame)
                self.assertEqual(view.area, area)
                # 识别：裁掉黑边后缩放到 1920×1080，色块回到原识别坐标附近。
                ref = view.normalize(frame)
                ys, xs = np.where((ref[:, :, 2] >= 200) & (ref[:, :, 0] <= 20) & (ref[:, :, 1] >= 100))
                found = round(float(xs.mean())), round(float(ys.mean()))
                self.assertLessEqual(max(abs(found[0] - 1151), abs(found[1] - 667)), 1)
                # 点击：映射保留黑边偏移，落在色块上而不是黑边。
                c = view.to_client(found)
                self.assertLessEqual(max(abs(c[0] - expected[0]), abs(c[1] - expected[1])), 2)
                np.testing.assert_array_equal(frame[c[1], c[0]], (16, 128, 255))
                # 识别框也保留偏移。
                l, t, r, b = view.client_box((0, 0, 100, 50))
                self.assertEqual((l, t), area[:2])
                # 黑边布局尚未验证：不发送输入，FrameGate 也拒绝。
                self.assertIn('尚未验证', view.input_reason())
                with self.assertRaisesRegex(RuntimeError, '尚未验证'):
                    view.input_point(found)
                with self.assertRaisesRegex(RuntimeError, '尚未验证'):
                    FrameGate().accept(frame, viewport=view)

if __name__ == '__main__':
    unittest.main()
