"""非 1920×1080 客户区缩回模板尺寸后，控件与模板有 ±1–3% 的尺寸差，FeatureSet 应补试附近比例。

合成帧把真实模板放大 3% 贴入噪声背景，原尺寸分数低于 0.92。
"""
import re
from pathlib import Path
from unittest import TestCase, skipIf

import numpy as np

try:
    from ok.feature.FeatureSet import FeatureSet
except Exception:  # Linux/WSL 无 OK 运行库
    FeatureSet = None

import src.resolution as res
from src.daily_flow.template_match import Feature, unique_hit

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
NAME = 'sp_auto_coffee_start'


def planted(scale):
    import cv2
    path = next((ASSETS/'templates').glob(NAME + '_1920x1080_*.png'))
    x, y = map(int, re.search(r'_(\d+)_(\d+)\.png$', path.name).groups())
    t = cv2.imread(str(path))
    big = cv2.resize(t, (round(t.shape[1]*scale), round(t.shape[0]*scale)), interpolation=cv2.INTER_LINEAR)
    frame = np.random.default_rng(3).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
    frame[y:y+big.shape[0], x:x+big.shape[1]] = big
    return frame, t, (x, y, big.shape[1], big.shape[0])


def as_source(size):
    res.normalize_frame(np.zeros((size[1], size[0], 3), np.uint8))


@skipIf(FeatureSet is None, '需要 OK 运行库')
class FeatureSetScaleTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from src.template_scale import install
        install()
        cls.fs = FeatureSet(False, str(ASSETS/'features.json'), 0, 0, template_folder=str(ASSETS/'templates'))
        cls.frame, _, (x, y, w, h) = planted(1.03)
        cls.spec = Feature(NAME, ((x-60)/1920, (y-60)/1080, (x+w+60)/1920, (y+h+60)/1080))
        cls.center = (x + w/2, y + h/2)
        cls.fs.check_size(cls.frame)

    @classmethod
    def tearDownClass(cls):
        from src.template_scale import uninstall
        uninstall()
        res._LAST_SOURCE[0] = res.BASE

    def tearDown(self):
        res._LAST_SOURCE[0] = res.BASE

    def test_native_size_keeps_exact_match_only(self):
        as_source((1920, 1080))
        self.assertIsNone(unique_hit(self.frame, self.fs, self.spec))

    def test_downscaled_4k_tries_nearby_scales(self):
        as_source((3840, 2160))
        p = unique_hit(self.frame, self.fs, self.spec)
        self.assertIsNotNone(p)
        self.assertLessEqual(abs(p[0]-self.center[0]), 2)
        self.assertLessEqual(abs(p[1]-self.center[1]), 2)

    def test_default_region_search_also_compensates(self):
        as_source((3840, 2160))
        hits = self.fs.find_feature(self.frame, NAME, threshold=.92)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0].name, NAME)


@skipIf(FeatureSet is None, '需要 OK 运行库')
class AmbiguityAcrossScalesTests(TestCase):
    """两个真实控件在不同比例下各自达到门槛时，仍须按多个目标拒绝。"""

    @classmethod
    def setUpClass(cls):
        from src.template_scale import install
        install()
        cls.fs = FeatureSet(False, str(ASSETS/'features.json'), 0, 0, template_folder=str(ASSETS/'templates'))

    @classmethod
    def tearDownClass(cls):
        from src.template_scale import uninstall
        uninstall()

    def setUp(self):
        from src import template_scale
        template_scale._learned.clear()
        as_source((3840, 2160))

    def tearDown(self):
        from src import template_scale
        template_scale._learned.clear()
        res._LAST_SOURCE[0] = res.BASE

    def frame(self, name, *copies):
        import cv2
        t = cv2.imread(str(next((ASSETS/'templates').glob(name + '_1920x1080_*.png'))))
        frame = np.random.default_rng(3).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
        for scale, x, y in copies:
            big = cv2.resize(t, (round(t.shape[1]*scale), round(t.shape[0]*scale)),
                             interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
            frame[y:y+big.shape[0], x:x+big.shape[1]] = big
        self.fs.check_size(frame)
        return frame

    def find(self, frame, name):
        return unique_hit(frame, self.fs, Feature(name, (380/1920, 280/1080, 980/1920, 480/1080)))

    def test_two_targets_at_different_scales_are_refused(self):
        for name in (NAME, 'sp_auto_hud_alt'):  # 长条按钮、小图标
            for one, two in ((.97, 1.03), (1.03, .97), (1., 1.03), (1., .97), (1.01, .9925), (.97, 1.0075)):
                with self.subTest(name=name, scales=(one, two)):
                    self.setUp()
                    first, second = (one, 400, 300), (two, 700, 380)
                    for alone in (first, second):
                        self.setUp()
                        self.assertIsNotNone(self.find(self.frame(name, alone), name))
                    self.setUp()
                    with self.assertRaisesRegex(RuntimeError, '多个匹配'):
                        self.find(self.frame(name, first, second), name)

    def test_learned_scale_does_not_skip_the_check(self):
        for name in (NAME, 'sp_auto_hud_alt'):
            with self.subTest(name=name):
                self.setUp()
                one = self.frame(name, (.97, 400, 300))
                self.assertIsNotNone(self.find(one, name))
                self.assertIsNotNone(self.find(one, name))  # 此时已记住比例
                with self.assertRaisesRegex(RuntimeError, '多个匹配'):
                    self.find(self.frame(name, (.97, 400, 300), (1.03, 700, 380)), name)

    def test_size_learned_while_zooming_in_does_not_hide_the_resting_size(self):
        # 战斗中央的提示放大着出现：放大途中记住的比例对不上停稳后的大小，这时也要当场认出，不能等到下次重找。
        for name in (NAME, 'sp_auto_combat_dodge_key'):
            for scale in (.97, 1.03):
                with self.subTest(name=name, scale=scale):
                    self.setUp()
                    self.assertIsNotNone(self.find(self.frame(name, (scale, 400, 300)), name))
                    self.assertIsNotNone(self.find(self.frame(name, (1., 400, 300)), name))
                    with self.assertRaisesRegex(RuntimeError, '多个匹配'):
                        self.find(self.frame(name, (1., 400, 300), (1., 700, 380)), name)

    def test_same_place_at_several_scales_is_one_target(self):
        for scale in (.97, .99, 1., 1.0075, 1.03):
            with self.subTest(scale=scale):
                self.setUp()
                frame = self.frame(NAME, (scale, 400, 300))
                for _ in range(2):
                    point = self.find(frame, NAME)
                    self.assertIsNotNone(point)
                hits = self.fs.find_feature(frame, NAME, threshold=.60, x=380/1920, y=280/1080,
                                            to_x=980/1920, to_y=480/1080, limit=16)
                self.assertEqual(len(hits), 1)
