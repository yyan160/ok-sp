import unittest

import numpy as np

from src.daily_flow.modules import coffee


class OptionalCupTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.frame[337:352, 1446:1471] = 220
        self.frame[244:306, 277:329, :3] = np.tile(
            [0, 255], (62, 26))[:, :, None]

    def matching(self, panel, ingredient="milk"):
        def hit(name, x, y, r, b, threshold=.90):
            marks = {panel: (1485, 162),
                     'cups' if panel == 'beans' else 'syrup': (1484, 380)}
            name = name.rsplit('coffee_', 1)[-1]
            if name == 'fruit' and x <= 204 < r:
                return (204, 273)
            if name == ingredient and x <= 304 < r and threshold <= .929:
                return (304, 273)
            return marks.get(name)
        return hit

    def test_milk_without_cup_selects_only_bean_on_first_panel(self):
        hit = self.matching('beans')
        state = coffee.Player().step(self.frame, None, hit)
        self.assertEqual(state.get('cards'), ('fruit', 'milk'), state)
        self.assertEqual(state.get('label'), '果香型', state)
        self.frame[211:239, 1535:1563, :3] = 230
        self.frame[974:1003, 1644:1721, :3] = 230
        def ready(name, *args, **kwargs):
            return (1668, 988) if name.endswith('coffee_next') else hit(name, *args, **kwargs)
        state = coffee.Player().step(self.frame, None, ready)
        self.assertEqual(state.get('label'), '下一步', state)

    def test_milk_without_cup_selects_milk_on_second_panel(self):
        state = coffee.Player().step(self.frame, None, self.matching('extras'))
        self.assertEqual(state.get('label'), '牛奶', state)
        self.assertEqual(state.get('click'), (1506, 277), state)

    def test_cream_without_cup_matches_on_both_panels(self):
        bean = coffee.Player().step(self.frame, None, self.matching('beans', 'cream'))
        extra = coffee.Player().step(self.frame, None, self.matching('extras', 'cream'))
        self.assertEqual(bean.get('cards'), ('fruit', 'cream'), bean)
        self.assertEqual(bean.get('label'), '果香型', bean)
        self.assertEqual(extra.get('label'), '雪顶', extra)
        self.assertEqual(extra.get('click'), (1506, 729), extra)

    def test_ice_has_to_be_confirmed_on_panel_and_is_not_a_cup(self):
        from unittest.mock import patch
        bean = coffee.Player().step(self.frame, None, self.matching('beans', 'ice'))
        self.assertEqual(bean.get('cards'), ('fruit', 'ice'), bean)
        def label(frame, task, x, y, r, b):
            return ('冰块',) if x == 1589 else ()
        with patch.object(coffee, 'read_region_words', side_effect=label):
            extra = coffee.Player().step(self.frame, None, self.matching('extras', 'ice'))
        self.assertEqual(extra.get('label'), '冰块', extra)
        self.assertEqual(extra.get('click'), (1651, 277), extra)
        with patch.object(coffee, 'read_region_words', return_value=()):
            self.assertNotIn('click', coffee.Player().step(self.frame, None, self.matching('extras', 'ice')))

    def test_same_ingredient_remains_valid_when_icon_is_shifted(self):
        def hit(key, *args):
            return {'fruit': (187, 275), 'milk': (323, 271)}.get(key)
        self.assertEqual(coffee._order(self.frame, hit), ('fruit', 'milk'))
