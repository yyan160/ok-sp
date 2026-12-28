"""#442 提交后逐帧对照。沿用 #436 的假时钟和合成牌桌，不发送真实输入。"""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from src.daily_flow import window_retry
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.modules import vine
from src.daily_flow.window_retry import UNCLEAR_INPUT, WindowTemporarilyBlocked, hard_stop
from tests.test_vine_long_animation import HIDDEN, NEW_HAND, PLAY, ROUND_WIN, SUBMIT, WIN_CLICK, Loop
from tests.test_vine_redeal import AFTER, AFTER_NO_D, BLANK, DISCARD_CLICK, H1, H2, SELECT_FIRST, Harness, Scene
from tests.test_vine_short_hand import read, table


SHOW = '上一手待确认，等待演出，已等 0 秒，期间不点击'
REMINDERS = [f'计分演出还没完，已等 {s} 秒，期间不点击' for s in (18, 33, 48, 63, 78)]
SECOND = '上一手待确认，等待新手牌：等待第二帧确认，复核 0 次，期间不点击'
COUNTERS = '上一手待确认，等待新手牌：剩余次数未确认，复核 1 次，期间不点击'
DISCARDED = '新手牌已确认（弃牌回执），恢复正常决策'
TWINS = tuple('aY kG jG 9Y 9G 5Y 5Y 3G'.split())


