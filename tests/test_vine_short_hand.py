"""牌堆见底。牌桌用清单里的牌角拼成，文字读数用替身。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import activities
from src.daily_flow.modules import vine, vine_plan, vine_recog, vine_resume
from src.daily_flow.modules.vine_wait import HandWait
from src.daily_flow.vine_engine import advise, es_play, planner, rollout, strategy
from tests import test_vine_redeal as redeal
from tests.test_vine_discard import hit_on, scene, table
from tests.test_vine_receipt import PLAY_KEY
from tests.test_vine_ten_cards import SizedTable, pick

CARDS = tuple('aR tG 9B 9G 2G'.split())
MORE = tuple('aR tG 9B 9G 8Y 7R 6B 5G 2G'.split())


def read(player, cards=CARDS, raised=(), *, frame=None, size=None, pile='0/40', plays=1, discards=0,
         score=1200, task=None, hit=None):
    if frame is None:
        frame = table(cards, raised, plays, discards)
    texts = {(897, 979, 1031, 1048): size or f'{len(cards)}/8', (1496, 137, 1896, 181): f'我方{score}对方8000',
             (570, 653, 760, 725): f'弃牌({discards})', (1120, 653, 1310, 725): f'出牌({plays})',
             vine.ROUND_BOX: '回合8/12'}

    def text(frame, task, box):
        return pile if box[0] < 1597 < box[2] and box[1] < 1020 < box[3] else texts.get(box, '')

    with patch.object(vine, '_text', new=text):
        return player.step(frame, task, hit or hit_on(frame))


class ShortHandTests(unittest.TestCase):
    def test_counts_and_centres(self):
        for n, limit in [(n, 8) for n in range(1, 8)] + [(8, 9), (9, 10)]:
            with self.subTest(n=n, limit=limit):
                player = vine.Player()
                cards = MORE[:n]
                frame = table(cards, plays=1, discards=0)
                frame[979:1048, 897:1031] = 0
                size = f'{n}/{limit}'
                self.assertNotIn('click', read(player, frame=frame, size=size))
                state = read(player, frame=frame.copy(), size=size)
                self.assertEqual(state.get('cards'), cards)
                self.assertEqual(state['action'], 'play')
                self.assertTrue(activities.point_allowed('vine', 'hand', state['click']))
                self.assertEqual(len(vine_recog.slot_report(frame, n, measure=True)), n)
        self.assertEqual([vine_recog.card_center_x(5, i) for i in range(5)], [742, 855, 969, 1083, 1196])

    def test_no_missing_or_nonzero_pile_and_no_flicker(self):
        for invalid in (dict(pile=''), dict(pile='1/40'), dict(pile='10/40'), dict(pile='0/40张'),
                        dict(pile='0/0'), dict(size='5/11'), dict(size='5/9'), dict(size='5/8张')):
            with self.subTest(invalid=invalid):
                player = vine.Player()
                self.assertNotIn('click', read(player))
                self.assertNotIn('click', read(player, **invalid))
                self.assertNotIn('click', read(player))
                self.assertEqual(read(player).get('click'), (969, 965))

    def test_extra_cards_and_weak_corners_stop_selection(self):
        p = vine.Player()
        p.read_pass = 3
        frame = table(CARDS, plays=1, discards=0)
        real = hit_on(frame)

        def weak(key, *args, threshold):
            if key != 'vine_rt' or threshold <= .81:
                return real(key, *args, threshold=threshold)

        for _ in range(2):
            self.assertNotIn('click', read(p, size='3/8'))
        for _ in range(2):
            self.assertNotIn('click', read(p, hit=weak))
        self.assertNotIn('click', read(p))
        self.assertEqual(read(p).get('cards'), CARDS)

    def test_two_captures_and_each_selection(self):
        player = vine.Player()
        frame = table(CARDS, plays=1, discards=0)
        for raw, ready in ((frame, False), (frame.view(), False), (frame.copy(), True)):
            scaled = frame.copy()
            player.raw_capture = raw, scaled
            state = read(player, frame=scaled)
            self.assertEqual('click' in state, ready)
        for raised, point in (((2,), (1083, 965)), ((2, 3), (1117, 692))):
            player.after_click(state)
            read(player, raised=raised)
            state = read(player, raised=raised)
            self.assertEqual(state.get('click'), point)
            self.assertTrue(player.selection_confirmed(state))
        self.assertEqual(state['selected'], (2, 3))
        player.after_click(state)
        self.assertEqual(read(player, size='3/8'), {'page': 'transition'})

    def test_small_window_needs_both_button_texts_and_digits(self):
        frame = table(CARDS, plays=1, discards=0)
        real = hit_on(frame)

        def hit(key, *args, **kw):
            if key not in ('vine_discard', 'vine_play_off', 'vine_d0', 'vine_p1', 'vine_p1_clear'):
                return real(key, *args, **kw)

        for plays in (1, 2):
            p = vine.Player()
            for _ in range(2):
                state = read(p, frame=frame.copy(), task=NS(ocr=lambda **kw: []), hit=hit, plays=plays)
            self.assertEqual('click' in state, plays == 1)

    def test_short_receipt_needs_retained_cards_and_new_score(self):
        p = vine.Player()
        p.after_click(dict(page='hand', cards=MORE[:4]+('8R', '6G', '4Y', '2G'), action='play',
                           choice=(4, 5, 6), plays=2, discards=0, scores=(1100, 8000), click=(1117, 692)))
        for kw in (dict(score=1100), dict(cards=CARDS[:-1]), dict(pile='2/40')):
            for _ in range(2):
                self.assertNotIn('click', read(p, **kw))
        self.assertNotIn('click', read(p))
        self.assertEqual(read(p).get('cards'), CARDS)
        self.assertEqual(p.receipts, 1)
        self.assertEqual(p.strategy.seen, ['8R', '6F', '4M'])

    def test_last_draw_must_arrive_after_discard(self):
        p = vine.Player()
        p.strategy.pile = 1
        p.after_click(dict(page='hand', cards=CARDS+('8R', '6G', '4Y'), action='discard',
                           choice=(5, 6, 7), plays=1, discards=1, scores=(1200, 8000), click=(601, 692)))
        for _ in range(2):
            self.assertNotIn('click', read(p))
        self.assertNotIn('click', read(p, CARDS+('2R',)))
        self.assertEqual(read(p, CARDS+('2R',)).get('hand_size'), 6)
        self.assertEqual(p.receipts, 1)

    def test_play_until_win_from_a_short_hand(self):
        original = redeal.text_of

        def labels(scene_of):
            text = original(scene_of)

            def read_text(frame, task, box):
                if box == redeal.SIZE_BOX:
                    return f'{len(scene_of(frame).cards)}/9'
                if box == vine.PILE_BOX:
                    return '0/40'
                return text(frame, task, box)
            return read_text

        game = SizedTable([CARDS, ('aR', 'tG', '2G')], target=3000, max_inputs=6)
        with patch.object(redeal, 'text_of', new=labels):
            self.assertIn('确认提示', game.run())
        self.assertEqual(game.inputs[:5], [pick(5, 2), pick(5, 3), PLAY_KEY, pick(3, 0), PLAY_KEY])
        self.assertEqual(game.inputs[5][0], 'activity_round_win')
        self.assertEqual((game.receipts, game.task.vine_hand_count), (2, 9))

    def hover(self, *frames, at=1):
        """5/8 手牌点第 at 下之前，指针落位后的复核画面依次换成 frames，None 保持原样，用完后也保持原样。"""
        original, seen = redeal.text_of, []

        def labels(scene_of):
            text = original(scene_of)

            def read_text(frame, task, box):
                if box == redeal.SIZE_BOX:
                    return f'{len(scene_of(frame).cards)}/8'
                return '0/40' if box == vine.PILE_BOX else text(frame, task, box)
            return read_text

        def fault(game):
            if getattr(game.native, 'point', None) is None or len(game.inputs) != at-1:
                return None
            seen.append(game.clock.now)
            build = frames[len(seen)-1] if len(seen) <= len(frames) else None
            return build and build(game)

        game = SizedTable([CARDS, ('aR', 'tG', '2G')], target=3000, max_inputs=3, fault=fault)
        with patch.object(redeal, 'text_of', new=labels):
            try:
                return game, seen, game.run()
            except RuntimeError as error:
                return game, seen, str(error)

    @staticmethod
    def other(**change):
        def build(game):
            kind = dict(cards=game.cards, raised=game.raised, plays=game.plays, discards=game.discards) | change
            frame = table(**kind)
            frame[675:705, 1101:1141] = 200 if kind['raised'] else 27
            return scene(frame, kind['cards'], score=f'我方{game.score}对方{game.target}')
        return build

    @staticmethod
    def missed(game):
        """第一张牌角看不清，别的都在。"""
        shown = game.hand_scene()
        x = vine_recog.card_center_x(5, 0)
        shown.base[760:1000, x-60:x-20] = 0
        return shown

    def test_one_missed_look_while_hovering_is_confirmed_by_two_new_frames(self):
        for at in (1, 2, 3):        # 选第一张、第二张、出牌
            with self.subTest(at=at):
                game, seen, result = self.hover(self.missed, at=at)
                self.assertIn('确认提示', result)
                self.assertEqual(game.inputs, [pick(5, 2), pick(5, 3), PLAY_KEY])
                self.assertEqual(len(seen), 3)      # 漏读一张，再各看一张新的

    def test_a_real_change_after_a_missed_look_is_not_clicked(self):
        swapped, used = self.other(cards=CARDS[1:]+CARDS[:1]), self.other(plays=3)
        lifted = self.other(raised=(0,))
        for at in (1, 2, 3):
            for frames, looks in (((self.missed, swapped), 2), ((self.missed, lifted), 2), ((self.missed, used), 2),
                                  ((self.missed, None, swapped), 3)):
                with self.subTest(at=at, looks=looks):
                    game, seen, result = self.hover(*frames, at=at)
                    self.assertIn('未提交', result)
                    self.assertEqual((len(game.inputs), len(seen)), (at-1, looks))

    def test_a_hand_that_keeps_flickering_stops_in_time(self):
        game, seen, result = self.hover(*[self.missed, None]*40)
        self.assertIn('等了 1.5 秒仍有牌没停稳', result)
        self.assertFalse(game.inputs)
        self.assertLess(seen[-1]-seen[0], 2)

    def test_last_cards_only_wait_for_result(self):
        for page in ('loss_summary', 'round_win'):
            p = vine.Player()
            for _ in range(2):
                state = read(p, CARDS[2:4], (0, 1), plays=2, discards=3)
            self.assertEqual(state.get('click'), (1117, 692))
            p.after_click(state)
            wait = HandWait(state, p, 3)
            self.assertEqual(activities._vine_step(wait, None, False, False, False), '等待回合结算')
            view = read(p, size='0/8')
            result = wait.step(0, 0, view, p, False, lambda: '等待演出')
            self.assertIn('结算', result.status)
            self.assertNotIn('新手牌', result.status)
            self.assertEqual(p.receipts, 0)
            self.assertTrue(wait.step(90, 90, view, p, True, lambda: '').stop)
            self.assertNotIn('click', read(p, CARDS[:1]))
            self.assertNotIn('click', read(p, CARDS[:1]))
            p.after_click(dict(page=page))
            self.assertEqual(p.receipts, int(page == 'round_win'))
            self.assertIsNone(p._submitted)

    def test_resume_pending_with_five_of_eight(self):
        with TemporaryDirectory() as folder:
            path = Path(folder, 'record.json')
            record = vine_resume.Record(path)
            s = vine_plan.Strategy()
            s.role, s.stock, s.target = 3, (0, 5), 8000
            record.round, record.score, record.plays, record.discards = '8/12', 1100, 2, 0
            record.submitted(s, dict(cards=CARDS+('4G',), action='play', choice=(5,), plays=2, discards=0))
            p = vine.Player(vine_resume.Record(path))
            task = NS(ocr=lambda **kw: [NS(name='知情者0/5')], info_set=lambda *a: None)
            self.assertNotIn('click', read(p, task=task))
            self.assertEqual(read(p, task=task).get('choice'), (2, 3))
            self.assertEqual((p.strategy.role, p.strategy.seen), (3, ['4F']))


class PileTests(unittest.TestCase):
    def test_no_long_search_with_only_one_card_left(self):
        cards = 'AM TR 9S 9F 8M 7R 6F 5S'.split()
        st = dict(plays=3, disc=2, levels={}, knowers=[], pile=1, cur_round='1/12')
        base = strategy.plan(cards, st, 9000)
        stats = dict(searches=0, samples=0, switches=0)
        self.assertEqual(rollout.search(cards, st, 9000, base, [base], stats), base)
        self.assertEqual(stats['samples'], 0)
        with patch.object(rollout, 'plan', return_value=base), patch.object(rollout, 'candidates', side_effect=AssertionError):
            self.assertEqual(planner.choose(cards, st, 9000)[:2], base[:2])
            self.assertEqual(es_play.choose(cards, st, 9000)[:2], base[:2])
        st['knowers'] = [dict(id='named', name='最后一战')]
        self.assertIsNone(rollout.last_stand(cards, st, 9000))

    def test_full_hand_empty_pile_preserves_unused_discards(self):
        for policy in vine_plan.POLICIES:
            p = vine.Player()
            p.strategy.knowers = [dict(id='named', name='穷途之冠')]
            task = NS(config={vine_plan.POLICY_OPTION: policy})
            for _ in range(2):
                state = read(p, MORE[:8], discards=3, task=task)
            self.assertEqual(state['action'], 'play')
            self.assertGreater(state['estimate'], 500)

    def test_dealt_count_includes_duplicate_cards_but_label_has_priority(self):
        s = vine_plan.Strategy()
        s.role, s.policy = 3, vine_plan.CLASSIC_POLICY
        s.seen = ['2M'] * 32
        self.assertEqual(s.decide(MORE[:8], 2, 1, 9000, {})[0], 'play')
        s.pile = 1
        self.assertEqual(s.decide(MORE[:8], 2, 1, 9000, {})[0], 'discard')

    def test_draw_uses_only_one_remaining_card(self):
        hand = 'AM TR 9S 9F 8M 7R 6F 5S'.split()
        st = dict(knowers=[], levels={}, plays=1, disc=1, pile=1)
        seen = set()
        evaluate = advise.evaluate

        def check(combo, *args, **kw):
            seen.add(len(set(combo)-set(hand)))
            return evaluate(combo, *args, **kw)

        with patch.object(advise, 'evaluate', new=check):
            self.assertTrue(strategy.draw(hand, st, 9000, 20))
        self.assertEqual(max(seen), 1)
        st.update(pile=0)
        self.assertFalse(strategy.draw(hand, st, 9000, 20))
