"""红藤题头、地点与交互提示的离线替身。"""
import unittest

from src.daily_flow.modules import vine_nav

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


@unittest.skipIf(np is None, '需要 NumPy')
class VineNavigationTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def read(self, markers):
        def hit(name, x, y, r, b, threshold=.9):
            key = name.removeprefix('vine_nav_')
            point = markers.get(key)
            if point:
                self.assertTrue(x <= point[0] < r and y <= point[1] < b)
            return point
        return vine_nav.step(self.frame, None, hit)

    def test_travel_requires_matching_map_and_lit_button(self):
        markers = dict(map=(1457, 62), location=(1485, 133), pin=(148, 270), travel=(1618, 988))
        self.assertIsNone(self.read(markers))
        self.frame[980:995, 1574:1654] = 240
        self.assertEqual(self.read(markers), ('travel', (1618, 988)))
        for key in markers:
            self.assertIsNone(self.read(dict(markers, **{key: None})))
        self.assertIsNone(self.read(dict(markers, hud_h=(335, 54))))

    def test_approach_stops_for_partial_prompt_and_after_interaction(self):
        hud = dict(hud_h=(335, 54), cards=(944, 266), title=(946, 312))
        self.assertEqual(self.read(hud), ('approach', 'w'))
        self.assertIsNone(self.read(dict(hud, title=(876, 313))))
        self.assertIsNone(self.read(dict(hud, key=(948, 565))))
        at_table = dict(hud_h=(335, 54), near_cards=(878, 124), near=(875, 187))
        self.assertIsNone(self.read(at_table))
        prompt = dict(at_table, key=(948, 565), prompt=(1078, 564))
        self.assertIsNone(self.read(prompt))
        self.frame[550:568, 1043:1090] = 245
        self.assertEqual(self.read(prompt), ('interact', 'f'))
        self.assertIsNone(self.read(dict(prompt, prompt=(1078, 578))))
        self.assertIsNone(self.read(dict(prompt, near_cards=None)))

    def test_ready_delegates_challenge(self):
        page = dict(vine_title=(159, 63), vine_rose=(372, 392), vine_challenge=(1681, 940))
        self.assertEqual(self.read(page), ('ready', None))
        self.assertEqual(self.read(dict(page, vine_rose=None)), ('ready', None))
        for key in ('vine_title', 'vine_challenge'):
            self.assertIsNone(self.read(dict(page, **{key: None})))
        self.assertEqual(set(vine_nav.AREAS), {'travel'})

    def test_location_ocr_fallback_for_downsampled_map(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        markers = dict(map=(1457, 62), location=None, pin=(148, 270), travel=(1618, 988))
        self.frame[980:995, 1574:1654] = 240
        task = SimpleNamespace(ocr=lambda **kwargs: [])

        def hit(name, x, y, r, b, threshold=.9):
            return markers.get(name.removeprefix('vine_nav_'))

        with patch('src.daily_flow.ocr.read_region_words', return_value=('爵区莫戈街临河区',)) as read:
            self.assertEqual(vine_nav.step(self.frame, task, hit), ('travel', (1618, 988)))
        # 真实 2K 窗口：地区行下面的装饰小字（y 152～157）会多读出一个「L08」，整行就对不上，不能读进去。
        self.assertLess(read.call_args.args[-1], 152)
        for words in ((), ('其他街区',)):
            with patch('src.daily_flow.ocr.read_region_words', return_value=words):
                self.assertIsNone(vine_nav.step(self.frame, task, hit))
