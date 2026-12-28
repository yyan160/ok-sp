"""红藤局内策略回归，不读牌局外信息，不产生输入。"""
import unittest

from src.daily_flow.modules.vine_rules import choose, score


class VineStrategyTests(unittest.TestCase):
    def test_low_ace_draw_and_open_ends(self):
        for hand, drop in (('aY kR 9B 8G 7Y 4G 3B 2R', (1, 2, 3, 4)),
                           ('qY jR 9B 8G 5Y 4G 3B 2R', (0, 1, 2, 3))):
            with self.subTest(hand=hand):
                self.assertEqual(choose(hand.split(), 1, 1, 225)[:2], ('discard', drop))

    def test_keep_triple_when_each_remaining_play_needs_more(self):
        hand = 'aR aY aG jR 9Y 7Y 4B 2G'.split()
        self.assertEqual(choose(hand, 3, 4, 1500), ('discard', (3, 4, 5, 6, 7), '三方', 219))
        action, used, kind, points = choose(hand, 3, 4, 650)
        self.assertEqual((action, kind, points), ('play', '三方', 219))
        self.assertEqual(score([hand[i] for i in used])[:2], (kind, points))
        self.assertEqual(choose(hand, 3, 1, 218)[:2], ('play', (0, 1, 2)))

    def test_last_play_can_seek_a_flush_instead_of_a_short_straight(self):
        hand = '2Y 3Y 4Y 5R 6Y qG 9B kR'.split()
        for needed in (240, 256):
            self.assertEqual(choose(hand, 1, 1, needed), ('discard', (3, 5, 6, 7), '连环', 240))
        self.assertEqual(choose(hand, 0, 1, 256), ('play', (0, 1, 2, 3, 4), '连环', 240))

    def test_no_discards_cannot_rescue_the_observed_last_hand(self):
        hand = 'aB qR qB 8Y 8B 6Y 5Y 2Y'.split()
        self.assertEqual(choose(hand, 0, 1, 1500-1244), ('play', (1, 2, 3, 4), '双发', 152))

    def test_confirmed_levels_do_not_affect_the_next_game(self):
        hand = 'aG kB tG 9G 7B 6B 5B 2B'.split()
        upgrade = {'同族': (65, 9)}
        self.assertEqual(choose(hand, 2, 1, 700, levels=upgrade),
                         ('play', (1, 4, 5, 6, 7), '同族', 855))
        self.assertEqual(score('kB 7B 6B 5B 2B'.split(), levels=upgrade)[1], 855)
        self.assertEqual(score('kB 7B 6B 5B 2B'.split())[1], 480)
        self.assertEqual(choose(hand, 2, 1, 700)[0], 'discard')
        self.assertEqual(score('aR aY aG aB'.split(), {'四家族': (120, 12)})[1], 1968)
        self.assertEqual(score('aR kR qR jR tR'.split(), {'族中秘闻': (140, 15)})[1], 2865)
