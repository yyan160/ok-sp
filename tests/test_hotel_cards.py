"""旅馆战后选牌，合成布局和 OCR 替身，不含游戏素材。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.modules import hotel_cards, hotel_refresh, hotel_special

try:
    import numpy as np
except ModuleNotFoundError:
    np = None


@unittest.skipIf(np is None, '需要 NumPy')
class HotelCardsTests(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(ocr=Mock())
        self.words = self.enterContext(patch.object(hotel_cards, '_read'))
        self.enterContext(patch.object(hotel_refresh, '_read', self.words))
        self.labels = {}
        self.enterContext(patch.object(hotel_special, '_read',
                                       side_effect=lambda _f, _t, *r: self.labels.get(r, ())))

    def screen(self, kind, selected=False):
        frame = np.full((1080, 1920, 3), 30, dtype=np.uint8)
        for x in (506, 962, 1416):
            frame[780:797, x-5:x+5] = 192
            height = 60 if kind == '礼宾卡' else 9
            frame[501:501+height, x-105:x+105] = 209
        if selected:
            for x in (796, 1126):
                frame[270:403, x:x+4] = 233
            frame[958:1016, 1560:1870] = (186, 218, 238)
            frame[976:1000, 1679:1699] = 28
        return frame

    def action(self, frame, kind='催化剂', button='确认', *, title=None):
        self.words.return_value = ('查看' + kind,)
        self.labels[hotel_special.ROOM_TITLE] = (title or kind + '选择',)
        self.labels[hotel_special.CHOICE_LABEL] = (button,)
        return hotel_cards.cards_action(frame, self.task)

    def test_split_titles_require_exact_combined_text_and_locked_slot(self):
        for kind in ('礼宾卡', '催化剂'):
            self.words.return_value = ('查看', kind)
            self.labels[hotel_special.ROOM_TITLE] = (kind, '选择')
            self.labels[hotel_special.CHOICE_LABEL] = ('F', '确认')
            frame = self.screen(kind, True)
            self.assertEqual(hotel_cards.cards_action(frame, self.task, selected_x=960),
                             ('确认' + kind, hotel_special.CHOICE_CONFIRM))
            self.assertIsNone(hotel_cards.cards_action(frame, self.task, selected_x=506))
            self.words.return_value = ('查看', kind, '60')
            self.assertIsNone(hotel_cards.cards_action(frame, self.task, selected_x=960))

    def test_each_card_page_requires_its_own_confirmation(self):
        for kind in ('催化剂', '礼宾卡'):
            with self.subTest(kind=kind):
                self.assertEqual(self.action(self.screen(kind), kind),
                                 ('选择' + kind, (960, 512)))
                self.assertEqual(self.action(self.screen(kind, True), kind, 'F确认'),
                                 ('确认' + kind, (1610, 1008)))

    def test_normal_title_keeps_the_paper_limit(self):
        frame = self.screen('礼宾卡')
        for white in ((231, 250, 255), (225, 244, 248), (235, 245, 246), (244, 253, 254)):
            with self.subTest(white=white):
                frame[55:75, 130:143] = white
                np.testing.assert_array_equal(hotel_special.choice_scale(frame), (1, 1, 1))
                frame[501:576, 857:1067] = 164
                self.assertIsNone(self.action(frame, '礼宾卡'))
                frame[501:576, 857:1067] = 165
                self.assertIsNone(self.action(frame, '礼宾卡'))
                frame[501:576, 857:1067] = 166
                self.assertEqual(self.action(frame, '礼宾卡'), ('选择礼宾卡', (960, 512)))

    def test_dimming_red_keeps_the_blue_limit_on_paper(self):
        frame = self.screen('礼宾卡')
        frame[55:75, 130:143] = (231, 250, 255)
        frame[501:576, 857:1067] = (150, 200, 200)
        frame[:, :, 2] = frame[:, :, 2] * .85
        self.assertIsNone(self.action(frame, '礼宾卡'))
        frame[501:576, 857:1067] = (165, 200, 150)
        self.assertIsNone(self.action(frame, '礼宾卡'))
        frame[501:576, 857:1067] = (166, 200, 150)
        self.assertEqual(self.action(frame, '礼宾卡'), ('选择礼宾卡', (960, 512)))

    def test_separate_coloured_patches_are_not_white_title_text(self):
        frame = self.screen('礼宾卡')
        frame[55:75, 130:143] = (185, 0, 0)
        frame[55:75, 150:163] = (0, 200, 204)
        frame[501:576, 857:1067] = 150
        self.assertIsNone(self.action(frame, '礼宾卡'))

    def test_dimming_red_cannot_make_a_faint_key_pass(self):
        frame = self.screen('催化剂')
        frame[55:75, 130:143] = (231, 250, 216)
        frame[780:797, 501:511] = (110, 192, 163)
        self.words.return_value = ('催化剂选择',)
        self.assertIsNone(hotel_cards.picking(frame, self.task))
        self.assertIsNone(self.action(frame))

    def test_dimming_red_keeps_white_and_blue_edge_limits(self):
        frame = self.screen('礼宾卡', True)
        frame[55:75, 130:143] = (231, 250, 216)
        frame[270:403, 796:800] = (200, 230, 200)
        self.assertIsNone(self.action(frame, '礼宾卡', 'F确认'))
        frame[270:403, 796:800] = (170, 230, 140)
        self.assertIsNone(hotel_cards.cards_action(frame, self.task, selected_x=960))
        frame[270:403, 796:800] = (181, 230, 140)
        self.assertEqual(hotel_cards.cards_action(frame, self.task, selected_x=960),
                         ('确认礼宾卡', hotel_special.CHOICE_CONFIRM))

    def test_dim_title_uses_each_channels_own_white(self):
        frame = self.screen('礼宾卡')
        frame[55:75, 130:143] = (185, 200, 204)
        np.testing.assert_allclose(hotel_special.choice_scale(frame), (185/231, .8, .8))

    def test_dim_cards_use_title_brightness_but_still_need_all_three_keys_and_descriptions(self):
        for kind in ('礼宾卡', '催化剂'):
            with self.subTest(kind):
                frame = self.screen(kind)
                frame[55:75, 130:143] = 245
                frame[frame == 192] = 166
                frame = (frame * .7).astype(np.uint8)
                self.assertEqual(self.action(frame, kind), ('选择' + kind, (960, 512)))
                self.words.return_value = (kind + '选择',)
                self.assertEqual(hotel_cards.picking(frame, self.task), kind)
                frame[774:804, 482:530] = 22
                self.assertIsNone(hotel_cards.picking(frame, self.task))
                self.assertIsNone(self.action(frame, kind))
                frame[780:797, 501:511] = 116
                frame[501:576, 857:1067] = 90
                self.assertIsNone(self.action(frame, kind))

    def test_usable_keys_keep_their_glow_when_paper_is_dim(self):
        frame = self.screen('礼宾卡')
        frame[55:75, 130:143] = 245
        frame = (frame * .75).astype(np.uint8)
        frame[774:780, 938:986] = 115
        self.assertEqual(self.action(frame, '礼宾卡'), ('选择礼宾卡', (960, 512)))
        self.words.return_value = ('礼宾卡选择',)
        self.assertEqual(hotel_cards.picking(frame, self.task), '礼宾卡')
        frame[55:75, 130:143] = 255  # 只有纸面暗时不能补亮
        self.assertIsNone(self.action(frame, '礼宾卡'))

    def test_dim_selected_edges_still_have_to_agree(self):
        for kind in ('礼宾卡', '催化剂'):
            frame = self.screen(kind, True)
            frame[55:75, 130:143] = 245
            frame[:910] = (frame[:910] * .7).astype(np.uint8)
            self.assertEqual(self.action(frame, kind, 'F确认'), ('确认' + kind, (1610, 1008)))
            frame[270:403, 335:340] = 163
            self.assertIsNone(self.action(frame, kind, 'F确认'))

    def test_cursor_after_confirmation_leaves_next_gray_button_readable(self):
        frame = self.screen('催化剂', True)
        _, (x, y) = self.action(frame, '催化剂', 'F确认')
        frame[y-4:y+5, x-4:x+5] = 40
        self.assertIsNone(self.action(frame, '催化剂', 'F确认'))
        next_page = self.screen('礼宾卡')
        next_page[y-2:y+28, x-2:x+27] = 230
        self.assertEqual(self.action(next_page, '礼宾卡'), ('选择礼宾卡', (960, 512)))

    def test_courtesy_sparkle_and_backlit_keycap(self):
        frame = self.screen('礼宾卡')
        frame[270:351,350] = 245
        frame[270:318,666] = 245
        self.assertEqual(self.action(frame,'礼宾卡'),('选择礼宾卡',(960,512)))
        frame = self.screen('礼宾卡', True)
        frame[774:804,938:986] = 98
        frame[780:798,950:974] = 30
        frame[780:797,957:967] = 225
        self.assertEqual(self.action(frame,'礼宾卡','F确认'),('确认礼宾卡',hotel_special.CHOICE_CONFIRM))
        frame[780:798,950:974] = 98
        self.assertIsNone(self.action(frame,'礼宾卡','F确认'))

    def test_gold_courtesy_hover_is_not_another_selection(self):
        for selected in (False, True):
            frame = self.screen('礼宾卡', selected)
            # 金边像素很多，近白色花纹只覆盖部分行；不按卡名或稀有度选择。
            for x in (350, 665, 1250, 1580):
                frame[270:403, x:x+5] = (190, 228, 250)
                frame[295:335, x:x+5] = 235
            self.assertEqual(self.action(frame, '礼宾卡', 'F确认' if selected else '确认'),
                             ('确认礼宾卡', (1610, 1008)) if selected else ('选择礼宾卡', (960, 512)))
            # 别的牌也亮成白边：选过以后看不清是哪张；按钮还是灰的就是没选过，照样选。
            frame[270:403, 350:355] = 235
            self.assertEqual(self.action(frame, '礼宾卡', 'F确认' if selected else '确认'),
                             None if selected else ('选择礼宾卡', (960, 512)))

    def test_covered_label_wrong_page_or_cost_blocks_both_kinds(self):
        for kind in ('礼宾卡', '催化剂'):
            frame = self.screen(kind, True)
            for text in ('F', '确认', 'F确认60', 'F购买'):
                self.assertIsNone(self.action(frame, kind, text))
            self.assertIsNone(self.action(frame, kind, 'F确认', title='纪念品选择'))
            for area, label in ((hotel_special.MODAL_TITLE, '住宿激励'),
                                (hotel_special.MODAL_TITLE, '客房寻珍'),
                                (hotel_special.CHOICE_COST, '消耗60')):
                with patch.dict(self.labels, {area: (label,)}):
                    self.assertIsNone(self.action(frame, kind, 'F确认'))
                    self.assertIsNone(self.action(self.screen(kind), kind))
            frame[915:930, 1660:1675] = 222
            self.assertIsNone(self.action(frame, kind, 'F确认'))

    def test_card_picture_read_as_a_letter_is_not_a_dialog(self):
        """弹窗标题的位置正好是第一张牌的图案，「火欧珀」会被认成 A。"""
        for text in ('A', '△', '企'):
            for kind in ('礼宾卡', '催化剂'):
                with self.subTest(text=text, kind=kind), patch.dict(self.labels, {hotel_special.MODAL_TITLE: (text,)}):
                    self.assertTrue(self.action(self.screen(kind), kind))
                    self.assertTrue(self.action(self.screen(kind, True), kind, 'F确认'))

    def test_missing_cards_and_single_card_animation_are_not_actionable(self):
        frame = self.screen('礼宾卡', True)
        frame[:, :695] = 0
        frame[:, 1220:1520] = 0
        self.assertIsNone(self.action(frame, '礼宾卡'))
        self.words.assert_not_called()
        frame = self.screen('催化剂')
        frame[501:576, 810:1110] = 0
        self.assertIsNone(self.action(frame))

    def test_mismatch_obscured_text_and_other_buttons_are_rejected(self):
        for selected in (True, False):
            frame = self.screen('催化剂', selected)
            self.assertIsNone(self.action(frame, '礼宾卡'))
            self.assertIsNone(self.action(frame, '纪念品'))
            for text in ('', 'F', '刷新', '购买', '确认50'):
                self.assertIsNone(self.action(frame, button=text))

    def test_gold_button_alone_or_conflicting_selection_cannot_confirm(self):
        for region in ((270, 403, 784, 812), (270, 403, 1111, 1139),
                       (972, 1005, 1608, 1668), (976, 1000, 1677, 1703),
                       (979, 995, 1766, 1774)):
            frame = self.screen('催化剂', True)
            y, b, x, r = region
            frame[y:b, x:r] = 0
            self.assertIsNone(self.action(frame, button='F确认'))
        frame = self.screen('礼宾卡', True)
        frame[270:403, 345:351] = 235
        self.assertIsNone(self.action(frame, '礼宾卡', 'F确认'))

    def test_blank_wrong_size_and_missing_reader(self):
        frame = self.screen('催化剂')
        for bad in (None, frame[:, :1680], frame[:, :, 0], np.zeros_like(frame)):
            self.assertIsNone(self.action(bad))
        self.assertIsNone(hotel_cards.cards_action(frame, None))
        self.words.assert_not_called()

    def test_policy_and_team_priority_require_all_three_names(self):
        from src.daily_flow.modules import hotel_policy as policy
        self.assertEqual([len(policy.KNOWN[k]) for k in ('礼宾卡', '催化剂')], [140, 102])
        self.assertEqual(policy.OPTIONS, ('伤害', '平衡', '保守'))
        self.assertEqual(policy.normalize_mode('输出优先'), '伤害')
        self.assertEqual(policy.normalize_mode('生存优先'), '保守')
        self.assertEqual(policy.normalize_mode('固定中间'), '平衡')
        for kind, names in [('礼宾卡', ('药用铃兰', '午后秘话', '甲胄洞穿')),
                            ('催化剂', ('火欧珀', '千层山', '猛火油'))]:
            for mode in policy.OPTIONS:
                self.assertEqual(policy.candidates(kind, names, mode), (1, 0, 2))
            self.assertEqual(policy.choose(kind, names, '伤害', priority=[names[2]]), 2)
            for bad in (None, names[:2], (names[0], names[0], names[2]), (*names[:2], '未识别')):
                self.assertEqual(policy.choose(kind, bad, '伤害'), 1)

    def test_track_and_explicit_priority(self):
        from src.daily_flow.modules import hotel_policy as policy
        names = ('火欧珀', '发烟硫', '千层山')
        self.assertEqual(policy.candidates('催化剂', names, '伤害', track='破韧'), (1, 0, 2))
        self.task.config = {policy.WISHLIST: '不存在，千层山、甲胄洞穿, 发烟硫'}
        priority = policy.priorities(self.task, '催化剂')
        self.assertEqual(priority, ['千层山', '发烟硫'])
        self.assertEqual(policy.choose('催化剂', names, '保守', priority=priority), 2)
        self.assertEqual(policy.choose('催化剂', names, '伤害', priority=priority), 2)

    def test_missing_middle_dot_does_not_override_explicit_priority(self):
        policy = hotel_cards.hotel_policy
        self.task.config = {policy.WISHLIST: '手抄本·直击'}
        names = ('手抄本直击', '午后秘话', '药用铃兰')
        with patch.object(hotel_cards, 'card_names', return_value=names):
            self.assertEqual(self.action(self.screen('礼宾卡'), '礼宾卡'), ('选择礼宾卡', (506, 512)))
            self.assertEqual(self.task._hotel_last_choice, ('礼宾卡', 506, '手抄本·直击'))
        # 旧显示名只映射到同一张牌；新旧同帧被读到时不可当成两个明确候选。
        self.task.config = {policy.WISHLIST: '烧录唱片'}
        self.assertEqual(policy.priorities(self.task, '礼宾卡'), ['刻录唱片'])
        self.assertEqual(policy.candidates('礼宾卡', ('午后秘话', '烧录唱片', '刻录唱片'),
                                           '伤害', priority=['午后秘话']), (1,))

    def test_side_selection_locks_both_edges_and_rejects_conflicts(self):
        for kind, names, expected, edges in (
                ('礼宾卡', ('甲胄洞穿', '午后秘话', '玻璃人偶'), 506, (350, 665)),
                ('催化剂', ('猛火油', '千层山', '火欧珀'), 1416, (1250, 1580))):
            self.task.config = {
                hotel_cards.CFG_SMART_CARDS: True,
                hotel_cards.hotel_policy.MODE: '保守' if kind == '催化剂' else '伤害',
            }
            self.words.side_effect = lambda f, t, x, *args: (
                ('查看' + kind,) if x == 1345 else (names[hotel_cards.CENTERS.index(x+126)],))
            self.assertEqual(self.action(self.screen(kind), kind), ('选择' + kind, (expected, 512)))
            frame = self.screen(kind, True)
            self.assertIsNone(self.action(frame, kind, 'F确认'))
            frame[270:403, 784:1139] = 30
            for x in edges:
                frame[270:403, x:x+4] = 233
            self.words.side_effect = None
            self.assertEqual(hotel_cards.cards_action(frame, self.task, selected_x=expected),
                             ('确认' + kind, hotel_special.CHOICE_CONFIRM))
            self.assertIsNone(hotel_cards.cards_action(frame, self.task, selected_x=960))
            frame[270:403, 796:800] = 233
            self.assertIsNone(hotel_cards.cards_action(frame, self.task, selected_x=expected))

    def test_catalyst_title_band_and_strategy_precedence(self):
        policy = hotel_cards.hotel_policy
        self.task._hotel_team = object()
        self.task.config = {hotel_cards.CFG_SMART_CARDS: True, policy.MODE: '伤害', policy.TRACK: '破韧'}
        frame = self.screen('催化剂')

        def read(f, t, x, y, r, b):
            if x == 1345:
                return ('查看催化剂',)
            self.assertTrue(403 < y < 446 and 475 < b <= 501)
            return (('火欧珀', '发烟硫', '泪坦桑')[hotel_cards.NAME_X.index(x+126)],)

        self.words.side_effect = read
        with patch.object(hotel_cards, 'choose_card_index') as scorer:
            scorer.return_value = SimpleNamespace(index=2, used_strategy=True, reason='test')
            self.assertEqual(self.action(frame)[1][0], 1416)
            scorer.assert_called_once()
            scorer.reset_mock()
            self.task.config[policy.WISHLIST] = '火欧珀'
            self.assertEqual(self.action(frame)[1][0], 506)
            scorer.assert_not_called()

    def test_incomplete_duplicate_or_unknown_titles_never_enable_side_scoring(self):
        self.task.config = {hotel_cards.CFG_SMART_CARDS: True, hotel_cards.hotel_policy.WISHLIST: '以身化盾'}
        with patch.object(hotel_cards, 'choose_card_index') as scorer:
            for middle in ('', '以身化盾', '未识别'):
                with patch.object(hotel_cards, 'card_names', return_value=('以身化盾', middle, '药用铃兰')):
                    self.assertEqual(self.action(self.screen('礼宾卡'), '礼宾卡')[1][0], 960)
            scorer.assert_not_called()

    def test_smart_ranks_with_full_candidates_and_respects_wishlist(self):
        policy = hotel_cards.hotel_policy
        self.task.config = {hotel_cards.CFG_SMART_CARDS: True, policy.MODE: '伤害'}
        self.task._hotel_team = SimpleNamespace(
            active='cinderella', members=('cinderella', 'tinsley', 'cynthia-ii', 'firtho'), complete=True)
        names = ('云母铀', '南红石', '发烟硫')
        self.assertEqual(policy.candidates('催化剂', names, '伤害'), (1, 0, 2))
        team = self.task._hotel_team
        self.assertEqual(hotel_cards.choose_card_index('催化剂', names, team).matched_name, '发烟硫')
        with patch.object(hotel_cards, 'card_names', return_value=names):
            self.assertEqual(self.action(self.screen('催化剂')), ('选择催化剂', (1416, 512)))
            self.assertEqual(self.task._hotel_last_choice, ('催化剂', 1416, '发烟硫'))
            # 三档伤害比较全部三张，手动偏好协战后南红石分更高，应选择南红石。
            self.task._hotel_preferred_tags = ('协战',)
            choice = hotel_cards.choose_card_index('催化剂', names, team, preferred_tags=self.task._hotel_preferred_tags)
            self.assertEqual(choice.matched_name, '南红石')
            self.assertEqual(self.action(self.screen('催化剂')), ('选择催化剂', (960, 512)))
            self.task.config[policy.WISHLIST] = '云母铀'
            self.assertEqual(self.action(self.screen('催化剂')), ('选择催化剂', (506, 512)))
            self.assertEqual(self.task._hotel_last_choice, ('催化剂', 506, '云母铀'))

    def test_team_scoring_respects_config_and_eligible_slots(self):
        self.task._hotel_team = object()
        self.task.config = {hotel_cards.CFG_SMART_CARDS: False}
        frame = self.screen('礼宾卡')
        with patch.object(hotel_cards, 'card_names', return_value=('以身化盾', '甲胄洞穿', '药用铃兰')),                 patch.object(hotel_cards, 'choose_card_index') as scorer:
            self.assertEqual(self.action(frame, '礼宾卡')[1][0], 960)
            scorer.assert_not_called()
            self.task.config[hotel_cards.CFG_SMART_CARDS] = True
            scorer.return_value = SimpleNamespace(index=2, used_strategy=True, reason='test')
            self.assertEqual(self.action(frame, '礼宾卡')[1][0], 1416)
            scorer.return_value.index = 1
            self.assertEqual(self.action(frame, '礼宾卡')[1][0], 960)

    def test_refresh_hook_is_safe_by_default_and_triggers_when_implemented(self):
        self.task.config = {hotel_cards.CFG_SMART_CARDS: True, hotel_cards.CFG_AUTO_REFRESH: True,
                            hotel_cards.hotel_policy.MODE: '伤害', hotel_cards.hotel_policy.TRACK: '普攻'}
        frame = self.screen('催化剂')
        # 空白/置灰按钮必须返回 None，不误点
        self.assertIsNone(hotel_refresh.refresh_button(frame, self.task, '催化剂'))
        # 解析器核对实测文案与异常输入（漏读价格绝不当 0）
        self.assertEqual(hotel_refresh.parse_refresh_info('20|剩余次数：3/3'), (20, 3, 3))
        self.assertIsNone(hotel_refresh.parse_refresh_info('剩余次数: 1/1'))
        self.assertEqual(hotel_refresh.parse_refresh_info('20|剩余次数：0/3'), (20, 0, 3))
        self.assertIsNone(hotel_refresh.parse_refresh_info('看不清'))
        # 亮起金边 + OCR 返回按钮/费用/余额 -> 精确返回 ((1382, 993), 3, 20)
        x0, y0, x1, y1 = hotel_refresh.REFRESH_BORDER_BOX
        frame[y0:y0+2, x0+10:x1-10] = (140, 205, 225)
        mock_map = {
            hotel_refresh.REFRESH_BTN_BOX: ('R刷新',),
            hotel_refresh.REFRESH_INFO_BOX: ('20|剩余次数：3/3',),
            hotel_refresh.TICKET_BALANCE_BOX: ('200',),
        }
        self.words.side_effect = lambda _f, _t, *box: mock_map.get(box, ())
        self.assertEqual(hotel_refresh.refresh_button(frame, self.task, '催化剂'),
                         (hotel_refresh.REFRESH_POINT, 3, 20))
        # 价格漏读 / 余额漏读 / 余额不足 -> 全部 fail-closed 返回 None
        mock_map[hotel_refresh.REFRESH_INFO_BOX] = ('剩余次数：3/3',)
        self.assertIsNone(hotel_refresh.refresh_button(frame, self.task, '催化剂'))
        mock_map[hotel_refresh.REFRESH_INFO_BOX] = ('20|剩余次数：3/3',)
        mock_map[hotel_refresh.TICKET_BALANCE_BOX] = ()
        self.assertIsNone(hotel_refresh.refresh_button(frame, self.task, '催化剂'))
        mock_map[hotel_refresh.TICKET_BALANCE_BOX] = ('10',)
        self.assertIsNone(hotel_refresh.refresh_button(frame, self.task, '催化剂'))
        mock_map[hotel_refresh.TICKET_BALANCE_BOX] = ('200',)
        # cards_action 在低分/不匹配偏向时触发刷新；关闭开关或本页已锁定不再刷新后回退选卡
        self.words.side_effect = None
        with patch.object(hotel_cards, 'card_names', return_value=('斜长晶', '寒水方', '振钴华')), \
                patch.object(hotel_refresh, 'refresh_button', return_value=((1382, 993), 3, 20)), \
                patch.object(hotel_refresh, 'ticket_balance', return_value=200):
            self.assertEqual(self.action(frame), ('刷新催化剂', (1382, 993)))
            self.task._hotel_refresh_page_blocked = True
            self.assertEqual(self.action(frame)[0], '选择催化剂')
            self.task._hotel_refresh_page_blocked = False
            self.task.config[hotel_cards.CFG_AUTO_REFRESH] = False
            self.assertEqual(self.action(frame)[0], '选择催化剂')
