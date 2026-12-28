import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
import cv2
import numpy as np

from src.resolution import normalize_frame

from src.daily_flow.modules import hotel_entry as entry
from src.daily_flow.modules import hotel_difficulty as difficulty


LAYER = '辉煌岁月层级'


class HotelEntryTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3),np.uint8)
        self.task = SimpleNamespace(ocr=Mock(return_value=[]))
        self.words = {}
        self.enterContext(patch.object(entry,'_text',new=lambda f,t,b:self.words.get(b,'')))

    def read(self):
        return entry.entry_action(self.frame,self.task,lambda *a,**k:None)

    def test_room_start_fallback_needs_exact_key_action_and_objective(self):
        self.words.update({(1050,537,1300,590):'开启战斗',(72,287,365,328):'与目标交互后开启战斗',
                           (870,505,1310,610):'F开启战斗'})
        self.assertTrue(entry.room_start(self.frame,self.task))
        for box,value in (((913,533,983,599),'E'),((870,505,1310,610),'F钩索'),
                          ((870,505,1310,610),'开启战斗'),((72,287,365,328),'交互后结算本局'),
                          ((1050,537,1300,590),'开启事件')):
            with patch.dict(self.words,{box:value}):
                self.assertFalse(entry.room_start(self.frame,self.task))

    def test_run_saved_in_the_middle_of_a_fight_can_start_that_fight_again(self):
        """打到一半保留进度，续订回来沙漏旁也要按 F，左上角只写「开启战斗」，没有「与目标交互后」。"""
        line, prompt, key = (72,287,365,328), (1050,537,1300,590), (913,533,983,599)
        for text, starts in (('与目标交互后开启战斗', True), ('开启战斗', True), ('击败所有敌人', False),
                             ('选择一扇门进入下一房间', False), ('交互后结算本局', False), ('', False)):
            with self.subTest(text):
                self.words = {line: text}
                self.assertIs(entry.start_waiting(self.frame, self.task, True), starts)  # 还没走到沙漏旁
                self.assertIs(entry.start_waiting(self.frame, self.task, False), text == '与目标交互后开启战斗')
                self.words.update({prompt: '开启战斗', (870,505,1310,610): 'F开启战斗'})
                self.assertIs(entry.room_start(self.frame, self.task), starts)
                self.words.update({key: 'F', (49,111,160,187): '进度1/12', (50,238,370,276): LAYER+'难度III'})
                self.assertEqual(self.read(), ('第一房开启战斗', 'f') if starts else None)

    def test_start_line_with_the_hook_prompt_floating_beside_it(self):
        self.words[72,287,365,328] = '与目标交互后开启战斗F'
        self.assertFalse(entry.start_waiting(self.frame, self.task, False))
        self.words[72,287,294,328] = '与目标交互后开启战斗'
        self.assertTrue(entry.start_waiting(self.frame, self.task, False))

    def test_lobby_requires_hotel_layer_and_weekly_context(self):
        self.words[(100,29,297,98)] = entry.HOTEL
        self.words[(1115,947,1350,1011)] = LAYER
        self.assertIsNone(self.read())
        self.words[(72,285,235,356)] = '每周报酬1700/3000'
        self.assertEqual(self.read(),('选择辉煌岁月层级',(1080,981)))

    def test_lobby_opens_the_level_chosen_in_the_settings(self):
        self.words = {(100,29,297,98): entry.HOTEL, (72,285,235,356): '每周报酬1700/3000',
                      (1115,947,1350,1011): LAYER, (1416,873,1651,937): '窃语与秘辛层级', (1628,772,1863,836): '摩登时代层级'}
        for name, point in (('辉煌岁月', (1080,981)), ('窃语与秘辛', (1381,907)), ('摩登时代', (1593,806))):
            with self.subTest(name):
                self.task.config = {difficulty.LEVEL: name}
                self.assertEqual(self.read(), (f'选择{name}层级', point))  # 点钥匙牌，光标不挡字
                self.assertTrue(entry.outside_run(self.frame, self.task, lambda *a, **k: None))
        for text, seen in (('Xgx摩登时代层级网', True), ('摩登时代', False), ('窃语与秘辛层级', False), ('', False)):
            with self.subTest(text):
                self.words[(1628,772,1863,836)] = text
                self.assertEqual(self.read() is not None, seen)

    def test_lobby_reads_original_plate_without_the_configured_one(self):
        self.task.config = {difficulty.LEVEL: '摩登时代'}
        self.words = {(100,29,297,98): entry.HOTEL, (72,285,235,356): '每周报酬',
                      (1416,873,1651,937): '窃语与秘辛层级'}
        self.assertIsNone(self.read())
        self.assertEqual(entry.entry_action(self.frame, self.task, None, '窃语与秘辛'),
                         ('选择窃语与秘辛层级', (1381,907)))
        self.words[(1416,873,1651,937)] = ''
        self.words[(1628,772,1863,836)] = '摩登时代层级'
        self.assertIsNone(entry.entry_action(self.frame, self.task, None, '窃语与秘辛'))

    def registration(self, selected=0, highest=2):
        self.frame.fill(0)
        self.words.update({(100,29,297,98):entry.HOTEL+LAYER,
                          (1430,97,1650,138):LAYER,
                          (1539,953,1742,1026):'登记入住',
                          (119,955,279,1008):'难度Xgx',  # 指针挡住末尾
                          (1430,132,1565,174):'难度'+difficulty.TIERS[selected]})
        self.frame[969:1007,1510:1770] = (145,195,210)
        for i,x in enumerate(difficulty.CENTERS):
            if i <= highest:
                self.frame[945:990,x-4:x+4] = 230
                self.frame[973:992,x+34:x+58] = 210
            else:
                self.frame[961:969,x+66:x+76] = 95
                self.frame[970:986,x+60:x+62] = self.frame[970:986,x+81:x+83] = 95
            if i == selected:
                self.frame[1003:1006,x:x+120] = 220
                self.frame[1009:1017,x-25:x+125,0] = 74
                for j in range(i+1):
                    self.frame[146:162,1490+9*j:1493+9*j] = 170

    def tones(self):
        values = np.arange(256)
        measured = np.interp(values, [0,12,20,30,45,60,80,100,120,150,180,255],
                             [0,30,42,57,75,93,114,136,157,186,214,255])
        for width in (3840, 2560, 1920, 1280):
            raw = cv2.resize(self.frame, (width, width*9//16), interpolation=cv2.INTER_AREA)
            for gamma in (1, .6, .7, .8, 1.25, 1.5, None):
                curve = measured if gamma is None else 255*(values/255)**gamma
                yield normalize_frame(cv2.LUT(raw, curve.round().astype(np.uint8))), width, gamma

    def test_registration_tones(self):
        for selected, highest in ((0,2), (1,2), (2,2), (3,3), (4,4), (0,0)):
            self.registration(selected, highest)
            tier = difficulty.TIERS[selected]
            self.task.config = {difficulty.MODE:'最高'}
            if selected < highest:
                self.task.config = {difficulty.MODE:'最高-X', difficulty.OFFSET:highest-selected}
            if tier == 'IV':
                # 未选中档也有反光。提亮后旧判断会同时选中几档。
                for x in difficulty.CENTERS[:3]:
                    self.frame[1002:1005,x:x+100,0] = 125
                    self.frame[1009:1017,x-25:x+125,0] = 40
                self.frame[1001:1003,924:1088,0] = 125
                self.frame[970:1006,1700:1765] = (128,183,210)
            for frame, width, gamma in self.tones():
                case = tier, width, gamma
                slots = difficulty.read_slots(frame)
                action = entry._registration(frame, self.task)
                if gamma not in (.6, 1.5) or slots is not None:
                    self.assertEqual(slots, (tier, difficulty.TIERS[highest]), case)
                if gamma not in (.6, 1.5) or action is not None:
                    self.assertEqual(action, ('登记入住难度'+tier, (1518,988)), case)

        self.renewal()
        for frame, width, gamma in self.tones():
            action = entry.renew_action(frame, self.task, 'IV')
            if gamma not in (.6, 1.5) or action is not None:
                self.assertEqual(action, ('续订客房', (1742,988)), (width, gamma))

    def colored_slots(self, selected, highest):
        self.registration(selected, highest)
        for i, x in enumerate(difficulty.CENTERS[:highest+1]):
            stripe, glow = ((160,125,60), (80,60,25)) if i == selected else ((70,60,40), (26,20,18))
            if i >= 3:  # 红底档和蓝底档亮度相同，蓝色分量不同。
                stripe, glow = stripe[::-1], glow[::-1]
            self.frame[1001:1009,x-25:x+139] = stripe
            self.frame[1009:1017,x-25:x+125] = glow

    def check_slots_at_each_size(self, expected):
        for width in (1280, 1920, 2560, 3840):
            with self.subTest(expected=expected, width=width):
                raw = cv2.resize(self.frame, (width, width*9//16), interpolation=cv2.INTER_AREA)
                self.assertEqual(difficulty.read_slots(normalize_frame(raw)), expected)

    def test_colored_slots_with_each_unlock_limit(self):
        for j, highest in enumerate(difficulty.TIERS):
            for i, selected in enumerate(difficulty.TIERS[:j+1]):
                self.colored_slots(i, j)
                self.check_slots_at_each_size((selected, highest))

    def test_two_lit_slots_with_different_colors_or_brightness(self):
        self.colored_slots(0, 3)
        x = difficulty.CENTERS[3]
        self.frame[1001:1009,x-25:x+139] = (60,125,160)
        self.frame[1009:1017,x-25:x+125] = (25,60,80)
        self.check_slots_at_each_size(None)

        self.registration(0, 1)
        self.frame[1003:1006,383:503] = 145
        self.frame[1009:1017,358:508,0] = 49
        self.check_slots_at_each_size(None)

    def test_ambiguous_slots_never_select_a_tier(self):
        for case in ('其他页面', '缺锁', '解锁不连续', '两档发光', '只有底边发亮'):
            self.registration(2)
            if case == '其他页面':
                self.frame[:, :1400] = 0
            elif case == '缺锁':
                self.frame[958:989,1289:1318] = 0
            elif case == '解锁不连续':
                self.frame[:,280:480] = self.frame[:,846:1046]
            elif case == '两档发光':
                self.frame[1003:1006,383:503] = 145
                self.frame[1009:1017,358:508,0] = 49
            else:
                self.frame[1009:1017] = 0
            for frame, width, gamma in self.tones():
                self.assertIsNone(difficulty.read_slots(frame), (case, width, gamma))

    def test_each_fixed_tier_with_each_unlock_limit(self):
        self.assertEqual(difficulty.target({}, None), 'I')
        for i, tier in enumerate(difficulty.TIERS):
            config = {difficulty.MODE: '难度 ' + tier}
            for j, highest in enumerate(difficulty.TIERS):
                with self.subTest(tier=tier, highest=highest):
                    self.assertEqual(difficulty.target(config, highest), difficulty.TIERS[min(i, j)])

    def test_locked_tier_notice_once_per_run(self):
        self.task.config = {difficulty.MODE: '难度 V'}
        info = {}
        self.task.info_get = info.get
        self.task.info_set = Mock(side_effect=info.__setitem__)
        for run in (1, 2):
            info.clear()
            self.registration(0, 3)
            self.assertEqual(self.read(), ('选择难度IV', (966, 959)))
            self.registration(3, 3)
            self.assertEqual(self.read()[0], '登记入住难度IV')
            self.assertEqual(self.task.info_set.call_count, run)
            self.assertIn('难度 V 还没解锁，改打难度 IV', info.values())
        info.clear()
        self.registration(4, 4)
        self.assertEqual(self.read()[0], '登记入住难度V')
        self.assertFalse(info)

    def test_tier_without_a_team_is_never_taken_for_a_registration(self):
        """退出一局后停在最高档；那一档没配队、没挑过奖励时按钮不一样：不是目标档就换档，是目标档就报缺什么。"""
        for button, label in (('配置阵容', entry.NO_TEAM), ('自选奖励', entry.NO_REWARD)):
            with self.subTest(button):
                self.registration(2)
                self.words[(1539,953,1742,1026)] = button
                self.assertEqual(self.read(),('选择难度I',(116,959)))
                self.registration(0)
                self.words[(1539,953,1742,1026)] = button
                self.assertEqual(self.read(),(label + 'I',(1518,988)))
                self.words[(1430,132,1565,174)] = ''
                self.assertIsNone(self.read())

    def test_outside_run_needs_a_finished_register_page_or_the_world(self):
        def outside():
            return entry.outside_run(self.frame,self.task,lambda *a,**k:None)
        self.assertFalse(outside())
        for button, expected in (('登记入住',True),('配置阵容',True),('自选奖励',True),('',False)):
            self.registration(2)
            self.words[(1539,953,1742,1026)] = button
            with self.subTest(button):
                self.assertIs(outside(),expected)
        self.words[(1635,953,1850,1026)] = '续订客房'  # 只是保留了进度
        self.assertFalse(outside())
        self.words.clear()
        with patch.object(entry,'entry_action',return_value=('打开主菜单','esc')):
            self.assertTrue(outside())
        with patch.object(entry,'entry_action',return_value=('续订客房',(1742,988))):
            self.assertFalse(outside())

    def test_every_level_has_the_same_pages(self):
        """设置里选的是哪个层级都一样：停在谁的页面上，就在谁那里登记或续订。"""
        for name in difficulty.LEVELS:
            titles = {(100,29,297,98): entry.HOTEL+name+'层级', (1430,97,1650,138): name+'层级'}
            with self.subTest(name):
                self.colored_slots(0, 3)
                self.words.update(titles)
                self.assertEqual(entry.page_level(self.frame, self.task), name)
                self.assertEqual(entry.renew_tier(self.frame, self.task), 'I')
                self.assertEqual(self.read(), ('登记入住难度I', (1518,988)))
                self.assertTrue(entry.outside_run(self.frame, self.task, lambda *a, **k: None))
                self.words[(1539,953,1742,1026)] = '配置阵容'
                self.assertEqual(self.read(), (entry.NO_TEAM+'I', (1518,988)))
                self.renewal()
                self.words.update(titles)
                self.assertEqual(self.read(), ('续订客房', (1742,988)))
                self.assertFalse(entry.outside_run(self.frame, self.task, lambda *a, **k: None))
                self.words[(1430,97,1650,138)] = next(n for n in difficulty.LEVELS if n != name)+'层级'  # 正在换页
                self.assertIsNone(entry.page_level(self.frame, self.task))
                self.assertIsNone(self.read())
                self.words = {}
        self.assertIsNone(entry.page_level(self.frame[:720,:1280], self.task))

    def test_register_uses_highlight_and_title_not_cursor_or_particles(self):
        self.registration(2)
        self.assertEqual(self.read(),('选择难度I',(116,959)))
        self.registration()
        self.assertEqual(self.read(),('登记入住难度I',(1518,988)))
        self.frame[146:162,1499:1502] = 180  # 截断的 II
        self.assertIsNone(self.read())
        self.registration()
        self.frame[1000:1018] = 0
        self.assertIsNone(self.read())
        self.registration()
        self.frame[969:1007,1510:1770] = 80
        self.assertIsNone(self.read())

    def test_registration_rechecks_ii_misread_as_iii(self):
        self.task.config = {difficulty.MODE:'最高-X'}
        self.registration(1)
        self.words[(1430,132,1565,174)] = '难度III'
        self.words[(1420,130,1540,180)] = '难度III'
        self.assertIsNone(self.read())
        self.words[(1420,130,1540,180)] = '难度II'
        self.assertEqual(self.read(),('登记入住难度II',(1518,988)))
        self.frame[146:162,1508:1511] = 170  # 标题确有第三条竖线
        self.assertIsNone(self.read())

    def test_renewing_a_kept_run_rechecks_ii_misread_as_iii(self):
        """保留进度后再进，续订页的难度标题和登记页在同一处，2K 下同样会多读一条。"""
        self.registration(1)
        self.words.update({(1430,132,1565,174):'难度III', (1420,130,1540,180):'难度III',
                           (1635,953,1850,1026):'续订客房'})
        self.frame[972:1004,1520:1580] = 40
        self.frame[972:1004,1648:1688] = self.frame[972:1004,1792:1832] = (145,195,210)
        read = lambda: (entry.renew_tier(self.frame,self.task), entry.renew_action(self.frame,self.task,'II'))
        self.assertEqual(read(),(None,None))
        self.words[(1420,130,1540,180)] = '难度II'
        self.assertEqual(read(),('II',('续订客房',(1742,988))))
        self.assertIsNone(entry.renew_action(self.frame,self.task,'III'))
        self.frame[146:162,1508:1511] = 170  # 标题确有第三条竖线
        self.assertEqual(read(),(None,None))

    def test_three_modes_lock_boundary_and_offset(self):
        self.task.config = {difficulty.MODE:'最高'}
        self.registration(2)
        self.assertEqual(self.read()[0],'登记入住难度III')
        self.words[(1430,132,1565,174)] = '难度II'
        self.assertIsNone(self.read())
        self.words[(1430,132,1565,174)] = '难度IIIII'
        self.words[(1430,136,1524,169)] = '难度III'
        self.assertEqual(self.read()[0],'登记入住难度III')
        self.frame[142:168,1505:1524] = 0
        self.assertIsNone(self.read())
        self.registration()
        self.assertEqual(self.read(),('选择难度III',(683,959)))
        self.task.config[difficulty.MODE] = '最高-X'
        self.assertEqual(self.read(),('选择难度II',(400,959)))
        self.registration(1)
        self.assertEqual(self.read()[0],'登记入住难度II')
        self.task.config[difficulty.OFFSET] = 4
        self.assertEqual(self.read()[0],'选择难度I')
        self.task.config[difficulty.OFFSET] = -1
        self.assertIsNone(self.read())
        self.task.config = {difficulty.MODE:'最高'}
        self.registration(4,4)
        self.assertEqual(self.read()[0],'登记入住难度V')
        self.frame[940:998,900:1080] = 0  # 黑块不等于锁
        self.assertIsNone(self.read())

    def test_first_room_f_requires_progress_target_and_matching_hotel_layer(self):
        self.words.update({(1050,537,1300,590):'开启战斗',(913,533,983,599):'F',
                          (49,111,160,187):'进度1/12',
                          (50,238,370,276):LAYER+'难度III',
                          (72,287,365,328):'与目标交互后开启战斗'})
        self.assertEqual(self.read(),('第一房开启战斗','f'))
        for box in ((913,533,983,599),(49,111,160,187),(50,238,370,276),(72,287,365,328)):
            old = self.words.pop(box)
            self.assertIsNone(self.read())
            self.words[box] = old
        self.words[(49,111,160,187)] = '进度11/12'
        self.assertIsNone(self.read())
        self.words[(49,111,160,187)] = '进度1/12'
        self.words[(1050,537,1300,590)] = '钩索'
        self.assertIsNone(self.read())

    def test_old_event_page_never_triggers_any_hotel_action(self):
        self.assertFalse(hasattr(entry, 'same_event_list'))
        self.words.update({
            (103, 43, 241, 91): '城中大事',
            (1620, 169, 1890, 218): entry.HOTEL,
            (1560, 953, 1735, 1026): '前往',
        })
        self.frame[969:1007, 1490:1810] = 240
        self.assertIsNone(self.read())

    def test_main_menu_opens_todo_reusing_roam_entry_and_ocr_fallback(self):
        def hit_template(key, *a, **kw):
            return {'menu_anchor': (350, 310), 'roam_entry': (559, 481)}.get(key)
        self.assertEqual(entry.entry_action(self.frame, self.task, hit_template), ('打开待办事项', (559, 481)))

        # 模板未命中时，仅在确认主菜单上下文且精准读到「待办事项」时使用 OCR 中心坐标。
        self.words[(402, 582, 502, 622)] = '城中动向'
        self.task.ocr = Mock(return_value=[
            SimpleNamespace(name='待办事项', x=516, y=467, width=82, height=27),
        ])
        self.assertEqual(self.read(), ('打开待办事项', (557, 480)))

        # 无主菜单上下文时绝不误点。
        self.words.pop((402, 582, 502, 622))
        self.assertIsNone(self.read())

    def test_todo_page_switches_from_any_default_tab_and_waits_for_card_ready(self):
        self.words[(90, 22, 260, 68)] = '待办事项'
        tab_boxes = [
            SimpleNamespace(name='城中漫游', x=302, y=220, width=148, height=34),
            SimpleNamespace(name='1历练', x=614, y=220, width=102, height=36),
            SimpleNamespace(name=entry.HOTEL, x=904, y=224, width=138, height=28),
            SimpleNamespace(name='假想实验', x=1212, y=224, width=96, height=28),
            SimpleNamespace(name='作战范式', x=1500, y=224, width=98, height=28),
        ]
        card_boxes = []

        def fake_ocr(*, frame, x, y, to_x, to_y, threshold):
            self.assertEqual(frame.shape[:2], (1080, 1920))
            if round(y * 1080) <= 200:
                return tab_boxes
            return card_boxes

        self.task.ocr = fake_ocr

        # 任意默认页签（城中漫游 / 历练 / 假想实验 / 作战范式）均动态点击希尔伯特旅馆页签。
        for default_tab in ('城中漫游', '历练', '假想实验', '作战范式'):
            with self.subTest(default_tab=default_tab):
                self.words[(90, 52, 290, 102)] = default_tab
                self.assertEqual(self.read(), ('切换希尔伯特旅馆页签', (973, 238)))

        # 左边的小图标被读成一个字粘在前面：照样认得，点的位置不跟着文字框左边跑。
        for name, x in (('à'+entry.HOTEL, 884), (entry.HOTEL, 858)):
            tab_boxes[2] = SimpleNamespace(name=name, x=x, y=224, width=1042-x, height=28)
            with self.subTest(name):
                self.assertEqual(self.read(), ('切换希尔伯特旅馆页签', (973, 238)))
        tab_boxes[2] = SimpleNamespace(name='前往酒馆'+entry.HOTEL, x=804, y=224, width=238, height=28)
        self.assertIsNone(self.read())
        tab_boxes[2] = SimpleNamespace(name=entry.HOTEL, x=904, y=224, width=138, height=28)

        # 刚切换页签但亮底未稳定 -> 返回 None 并给出拒绝原因，禁止提前点卡片。
        self.words[(90, 52, 290, 102)] = entry.HOTEL
        self.words[(100, 29, 297, 98)] = '待办事项' + entry.HOTEL
        self.assertIsNone(self.read())
        self.assertIn('过渡中', entry.todo_entry_reject_reason(self.frame, self.task))

        # 亮底已选中，但卡片内容还在加载 -> 耐心等待，不盲点。
        self.frame[218:258, 888:1058] = 225
        self.assertIsNone(self.read())
        self.assertIn('加载中', entry.todo_entry_reject_reason(self.frame, self.task))

        # 卡片文本已出但画面仍纯黑遮挡 -> 拒绝盲点。
        card_boxes[:] = [
            SimpleNamespace(name='每周积分230/3000', x=316, y=337, width=190, height=37),
            SimpleNamespace(name=entry.HOTEL, x=498, y=677, width=150, height=28),
            SimpleNamespace(name='积分兑换', x=388, y=754, width=66, height=22),
        ]
        self.assertIsNone(self.read())

        # 卡片画作纹理渲染完成 -> 返回动态主画作中心，严格远离底部「积分兑换」。
        rng = np.random.default_rng(7)
        self.frame[380:660, 420:740] = rng.integers(30, 180, size=(280, 320, 3), dtype=np.uint8)
        act = self.read()
        self.assertIsNotNone(act)
        self.assertEqual(act[0], '点击希尔伯特旅馆卡片')
        cx, cy = act[1]
        self.assertEqual(cx, 573)
        self.assertLessEqual(cy, 754 - 80)
        self.assertTrue(440 <= cy <= 600)

        # 未显示「每周积分」仅显示倒计时与底部「积分兑换」时，仍可凭标题+积分兑换+画作纹理点击主画作。
        card_boxes[:] = [
            SimpleNamespace(name='493天3小时', x=678, y=303, width=144, height=30),
            SimpleNamespace(name=entry.HOTEL, x=497, y=677, width=153, height=30),
            SimpleNamespace(name='积分兑换', x=385, y=753, width=70, height=25),
        ]
        act = self.read()
        self.assertEqual(act, ('点击希尔伯特旅馆卡片', (574, 527)))

        # 仅有卡片标题但缺少「每周积分」和「积分兑换」锚点时，或「积分兑换」不在标题下方时，拒绝盲点。
        card_boxes[:] = [SimpleNamespace(name=entry.HOTEL, x=497, y=677, width=153, height=30)]
        self.assertIsNone(self.read())
        self.assertIn('加载中', entry.todo_entry_reject_reason(self.frame, self.task))
        card_boxes[:] = [
            SimpleNamespace(name=entry.HOTEL, x=497, y=677, width=153, height=30),
            SimpleNamespace(name='积分兑换', x=385, y=690, width=70, height=25),
        ]
        self.assertIsNone(self.read())

    def test_world_with_only_the_inside_of_tab_visible(self):
        from tests.test_training_reward_glow import template
        key = template('hud_tab')
        features = SimpleNamespace(feature_dict={'sp_auto_hud_tab': SimpleNamespace(mat=key)})
        self.task.executor = SimpleNamespace(feature_set=features)
        def read():
            return entry.entry_action(self.frame, self.task,
                                      lambda k, *a, **kw: (1, 1) if k in ('hud_h', 'hud_alt') else None)
        for name in ('hud_alt', 'hud_esc', 'hud_h', 'hud_tab'):
            patch_key = template(name)
            h, w = patch_key.shape[:2]
            self.frame[1008:1069, 1780:1895] = 0
            self.frame[1030:1026+h-4, 1826:1822+w-4] = patch_key[4:-4, 4:-4]
            self.assertEqual(read(), ('打开主菜单', 'esc') if name == 'hud_tab' else None, name)

    def test_overworld_needs_three_marks(self):
        """夜里左上角半透明的 H 只有 0.836：三处都认到就算大世界，少一处不算。"""
        scores = {'hud_h':.836, 'hud_tab':.818, 'hud_j':.831, 'hud_alt':.955, 'hud_esc':.639}
        def read(**changed):
            now = {**scores, **changed}
            return entry.entry_action(self.frame, self.task,
                                      lambda key,x,y,r,b,threshold=.90: (x,y) if now.get(key,0) >= threshold else None)
        self.assertEqual(read(), ('打开主菜单', 'esc'))
        self.assertEqual(read(hud_tab=.3), ('打开主菜单', 'esc'))
        self.assertEqual(read(hud_alt=.6, hud_esc=.9), ('打开主菜单', 'esc'))
        for gone in ({'hud_h':.6}, {'hud_tab':.3, 'hud_j':.3}, {'hud_alt':.6}):
            with self.subTest(gone):
                self.assertIsNone(read(**gone))

    def test_page_open_finds_the_close_mark_wherever_it_is(self):
        import cv2
        mark = cv2.imread('assets/templates/sp_auto_settings_close_1920x1080_1815_30.png')
        self.assertFalse(entry.page_open(self.frame, self.task))
        loaded = {}
        def exists(name):  # 和框架一样，用到才加载
            loaded[name] = SimpleNamespace(mat=mark)
            return True
        self.task.executor = SimpleNamespace(feature_set=SimpleNamespace(feature_dict=loaded, feature_exists=exists))
        rng = np.random.default_rng(3)
        self.frame[:] = rng.integers(0, 90, self.frame.shape, np.uint8)
        self.assertFalse(entry.page_open(self.frame, self.task))
        for x, y in ((1815,30), (1815,36), (1383,280)):  # 全屏页、地图侧栏、公告弹窗
            page = self.frame.copy()
            page[y:y+mark.shape[0], x:x+mark.shape[1]] = mark
            with self.subTest((x,y)):
                self.assertTrue(entry.page_open(page, self.task))
        light = np.full_like(self.frame, 170)  # 会员特权那页是浅灰底
        light[30:30+mark.shape[0], 1815:1815+mark.shape[1]] = np.where(mark.max(axis=2, keepdims=True) > 90, mark, 170)
        self.assertTrue(entry.page_open(light, self.task))

    def test_nearby_hotel_f_beats_overworld_hud_and_supports_full_bar_fallback(self):
        def overworld_hit(key, *a, **kw):
            return {'hud_h': (335, 54), 'hud_tab': (1842, 1038)}.get(key)

        self.words[(1050,537,1300,590)] = entry.HOTEL
        self.assertIsNone(self.read())
        self.words[(870, 505, 1310, 610)] = 'F' + entry.HOTEL
        self.assertEqual(entry.entry_action(self.frame, self.task, overworld_hit), ('进入希尔伯特旅馆', 'f'))
        self.words[(913, 533, 983, 599)] = 'E'
        self.assertIsNone(self.read())
        self.words[(913,533,983,599)] = 'F'
        self.assertEqual(entry.entry_action(self.frame, self.task, overworld_hit), ('进入希尔伯特旅馆', 'f'))
        self.assertIsNone(entry.entry_action(np.zeros((720,1280,3),np.uint8),self.task,Mock()))

    def renewal(self):
        self.frame.fill(0)
        self.words.update({
            (100, 29, 297, 98): entry.HOTEL + LAYER,
            (1430, 97, 1650, 138): LAYER,
            (1539, 953, 1742, 1026): '终止并结算',
            (1635, 953, 1850, 1026): '续订客房',
            (1430, 132, 1565, 174): '难度IV',
        })
        self.frame[972:1004, 1520:1580, :3] = (40, 40, 40)
        self.frame[972:1004, 1648:1688, :3] = (150, 195, 220)
        self.frame[972:1004, 1792:1832, :3] = (150, 195, 220)

    def test_entry_falls_back_to_renew_when_saved_run_exists(self):
        self.renewal()
        self.assertEqual(self.read(), ('续订客房', (1742, 988)))

    def test_renewal_with_single_channel_and_full_screen_filters(self):
        gains = [(1., 1., 1.)]
        for k in (.85, 1.15):
            gains.extend(((k, 1, 1), (1, k, 1), (1, 1, k), (k, k, k)))
        renew = '续订客房', (1742, 988)
        for color, expected in (((125, 165, 205), renew), ((160, 180, 195), renew),
                                ((140, 140, 140), None), ((95, 160, 190), None), ((140, 134, 195), None)):
            self.renewal()
            self.frame[950:970, 90:150] = (231, 250, 255)
            for x in (1648, 1792):
                self.frame[972:1004, x:x+40] = color
            row = self.frame[940:1004].copy()
            for gain in gains:
                with self.subTest(color=color, gain=gain):
                    self.frame[940:1004] = np.clip(row * gain, 0, 255)
                    self.assertEqual(self.read(), expected)
                    self.assertEqual(entry.renew_action(self.frame, self.task, 'IV'), expected)

    def test_renewal_checks_gold_and_exit_after_restoring_blue(self):
        self.renewal()
        self.frame[950:970, 90:150] = (196, 250, 255)
        wing = self.frame[972:1004, 1648:1688]
        wing[:] = (153, 180, 180)  # 灰色也能达到亮度要求
        self.assertIsNone(self.read())
        wing[:] = (106, 165, 205)
        left = self.frame[972:1004, 1520:1580]
        left[:] = (106, 110, 120)
        self.assertEqual(self.read(), ('续订客房', (1742, 988)))
        left[:] = (106, 111, 120)
        self.assertIsNone(self.read())

    def test_normal_difficulty_text_keeps_the_renewal_limits(self):
        self.renewal()
        for white in ((231, 250, 255), (225, 244, 248)):
            with self.subTest(white=white):
                self.frame[950:970, 90:150] = white
                wing = self.frame[972:1004, 1792:1832]
                wing[:] = (114, 155, 200)
                self.assertIsNone(self.read())
                wing[:] = (115, 154, 200)
                self.assertIsNone(self.read())
                wing[:] = (115, 155, 200)
                self.assertEqual(self.read(), ('续订客房', (1742, 988)))
                wing[:] = (160, 170, 168)
                self.assertIsNone(self.read())
                wing[:] = (160, 170, 169)
                self.assertEqual(self.read(), ('续订客房', (1742, 988)))
                self.frame[972:1004, 1520:1580] = 111
                self.assertIsNone(self.read())
                self.frame[972:1004, 1520:1580] = 110
                self.assertEqual(self.read(), ('续订客房', (1742, 988)))

    def test_dim_renewal_needs_both_gold_wings_and_the_dark_exit(self):
        self.renewal()
        self.frame[950:970, 90:150] = 244
        self.frame[972:1004, 1792:1832] = (140, 187, 212)
        self.frame = (self.frame * .7).astype(np.uint8)
        self.assertEqual(self.read(), ('续订客房', (1742, 988)))
        self.frame[972:1004, 1520:1580] = 95
        self.assertIsNone(self.read())
        self.frame[972:1004, 1520:1580] = 28
        self.frame[972:1004, 1792:1832] = 130
        self.assertIsNone(self.read())
        self.frame[972:1004, 1792:1832] = (84, 131, 148)
        self.assertIsNone(self.read())
        self.frame[972:1004, 1792:1832] = (98, 131, 148)
        self.frame[950:970, 90:150] = 244
        self.assertIsNone(self.read())

    def test_renewal_with_an_extra_letter_needs_both_button_names(self):
        self.renewal()
        wide = (1635, 953, 1850, 1026)
        left, right = (1439, 960, 1592, 1016), (1648, 960, 1832, 1016)
        self.words.update({wide: '续订客房H', left: '终止并结算', right: '续订客房'})
        self.assertEqual(self.read(), ('续订客房', (1742, 988)))
        for box, text in ((wide, '续订客房60'), (wide, ''), (left, ''), (right, '确认')):
            with patch.dict(self.words, {box: text}):
                self.assertIsNone(self.read())
