"""桌边商品价格、库存上限和九张手牌准入，不发送游戏输入。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import numpy as np

from src.daily_flow.modules import vine_shop_goods as goods


class ShopBoundaryTests(unittest.TestCase):
    def test_reading_the_table_and_goods_does_not_load_transactions(self):
        code = """
import sys
import numpy as np
from src.daily_flow.modules import vine, vine_shop_goods as goods

frame = np.zeros((1080, 1920, 3), np.uint8)
def hit(name, *args, **kwargs):
    if name in ('vine_refresh', 'vine_shop', 'vine_next', 'vine_shop_ledger'):
        return (10, 20)

assert vine.shop_page(frame, hit) == (10, 20)
assert goods.read_offers(frame, None, hit, 5) == ()
for name in ('vine_shop', 'vine_sale'):
    assert 'src.daily_flow.modules.' + name not in sys.modules, name
"""
        subprocess.run([sys.executable, '-B', '-c', code], cwd=Path(__file__).resolve().parents[1], check=True)

    def test_transaction_entry_reuses_the_reader_and_keeps_its_extra_checks(self):
        from src.daily_flow.modules import vine_shop
        self.assertIs(vine_shop.Offer, goods.Offer)
        self.assertIs(vine_shop.shop_page, goods.shop_page)
        self.assertIs(vine_shop._shop, goods.shop_ready)
        visible = {'vine_refresh', 'vine_shop', 'vine_next'}

        def hit(name, *args, **kwargs):
            if name in visible:
                return (10, 20)

        self.assertEqual(goods.shop_page(None, hit), (10, 20))
        self.assertFalse(goods.shop_ready(None, hit))
        visible.add('vine_shop_ledger')
        self.assertTrue(goods.shop_ready(None, hit))
        visible.add('vine_notice')
        self.assertFalse(goods.shop_ready(None, hit))


class GoodsTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.task = SimpleNamespace(vine_hand_count=8)
        self.stock = {'white': '知情者3/5', 'red': '火漆印章1/2'}
        self.slots = {}
        self.notices = {}
        self.enterContext(patch.object(goods, 'shop_ready', return_value=True))
        self.enterContext(patch.object(goods, '_read', side_effect=self.read))

    def add(self, slot, category, name, text, price):
        x, y = slot
        self.slots[slot] = (name, text, str(price))
        self.frame[290+y:470+y, 449+x:463+x] = {
            'white': (180, 180, 180), 'red': (50, 40, 150), 'upgrade': (30, 140, 170)
        }[category]

    def read(self, frame, task, x, y, r, b):
        if x == 246:
            return (self.stock['white'],)
        if x == 1534:
            return (self.stock['red'],)
        if (x, y) in ((273, 371), (1550, 324)):
            return (self.notices.get((x, y), ''),)
        for sx, sy in goods.SLOTS:
            if (x, y) == (821+sx, 460+sy) and (sx, sy) in self.slots:
                return self.slots[sx, sy][2], '购买'
            if (x, y) == (589+sx, 285+sy) and (sx, sy) in self.slots:
                return self.slots[sx, sy][:2]
        return ()

    def hit(self, name, x, y, r, b, **kw):
        return next(((894+sx, 475+sy) for sx, sy in self.slots
                     if (x, y) == (851+sx, 450+sy)), None)

    def offers(self, clues=20, **kwargs):
        return goods.read_offers(self.frame, self.task, self.hit, clues, **kwargs)

    def test_correct_only_known_white_names_with_their_own_effect(self):
        pair = '普通打出的传闻包含成对类型+50传闻狡猾:可信度+10'
        rose = '普通蔷薇花色传闻计分时+3可信度'
        self.add((0, 0), 'white', '李生之冠', pair, 6)
        self.add((540, 0), 'white', '血薔之冠', rose, 5)
        self.add((0, 222), 'white', '李生之冠', rose, 6)
        self.add((540, 222), 'white', '血薔之冠', pair, 5)
        self.assertEqual([(o.name, o.kind, o.description) for o in self.offers()],
                         [('孪生之冠', '孪生之冠', pair), ('血蔷之冠', '血蔷之冠', rose)])
        self.add((0, 0), 'white', '李生之冠', pair.replace('+50', '+5'), 6)
        self.add((540, 0), 'white', '血薔之冠', rose, 19)
        self.assertEqual(self.offers(), ())

    def test_income_knower_needs_the_exact_income_effect(self):
        self.add((0, 0), 'white', '白银生长', '普通回合结束时获得4则秘密线索。', 5)
        self.add((540, 0), 'white', '白银生长', '回合结束时获得5则秘密线索。', 5)
        self.add((0, 222), 'white', '其他商品', '回合结束时获得4则秘密线索。', 5)
        self.assertEqual([(o.name, o.slot) for o in self.offers()], [('白银生长', (0, 0))])

    def test_two_digit_prices_are_read_whole(self):
        """带强化的知情者卖 10、11 条线索。买得起才算，读不成 1 到 18 的不算。"""
        text = '普通蔷薇花色传闻计分时+3可信度愉悦:可信度x1.5'
        for price, clues, bought in ((10, 10, True), (11, 20, True), (18, 18, True), (10, 9, False),
                                     (0, 20, False), (19, 30, False), (100, 200, False), ('1O', 20, False)):
            with self.subTest(price=price, clues=clues):
                self.add((0, 0), 'white', '血蔷之冠', text, price)
                self.assertEqual([(o.name, o.price) for o in self.offers(clues)], [('血蔷之冠', price)] if bought else [])

    def test_full_inventory_skips_white_and_red_but_keeps_yellow(self):
        self.stock.update(white='知情者5/5', red='火漆印章2/2')
        self.add((0, 0), 'white', '双子之冠', '打出的传闻包含成对类型+50传闻', 3)
        self.add((540, 0), 'red', '献礼', '为1张选定传闻添加效果', 3)
        self.add((0, 222), 'upgrade', '三花拉格', '提升三方等级,+20传闻+2可信度', 3)
        offers = self.offers()
        self.assertEqual([(o.kind, o.delta, o.price) for o in offers], [('三方', (20, 2), 3)])
        self.assertEqual(len(self.offers(include_full=True)), 3)

    def test_prices_ownership_and_upgrade_first(self):
        self.add((0, 0), 'white', '特权', '普通手牌上限+1狡猾:可信度+10', 7)
        self.add((540, 0), 'red', '结晶', '将最多3张选定传闻转换为雪花花色', 2)
        self.add((0, 222), 'upgrade', '烟熏拉格', '提升三二互证等级,+25传闻+3可信度', 3)
        offers = self.offers()
        self.assertEqual([o.category for o in offers], ['upgrade', 'white', 'red'])
        self.assertEqual([(o.price, o.owned, o.effect) for o in offers[1:]],
                         [(7, 3, 'hand_limit'), (2, 1, '')])
        self.assertEqual([o.price for o in self.offers(2)], [2])

    def test_hand_size_unknown_or_nine_cannot_buy_ten_cards(self):
        self.add((0, 0), 'white', '特权', '手牌上限+1', 7)
        self.assertEqual(len(self.offers()), 1)
        for value in (None, 9):
            self.task.vine_hand_count = value
            self.assertEqual(self.offers(), ())

    def test_only_corresponding_full_inventory_notice_is_a_cap(self):
        self.notices[(273, 371)] = '已满'
        self.notices[(1550, 324)] = '已满'
        self.assertFalse(goods.full_notice(self.frame, self.task, 'red'))
        self.stock['white'] = '知情者5/5'
        self.assertTrue(goods.full_notice(self.frame, self.task, 'white'))
        self.assertFalse(goods.full_notice(self.frame, self.task, 'red'))
        self.stock['red'] = '火漆印章2/2'
        self.assertTrue(goods.full_notice(self.frame, self.task, 'red'))
        self.stock['red'] = '火漆印章?/2'
        self.assertIsNone(goods.owned_count(self.frame, self.task, 'red'))
        self.assertFalse(goods.full_notice(self.frame, self.task, 'red'))

    def test_unknown_effect_price_and_unsupported_rule_change_are_skipped(self):
        self.add((0, 0), 'upgrade', '衰变', '摧毁最多2张选定传闻', 3)
        self.add((540, 0), 'white', '次数', '出牌次数+1', 3)
        self.add((0, 222), 'upgrade', '三花拉格', '提升三方等级,+20传闻+2可信度', 4)
        self.assertEqual(self.offers(), ())

    def test_passive_knower_does_not_change_counters(self):
        self.add((0, 0), 'white', '节俭', '每有1次剩余弃牌次数,这名知情者获得+25传闻', 5)
        self.add((540, 0), 'white', '穷途之冠', '剩余弃牌次数大于等于2时+15可信度', 5)
        self.add((0, 222), 'white', '节俭', '剩余弃牌次数+1,提升传闻', 6)
        self.assertEqual([o.name for o in self.offers()], ['节俭', '穷途之冠'])
