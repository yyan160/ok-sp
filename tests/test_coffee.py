"""仅合成输入决策测试，无游戏素材，无系统按键。"""
import unittest
try:
    import cv2
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, '需要本地 OpenCV 和 NumPy')
class CoffeeTest(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules.coffee import Player
        self.player = Player()
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[337:352, 1446:1471] = 220

    def step(self, *keys):
        order_x = {'fruit': 204, 'wine': 204, 'wood': 204,
                   'small': 304, 'medium': 304, 'large': 304,
                   'milk': 404, 'water': 404, 'vanilla': 404,
                   'nut': 404, 'sugar': 404, 'cream': 504}
        def hit(name, x, y, r, b, threshold):
            if name.removeprefix('coffee_') in keys:
                return (order_x.get(name.removeprefix("coffee_"), (x+r)//2), (y+b)//2)
        return self.player.step(self.frame, None, hit)

    def test_enter_requires_two_matching_frames_and_never_retries(self):
        def hit(name, *args, **kwargs):
            return {'coffee_enter_key': (945, 564), 'coffee_enter_hint': (1080, 566)}.get(name)

        def observe():
            return self.player.step(self.frame, None, hit)

        # 暗场残影也可能匹配模板，不能把该帧算作连续证据。
        self.assertNotIn('keys', observe())
        self.frame[552:568, 1058:1076] = 235
        self.assertNotIn('keys', observe())
        self.assertNotIn('keys', self.step('enter_key'))
        self.assertNotIn('keys', observe())
        action = observe()
        self.assertEqual((action['page'], action['keys'], action['seconds']), ('enter', ('f',), .06))
        for _ in range(3):
            self.assertNotIn('keys', observe())

    def test_peak_only_switches_to_daily_and_never_selects_another_stage(self):
        self.frame[105:138, 368:468] = 215
        peak = ('daily', 'peak_tab', 'peak_title', 'daily_tab')
        self.assertNotIn('click', self.step(*peak[:-1]))
        self.assertNotIn('click', self.step(*peak, 'active', 'stage'))
        view = self.step(*peak, 'start')
        self.assertEqual(view['page'], 'stage')
        self.assertTrue(105 <= view['click'][0] <= 265 and 90 <= view['click'][1] <= 155)
        self.frame[101:142, 113:234] = 220
        self.assertNotIn('click', self.step(*peak))
        self.assertNotIn('click', self.step('daily', 'active', 'start'))
        daily = ('daily', 'active', 'stage', 'start')
        self.assertNotIn('click', self.step(*daily))
        self.frame[919:931, 1647:1665] = 230
        self.assertEqual(self.step(*daily)['page'], 'list')

    def test_optional_entry_templates_do_not_block_existing_installations(self):
        from src.daily_flow.modules.coffee import templates
        self.assertEqual(set(templates()) - set(templates(required_only=True)),
                         {'sp_auto_coffee_' + name for name in
                          ('daily_tab', 'peak_tab', 'peak_title', 'enter_hint', 'enter_key')})

    def test_marked_and_conflicting_drink(self):
        keys = ('beans', 'cups', 'wine', 'medium')
        self.assertEqual(self.step(*keys)['label'], '酒香型')
        self.frame[211:239, 1680:1708] = 245
        self.assertEqual(self.step(*keys)['label'], '中杯')
        self.frame[437:465, 1680:1708] = 245
        self.frame[974:1003, 1644:1721] = 220
        self.assertEqual(self.step(*keys, 'next')['label'], '下一步')
        self.assertEqual(self.step(*keys, 'fruit')['page'], 'unknown')
        self.frame[211:239, 1535:1563] = 245
        self.assertNotIn('click', self.step(*keys, 'next'))

    def test_gold_ring_counts_as_selected_whether_it_glints_or_not(self):
        keys = ('beans', 'cups', 'wine', 'medium')
        mark = self.frame[211:239, 1680:1708]
        for gold in ((172, 219, 238), (135, 187, 209)):     # 同一个选中环反光亮和暗的时候
            with self.subTest(gold):
                mark[:] = 20
                cv2.circle(mark, (14, 14), 12, gold, 5)
                cv2.circle(mark, (14, 14), 5, gold, -1)
                self.assertEqual(self.step(*keys)['label'], '中杯')
        mark[:] = 20
        cv2.circle(mark, (14, 14), 12, (70, 100, 108), 2)   # 没选中时只有一圈暗边
        self.assertEqual(self.step(*keys)['label'], '酒香型')

    def test_unclear_ingredient_is_not_empty(self):
        keys = ('extras', 'syrup', 'wine', 'large')
        self.frame[253:276, 385:419] = 250
        self.assertNotIn('click', self.step(*keys))
        self.assertEqual(self.step(*keys, 'sugar', 'cream')['label'], '焦糖糖浆')
        self.assertNotIn('click', self.step(*keys, 'sugar', 'nut', 'cream'))

    def test_heat_only_once_and_no_click_on_popup(self):
        self.frame[899:909, 1661:1671] = 255
        self.assertEqual(self.step('heat', 'powder')['keys'], ('space',))
        self.assertNotIn('keys', self.step('heat', 'powder'))
        self.frame[390:724, 540:1290] = 245
        self.assertEqual(self.step('beans', 'cups', 'fruit'), {'page': 'unknown'})

    def test_result_no_consumption_or_unverified_next(self):
        for pair in [('skip', 'claim'), ('exit', 'paid')]:
            result = self.step('complete', 'stars', 'again', *pair)
            self.assertTrue(result['won'])
            self.assertIsNone(result['next'])
            self.assertIsNone(result['last'])
            self.assertNotIn('click', result)
            self.assertNotIn('keys', result)
        self.assertEqual(self.step('complete')['page'], 'transition')
        self.assertEqual(self.step('daily', 'active', 'start')['page'], 'unknown')
