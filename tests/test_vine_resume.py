"""红藤中断后重新接手。使用临时记录、合成牌桌和模拟的文字读数。"""
from contextlib import chdir
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import vine, vine_resume, vine_sale, vine_shop
from src.daily_flow.modules.vine_plan import CLASSIC_POLICY
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests import test_vine_shop_newgame as shops
from tests.test_stop_outcome import RunCase
from tests.test_vine_recog import _frame, _hit
from tests.test_vine_redeal import Scene
from tests.test_vine_receipt import DISCARD_KEY, H0, H1, PLAY1, Table, select


class EntryTests(RunCase):
    def test_live_entry_restores_but_pending_trade_still_blocks_shop(self):
        self.enterContext(chdir(self.dir))
        task = self.make('ActivityTask', 'VineTask')
        game = shops.Game(self.journal, ['shop'])
        self.bind(task, game.native, game.executor)
        task.next_frame, task.sleep = game.capture, game.sleep
        task.ocr = lambda frame, **kw: [NS(name='27' if frame.shape[0] == 110 else '知情者1/5')]
        self.enterContext(patch('src.daily_flow.activities.monotonic', new=lambda: game.now))
        self.enterContext(patch.object(vine, '_text', new=lambda f, t, box: '回合8/14' if box == vine.ROUND_BOX else ''))
        shop = self.journal.vine_shop()
        shop.begin(ActionPlan('vine', 'shop_refresh', 'shop', 'vine_refresh', '更换商品', mutating=True))
        pending = shop.path.read_bytes()
        p = task.player()
        p.strategy.knowers = [dict(id='qiongtu', name='穷途之冠')]
        p.record.shop(p.strategy, Scene().base, task, '8/14')
        self.assertTrue(Path('configs/vine-resume.json').is_file())
        self.assertIsNone(vine.Player().record)
        self.finish(task)
        self.assertIn('恢复 1 名知情者', task.info['红藤续局'])
        self.assertEqual(game.inputs, [('shop', 'activity_shop')])
        self.assertEqual(shop.path.read_bytes(), pending)


class PointerTests(unittest.TestCase):
    def table(self, clears):
        moves = []

        def covered(table):
            if not moves or not clears:
                scene = table.hand_scene()
                scene.base[720:980, 860:950] = 0
                return scene

        def centre(units, guard):
            guard()
            moves.append((units, list(t.inputs)))

        t = Table([H0], {H0: PLAY1}, fault=covered, max_inputs=1)
        t.native.center_cursor = centre
        result = t.run()
        self.assertEqual(moves, [(0, [])])
        return t.inputs, result

    def test_moves_once_then_reads_new_cards_before_selecting(self):
        self.assertEqual(self.table(True)[0], [select(0)])

    def test_still_unreadable_never_clicks_or_moves_again(self):
        inputs, result = self.table(False)
        self.assertFalse(inputs)
        self.assertIn('第 4 张', result)

    def after_discard(self, readable):
        """弃牌后新手牌先认出两帧，随后鼠标下面的「弃牌」变亮、字看不清。readable(移开几次) 为真时恢复。"""
        moves = []

        def bright(t):
            if t.discards == 3 and t.phase == 'hand' and t.hand_frame > 2 and not t.raised and not readable(len(moves)):
                scene = t.hand_scene()
                scene.marks = {k: v for k, v in scene.marks.items() if k not in ('discard', 'd3')}
                return scene

        def centre(units, guard):
            guard()
            moves.append((units, t.clock.now, list(t.inputs)))
            if len(moves) == 1 and self.blocked:
                raise WindowTemporarilyBlocked('点击位置被遮挡')

        t = Table([H0, H1], {H0: ('discard', (0, 1, 2), '散证', 0), H1: PLAY1}, fault=bright, max_inputs=5)
        t.native.center_cursor = centre
        result = t.run()
        return t, moves, result

    blocked = False

    def test_moves_off_the_button_once_after_a_discard(self):
        for self.blocked in (False, True):
            with self.subTest(blocked=self.blocked):
                t, moves, _ = self.after_discard(lambda n: n)
                sent = [select(0), select(1), select(2), DISCARD_KEY]
                self.assertEqual(t.inputs, sent + [select(0)])
                self.assertEqual([(m[0], m[2]) for m in moves], [(0, sent)])
                self.assertLess(t.clock.now - moves[0][1], 2)

    def test_button_still_unreadable_after_moving_waits_as_before(self):
        t, moves, result = self.after_discard(lambda n: False)
        self.assertEqual(t.inputs, [select(0), select(1), select(2), DISCARD_KEY])
        self.assertEqual(len(moves), 1)
        self.assertIn('当前选牌失败', result)


