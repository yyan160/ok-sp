"""桌边服务更换商品。只用合成画面和临时记录，不发送真实输入。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import stop_outcome
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import vine_plan, vine_sale, vine_shop as shop, vine_shop_goods as goods, vine_wait
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from src.resolution import normalize_frame


class SaleReaderTests(unittest.TestCase):
    def test_scaled_sixth_slot_reads_whole_price_and_distinguishes_similar_cards(self):
        from tests.test_vine_knowers import CARDS
        text = CARDS['镜中之冠'][0]
        card = dict(name='镜中之冠', description='普通'+text)
        held = [dict(name='众者之冠', description=CARDS['众者之冠'][0]), card]

        def ocr(frame, **kwargs):
            if 'x' in kwargs:
                self.assertEqual(frame.shape[:2], (1080, 1920))
                self.assertEqual(kwargs['threshold'], .86)
                return [NS(name='出售', center=lambda: (511, 552))]
            label = {(68, 220): card['name'], (250, 418): text, (56, 64): price}
            return [NS(name=label[frame.shape[:2]])]

        task = NS(ocr=ocr)
        self.addCleanup(normalize_frame, np.zeros((1080, 1920, 3), np.uint8))
        for w, h in ((2560, 1440), (1280, 720)):
            frame = normalize_frame(np.zeros((h, w, 3), np.uint8))
            accepted = ('3', '+3', '＋ ３', '3|', '+3|', '+3｜')
            for price in (*accepted, '-3', '+ 30', '+30', '+2', '31', '3|1'):
                with self.subTest(size=(w, h), price=price):
                    actual = vine_sale.read_sale(frame, task, 552, card, held, 3)
                    expected = vine_sale.Sale((511, 552), 3) if price in accepted else None
                    self.assertEqual(actual, expected)


class ShopCase(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = ActionJournal(Path(folder.name)/'pending.json')
        self.journal = self.root.vine_shop()
        self.strategy = vine_plan.Strategy()
        self.strategy.policy = vine_plan.CLASSIC_POLICY
        self.strategy.role = 1
        self.strategy.round = '13/14'
        self.task = NS(config={shop.OPTION: True, '自动更换商品': True}, sleep=lambda s: None, info_set=lambda *a: None)
        self.lease = NS(assert_valid=lambda: None)
        self.native = NS(point=None, click_client=self.click, center_cursor=self.center)
        self.moves = []
        self.sent = []
        self.verified = []
        self.before = lambda: None
        self.after = self.change
        self.balance = 30
        self.price = '4'
        self.button = '更换'
        self.names = ['甲甲', '乙乙', '', '丁丁']
        self.missing = set()
        self.dialog = ''
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        for x, y in goods.SLOTS:
            self.frame[460+y:490+y, 865+x:922+x] = 220
        self.frame[948:987, 705:789] = 220
        icon = np.zeros((47, 41, 3), np.uint8)
        icon[5:36, 6:30] = (22, 26, 105)
        icon[14:22, 14:23] = (126, 188, 190)
        self.frame[947:986, 582:616] = cv2.resize(icon, (34, 39), interpolation=cv2.INTER_AREA)
        self.enterContext(patch.object(shop, 'template_image', new=lambda *a: icon))
        self.enterContext(patch.object(shop, '_read', new=self.words))
        self.enterContext(patch.object(shop, 'lettering_confirmed', new=lambda *a: False))
        self.enterContext(patch.object(goods, 'lettering_confirmed', new=lambda *a: False))

    def clock(self):
        self.now = 0
        self.click_times = []
        self.enterContext(patch.object(vine_wait, 'monotonic', new=lambda: self.now))
        self.task.sleep = self.next_picture
        self.before = lambda: self.click_times.append(self.now)

    def next_picture(self, seconds):
        self.now += seconds if seconds == shop.LEAVE_BUTTON_DELAY else .4
        self.frame = self.frame.copy()

    def hit(self, key, x, y, *args, **kwargs):
        if key in self.missing:
            return None
        if key == 'vine_notice':
            return (960, 410) if self.dialog == '提示' else None
        if key == 'vine_refresh':
            return 747, 968
        if key in ('vine_shop', 'vine_shop_ledger', 'vine_next'):
            return 1209, 968
        for name, (dx, dy) in zip(self.names, goods.SLOTS):
            if key == 'vine_shop_empty' and (x, y) == (592+dx, 300+dy) and not name:
                return 692+dx, 401+dy
            if key == 'vine_shop_buy' and (x, y) == (851+dx, 450+dy) and name:
                return 894+dx, 475+dy

    def words(self, frame, task, x, y, r, b):
        if x == 331:
            return (str(self.balance),)
        if (x, r) == (615, 802):
            return (self.button, self.price) if self.sent else (self.price, self.button)
        for name, (dx, dy) in zip(self.names, goods.SLOTS):
            if (x, y) == (590+dx, 286+dy):
                return (name,)
        return (self.dialog,)

    def offers(self, frame, task, hit, clues, **kwargs):
        if self.names[0] == '二进之冠':
            return [shop.Offer('二进之冠', (0, 0), clues, (0, 0), (894, 475), 4, 'white', '二进之冠', 0, capacity=5)]
        if self.names[0] == '琥珀拉格':
            return [shop.Offer('成对', (15, 2), clues, (0, 0), (894, 475),
                               name='琥珀拉格', description='提升成对等级,+15传闻+2可信度')]
        return []

    def click(self, key, point, guard):
        self.native.point = None
        guard()
        self.native.point = point
        self.before()
        guard()
        self.assertEqual(self.journal.has_pending(), key not in ('vine_inspect_knower', 'vine_close_sale'))
        self.sent.append((key, point))
        if key == 'vine_inspect_knower':
            self.frame = self.frame.copy()
        self.after()

    def change(self):
        self.balance -= int(self.price)
        self.price = '5'
        self.names[2] = '丙丙' if not self.names[2] else '戊戊'

    def center(self, units, guard):
        guard()
        self.moves.append((self.native.point, units))
        self.native.point = None

    def shop(self):
        return shop.handle_shop(self.task, self.native, self.lease, self.journal,
                                lambda: (self.frame, self.hit), lambda: None, strategy=self.strategy,
                                on_verified=lambda: self.verified.append(self.balance))

    def reconnect_after_click(self, key, error=None, *, nested=False):
        """走活动入口。提交后先看到原画面，再重连，恢复后仍然只有原画面。"""
        from src.daily_flow import activities, reconnect
        from src.daily_flow.frame_gate import FrameGate, read_frame
        from tests.test_reconnect import dim, words
        from src.daily_flow.window_retry import INTERRUPTIONS
        from tests.test_vine_shop_newgame import Game

        INTERRUPTIONS.clear()       # 前面的测试可能留下急停
        self.addCleanup(INTERRUPTIONS.clear)
        self.addCleanup(reconnect._spent.reset, reconnect._spent.set(0.))
        self.clock()
        game = Game(self.root, ['shop'], **self.task.config)
        overlay = dim().base
        player = game.player()
        player.strategy = self.strategy
        player.step = lambda *a: (dict(page='stuck', label='购物结束') if self.sent else
                                 dict(page='shop', click=(1209, 968), label='下一回合'))
        self.native = game.native
        self.native.click_client = self.click
        ocr = getattr(self.task, 'ocr', game.ocr)
        game.task.ocr = lambda frame, **kw: words(frame) or ocr(frame=frame, **kw)
        game.task.sleep = self.next_picture
        act = self.after
        self.after = lambda: act() if self.sent[-1][0] != key else None

        interrupted = False

        def capture():
            nonlocal interrupted
            game.executor._last_frame_time += 1
            if not interrupted and self.sent and self.sent[-1][0] == key and self.now-self.click_times[-1] > (.3 if nested else .6):
                interrupted = True
                return overlay
            return self.frame.copy()

        def hit(frame, features, spec, threshold):
            if frame is not overlay:
                x, y = spec.region[:2]
                return self.hit(spec.name.removeprefix('sp_auto_'), round(x*1920), round(y*1080))

        def run():
            return activities.run_activity(game.task, game.native, self.lease, self.root, 'vine', lambda: player, ())

        game.task.next_frame = capture
        if nested:
            gate = FrameGate()
            game.task.next_frame = lambda: read_frame(gate, game.task, game.native, game.native.check, capture=capture)
            self.enterContext(patch.object(reconnect, 'wall_time', new=lambda: self.now))
        with patch.object(activities, 'monotonic', new=lambda: self.now), \
                patch.object(activities, 'unique_hit', new=hit):
            if error:
                with self.assertRaisesRegex(RuntimeError, error):
                    run()
            else:
                run()
        self.assertIn(('网络', '已恢复，重新核对画面'), game.infos)
        self.assertEqual([k for k, _ in self.sent if k != 'vine_inspect_knower'], [key])
        self.assertTrue(self.journal.has_pending())

    def blocked_after_click(self, key, error):
        def blocked(units, guard):
            raise WindowTemporarilyBlocked

        self.native.center_cursor = blocked
        self.after = lambda: None
        with self.assertRaisesRegex(RuntimeError, error):
            self.shop()
        self.assertEqual([k for k, _ in self.sent], [key])
        self.assertTrue(self.journal.has_pending())


class PurchaseTests(ShopCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(goods, '_read', new=self.words))
        self.clock()
        self.task.config[shop.REFRESH_OPTION] = False
        self.balance = 20
        self.held = '知情者1/4'
        self.strategy.prefer = lambda offers: max(offers, key=lambda o: o.slot, default=None)
        self.names = ['', '烟熏拉格', '', '']
        self.frame[290:470, 989:1003] = (30, 140, 170)
        self.task.ocr = lambda **kw: []
        self.after = self.pay

    def words(self, frame, task, x, y, r, b):
        if x == 246:
            return (self.held,)
        if (x, y) in ((1361, 460), (821, 682)):
            return '3|购买',
        if (x, y) == (1129, 285):
            return self.names[1], '提升三二互证等级,+25传闻+3可信度'
        if (x, y) == (589, 507):
            return self.names[2], '提升四家族等级,+40传闻+4可信度'
        return super().words(frame, task, x, y, r, b)

    def pay(self):
        self.names[1 if self.sent[-1][1] == (1434, 475) else 2] = ''
        self.balance -= 3

    def test_reconnect_keeps_purchase_pending(self):
        self.reconnect_after_click('vine_upgrade')

    def test_purchase_pending_when_capture_waits_for_reconnect(self):
        self.reconnect_after_click('vine_upgrade', nested=True)

    def test_blocked_move_keeps_purchase_pending(self):
        self.blocked_after_click('vine_upgrade', '升级结果不明')

    def test_gap_between_unchanged_frames_rules_out_retry(self):
        def wait(seconds):
            self.next_picture(seconds)
            if self.sent and .6 < self.now-self.click_times[-1] < 1:
                self.now += 3

        self.task.sleep = wait
        self.after = lambda: None
        with self.assertRaises(shop.VineShopUncertain):
            self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.journal.has_pending())

    def test_missed_then_paid_once_on_slow_frames(self):
        self.after = lambda: self.pay() if len(self.sent) == 2 else None
        self.assertEqual(self.shop(), {'三二互证': (85, 9)})
        self.assertEqual(self.sent, [('vine_upgrade', (1434, 475))]*2)
        self.assertGreaterEqual(self.click_times[1]-self.click_times[0], .4+2.5)
        self.assertEqual(self.verified, [17])
        self.assertFalse(self.journal.has_pending())

    def test_missed_click_is_found_when_reading_the_shelf_takes_long(self):
        """货架满时认一张要 1.6 秒：认字的时间不算两张画面的间隔，没点上照样能补一次。"""
        read, frames = self.hit, []

        def slow(key, x, y, *args, **kwargs):
            if key == 'vine_shop' and self.sent and (not frames or frames[-1] is not self.frame):
                frames.append(self.frame)
                self.now += 1.3
            return read(key, x, y, *args, **kwargs)
        self.hit = slow
        self.after = lambda: self.pay() if len(self.sent) == 2 else None
        self.assertEqual(self.shop(), {'三二互证': (85, 9)})
        self.assertEqual(self.sent, [('vine_upgrade', (1434, 475))]*2)
        self.assertGreater(len(frames), 3)
        self.assertFalse(self.journal.has_pending())

    def test_no_retry_when_stock_changes_during_recheck(self):
        confirm = self.journal.confirm

        def changed(token, evidence):
            confirm(token, evidence)
            self.held = '知情者2/4'

        self.journal.confirm = changed
        self.after = lambda: None
        self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.verified)
        self.assertFalse(self.journal.has_pending())

    def test_two_misses_only_skip_this_offer_in_this_shop(self):
        self.names[2] = '四彩拉格'
        self.frame[512:692, 449:463] = (30, 140, 170)
        self.after = lambda: self.pay() if len(self.sent) > 2 else None
        self.shop()
        self.assertEqual([p for _, p in self.sent], [(1434, 475)]*2 + [(894, 697)])
        self.assertEqual(self.verified, [17])
        self.assertFalse(self.journal.has_pending())
        self.shop()
        self.assertEqual(self.verified, [17, 14])
        self.assertEqual(self.sent[-1], ('vine_upgrade', (1434, 475)))

    def test_late_purchase_and_dim_next_button(self):
        self.names[2] = '四彩拉格'
        self.frame[512:692, 449:463] = (30, 140, 170)
        self.after = lambda: self.pay() if len(self.sent) == 2 else None

        def wait(seconds):
            self.next_picture(seconds)
            if len(self.sent) == 1:
                elapsed = self.now - self.click_times[0]
                if elapsed >= 2 and self.balance == 20:
                    self.pay()
                self.frame[682:712, 865:922] = 90 if elapsed < 3.5 else 220

        self.task.sleep = wait
        self.shop()
        self.assertEqual(self.verified, [17, 14])
        self.assertEqual([p for _, p in self.sent], [(1434, 475), (894, 697)])
        self.assertGreaterEqual(self.click_times[1] - self.click_times[0], 3.5)

    def test_dim_offer_after_buy_is_not_an_empty_shop_to_refresh(self):
        self.task.config[shop.REFRESH_OPTION] = True
        self.names[2] = '四彩拉格'
        self.frame[512:692, 449:463] = (30, 140, 170)

        def dim():
            self.pay()
            self.frame[682:712, 865:922] = 90

        self.after = dim
        self.shop()
        self.assertEqual(self.sent, [('vine_upgrade', (1434, 475))])
        self.assertEqual(self.verified, [17])
        self.assertFalse(self.journal.has_pending())

    def test_one_conflict_or_unreadable_frame_rules_out_retry(self):
        for field, value in [('balance', 17), ('names', ['', '', '', '']),
                             ('held', '知情者2/4'), ('held', ''), ('missing', {'vine_shop'}),
                             ('dialog', '确定'), ('missing', {'vine_shop_buy'})]:
            old = getattr(self, field)

            def wait(seconds):
                self.next_picture(seconds)
                if self.sent:
                    setattr(self, field, value if 1 < self.now-self.click_times[-1] < 1.5 else old)
            self.task.sleep = wait
            self.after = lambda: None
            with self.subTest(field=field), self.assertRaises(shop.VineShopUncertain):
                self.shop()
            self.assertEqual(len(self.sent), 1)
            self.assertTrue(self.journal.has_pending())
            self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))
            self.sent.clear()
            setattr(self, field, old)


class RefreshTests(ShopCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(shop, '_extra_offers', new=self.offers))
        self.enterContext(patch.object(goods, '_read', new=self.words))
        self.held = '知情者1/4'

    def words(self, frame, task, x, y, r, b):
        if x == 246:
            return (self.held,)
        return super().words(frame, task, x, y, r, b)

    def test_reconnect_keeps_refresh_pending(self):
        self.reconnect_after_click('vine_refresh', '未确认新商品')

    def test_refresh_pending_when_capture_waits_for_reconnect(self):
        self.reconnect_after_click('vine_refresh', '未确认新商品', nested=True)

    def test_blocked_move_keeps_refresh_pending(self):
        self.clock()
        self.blocked_after_click('vine_refresh', '未确认新商品')

    def test_missed_change_rechecks_then_counts_only_one_payment(self):
        self.clock()
        self.balance = 7
        self.after = lambda: self.change() if len(self.sent) == 2 else None
        self.shop()
        self.assertEqual(self.sent, [('vine_refresh', (747, 968))]*2)
        self.assertGreaterEqual(self.click_times[1]-self.click_times[0], 2.5 + .4)
        self.assertEqual(self.verified, [3])
        self.assertEqual(self.strategy.refreshes, 1)
        self.assertFalse(self.journal.has_pending())

    def test_two_missed_changes_leave_the_shop_clear(self):
        self.clock()
        self.after = lambda: None
        self.shop()
        self.assertEqual(len(self.sent), 2)
        self.assertFalse(self.verified)
        self.assertEqual(self.strategy.refreshes, 0)
        self.assertFalse(self.journal.has_pending())

    def test_missed_change_requires_original_price_shelf_and_stock(self):
        self.clock()
        for field, value in [('price', '5'), ('names', ['甲甲', '乙乙', '', '?']),
                             ('names', ['甲甲', '乙乙', '', '丙丙']), ('held', '知情者2/4')]:
            old = getattr(self, field)
            self.after = lambda: setattr(self, field, value)
            with self.subTest(field=field), self.assertRaisesRegex(RuntimeError, '未确认新商品'):
                self.shop()
            self.assertEqual(len(self.sent), 1)
            self.assertTrue(self.journal.has_pending())
            self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))
            self.sent.clear()
            setattr(self, field, old)

    def test_change_retry_checks_switch_again_on_hover(self):
        self.clock()
        self.after = lambda: None
        self.before = lambda: self.task.config.update(自动更换商品=not self.sent)
        self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def test_reads_each_price_twice_and_limits_each_shop(self):
        self.shop()
        self.assertEqual(self.sent, [('vine_refresh', (747, 968))]*2)
        self.assertEqual(self.verified, [26, 21])
        self.assertEqual(self.strategy.money, 21)
        self.assertFalse(self.journal.has_pending())

    def test_wait_for_shelf_animation_beyond_six_seconds(self):
        elapsed = 0

        def wait(seconds):
            nonlocal elapsed
            if self.sent:
                elapsed += seconds
                if elapsed > 6.5:
                    self.missing.clear()

        def change():
            self.change()
            self.missing.add('vine_shop')
            self.task.config[shop.REFRESH_OPTION] = False

        self.after, self.task.sleep = change, wait
        self.shop()
        self.assertEqual(self.verified, [26])
        self.assertEqual(len(self.sent), 1)

    def test_grey_refresh_after_payment_still_verifies_and_buys(self):
        self.balance = 8
        self.task.ocr = lambda **kw: [NS(name='更换'), NS(name='5|')]

        def act():
            if len(self.sent) == 1:
                self.change()
                self.names[0] = '琥珀拉格'
                # 悬停亮起，移开后灰色按钮仍然不够清楚。
                self.missing.add('vine_refresh')
            else:
                self.balance -= 3
                self.names[0] = ''

        self.after = act
        self.shop()
        self.assertEqual(self.sent, [('vine_refresh', (747, 968)), ('vine_upgrade', (894, 475))])
        self.assertEqual(self.moves, [((747, 968), 0), ((894, 475), 0)])
        self.assertEqual(self.verified, [4, 1])
        self.assertFalse(self.journal.has_pending())

    def test_move_uses_the_window_guard_and_keeps_the_pending_record(self):
        def stop():
            raise RuntimeError('已失焦')

        def lose_focus(units, guard):
            self.lease.assert_valid = stop
            self.center(units, guard)

        self.native.center_cursor = lose_focus
        with self.assertRaisesRegex(RuntimeError, '已失焦'):
            self.shop()
        self.assertFalse(self.moves)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.journal.has_pending())

    def test_blocked_move_verifies_grey_button_with_pointer_still_on_it(self):
        self.balance = 8
        self.task.ocr = lambda **kw: [NS(name='5'), NS(name='更换')]

        def blocked(units, guard):
            guard()
            self.missing.add('vine_refresh')
            raise WindowTemporarilyBlocked

        self.native.center_cursor = blocked
        self.shop()
        self.assertIn('vine_refresh', self.missing)
        self.assertEqual(self.native.point, (747, 968))
        self.assertEqual(self.verified, [4])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def test_text_alone_never_supplies_a_refresh_target(self):
        self.missing.add('vine_refresh')
        self.task.ocr = lambda **kw: [NS(name='4'), NS(name='更换')]
        self.assertTrue(shop._shop(self.frame, self.hit, self.task))
        self.shop()
        self.assertFalse(self.sent)

    def test_matched_grey_button_is_not_offered_even_if_strategy_would_pay(self):
        self.balance, self.price = 4, '5'
        self.strategy.should_refresh = lambda *args: True
        self.assertIsNone(shop._refresh_view(self.frame, self.task, self.hit))
        self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.moves)
        self.assertFalse(self.journal.has_pending())

    def test_refresh_off_still_buys_cards_and_upgrades(self):
        self.task.config['自动更换商品'] = False
        self.enterContext(patch.object(shop, '_full_notice', new=lambda *a: False))
        self.enterContext(patch.object(shop, '_owned_count', new=lambda *a: 1))

        def buy():
            self.balance -= 4 if self.names[0] == '二进之冠' else 3
            self.names[0] = ''

        self.after = buy
        for name in ('二进之冠', '琥珀拉格'):
            self.names[0] = name
            self.shop()
        self.assertEqual(self.sent, [('vine_upgrade', (894, 475))]*2)
        self.assertEqual(self.verified, [26, 23])
        self.assertEqual(self.strategy.knowers[0]['name'], '二进之冠')

    def test_refresh_off_respects_sale_switch(self):
        self.task.config['自动更换商品'] = False
        self.strategy.policy = vine_plan.ES_POLICY
        wanted = shop.Offer('二进之冠', (0, 0), 30, (0, 0), (894, 475), 4, 'white', '二进之冠', 5, capacity=5)
        with patch.object(self.strategy, 'sell_pair', return_value=(wanted, 0, 2)), \
                patch.object(vine_sale, 'execute_sale', return_value=None) as sale:
            self.task.config[vine_sale.SALE_OPTION] = False
            self.shop()
            sale.assert_not_called()
            self.task.config[vine_sale.SALE_OPTION] = True
            self.shop()
            sale.assert_called_once()
        self.assertFalse(self.sent)

    def test_shop_off_blocks_purchases_and_refresh(self):
        self.task.config[shop.OPTION] = False
        for enabled in (False, True):
            self.task.config['自动更换商品'] = enabled
            for name in ('琥珀拉格', '甲甲'):
                self.names[0] = name
                self.shop()
        self.assertFalse(self.sent)

    def test_turning_refresh_off_while_hovering_cancels_click(self):
        self.before = lambda: self.task.config.update(自动更换商品=False)
        self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.journal.has_pending())

    def test_buy_after_change_uses_new_balance_and_single_receipt(self):
        self.balance = 7
        def act():
            if len(self.sent) == 1:
                self.change()
                self.names[0] = '琥珀拉格'
            else:
                self.balance -= 3
                self.names[0] = ''
        self.after = act
        self.shop()
        self.assertEqual(self.sent, [('vine_refresh', (747, 968)), ('vine_upgrade', (894, 475))])
        self.assertEqual(self.verified, [3, 0])
        self.assertEqual(self.strategy.money, 0)

    def test_missed_upgrades_accumulate_across_refresh(self):
        self.balance = 10
        self.names[0] = '琥珀拉格'

        def act():
            if self.sent[-1][0] == 'vine_refresh':
                self.change()
                self.names[0] = '琥珀拉格'
            else:
                self.balance -= 3
                self.names[0] = ''

        self.after = act
        self.assertEqual(self.shop(), {'成对': (60, 6)})
        self.assertEqual(self.strategy.latest_levels, {'成对': (60, 6)})
        self.assertEqual(self.verified, [7, 3, 0])

    def test_only_verified_clues_button_and_complete_shelf(self):
        for field, values in [('balance', [6, None]), ('price', ['3', '5', '14', '40', '4枚', '']),
                              ('button', ['确认', '']), ('dialog', ['提示']),
                              ('missing', [{k} for k in ('vine_shop', 'vine_next', 'vine_shop_ledger',
                                                        'vine_refresh', 'vine_shop_buy', 'vine_shop_empty')])]:
            old = getattr(self, field)
            for value in values:
                with self.subTest(field=field, value=value):
                    setattr(self, field, value)
                    self.shop()
                    self.assertFalse(self.sent)
            setattr(self, field, old)
        self.frame.fill(0)
        self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.journal.has_pending())

    def test_price_line_shown_while_hovering_is_not_a_new_price(self):
        self.before = lambda: setattr(self, 'price', '4|')

        def after():
            self.price = '4'
            self.change()
        self.after = after
        self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def test_one_unreadable_name_does_not_hide_a_finished_change(self):
        def after():
            self.change()
            self.names[1] = '?'
            if len(self.sent) == 2:
                self.names[0] = '己己'  # 上一架已有一格没读出名字，要多出两件才能确定换过
        self.after = after
        self.shop()
        self.assertEqual(len(self.sent), 2)  # 两次都核对成功
        self.assertFalse(self.journal.has_pending())

    def test_moving_an_item_is_not_enough_but_a_second_copy_is(self):
        self.balance = 7
        self.frame[290:470, 989:1003] = 180
        polls = []

        def wait(seconds):
            if self.sent and not self.verified and seconds == .20:
                polls.append(seconds)
                self.names[2] = '甲甲'
                self.names[0] = '' if len(polls) <= 2 else '甲甲'
                self.names[1] = '?' if len(polls) % 2 else '乙乙'

        self.task.sleep = wait
        self.shop()
        self.assertEqual(len(polls), 4)
        self.assertEqual(self.verified, [3])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def test_goods_from_an_unread_slot_are_not_new(self):
        """原来有一格没读出名字，余额对得上，现在读到的可能只是那件换了位置。"""
        for shelf in (['乙乙', '甲甲', '丙丙', '丁丁'], ['丙丙', '甲甲', '甲甲', '丁丁'], ['?', '乙乙', '丙丙', '丁丁']):
            with self.subTest(shelf=shelf):
                self.setUp()
                self.balance = 7
                self.names = ['甲甲', '?', '丙丙', '丁丁']

                def after():
                    self.change()
                    self.names = shelf

                self.after = after
                with self.assertRaisesRegex(RuntimeError, '未确认新商品'):
                    self.shop()
                self.assertEqual(len(self.sent), 1)
                self.assertFalse(self.verified)
                self.assertTrue(self.journal.has_pending())

    def test_more_new_goods_than_unread_slots_is_a_finished_change(self):
        for old, new in ((['甲甲', '?', '丙丙', '丁丁'], ['戊戊', '己己', '丙丙', '丁丁']),
                         (['甲甲', '?', '', '丁丁'], ['甲甲', '?', '丙丙', '丁丁'])):  # 空格补了货
            with self.subTest(old=old):
                self.setUp()
                self.balance = 7
                self.names = list(old)

                def after():
                    self.change()
                    self.names = new
                    self.frame[512:692, 449:463] = (30, 140, 170)

                self.after = after
                self.shop()
                self.assertEqual(self.verified, [3])
                self.assertFalse(self.journal.has_pending())

    def test_refilled_slot_has_goods_even_when_no_name_is_readable(self):
        self.balance = 7

        def after():
            self.change()
            self.names = ['长名·甲', '乙乙+1', '丙丙2', '?']
            self.frame[512:692, 449:463] = (30, 140, 170)

        self.after = after
        self.shop()
        self.assertEqual(self.verified, [3])
        self.assertFalse(self.journal.has_pending())

    def test_unaffordable_slot_without_button_match_does_not_hide_new_goods(self):
        self.balance = 7
        original = self.hit

        def hit(key, x, y, *args, **kwargs):
            if self.sent and key == 'vine_shop_buy' and (x, y) == (851, 450):
                return None
            return original(key, x, y, *args, **kwargs)

        def words(frame, task, x, y, r, b):
            if self.sent and (x, y) == (821, 460):
                return prices.pop(0), '购买'
            if (x, y) == (821, 682):
                return '3', '购买'
            if (x, y) == (589, 507):
                return '琥珀拉格', '提升成对等级,+15传闻+2可信度'
            return self.words(frame, task, x, y, r, b)

        def after():
            if len(self.sent) == 1:
                self.change()
                self.names[2] = '琥珀拉格'
                self.frame[512:692, 449:463] = (30, 140, 170)
            else:
                self.balance -= 3
                self.names[2] = ''

        self.hit, self.after = hit, after
        self.frame[290:470, 449:463] = 180
        prices = ['3', '?', '11', '10|', '10|']
        with patch.object(goods, '_read', new=words), patch.object(shop, '_extra_offers', new=goods.read_offers):
            self.shop()
        self.assertFalse(prices)
        self.assertEqual(self.sent, [('vine_refresh', (747, 968)), ('vine_upgrade', (894, 697))])
        self.assertEqual(self.verified, [3, 0])
        self.assertFalse(self.journal.has_pending())

    def test_new_name_in_only_one_of_two_paid_frames_is_not_enough(self):
        self.balance = 7
        names = iter(('?', '新货'))

        def wait(seconds):
            if self.sent and seconds == .20:
                self.names[0] = next(names, '?')
                self.names[2] = ''

        self.task.sleep = wait
        with self.assertRaisesRegex(RuntimeError, '未确认新商品'):
            self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(self.journal.has_pending())

    def test_floating_debit_read_as_remaining_balance_needs_two_clear_frames(self):
        self.balance = 8
        polls = []

        def wait(seconds):
            if self.sent and not self.verified and seconds == .20:
                polls.append(seconds)
                self.frame[56:72, 351:361] = (45, 45, 200) if len(polls) <= 2 else 230

        self.task.sleep = wait
        self.shop()
        self.assertEqual(self.verified, [4])
        self.assertEqual(len(polls), 4)

    def test_no_readable_new_name_stays_unknown(self):
        def after():
            self.change()
            self.names = ['?']*4
        self.after = after
        with self.assertRaises(RuntimeError):
            self.shop()
        self.assertTrue(self.journal.has_pending())

    def test_confirmation_over_shop_stops_before_hover(self):
        for self.dialog in ('是否确认', '出售'):
            with self.subTest(dialog=self.dialog), self.assertRaisesRegex(RuntimeError, '出现额外确认提示'):
                self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.journal.has_pending())

    def test_original_policy_skips_refresh_checks(self):
        self.strategy.policy = vine_plan.LOCAL_POLICY
        with patch.object(shop, '_refresh_view') as view:
            self.shop()
            view.assert_not_called()

    def test_restart_from_round_win_needs_a_complete_hand_before_refresh(self):
        self.strategy.role = None
        self.strategy.round = '2/14'
        self.strategy.round_shape = (8, 3, 2)
        self.shop()
        self.assertFalse(self.sent)
        self.strategy.decide('aB kB 9B 6B 2B jR 4Y 3Y'.split(), 3, 4, 225, {})
        self.shop()
        self.assertEqual(self.verified, [26, 21])
        self.assertIsNone(self.strategy.role)

    def test_no_click_without_a_record(self):
        with patch.object(self.journal, 'begin', return_value=''), self.assertRaisesRegex(RuntimeError, '无法记录更换商品'):
            self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.verified)

    def test_before_click_rechecks_shop_price_balance_stock_and_switch(self):
        for field, value in [('balance', 31), ('price', '5'), ('dialog', '提示'), ('names', ['甲甲']*4),
                             ('names', ['甲甲', '乙乙', '?', '丁丁']),
                             ('button', '购买'), ('missing', {'vine_shop'})]:
            old = getattr(self, field)
            self.before = lambda: setattr(self, field, value)
            with self.subTest(field=field):
                self.shop()  # 没有点，这家店不再更换，接着打牌
                self.assertFalse(self.sent)
                self.assertFalse(self.journal.has_pending())
            setattr(self, field, old)
        self.before = self.task.config.clear
        with self.assertRaises(RuntimeError):
            self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.journal.has_pending())

    def test_unknown_result_keeps_record_and_never_retries(self):
        def change_price_only():
            self.balance -= 4
            self.price = '5'
        self.after = change_price_only
        run = stop_outcome.Run.begin(self.root)
        try:
            self.shop()
        except RuntimeError as error:
            result = stop_outcome.vine_result('红藤秘弈', error, {}, run)
            self.assertEqual(result.step, '局内商店')
            self.assertIn('更换商品', result.headline())
        else:
            self.fail('货架未变，不能确认')
        self.assertTrue(self.journal.has_pending())
        self.assertIn('shop_refresh', self.journal.path.read_text(encoding='utf8'))
        with self.assertRaises(RuntimeError):
            self.shop()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.verified)
        self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))

    def test_wrong_debit_or_popup_stops_before_another_press(self):
        for field, value in [('balance', 25), ('balance', 30), ('dialog', '提示'), ('dialog', '确定'),
                             ('missing', {'vine_next'}), ('names', ['乙乙', '甲甲', '', '丁丁'])]:
            def act():
                self.change()
                setattr(self, field, value)
            self.after = act
            with self.subTest(field=field, value=value), self.assertRaises(RuntimeError):
                self.shop()
            self.assertEqual(len(self.sent), 1)
            self.assertFalse(self.verified)
            self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))
            self.sent.clear()
            self.balance, self.price, self.dialog, self.missing = 30, '4', '', set()
            self.names[2] = ''

    def test_second_price_out_of_range_stops_with_first_receipt(self):
        def act():
            self.change()
            self.price = '6'
        self.after = act
        self.shop()
        self.assertEqual(self.verified, [26])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def test_only_one_changed_frame_or_a_disappearing_item_is_not_enough(self):
        polls = 0
        def act():
            self.change()
            self.names[0] = ''
        self.after = act
        def wait(seconds):
            nonlocal polls
            if self.sent and seconds == .20:
                polls += 1
            if polls >= 2:
                self.names[2] = ''
        self.task.sleep = wait
        with self.assertRaisesRegex(RuntimeError, '未确认新商品'):
            self.shop()
        self.assertTrue(self.journal.has_pending())
        self.assertFalse(self.verified)

    def test_sale_is_considered_on_new_shelf_only_with_permission(self):
        self.strategy.policy = vine_plan.ES_POLICY
        self.task.config[vine_sale.SALE_OPTION] = True
        wanted = shop.Offer('二进之冠', (0, 0), 26, (0, 0), (894, 475), 4, 'white', '二进之冠', 5, capacity=5)
        def sell(offers):
            if self.sent:
                return wanted, 0, 2
        actions = []
        def cancel(*args, **kwargs):
            self.missing.add('vine_refresh')
            self.task.ocr = lambda **kw: [NS(name='5'), NS(name='更换')]
            self.assertTrue(kwargs['shop'](self.frame, self.hit))
            actions.append(kwargs['offer'])
        with patch.object(self.strategy, 'sell_pair', new=sell), patch.object(vine_sale, 'execute_sale', new=cancel):
            self.shop()
            self.assertEqual(actions, [wanted])
            self.assertEqual(len(self.sent), 1)
            self.task.config[vine_sale.SALE_OPTION] = False
            self.balance, self.price = 7, '4'
            self.shop()
            self.assertEqual(actions, [wanted])

    def test_stale_balance_after_a_verified_change_blocks_next_press(self):
        def progress():
            self.verified.append(self.balance)
            self.balance += 1
        shop.handle_shop(self.task, self.native, self.lease, self.journal,
                         lambda: (self.frame, self.hit), lambda: None, strategy=self.strategy,
                         on_verified=progress)
        self.assertEqual(self.verified, [26])
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.journal.has_pending())

    def _prepare_leave_case(self, mode):
        self.sent.clear()
        self.moves.clear()
        self.verified.clear()
        if hasattr(self, 'click_times'):
            self.click_times.clear()
        self.names = ['甲甲', '乙乙', '', '丁丁']
        self.price = '4'
        self.strategy.refreshes = 0
        self.task.config[shop.REFRESH_OPTION] = True
        if mode == 'refresh':
            self.balance = 8
            self.after = self.change
            return 'vine_refresh', 4
        self.balance = 3
        self.names[0] = '琥珀拉格'
        def buy():
            self.balance -= 3
            self.names[0] = ''
        self.after = buy
        return 'vine_upgrade', 0

    def test_leave_button_waits_after_click_before_centering_cursor(self):
        for mode in ('refresh', 'buy'):
            with self.subTest(mode=mode):
                expected_key, expected_balance = self._prepare_leave_case(mode)
                events = []
                self.native.click_client = lambda k, p, g: (self.click(k, p, g), events.append(('click', k)))
                self.native.center_cursor = lambda u, g: (events.append(('center', u)), self.center(u, g))
                self.task.sleep = lambda seconds: events.append(('sleep', seconds))
                self.shop()
                self.assertEqual(self.verified, [expected_balance])
                self.assertFalse(self.journal.has_pending())
                click_at = events.index(('click', expected_key))
                self.assertEqual(
                    events[click_at:click_at + 3],
                    [('click', expected_key), ('sleep', shop.LEAVE_BUTTON_DELAY), ('center', 0)],
                )

    def test_soft_guard_interrupt_after_leave_delay_skips_center_and_still_verifies(self):
        cases = (('refresh', 'blocked'), ('refresh', 'refresh_changed'), ('buy', 'blocked'))
        for mode, reason in cases:
            with self.subTest(mode=mode, reason=reason):
                _, expected_balance = self._prepare_leave_case(mode)
                state = {'waited': 0, 'block': False, 'centers': 0}

                def wait(seconds):
                    if seconds != shop.LEAVE_BUTTON_DELAY:
                        return
                    state['waited'] += 1
                    state['block'] = reason == 'blocked'
                    if reason == 'refresh_changed':
                        self.task.config[shop.REFRESH_OPTION] = False

                def guard():
                    if not state['block']:
                        return
                    state['block'] = False
                    raise WindowTemporarilyBlocked

                self.task.sleep = wait
                self.native.center_cursor = lambda u, g: state.__setitem__('centers', state['centers'] + 1)
                shop.handle_shop(self.task, self.native, self.lease, self.journal,
                                 lambda: (self.frame, self.hit), guard, strategy=self.strategy,
                                 on_verified=lambda: self.verified.append(self.balance))
                self.assertEqual(state['waited'], 1)
                self.assertFalse(state['block'])
                self.assertEqual(state['centers'], 0)
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(self.verified, [expected_balance])
                self.assertFalse(self.journal.has_pending())

    def test_soft_guard_interrupt_after_leave_delay_blocks_missed_click_retry(self):
        self.clock()
        cases = (('refresh', 'blocked'), ('refresh', 'refresh_changed'), ('buy', 'blocked'))
        for mode, reason in cases:
            with self.subTest(mode=mode, reason=reason):
                self._prepare_leave_case(mode)
                self.after = lambda: None
                state = {'waited': 0, 'block': False, 'centers': 0}

                def wait(seconds):
                    self.next_picture(seconds)
                    if seconds != shop.LEAVE_BUTTON_DELAY:
                        return
                    state['waited'] += 1
                    state['block'] = reason == 'blocked'
                    if reason == 'refresh_changed':
                        self.task.config[shop.REFRESH_OPTION] = False

                def guard():
                    if not state['block']:
                        return
                    state['block'] = False
                    raise WindowTemporarilyBlocked

                self.task.sleep = wait
                self.native.center_cursor = lambda u, g: state.__setitem__('centers', state['centers'] + 1)
                error = '未确认新商品' if mode == 'refresh' else '升级结果不明'
                with self.assertRaisesRegex(RuntimeError, error):
                    shop.handle_shop(self.task, self.native, self.lease, self.journal,
                                     lambda: (self.frame, self.hit), guard, strategy=self.strategy,
                                     on_verified=lambda: self.verified.append(self.balance))
                self.assertEqual(state['waited'], 1)
                self.assertFalse(state['block'])
                self.assertEqual(state['centers'], 0)
                self.assertEqual(len(self.sent), 1)
                self.assertFalse(self.verified)
                self.assertTrue(self.journal.has_pending())
                self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))

    def test_hard_stop_after_leave_delay_skips_center_propagates_and_keeps_journal(self):
        for mode in ('refresh', 'buy'):
            with self.subTest(mode=mode):
                self._prepare_leave_case(mode)
                state = {'waited': 0, 'stopped': False, 'centers': 0}

                def wait(seconds):
                    if seconds == shop.LEAVE_BUTTON_DELAY:
                        state['waited'] += 1
                        state['stopped'] = True

                def guard():
                    if state['stopped']:
                        raise RuntimeError('已失焦')

                self.task.sleep = wait
                self.native.center_cursor = lambda u, g: state.__setitem__('centers', state['centers'] + 1)
                with self.assertRaises(RuntimeError) as ctx:
                    shop.handle_shop(self.task, self.native, self.lease, self.journal,
                                     lambda: (self.frame, self.hit), guard, strategy=self.strategy,
                                     on_verified=lambda: self.verified.append(self.balance))
                cause = ctx.exception if mode == 'refresh' else ctx.exception.__cause__
                if mode == 'buy':
                    self.assertIsInstance(ctx.exception, shop.VineShopUncertain)
                self.assertIn('已失焦', str(cause))
                self.assertEqual(state['waited'], 1)
                self.assertEqual(state['centers'], 0)
                self.assertEqual(len(self.sent), 1)
                self.assertTrue(self.journal.has_pending())
                self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))

    def test_focus_pause_or_split_gap_across_leave_delay_disables_retry(self):
        self.clock()
        for mode in ('refresh', 'buy'):
            for pause in (3.0, .7):
                with self.subTest(mode=mode, pause=pause):
                    self._prepare_leave_case(mode)
                    self.after = lambda: None
                    waited = 0

                    def wait(seconds):
                        nonlocal waited
                        if seconds == shop.LEAVE_BUTTON_DELAY:
                            waited += 1
                            self.now += pause
                        else:
                            self.next_picture(seconds)

                    self.task.sleep = wait
                    error = '未确认新商品' if mode == 'refresh' else '升级结果不明'
                    with self.assertRaisesRegex(RuntimeError, error):
                        self.shop()
                    self.assertEqual(waited, 1)
                    self.assertEqual(len(self.moves), 1)
                    self.assertEqual(len(self.sent), 1)
                    self.assertFalse(self.verified)
                    self.assertTrue(self.journal.has_pending())
                    self.assertTrue(self.journal.archive_vine_shop_after_new_game(self.journal.vine_shop_record_id()))

    def test_focus_pause_during_leave_delay_keeps_full_receipt_budget(self):
        self.clock()
        for mode in ('refresh', 'buy'):
            with self.subTest(mode=mode):
                _, expected_balance = self._prepare_leave_case(mode)
                apply_effect = self.after
                self.after = lambda: None
                applied = False

                def wait(seconds):
                    nonlocal applied
                    if seconds == shop.LEAVE_BUTTON_DELAY:
                        self.now += 3.0
                        return
                    self.next_picture(seconds)
                    if not applied and self.sent and self.now - self.click_times[-1] >= 12.5:
                        applied = True
                        apply_effect()

                self.task.sleep = wait
                self.shop()
                self.assertTrue(applied)
                self.assertEqual(len(self.moves), 1)
                self.assertEqual(len(self.sent), 1)
                self.assertEqual(self.verified, [expected_balance])
                self.assertFalse(self.journal.has_pending())


class ShopPlanTests(unittest.TestCase):
    def setUp(self):
        self.plan = vine_plan.Strategy()
        self.plan.policy = vine_plan.CLASSIC_POLICY
        self.plan.role = 1
        self.plan.round = '1/14'

    def test_keep_interest_early_and_at_least_one_upgrade_on_last_visit(self):
        for rnd, keep in [(1, 20), (10, 20), (11, 15), (12, 9), (13, 3)]:
            self.plan.round = f'{rnd}/14'
            for cost, count in [(4, 0), (4, 1), (5, 1)]:
                with self.subTest(rnd=rnd, cost=cost):
                    self.assertTrue(self.plan.should_refresh(keep+cost, cost, count))
                    self.assertFalse(self.plan.should_refresh(keep+cost-1, cost, count))
        for price, count in [(4, 2), (3, 0), (5, 0), (6, 1)]:
            self.assertFalse(self.plan.should_refresh(60, price, count))

    def test_requires_14_rounds_and_a_supported_policy(self):
        for policy in (vine_plan.CLASSIC_POLICY, vine_plan.ES_POLICY):
            self.plan.policy = policy
            self.assertTrue(self.plan.should_refresh(24, 4, 0))
            for rnd in (None, '1/8', '14/14', '0/14', 'x/14'):
                self.plan.round = rnd
                self.assertFalse(self.plan.should_refresh(50, 4, 0))
            self.plan.round = '1/14'
        self.plan.role = None
        self.assertFalse(self.plan.should_refresh(50, 4, 0))
        self.plan.round_shape = (8, 4, 3)
        self.plan.role = 1
        self.plan.policy = vine_plan.LOCAL_POLICY
        self.assertFalse(self.plan.should_refresh(50, 4, 0))

    def test_other_opponents_change_goods_once_interest_is_kept(self):
        """钱够吃满四档利息后，多出来的拿去换货；边沁没有利息，留够一瓶拉格就换。"""
        for role, total, least in ((2, 8, 24), (3, 14, 24), (5, 10, 24), (6, 16, 24), (4, 12, 7)):
            for policy in (vine_plan.CLASSIC_POLICY, vine_plan.ES_POLICY):
                self.plan.role, self.plan.policy = role, policy
                with self.subTest(role=role, policy=policy):
                    self.plan.round = f'1/{total}'
                    self.assertTrue(self.plan.should_refresh(least, 4, 0))
                    self.assertFalse(self.plan.should_refresh(least-1, 4, 0))
                    self.assertFalse(self.plan.should_refresh(least+1, 6, 2))
                    self.plan.round = f'{total}/{total}'
                    self.assertFalse(self.plan.should_refresh(50, 4, 0))

            self.plan.round, self.plan.policy = f'1/{total}', vine_plan.LOCAL_POLICY
            self.assertFalse(self.plan.should_refresh(50, 4, 0))

    def test_focus_before_last_shop_and_keep_old_policy_outside(self):
        other = shop.Offer('四家族', (40, 4), 20, (0, 222), (894, 697),
                           name='四彩拉格', description='提升四家族等级,+40传闻+4可信度')
        pair = replace(other, name='琥珀拉格', kind='成对', delta=(15, 2), description='提升成对等级,+15传闻+2可信度')
        flush = replace(other, name='同心拉格', kind='同族', delta=(15, 3), description='提升同族等级,+15传闻+3可信度')
        self.assertIsNone(self.plan.prefer([other]))
        for good in (pair, flush):
            self.assertEqual(self.plan.prefer([other, good]), good)
        self.plan.round = '13/14'
        last = replace(other, clues=3)
        self.assertEqual(self.plan.prefer([last]), last)
        self.plan.round = '1/8'
        self.assertEqual(self.plan.prefer([other]), other)
        self.assertIsNone(self.plan.prefer([last]))

    def test_knower_for_unscored_cards_needs_matching_text_and_free_slot(self):
        offer = shop.Offer('弃子之冠', (0, 0), 20, (540, 0), (1434, 475), 3, 'white', '弃子之冠', 0,
                           description='计分时,每有1张不计分的传闻+20传闻宿命:无法卖出或摧毁', capacity=5)
        self.assertIsNone(self.plan.prefer([replace(offer, description='普通+20传闻')]))
        self.assertIsNone(self.plan.prefer([replace(offer, description='每有2张不计分的传闻+20传闻')]))
        self.assertIsNone(self.plan.prefer([replace(offer, owned=5)]))
        self.assertEqual(self.plan.prefer([offer]), offer)
        self.plan.bought(offer)
        self.assertTrue(self.plan.knowers[0]['fated'])
        self.assertIsNone(self.plan.prefer([replace(offer, owned=1)]))
        self.plan.knowers = [dict(id='radiate', name='辐射')]
        self.assertIsNone(self.plan.prefer([replace(offer, owned=1)]))

    def test_swap_requires_a_card_that_can_be_recorded_after_purchase(self):
        self.plan.policy = vine_plan.ES_POLICY
        self.plan.round_shape = (8, 4, 3)
        self.plan.knowers = [dict(id='named', name='长风之冠', description='羽毛花色传闻计分时+3可信度',
                                  paid=5, fated=False)]
        offer = shop.Offer('二进之冠', (0, 0), 20, (0, 0), (894, 475), 4, 'white', '二进之冠', 1, capacity=1)
        with patch.object(vine_plan.es_value.ValueShop, 'choose', return_value=('swap', 0, 0)) as choose:
            self.assertIsNone(self.plan.sell_pair([replace(offer, name='互斥集')]))
            choose.assert_not_called()
            self.assertIsNone(self.plan.sell_pair([replace(offer, name='弃子之冠')]))
            self.assertEqual(self.plan.sell_pair([offer]), (offer, 0, 2))
            self.plan.role = None
            self.assertTrue(self.plan.should_refresh(24, 4, 0))
            self.assertIsNone(self.plan.sell_pair([offer]))


class EsShopTests(ShopCase):
    """从读商品到核对每笔收支，两种出牌策略走同一套商店流程。"""
    policy = vine_plan.ES_POLICY

    def setUp(self):
        super().setUp()
        self.strategy.policy = self.policy
        self.strategy.round_shape = (8, 4, 3)
        self.task.config[vine_plan.POLICY_OPTION] = self.policy
        self.task.config[vine_sale.SALE_OPTION] = True
        self.enterContext(patch.object(goods, '_read', new=self.words))
        self.frame[290:470, 449:463] = 180
        self.names[0] = ''
        self.owned = 0
        self.capacity = 5
        self.cost = '5'
        self.effect = '打出的传闻包含成对类型，这名知情者获得+8可信度'
        self.after = self.buy

    def words(self, frame, task, x, y, r, b):
        if x == 246:
            return (f'知情者{self.owned}/{self.capacity}',)
        if (x, y) == (821, 460):
            return self.cost, '购买'
        if (x, y) == (589, 285):
            return self.names[0], self.effect
        return super().words(frame, task, x, y, r, b)

    def buy(self):
        self.balance -= int(self.cost)
        if self.names[0] != '四彩拉格':
            self.owned += 1
        self.names[0] = ''

    def change_then_buy(self):
        if self.sent[-1][0] == 'vine_refresh':
            self.change()
            if self.balance <= 20:
                self.names[0] = '双射之冠'
        else:
            self.buy()

    def test_grey_button_under_pointer_then_buy_with_last_clues(self):
        def blocked(units, guard):
            guard()
            self.missing.add('vine_refresh')
            raise WindowTemporarilyBlocked

        self.task.ocr = lambda **kw: [NS(name='5'), NS(name='更换')]
        self.balance = 8
        self.cost = '4'
        self.after = self.change_then_buy
        self.native.center_cursor = blocked
        self.shop()
        self.assertEqual(self.sent, [('vine_refresh', (747, 968)), ('vine_upgrade', (894, 475))])
        self.assertEqual(self.verified, [4, 0])
        self.assertEqual(self.strategy.knowers[0]['name'], '双射之冠')
        self.assertFalse(self.journal.has_pending())

    def test_saved_clues_pay_for_two_changes_before_buying(self):
        self.strategy.round = '2/14'
        self.balance = 29
        self.after = self.change_then_buy
        self.shop()
        self.assertEqual(self.verified, [25, 20, 15])
        self.assertEqual(self.strategy.refreshes, 2)
        self.assertEqual(self.strategy.stock, (1, 5))
        self.assertFalse(self.journal.has_pending())

    def test_last_shop_skips_face_card_for_lauren_and_spends_last_clues(self):
        self.strategy.role = 3
        self.balance = 11
        self.cost = '11'
        self.names[0] = '加冕'
        self.effect = '传闻'
        self.task.config[shop.REFRESH_OPTION] = False
        self.shop()
        self.assertFalse(self.sent)
        self.names[0] = '奇巧之冠'
        self.effect = '奇数传闻(A、9、7、5、3)计分时+31传闻'
        self.shop()
        self.assertEqual(self.verified, [0])
        self.assertEqual(self.strategy.knowers[0]['paid'], 11)

    def test_last_shop_spends_reserve_on_a_rarely_played_hand(self):
        self.strategy.role = 2
        self.strategy.round = '12/14'
        self.frame[290:470, 449:463] = (30, 140, 170)
        self.names[0] = '四彩拉格'
        self.effect = '提升四家族等级,+40传闻+4可信度'
        self.balance, self.cost = 3, '3'
        self.shop()
        self.assertFalse(self.sent)
        self.strategy.round = '13/14'
        self.assertEqual(self.shop(), {'四家族': (120, 12)})
        self.assertEqual(self.verified, [0])

    def test_unreadable_page_or_unconfirmed_price_never_buys(self):
        self.task.config[shop.REFRESH_OPTION] = False
        self.names[0] = '双射之冠'
        self.balance = 10
        for self.cost in ('11', '1O', '', '19'):
            with self.subTest(cost=self.cost):
                self.shop()
        self.cost = '10'
        self.missing.add('vine_shop')
        self.shop()
        self.missing.clear()
        self.task.sleep = lambda _: setattr(self, 'cost', '9' if self.cost == '10' else '10')
        self.shop()
        self.assertFalse(self.sent)
        self.assertFalse(self.journal.has_pending())

    def test_ten_knowers_and_growth_after_verified_play(self):
        from tests.test_vine_knowers import CARDS
        for name, (text, _, old, wrong) in CARDS.items():
            with self.subTest(name=name):
                self.strategy = vine_plan.Strategy()
                self.strategy.policy = self.policy
                self.strategy.round = '13/14'
                self.names[0] = name
                self.balance = 5
                self.owned = int(name == '群像')
                if self.owned:
                    self.strategy.knowers = [dict(id='named', name='首秀')]
                self.effect = text
                self.strategy.role = 6
                self.shop()
                self.assertEqual(self.balance, 5)
                self.strategy.role = 2
                self.effect = text.replace(old, wrong)
                self.shop()
                self.assertEqual(self.balance, 5)
                self.effect = text
                self.shop()
                self.assertEqual(self.balance, 0)
                card = self.strategy.knowers[-1]
                self.assertEqual(card['name'], name)
                self.strategy.receipt(dict(cards='9Y 9R 4B 2G'.split(), choice=(0, 1, 2, 3),
                                           action='play', plays=2, discards=1), {})
                self.assertEqual(card.get('red', 0), {'孤行之冠': 8, '稳定结构': 10}.get(name, 0))
                self.assertFalse(self.journal.has_pending())

    def full_shop(self, refund='+3', replacement_price='10', sixth=False):
        self.owned = self.capacity = 6 if sixth else 5
        self.names[0] = '双射之冠'
        self.balance = 10
        self.cost = '10'
        self.task.config[shop.REFRESH_OPTION] = False
        desc = '羽毛花色传闻计分时+3可信度'
        self.strategy.knowers = [
            dict(id='named', name=n, paid=6, description=desc if i == 0 else '其他效果', fated=i != 0)
            for i, n in enumerate(('长风之冠', '节俭', '同谋', '首秀', '饱和集'))]
        if sixth:
            self.strategy.knowers.append(dict(id='named', name='加冕', paid=6, description='其他效果', fated=True))
            self.strategy.knowers.append(self.strategy.knowers.pop(0))
        stock = NS(name=f'知情者{self.capacity}/{self.capacity}', center=lambda: (320, 229))
        self.row = 552 if sixth else 277
        self.sell_point = (511, self.row)
        self.popup = {491: '长风之冠', 428: desc, 427: refund}
        self.background = ('桌边服务',)
        original = self.frame
        self.open = False
        self.notes = []
        self.task.info_set = lambda key, text: self.notes.append(text)

        def ocr(**kw):
            if 'x' not in kw:
                return []
            if kw['x'] == 246/1920:
                return [stock]
            self.assertAlmostEqual(kw['y']*1080, self.row-27)
            point = self.sell_point
            return [NS(name='出售', center=lambda p=point: p)] if self.open else []

        def words(frame, task, x, y, r, b):
            if frame is original or not self.open:
                return self.background
            key = {110: 491, 209: 428, 32: 427}.get(r - x, x)
            return (self.popup[key],) if self.popup[key] else ()

        self.task.ocr = ocr
        self.enterContext(patch.object(vine_sale, '_read', new=words))

        def act():
            key = self.sent[-1][0]
            self.open = key == 'vine_inspect_knower'
            if key == 'vine_sell':
                self.balance += 3
                self.owned -= 1
                self.cost = replacement_price
            elif key == 'vine_upgrade':
                self.buy()

        self.after = act

    def test_reconnect_keeps_sale_pending(self):
        self.full_shop()
        self.reconnect_after_click('vine_sell', '未确认库存和退款')

    def test_sale_pending_when_capture_waits_for_reconnect(self):
        self.full_shop()
        self.reconnect_after_click('vine_sell', '未确认库存和退款', nested=True)

    def test_empty_background_and_unreadable_popup_do_not_prove_closure(self):
        self.full_shop('+2')
        self.background = ()
        self.after = lambda: setattr(self, 'open', True)
        ocr = self.task.ocr
        self.task.ocr = lambda **kw: [] if kw['x'] == 482/1920 else ocr(**kw)
        self.popup[428] = ''
        with self.assertRaisesRegex(RuntimeError, '未确认回到商店'):
            self.shop()
        self.assertEqual([k for k, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])
        self.assertFalse(self.journal.has_pending())

    def test_close_waits_for_two_frames_with_readable_goods(self):
        self.full_shop('+2')
        polls = []

        def wait(seconds):
            if self.sent and self.sent[-1][0] == 'vine_close_sale' and not self.notes:
                polls.append(seconds)
                self.cost = '' if len(polls) <= 2 else '10'

        self.task.sleep = wait
        self.shop()
        self.assertEqual(len(polls), 4)
        self.assertIn('没看清出售弹层，这次不卖', self.notes)
        self.assertEqual([k for k, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])

    def test_missed_sale_rechecks_popup_then_replaces_once(self):
        self.full_shop()
        self.clock()
        act = self.after
        self.after = lambda: act() if len(self.sent) != 2 else None
        self.shop()
        self.assertEqual([k for k, _ in self.sent],
                         ['vine_inspect_knower', 'vine_sell', 'vine_sell', 'vine_upgrade'])
        self.assertGreaterEqual(self.click_times[2]-self.click_times[1], 2.5 + .4)
        self.assertEqual(self.verified, [13, 3])
        self.assertFalse(self.journal.has_pending())

    def test_sale_retry_checks_price_again_on_hover(self):
        self.full_shop()
        self.clock()
        act = self.after
        self.after = lambda: act() if len(self.sent) != 2 else None

        def change():
            if len(self.sent) == 2 and self.native.point == (511, 277):
                self.popup[427] = '+2'

        self.before = change
        self.shop()
        self.assertEqual([k for k, _ in self.sent], ['vine_inspect_knower', 'vine_sell', 'vine_close_sale'])
        self.assertFalse(self.verified)
        self.assertFalse(self.journal.has_pending())

    def test_two_missed_sales_close_without_replacing(self):
        self.full_shop()
        self.clock()
        act = self.after
        self.after = lambda: act() if self.sent[-1][0] != 'vine_sell' else None
        self.shop()
        self.assertEqual([k for k, _ in self.sent],
                         ['vine_inspect_knower', 'vine_sell', 'vine_sell', 'vine_close_sale'])
        self.assertFalse(self.verified)
        self.assertFalse(self.strategy.sold)
        self.assertFalse(self.journal.has_pending())

    def test_two_missed_replacement_clicks_do_not_repeat_sale(self):
        self.full_shop()
        self.clock()
        act = self.after
        self.after = lambda: act() if self.sent[-1][0] != 'vine_upgrade' else None
        self.shop()
        self.assertEqual([k for k, _ in self.sent],
                         ['vine_inspect_knower', 'vine_sell', 'vine_upgrade', 'vine_upgrade'])
        self.assertEqual(self.verified, [13])
        self.assertTrue(self.strategy.sold)
        self.assertEqual(self.strategy.stock, (4, 5))
        self.assertFalse(self.journal.has_pending())

    def test_full_shop_checks_refund_then_replaces_one_card(self):
        self.full_shop()
        self.task.config[vine_sale.SALE_OPTION] = False
        self.shop()
        self.assertFalse(self.sent)
        self.task.config[vine_sale.SALE_OPTION] = True
        self.shop()
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_sell', 'vine_upgrade'])
        self.assertEqual(self.verified, [13, 3])
        self.assertEqual([k['name'] for k in self.strategy.knowers],
                         ['节俭', '同谋', '首秀', '饱和集', '双射之冠'])
        self.assertFalse(self.journal.has_pending())

    def test_skip_wrong_price_and_buy_remaining_lager_once(self):
        self.full_shop('+2')
        act = self.after

        def change():
            act()
            if self.sent[-1][0] == 'vine_close_sale':
                self.names[0], self.cost = '四彩拉格', '3'
                self.effect = '提升四家族等级,+40传闻+4可信度'
                self.frame[290:470, 449:463] = (30, 140, 170)

        self.after = change
        self.shop()
        self.assertEqual(self.sent, [('vine_inspect_knower', (340, 277)), ('vine_close_sale', (960, 540)),
                                     ('vine_upgrade', (894, 475))])
        self.assertIn('没看清出售弹层，这次不卖', self.notes)
        self.assertEqual(self.verified, [7])
        self.assertEqual(len(self.strategy.knowers), 5)
        self.assertFalse(self.journal.has_pending())

    def test_ambiguous_effect_closes_once_and_does_not_try_again(self):
        self.full_shop()
        self.strategy.knowers[1]['description'] = self.popup[428].replace('计分时', '计分时再')
        self.task.config[shop.REFRESH_OPTION] = True
        self.shop()
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])
        self.assertFalse(self.verified)
        self.assertFalse(self.journal.has_pending())

    def test_popup_still_visible_over_shop_stops(self):
        self.full_shop()
        self.popup[491] = '长凤之冠'
        self.after = lambda: setattr(self, 'open', True)
        with self.assertRaisesRegex(RuntimeError, '未确认回到商店'):
            self.shop()
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])
        self.assertFalse(self.journal.has_pending())

    def test_unknown_screen_never_clicks_blank(self):
        self.full_shop()
        self.after = lambda: self.missing.add('vine_shop')
        with self.assertRaisesRegex(RuntimeError, '未确认回到商店'):
            self.shop()
        self.assertEqual(self.sent, [('vine_inspect_knower', (340, 277))])
        self.assertFalse(self.journal.has_pending())

    def test_confirmation_appears_when_moving_to_blank(self):
        self.full_shop('+2')

        def prompt():
            if self.native.point == (960, 540):
                self.dialog = '确定'

        self.before = prompt
        with self.assertRaisesRegex(RuntimeError, '未确认回到商店'):
            self.shop()
        self.assertEqual(self.sent, [('vine_inspect_knower', (340, 277))])
        self.assertFalse(self.journal.has_pending())

    def test_missing_button_and_late_close_need_two_restored_frames(self):
        self.full_shop()
        ocr = self.task.ocr
        self.task.ocr = lambda **kw: [] if kw['x'] == 482/1920 else ocr(**kw)
        self.after = lambda: setattr(self, 'open', True)
        polls = []
        elapsed = 0

        def wait(seconds):
            nonlocal elapsed
            if self.sent and self.sent[-1][0] == 'vine_inspect_knower':
                elapsed += .4
            elif not self.notes and self.sent:
                polls.append(seconds)
                self.open = len(polls) == 2

        self.task.sleep = wait
        with patch.object(vine_wait, 'monotonic', new=lambda: elapsed):
            self.shop()
        self.assertTrue(3 <= elapsed < 3.4)
        self.assertEqual(len(polls), 4)
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])
        self.assertIn('没看清出售弹层，这次不卖', self.notes)
        self.assertFalse(self.journal.has_pending())

    def test_hover_obscures_text_before_dispatch(self):
        self.full_shop()

        def cover():
            if self.native.point == (511, 277):
                self.popup[491] = ''

        self.before = cover
        self.shop()
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_close_sale'])
        self.assertFalse(self.journal.has_pending())

    def test_hover_shift_within_tolerance_and_divider_still_sells(self):
        for (dx, dy), hovered_refund in (((4, -3), '+3|'), ((-8, 6), '+3｜')):
            with self.subTest(shift=(dx, dy), refund=hovered_refund):
                self.sent.clear()
                self.verified.clear()
                self.strategy = vine_plan.Strategy()
                self.strategy.policy = self.policy
                self.strategy.role = 1
                self.strategy.round = '13/14'
                self.strategy.round_shape = (8, 4, 3)
                self.full_shop()

                def hover(dx=dx, dy=dy, hovered_refund=hovered_refund):
                    if self.native.point == (511, self.row):
                        self.sell_point = (511 + dx, self.row + dy)
                        self.popup[427] = hovered_refund

                self.before = hover
                self.shop()
                self.assertEqual([key for key, _ in self.sent],
                                 ['vine_inspect_knower', 'vine_sell', 'vine_upgrade'])
                self.assertEqual(self.verified, [13, 3])
                self.assertEqual([k['name'] for k in self.strategy.knowers],
                                 ['节俭', '同谋', '首秀', '饱和集', '双射之冠'])
                self.assertFalse(self.journal.has_pending())

    def test_hover_shift_outside_tolerance_skips_sale(self):
        for dx, dy in ((9, 0), (-9, 0), (0, 7), (0, -7)):
            with self.subTest(shift=(dx, dy)):
                self.sent.clear()
                self.verified.clear()
                self.strategy = vine_plan.Strategy()
                self.strategy.policy = self.policy
                self.strategy.role = 1
                self.strategy.round = '13/14'
                self.strategy.round_shape = (8, 4, 3)
                self.full_shop()

                def hover(dx=dx, dy=dy):
                    if self.native.point == (511, self.row):
                        self.sell_point = (511 + dx, self.row + dy)

                self.before = hover
                self.shop()
                self.assertEqual([key for key, _ in self.sent],
                                 ['vine_inspect_knower', 'vine_close_sale'])
                self.assertIn('没看清出售弹层，这次不卖', self.notes)
                self.assertFalse(self.verified)
                self.assertFalse(self.journal.has_pending())

    def test_popup_stabilization_with_small_jitter_uses_newer_center(self):
        self.full_shop()
        reads = 0

        def wait(seconds):
            nonlocal reads
            if self.open:
                reads += 1
                self.sell_point = (510, 277) if reads == 1 else (513, 278)

        self.task.sleep = wait
        self.shop()
        self.assertEqual(reads, 2)
        self.assertEqual(self.sent[:2], [('vine_inspect_knower', (340, 277)), ('vine_sell', (513, 278))])
        self.assertEqual(self.verified, [13, 3])
        self.assertFalse(self.journal.has_pending())

    def test_missed_sale_with_hovered_center_offset_retries_once(self):
        self.full_shop()
        self.clock()
        act = self.after

        def after():
            if len(self.sent) == 2:
                self.sell_point = (515, 279)
            else:
                act()

        self.after = after
        self.shop()
        self.assertEqual([k for k, _ in self.sent],
                         ['vine_inspect_knower', 'vine_sell', 'vine_sell', 'vine_upgrade'])
        self.assertEqual(self.sent[1], ('vine_sell', (511, 277)))
        self.assertEqual(self.sent[2], ('vine_sell', (515, 279)))
        self.assertGreaterEqual(self.click_times[2] - self.click_times[1], 2.5 + .4)
        self.assertEqual(self.verified, [13, 3])
        self.assertFalse(self.journal.has_pending())

    def test_slow_sixth_slot_needs_two_consecutive_reads_then_hover(self):
        self.full_shop('3', sixth=True)
        elapsed = 0
        reads = 0

        def wait(seconds):
            nonlocal elapsed, reads
            if self.open:
                elapsed += .4
                reads += 1
                self.popup[491] = '长风之冠' if reads in (2, 4, 5) else ''

        self.task.sleep = wait
        with patch.object(vine_wait, 'monotonic', new=lambda: elapsed):
            self.shop()
        self.assertEqual(reads, 5)
        self.assertEqual(self.sent[:2], [('vine_inspect_knower', (340, 552)), ('vine_sell', (511, 552))])
        self.assertEqual(self.verified, [13, 3])

    def test_late_sale_needs_both_refund_and_inventory(self):
        self.full_shop()
        elapsed = 0
        act = self.after

        def delay():
            act()
            if self.sent[-1][0] == 'vine_sell':
                self.owned = 5

        def wait(seconds):
            nonlocal elapsed
            if self.sent and self.sent[-1][0] == 'vine_sell':
                elapsed += seconds
                if elapsed > 6.5:
                    self.owned = 4

        self.after, self.task.sleep = delay, wait
        self.shop()
        self.assertEqual(self.verified, [13, 3])
        self.assertEqual([key for key, _ in self.sent].count('vine_sell'), 1)

    def test_unclear_sale_keeps_record_without_second_click(self):
        self.full_shop()
        self.clock()
        act = self.after

        def change():
            if self.sent[-1][0] == 'vine_sell':
                self.popup[427] = '+2'
            else:
                act()

        self.after = change
        with self.assertRaisesRegex(RuntimeError, '未确认库存和退款'):
            self.shop()
        self.assertGreaterEqual(self.now, 12)
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_sell'])
        self.assertTrue(self.journal.has_pending())
        self.assertFalse(self.verified)

    def test_repeated_hover_guard_writes_only_one_record(self):
        self.full_shop()

        def click(key, point, guard):
            def check():
                guard()
                if key == 'vine_sell' and self.native.point:
                    guard()
            self.click(key, point, check)

        self.native.click_client = click
        self.shop()
        self.assertEqual(self.verified, [13, 3])
        self.assertEqual([key for key, _ in self.sent].count('vine_sell'), 1)
        self.assertFalse(self.journal.has_pending())

    def test_new_price_after_sale_stops_before_buying(self):
        self.full_shop(replacement_price='11')
        with self.assertRaisesRegex(RuntimeError, '替换商品变更'):
            self.shop()
        self.assertEqual([key for key, _ in self.sent], ['vine_inspect_knower', 'vine_sell'])
        self.assertEqual(self.verified, [13])
        self.assertEqual(self.strategy.stock, (4, 5))

    def test_switching_policy_in_popup_cancels_sale(self):
        self.full_shop()
        other = vine_plan.HIGHSCORE_POLICY if self.policy == vine_plan.ES_POLICY else vine_plan.ES_POLICY

        def switch():
            self.open = True
            self.task.config[vine_plan.POLICY_OPTION] = other

        self.after = switch
        with self.assertRaisesRegex(RuntimeError, '自动卖卡已关闭'):
            self.shop()
        self.assertEqual(self.sent, [('vine_inspect_knower', (340, 277))])
        self.assertFalse(self.journal.has_pending())


class HighscoreShopTests(EsShopTests):
    policy = vine_plan.HIGHSCORE_POLICY
