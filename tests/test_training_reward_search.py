"""历练战后补找：同一场共享预算、左右镜像与停手条件（合成轨迹，无游戏账号）。"""
import unittest

try:
    from src.daily_flow.modules import training_run as tr
    from src.daily_flow.modules import training_reward_search as rs
    from tests import training_search_sim as sim
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None

KEYS = {'w', 'a', 'd', 'f'}


@unittest.skipIf(tr is None, '需要 NumPy')
class RewardSearchTrajectoryTest(unittest.TestCase):
    def run_named(self, name):
        traj = next(t for t in sim.TRAJECTORIES + sim._negatives(tr) if t.name == name)
        return sim.run(tr, traj)

    def mirrored(self, stem):
        return [(side, self.run_named(f'{stem}（{label}）')) for side, label in (('right', '右'), ('left', '左'))]

    def test_first_and_retreat_search_share_one_cap_per_battle(self):
        # 原实现：首次搜索 20 次 + 接近中对准 1 次 + 退回搜索另起 24 次 = 45 次，且报告写成 24/24。
        for side, r in self.mirrored('首轮将尽后接近丢标'):
            with self.subTest(side=side):
                self.assertTrue(r['timeout'])
                self.assertLessEqual(r['turns'], rs.TURN_CAP+1)
                self.assertIn(f'实际转向={rs.TURN_CAP}/{rs.TURN_CAP}，对准转向=1', r['error'])
                self.assertIn('轮次=2/', r['error'])
                self.assertIn('末次原因=', r['error'])
                self.assertEqual(r['wrong'], 0)
                self.assertFalse(r['confirm'])

    def test_reduced_turns_on_a_pinned_edge_are_not_no_change(self):
        # 维护者与自动审查在 PR #32 复现：过冲后转幅降到 1/16，屏边提示持续 7 次，第 12 次转到画内。
        for side, r in self.mirrored('过冲缩小转幅后屏边持续'):
            with self.subTest(side=side):
                self.assertTrue(r['found'], r['error'])
                self.assertEqual(r['turns'], 12)
                self.assertEqual(r['wrong'], 0)
                self.assertFalse(r['confirm'])

    def test_budget_counts_edge_no_change_only_for_full_turns(self):
        from src.daily_flow.modules.training_vision import Scene
        for divisor in (2, 4, 8, 16):
            with self.subTest(divisor=divisor):
                budget = rs.SearchBudget()
                for _ in range(rs.STILL_CAP + 2):
                    budget.before_turn(Scene('reward_right_edge'), divisor)
                    budget.after_turn('turned')
                self.assertEqual(budget.stills, 0)
        budget = rs.SearchBudget()
        for _ in range(rs.STILL_CAP):
            budget.before_turn(Scene('reward_right_edge'), 1)
            budget.after_turn('turned')
        budget.before_turn(Scene('reward_right_edge'), 1)
        self.assertEqual(budget.stills, rs.STILL_CAP)

    def test_moving_edge_does_not_stop_before_target_enters_view(self):
        from unittest.mock import patch
        from src.daily_flow.modules.training_reward_vision import observe_reward_marker

        # beta.11 实战锻炼 13:03:53–57 的左侧轨迹。右侧镜像及第七次转动后居中为模拟。
        points = [(268, 456), (260, 492), (262, 484), (264, 470),
                  (268, 454), (276, 432), (292, 406)]

        def observe(world):
            if world.turned >= len(points):
                return tr.Scene('reward_walk', reward_marker=(960, 300))
            x, y = points[world.turned]
            point = (x, y) if side == 'left' else (1920-x, y)

            def hit(key, x1, y1, x2, y2, threshold):
                if key in ('hud_h', 'hud_alt'):
                    return (1, 1)
                if (key in ('training_mark', 'training_reward_side') and y1 == 300
                        and x1 <= point[0] <= x2 and y1 <= point[1] <= y2):
                    return point

            view = observe_reward_marker(None, hit)
            self.assertEqual(view.reward_edge, point)
            self.assertIsNone(view.reward_marker)
            return view

        for side in ('left', 'right'):
            with self.subTest(side=side), patch.object(sim.World, 'truth', observe):
                world = self.world(sim.Trajectory(side, None, recenter_every=2))
                self.assertEqual(world.turned, 7)
                self.assertEqual(world.wrong, 0)
                self.assertEqual([i for i in world.inputs if i in KEYS], ['w'])
                self.assertNotIn('training_confirm', world.inputs)

    def test_edge_jitter_and_outliers_cannot_extend_turn_budget(self):
        for shift in (0, 3, rs.STILL_PX, rs.REREAD_PX + 1):
            with self.subTest(shift=shift):
                budget = rs.SearchBudget()
                for i in range(rs.STILL_CAP + 1):
                    view = tr.Scene('reward_left_edge', reward_edge=(268, 450 + shift * (i % 2)))
                    budget.before_turn(view)
                    if i < rs.STILL_CAP:
                        budget.after_turn('turned')
                self.assertEqual(budget.stills, rs.STILL_CAP)
                self.assertTrue(budget.exhausted())

    def test_next_battle_recounts(self):
        # 两场各需约 22 次扫视；第二场不继承第一场的用量。
        for _ in range(2):
            r = self.run_named('首轮将尽后才出现（右）')
            self.assertTrue(r['found'])
            self.assertGreater(r['turns'], rs.TURN_CAP//2)

    def test_targets_left_right_offscreen_and_brief_loss_hand_off(self):
        for stem in ('初始在{}（画内）', '初始在{}（屏边箭头）', '屏幕外偏{}', '转向后短暂消失（{}）',
                     '转向后较长消失（{}）', '鼠标回中穿插（{}）'):
            for label in ('右', '左'):
                with self.subTest(name=stem.format(label)):
                    r = self.run_named(stem.format(label))
                    self.assertTrue(r['found'], r['error'])
                    self.assertEqual(r['wrong'], 0)
                    self.assertLessEqual(r['turns'], 8)
                    self.assertFalse(r['timeout'])

    def test_marker_lost_before_the_first_move_is_reread(self):
        # 2026-12-25 实机：战后刚确认屏边指引，下一帧没读到就按页面变化停下，奖励没领。
        world = tr.Scene('reward_world')
        for side, bearing in (('right', 2700), ('left', 300)):  # 先向右转一次后，正好落在这一侧屏边
            edge = tr.Scene(f'reward_{side}_edge')
            for name, script in (('补找后丢一帧', [world]*3 + [edge]*2 + [world]),
                                 ('补找后持续丢标', [world]*3 + [edge]*2 + [world]*40),
                                 ('战后首读后丢一帧', [edge]*2 + [world])):
                with self.subTest(side=side, name=name):
                    r = sim.run(tr, sim.Trajectory(name, bearing, script=script))
                    self.assertTrue(r['found'], r['error'])
                    self.assertEqual(r['wrong'], 0)

    def test_mirror_cases_turn_toward_their_own_side(self):
        for stem in ('初始在{}（画内）', '初始在{}（屏边箭头）', '转向后短暂消失（{}）'):
            for side, label in (('right', '右'), ('left', '左')):
                traj = next(t for t in sim.TRAJECTORIES if t.name == stem.format(label))
                with self.subTest(name=traj.name):
                    world = self.world(traj)
                    first = next(i for i in world.inputs if ':' in i)
                    self.assertTrue(first.startswith(side), world.inputs)

    def world(self, traj):
        # 复用 sim.run 的装配，只取输入序列。
        captured = {}
        original = sim.World

        class Spy(original):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                captured['world'] = self
        sim.World = Spy
        try:
            sim.run(tr, traj)
        finally:
            sim.World = original
        return captured['world']

    def test_same_side_arrow_or_frozen_marker_stops_with_reason(self):
        for stem in ('同侧箭头持续不变', '转动后标记原位不变'):
            for side, r in self.mirrored(stem):
                with self.subTest(stem=stem, side=side):
                    self.assertFalse(r['found'])
                    self.assertTrue(r['timeout'])
                    self.assertLessEqual(r['turns'], rs.STILL_CAP)
                    self.assertIn('同侧提示或标记位置不变', r['error'])
                    self.assertIn(f'无变化={rs.STILL_CAP}/{rs.STILL_CAP}', r['error'])
                    self.assertEqual(r['wrong'], 0)

    def test_single_frame_contradiction_and_unknown_send_no_movement(self):
        for name, turns in (('单帧误识别（右）', rs.TURN_CAP), ('方向矛盾（左右交替）', 0), ('未知页面', 0)):
            with self.subTest(name=name):
                world = self.world(next(t for t in sim._negatives(tr) if t.name == name))
                self.assertFalse(KEYS & set(world.inputs))
                self.assertEqual(world.turned, turns)
                self.assertEqual(world.wrong, 0)
        r = self.run_named('方向矛盾（左右交替）')
        self.assertIn('末次原因=相邻两帧奖励方向相反', r['error'])
        self.assertIn(f'用时=24', r['error'])

    def test_battle_reward_page_authorization_and_takeover_stop_search(self):
        for name, message in (('搜索中战斗仍在', '离开战后画面：battle'),
                              ('搜索中出现领奖页', '离开战后画面：single'),
                              ('搜索中撤销授权', '未授权'),
                              ('搜索中角色被接管（暂停）', '暂停')):
            with self.subTest(name=name):
                world = self.world(next(t for t in sim._negatives(tr) if t.name == name))
                self.assertEqual(world.turned, 2)
                self.assertFalse(KEYS & set(world.inputs))
                self.assertNotIn('training_confirm', world.inputs)
                r = self.run_named(name)
                self.assertIn(message, r['error'])
                self.assertFalse(r['timeout'])


@unittest.skipIf(tr is None, '需要 NumPy')
class SearchBudgetTest(unittest.TestCase):
    def test_recenter_is_not_a_turn_and_does_not_double_count_stills(self):
        b = rs.SearchBudget()
        edge = tr.Scene('reward_left_edge')
        b.before_turn(edge)
        b.after_turn('turned')
        b.before_turn(edge)
        self.assertEqual(b.stills, 1)
        b.after_turn('recentered')
        b.before_turn(edge)  # 回中后同一画面再确认，不重复累计
        self.assertEqual((b.turns, b.recovers, b.stills), (1, 1, 1))
        b.after_turn('edge_retry')
        self.assertEqual(b.recovers, 2)
        with self.assertRaisesRegex(RuntimeError, '未确认'):
            b.after_turn(None)

    def test_marker_no_change_only_for_full_steps(self):
        b = rs.SearchBudget()
        far = tr.Scene('reward_right_far', reward_marker=(1500, 300))
        b.before_turn(far)
        b.after_turn('turned', aimed=True)
        b.before_turn(tr.Scene('reward_right_far', reward_marker=(1504, 301)))
        self.assertEqual(b.stills, 1)
        b.before_turn(tr.Scene('reward_right_far', reward_marker=(1440, 300)))
        self.assertEqual(b.stills, 0)
        b.before_turn(far, 2)  # 半步修正可能本就位移很小，不判无变化
        self.assertEqual(b.stills, 0)
        self.assertEqual((b.turns, b.aimed), (0, 1))

    def test_caps_and_reason(self):
        for field, value in (('turns', rs.TURN_CAP), ('recovers', rs.RECOVER_CAP),
                             ('spent', rs.SECONDS_CAP), ('stills', rs.STILL_CAP),
                             ('rounds', rs.ROUND_CAP+1)):
            with self.subTest(field=field):
                b = rs.SearchBudget()
                self.assertIsNone(b.exhausted())
                setattr(b, field, value)
                self.assertIsNotNone(b.exhausted())
        b = rs.SearchBudget()
        for _ in range(rs.ROUND_CAP):
            self.assertIsNone(b.open_round('转向后丢失奖励指引'))
        self.assertIsNotNone(b.open_round('转向后丢失奖励指引'))
        self.assertIn('末次原因=转向后丢失奖励指引，末帧=reward_world', b.summary('reward_world'))

    def test_conflicting_sides(self):
        S = tr.Scene
        self.assertTrue(rs.conflicting(S('reward_left_far'), S('reward_right_small')))
        self.assertFalse(rs.conflicting(S('reward_left_far'), S('reward_left_edge')))
        self.assertFalse(rs.conflicting(S('reward_world'), S('reward_right_small')))


if __name__ == '__main__':
    unittest.main()
