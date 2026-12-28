"""真实画面在本地回放，仓库内只保留模板调用与区域约束测试。"""
import unittest
from src.daily_flow.modules.training_catalog import GROUPS, category, list_target


class _Frame:
    shape = (1080, 1920, 3)
    def __getitem__(self, key):
        return self
    def min(self, axis):
        return self
    def __gt__(self, value):
        return self
    def mean(self):
        return .99


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.seen = {'heading': (664,239), 'catalog_active': (270,508), 'potential': (351,518)}

    def hit(self, name, x, y, r, b, threshold=.9):
        pt = self.seen.get(name.removeprefix('training_'))
        return pt if pt and x <= pt[0] < r and y <= pt[1] < b else None

    def test_all_categories_and_unknown(self):
        self.assertEqual([len(items) for items in GROUPS.values()], [3,7,4,6,1])
        for group, items in GROUPS.items():
            for item in items:
                self.assertEqual(category(item), group)
        self.assertIsNone(category('不存在'))
        for target in ('不存在', '永恒与瞬息'):
            self.assertIsNone(list_target(_Frame(), self.hit, target))

    def test_scroll_only_for_visible_last_card(self):
        read = lambda: list_target(_Frame(), self.hit, '腐化实验')
        self.assertIsNone(read())
        self.seen.update(catalog_decay=(848,739), catalog_price=(779,666), potential_go=(870,666))
        self.assertEqual(read(), ('scroll', (1160,672)))
        self.seen['catalog_decay'] = (848,662)
        self.assertIsNone(read())
        self.seen.update(catalog_price=(779,796), potential_go=(870,795))
        self.assertEqual(read(), ('list', (870,795)))
        self.seen['notice'] = (960,414)
        self.assertIsNone(read())

    def test_tab_selected_card_and_matching_price(self):
        read = lambda: list_target(_Frame(), self.hit, '滚石的炮火')
        self.seen.update(gear=(352,618))
        self.assertEqual(read(), ('prep', (352,618)))
        self.seen.update(catalog_active=(270,607), gear_go=(1523,836))
        self.assertIsNone(read())
        self.seen.update(catalog_stone=(1463,324), catalog_gear_price=(1342,321))
        self.assertIsNone(read())
        self.seen['catalog_gear_price'] = (1625,321)
        self.assertEqual(read(), ('list', (1523,836)))

    def test_price_and_tab_may_be_read_when_templates_miss(self):
        self.seen.update(gear=(352,618), catalog_active=(270,607), gear_go=(1523,836), catalog_stone=(1463,324))

        def listed(price, tab=(), hit_tab=True):
            if not hit_tab:
                self.seen.pop('gear', None)
            return list_target(_Frame(), self.hit, '滚石的炮火', lambda box: list(tab if box[0] == 267 else price))
        self.assertEqual(listed([('30', 1625, 321)]), ('list', (1523,836)))
        for price in ([], [('60', 1625, 321)], [('3', 1625, 321)], [('30', 1610, 321), ('30', 1630, 321)]):
            self.assertIsNone(listed(price))
        self.assertEqual(listed([('30', 1625, 321)], [('行装整顿', 352, 618)], False), ('list', (1523,836)))
        for tab in ([], [('手法积累', 352, 618)], [('行装整', 352, 618)]):
            self.assertIsNone(listed([('30', 1625, 321)], tab, False))

    def test_direct_visible_target_and_shifted_tabs(self):
        self.seen.update(prep_entry=(352,424), target=(656,317),
                         exercise=(656,646), route=(1524,646), catalog_active=(270,316))
        self.assertEqual(list_target(_Frame(), self.hit, '实战锻炼'), ('list',(1524,646)))
        self.seen.update(catalog_active=(270,668), prep_entry=(352,388))
        self.assertEqual(list_target(_Frame(), self.hit, '资金筹集'), ('prep',(352,388)))