class WaitTests(unittest.TestCase):
    def check_trace(self, game, inputs, elapsed, statuses):
        self.assertEqual(game.inputs, inputs)
        self.assertAlmostEqual(game.clock.now - game.submitted_at, elapsed)
        self.assertEqual([c.args[1] for c in game.task.info_set.call_args_list if c.args[0] == '牌局状态'], statuses)
        # 这段只点鼠标，不应按住或松开任何键盘按键。
        game.native.activity_keys.assert_not_called()
        game.native.send_key_down.assert_not_called()
        game.native.send_key_up.assert_not_called()

    def watch_keys(self, game):
        game.native.activity_keys = Mock()
        game.native.send_key_down = Mock()
        game.native.send_key_up = Mock()

    def test_play(self):
        self.enterContext(patch('src.daily_flow.activities.unique_hit', new=lambda *a: None))
        timeout = '出牌或弃牌后画面未恢复（等待演出，已等 90 秒，复核 0 次），停止操作'
        cases = (
            ('原牌未扣次数', lambda t: PLAY, 18.06, None, '未确认出牌或弃牌次数减少，停止操作',
             ['上一手待确认，等待结算与新手牌恢复，期间不点击']),
            ('一直收桌', lambda t: HIDDEN, 90.1, None, timeout, [SHOW, *REMINDERS]),
            ('计分后发牌', lambda t: HIDDEN if t < 45 else NEW_HAND, 45.47, SELECT_FIRST, '已继续',
             [SHOW, *REMINDERS[:2], '新手牌已确认（出牌回执），恢复正常决策']),
            ('回合胜利', lambda t: HIDDEN if t < 3 else ROUND_WIN, 3.46, WIN_CLICK, '已继续',
             [SHOW, '牌局画面已恢复，继续核对操作']),
        )
        for name, frames, elapsed, click, result, statuses in cases:
            with self.subTest(name):
                game = Loop(frames)
                self.watch_keys(game)
                self.assertEqual(game.run(), result)
                self.check_trace(game, [SUBMIT, click] if click else [SUBMIT], elapsed, statuses)

    def test_interrupted(self):
        self.enterContext(patch('src.daily_flow.activities.unique_hit', new=lambda *a: None))
        self.enterContext(patch.object(window_retry, 'INTERRUPTIONS', window_retry.InterruptionLog()))
        for event in ('遮挡', '按下 F10，停止本次前台操作', '检测到按键或鼠标按下，停止输入。', UNCLEAR_INPUT):
            with self.subTest(event):
                game = Loop(lambda t: HIDDEN)
                self.watch_keys(game)

                def check():
                    if game.submitted_at is not None and game.elapsed() >= 2:
                        if event == '遮挡':
                            raise WindowTemporarilyBlocked(event)
                        raise hard_stop(event)

                def unclear(*args):
                    game.click(*args)
                    raise hard_stop(UNCLEAR_INPUT)

                game.native.check = check
                if event == UNCLEAR_INPUT:
                    game.native.click_client = unclear
                if event == '遮挡':
                    self.assertEqual(game.run(), '窗口遮挡或失焦仍未恢复，已复核 3 次：遮挡')
                    self.assertEqual(game.infos('窗口遮挡复核'), [f'{i}/3，2 秒后重新识别：遮挡' for i in (1, 2, 3)])
                    self.check_trace(game, [SUBMIT], 8.1, [SHOW])
                else:
                    with self.assertRaises(RuntimeError) as caught:
                        game.run()
                    self.assertEqual(str(caught.exception), event)
                    self.check_trace(game, [SUBMIT], 0 if event == UNCLEAR_INPUT else 2.1,
                                     [] if event == UNCLEAR_INPUT else [SHOW])

    def test_discard(self):
        one, two = Scene(H1, (), AFTER), Scene(H2, (), AFTER)
        unread = Scene(H1, (), AFTER_NO_D)

        def alternating(t):
            if t < 17.5:
                return BLANK
            return one if round((t-17.5)/.2) % 2 == 0 else two

        cases = (
            ('两帧相同', lambda t: one, .87, [DISCARD_CLICK, SELECT_FIRST],
             '出现确认提示，未继续红藤操作，请手动核对', [SECOND, DISCARDED]),
            ('两帧不同', alternating, 20.1, [DISCARD_CLICK],
             '出牌或弃牌后等待第二帧确认超时，复核 0 次，停止操作', [SHOW, SECOND]),
            ('次数不清', lambda t: unread, 20.05, [DISCARD_CLICK],
             '已重新识别 3 次，出牌或弃牌剩余次数未读全（剩余次数未确认，等待中复核 3 次），停止操作', [COUNTERS]),
            ('一直收桌', lambda t: BLANK, 30.1, [DISCARD_CLICK],
             '出牌或弃牌后画面未恢复（等待演出，已等 30 秒，复核 0 次），停止操作', [SHOW]),
        )
        for name, frames, elapsed, inputs, result, statuses in cases:
            with self.subTest(name):
                game = Harness(self, frames)
                self.watch_keys(game)
                self.assertEqual(game.run(), result)
                self.check_trace(game, inputs, elapsed, statuses)

    def test_twin_needs_the_pile_in_both_captures(self):
        cards = TWINS
        player = vine.Player()
        player.strategy.decide = lambda *args: ('play', (0,), '散证', 21)
        first = read(player, cards, pile='', plays=4)
        player.after_click(first)
        # 决策时没读清，提交前才读到。补回同牌后，整手和原来一样。
        submit = read(player, cards, (0,), pile='37/52', plays=4)
        self.assertEqual(submit.get('click'), (1117, 692))
        player.after_click(submit)
        self.assertEqual(player.strategy.pile, 37)
        after = dict(cards=cards, pile='36/52', plays=3, score=1221)
        for changed in (dict(pile='37/52'), dict(pile=''), dict(pile='35/52'), dict(pile='36'),
                        dict(raised=(0,)), dict(plays=4), dict(discards=1), dict(score=1200),
                        dict(cards=cards[:6]+('4G', '3G'))):
            with self.subTest(changed):
                self.assertNotIn('click', read(player, **after))
                self.assertEqual(player.wait_phase, 'second_frame')
                self.assertNotIn('click', read(player, **(after | changed)))
                self.assertEqual(player.receipts, 0)
        frame = table(cards, plays=3, discards=0)
        for same in (frame, frame.view()):
            self.assertNotIn('click', read(player, frame=same, **after))
        self.assertEqual(read(player, frame=frame.copy(), **after).get('cards'), cards)
        self.assertEqual(player.receipts, 1)

    def test_full_hand_can_draw_the_last_twin_only_with_a_known_pile(self):
        for before, after, expected in ((None, '43/52', 0), (0, '0/52', 0), (1, '0/52', 1)):
            with self.subTest(before=before):
                player = vine.Player()
                player.strategy.pile = before
                player.after_click(dict(page='hand', cards=TWINS, action='discard', choice=(0,),
                                        plays=1, discards=1, scores=(1200, 8000), click=(601, 692)))
                self.assertNotIn('click', read(player, TWINS, pile=after))
                state = read(player, TWINS, pile=after)
                self.assertEqual('click' in state, bool(expected))
                self.assertEqual(player.receipts, expected)

    def test_last_twin_needs_all_remaining_cards_and_unchanged_discard_score(self):
        player = vine.Player()
        player.strategy.pile = 2
        player.after_click(dict(page='hand', cards=TWINS, action='discard', choice=(0, 1, 2),
                                plays=1, discards=1, scores=(1200, 8000), click=(601, 692)))
        short = TWINS[1:]
        for changed in (dict(cards=TWINS[2:]), dict(score=1221), dict(pile='1/52'),
                        dict(cards=TWINS), dict(cards=short[:5]+('4G', '3G'))):
            for _ in range(2):
                self.assertNotIn('click', read(player, **(dict(cards=short, pile='0/52') | changed)))
        self.assertNotIn('click', read(player, short, pile='0/52'))
        self.assertEqual(read(player, short, pile='0/52').get('cards'), short)
        self.assertEqual(player.receipts, 1)

    def test_ocr_per_frame(self):
        unread, hand = Scene(H1, (), AFTER_NO_D), Scene(H1, (), AFTER)
        game = Harness(self, lambda t: unread if t < .6 else hand)
        self.watch_keys(game)
        calls = []
        game.on_capture = lambda game: calls.append(0)

        def ocr(frame, **kwargs):
            calls[-1] += 1
            if frame.shape[:2] == (72, 200):
                return [NS(name='41/52' if game.submitted_at is not None else '44/52')]
            return [NS(name='我方1200对方8000')] if frame.shape[:2] == (88, 800) else []

        # 不替换 vine._text，直接数每帧调用 task.ocr 的次数。
        game.task.ocr = ocr
        with patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now), acquire_window_lease() as lease:
            run_activity(game.task, game.native, lease, NS(assert_clear=Mock()), 'vine', game.make_player, ())
        # 两手都已发齐，只有各自首次决策时多读一次牌堆。
        self.assertEqual(calls, [4, 1, 1, 1, 2, 5, 2, 0])
        self.check_trace(game, [DISCARD_CLICK, SELECT_FIRST], 1.27,
                         [COUNTERS, '上一手待确认，等待新手牌：等待第二帧确认，复核 2 次，期间不点击', DISCARDED])
