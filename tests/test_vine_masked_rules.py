"""灰纹牌占位的决策测试，不根据未知牌面补造点数或花色。"""
import unittest

from src.daily_flow.modules.vine_rules import MASKED, choose, score


class MaskedRulesTests(unittest.TestCase):
    def test_observed_hand_keeps_four_blue_cards(self):
        cards = ('aB','tB','9Y','8B','6B',MASKED,'4R','4G')
        action, selected, _, _ = choose(cards, 2, 4, 1650)
        self.assertEqual(action, 'discard')
        self.assertEqual(selected, (2,6,7))
        self.assertNotIn(5, selected)

    def test_masked_slots_never_enter_play_or_discard_and_original_indices_survive(self):
        cases = (
            (MASKED,'aR','kR','qR',MASKED,'jR','tR',MASKED),
            ('aR',MASKED,'kR',MASKED,'qR','jR','tR',MASKED,'2G'),
        )
        for cards in cases:
            for discards in (0,2):
                for needed in (20,5000):
                    with self.subTest(cards=cards, discards=discards, needed=needed):
                        action, selected, kind, value = choose(cards, discards, 1, needed)
                        self.assertTrue(0 < len(selected) <= 5)
                        self.assertTrue(all(cards[i] != MASKED for i in selected))
                        self.assertEqual(len(selected), len(set(selected)))
                        if action == 'play':
                            self.assertEqual((kind,value), score([cards[i] for i in selected])[:2])
        action, selected, kind, _ = choose(cases[0],0,1)
        self.assertEqual((action,selected,kind), ('play',(1,2,3,5,6),'族中秘闻'))

    def test_five_visible_cards_fall_back_to_play_if_no_card_can_be_discarded(self):
        from unittest.mock import patch
        cards = (MASKED,'aR','kG','qB',MASKED,'jY','tR',MASKED)
        with patch('src.daily_flow.modules.vine_rules._draw_keep', return_value=tuple(range(5))):
            action, selected, kind, _ = choose(cards,2,1,5000)
        self.assertEqual(action,'play')
        self.assertEqual(selected,(1,2,3,5,6))
        self.assertEqual(kind,'连环')

    def test_insufficient_visible_or_unknown_cards_still_rejected(self):
        base = ['aR','kR','qR','jR','tR','9G','8Y','7B']
        for cards in (
                base[:7], base+['6B','5Y','4B','3Y'], [MASKED]*4+base[:4],
                base[:5]+['?',MASKED,MASKED], base[:5]+[None,MASKED,MASKED],
                base[:5]+['?R',MASKED,MASKED]):
            with self.subTest(cards=cards), self.assertRaises(ValueError):
                choose(cards,2,4)
        with self.assertRaises(ValueError):
            score(['aR',MASKED])

    def test_visible_upgrade_scores_are_preserved(self):
        cards = ('aR','kR',MASKED,'qR','jR',MASKED,'tR',MASKED)
        action, selected, kind, value = choose(cards,0,1,levels={'族中秘闻':(140,15)})
        self.assertEqual((action,selected,kind,value),
                         ('play',(0,1,3,4,6),'族中秘闻',2865))