CARDS = tuple('8B 8R 8Y 2G 2R 4B 5B 7R'.split())
NEXT = tuple('aR aB kG kB 9Y 4B 5B 7R'.split())
LEVELS = {'成对': (45, 4), '同族': (65, 9), '三方': (60, 5)}


class ResumeTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'vine-resume.json'
        self.round, self.money, self.stock = '8/14', '27', '知情者5/5'
        self.shown = ''
        self.plays, self.discards, self.score, self.target = 3, 3, 3465, 6000
        self.task = NS(ocr=self.ocr, config={}, info_set=lambda *args: None)
        self.enterContext(patch.object(vine, '_text', new=self.text))

    def player(self):
        return vine.Player(vine_resume.Record(self.path))

    def text(self, frame, task, box):
        return {1496: f'我方{self.score}对方{self.target}', 1627: '回合'+self.round,
                330: self.money}.get(box[0], '')

    def ocr(self, frame, **kwargs):
        if frame.shape[:2] == (110, 158):
            return [NS(name=self.money)]
        if frame.shape[:2] == (94, 318):
            return [NS(name=self.stock)]
        return [NS(name=self.stock), NS(name=self.shown)]

    def hand(self, player, cards=CARDS, raised=()):
        frame = _frame(cards, raised)
        if raised:
            frame[675:705, 1101:1141] = 200
        marks = {'size', 'order', 'discard', 'd'+str(self.discards),
                 'play' if raised else 'play_off', ('a' if raised else 'p')+str(self.plays)}

        def hit(key, *args, **kwargs):
            key = key.removeprefix('vine_')
            if key in marks:
                return (1, 1)
            if len(key) == 2 and key[0] in 'rs':
                return _hit(cards, raised)(key, *args, **kwargs)
        return player.step(frame, self.task, hit)

    def shop(self, player):
        def hit(key, *a, **kw):
            if key in ('vine_shop', 'vine_refresh', 'vine_next'):
                return 1209, 968
        player.step(Scene().base, self.task, hit)
        return player.step(Scene().base, self.task, hit)

    def start(self):
        p = self.player()
        p.chapter = (1, 8)
        p.levels.update(LEVELS)
        p.strategy.knowers = [dict(id='named', name='双射之冠', red=18),
                              dict(id='named', name='饱和集', red=4),
                              dict(id='kuxiu', name='苦修', mult=1.3),
                              dict(id='qiongtu', name='穷途之冠'),
                              dict(id='named', name='首秀', paid=8, fated=True, description='宿命：无法卖出')]
        state = self.hand(p)
        self.assertEqual(state['page'], 'hand')
        return p

    def submit(self, p, action='play'):
        p.after_click(dict(page='hand', cards=CARDS, choice=(0, 1, 2, 3, 4), action=action,
                           plays=self.plays, discards=self.discards, scores=(self.score, self.target),
                           click=(1117 if action == 'play' else 601, 692)))

    def won(self):
        p = self.start()
        self.submit(p)
        p.after_click(dict(page='round_win'))
        return p

    def test_unscored_growth_across_three_plays_and_restart(self):
        p = self.start()
        s = p.strategy
        s.knowers[:2] = [dict(id='named', name='孤行之冠', red=10), dict(id='named', name='稳定结构')]
        hand = dict(cards=CARDS, choice=(0, 1, 3, 5), plays=4, discards=3, action='discard')
        s.receipt(hand, LEVELS)
        self.assertEqual([k.get('red', 0) for k in s.knowers[:2]], [10, 0])
        # 三次都是一对 8，依次带两张、一张、两张不计分牌。孤行原有狡猾加成。
        for plays, choice, expected in ((4, (0, 1, 3, 5), [18, 10]), (3, (0, 1, 5), [22, 10]),
                                        (2, (0, 1, 5, 6), [30, 20])):
            s.receipt(dict(hand, action='play', choice=choice, plays=plays), LEVELS)
            self.assertEqual([k.get('red', 0) for k in s.knowers[:2]], expected)
        self.plays, self.score = 1, 5500
        p.record.receipt(s, self.plays, self.discards, self.score)
        other = self.player()
        self.hand(other, NEXT)
        self.assertEqual(other.strategy.knowers, s.knowers)

    def test_verified_play_and_discard_resume_before_next_decision(self):
        for action in ('play', 'discard'):
            with self.subTest(action=action):
                self.path.unlink(missing_ok=True)
                self.plays, self.discards, self.score = 3, 3, 3465
                self.shown = ''
                p = self.start()
                self.submit(p, action)
                if action == 'play':
                    self.plays -= 1
                    self.score += 500
                else:
                    self.discards -= 1
                self.assertEqual(self.hand(p, NEXT)['page'], 'transition')
                before = self.hand(p, NEXT)
                self.shown = '成对2级'
                other = self.player()
                after = self.hand(other, NEXT, (0, 1))
                self.assertEqual(after['audit']['knowers'], before['audit']['knowers'])
                self.assertEqual(after['estimate'], before['estimate'])
                self.assertEqual(other.levels, LEVELS)
                self.assertEqual(other.strategy.seen, ['8S', '8R', '8M', '2F', '2R'])
                self.assertEqual(other.strategy.played, {'三二互证': 1} if action == 'play' else {})
                self.assertEqual([k['red'] for k in other.strategy.knowers[:2]],
                                 [26, 8] if action == 'play' else [18, 4])

    def test_last_play_is_booked_once_before_restart_in_shop(self):
        p = self.won()
        p.after_click(dict(page='round_win'))
        self.money = '31'
        self.shop(p)
        resumed = self.player()
        self.assertEqual(self.shop(resumed)['page'], 'shop')
        self.assertEqual(resumed.levels, LEVELS)
        s = resumed.strategy
        self.assertEqual((s.money, s.round, s.target, s.role), (31, '8/14', 6000, 1))
        self.assertEqual((s.knowers[0]['red'], s.knowers[1]['red'], s.knowers[2]['mult']), (26, 8, 1.6))
        self.assertEqual(s.knowers[-1]['description'], '宿命：无法卖出')
        self.assertEqual(s.played, {'三二互证': 1})
        self.assertEqual(s.round_shape, (8, 3, 3))
        s.policy = CLASSIC_POLICY
        self.assertEqual(s.shop_round(), 8)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_shop_without_win_prompt_books_last_hand_before_buying(self):
        p = self.start()
        self.submit(p)
        self.shop(p)
        self.assertEqual(p.strategy.knowers[0]['red'], 26)
        p.after_click(dict(page='shop'))
        self.assertEqual(p.receipts, 1)
        other = self.player()
        self.shop(other)
        self.assertEqual(other.strategy.knowers, p.strategy.knowers)

    def test_stop_after_purchase_with_no_banner_before_leaving_shop(self):
        self.money = '10'
        self.shop(self.won())
        game = shops.Game(ActionJournal(self.path.with_name('pending.json')), ['shop'], shops=['ok'])
        game.player, game.text, game.task.ocr = self.player, self.text, self.ocr

        def stop(key, value):
            if key == '本次购物':
                raise shops.Interrupted

        game.task.info_set = stop
        with self.assertRaises(shops.Interrupted):
            game.run()
        self.money = '7'
        p = self.player()
        self.shop(p)
        self.assertEqual(p.levels, {**LEVELS, '同族': (80, 12)})
        self.assertEqual(p.strategy.knowers[0]['red'], 26)

    def trade(self, p, verified):
        self.task.config[vine_shop.OPTION] = self.task.config[vine_shop.REFRESH_OPTION] = True
        self.task.sleep = lambda t: None
        vine_shop.handle_shop(self.task, None, NS(assert_valid=lambda: None), NS(assert_clear=lambda: None),
                              lambda: (Scene().base, None), lambda: None, strategy=p.strategy, on_verified=verified)

    def test_sale_and_replacement_are_saved_separately(self):
        self.task.config[vine_sale.SALE_OPTION] = True
        p = self.won()
        self.shop(p)
        wanted = vine_shop.Offer('节俭', (0, 0), 27, (0, 0), (894, 475), 5, 'white', '节俭', 5,
                                 description='每有1次剩余弃牌次数+25传闻', capacity=5)
        p.strategy.sell_pair = lambda offers: (wanted, 0, 2)
        self.enterContext(patch.object(vine_shop, '_offer', new=lambda *a: None))
        self.enterContext(patch.object(vine_shop, '_all_offers', new=lambda *a, **kw: [
            replace(wanted, owned=4, clues=29)]))
        self.enterContext(patch.object(vine_sale, 'execute_sale', new=lambda *a, **kw: 29))
        self.enterContext(patch.object(vine_shop, '_buy_one', new=lambda *a: (True, {})))
        receipts = []

        def verified():
            p.shop_verified()
            self.money, self.stock = ('24', '知情者5/5') if receipts else ('29', '知情者4/5')
            other = self.player()
            self.shop(other)
            self.assertTrue(other.strategy.sold)
            receipts.append([k['name'] for k in other.strategy.knowers])

        self.trade(p, verified)
        remaining = ['饱和集', '苦修', '穷途之冠', '首秀']
        self.assertEqual(receipts, [remaining, remaining+['节俭']])
        other = self.player()
        self.shop(other)
        other.strategy.sell_pair = lambda offers: self.fail('同一家店重启后不再卖第二次')
        self.trade(other, other.shop_verified)
        other.new_round()
        self.assertFalse(other.strategy.sold)

    def test_refresh_limit_survives_restart_and_resets_next_round(self):
        self.money = '40'
        self.shop(self.won())
        self.enterContext(patch.object(vine_shop, '_offer', new=lambda *a: None))
        self.enterContext(patch.object(vine_shop, '_refresh_view', new=lambda *a: NS(clues=int(self.money), price=4)))
        self.enterContext(patch.object(vine_shop, '_refresh', new=lambda *a: int(self.money)-4))
        for left in (36, 32):
            p = self.player()
            self.shop(p)
            p.strategy.policy = CLASSIC_POLICY
            def stop():
                p.shop_verified()
                raise shops.Interrupted
            with self.assertRaises(shops.Interrupted):
                self.trade(p, stop)
            self.money = str(left)
        p = self.player()
        self.shop(p)
        self.assertEqual(p.strategy.refreshes, 2)
        p.strategy.policy = CLASSIC_POLICY
        self.trade(p, lambda: self.fail('重启后多换了一次'))
        p.after_click(dict(page='shop'))
        self.assertEqual(p.strategy.refreshes, 0)

    def test_round_and_stock_can_be_split_into_separate_words(self):
        self.start()
        self.round = ''
        self.task.ocr = lambda **kw: [NS(name=w) for w in ('回合', '8／14', '知情者', '5/5', '27', '成对', '2级')]
        p = self.player()
        self.assertEqual(len(self.hand(p, NEXT, (0, 1))['audit']['knowers']), 5)

    def test_hidden_clues_on_table_keep_last_verified_amount(self):
        self.start()
        self.money = ''
        p = self.player()
        self.hand(p)
        self.assertEqual((p.strategy.money, len(p.strategy.knowers)), (27, 5))

    def test_conflicting_role_or_round_does_not_restore(self):
        self.start()
        data = self.path.read_bytes()
        p = self.player()
        p.chapter = (2, 3)
        self.assertFalse(self.hand(p)['audit']['knowers'])
        self.path.write_bytes(data)
        self.shown = '回合7/14'
        self.assertFalse(self.hand(self.player())['audit']['knowers'])

    def test_restart_after_round_win_resets_round_only(self):
        self.won()
        self.round, self.target, self.score, self.plays = '9/14', 8000, 0, 4
        p = self.player()
        self.hand(p)
        self.assertEqual((p.strategy.round, p.strategy.target), ('9/14', 8000))
        self.assertEqual(p.strategy.seen, [])
        self.assertEqual(p.strategy.knowers[0]['red'], 26)
        self.assertEqual(p.strategy.knowers[2]['mult'], 1.6)
        self.assertEqual(p.levels, LEVELS)
        restarted = self.player()
        self.assertEqual(self.hand(restarted)['audit']['knowers'], p.strategy.knowers)

    def test_stop_before_receipt_books_the_hand_once_the_screen_shows_it(self):
        for page, money, mult in (('hand', '27', 1.3), ('shop', '37', 1.6), ('next', '37', 1.6)):
            with self.subTest(page=page):
                self.round, self.plays, self.score, self.money = '8/14', 3, 3465, '27'
                self.path.unlink(missing_ok=True)
                self.submit(self.start())
                self.plays, self.score, self.money = 2, 3965, money
                other = self.player()
                if page == 'shop':
                    self.shop(other)
                else:
                    if page == 'next':
                        self.round, self.plays, self.score = '9/14', 4, 0
                    self.hand(other, NEXT)
                s = other.strategy
                self.assertEqual((s.knowers[0]['red'], s.knowers[1]['red'], s.knowers[2]['mult']), (26, 8, mult))
                self.assertEqual((s.played, s.money, other.levels), ({'三二互证': 1}, int(money), LEVELS))
                self.assertEqual(s.seen, ['8S', '8R', '8M', '2F', '2R'] if page == 'hand' else [])

    def test_unbooked_hand_needs_matching_counters_and_plausible_balance(self):
        self.submit(self.start())
        old = self.path.read_bytes()
        for page, wrong in (('hand', dict(plays=1)), ('hand', dict(discards=2)), ('hand', dict(score=3000)),
                            ('hand', dict(target=7000)), ('hand', dict(money='37')), ('hand', dict(round='9/14')),
                            ('shop', dict(money='20')), ('shop', dict(money='70')), ('shop', dict(money='')),
                            ('shop', dict(round='9/14')), ('shop', dict(stock='知情者4/5'))):
            with self.subTest(page=page, wrong=wrong):
                self.path.write_bytes(old)
                self.round, self.plays, self.discards, self.score = '8/14', 2, 3, 3965
                self.target, self.money, self.stock = 6000, '27', '知情者5/5'
                vars(self).update(wrong)
                other = self.player()
                self.shop(other) if page == 'shop' else self.hand(other, NEXT)
                self.assertFalse(other.strategy.knowers)

    def test_shop_without_round_text_trades_nothing_until_the_next_round_is_checked(self):
        # 实机的商店页没有「回合几」，余额和人数一样也可能是另一局。
        for stop, money in (('won', '37'), ('shop', '27'), ('pending', '37')):
            for following, kept in (('9/14', 5), ('4/14', 0), ('9/12', 0), ('8/14', 0)):
                with self.subTest(stop=stop, following=following):
                    self.path.unlink(missing_ok=True)
                    self.round, self.money, self.plays, self.score, self.target, self.shown = '8/14', '27', 3, 3465, 6000, ''
                    if stop == 'pending':
                        self.submit(self.start())
                    else:
                        p = self.won()
                        if stop == 'shop':
                            self.shop(p)
                    old = self.path.read_bytes()
                    self.round, self.money = '', money
                    self.shown = '下一回合 52/52'  # 按钮和右下角的牌堆会读到一起
                    p = self.player()
                    self.shop(p)
                    self.assertEqual((p.strategy.knowers, p.strategy.round, p.levels, p.strategy.hold), ([], None, {}, True))
                    game = shops.Game(ActionJournal(self.path.with_name('pending.json')), ['shop'], shops=['ok'])
                    with patch.object(vine_shop, '_offer', side_effect=AssertionError('没核对就去买卖')):
                        self.assertEqual(vine_shop.handle_shop(game.task, game.native, NS(assert_valid=lambda: None), game.journal,
                                                               None, lambda: None, strategy=p.strategy), {})
                    self.assertEqual(self.path.read_bytes(), old)
                    p.after_click(dict(page='shop'))
                    self.assertFalse(p.strategy.hold)
                    self.round, self.plays, self.score, self.target, self.shown = following, 4, 0, 8000, ''
                    self.hand(p, NEXT)
                    self.assertEqual((len(p.strategy.knowers), p.strategy.round), (kept, following))
                    self.assertEqual(p.levels, LEVELS if kept else {})
                    if kept:
                        self.assertEqual((p.strategy.knowers[2]['mult'], p.strategy.refreshes, p.strategy.sold), (1.6, 0, False))

    def test_another_game_with_the_same_balance_only_loses_one_shop(self):
        self.shop(self.won())
        self.round = ''
        for money, stock in (('22', '知情者5/5'), ('27', '知情者4/5')):
            with self.subTest(money=money, stock=stock):
                self.money, self.stock = money, stock
                p = self.player()
                self.shop(p)
                self.assertFalse(p.strategy.hold)
                self.assertFalse(p.strategy.knowers)

    def test_stop_right_after_a_win_accepts_the_prize_money(self):
        self.won()
        self.money = '37'
        p = self.player()
        self.shop(p)
        self.assertEqual((len(p.strategy.knowers), p.strategy.money, p.strategy.knowers[2]['mult']), (5, 37, 1.6))

    def test_restart_while_score_and_play_count_still_show_previous_hand(self):
        p = self.start()
        self.submit(p)
        other = self.player()
        self.assertFalse(self.hand(other)['audit']['knowers'])

    def test_mismatch_discards_whole_record(self):
        self.start()
        data = self.path.read_bytes()
        for key, wrong in (('round', '7/14'), ('round', '10/14'), ('round', '8/13'), ('round', ''),
                           ('stock', '知情者4/5'), ('stock', '知情者5/6'), ('stock', ''),
                           ('target', 7000), ('money', '23'), ('money', '2?'), ('score', 3500), ('plays', 2),
                           ('discards', 2), ('shown', '成对3级'), ('shown', '双发2级')):
            with self.subTest(key=key, wrong=wrong), patch.object(self, key, wrong):
                self.path.write_bytes(data)
                p = self.player()
                state = self.hand(p, NEXT, (0, 1))
                self.assertEqual(state['page'], 'hand')
                self.assertFalse(state['audit']['knowers'])
                self.assertFalse(p.levels)

    def test_shop_requires_matching_balance_round_and_both_stock_numbers(self):
        self.shop(self.won())
        data = self.path.read_bytes()
        for key, wrong in (('round', '8/12'), ('round', '9/14'), ('round', '10/14'), ('money', '22'), ('money', ''),
                           ('stock', '知情者4/5'), ('stock', '知情者5/6')):
            # 实际的商店页不显示回合；万一读到了又不对，照样不认。
            with self.subTest(key=key, wrong=wrong), patch.object(self, key, wrong):
                self.path.write_bytes(data)
                p = self.player()
                self.shop(p)
                self.assertFalse(p.strategy.knowers)
                self.assertFalse(p.levels)
                self.assertIsNone(p.strategy.round)

    def test_damaged_record_does_not_stop_takeover(self):
        self.start()
        data = json.loads(self.path.read_text(encoding='utf8'))
        data['knowers'][0]['red'] = 90
        for broken in (b'{', b'\xff', b'[]', b'{}', json.dumps(data).encode()):
            self.path.write_bytes(broken)
            p = self.player()
            self.assertEqual(self.hand(p)['page'], 'hand')
            self.assertFalse(p.strategy.knowers)
            self.assertFalse(p.levels)

    def test_new_game_clears_progress_but_continue_does_not(self):
        for page, label in (('stage', '开始竞秘'), ('result', '重新挑战')):
            self.start()
            p = self.player()
            p.after_click(dict(page='stage', label='继续游戏'))
            self.assertTrue(self.path.exists())
            p.after_click(dict(page=page, label=label))
            self.assertFalse(self.path.exists())
            self.assertFalse(self.hand(p)['audit']['knowers'])
