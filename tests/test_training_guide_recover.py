"""历练战后奖励指引由屏边移入画面：转向后原地重读与同场预算（#91，合成时钟回放，无游戏账号）。

序列按任务卡描述的现象合成：右屏边提示下右转 4 次、回中 3 次，末次转向后由屏边变为画内远端。
每次取帧经过真实 FrameGate（新数组、合成时钟严格前进），并按假设的 0.25 秒采集与识别耗时推进时钟，
使转向后 0.64 秒窗口内只取得两帧。该耗时与画面序列均为推测，不是实机结论；输入只核对参数与时机。
"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
import unittest

try:
    import numpy as np
    from src.daily_flow.frame_gate import FrameGate
    from src.daily_flow.journal import ActionJournal
    from src.daily_flow.modules import training_run as tr
    from src.daily_flow.modules import training_reward_search as rs
    from tests.training_approach_sim import driver_accepts
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None

LATENCY = .25            # 合成假设：一次取帧加识别的耗时
TURN_NAMES = {'left', 'right', 'left_small', 'right_small', 'left_edge', 'right_edge', 'left_far', 'right_far'}
REREAD = 1.5            # 与 training_reward_search.REREAD_SECONDS 一致（SteadyTest 核对）
NEAR_PX = 64            # 与 training_reward_search.REREAD_PX 一致：连续确认的标记位移上限
CARD_OUTCOMES = ['turned', 'recentered', 'turned', 'recentered', 'turned', 'recentered', 'turned']


class Handoff(Exception):
    """末次转向后的下一个输入已发出；回放在此结束。"""


def S(page, marker=None):
    return tr.Scene(page, reward_marker=marker)


def near(a, b):
    """测试侧的连续确认：同一页面，标记同时存在且位移不超过 NEAR_PX。"""
    return (a.page == b.page and a.reward_marker is not None and b.reward_marker is not None
            and max(abs(p-q) for p, q in zip(a.reward_marker, b.reward_marker)) <= NEAR_PX)


def flip(view):
    page = view.page.replace('right', '\0').replace('left', 'right').replace('\0', 'left')
    marker = view.reward_marker and (1920-view.reward_marker[0], view.reward_marker[1])
    return replace(view, page=page, reward_marker=marker)


class Replay:
    """phases[k]：第 k 个视角输入（含回中）之后的画面，末项重复。outcomes 依次为各次转向结果。

    末次转向之后的第一个输入即结束回放（stop_after）；该输入照常核对驱动参数。"""

    def __init__(self, phases, outcomes, *, stop_after=None, event=None, mirror=False):
        self.phases = [[flip(v) for v in p] if mirror else list(p) for p in phases]
        self.outcomes = list(outcomes)
        self.stop_after = len(outcomes) if stop_after is None else stop_after
        self.event = event                  # (阶段, 该阶段第 N 帧, 'pause')
        self.now = [100.]
        self.gate = FrameGate()
        self.pre = [tr.Scene('enter', (1675, 987), 240, 4)]*3
        self.reward = False
        self.phase = 0
        self.index = 0
        self.inputs = []                   # (时刻, 输入)
        self.frames = []                   # (时刻, 阶段, 画面)
        self.violations = 0

    def sample(self, reward):
        self.now[0] += LATENCY
        # 真实取帧契约：每次新数组，捕获时间严格前进；重复或过期画面会在此抛出。
        self.gate.accept(np.zeros((1080, 1920, 3), np.uint8), SimpleNamespace(_last_frame_time=self.now[0]))
        if not self.reward:
            view = self.pre.pop(0) if self.pre else tr.Scene('battle')
        else:
            frames = self.phases[min(self.phase, len(self.phases)-1)]
            view = frames[min(self.index, len(frames)-1)]
            self.index += 1
            if self.event and self.event[:2] == (self.phase, self.index):
                self.task.paused = True
        self.frames.append((self.now[0], self.phase if self.reward else None, view))
        return view

    def _input(self, label):
        self.inputs.append((self.now[0], label))
        if self.phase >= self.stop_after:
            raise Handoff(label)

    def turn(self, direction, guard, *, divisor=1):
        if direction not in TURN_NAMES or divisor not in (1, 2, 4, 8, 16):
            self.violations += 1
            raise RuntimeError('历练视角方向、步长或尺寸不明')
        guard()
        self._input(f'{direction}:{divisor}')
        outcome = self.outcomes.pop(0) if self.outcomes else 'turned'
        self.phase += 1
        self.index = 0
        return outcome

    def keys(self, buttons, seconds, guard):
        if not driver_accepts(tuple(buttons), seconds):
            self.violations += 1
            raise RuntimeError('不支持的操作')
        guard()
        self._input(buttons[0])
        self.phase += 1
        self.index = 0

    def click(self, name, point, guard):
        guard()
        if name != 'training_enter':
            raise AssertionError(name)

    def run(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            journal = ActionJournal(root/'pending.json', root/'legacy.txt')
            now = self.now
            self.task = task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE}, info_set=Mock(),
                                               paused=False, sleep=lambda dt: now.__setitem__(0, now[0]+dt))

            def guard():
                if task.paused:
                    raise RuntimeError('F10 紧急停止，停止按键')

            def combat(*args, **kw):
                self.reward = True
                return '模拟战斗结束'
            native = SimpleNamespace(click_client=self.click, activity_keys=self.keys, training_turn=self.turn)
            self.error = None
            self.handoff = None
            with patch.object(tr, 'monotonic', side_effect=lambda: now[0]), \
                    patch.object(tr.combat, 'run_combat', autospec=True, side_effect=combat):
                try:
                    tr.execute(task, native, Mock(), journal, self.sample, guard)
                except Handoff as done:
                    self.handoff = str(done)
                except RuntimeError as exc:
                    self.error = str(exc)
            self.pending = journal.has_pending()
            self.info = [c.args for c in task.info_set.call_args_list]
        return self

    # --- 末次转向之后 ---------------------------------------------------
    def last_turn_time(self):
        return self.inputs[len(CARD_OUTCOMES)-1][0]

    def after(self):
        """末次转向后、下一个输入前的画面。"""
        return [v for _, phase, v in self.frames if phase == len(CARD_OUTCOMES)]


E, F = 'reward_right_edge', 'reward_right_far'
LF = 'reward_left_far'
# 夹具坐标须是 observe_reward_marker 能给出的：画内标记中心 x 约 400–1520（模板宽 45，搜索区 360–1560），
# |dx|≤180 为 walk，180<|dx|<340 为 small，|dx|≥340 为 far。
LEAD = [[S(E)]*2 for _ in CARD_OUTCOMES]     # 战后与前 6 次视角输入后：右屏边提示稳定两帧


@unittest.skipIf(tr is None, '需要 NumPy')
class GuideRecoverReplayTest(unittest.TestCase):
    def replay(self, phases, *, mirror, outcomes=CARD_OUTCOMES, **kw):
        return Replay(phases, outcomes, mirror=mirror, **kw).run()

    def both(self, after_last, **kw):
        """右侧序列与左侧镜像各回放一次。"""
        return [(mirror, self.replay(LEAD + [after_last], mirror=mirror, **kw)) for mirror in (False, True)]

    def assertContract(self, r):
        self.assertEqual(r.violations, 0, r.inputs)
        self.assertFalse(r.pending)
        self.assertNotIn('training_confirm', [i for _, i in r.inputs])

    def assertCardPrefix(self, r, side):
        # 前 7 次视角输入与卡面一致：同侧屏边大转向 4 次（其中 3 次后回中）。
        self.assertEqual([i for _, i in r.inputs[:7]], [f'{side}_edge:1']*7)

    def assertConfirmedBeforeNext(self, r, page):
        """末次转向后，下一个输入之前，至少有连续两帧同一指引且标记相近。"""
        after = r.after()
        self.assertTrue(any(near(a, b) and a.page == page for a, b in zip(after, after[1:])),
                        [v.page for v in after])

    def test_window_after_last_turn_yields_one_new_candidate(self):
        # 前提核对：合成耗时下，0.64 秒窗口只取得两帧，其中远端画内候选只有一帧。
        r = self.replay(LEAD + [[S(E), S(F, (1498, 300)), S(F, (1502, 302))]], mirror=False)
        start = r.last_turn_time()
        window = [v.page for t, phase, v in r.frames if phase == len(CARD_OUTCOMES) and t <= start+.06+.64]
        self.assertEqual(window, [E, F])

    def test_edge_to_frame_single_candidate_rereads_then_turns_toward_confirmed_frame(self):
        # 原实现：窗口结束时末帧为只出现一帧的 reward_*_far，报「未确认目标指引或交互提示」。
        for mirror, r in self.both([S(E), S(F, (1498, 300)), S(F, (1502, 302)), S(F, (1505, 299))]):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertCardPrefix(r, side)
                self.assertEqual(r.handoff, f'{side}_far:1')
                self.assertConfirmedBeforeNext(r, flip(S(F)).page if mirror else F)

    def test_brief_loss_rereads_in_place_without_old_direction_turn(self):
        # 转向后约 2 秒读不到指引，随后在画内重现。
        # 原实现：丢标两帧即开新一轮补找，再两帧丢标就沿旧方向转动，没等指引重现。
        lost = [S('reward_world')]*6 + [S(F, (1500, 300)), S(F, (1496, 303))]
        for mirror, r in self.both(lost):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{side}_far:1')
                self.assertConfirmedBeforeNext(r, flip(S(F)).page if mirror else F)

    def test_edge_flicker_into_frame_waits_for_stable_small_hint(self):
        flicker = [S(E), S(F, (1500, 300)), S(E), S(F, (1470, 300)),
                   S('reward_right_small', (1240, 300)), S('reward_right_small', (1236, 302))]
        for mirror, r in self.both(flicker):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{side}_small:1')
                self.assertConfirmedBeforeNext(r, f'reward_{side}_small')

    def test_one_frame_direction_switch_turns_only_after_new_side_confirms(self):
        switch = [S(F, (1500, 300)), S('reward_left_far', (420, 300)), S('reward_left_far', (424, 298))]
        for mirror, r in self.both(switch):
            with self.subTest(side='左' if mirror else '右'):
                side, other = ('left', 'right') if mirror else ('right', 'left')
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{other}_far:1')   # 不沿旧方向
                self.assertConfirmedBeforeNext(r, f'reward_{other}_far')

    def test_reread_confirmed_side_survives_brief_loss_without_old_direction_turn(self):
        # 独立审查 A1：重读确认反向 left_far 后第三帧丢标。原实现以旧的 right_edge 方向开补找，丢标约 0.5 秒即右转。
        seq = [S(E), S(LF, (420, 300)), S(LF, (422, 300)), S(LF, (424, 300))] + [S('reward_world')]*4 + \
              [S(LF, (426, 300)), S(LF, (428, 301)), S(LF, (428, 301))]
        for mirror, r in self.both(seq):
            with self.subTest(side='左' if mirror else '右'):
                other = 'right' if mirror else 'left'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{other}_far:1')
                after = r.after()
                back = max(i for i, v in enumerate(after) if v.page == 'reward_world')
                self.assertTrue(any(near(a, b) for a, b in zip(after[back+1:], after[back+2:])),
                                [v.page for v in after])

    def test_reread_confirmed_side_long_loss_searches_confirmed_side_after_tolerance(self):
        seq = [S(E), S(LF, (420, 300)), S(LF, (422, 300)), S(LF, (424, 300)), S('reward_world')]
        for mirror, r in self.both(seq):
            with self.subTest(side='左' if mirror else '右'):
                other = 'right' if mirror else 'left'
                self.assertContract(r)
                self.assertIsNotNone(r.handoff, r.error)
                lost_at = next(t for t, phase, v in r.frames
                               if phase == len(CARD_OUTCOMES) and v.page == 'reward_world')
                t, first = r.inputs[len(CARD_OUTCOMES)]
                self.assertTrue(first.startswith(other), r.inputs)   # 不沿旧方向
                self.assertGreaterEqual(t-lost_at, REREAD)

    def test_edge_far_flicker_after_confirmation_keeps_rereading_within_budget(self):
        # 独立审查 C：F,F 确认后第三帧为屏边，原实现落入 3 秒 wait 直接报「未确认历练下一步」。
        flicker = [S(E), S(F, (1500, 300)), S(F, (1500, 300)), S(F, (1502, 300))] + [S(E), S(F, (1500, 300))]*100
        for mirror, r in self.both(flicker):
            with self.subTest(side='左' if mirror else '右'):
                self.assertContract(r)
                self.assertIsNone(r.handoff)
                self.assertEqual(len(r.inputs), len(CARD_OUTCOMES))
                self.assertIn(f'累计补找达到 {rs.SECONDS_CAP:.0f} 秒', r.error)
        settle = [S(E), S(F, (1500, 300)), S(F, (1500, 300)), S(F, (1502, 300)), S(E), S(F, (1500, 300)), S(E),
                  S('reward_right_small', (1240, 300)), S('reward_right_small', (1238, 300))]
        for mirror, r in self.both(settle):
            with self.subTest(case='稳定为小转', side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{side}_small:1')
                self.assertConfirmedBeforeNext(r, f'reward_{side}_small')

    def test_loss_tolerance_counts_from_first_lost_frame(self):
        # 独立审查 B：先闪烁约 2 秒再丢标 4 帧（约 1.3 秒）。原实现从重读开始计时，丢标第 2 帧即转向。
        seq = [S(E), S(F, (1500, 300))]*4 + [S(E)] + [S('reward_world')]*4 + [S(F, (1500, 300)), S(F, (1498, 300))]
        for mirror, r in self.both(seq):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertIsNone(r.error, r.inputs)
                self.assertEqual(r.handoff, f'{side}_far:1')
                self.assertEqual(sum(v.page == 'reward_world' for v in r.after()), 4)
                last = r.after()[-3:]   # 两帧确认加接近流程的第三帧，均为重现的画内远端
                self.assertTrue(all(v.page == f'reward_{side}_far' for v in last), [v.page for v in r.after()])

    def test_third_frame_marker_jump_needs_new_confirmation(self):
        # 独立审查 F：确认 (1310,300) 后第三帧同名标记跳到 (1520,300)，原实现只比页面就转向。
        seq = [S(E), S(F, (1310, 300)), S(F, (1310, 300)), S(F, (1312, 300)), S(F, (1520, 300)), S(F, (1520, 300)),
               S(F, (1518, 300))]
        for mirror, r in self.both(seq):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                self.assertEqual(r.handoff, f'{side}_far:1')
                x = 400 if mirror else 1520
                jumped = [v for v in r.after() if v.reward_marker and abs(v.reward_marker[0]-x) <= 2]
                self.assertGreaterEqual(len(jumped), 3, [v.reward_marker for v in r.after()])

    def test_confirmation_sampled_across_shared_deadline_sends_nothing(self):
        # Codex 审查（PR #96）：重读的取帧在时限前开始、时限后才返回第二帧确认时，原实现仍算确认并继续转向。
        # 标记在两处来回跳若干次后才稳定，扫过确认帧落在同场 24 秒时限前后的各种相位。
        for n in range(33, 39):
            seq = [S(E), S(F, (1310, 300))] + [S(F, (1520, 300)), S(F, (1310, 300))]*n + [S(F, (1310, 300))]*5
            for mirror in (False, True):
                with self.subTest(n=n, side='左' if mirror else '右'):
                    r = self.replay(LEAD + [seq], mirror=mirror)
                    self.assertContract(r)
                    frames = [(t, v) for t, phase, v in r.frames if phase == len(CARD_OUTCOMES)]
                    self.assertGreater(len(frames), 2, r.error)   # 已进入重读
                    start = frames[2][0] - LATENCY        # 窗口取两帧后进入重读；第三帧的取帧开始即重读开始
                    if r.handoff is None:
                        self.assertEqual(len(r.inputs), len(CARD_OUTCOMES))
                        self.assertIn(f'累计补找达到 {rs.SECONDS_CAP:.0f} 秒', r.error)
                        # 时限后不再开始新的取帧（跨时限返回的那一帧之后立即停手）。
                        self.assertLessEqual(frames[-1][0] - start, rs.SECONDS_CAP + LATENCY + 1e-6)
                    else:
                        confirmed_at = frames[-2][0]   # 两帧确认的第二帧（其后为接近流程的第三帧）
                        self.assertLess(confirmed_at - start, rs.SECONDS_CAP, (n, confirmed_at - start))

    def test_jumping_marker_never_confirms_and_stops_within_battle_budget(self):
        # 同名远端提示在相距 210 像素的两处来回跳（都是识别器能给出的远端坐标）：
        # 不算连续确认，原地重读到同场累计时限。
        jump = [S(F, (1310, 300)), S(F, (1520, 300))]*200
        for mirror, r in self.both(jump):
            with self.subTest(side='左' if mirror else '右'):
                self.assertContract(r)
                self.assertIsNone(r.handoff)
                self.assertEqual(len(r.inputs), len(CARD_OUTCOMES))   # 末次转向后无任何输入
                page = flip(S(F)).page if mirror else F
                self.assertIn(f'累计补找达到 {rs.SECONDS_CAP:.0f} 秒', r.error)
                self.assertIn('重读=1', r.error)
                self.assertIn(f'末两帧={page}/{page}', r.error)
                self.assertRegex(r.error, r'用时=2[45]\.\d/24秒')   # 重读用时计入同场累计用时
                self.assertLessEqual(r.now[0]-r.last_turn_time(), rs.SECONDS_CAP+1)

    def test_long_loss_hands_to_bounded_search_after_reread(self):
        for mirror, r in self.both([S('reward_world')]):
            with self.subTest(side='左' if mirror else '右'):
                side = 'left' if mirror else 'right'
                self.assertContract(r)
                after = [(t, i) for t, i in r.inputs[len(CARD_OUTCOMES):]]
                self.assertIsNotNone(r.handoff)
                first = after[0]
                # 至少原地重读 REREAD_SECONDS 后才转动，且沿原方向的有界补找。
                self.assertGreaterEqual(first[0]-r.last_turn_time(), REREAD)
                self.assertTrue(first[1].startswith(side), after)
                self.assertNotIn(first[1].split(':')[0], ('w', 'a', 'd', 'f'))

    def test_long_loss_search_stops_at_shared_cap_with_last_two_frames(self):
        for mirror in (False, True):
            with self.subTest(side='左' if mirror else '右'):
                r = Replay(LEAD + [[S('reward_world')]], CARD_OUTCOMES, mirror=mirror, stop_after=10**6).run()
                self.assertContract(r)
                sweeps = len(r.inputs) - len(CARD_OUTCOMES)
                self.assertTrue(r.error.startswith('原地补找达到上限'), r.error)
                self.assertLessEqual(sweeps, rs.TURN_CAP)
                self.assertIn('末两帧=reward_world/reward_world', r.error)
                self.assertIn('轮次=1/', r.error)
                self.assertIn('重读=1', r.error)

    def test_takeover_or_leaving_during_reread_sends_nothing(self):
        for label, after_last, event, message in (
                ('接管', [S(E), S(F, (1500, 300)), S('reward_world')], (len(CARD_OUTCOMES), 3), '紧急停止'),
                ('离开战后画面', [S(E), S(F, (1500, 300)), S('battle')], None, '离开战后画面：battle')):
            for mirror in (False, True):
                with self.subTest(case=label, side='左' if mirror else '右'):
                    r = self.replay(LEAD + [after_last], mirror=mirror, event=event)
                    self.assertContract(r)
                    self.assertIsNone(r.handoff)
                    self.assertEqual(len(r.inputs), len(CARD_OUTCOMES))
                    self.assertIn(message, r.error)

    def test_static_edge_after_turns_stops_with_reason_and_last_frames(self):
        # 画面静止：每次转向后同侧屏边提示不变。按已有同侧持续规则停手，记录末两帧。
        for mirror in (False, True):
            with self.subTest(side='左' if mirror else '右'):
                r = Replay([[S(E)]], ['turned']*40, mirror=mirror, stop_after=10**6).run()
                self.assertContract(r)
                page = flip(S(E)).page if mirror else E
                self.assertIn('原地补找达到上限', r.error)
                self.assertIn(f'末两帧={page}/{page}', r.error)
                self.assertLessEqual(len(r.inputs), 12 + rs.TURN_CAP)


@unittest.skipIf(tr is None, '需要 NumPy')
class SteadyTest(unittest.TestCase):
    def setUp(self):
        for name in ('steady', 'REREAD_SECONDS', 'REREAD_PX'):
            self.assertTrue(hasattr(rs, name), f'training_reward_search 缺少 {name}')
        self.assertEqual((rs.REREAD_SECONDS, rs.REREAD_PX), (REREAD, NEAR_PX))

    def test_same_page_and_near_marker_only(self):
        self.assertTrue(rs.steady(S(F, (1400, 300)), S(F, (1400+rs.REREAD_PX, 300-rs.REREAD_PX))))
        self.assertFalse(rs.steady(S(F, (1400, 300)), S(F, (1401+rs.REREAD_PX, 300))))
        self.assertFalse(rs.steady(S(F, (1310, 300)), S('reward_right_small', (1290, 300))))
        self.assertTrue(rs.steady(S(F, (1400, 300)), S(F)))     # 缺一帧坐标不判跳位，仍按页面比较
        self.assertTrue(rs.steady(S(E), S(E)))
        self.assertFalse(rs.steady(None, S(E)))

    def test_same_view_rejects_jumping_reward_marker_only(self):
        self.assertTrue(tr._same_view(S(F, (1480, 300)), S(F, (1520, 320))))
        self.assertFalse(tr._same_view(S(F, (1310, 300)), S(F, (1520, 300))))
        # 无标记的导航画面不受影响。
        prep = tr.Scene('prep', (100, 100), 240)
        self.assertTrue(tr._same_view(prep, tr.Scene('prep', (103, 98), 240)))

    def test_summary_keeps_last_two_pages(self):
        b = rs.SearchBudget()
        self.assertIn('末两帧=无', b.summary('unknown'))
        for page in ('reward_world', E, F):
            b.saw(page)
        self.assertIn(f'末帧={F}，末两帧={E}/{F}', b.summary(F))


if __name__ == '__main__':
    unittest.main()
