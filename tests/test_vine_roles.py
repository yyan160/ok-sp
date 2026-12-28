from unittest import TestCase
from unittest.mock import patch

import numpy as np

from src.daily_flow.modules import vine, vine_progress, vine_roles


class VineRolesTests(TestCase):
    def setUp(self):
        self.img = np.full((1080, 1920, 3), 220, dtype=np.uint8)
        self.texts = {}
        self.marks = {}

    def read(self, player):
        def hit(key, *args, threshold=.90):
            point, score = self.marks.get(key, (None, 0))
            return point if score >= threshold else None
        with patch.object(vine, '_text', side_effect=lambda f, t, box: self.texts.get(box, '')):
            return player.step(self.img, None, hit)

    def test_carousel_body_is_id_not_fixed_rose_art(self):
        self.marks = {'vine_title': ((158, 63), 1), 'vine_challenge': ((1680, 940), 1)}
        player = vine.Player()
        for i, rule in [(2, '可收买知情者的数量上限+1，每回合出牌次数−1'),
                        (3, '开局时，牌组中没有人物传闻'),
                        (4, '回合结束时，根据剩余出牌与弃\n牌次数，获得对应数量的秘密线索；不再获得额外线索')]:
            self.texts = {vine.CAROUSEL_RULE_BOX:rule, (1627, 976, 1760, 1010):'已通关 0/3'}
            r = self.read(player)
            self.assertEqual(r.get('chapter'), (i,3))
            self.assertEqual(r['label'], '挑战'+vine_roles.ROLES[i][0])
        self.img[916:965,1521:1828] = 48
        self.assertNotIn('click', self.read(player))

    def test_fifth_and_sixth_use_visible_progress_not_the_rose_total(self):
        self.marks = {'vine_title': ((158, 63), 1), 'vine_challenge': ((1680, 940), 1)}
        for n, rule in ((5, '手牌上限+2，可收买知情者的数量上限-1'),
                        (6, '开局时，牌组中有26张月亮牌和26张羽毛牌')):
            self.texts = {vine.CAROUSEL_RULE_BOX: rule, (1627,976,1760,1010): '已通关1/3'}
            result = self.read(vine.Player())
            self.assertEqual(result['chapter'], (n,3))
            self.assertEqual(result['chapter_progress'], (1,3))
            self.texts[(1627,976,1760,1010)] = '知名度8级且通关红蔷薇难度Ⅴ'
            self.assertNotIn('click', self.read(vine.Player()))

    def test_locked_and_conflicting_progress(self):
        fifth = '手牌上限+2，可收买知情者的数量上限-1'
        sixth = '开局时，牌组中有26张月亮牌和26张羽毛牌'
        self.assertIsNone(vine_roles.chapter_from_carousel(fifth, '知名度6级且通关红蔷薇难度V'))
        self.assertIsNone(vine_roles.chapter_from_carousel(sixth, '知名度8级且通关红蔷薇难度V'))
        self.assertIsNone(vine_roles.chapter_from_carousel('每回合出牌次数-1','已通关4/3'))
        self.assertIsNone(vine_roles.chapter_from_carousel('每回合出牌次数-1','已通关0/8'))
        self.assertEqual(vine_roles.chapter_from_carousel(fifth,'已通关0/3'),(5,3))
        self.assertEqual(vine_roles.chapter_from_stage(fifth), (5,3))
        self.assertEqual(vine_roles.chapter_from_stage(fifth, (5,3)),(5,3))

    def test_stage_rechecks_character_and_uses_lower_rule_anchor(self):
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(2,3)))
        self.marks = {'vine_stage_title': ((154, 64), .99), 'vine_stage_rules': ((1506, 270), .94),
                      'vine_stage_begin': ((1667, 988), .95)}
        self.texts = {vine.STAGE_RULE_BOX: '可收买知情者的数量上限+1，每回合出牌次数-1'}
        r = self.read(player)
        self.assertEqual((r['chapter'], r['label']), ((2,3), '开始竞秘'))
        self.texts[vine.STAGE_RULE_BOX] = '开局时，牌组中没有人物传闻'
        self.assertNotIn('click', self.read(player))
        player = vine.Player()
        self.assertEqual(self.read(player)['chapter'], (3,3))

    def test_foreign_rule_text_can_replace_only_weak_start_anchor(self):
        player = vine.Player()
        self.marks = {'vine_stage_title': ((154, 64), .99), 'vine_stage_rules': ((1506, 270), .48),
                      'vine_stage_begin': ((1667, 988), .995)}
        self.texts = {vine.STAGE_RULE_BOX: '开局时，牌组中没有人物传闻',
                      (1464, 255, 1565, 285): '房间效果'}
        self.assertEqual(self.read(player)['label'], '开始竞秘')
        self.texts[(1464, 255, 1565, 285)] = '奖励'
        self.assertNotIn('click', self.read(player))

    def test_foreign_rule_text_can_replace_only_weak_start_anchor(self):
        player = vine.Player()
        self.marks = {'vine_stage_title': ((154, 64), .99), 'vine_stage_rules': ((1506, 270), .48),
                      'vine_stage_begin': ((1667, 988), .995)}
        self.texts = {vine.STAGE_RULE_BOX: '开局时，牌组中没有人物传闻',
                      (1464, 255, 1565, 285): '房间效果'}
        self.assertEqual(self.read(player)['label'], '开始竞秘')
        self.texts[(1464, 255, 1565, 285)] = '奖励'
        self.assertNotIn('click', self.read(player))

    def test_three_stage_chapter_never_reads_or_clicks_a_fourth_row(self):
        from tests.test_vine_progress import VineProgressTests
        frame = VineProgressTests().image(1, locked=(2,))
        self.assertTrue(vine_progress.next_stage_ready(frame,3))
        self.assertFalse(vine_progress.next_stage_ready(frame,8))
        frame = VineProgressTests().image(2, completed=(0,1,2), locked=())
        self.assertFalse(vine_progress.next_stage_ready(frame,3))
        self.assertIsNone(vine_progress.next_stage_selection(frame,3))
