"""Offline cross-kind buff recognition against the synthetic 1080p card layout."""
import unittest
from unittest.mock import patch

from src.daily_flow.modules import hotel_cards, hotel_special
from tests import test_hotel_cards as samples


@unittest.skipIf(samples.np is None, '需要 NumPy')
class HotelBuffVisibilityTests(unittest.TestCase):
    def setUp(self):
        fixture = samples.HotelCardsTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.screen, self.task = fixture.screen, fixture.task
        self.words, self.labels = fixture.words, fixture.labels

    def test_cross_kind_pending_never_confirms_foreign_slot(self):
        for old, new in (('礼宾卡','催化剂'), ('催化剂','礼宾卡')):
            with self.subTest(old=old, new=new):
                self.words.return_value = ('查看'+new,)
                self.labels[hotel_special.ROOM_TITLE] = (new+'选择',)
                self.labels[hotel_special.CHOICE_LABEL] = ('确认',)
                self.assertEqual(hotel_cards.cards_action(self.screen(new), self.task,
                    selected_x=506, pending_kind=old), ('选择'+new, (960, 512)))
                self.labels[hotel_special.CHOICE_LABEL] = ('F确认',)
                self.assertIsNone(hotel_cards.cards_action(self.screen(new, True), self.task,
                    selected_x=960, pending_kind=old))
                self.labels[hotel_special.CHOICE_COST] = ('消耗60',)
                self.assertIsNone(hotel_cards.cards_action(self.screen(new, True), self.task,
                    selected_x=960, pending_kind=new))
                self.labels.clear()

    def test_group_names_require_three_distinct_known_names_of_the_visible_kind(self):
        known = ('云母铀','斜长晶','火欧珀')
        with patch.object(hotel_cards, 'card_names', return_value=known):
            self.assertEqual(hotel_cards.group_names(None, self.task,'催化剂'),known)
            self.assertIsNone(hotel_cards.group_names(None,self.task,'礼宾卡'))
        with patch.object(hotel_cards, 'card_names', return_value=('烧录唱片','手抄本•异常','齿轮啮合')):
            self.assertEqual(hotel_cards.group_names(None,self.task,'礼宾卡'),
                             ('刻录唱片','手抄本·异常','齿轮咬合'))
        with patch.object(hotel_cards, 'card_names', return_value=('刻录唱片','烧录唱片','齿轮咬合')):
            self.assertIsNone(hotel_cards.group_names(None,self.task,'礼宾卡'))
        for bad in (('',known[1],known[2]), (known[0],known[0],known[2]), ('未知字样',known[1],known[2])):
            with patch.object(hotel_cards, 'card_names', return_value=bad):
                self.assertIsNone(hotel_cards.group_names(None,self.task,'催化剂'))
