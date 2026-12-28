"""红藤六角色入口、0/3 首关、锁定拦截、同角色续局与进行中归属回归测试。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.modules import vine, vine_roles


ROLE_RULES = {
    1: '开局时，额外获得10则秘密线索',
    2: '可收买知情者的数量上限+1，每回合出牌次数-1',
    3: '开局时，牌组中没有人物传闻',
    4: '回合结束时，根据剩余出牌与弃牌次数，获得对应数量的秘密线索；不再获得额外线索',
    5: '手牌上限+2，可收买知情者的数量上限-1',
    6: '开局时，牌组中有26张月亮牌和26张羽毛牌',
}


class VineRolesEntryFixTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((1080, 1920, 3), 220, dtype=np.uint8)
        self.task = NS(ocr=Mock(return_value=[]))

    def _hit(self, marks):
        def hit(key, *args, threshold=.90):
            val = marks.get(key)
            if val is None:
                return None
            point, score = val if isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], tuple) else (val, 1.0)
            return point if score >= threshold else None
        return hit

    def _read(self, player, marks, texts):
        with patch.object(vine, '_text', side_effect=lambda f, t, box: texts.get(box, '')):
            return player.step(self.frame, self.task, self._hit(marks))

    def test_all_six_unlocked_roles_enter_by_their_own_rules_including_zero_of_three(self):
        marks = {'vine_title': (158, 63), 'vine_challenge': (1680, 940)}
        for role_id, rules in ROLE_RULES.items():
            total = vine_roles.ROLES[role_id][1]
            texts = {
                vine.CAROUSEL_RULE_BOX: rules,
                (1500, 972, 1840, 1016): f'已通关 0/{total}',
            }
            player = vine.Player()
            state = self._read(player, marks, texts)
            self.assertEqual(state['page'], 'challenge')
            self.assertEqual(state['click'], (1680, 940))
            self.assertEqual(state['chapter'], (role_id, total))
            self.assertEqual(state['chapter_progress'], (0, total))
            self.assertTrue(state['role_unlocked'])
            self.assertIsNone(state['ongoing_run'])
            self.assertEqual(state['label'], '挑战' + vine_roles.ROLES[role_id][0])

            # 后续已解锁角色（2..6）即使 0/3，也能进入关卡页首关（开始竞秘）
            player.after_click(state)
            if role_id == 1:
                stage_marks = {
                    'vine_stage_title': (154, 64),
                    'vine_stage_rose': (585, 870),
                    'vine_stage_rules': (1512, 194),
                    'vine_stage_begin': (1668, 988),
                }
            else:
                stage_marks = {
                    'vine_stage_title': (154, 64),
                    'vine_stage_rules': ((1506, 270), 0.94),
                    'vine_stage_begin': (1668, 988),
                }
            stage_texts = {
                vine.STAGE_RULE_BOX: rules,
                (1464, 255, 1565, 285): '房间效果',
            }
            stage_state = self._read(player, stage_marks, stage_texts)
            self.assertEqual(stage_state['page'], 'stage')
            self.assertEqual(stage_state['label'], '开始竞秘')
            self.assertEqual(stage_state['click'], (1668, 988))

    def test_locked_roles_never_enter_by_dim_button_or_unlock_hint(self):
        marks = {'vine_title': (158, 63), 'vine_challenge': (1680, 940)}
        for role_id in (2, 3, 4, 5, 6):
            # 1) 按钮亮但文字为解锁条件
            texts = {
                vine.CAROUSEL_RULE_BOX: ROLE_RULES[role_id],
                (1500, 972, 1840, 1016): '知名度8级且通关红蔷薇难度Ⅴ',
            }
            state = self._read(vine.Player(), marks, texts)
            self.assertEqual(state['page'], 'stuck')
            self.assertNotIn('click', state)
            self.assertFalse(state['role_unlocked'])
            self.assertIn('尚未解锁', state['label'])

        # 2) 按钮灰暗但进度正常：不点；没有解锁条件文字，只报按钮未确认，不报未解锁（#61）
        self.frame[916:965, 1521:1828] = 45
        texts = {
            vine.CAROUSEL_RULE_BOX: ROLE_RULES[2],
            (1500, 972, 1840, 1016): '已通关 0/3',
        }
        state = self._read(vine.Player(), marks, texts)
        self.assertEqual(state['page'], 'unknown')
        self.assertNotIn('click', state)
        self.assertEqual(state['unconfirmed'], '按钮')

    def test_selected_status_without_printed_name_proves_role_but_is_not_chapter_progress(self):
        """左侧角色规则和挑战按钮归属的进度行来自同一帧；不依赖进程记忆。"""
        marks = {'vine_title': (158, 63), 'vine_challenge': (1680, 940)}
        texts = {
            vine.CAROUSEL_RULE_BOX: ROLE_RULES[2],
            (1500, 972, 1840, 1016): '进行中：难度|12/12',
        }
        state = self._read(vine.Player(), marks, texts)
        self.assertEqual(state['page'], 'challenge')
        self.assertEqual(state['click'], (1680, 940))
        self.assertTrue(state['resuming'])
        self.assertEqual(state['chapter'], (2, 3))
        self.assertTrue(state['role_unlocked'])
        # 绝不能把 12/12 当成阿芙的关卡进度
        self.assertIsNone(state['chapter_progress'])
        self.assertEqual(state['ongoing_run']['difficulty'], 'I')
        self.assertEqual(state['ongoing_run']['round'], (12, 12))
        self.assertEqual(state['ongoing_run']['owner_role'], 2)
        self.assertIn('阿芙', state['label'])
        bare = vine_roles.assess_carousel(2, texts[(1500, 972, 1840, 1016)], unlocked=True)
        self.assertEqual(bare['action'], 'owner_unknown')
        texts[(1500, 972, 1840, 1016)] = '进行中：难度12/12'
        state = self._read(vine.Player(), marks, texts)
        self.assertTrue(state['resuming'])
        self.assertIsNone(state['ongoing_run']['difficulty'])
        self.assertEqual(state['ongoing_run']['round'], (12, 12))

    def test_after_resume_navigation_never_dispatches_begin_as_fallback(self):
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(2, 3), resuming=True))
        marks = {'vine_stage_title': (154, 64), 'vine_stage_begin': (1668, 988)}
        texts = {vine.STAGE_RULE_BOX: ROLE_RULES[2], (1464, 255, 1565, 285): '房间效果'}
        state = self._read(player, marks, texts)
        self.assertEqual(state, {'page': 'unknown'})

    def test_ongoing_run_owner_mismatch_stops_safely_without_clicking_or_abandoning(self):
        marks = {'vine_title': (158, 63), 'vine_challenge': (1680, 940)}
        player = vine.Player()
        player.ongoing_owner = 1  # 已确认进行中牌局属于红蔷薇
        texts = {
            vine.CAROUSEL_RULE_BOX: ROLE_RULES[2],  # 当前却选中了阿芙
            (1500, 972, 1840, 1016): '进行中：难度 I 12/12',
        }
        state = self._read(player, marks, texts)
        self.assertEqual(state['page'], 'stuck')
        self.assertNotIn('click', state)
        self.assertIsNone(state['chapter_progress'])
        self.assertEqual(state['ongoing_run']['owner_role'], 1)
        self.assertIn('阿芙', state['label'])
        self.assertIn('红蔷薇', state['label'])
        self.assertIn('不一致', state['label'])
        self.assertIn('不盲点', state['label'])

    def test_same_role_ongoing_run_resumes_on_carousel_and_stage(self):
        marks = {'vine_title': (158, 63), 'vine_challenge': (1680, 940)}
        player = vine.Player()
        player.ongoing_owner = 2  # 已确认旧局属于当前选中的阿芙
        texts = {
            vine.CAROUSEL_RULE_BOX: ROLE_RULES[2],
            (1500, 972, 1840, 1016): '进行中：难度 I 12/12',
        }
        state = self._read(player, marks, texts)
        self.assertEqual(state['page'], 'challenge')
        self.assertTrue(state['resuming'])
        self.assertIsNone(state['chapter_progress'])
        self.assertEqual(state['click'], (1680, 940))
        self.assertEqual(state['chapter'], (2, 3))
        self.assertEqual(state['ongoing_run']['owner_role'], 2)

        # 关卡选择页：角色 2..6 即使 stage_rules 模板偏弱，只要 OCR 读到「房间效果」+ 进度/提前结算/继续游戏，即可续局
        player.after_click(state)
        stage_marks = {
            'vine_stage_title': (154, 64),
            'vine_stage_rules': ((1506, 270), 0.48),
            'vine_stage_progress': (1645, 920),
            'vine_stage_finish': (1557, 988),
            'vine_stage_resume': (1777, 988),
        }
        stage_texts = {
            vine.STAGE_RULE_BOX: ROLE_RULES[2],
            (1464, 255, 1565, 285): '房间效果',
        }
        stage_state = self._read(player, stage_marks, stage_texts)
        self.assertEqual(stage_state['page'], 'stage')
        self.assertEqual(stage_state['label'], '继续游戏')
        self.assertEqual(stage_state['click'], (1777, 988))
        self.assertEqual(stage_state['chapter'], (2, 3))

    def _resume(self, role=2, difficulty=None, point=(1680, 940), raw='进行中：难度12/12'):
        name, total, _ = vine_roles.ROLES[role]
        return dict(page='challenge', label='继续'+name+'旧局', chapter=(role, total),
                    click=point, resuming=True, role_unlocked=True, chapter_progress=None,
                    ongoing_run=dict(owner_role=role, round=(12, 12), difficulty=difficulty, raw=raw))

    def test_hover_compares_run_identity_not_ocr_string_or_one_pixel(self):
        before = self._resume()
        hovered = self._resume(difficulty='I', point=(1681, 940), raw='进行中：难度|12/12')
        self.assertTrue(vine_roles.same_entry_action(before, hovered))
        self.assertFalse(vine_roles.same_entry_action(hovered, self._resume(difficulty='II')))
        self.assertFalse(vine_roles.same_entry_action(before, self._resume(role=3)))
        self.assertFalse(vine_roles.same_entry_action(before, self._resume(point=(1700, 940))))
        self.assertFalse(vine_roles.same_entry_action(before, dict(page='unknown')))
        different_round = self._resume()
        different_round['ongoing_run']['round'] = (11, 12)
        self.assertFalse(vine_roles.same_entry_action(before, different_round))

    def test_role_switch_lands_on_successor_with_ongoing_run(self):
        flow=vine_roles.RoleAdvance()
        flow.dispatch((1, 8), 0)
        self.assertIsNone(flow.observe(self._resume()))
        self.assertEqual(flow.observe(self._resume(difficulty='I')), (2, 3))

    def test_auto_role_switch_only_runs_when_option_enabled(self):
        win = NS(hwnd=12)
        executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
        clicks = []

        def click(key, pt, guard):
            guard()
            native.point = pt
            guard()
            clicks.append((key, pt))
            native.point = None

        native = NS(hwnd_window=win, target=12, size=(1920, 1080), point=None,
                    check=Mock(), click_client=Mock(side_effect=click))
        done_role = dict(page='challenge', label='挑战阿芙', chapter=(2, 3),
                         chapter_progress=(3, 3), click=(1680, 940), ongoing_run=None)
        stop = dict(page='stuck', label='测试结束')
        stream = iter([done_role, done_role, done_role, stop])

        def make_player():
            p = vine.Player()
            p.step = Mock(side_effect=lambda *a: next(stream, stop))
            return p

        def next_frame():
            executor._last_frame_time += 1
            return np.zeros((1080, 1920, 3), np.uint8)

        task = NS(
            executor=executor,
            next_frame=next_frame,
            config={'领取次数': 0, '当前关为末关': False, '通关后进入下一关': True,
                    '末关额外次数': 0, '总超时（秒）': 60,
                    vine_roles.AUTO_ROLE_OPTION: False},
            ocr=Mock(return_value=[]),
            sleep=Mock(),
            info_set=Mock(),
        )
        journal = NS(assert_clear=Mock(), begin=Mock(), has_pending=Mock(return_value=False))
        with acquire_window_lease() as lease, \
                patch('src.daily_flow.modules.vine_roles.next_role_arrow', return_value=(1848, 533)):
            run_activity(task, native, lease, journal, 'vine', make_player, ())
        # 未开启自动切角色时，绝不点击右箭头换人，直接按当前选中的已解锁角色进入
        self.assertEqual(clicks, [('activity_challenge', (1680, 940))])


if __name__ == '__main__':
    unittest.main()
