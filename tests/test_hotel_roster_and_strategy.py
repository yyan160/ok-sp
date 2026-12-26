"""旅馆选人排位（hotel_roster）与角色驱动三选一策略（hotel_catalog / hotel_strategy）离线单测。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.char_catalog import BY_SLUG
from src.daily_flow.char_recog import (
    HOTEL_CLEAR_BUTTON,
    HOTEL_REGISTER_BUTTON,
    HOTEL_SLOT_CENTERS,
    ROSTER_COLS,
    ROSTER_ROWS,
    CharacterRecognizer,
    TeamState,
)
from src.daily_flow.modules import hotel, hotel_cards, hotel_roster, hotel_special, hotel_strategy
from src.daily_flow.modules.hotel_catalog import (
    CATALYSTS,
    CURIOS,
    PRIVILEGE_CARDS,
    exact_item,
    resolve_catalyst,
    resolve_curio,
    resolve_privilege_card,
)


def _draw_empty_slot(frame, cx, cy):
    cv2.circle(frame, (cx, cy), 42, (200, 200, 200), 2)
    cv2.line(frame, (cx - 12, cy), (cx + 12, cy), (235, 235, 235), 3)
    cv2.line(frame, (cx, cy - 12), (cx, cy + 12), (235, 235, 235), 3)


def _draw_focus_arrow(frame, cx, cy):
    # 在圆槽正上方 y=cy-58..cy-48 画亮金色向下小箭头
    pts = np.array([[cx - 9, cy - 58], [cx + 9, cy - 58], [cx, cy - 48]], dtype=np.int32)
    cv2.fillPoly(frame, [pts], (185, 230, 245))


def _make_roster_frame(recog: CharacterRecognizer, roster_slugs, filled_slots=(), *, focused=None, register_ready=False):
    frame = np.full((1080, 1920, 3), 14, dtype=np.uint8)
    for idx, slug in enumerate(roster_slugs):
        r, c = divmod(idx, 4)
        x0, y0 = ROSTER_COLS[c], ROSTER_ROWS[r]
        av = cv2.resize(recog.avatars[slug], (100, 100))
        frame[y0 + 13:y0 + 113, x0 + 16:x0 + 116] = av
        el = cv2.resize(recog.elements[BY_SLUG[slug].element], (26, 26))
        frame[y0 + 4:y0 + 30, x0 + 4:x0 + 30] = el

    filled_map = dict(filled_slots)
    for idx, (cx, cy) in enumerate(HOTEL_SLOT_CENTERS):
        if idx in filled_map:
            av = cv2.resize(recog.avatars[filled_map[idx]], (68, 68))
            frame[cy - 34:cy + 34, cx - 34:cx + 34] = av
        else:
            _draw_empty_slot(frame, cx, cy)

    if focused is not None:
        cx, cy = HOTEL_SLOT_CENTERS[focused]
        _draw_focus_arrow(frame, cx, cy)

    if register_ready:
        for x0, y0, x1, y1 in hotel_roster.REGISTER_WINGS:
            frame[y0:y1, x0:x1] = (145, 205, 235)
    return frame


class HotelCatalogAndStrategyTests(unittest.TestCase):
    def test_catalog_completeness_and_fuzzy_lookup(self):
        self.assertEqual(len(CATALYSTS), 78)
        self.assertEqual(len(PRIVILEGE_CARDS), 140)
        self.assertEqual(len(CURIOS), 28)
        self.assertEqual(resolve_catalyst('发烟硫').element, 'ignis')
        self.assertEqual(resolve_catalyst('熔融硫').tier, 2)
        self.assertEqual(resolve_privilege_card('火海流淌').exclusive_char, 'cinderella')
        self.assertEqual(resolve_privilege_card('猎鹿时节').exclusive_char, 'detective-muninn')
        self.assertEqual(resolve_curio('双重灼烧').rarity, 4)
        # OCR 夹杂噪音或单字误差容错
        self.assertEqual(resolve_privilege_card('【火海流淌】').name, '火海流淌')
        self.assertEqual(resolve_curio('贪婪之口!').name, '贪婪之口')

    def test_current_privilege_names_and_exact_ocr(self):
        for name in ('爵士大调', '双重升华', '摸奖轮盘', '满载而归', '快马加鞭', '开幕礼花'):
            self.assertEqual(exact_item('礼宾卡', name).name, name)
        for shown, canonical in (
                ('烧录唱片', '刻录唱片'), ('齿轮啮合', '齿轮咬合'), ('默默成长', '隐秘的成长'),
                ('多工作业', '多线程工作'), ('转动扳手', '拧动扳手'),
                ('【手 抄本･直击】', '手抄本·直击')):
            self.assertEqual(exact_item('礼宾卡', shown).name, canonical)
        self.assertIsNone(exact_item('礼宾卡', '手抄本·直记'))
        self.assertIsNone(exact_item('礼宾卡', '详情刻录唱片'))

    def test_current_card_name_is_ranked_not_treated_as_an_unknown(self):
        team = TeamState('cinderella', ('cinderella',), 'hotel_slots', .95)
        choice = hotel_strategy.choose_card_index('礼宾卡', ('刻录唱片','午后秘话','玻璃人偶'), team)
        self.assertEqual((choice.index, choice.matched_name), (0, '刻录唱片'))
        self.assertGreater(choice.scores[0], choice.scores[1])

    def test_strategy_prefers_active_character_element_and_exclusive_cards(self):
        cindy_team = TeamState(
            active='cinderella',
            members=('cinderella', 'tinsley', 'cynthia-ii', 'firtho'),
            source='hotel_slots',
            confidence=0.92,
        )
        # 灰姑娘（燃烧/高频/直伤）应优先选「发烟硫」(左卡 0) 而非「寒水方」(凝结低频) /「焦化铜」(电激破韧)
        c1 = hotel_strategy.choose_card_index('催化剂', ('发烟硫', '寒水方', '焦化铜'), team=cindy_team)
        self.assertTrue(c1.used_strategy)
        self.assertEqual(c1.index, 0)

        # 礼宾卡含主控专属「火海流淌」(右卡 2) 压倒普通卡和其他未上阵角色专属卡「再看一次烟火」
        p1 = hotel_strategy.choose_card_index('礼宾卡', ('再看一次烟火', '午后秘话', '火海流淌'), team=cindy_team)
        self.assertTrue(p1.used_strategy)
        self.assertEqual(p1.index, 2)

        # 负面纪念品（左卡「下行债券」）必须被规避，转选右卡「双重灼烧」
        m1 = hotel_strategy.choose_card_index('纪念品', ('下行债券', '贪婪之口', '双重灼烧'), team=cindy_team)
        self.assertTrue(m1.used_strategy)
        self.assertEqual(m1.index, 2)

    def test_repeated_picks_have_diminishing_returns(self):
        def bonus(count):
            return hotel_strategy.build_profile(None, picked_tags=['高频'] * count).tag_weights['高频']
        self.assertEqual(tuple(bonus(n) for n in (1, 2, 3, 20)), (2.0, 3.0, 3.5, 3.5))

    def test_unread_titles_are_not_ranked_as_neutral_picks(self):
        choice = hotel_strategy.choose_card_index('纪念品', ('下行债券', '下行某券', '损坏的时间'))
        self.assertEqual(choice.index, 2)
        self.assertEqual(choice.matched_name, '损坏的时间')
        choice = hotel_strategy.choose_card_index('纪念品', ('未识别', '下行债券', '未读出'))
        self.assertEqual(choice.index, 0)
        self.assertFalse(choice.used_strategy)

    def test_selection_history_matches_card_type_and_slot_once(self):
        task = SimpleNamespace()
        names = ('发烟硫', '寒水方', '焦化铜')
        hotel_strategy.remember_selection(task, '催化剂', 506, names, 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 960)), ())
        hotel_strategy.remember_selection(task, '催化剂', 506, names, 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ('高频', '直伤'))
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ())
        hotel_strategy.remember_selection(task, '催化剂', 506, ('发烟硫', '', '焦化铜'), 0)
        self.assertEqual(hotel_strategy.consume_selection_tags(task, ('催化剂', 506)), ())

    def test_unknown_names_fallback_to_default_slot(self):
        c = hotel_strategy.choose_card_index('催化剂', ('未知A', '未知B', '未知C'))
        self.assertFalse(c.used_strategy)
        self.assertEqual(c.index, 1)
        m = hotel_strategy.choose_card_index('纪念品', ('未知A', '未知B', '未知C'))
        self.assertFalse(m.used_strategy)
        self.assertEqual(m.index, 0)


class HotelRosterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recog = CharacterRecognizer()
        cls.roster_slugs = [
            'cinderella', 'tinsley', 'detective-muninn', 'cynthia-ii',
            'cordelia', 'gratia', 'firtho', 'morgane',
        ]

    def setUp(self):
        self.task = SimpleNamespace(ocr=Mock(), config={}, info_set=Mock())
        self.ocr_map = {
            hotel_roster.ROSTER_HEADER_BOX: ('选择角色',),
            hotel_roster.LEAD_LABEL_BOX: ('主控角色',),
            hotel_roster.REGISTER_LABEL_BOX: ('登记入住',),
        }
        self.enterContext(
            patch.object(hotel_roster, '_read', side_effect=lambda _f, _t, *box: self.ocr_map.get(box, ()))
        )

    def test_roster_can_be_off_and_a_typed_lineup_needs_avatars(self):
        frame = _make_roster_frame(self.recog, self.roster_slugs, focused=0)
        self.assertIsNone(hotel_roster.roster_action(frame, self.task, recognizer=self.recog))
        self.task.config.update({hotel_roster.CFG_AUTO_ROSTER: True, hotel_roster.CFG_LINEUP: '灰姑娘,汀思黎'})
        decision = hotel_roster.roster_action(frame, self.task, recognizer=SimpleNamespace(avatars={}))
        self.assertEqual(decision.status, 'unavailable')
        self.assertIsNone(decision.action)

    def test_step_by_step_placement_focus_and_verification(self):
        desired = ['灰姑娘', '汀思黎', '馨西亚二世', '法索']
        # 1. 空槽 + 焦点在 1 号槽 → 选 1 号位灰姑娘卡片
        unknown = _make_roster_frame(self.recog, self.roster_slugs)
        for arrows in ((), (0, 1)):
            for i in arrows:
                _draw_focus_arrow(unknown, *HOTEL_SLOT_CENTERS[i])
            blocked = hotel_roster.plan_roster_step(unknown, self.task, recognizer=self.recog, desired=desired)
            self.assertEqual(blocked.status, 'blocked')
            self.assertIsNone(blocked.action)
        f0 = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=(), focused=0)
        d0 = hotel_roster.plan_roster_step(f0, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(d0.status, 'select_card')
        self.assertEqual(d0.action[0], '上阵1号位灰姑娘')

        # 2. 1 号位已上阵灰姑娘，但焦点跑到 3 号槽 → 先把焦点切回 2 号槽
        f1_wrong_focus = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=((0, 'cinderella'),), focused=2)
        d1 = hotel_roster.plan_roster_step(f1_wrong_focus, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(d1.status, 'focus_slot')
        self.assertEqual(d1.action, ('选中2号槽位', HOTEL_SLOT_CENTERS[1]))

        # 3. 1 号位放错了角色（侦探而非灰姑娘）→ 点清空按钮重置
        f_wrong = _make_roster_frame(self.recog, self.roster_slugs, filled_slots=((0, 'detective-muninn'),), focused=1)
        dw = hotel_roster.plan_roster_step(f_wrong, self.task, recognizer=self.recog, desired=desired)
        self.assertEqual(dw.status, 'clear_slots')
        self.assertEqual(dw.action, ('清空编队', HOTEL_CLEAR_BUTTON))

        # 4. 4 槽全部核验到位 + 登记按钮激活 → 返回完整 TeamState 与登记动作
        f_done = _make_roster_frame(
            self.recog,
            self.roster_slugs,
            filled_slots=((0, 'cinderella'), (1, 'tinsley'), (2, 'cynthia-ii'), (3, 'firtho')),
            register_ready=True,
        )
        dd = hotel_roster.plan_roster_step(f_done, self.task, recognizer=self.recog, desired=desired, auto_register=True)
        self.assertEqual(dd.status, 'register')
        self.assertEqual(dd.action, ('选人登记入住', HOTEL_REGISTER_BUTTON))
        self.assertIsNotNone(dd.team)
        self.assertEqual(dd.team.active, 'cinderella')
        self.assertEqual(dd.team.members, ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'))

        # 5. 关闭自动登记 → 返回 ready（给外部脚本接管）
        dd_hold = hotel_roster.plan_roster_step(f_done, self.task, recognizer=self.recog, desired=desired, auto_register=False)
        self.assertEqual(dd_hold.status, 'ready')
        self.assertIsNone(dd_hold.action)
        self.assertEqual(dd_hold.team.active, 'cinderella')

    def test_strict_desired_blocks_on_missing_character(self):
        f0 = _make_roster_frame(self.recog, self.roster_slugs)
        d = hotel_roster.plan_roster_step(f0, self.task, recognizer=self.recog, desired=['雷可司', '灰姑娘'], strict_desired=True)
        self.assertEqual(d.status, 'blocked')
        self.assertEqual(d.missing, ('雷可司',))


class HotelSmartSouvenirAndFlowIntegrationTests(unittest.TestCase):
    def test_smart_souvenir_avoids_negative_left_card_and_confirms_right_card(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        for x, _ in hotel_special.SOUVENIR_CENTERS:
            frame[780:800, x - 4:x + 4] = 230
            frame[530:630, x - 100:x + 100] = 200
        labels = {
            hotel_special.ROOM_TITLE: ('纪念品选择',),
            (1345, 29, 1479, 87): ('查看纪念品',),
            hotel_special.CHOICE_LABEL: ('确认',),
            (516 - 126, 390, 516 + 126, 485): ('下行债券',),
            (965 - 126, 390, 965 + 126, 485): ('贪婪之口',),
            (1413 - 126, 390, 1413 + 126, 485): ('双重灼烧',),
        }
        task = SimpleNamespace(
            ocr=Mock(),
            config={hotel_strategy.CFG_SMART_CARDS: True},
            info_set=Mock(),
            _hotel_team=TeamState('cinderella', ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'), 'hotel_slots', 0.9),
        )
        with patch.object(hotel_special, '_read', side_effect=lambda _f, _t, *r: labels.get(r, ())):
            self.assertEqual(hotel_special.free_souvenir(frame, task), ('选择纪念品', (1413, 580)))
            task.config[hotel_strategy.CFG_SMART_CARDS] = False
            self.assertEqual(hotel_special.free_souvenir(frame, task), ('选择纪念品', (516, 580)))
            # 点亮右卡边缘 + 金色 F 确认
            for x in (1237, 1577):
                frame[270:403, x:x + 9] = 235
            frame[960:1016, 1580:1848] = (190, 220, 240)
            frame[976:1000, 1679:1699] = 28
            labels[hotel_special.CHOICE_LABEL] = ('F', '确认')
            self.assertEqual(hotel_special.free_souvenir(frame, task, selected_x=1413),
                             ('确认纪念品', hotel_special.CHOICE_CONFIRM))

    def test_run_hotel_performs_roster_selection_and_passes_team_to_card_scoring(self):
        self._run_roster('最低')

    def test_unconfirmed_highest_difficulty_stops_before_roster_input(self):
        for mode in ('最高', '最高-X'):
            self._run_roster(mode)

    def _run_roster(self, mode):
        team = TeamState('cinderella', ('cinderella', 'tinsley', 'cynthia-ii', 'firtho'), 'hotel_slots', 0.95)
        decisions = {
            'roster1': hotel_roster.RosterDecision(True, 'select_card', ('上阵1号位灰姑娘', (106, 185)), reason='上阵1号位'),
            'roster_done': hotel_roster.RosterDecision(True, 'register', ('选人登记入住', HOTEL_REGISTER_BUTTON), team=team, reason='完成'),
        }
        scenes = [('roster1', None, None)] * 5 + [('roster_done', None, None)] * 5 + [('paid', (1, 8), 'I')] * 4
        frames = iter(scenes)
        now = [0.0]
        actions = []
        window = SimpleNamespace(hwnd=21)
        task = SimpleNamespace(
            config={'旅馆难度': mode, hotel_roster.CFG_AUTO_ROSTER: True, hotel_roster.CFG_AUTO_REGISTER: True},
            executor=SimpleNamespace(feature_set=object(), method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: next(frames, ('paid', (1, 8), 'I')),
            sleep=lambda n: now.__setitem__(0, now[0] + n),
            check_exit_policy=lambda: None,
            info_set=Mock(),
        )
        native = SimpleNamespace(
            size=(1920, 1080), hwnd_window=window, target=21, check=lambda: None,
            send_reward_esc=lambda guard: actions.append('esc'),
            hotel_scroll=lambda guard, n, v: 0,
            click_client=lambda label, pt, guard: (guard(), actions.append(label)),
            activity_keys=lambda keys, sec, guard, release_when=None: actions.append(keys[0]),
        )
        lease = SimpleNamespace(assert_valid=lambda: None)
        journal = SimpleNamespace(assert_clear=lambda: None)
        with (
            patch.object(hotel, 'FrameGate', return_value=SimpleNamespace(accept=lambda f, *a, **kw: f)),
            patch.object(hotel, 'monotonic', side_effect=lambda: now[0]),
            patch.object(hotel, 'check_key_runtime'),
            patch.object(hotel.hotel_fight, 'RoomPlayer', return_value=SimpleNamespace(step=lambda *a: {'page': 'unknown'})),
            patch.object(hotel.fight_icon, 'visible', return_value=False),
            patch.object(hotel.hotel_roster, 'roster_action', side_effect=lambda f, *a, **kw: decisions.get(f[0])),
            patch.object(hotel.hotel_entry, 'entry_action', return_value=None),
            patch.object(hotel.hotel_door, 'room_evidence', side_effect=lambda f, *a: f[1:]),
            patch.object(hotel.hotel_special, 'stop_reason', side_effect=lambda f, *a: '停止' if f[0] == 'paid' else None),
        ):
            msg = hotel.run_hotel(task, native, lease, journal)
        if mode != '最低':
            self.assertIn('最高', msg)
            self.assertEqual(actions, [])
            return
        self.assertEqual(msg, '停止')
        self.assertEqual(actions, ['hotel_上阵1号位灰姑娘', 'hotel_选人登记入住'])
        self.assertEqual(task._hotel_team, team)


if __name__ == '__main__':
    unittest.main()
