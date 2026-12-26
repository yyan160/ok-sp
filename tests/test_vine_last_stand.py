"""红藤末手加倍时，先用余牌拿分和补牌。"""
import unittest
from copy import deepcopy

from src.daily_flow.modules.vine_plan import CLASSIC_POLICY, ES_POLICY, Strategy
from src.daily_flow.vine_engine import rollout, strategy


def player(*knowers):
    s = Strategy()
    s.policy = CLASSIC_POLICY
    s.knowers = [dict(id='named', name=n) for n in ('最后一战', *knowers)]
    return s


class LastStandTests(unittest.TestCase):
    def test_pair_then_flush_wins_without_drawing(self):
        hand = 'aG kG qG 8G 7G 5R 5B 2R'.split()
        for policy in (CLASSIC_POLICY, ES_POLICY):
            s = player()
            s.policy = policy
            with self.subTest(policy=policy):
                self.assertEqual(s.decide(hand, 3, 2, 1780, {}), ('play', (5, 6), '成对', 80))
                self.assertEqual(s.decide(hand, 3, 1, 1700, {}), ('play', (0, 1, 2, 3, 4), '同族', 1728))

    def test_keep_four_feathers_and_score_the_redraw(self):
        s = player('节俭', '长风之冠')
        hand = 'kR kB qG jG 9G 7G 6Y 5Y'.split()
        before = deepcopy(s.knowers)
        for _ in range(2):
            self.assertEqual(s.decide(hand, 3, 4, 5200, {}), ('play', (0, 1, 6, 7), '成对', 250))
        self.assertEqual(s.knowers, before)
        self.assertEqual(s.seen, [])
        self.assertEqual(s.decision_trace['scoring_cards'], ['KR', 'KS'])

    def test_masked_hand_counts_growth_only_after_receipt(self):
        s = player('双射之冠')
        s.policy = ES_POLICY
        hand = 'aG kG qG ?? 8G 7G 5R 5B'.split()
        self.assertEqual(s.decide(hand, 3, 2, 2800, {}), ('play', (6, 7), '成对', 400))
        self.assertNotIn('red', s.knowers[1])
        s.receipt(dict(cards=hand, action='play', choice=(6, 7), plays=2, discards=3), {})
        self.assertEqual(s.knowers[1]['red'], 8)
        new = 'aG kG qG ?? 8G 7G 4Y 2R'.split()
        self.assertEqual(s.decide(new, 3, 1, 2400, {}), ('play', (0, 1, 2, 4, 5), '同族', 2496))

    def test_save_full_house_or_four_of_a_kind_for_last_play(self):
        for hand, keep in (('aB kR qY qR qB 9G 7R 7G', (2, 3, 4, 6, 7)),
                           ('aB kR qY qR qB qG 7R 7G', (2, 3, 4, 5))):
            with self.subTest(hand=hand):
                action, slots, _, _ = player().decide(hand.split(), 1, 3, 1800, {})
                self.assertEqual(action, 'play')
                self.assertTrue(set(keep).isdisjoint(slots))

    def test_spent_suit_changes_which_cards_are_saved(self):
        s = player('血亲之冠')
        hand = 'aY tY 9G 8Y 8R 8B 6Y 2B'.split()
        self.assertEqual(s.decide(hand, 2, 3, 4000, {})[:2], ('play', (2, 4, 5, 7)))
        s.seen = [r+'M' for r in 'KQJ975432']
        self.assertEqual(s.decide(hand, 2, 3, 4000, {})[:2], ('play', (0, 1, 2, 6, 7)))


class RedrawTests(unittest.TestCase):
    def test_equal_scores_save_only_a_live_flush(self):
        cards = 'AM QF JF 9M 9R 8F 5F 3M'.split()
        st = dict(plays=3, disc=0, levels={}, knowers=[])
        self.assertEqual(strategy.plan(cards, st, 1400)[:2], ('play', [1, 4, 5, 8]))
        st['seen'] = [r+'F' for r in 'AKT976432']
        self.assertEqual(strategy.plan(cards, st, 1400)[:2], ('play', [1, 2, 3, 4, 5]))

    def test_draws_follow_rank_then_suit_order_before_scoring(self):
        cards = 'AS QS 7F 6M 6F 4S 3R 2F'.split()
        self.assertEqual(sorted(reversed(cards), key=rollout.order), cards)
        # 新抽的 K、Q 会排到数字牌前。加冕不能把后面偶数牌才加的可信度翻倍。
        st = dict(plays=1, disc=1, levels={}, knowers=[
            dict(id='named', name=k) for k in ('长风之冠', '加冕', '偶合之冠')])
        drop = strategy.draw(cards, st, 1400, 0)
        self.assertEqual(sorted(drop), [3, 4, 5, 7, 8])
