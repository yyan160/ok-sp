"""用已有图标合成高低、远近不同的招牌。读字替身只在读框包含整行时返回文字。"""
import unittest
from types import SimpleNamespace as NS

from src.daily_flow.modules import coffee_nav, vine_nav

try:
    import cv2
    import numpy as np
    from tests.test_training_reward_glow import template
except ModuleNotFoundError:
    cv2 = None


@unittest.skipIf(cv2 is None, '需要 OpenCV')
class MarkerTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.hits = {'hud_h': (335, 54)}
        self.features = {'sp_auto_'+name: NS(mat=template(name)) for name in ('vine_nav_mid_cards', 'coffee_nav_cup')}
        self.task = NS(executor=NS(feature_set=NS(feature_dict=self.features)), ocr=self.ocr)

    def ocr(self, frame, **kwargs):
        if frame.max() and (frame[:, :4].any() or frame[:, -4:].any() or frame[:4].any() or frame[-4:].any()):
            return []
        return [NS(name=self.words)] if frame.any() else []

    def step(self, route):
        return route.step(self.frame, self.task, lambda key, *a, **kw: self.hits.get(key))

    def sign(self, route, x, y, scale):
        vine = route is vine_nav
        self.words = '红藤秘弈' if vine else '咖啡工坊'
        icon = self.features['sp_auto_vine_nav_mid_cards' if vine else 'sp_auto_coffee_nav_cup'].mat
        image = cv2.resize(icon, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        h, w = image.shape[:2]
        left, top = x-w//2, y-h//2
        self.frame[top:top+h, left:left+w] = image
        line = y+round((53 if vine else 58)*scale)
        width = round(60*scale)
        self.frame[line-10:line+10, x-width:x+width] = 240

    def test_walk_to_each_sign_from_different_heights_and_distances(self):
        for route, x, heights in ((vine_nav, 920, (63, 104, 170, 226, 238, 308)),
                                  (coffee_nav, 835, (203, 240, 364, 423))):
            for y in heights:
                for scale in (.83, .91, .97, 1.05, 1.10):
                    with self.subTest(route=route, y=y, scale=scale):
                        self.frame.fill(0)
                        self.sign(route, x, y, scale)
                        self.assertEqual(self.step(route), ('approach', 'w'))

    def test_wrong_name_or_second_icon_stops_movement(self):
        for route in (vine_nav, coffee_nav):
            self.frame.fill(0)
            self.sign(route, 850, 180, .91)
            self.assertEqual(self.step(route), ('approach', 'w'))
            name = self.words
            for self.words in ('对话', '拾取', name+'分店', '咖啡工坊' if route is vine_nav else '红藤秘弈'):
                self.assertIsNone(self.step(route))
            for scale in (.91, 1.05):
                self.frame[:, 910:] = 0
                self.sign(route, 976, 280, scale)
                self.assertIsNone(self.step(route))

    def test_small_cup_still_uses_counter_alignment(self):
        self.sign(coffee_nav, 872, 423, .84)
        self.assertEqual(self.step(coffee_nav), ('align', ('d', 872)))

    def test_vine_key_and_exact_line_without_sign(self):
        self.hits['vine_nav_key'] = (948, 565)
        self.frame[555:575, 1060:1136] = 240
        self.words = '红藤秘弈'
        self.assertEqual(self.step(vine_nav), ('interact', 'f'))
        for self.words in ('交谈', '拾取', '咖啡工坊', '红藤秘弈商店'):
            self.assertIsNone(self.step(vine_nav))
        self.words = '红藤秘弈'
        self.frame.fill(0)
        self.frame[584:604, 1060:1136] = 240
        self.assertIsNone(self.step(vine_nav))

    def test_key_inside_must_be_beside_the_vine_prompt(self):
        key = template('vine_nav_key')
        self.features['sp_auto_vine_nav_key'] = NS(mat=key)
        self.hits['vine_nav_prompt'] = (1078, 564)
        self.words = '红藤秘弈'
        self.frame[555:575, 1060:1136] = 240
        self.frame[552:578, 933:957] = key[5:31, 7:31]
        self.assertEqual(self.step(vine_nav), ('interact', 'f'))
        self.words = '拾取'
        self.assertIsNone(self.step(vine_nav))
        self.words = '红藤秘弈'
        self.hits['vine_nav_prompt'] = (1078, 580)
        self.assertIsNone(self.step(vine_nav))

    def test_high_sign_and_two_signs_with_fixed_templates(self):
        self.hits.update(vine_nav_cards=(940, 104), vine_nav_title=(942, 158))
        self.assertEqual(self.step(vine_nav), ('approach', 'w'))
        self.hits.update(vine_nav_close_cards=(860, 175), vine_nav_close=(857, 235))
        self.assertIsNone(self.step(vine_nav))

    def test_fading_prompt_stops_even_with_a_matching_sign(self):
        for route, key, label in ((vine_nav, 'vine_nav_key', 'vine_nav_prompt'),
                                  (coffee_nav, 'coffee_enter_key', 'coffee_enter_hint')):
            self.frame.fill(0)
            self.sign(route, 850, 220, .95)
            self.hits.update({key: (945, 565), label: (1080, 566)})
            self.frame[555:575, 1060:1136] = 198
            self.assertIsNone(self.step(route))
            self.frame[555:575, 1060:1136] = 245
            self.assertEqual(self.step(route), ('interact', 'f') if route is vine_nav else ('ready', None))
            self.words = '对话'
            self.assertIsNone(self.step(route))
            self.hits.pop(key)
            self.assertIsNone(self.step(route))
