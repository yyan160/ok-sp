"""由录像测小地图参数（#188）。录像由代码画出，参数对被测代码隐藏；不代表游戏内效果。"""
import contextlib
import io
import json
from math import cos, hypot, pi, radians, sin
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules.exploration import calibrate as cal
from src.daily_flow.modules.exploration.geo import angle_diff
from src.daily_flow.modules.exploration.locate import Match
from src.daily_flow.modules.exploration.replay import synthetic_map
from tests.test_explore_map import write_pack
from tools import explore_replay

BOX = 241


def recording(ground, *, center=(131, 112), outer=80, scale=1.2, rotates=True, start=(420, 330), opacity=1.0,
              turn=True, walk=True, bend=90, covered=0, frames=22, seed=1):
    """先原地转镜头，再走一个直角弯。场景另取一张地图并逐帧移动，圆边、图标、箭头和文字条都画在上面。"""
    rng = np.random.default_rng(seed)
    scene = synthetic_map(99)
    yy, xx = np.mgrid[:BOX, :BOX].astype(np.float32)
    dx, dy = xx - center[0], yy - center[1]
    inside = np.hypot(dx, dy)
    (u, v), heading, way = start, 40.0, 0.3
    for i in range(frames):
        if i < frames // 2:
            heading += 18 if turn else 0
        elif walk:
            if i == frames * 3 // 4:
                way += radians(bend)
                heading += bend if turn else 0
            u, v = u + 6 * cos(way), v + 6 * sin(way)
        a = radians(heading) if rotates else 0.0
        mapped = cv2.remap(ground, u - .5 + scale * (cos(a) * dx - sin(a) * dy), v - .5 + scale * (sin(a) * dx + cos(a) * dy),
                           cv2.INTER_LINEAR, borderValue=30).astype(np.float32)
        behind = scene[40 + 5 * i:40 + 5 * i + BOX, 30 + 11 * i:30 + 11 * i + BOX].astype(np.float32)
        image = np.where(inside <= outer, mapped * opacity + behind * (1 - opacity), behind)
        image[(inside > outer) & (inside <= outer + 3)] = 210
        for k in range(4):
            at = 2 * pi * k / 4 + .4 - a
            cv2.circle(image, (int(center[0] + outer * .6 * cos(at)), int(center[1] + outer * .6 * sin(at))), 4, 245, -1)
        cv2.rectangle(image, (center[0] - 30, int(center[1] + outer * .7)), (center[0] + 25, int(center[1] + outer * .7) + 12), 235, -1)
        cv2.circle(image, center, 6, 250, -1)
        if covered:
            image[:, :covered] = 60
        yield 1 + i / 5, np.clip(image + rng.normal(0, 3, image.shape), 0, 255).astype(np.uint8)


class CalibrateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for name, value in (('MAX_FRAMES', 16), ('TRIED', 4)):  # 减少计算量，规则不变
            less = patch.object(cal, name, value)
            less.start()
            cls.addClassCleanup(less.stop)
        cls.ground = synthetic_map(1)
        cls.features = cal.FeatureMap(cls.ground)

    def measure(self, **kw):
        return cal.calibrate(recording(self.ground, **kw), self.ground, self.features)

    def check(self, result, center, outer, scale, rotates):
        self.assertTrue(result.complete, result.notes)
        self.assertLessEqual(hypot(result.center[0] - center[0], result.center[1] - center[1]), 2.5)
        self.assertTrue(outer - 8 <= result.outer <= outer + 2, result.outer)
        self.assertTrue(4 <= result.inner <= 14, result.inner)
        self.assertLess(abs(result.scale / scale - 1), .015)
        self.assertIs(result.rotates, rotates)
        self.assertIn('试定位 4 帧', result.notes['定位'])

    def test_turning_and_fixed_maps(self):
        self.check(self.measure(), (131, 112), 80, 1.2, True)
        self.check(self.measure(rotates=False, center=(110, 125), outer=95, scale=.8, seed=2), (110, 125), 95, .8, False)

    def test_half_transparent_map(self):
        self.check(self.measure(opacity=.65, seed=3), (131, 112), 80, 1.2, True)

    def test_unusable_recordings_give_no_values(self):
        rng = np.random.default_rng(4)
        noise = [(1 + i / 5, cv2.resize(rng.integers(0, 255, (30, 30), np.uint8), (BOX, BOX))) for i in range(20)]
        black = [(1 + i / 5, np.zeros((BOX, BOX), np.uint8)) for i in range(20)]
        elsewhere = recording(synthetic_map(50), seed=5)
        for name, samples in (('噪声', noise), ('黑屏', black), ('地图外', elsewhere), ('没有画面', []),
                              ('太短', recording(self.ground, frames=6))):
            with self.subTest(name):
                result = cal.calibrate(samples, self.ground, self.features)
                self.assertEqual((result.center, result.outer, result.inner, result.scale, result.rotates), (None,) * 5)
                self.assertIn('结论', result.notes)

    def test_turning_is_unknown_without_the_right_movement(self):
        # 没转过方向：上方恒定可能只是没转，不能断定。
        for name, kw in (('地图会转但没转', dict(turn=False)), ('不转且只走直线', dict(rotates=False, bend=0)),
                         ('不转且没走动', dict(rotates=False, walk=False))):
            with self.subTest(name):
                self.assertIsNone(self.measure(**kw).rotates)
        still = self.measure(rotates=False, walk=False)
        self.assertEqual((still.center, still.outer), (None, None))
        self.assertIn('走动一段', still.notes['形状'])
        self.assertLess(abs(still.scale / 1.2 - 1), .015)

    def test_a_few_mismatched_frames_do_not_make_the_map_turn(self):
        steady = self.features.view

        def noisy(stamp, crop):
            view = steady(stamp, crop)
            if view is None or int(stamp * 5) % 8:
                return view
            turn = np.array([[0., -1.], [1., 0.]]) @ view.matrix[:, :2]
            return cal.View(stamp, crop, np.hstack([turn, view.matrix[:, 2:]]), view.inliers, view.points)
        with patch.object(self.features, 'view', noisy):
            self.assertIs(self.measure(rotates=False).rotates, False)
        with patch.object(self.features, 'view', noisy), patch.object(cal, 'NORTH_SHARE', 1.0):
            self.assertIsNone(self.measure(rotates=False).rotates)

    def test_shape_is_unknown_when_part_is_hidden_or_outside(self):
        opened = [(1 + i / 5, self.ground[200 + 6 * i:441 + 6 * i, 300 + 5 * i:541 + 5 * i].copy()) for i in range(30)]
        for name, samples in (('会转，遮住一半', recording(self.ground, covered=105)),
                              ('不转，遮住一侧', recording(self.ground, rotates=False, covered=78)),
                              ('不转，遮住一半', recording(self.ground, rotates=False, covered=105)),
                              ('超出范围', recording(self.ground, center=(50, 112))), ('一直开着大地图', opened)):
            with self.subTest(name):
                result = cal.calibrate(samples, self.ground, self.features)
                self.assertGreaterEqual(result.matched, cal.MIN_FRAMES)
                self.assertEqual((result.center, result.outer, result.inner, result.scale, result.rotates), (None,) * 5)

    def test_plain_water_is_not_taken_for_the_edge(self):
        # 小地图左侧一直是没有纹理的水面：看不出吻合，但不能把圆推向右边。
        for shift in (0, 25, 45):
            sea = self.ground.copy()
            sea[:, :350 + shift] = 90
            result = cal.calibrate(recording(sea, rotates=False, start=(420, 250)), sea)
            with self.subTest(shift=shift):
                if result.center is not None:
                    self.assertLessEqual(hypot(result.center[0] - 131, result.center[1] - 112), 3)

    def test_center_needs_the_turning_point_to_agree(self):
        with patch.object(cal, '_pivots', return_value=np.array([(140.0, 112.0)] * 6)):
            result = self.measure()
        self.assertEqual((result.center, result.outer, result.rotates), (None, None, None))
        self.assertIsNotNone(result.scale)
        self.assertIn('未得到核对', result.notes['转动'])

    def test_locator_must_agree_with_the_measured_center(self):
        class Elsewhere:
            def __init__(self, *args):
                pass

            def locate(self, crop):
                return Match('ok', (420.0 + 40, 330.0), 0.0, .9, .3, 1.0)
        with patch.object(cal, 'Matcher', Elsewhere):
            result = self.measure()
        self.assertEqual((result.center, result.outer, result.inner, result.complete), (None, None, None, False))
        self.assertIn('不一致', result.notes['定位'])

    def test_scale_must_beat_nearby_scales_and_be_steady(self):
        with patch.object(cal, '_mean_inside', side_effect=[.5, .5, .51, .5, .5]):
            self.assertIsNone(self.measure().scale)
        steady = self.features.view

        def split(stamp, crop):  # 两组画面各自一致，但比例不同
            view = steady(stamp, crop)
            return view and cal.View(stamp, crop, view.matrix * (1 + .2 * (int(stamp * 5) % 2)), view.inliers, view.points)
        with patch.object(self.features, 'view', split):
            self.assertEqual(self.measure().matched, 0)

        def drifting(stamp, crop):
            view = steady(stamp, crop)
            if view is None:
                return None
            return cal.View(stamp, crop, view.matrix * (1 + .009 * (int(stamp * 5) % 4)), view.inliers, view.points)
        with patch.object(self.features, 'view', drifting):
            self.assertIsNone(self.measure().scale)

    def test_equally_good_second_place_is_rejected(self):
        # 裁图左右两半来自地图上不同的地方，不能只挑其中一处。
        a, b = self.ground[200:420, 200:320], self.ground[400:620, 700:820]
        self.assertIsNone(self.features.view(1.0, np.hstack([a, b])))
        view = self.features.view(1.0, self.ground[200:420, 200:440])
        self.assertLess(hypot(*(view.at((0, 0)) - (200.5, 200.5))), .5)
        self.assertLess(angle_diff(view.rotation, 0), .5)


class CalibrateToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = explore_replay.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_values_come_back_in_frame_coordinates(self):
        ground = synthetic_map(1)
        folder = self.tmp / 'frames'
        folder.mkdir()
        for i, (_, crop) in enumerate(recording(ground, frames=30)):
            frame = np.zeros((1080, 1920, 3), np.uint8)
            frame[20:20 + BOX, 1500:1500 + BOX] = crop[..., None]
            (folder / f'{i:03}.png').write_bytes(cv2.imencode('.png', frame)[1].tobytes())
        root = write_pack(self.tmp)
        args = ('calibrate', folder, '--pack', root, '--fps', 5, '--near', 1640, 125, '--within', 130)
        with patch.object(explore_replay.packs, 'load_ground', return_value=ground):
            code, out, err = self.call(*args)
        result = json.loads(out)
        self.assertEqual((code, err, result['complete'], result['rotates']), (0, '', True, True))
        self.assertLessEqual(hypot(result['center'][0] - 1631, result['center'][1] - 132), 2.5)
        self.assertIn(f"--center {result['center'][0]}", result['next'])
        self.assertIn('--rotates', result['next'])
        with patch.object(explore_replay.packs, 'load_ground', return_value=synthetic_map(50)):
            code, out, _ = self.call(*args)
        result = json.loads(out)
        self.assertEqual((code, result['complete'], result['center'], result['scale']), (1, False, '无法判断', '无法判断'))
        self.assertNotIn('next', result)
        self.assertNotIn(self.tmp.name, out)

    def test_bad_position_is_reported(self):
        frames = [(i, i / 10, np.zeros((1080, 1920, 3), np.uint8)) for i in range(5)]
        origin, samples = explore_replay.calibration_samples(iter(frames), (1900, 10), 100)
        self.assertEqual((origin, samples[0][1].shape, len(samples)), ((1719, 0), (201, 201), 3))
        for near, within in (((1920, 5), 100), ((5, 5), 20), ((5, 5), 500)):
            with self.assertRaises(explore_replay.ReplayError):
                explore_replay.calibration_samples(iter(frames), near, within)
        with patch.object(explore_replay, 'CALIBRATE_FRAMES', 2), self.assertRaises(explore_replay.ReplayError):
            explore_replay.calibration_samples(iter(frames), (300, 300), 100)


if __name__ == '__main__':
    unittest.main()
