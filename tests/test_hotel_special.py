"""旅馆需人工交接的页面；只替换 OCR，不发送键鼠。"""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import numpy as np

from src.daily_flow.modules import hotel_special as special


class HotelSpecialTests(TestCase):
    def setUp(self):
        self.frame = SimpleNamespace(shape=(1080, 1920, 3))
        self.task = SimpleNamespace(ocr=lambda: self.fail('预期通过替身读取'))

    def detect(self, crops):
        with patch.object(special, '_read', side_effect=lambda _f, _t, *r: crops.get(r, ())):
            return special.stop_reason(self.frame, self.task)

    def test_known_pages_only_return_stop_reasons(self):
        for region, word, expected in (
            (special.MODAL_TITLE, '住宿激励', '未领取或放弃'),
            (special.MODAL_TITLE, '客房寻珍', '未提交'),
            (special.BATTLE_TITLE, '战斗失败', '未终止结算或重新挑战'),
            (special.SUMMARY_TITLE, '住宿中止', '不视为通关'),
            (special.ROOM_TITLE, '纪念品选择', '未选择或确认'),
        ):
            with self.subTest(word=word):
                self.assertIn(expected, self.detect({region: (word,)}))
                self.assertIn(expected, self.detect({region: (word[:2], word[2:])}))

    def test_shop_requires_title_and_purchase_in_independent_regions(self):
        crops = {special.ROOM_TITLE: ('商店',)}
        self.assertIsNone(self.detect(crops))
        crops[(1580, 965, 1743, 1015)] = ('购买',)
        self.assertIn('未购买', self.detect(crops))

    def test_shop_exit_excludes_dialog_and_ambiguous_price(self):
        crops = {special.ROOM_TITLE: ('补给商店',), special.SHOP_BUY: ('F','购买')}
        self.assertEqual(self.detect(crops), special.SHOP_PAGE)
        self.assertNotEqual(self.detect({**crops, special.MODAL_TITLE:('购买确认',)}), special.SHOP_PAGE)
        self.assertNotEqual(self.detect({**crops, special.SHOP_BUY:('购买','400')}), special.SHOP_PAGE)
        self.assertIn('60/120',self.detect({**crops, special.MODAL_TITLE:('住宿激励',)}))

    def test_cost_overlay_wins_over_other_titles(self):
        self.assertIn('60/120', self.detect({
            special.MODAL_TITLE: ('住宿激励',), special.SUMMARY_TITLE: ('住宿中止',),
        }))

    def test_unrelated_or_ambiguous_titles_never_report_a_terminal_page(self):
        self.assertIsNone(self.detect({
            special.MODAL_TITLE: ('查看住宿激励',),
            special.BATTLE_TITLE: ('战斗胜利',),
            special.SUMMARY_TITLE: ('住宿中止', '进度'),
            special.ROOM_TITLE: ('随机事件',),
        }))
        self.frame.shape = (720, 1280, 3)
        self.assertIsNone(self.detect({special.MODAL_TITLE: ('住宿激励',)}))


