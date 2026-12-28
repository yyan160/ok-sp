"""热水不要求指定杯型。用已有模板构造订单和选中状态，不存实机截图。"""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

try:
    import cv2
    import numpy as np
    from ok.feature.FeatureSet import FeatureSet
except ImportError:
    FeatureSet = None


@skipIf(FeatureSet is None, '需要 OK 运行库')
class WaterOrderTests(TestCase):
    @classmethod
    def setUpClass(cls):
        assets = Path(__file__).resolve().parents[1] / 'assets'
        cls.fs = FeatureSet(False, str(assets/'features.json'), 0, 0,
                            template_folder=str(assets/'templates'))
        cls.fs.check_size(np.zeros((1080, 1920, 3), np.uint8))

    def setUp(self):
        from src.daily_flow.modules.coffee import Player
        self.player = Player()
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[337:352, 1446:1471] = 220
        self.task = SimpleNamespace(executor=SimpleNamespace(feature_set=self.fs))
        self.panel = 'beans'

    def place(self, *items, soft=('water',)):
        self.frame[208:340, 155:553] = 0
        for i, key in enumerate(items):
            name = 'sp_auto_coffee_' + key
            self.assertTrue(self.fs.feature_exists(name))
            icon = self.fs.feature_dict[name].mat
            if key in soft:
                # 模拟实机的匹配分：水壶约 0.88，瓶子 0.90～0.94。
                icon = cv2.GaussianBlur(icon, (13, 13), 1.75)
            h, w = icon.shape[:2]
            x = 203 + 100*i - w//2
            y = 258 if key == 'ice' else 246
            self.frame[y:y+h, x:x+w] = icon

    def hit(self, name, x, y, r, b, threshold=.90):
        from src.daily_flow.template_match import Feature, unique_hit
        key = name.removeprefix('coffee_')
        if key in (self.panel, 'cups' if self.panel == 'beans' else 'syrup', 'next'):
            return x+10, y+10
        if x != 155:
            return None
        spec = Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080))
        return unique_hit(self.frame, self.fs, spec, threshold)

    def step(self):
        return self.player.step(self.frame, self.task, self.hit)

    def test_water_before_syrup_without_cup(self):
        self.place('wood', 'water', 'nut')
        self.assertIsNone(self.hit('coffee_water', 155, 208, 553, 340, .95))
        first = self.step()
        self.assertEqual(first['cards'], ('wood', 'water', 'nut'))
        self.assertEqual(first['label'], '木香型')
        self.frame[211:239, 1825:1853] = 255
        self.frame[974:1003, 1644:1721] = 230
        self.assertEqual(self.step()['label'], '下一步')
        self.panel = 'extras'
        self.frame[211:239, 1825:1853] = 0
        self.place('fruit', 'medium', 'milk')  # 队列移动，仍应按已确认的本杯制作
        self.assertEqual(self.step()['label'], '热水')
        self.frame[211:239, 1825:1853] = 255
        self.assertEqual(self.step()['label'], '榛果糖浆')
        self.frame[437:465, 1680:1708] = 255
        self.assertEqual(self.step()['label'], '下一步')

    def test_milk_with_ice_and_small_cup(self):
        self.place('wine', 'small', 'milk', 'ice')
        state = self.step()
        self.assertEqual(state['cards'], ('wine', 'small', 'milk', 'ice'))
        self.assertEqual(state['label'], '酒香型')
        self.frame[211:239, 1680:1708] = 255
        self.assertEqual(self.step()['label'], '小杯')
        self.frame[437:465, 1535:1563] = self.frame[974:1003, 1644:1721] = 240
        self.assertEqual(self.step()['label'], '下一步')
        self.panel = 'extras'
        self.frame[211:239, 1680:1708] = self.frame[437:465, 1535:1563] = 0
        self.place('wood', 'water')  # 队列变动不改变已经锁定的配方
        with patch('src.daily_flow.modules.coffee.read_region_words',
                   side_effect=lambda f, t, x, *args: ('冰块',) if x == 1589 else ()):
            self.assertEqual(self.step()['label'], '牛奶')
            self.frame[211:239, 1535:1563] = 255
            self.assertEqual(self.step()['label'], '冰块')
            self.frame[211:239, 1680:1708] = 255
            self.assertEqual(self.step()['label'], '下一步')

    def test_milk_and_ice_need_distinct_verified_targets(self):
        self.place('wood', 'milk', 'ice')
        self.panel = 'extras'
        for columns in [(), (1444,), (1589, 1734), (1734,)]:
            with self.subTest(columns=columns), patch(
                    'src.daily_flow.modules.coffee.read_region_words',
                    side_effect=lambda f, t, x, *args: ('冰块',) if x in columns else ()):
                state = self.step()
                if columns == (1734,):
                    self.assertEqual(state['cards'], ('wood', 'milk', 'ice'))
                    self.assertEqual(state['label'], '牛奶')
                else:
                    self.assertNotIn('click', state)

    def test_water_and_syrup_both_below_the_first_limit(self):
        """实机 1280×720「大胆的新尝试」：木香型、热水、榛果，热水和榛果都差一点，要逐格复核。"""
        for syrup, at in (('vanilla', (1506, 503)), ('nut', (1651, 503)), ('sugar', (1796, 503))):
            for cup in ((), ('large',)):
                with self.subTest(syrup=syrup, cup=cup):
                    self.setUp()
                    order = ('wood', *cup, 'water', syrup)
                    self.place(*order, soft=('water', syrup))
                    for key in ('water', syrup):
                        self.assertIsNone(self.hit('coffee_' + key, 155, 208, 553, 340, .95))
                    self.assertEqual(self.step()['cards'], order)
                    self.panel = 'extras'
                    self.assertEqual(self.step()['label'], '热水')
                    self.frame[211:239, 1825:1853] = 255
                    state = self.step()
                    self.assertEqual((state['click'], state['cards']), (at, order))

    def test_second_tile_that_is_unlike_everything_still_stops(self):
        self.place('wood', 'water', 'nut', soft=('water', 'nut'))
        self.frame[246:276, 376:430] = 0
        self.assertNotIn('click', self.step())

    def test_two_soft_tiles_that_do_not_belong_together_still_stop(self):
        for order in (('wood', 'vanilla', 'nut'), ('wood', 'nut', 'water'), ('wood', 'water', 'vanilla', 'sugar')):
            with self.subTest(order):
                self.setUp()
                self.place(*order, soft=order[1:])
                self.assertNotIn('click', self.step())

    def test_unread_tile_is_named_with_its_two_best_scores(self):
        clock = [0.]
        for blank, items, soft, tile, like in (
                ((376, 430), ('wood', 'water', 'nut'), ('water', 'nut'), '第3格', None),
                (None, ('wood', 'water'), ('wood', 'water'), '第1格', '最像木香型')):
            self.setUp()
            self.task.info_set = Mock()
            self.place(*items, soft=soft)
            if blank:
                self.frame[246:276, slice(*blank)] = 0
            else:
                self.frame[246:270, 176:230] = 0
            with patch('src.daily_flow.modules.coffee.monotonic', lambda: clock[0]):
                for clock[0] in (10, 13.9, 14.1, 15, 20):
                    state = self.step()
                    self.assertNotIn('click', state)
            told = [c.args for c in self.task.info_set.call_args_list if c.args[0] == '咖啡订单']
            self.assertEqual(len(told), 1)
            self.assertEqual(told[0][1], state['unread'])
            self.assertRegex(state['unread'], f'^订单没认全：{tile} · {like or ""}' + r'.*0\.\d+.*0\.\d+')

    def test_third_slot_and_direct_extras(self):
        self.place('fruit', 'medium', 'water', 'nut')
        self.panel = 'extras'
        state = self.step()
        self.assertEqual(state['cards'], ('fruit', 'medium', 'water', 'nut'))
        self.assertEqual(state['label'], '热水')

    def test_conflicting_or_unclear_items_stop(self):
        for keys in [('wood', 'milk', 'water'), ('wood', 'nut', 'water'),
                     ('wood', 'water', 'water')]:
            with self.subTest(keys=keys):
                self.place(*keys)
                self.assertNotIn('click', self.step())
        self.place('wood', 'water', 'nut')
        self.frame[246:276, 276:330] = 0
        self.assertNotIn('click', self.step())