class FreeSouvenirTests(TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        self.task = SimpleNamespace(ocr=lambda: self.fail('预期通过替身读取'))
        for x in (516, 965, 1413):
            self.frame[780:800, x-4:x+4] = 230
            self.frame[530:630, x-100:x+100] = 200
        self.labels = {
            special.ROOM_TITLE: ('纪念品选择',),
            (1345, 29, 1479, 87): ('查看纪念品',),
            (1660, 955, 1790, 1019): ('确认',),
        }
        self.enterContext(patch.object(special, '_read',
                                       side_effect=lambda _f, _t, *r: self.labels.get(r, ())))

    def read(self):
        return special.free_souvenir(self.frame, self.task)

    def test_a_glowing_edge_does_not_stop_the_first_pick(self):
        """鼠标停在金卡上也会亮边。按钮还是灰的，就是一张都没选。"""
        for x in (338, 654, 1237, 1560):
            self.frame[270:403, x:x+9] = 235
        self.assertEqual(self.read(), ('选择纪念品', special.SOUVENIR_CENTERS[0]))

    def test_dimming_blue_keeps_the_green_limit_on_souvenir_paper(self):
        self.frame[55:75, 130:143] = (231, 250, 255)
        self.frame[530:630, 865:1065] = (200, 150, 200)
        self.frame[:, :, 0] = self.frame[:, :, 0] * .85
        self.assertIsNone(self.read())
        self.frame[530:630, 865:1065] = (150, 200, 200)
        self.assertEqual(self.read(), ('选择纪念品', special.SOUVENIR_CENTERS[0]))

    def test_dimming_red_cannot_make_a_faint_souvenir_edge_pass(self):
        self.select()
        self.frame[55:75, 130:143] = (231, 250, 216)
        self.frame[270:403, 338:347] = (170, 200, 190)
        self.assertIsNone(self.read())

    def test_dim_souvenir_needs_all_three_sheets(self):
        self.frame[55:75, 130:143] = 245
        self.frame = (self.frame * .7).astype(np.uint8)
        self.assertEqual(self.read(), ('选择纪念品', special.SOUVENIR_CENTERS[0]))
        self.frame[530:630, 865:1065] = 75
        self.assertIsNone(self.read())

    def test_dim_souvenir_still_needs_one_selected_slot(self):
        self.select()
        self.frame[55:75, 130:143] = 245
        self.frame[:910] = (self.frame[:910] * .7).astype(np.uint8)
        self.assertEqual(self.read(), ('确认纪念品', special.CHOICE_CONFIRM))
        self.frame[270:403, 784:793] = 164
        self.assertIsNone(self.read())

    def test_dim_or_cool_gold_needs_the_key_picture_and_clear_cost(self):
        import cv2
        from src.daily_flow.key_vision import _f_key
        self.select()
        self.frame[55:75, 130:143] = 245
        self.frame[960:1016,1580:1848] = (201, 228, 240)
        cap = cv2.resize(_f_key(), None, fx=.9, fy=.9, interpolation=cv2.INTER_CUBIC)
        h, w = cap.shape[:2]
        self.frame[973:973+h,1675:1675+w] = cap
        for scale in (.7, (1.08, 1., .92)):
            with self.subTest(scale=scale):
                frame = np.clip(self.frame * scale, 0, 255).astype(np.uint8)
                self.assertTrue(special.gold_confirm(frame, self.task))
                frame[920, 1700] = 100
                if scale == .7:
                    self.assertFalse(special.gold_confirm(frame, self.task))
                frame[920, 1700] = 155
                self.assertFalse(special.gold_confirm(frame, self.task))
                frame[920, 1700] = 0
                frame[1008, 1610] = 35
                self.assertFalse(special.gold_confirm(frame, self.task))
                frame[1008, 1610] = frame[1008, 1611]
                frame[972:1005, 1580:1670] = 224
                self.assertFalse(special.gold_confirm(frame, self.task))
                frame[972:1005, 1580:1670] = frame[972:1005, 1764:1765]
                frame[976:1000,1679:1699] = 28
                self.assertFalse(special.gold_confirm(frame, self.task))

    def select(self):
        for x in (338,654):
            self.frame[270:403, x:x+9] = 235
        self.frame[960:1016,1580:1848] = (190,220,240)
        self.frame[976:1000, 1679:1699] = 28
        self.labels[(1660,955,1790,1019)] = ('F','确认')

    def test_blank_hints(self):
        self.labels.clear()
        bottom = (560, 840, 1360, 1060)
        for action, box, expected in (
                (special.blank_overlay_action, bottom, special.BLANK_CONTINUE),
                (special.event_continue, bottom, special.EVENT_CONTINUE),
                (special.bonus_continue, (800, 850, 1120, 930), special.BONUS_CONTINUE)):
            if action == special.bonus_continue:
                self.labels[820, 255, 1100, 335] = ('Bonus',)
            for hint in ('点击空白处关闭', '点击空自处关闭', '点击空白区域关闭', '点击空自区域关闭',
                         '点击空白处继续', '点击空自处继续', '点击任意处关闭', '暴击率提升点击空自处关闭'):
                self.labels[box] = (hint,)
                self.assertEqual(action(self.frame, self.task), expected, (action, hint))
            for hint in ('点击空自处查看', '点击空自处关闲', '点去空自处关闭', '点击空自外关闭', '点击空处关闭'):
                self.labels[box] = (hint,)
                self.assertIsNone(action(self.frame, self.task), (action, hint))

    def test_event_overlay_needs_dismiss_prompt_or_obtained_title(self):
        self.labels.clear()
        self.assertIsNone(special.event_continue(self.frame,self.task))
        self.labels[825,199,1100,275] = ('已获得',)
        self.assertEqual(special.event_continue(self.frame,self.task),special.EVENT_CONTINUE)
        self.assertIsNone(special.event_continue(self.frame,self.task,hud_visible=True))
        self.labels[560,840,1360,1060] = ('点击空白区域关闭',)
        self.assertEqual(special.event_continue(self.frame,self.task),special.EVENT_CONTINUE)
        for box,value in [(special.MODAL_TITLE,'住宿激励'),(special.CHOICE_LABEL,'F确认'),
                          (special.CHOICE_COST,'60'),(special.SUMMARY_TITLE,'退房离店'),
                          (special.ROOM_TITLE,'纪念品选择')]:
            with patch.dict(self.labels,{box:(value,)}):
                self.assertIsNone(special.event_continue(self.frame,self.task))

    def test_checkout_target_needs_objective_and_rejects_other_f(self):
        read = lambda: special.checkout_action(self.frame,self.task)
        self.assertIsNone(read())
        self.labels[72,287,365,328] = ('交互后结算本局',)
        walk = ('走向退房离店','checkout_walk')
        self.assertEqual(read(),walk)
        self.labels[72,287,365,328] = ('交互后结算本局','F')     # 「F 钩索」浮在右边
        self.assertIsNone(read())
        self.labels[72,287,231,328] = ('交互后结算本局',)
        self.assertEqual(read(),walk)
        self.labels[72,287,365,328] = ('交互后结算本局',)
        self.labels[920,540,970,585] = ('F',)
        self.labels[1050,537,1300,590] = ('领取',)              # 手边是别的东西：接着走，不按 F
        self.assertEqual(read(),walk)
        self.labels[1050,537,1300,590] = ('退房离店',)
        self.assertEqual(read(),walk)
        self.labels[870,505,1310,610] = ('F','退房离店')
        self.assertEqual(read(),('退房离店','f'))

    def test_checkout_complete_counter_and_exit_pair(self):
        self.labels.update({special.SUMMARY_TITLE:('退房离店',),
                            (962,79,1060,131):('8/8',),(730,952,861,1026):('退出',),
                            (1050,952,1220,1026):('重新挑战',)})
        read = lambda: special.summary_exit(self.frame,self.task,(8,8))
        self.assertEqual(read(),('退出退房结算',(716,989)))
        for key,word in ((special.MODAL_TITLE,'住宿激励'),((962,79,1060,131),'7/8'),
                         ((730,952,861,1026),'领取'),((1050,952,1220,1026),'退出')):
            with patch.dict(self.labels,{key:(word,)}):
                self.assertIsNone(read())

    def test_chef_choice_checks_both_rows_and_same_room(self):
        self.labels.update({(36,88,213,185):('7/8','进度'),(565,816,840,868):('地狱厨神',),
            (570,864,1390,990):('食肉者狂欢和减脂沙拉,您的选择是?',),
            (1280,488,1710,554):('食肉者狂欢',),(1280,555,1710,630):('减脂沙拉',)})
        read = lambda room: special.phone_dialogue(self.frame,self.task,room)
        area = 1000,400,1820,878
        for mark in ((), ('C',), ('米',), ('一',), ('(',)):
            with self.subTest(mark=mark):
                self.labels[area] = mark
                self.assertEqual(read((7,8)), ('电话对白·显示套餐选项', (960,1004)))
                self.labels[area] = ('食肉者狂欢','减脂沙拉') + mark
                self.assertEqual(read((7,8)), ('电话对白·食肉者狂欢', (1430,521)))
        for rows in (('其他',), ('甲','乙'), ('食肉者狂欢',), ('食肉者狂欢','减脂沙拉','60'),
                     ('食肉者狂欢','减脂沙拉','甲','乙')):
            self.labels[area] = rows
            self.assertIsNone(read((7,8)), rows)
        self.labels[area] = ('C','食','肉者狂欢','減脂沙拉')
        self.assertEqual(read((7,8)), ('电话对白·食肉者狂欢', (1430,521)))
        self.assertIsNone(read((6,8)))
        self.labels[1280,488,1710,554] = ('食肉者狂欢','60')
        self.assertIsNone(read((7,8)))

    def test_thin_souvenir_highlight_needs_both_sides(self):
        self.select()
        for x in (338,654):
            self.frame[270:403,x+3:x+9] = 0
        self.assertEqual(self.read(),('确认纪念品',special.CHOICE_CONFIRM))
        self.frame[270:403,338:370] = 0
        self.assertIsNone(self.read())

    def test_split_souvenir_titles_still_require_empty_cost(self):
        self.labels[special.ROOM_TITLE] = ('纪念品', '选择')
        self.labels[(1345, 29, 1479, 87)] = ('查看', '纪念品')
        self.assertEqual(self.read(), ('选择纪念品', (516, 580)))
        self.select()
        self.labels[special.CHOICE_COST] = ('60',)
        self.assertIsNone(self.read())

    def test_free_selection_and_confirmation_are_separate(self):
        self.assertEqual(self.read(), ('选择纪念品', (516, 580)))
        self.assertEqual(special.stop_reason(self.frame,self.task), special.SOUVENIR_STOP)
        self.select()
        self.assertEqual(self.read(), ('确认纪念品', (1610, 1008)))
        self.frame[270:403,784:800] = 225
        self.assertIsNone(self.read())

    def test_locked_souvenir_requires_same_column(self):
        def locked(x):
            return special.free_souvenir(self.frame, self.task, selected_x=x)
        self.assertIsNone(locked(965))
        self.select()
        self.assertIsNone(locked(965))
        self.frame[270:403, :] = 0
        for x in (784, 1111):
            self.frame[270:403, x:x+9] = 235
        self.assertIsNone(locked(516))
        self.assertIsNone(locked(960))
        self.assertEqual(locked(965), ('确认纪念品', special.CHOICE_CONFIRM))

    def test_modal_cost_or_covered_button_never_confirms(self):
        self.select()
        for box, value in ((special.MODAL_TITLE, ('住宿激励',)),
                           (special.MODAL_TITLE, ('客房寻珍',)),
                           ((1550,888,1880,951), ('消耗60',)),
                           ((1660,955,1790,1019), ('F','确认','60'))):
            with self.subTest(box=box, value=value), patch.dict(self.labels,{box:value}):
                self.assertIsNone(self.read())
        self.frame[975:999,1581:1600] = 20
        self.assertIsNone(self.read())

    def test_souvenir_confirmation_requires_clear_cost_area_and_f_key(self):
        self.select()
        with patch.dict(self.labels, {special.CHOICE_LABEL: ('F',)}):
            self.assertIsNone(self.read())
        self.frame[909:930, 1690:1710] = 218
        self.assertIsNone(self.read())
        self.frame[909:930, 1690:1710] = 0
        self.frame[976:1000, 1677:1703] = (190, 220, 240)
        self.assertIsNone(self.read())

    def test_three_cards_flying_out_never_reconfirm(self):
        self.select()
        # 标题和按钮尚未消失，但未选的两张卡片已经变暗。
        self.frame[530:630, 865:1065] = 110
        self.frame[530:630, 1313:1513] = 110
        self.assertIsNone(self.read())

    def test_missing_card_or_transition_no_action(self):
        with patch.dict(self.labels, {(1345,29,1479,87): ()}):
            self.assertIsNone(self.read())
        self.frame[774:804,940:990] = 0
        self.assertIsNone(self.read())
        self.select()
        self.assertIsNone(self.read())

    def test_bonus_evolution_overlay_ignores_faded_background_title(self):
        self.labels.clear()
        self.labels.update({
            (560, 840, 1360, 1060): ('点击空白处关闭',),
            (820, 255, 1100, 335): ('Bonus',),
            special.ROOM_TITLE: ('催化剂选择',),
            special.MODAL_TITLE: ('残影',),
        })
        self.assertEqual(special.blank_overlay_action(self.frame, self.task), special.BONUS_CONTINUE)
        # 若仍存在费用栏或结算标题，必须拒绝关闭。
        with patch.dict(self.labels, {special.CHOICE_COST: ('60',)}):
            self.assertIsNone(special.blank_overlay_action(self.frame, self.task))
        with patch.dict(self.labels, {special.SUMMARY_TITLE: ('退房离店',)}):
            self.assertIsNone(special.blank_overlay_action(self.frame, self.task))
        # 普通非 Bonus 空白弹窗仍拒绝遗留的催化剂选择标题。
        with patch.dict(self.labels, {(820, 255, 1100, 335): ()}):
            self.assertIsNone(special.blank_overlay_action(self.frame, self.task))

    def test_catalyst_reforge_confirms_with_f_and_rejects_cost(self):
        self.labels.clear()
        self.labels.update({
            special.ROOM_TITLE: ('催化剂重塑',),
            (1345, 29, 1479, 87): ('查看催化剂',),
            special.MODAL_TITLE: ('M',),
            special.CHOICE_LABEL: ('F', '确认'),
        })
        self.frame[888:951, 1550:1880] = 30
        self.frame[972:1005, 1580:1670] = (198, 227, 239)
        self.frame[972:1005, 1764:1848] = (143, 194, 214)
        cx, cy = special.CHOICE_CONFIRM
        self.frame[cy-5:cy+6, cx-6:cx+7] = (190, 220, 235)
        self.frame[976:1000, 1677:1703] = 200
        self.frame[976:990, 1677:1703] = 40
        self.assertEqual(special.catalyst_reforge_action(self.frame, self.task), special.CATALYST_REFORGE)
        with patch.dict(self.labels, {special.CHOICE_COST: ('60',)}):
            self.assertIsNone(special.catalyst_reforge_action(self.frame, self.task))
        with patch.dict(self.labels, {special.CHOICE_LABEL: ('F',)}):
            self.assertIsNone(special.catalyst_reforge_action(self.frame, self.task))

    def test_pause_quit_action_requires_full_menu(self):
        self.labels.clear()
        self.labels.update({
            (40, 40, 380, 160): ('暂停中',),
            (100, 770, 360, 845): ('继续',),
            (100, 855, 360, 935): ('保留进度',),
            (100, 945, 360, 1020): ('退出战斗',),
        })
        self.assertEqual(special.pause_quit_action(self.frame, self.task), ('退出战斗', (210, 987)))
        with patch.dict(self.labels, {(100, 945, 360, 1020): ('返回',)}):
            self.assertIsNone(special.pause_quit_action(self.frame, self.task))

    def test_pause_page_outside_the_hotel_has_no_keep_progress(self):
        title, rows = (40, 40, 380, 160), (100, 600, 360, 1030)
        for words, elsewhere in ((('继续', '重新挑战', '退出战斗'), True), (('继续', '保留进度', '退出战斗'), False),
                                 (('继续', '保留进庋', '退出战斗'), False), ((), False)):    # 字还没出来、读错一个字都不算
            with self.subTest(words):
                self.labels.clear()
                self.labels.update({title: ('暂停中',), rows: words})
                self.assertIs(special.pause_elsewhere(self.frame, self.task), elsewhere)
        self.labels[rows] = '继续',
        self.labels[title] = '设置',
        self.assertFalse(special.pause_elsewhere(self.frame, self.task))

    def test_abort_summary_exit_matches_only_left_exit(self):
        self.labels.clear()
        self.labels.update({
            special.SUMMARY_TITLE: ('住宿中止',),
            (730, 952, 861, 1026): ('退出',),
            (1050, 952, 1220, 1026): ('重新挑战',),
        })
        self.assertEqual(special.abort_summary_exit(self.frame, self.task), special.ABORT_EXIT)
        with patch.dict(self.labels, {special.SUMMARY_TITLE: ('退房离店',)}):
            self.assertIsNone(special.abort_summary_exit(self.frame, self.task))
        with patch.dict(self.labels, {(1050, 952, 1220, 1026): ('确认',)}):
            self.assertIsNone(special.abort_summary_exit(self.frame, self.task))
