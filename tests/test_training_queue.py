"""独立历练多目标队列：设置解析、共用预算、跨副本衔接与停止条件。

真实的 run_rounds、execute 和 training_nav.prepare 走替身画面；只替换取帧会话、战斗和返回。
不连接游戏、不发真实输入。真实跨副本导航（退出结算后的落点、换副本后列表与直达按钮）未实机验证。
"""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.journal import ActionJournal
from tests import test_training_cost_display as display

tr = display.tr
if tr is not None:
    from src.daily_flow.modules import training_nav, training_queue as tq
    from src.daily_flow.modules.training_vision import Scene

HAS_OK = importlib.util.find_spec('ok') is not None
A, B, C = '实战锻炼', '资金筹集', '燃烧实验'


def item(target, rounds):
    group = next(g for g, names in tr.training_options.GROUPS.items() if target in names)
    return tq.label(group, target, rounds)


@unittest.skipIf(tr is None, '需要 NumPy')
class QueueSettingsTests(unittest.TestCase):
    def config(self, queue, **change):
        return {tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 1, tr.BUDGET: 120, tq.ENABLE: True, tq.QUEUE: queue, **change}

    def test_options_cover_normal_targets_with_round_choices(self):
        self.assertEqual(len(tq.OPTIONS), len(tr.TARGETS)*tq.MAX_ROUNDS)
        self.assertNotIn('永恒与瞬息', {target for _, target, _ in tq.OPTIONS.values()})
        self.assertEqual(tq.read({tq.ENABLE: True, tq.QUEUE: [item(A, 2), item(B, 3)]}),
                         (tq.QueueItem('日常筹备', A, 2), tq.QueueItem('日常筹备', B, 3)))
        self.assertEqual(tq.read({}), ())       # 旧配置没有此键
        # 未启用（旧配置无开关或关闭）时不读队列，即使列表非空。
        self.assertEqual(tq.read({tq.QUEUE: [item(A, 1)]}), ())
        self.assertEqual(tq.read({tq.ENABLE: False, tq.QUEUE: ['无法识别']}), ())

    def test_ambiguous_or_unknown_settings_are_refused(self):
        for value, reason in (('实战锻炼 2', '应为列表'), ([item(A, 1)]*9, '最多 8 项'),
                              (['实战锻炼 · 2 场'], '第 1 项无法识别'), ([item(A, 1), 3], '第 2 项无法识别'),
                              (['重案回顾 · 永恒与瞬息 · 1 场'], '无法识别'), ([item(A, 9)], '无法识别'),
                              ([item(A, 1), None], '第 2 项')):
            with self.subTest(value=value):
                with self.assertRaisesRegex(tq.QueueError, reason):
                    tq.read({tq.ENABLE: True, tq.QUEUE: value})
                self.assertIn(reason, tq.estimate({tq.ENABLE: True, tq.QUEUE: value}).text())

    def test_enabled_queue_must_be_non_empty_and_bounded(self):
        for value, reason in (([], '队列为空'), ([item(A, 1)]*9, '最多 8 项')):
            with self.subTest(value=value):
                with self.assertRaisesRegex(tq.QueueError, reason):
                    tq.read({tq.ENABLE: True, tq.QUEUE: value})
        # 开关不是布尔值：无法判断是否启用，拒绝。
        with self.assertRaisesRegex(tq.QueueError, '启用历练队列'):
            tq.read({tq.ENABLE: 'true', tq.QUEUE: [item(A, 1)]})

    def test_corrosion_needs_list_scroll_so_only_one_visit_is_allowed(self):
        # 驱动每次运行只允许下翻一次历练列表；分开两处的腐化实验在启动前拒绝，相邻多项只算一次。
        X = '腐化实验'
        with self.assertRaisesRegex(tq.QueueError, '腐化实验.*只能'):
            tq.read({tq.ENABLE: True, tq.QUEUE: [item(X, 1), item(A, 1), item(X, 1)]})
        self.assertEqual(len(tq.read({tq.ENABLE: True, tq.QUEUE: [item(A, 1), item(X, 1), item(X, 2)]})), 3)
        self.assertIn('只能', tq.estimate({tq.ENABLE: True, tq.QUEUE: [item(X, 1), item(A, 1), item(X, 1)]}).text())

    def test_estimate_shares_one_budget_in_order(self):
        two = [item(A, 2), item(B, 2)]
        plan = tq.estimate(self.config(two))
        self.assertEqual((plan.counts, plan.base.max_runs, plan.base.max_energy), ((2, 2), 4, 120))
        self.assertIn('队列 2 项', plan.text())
        self.assertIn('不是实际扣除', plan.text())
        self.assertEqual(plan.plan_text(), '1. 日常筹备·实战锻炼 计划 2 场，预计 2 场；'
                                           '2. 日常筹备·资金筹集 计划 2 场，前项按计划完成时预计 2 场；'
                                           '若前项跳过，剩余预算可递补到后项')
        # PR #77：后项按分配显示 0 场时不写「最多」，并说明预算可递补；只有整队额度称为上限。
        tight = tq.estimate(self.config([item(A, 1), item(B, 1)], **{tr.BUDGET: 30}))
        self.assertEqual(tight.plan_text(), '1. 日常筹备·实战锻炼 计划 1 场，预计 1 场；'
                                            '2. 日常筹备·资金筹集 计划 1 场，前项按计划完成时预计 0 场；'
                                            '若前项跳过，剩余预算可递补到后项')
        self.assertNotIn('最多', tight.plan_text())
        self.assertIn('本轮预计最多 1 场、30 精力（上限', tight.text())
        self.assertEqual(tq.estimate(self.config([item(A, 2)])).plan_text(),
                         '1. 日常筹备·实战锻炼 计划 2 场，预计 2 场')
        self.assertEqual(tq.estimate(self.config(two, **{tr.BUDGET: 90})).counts, (2, 1))
        self.assertEqual(tq.estimate(self.config(two, **{tr.BUDGET: 60})).counts, (2, 0))
        self.assertEqual(tq.estimate(self.config(two, **{tr.RATE: tr.DOUBLE})).counts, (2, 0))
        self.assertIn('预留 45', tq.estimate(self.config(two, **{tr.RESERVE: 45})).text())
        # 场数设置不影响队列；预算、授权和预留沿用原规则。
        self.assertEqual(tq.estimate(self.config(two, **{tr.RUNS: 99})).counts, (2, 2))
        for change, reason in (({tr.BUDGET: 20}, '低于单场费用'), ({tr.BUDGET: 0}, '须填写本轮总精力预算'),
                               ({tr.ALLOW: False}, '允许消耗精力领奖'), ({tr.RATE: '旧倍率'}, '允许消耗精力领奖'),
                               ({tr.RESERVE: 999}, '预留精力设置无效'), ({tr.BUDGET: 999}, '设置无效')):
            with self.subTest(change=change):
                plan = tq.estimate(self.config(two, **change))
                self.assertIn(reason, plan.text())
                self.assertNotIn('最多', plan.text())
        # 总共一场时预算可填 0，按单场费用计。
        self.assertEqual(tq.estimate(self.config([item(C, 1)], **{tr.BUDGET: 0})).counts, (1,))


class FakeGame:
    """按 tests/test_training_run.py 的画面替身扩展到多个副本；会话按项创建。"""

    def __init__(self, case, energy=240, unavailable=(), unclear=None, stop_at_item=None, edit_at_item=None,
                 walk_only=(), indirect_after_combat=False, hook=None, missing_templates=(), scroll_first=(),
                 list_jitter=False):
        self.case = case
        self.list_jitter = list_jitter  # 列表按钮坐标在 (872,458) 与 (873,458) 间交替
        self.frames = 0
        # 每次从菜单重开列表时，这些目标先显示需下翻的列表；用真实 ChildInputBase.training_scroll，滚轮用替身。
        self.scroll_first = set(scroll_first)
        self.list_scrolled = False
        from src.child_session_runtime import ChildInputBase
        game = self

        def wheel(point, guard, *, training=False, ticks=1, still_list=None):
            guard()
            if training:
                driver._training_scrolled = True
            game.list_scrolled = True
            game.moves.append((game.target, 'wheel'))
        driver = SimpleNamespace(_training_scrolled=False, size=(1920, 1080), _scroll_once=wheel)
        self.driver = driver
        self.training_scroll = lambda point, guard: ChildInputBase.training_scroll(driver, point, guard)
        self.hook = hook  # hook(game, 动作名)：在输入生效后改画面，模拟冲突读数等
        self.missing_templates = set(missing_templates)
        self.energy = energy
        self.unavailable = set(unavailable)
        self.walk_only = set(walk_only)  # 列表点「前往」后直接走向入口，没有直达确认
        self.indirect_after_combat = indirect_after_combat
        self.unclear = unclear      # (目标, 第几次领取)：提交后结算页一直不出现
        self.stop_at_item = stop_at_item  # 第 n 个会话的首次守卫抛出失焦
        self.edit_at_item = edit_at_item  # 第 n 个会话开始时修改队列设置
        self.state = Scene('world')
        self.target = None
        self.sessions = []
        self.moves = []
        self.back_calls = []
        self.claims = {}
        self.now = [0.]

    # 会话与取帧 -----------------------------------------------------------
    def open_session(self, task, native, lease, *, target, settings, navigable=False):
        self.case.assertTrue(navigable)
        self.target = target
        self.sessions.append(target)
        number = len(self.sessions)
        if number == self.edit_at_item:
            task.config[tq.QUEUE] = list(task.config[tq.QUEUE])[:1]

        def guard():
            if number == self.stop_at_item:
                raise RuntimeError('游戏窗口失去前台')
            settings()

        def sample(reward=False, *, leaving=False, landing=False):
            guard()
            page = self.state.page
            if page == 'indirect':
                raise tr.TargetUnavailable('没有副本直达按钮，未前往或追踪')  # 与 recognize 相同
            if target in self.missing_templates:
                raise tr.TrainingSkip('本地历练或战斗模板不完整')  # 与 open_session 首帧检查相同
            if leaving and page in ('open_prompt', 'gate_walk'):
                return Scene('world')  # 上一副本入口按大世界导航识别
            if page == 'list':
                if target in self.scroll_first and not self.list_scrolled:
                    return Scene('scroll', (1155, 667), self.energy)
                self.frames += 1
                x = 872 + (self.frames % 2 if self.list_jitter else 0)
                return Scene('list', (x, 458), self.energy)
            return self.state

        return SimpleNamespace(sample=sample, guard=guard, turn_probe=None, measure_turn=None)

    # 输入替身（参数与真实驱动相同：键名、按住秒数、守卫） ------------------
    def click(self, name, point, guard):
        guard()
        self.moves.append((self.target, name))
        if name == 'training_list':
            self.state = (Scene('indirect') if self.target in self.unavailable else
                          Scene('gate_walk') if self.target in self.walk_only else Scene('travel', (1624, 986)))
        elif name == 'training_travel':
            self.state = Scene('gate_walk')
        elif name == 'training_enter':
            self.state = Scene('battle')
        elif name == 'training_confirm':
            journal = self.case.journal
            self.case.assertTrue(journal.path.is_file() or journal.for_module('training').path.is_file())
            self.claims[self.target] = self.claims.get(self.target, 0)+1
            self.energy -= 30
            if self.unclear == (self.target, self.claims[self.target]):
                self.state = Scene('unknown')
            else:
                self.state = Scene('result', (708, 988))
        elif name == 'training_result':
            self.state = Scene('open_prompt')
        elif name == 'training_difficulty':
            self.state = Scene('enter', (1675, 987), self.energy, 4)
        else:
            self.case.fail(name)
        if self.hook:
            self.hook(self, name)

    def keys(self, keys, seconds, guard, release_when=None):
        guard()
        if self.state.page == 'gate_walk':
            self.case.assertTrue(callable(release_when))
            self.case.assertEqual(keys, ('w',))
            self.case.assertLessEqual(seconds, 18*.12)
        else:
            self.case.assertEqual(seconds, .06 if keys == ('f',) else .12)
        self.moves.append((self.target, keys[0]))
        self.state = {'gate_walk': Scene('open_prompt'),
                      'open_prompt': Scene('enter', (1675, 987), self.energy, 4),
                      'reward_walk': Scene('reward_prompt'),
                      'reward_prompt': Scene('single', (1132, 762), self.energy, alternate=(1314, 611)),
                      }[self.state.page]
        if self.hook:
            self.hook(self, keys[0])
        if release_when:
            self.case.assertTrue(release_when())

    def esc(self, guard):
        guard()
        self.moves.append((self.target, 'esc'))
        self.case.assertIn(self.state.page, ('world', 'open_prompt', 'gate_walk'))
        self.state = Scene('menu', (300, 300))

    def point(self, action, point, guard):
        guard()
        self.moves.append((self.target, action))
        self.case.assertEqual((action, self.state.page), ('roam_entry', 'menu'))
        self.list_scrolled = False  # 重开列表，回到未下翻
        self.list_jitter = False    # 抖动只在准备完毕后由用例打开（training_nav.prepare 要求两帧完全相同）
        self.state = Scene('list')

    def combat(self, *args, wait_reason, resume_wait, watch):
        self.moves.append((self.target, 'combat'))
        self.state = Scene('indirect') if self.indirect_after_combat else Scene('reward_walk')
        return '模拟战斗结束'

    def back(self, task, native, lease, gateway, target, *, keep_menu=False, home_only=False, settings=None):
        self.case.assertTrue(keep_menu)
        self.case.assertFalse(home_only)
        self.case.assertIsNotNone(settings)
        settings()
        self.back_calls.append((target, self.state.page))
        if self.state.page == 'stuck':
            return None
        self.moves.append((target, 'back'))
        self.state = Scene('menu', (300, 300))
        if self.hook:
            self.hook(self, 'back')
        return 'menu'

    def clock(self):
        return self.now[0]

    def sleep(self, seconds):
        self.now[0] += seconds


@unittest.skipIf(tr is None, '需要 NumPy')
class QueueRunTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.journal = ActionJournal(Path(folder.name)/'pending.json', Path(folder.name)/'legacy.txt')

    def run_queue(self, queue, game=None, budget=120, reserve=0, before_run=None, after_prepare=None, **kwargs):
        self.game = game = game or FakeGame(self, **kwargs)
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 1, tr.BUDGET: budget,
                                            tr.RESERVE: reserve, tq.ENABLE: True, tq.QUEUE: list(queue)},
                                    info_set=Mock(), sleep=game.sleep)
        native = SimpleNamespace(click_client=game.click, activity_keys=game.keys,
                                 send_reward_esc=game.esc, send_reward_point=game.point,
                                 training_scroll=game.training_scroll)
        plan = tq.estimate(self.task.config)  # 与 TrainingTask 相同：先展示计划，再按同一快照执行
        self.plan = plan
        self.report = tq.QueueReport.of(plan.items)
        if before_run:
            before_run(self.task)  # 展示计划之后、执行之前改设置
        with patch.object(tq.training_run, 'open_session', game.open_session), \
                patch.object(tq.training_return, 'back', game.back), \
                patch.object(tr.combat, 'run_combat', autospec=True, side_effect=game.combat), \
                patch.object(tr, 'monotonic', game.clock), patch.object(training_nav, 'monotonic', game.clock), \
                patch('src.daily_flow.battle_mode.available', return_value=False), \
                acquire_window_lease() as lease:
            def prepare(*args):
                training_nav.prepare(*args)
                if after_prepare:
                    after_prepare(game)  # 准备完毕（已到列表）之后改画面
            return tq.run_queue(self.task, native, lease, self.journal, plan, self.report,
                                prepare=prepare)

    def count(self, name, target=None):
        return sum(1 for t, move in self.game.moves if move == name and target in (None, t))

    def test_card_example_two_plus_two_with_one_shared_budget(self):
        result = self.run_queue([item(A, 2), item(B, 2)], budget=120)
        self.assertEqual(self.game.claims, {A: 2, B: 2})
        self.assertEqual(self.report.verified, 4)
        self.assertIsNone(self.report.stop)
        self.assertEqual(result, '1. 日常筹备·实战锻炼：已核验 2/2 场\n2. 日常筹备·资金筹集：已核验 2/2 场')
        # 每项只走一次列表和直达；同一副本第 2 场在入口原地再进，不重新传送。
        for target in (A, B):
            self.assertEqual(self.count('training_list', target), 1)
            self.assertEqual(self.count('training_travel', target), 1)
            self.assertEqual(self.count('training_enter', target), 2)
        self.assertEqual(self.count('esc'), 2)  # 每项从大世界开主菜单一次
        self.assertFalse(self.journal.has_pending())
        self.assertEqual(self.game.energy, 240-120)

    def second_settlement(self, *, got=True):
        """第二项带入余额。结算页只命中背景 HUD，标题、获得和退出均需读字。"""
        import numpy as np
        from src import resolution
        from src.daily import Word

        game = FakeGame(self)
        original = game.open_session
        frame = np.zeros((1080, 1920, 3), np.uint8)
        marks = {'hud_h': (335, 54), 'hud_alt': (1838, 104)}
        text = [('历练成功', 960, 242), ('退出历练', 706, 988)]
        if got:
            text.append(('获得', 959, 285))

        def words(task, image, box):
            x, y, r, b = box
            return [Word(t, u/1920, v/1080) for t, u, v in text if x <= u < r and y <= v < b]

        def session(*args, **kwargs):
            active = original(*args, **kwargs)
            if game.target == B:
                read = active.sample

                def sample(reward=False, *, prefer_result=False, **options):
                    view = read(reward, **options)
                    if view.page != 'result':
                        self.assertFalse(prefer_result)
                        return view
                    return tr.recognize(frame, self.task, lambda name, *a: marks.get(name),
                                        in_run=reward, target=B, prefer_result=prefer_result)
                active.sample = sample
            return active

        game.open_session = session
        with patch.object(resolution, '_LAST_SOURCE', [(3840, 2160)]), patch.object(tr, '_read', words):
            self.run_queue([item(A, 1), item(B, 1)], game=game, budget=60,
                           before_run=lambda task: setattr(task, 'ocr', lambda **kw: []))

    def test_second_item_settlement_ocr_precedes_translucent_hud(self):
        self.second_settlement()
        self.assertEqual(self.game.claims, {A: 1, B: 1})
        self.assertEqual(self.report.verified, 2)
        self.assertEqual(self.count('training_result', B), 1)
        self.assertFalse(self.journal.has_pending())

    def test_second_item_missing_got_keeps_pending_and_does_not_repeat(self):
        with self.assertRaisesRegex(RuntimeError, '未确认历练下一步'):
            self.second_settlement(got=False)
        self.assertEqual(self.game.claims, {A: 1, B: 1})
        self.assertEqual(self.report.verified, 1)
        self.assertEqual(self.count('training_result', B), 0)
        self.assertTrue(self.journal.has_pending())

    def test_skipped_first_item_passes_its_budget_to_the_next(self):
        # PR #77 对照：总预算 30 只够一场，计划给后项 0 场；首项不可直达并安全返回后，预算递补到后项。
        result = self.run_queue([item(A, 1), item(B, 1)], budget=30, unavailable={A})
        self.assertEqual(self.plan.counts, (1, 0))
        self.assertEqual([e.status for e in self.report.items], ['skipped', 'done'])
        self.assertEqual(self.game.claims, {B: 1})
        self.assertEqual(self.game.energy, 210)
        self.assertEqual(self.report.paid(), 1)  # 整队仍不超过上限 1 场、30 精力
        self.assertIn('2. 日常筹备·资金筹集：已核验 1/1 场', result)

    def test_budget_is_not_reset_when_switching_and_stops_below_one_round(self):
        result = self.run_queue([item(A, 2), item(B, 2)], budget=90)
        self.assertEqual(self.game.claims, {A: 2, B: 1})
        self.assertIn('2. 日常筹备·资金筹集：已核验 1/2 场，停止：预算或剩余精力不足', result)
        # 预算刚好用完：第 2 项在任何输入前停止，不导航、不再开场。
        result = self.run_queue([item(A, 2), item(B, 2), item(C, 1)], budget=60)
        self.assertEqual(self.game.claims, {A: 2})
        self.assertEqual(self.game.sessions, [A])
        self.assertNotIn(B, {target for target, _ in self.game.moves})
        self.assertIn('不足一场', self.report.stop)
        self.assertTrue(result.endswith('2. 日常筹备·资金筹集：未开始\n3. 潜质探索·燃烧实验：未开始'))

    def test_mixed_available_targets_skip_only_after_confirmed_safe_return(self):
        result = self.run_queue([item(A, 1), item(B, 1), item(C, 1)], unavailable={B})
        self.assertEqual(self.game.claims, {A: 1, C: 1})
        self.assertEqual(self.game.back_calls, [(B, 'indirect')])
        # 只有前往或追踪时不点任何替代按钮，也不传送。
        self.assertEqual([m for t, m in self.game.moves if t == B], ['esc', 'roam_entry', 'training_list', 'back'])
        self.assertIn('2. 日常筹备·资金筹集：未入场，已跳过（没有副本直达按钮，未前往或追踪；已确认回到主菜单）', result)
        self.assertIn('3. 潜质探索·燃烧实验：已核验 1/1 场', result)
        self.assertEqual(self.report.verified, 2)
        # 跳过不消耗预算：同一预算下第 3 项照常进行。
        self.assertIsNone(self.report.stop)

    def test_switch_requires_direct_travel_not_walking_route(self):
        # 列表点击后未出现直达按钮也没有不可直达提示（例如直接走向入口）：不传送，等不到即停止整个队列（PR #77）。
        self.run_queue([item(A, 1), item(C, 1), item(B, 1)], walk_only={C})
        self.assertEqual(self.game.claims, {A: 1})
        self.assertEqual([m for t, m in self.game.moves if t == C], ['esc', 'roam_entry', 'training_list'])
        self.assertEqual(self.game.back_calls, [])
        self.assertEqual([e.status for e in self.report.items], ['done', 'stopped', 'pending'])
        self.assertIn('未确认所选历练支持直接快速移动', self.report.stop)

    def test_unavailable_needs_this_items_click_and_explicit_hint(self):
        # PR #77 维护者复现：启动时已是来源不明的间接地图，或列表点击未生效、等不到传送页，都不算本项不可用。
        def no_effect(game, action):
            if action == 'training_list' and game.target == A:
                game.state = Scene('list')
        def after_travel(game, action):
            if action == 'training_travel' and game.target == A:
                game.state = Scene('indirect')  # 已确认快速移动之后才出现的提示，不属于列表点击的结果
        for name, options, start in (('来源不明的地图', {}, Scene('indirect')),
                                     ('点击未生效', {'hook': no_effect}, None),
                                     ('传送后出现提示', {'hook': after_travel}, None)):
            with self.subTest(name=name):
                game = FakeGame(self, **options)
                if start:
                    game.state = start
                self.run_queue([item(A, 1), item(B, 1)], game=game, budget=60)
                self.assertEqual([e.status for e in self.report.items], ['stopped', 'pending'])
                self.assertEqual(game.claims, {})
                self.assertEqual(game.back_calls, [])
                self.assertEqual(game.sessions, [A])
                self.assertEqual(game.moves.count((A, 'training_travel')), int(name == '传送后出现提示'))
                self.assertNotIn(B, {t for t, _ in game.moves})
                self.assertIn('队列停止', self.report.stop)
        # 相邻同目标不沿用（停止，不跳过）。
        game = FakeGame(self)
        game.state = Scene('indirect')
        self.run_queue([item(A, 1), item(A, 1), item(B, 1)], game=game, budget=60)
        self.assertEqual([e.status for e in self.report.items], ['stopped', 'pending', 'pending'])

    def test_plan_and_run_share_one_policy_snapshot(self):
        # PR #77 维护者复现：按预算 30 展示最多 1 场后，执行前把预算改为 60，不得两项都提交。
        def raise_budget(task):
            task.config[tr.BUDGET] = 60
        with self.assertRaisesRegex(tr.TrainingSkip, '显示计划后'):
            self.run_queue([item(A, 1), item(B, 1)], budget=30, before_run=raise_budget)
        self.assertEqual(self.plan.counts, (1, 0))
        self.assertEqual(self.game.moves, [])
        self.assertEqual(self.game.claims, {})
        # 运行中改预算同样停止（guard 每次取帧前核对）。
        def later(game, action):
            if action == 'training_result':
                self.task.config[tr.BUDGET] = 60
        game = FakeGame(self, hook=later)
        with self.assertRaisesRegex(RuntimeError, '预算或预留精力变化'):
            self.run_queue([item(A, 1), item(B, 1)], game=game, budget=30)
        self.assertEqual(game.claims, {A: 1})

    def test_changed_cap_stops_both_reentry_and_travel(self):
        for target in (A, B):
            with self.subTest(target):
                game = FakeGame(self)
                original = game.open_session

                def session(*args, **kwargs):
                    current = original(*args, **kwargs)
                    sample = current.sample

                    def read(*args, **kwargs):
                        view = sample(*args, **kwargs)
                        if view.energy is not None:
                            return tr.replace(view, energy_cap=350 if game.claims else 240)
                        return view
                    current.sample = read
                    return current

                game.open_session = session
                self.run_queue([item(A, 1), item(target, 1)], game=game)
                self.assertEqual(game.claims, {A: 1})
                self.assertIn('精力上限前后不一致', self.report.stop)

    def test_carried_balance_conflict_is_caught_despite_button_jitter(self):
        # PR #77 维护者复现：列表按钮坐标轻微抖动、余额 180 与推算的 210 不符：在列表点击前停止。
        def drain(game):
            game.list_jitter = True
            if game.target == B:
                game.energy -= 30
        game = FakeGame(self)
        self.run_queue([item(A, 1), item(B, 1)], game=game, budget=60, after_prepare=drain)
        self.assertEqual(game.claims, {A: 1})
        self.assertEqual([m for t, m in game.moves if t == B], ['esc', 'roam_entry'])
        self.assertIn('与上次核验后推算的 210 不符', self.report.stop)
        # 对照：坐标同样抖动、余额相符时正常完成。
        game = FakeGame(self)
        self.run_queue([item(A, 1), item(B, 1)], game=game, budget=60,
                       after_prepare=lambda g: setattr(g, 'list_jitter', True))
        self.assertEqual(game.claims, {A: 1, B: 1})
        self.assertEqual(game.energy, 180)
        self.assertIsNone(self.report.stop)

    def test_item_stopped_after_entry_never_returns_or_continues(self):
        # 已入场后出现无法处理的画面：不自动返回，不开始下一项。
        self.run_queue([item(A, 1), item(B, 1)], indirect_after_combat=True)
        self.assertEqual(self.game.claims, {})
        self.assertEqual(self.game.back_calls, [])
        self.assertEqual(self.game.sessions, [A])
        self.assertIn('已入场后停止', self.report.stop)
        self.assertFalse(self.journal.has_pending())

    def test_partial_item_stops_queue_instead_of_switching(self):
        # 同一项第 2 场入口读数与扣减不符：本项未打满，整个队列停止，不跳去下一项。
        game = FakeGame(self)
        original = game.click

        def click(name, point, guard):
            original(name, point, guard)
            if name == 'training_result':
                game.energy += 30  # 精力恢复也按不符处理
        game.click = click
        result = self.run_queue([item(A, 2), item(B, 1)], game=game)
        self.assertEqual(game.claims, {A: 1})
        self.assertEqual(game.sessions, [A])
        self.assertIn('第 1 项未打满', self.report.stop)
        self.assertIn('扣减不符', result)
        self.assertTrue(result.endswith('2. 日常筹备·资金筹集：未开始'))

    def test_pre_entry_stops_other_than_unavailable_target_stop_whole_queue(self):
        # 只有「目标不可用」（无直达按钮）才跳过；读数冲突、难度不符、超时、模板缺失和余额不足都停止整个队列。
        def at(target, page, scene):
            fired = []

            def hook(game, action):
                if game.target == target and game.state.page == page and not fired:
                    fired.append(action)  # 只改一次画面
                    game.state = scene(game)
            return hook

        def drain(game, action):
            if game.target == A and action == 'training_result':
                game.energy -= 10  # 期间另有花费：预计值够、列表实际读数不够预留
        cases = (
            ('未进入', dict(hook=at(B, 'enter', lambda g: Scene('enter', (1675, 987), g.energy-7, 4)))),
            ('未切换难度', dict(hook=at(B, 'enter', lambda g: Scene('difficulty', (300, 500), g.energy-7, 5)))),
            ('选中难度与最高已解锁档不符', dict(hook=at(B, 'enter', lambda g: Scene('difficulty', (300, 500), g.energy, 5)))),
            ('传送后未找到「资金筹集」的入口或开启提示', dict(hook=at(B, 'gate_walk', lambda g: Scene('unknown')))),
            ('本地历练或战斗模板不完整', dict(missing_templates={B})),
            # 上一项核验后另有花费：换副本时列表实读与推算余额不符，先于预留检查停止（PR #77）。
            ('与上次核验后推算的 90 不符', dict(energy=120, reserve=60, budget=240, hook=drain, queue=(A, B, C))),
        )
        for reason, options in cases:
            with self.subTest(reason=reason):
                budget, reserve = options.pop('budget', 120), options.pop('reserve', 0)
                # 冲突出现在 B 自身的列表与入场读数之间：B 放在首项（尚无推算余额），检验 execute 的原有停止原因。
                queue = [item(target, 1) for target in options.pop('queue', (B, C))]
                game = FakeGame(self, **options)
                result = self.run_queue(queue, game=game, budget=budget, reserve=reserve)
                self.assertNotIn(C, game.claims)
                self.assertNotIn(C, game.sessions)
                self.assertEqual(game.back_calls, [])
                self.assertIn(reason, self.report.stop)
                self.assertEqual(self.report.items[-2].status, 'stopped')
                self.assertTrue(result.endswith('潜质探索·燃烧实验：未开始'))
                self.assertFalse(self.journal.has_pending())

    def test_retry_only_the_unchanged_start_prompt_after_travel(self):
        presses = []

        def miss_first(game, action):
            if action == 'f' and game.state.page == 'enter':
                presses.append(game.clock())
                if len(presses) == 1:
                    game.state = Scene('open_prompt')

        self.run_queue([item('凶手的执意', 1)], hook=miss_first)
        self.assertEqual(len(presses), 2)
        self.assertGreaterEqual(presses[1]-presses[0], 5)
        for action in ('training_travel', 'training_enter', 'combat', 'training_confirm'):
            self.assertEqual(self.count(action), 1)
        self.assertEqual(self.report.verified, 1)

    def test_start_prompt_retry_is_bounded_and_needs_continuous_evidence(self):
        for interruption in ('无', '漏认一张', '丢失提示', '重连'):
            with self.subTest(interruption=interruption):
                presses, blinks = [], []

                def missed(game, action):
                    if action == 'f':
                        presses.append(game.clock())
                        game.state = Scene('unknown' if interruption == '丢失提示' else 'open_prompt')

                game = FakeGame(self, hook=missed)

                def sleep(seconds):
                    game.now[0] += seconds
                    if game.state.page in ('unknown', 'gate_walk') and presses and game.clock()-presses[0] >= 1:
                        game.state = Scene('open_prompt')
                    elif interruption == '漏认一张' and len(presses) == 1 and not blinks and game.clock()-presses[0] >= 2:
                        blinks.append(1)      # 入口的字还在，只是这一张没认出 F 提示
                        game.state = Scene('gate_walk')

                def recoveries():
                    return int(interruption == '重连' and bool(presses) and game.clock()-presses[0] >= 1)

                game.sleep = sleep
                with patch.object(tr, 'recoveries', recoveries):
                    self.run_queue([item('凶手的执意', 1)], game=game)
                self.assertEqual(self.count('f'), 2 if interruption in ('无', '漏认一张') else 1)
                self.assertIn('未确认最高已解锁难度或标价', self.report.stop)
                self.assertEqual(self.count('training_enter'), 0)
                self.assertFalse(self.journal.has_pending())

    def test_reconnect_during_last_frame_before_retry_cancels_f(self):
        game = FakeGame(self)
        original = game.open_session
        outages = []

        def missed(game, action):
            if action == 'f':
                game.state = Scene('open_prompt')
                game.retry_at = game.clock()+5+.06

        def session(*args, **kwargs):
            current = original(*args, **kwargs)
            read = current.sample

            def sample(*args, **kwargs):
                if self.count('f') and game.clock() >= game.retry_at:
                    outages.append(game.clock())
                return read(*args, **kwargs)

            current.sample = sample
            return current

        game.hook, game.open_session = missed, session
        with patch.object(tr, 'recoveries', lambda: len(outages)), self.assertRaisesRegex(RuntimeError, '历练画面在操作前变了'):
            self.run_queue([item('凶手的执意', 1)], game=game)
        self.assertEqual(self.count('f'), 1)

    def test_unexpected_battle_or_missing_battle_never_repeats_entry(self):
        for step, page, reason in (('training_travel', 'battle', '传送后已在战斗中，未确认副本，未接管'),
                                   ('training_enter', 'enter', '点击「进入历练」后未确认限时战斗，未重复点击')):
            with self.subTest(step=step):
                def change(game, action):
                    if action == step:
                        game.state = Scene(page)

                with self.assertRaisesRegex(RuntimeError, reason):
                    self.run_queue([item('凶手的执意', 1), item(A, 1)], hook=change)
                self.assertEqual(self.count('training_travel'), 1)
                self.assertEqual(self.count('training_enter'), int(step == 'training_enter'))
                self.assertEqual(self.count('combat'), 0)
                self.assertEqual(self.game.claims, {})
                self.assertEqual(self.game.sessions, ['凶手的执意'])

    def test_switching_target_checks_carried_balance_against_actual_reading(self):
        # PR #77 维护者复现：换副本时用上次核验推算的余额对照新列表的实际读数；不符或读不到时停止整个队列。
        def change(delta, on='training_result'):
            def adjust(game, action):
                if action == on and sum(game.claims.values()) == 1:
                    game.energy += delta
            return adjust
        cases = (
            ('对照组', None, [item(A, 1), item(B, 1)], {}),
            ('额外扣减', -30, [item(A, 1), item(B, 1)], {}),
            ('异常增加', 20, [item(A, 1), item(B, 1)], {}),
            # 中间目标无法直达、已安全跳过；跳过之后才另有花费，下一项换副本时仍须核对。
            ('跳过后换副本', -30, [item(A, 1), item(C, 1), item(B, 1)], {'unavailable': {C}, 'on': 'back'}),
            ('跳过后对照组', None, [item(A, 1), item(C, 1), item(B, 1)], {'unavailable': {C}}),
        )
        for name, delta, queue, options in cases:
            with self.subTest(name=name):
                on = options.pop('on', 'training_result')
                game = FakeGame(self, hook=change(delta, on) if delta else None, **options)
                result = self.run_queue(queue, game=game, budget=60, reserve=45)
                if delta is None:
                    self.assertEqual(game.claims, {A: 1, B: 1})
                    self.assertEqual(game.energy, 180)  # 240→210→180
                    self.assertIsNone(self.report.stop)
                    continue
                self.assertEqual(game.claims, {A: 1})
                self.assertEqual(game.energy, 210+delta)
                self.assertIn('不符', self.report.stop)
                self.assertIn('210', self.report.stop)
                self.assertNotIn('training_travel', [m for t, m in game.moves if t == B])
                self.assertEqual(self.report.items[-1].status, 'stopped')
                self.assertIn('停止', result)
                self.assertFalse(self.journal.has_pending())

    def test_unreadable_balance_on_new_item_stops_queue(self):
        game = FakeGame(self)
        open_session = game.open_session

        def unreadable(*args, **kwargs):
            session = open_session(*args, **kwargs)
            sample = session.sample

            def read(reward=False, *, leaving=False):
                view = sample(reward, leaving=leaving)
                return tr.replace(view, energy=None) if game.target == B and view.page == 'list' else view
            session.sample = read
            return session
        game.open_session = unreadable
        self.run_queue([item(A, 1), item(B, 1)], game=game)
        self.assertEqual(game.claims, {A: 1})
        self.assertNotIn('training_list', [m for t, m in game.moves if t == B])
        self.assertIn('第 2 项未入场，队列停止', self.report.stop)

    def test_low_real_balance_at_list_stops_instead_of_skipping_every_item(self):
        # 首项在列表读到的实际余额已低于预留：停止整个队列，不逐项导航后再跳过。
        self.run_queue([item(A, 1), item(B, 1), item(C, 1)], game=FakeGame(self, energy=80),
                       budget=120, reserve=60)
        self.assertEqual(self.game.sessions, [A])
        self.assertEqual(self.game.back_calls, [])
        self.assertEqual(self.count('esc'), 1)
        self.assertIn('低于预留 60', self.report.stop)

    def test_queue_started_on_detail_page_stops_with_standalone_wording(self):
        game = FakeGame(self)
        game.state = Scene('enter', (1675, 987), 240, 4)
        self.run_queue([item(A, 1), item(B, 1)], game=game)
        self.assertEqual(game.moves, [])
        self.assertEqual(game.back_calls, [])
        self.assertIn('需从历练列表核对直达传送，未接管现场', self.report.stop)
        self.assertNotIn('一键日常', self.report.stop)

    def test_adjacent_items_of_an_unavailable_target_reuse_the_skip(self):
        # PR #77 维护者对照：腐化实验不能直达，每次重开列表都要下翻；驱动每次运行只允许下翻一次。
        X = '腐化实验'
        for queue, statuses in (((X, A), ['skipped', 'done']), ((X, X, A), ['skipped', 'skipped', 'done']),
                                ((X, X, X, A), ['skipped']*3 + ['done'])):
            with self.subTest(queue=queue):
                game = FakeGame(self, unavailable={X}, scroll_first={X})
                result = self.run_queue([item(t, 1) for t in queue], game=game, budget=60, reserve=45)
                self.assertEqual([e.status for e in self.report.items], statuses)
                self.assertEqual(game.moves.count((X, 'wheel')), 1)   # 只下翻一次，驱动限制保留
                self.assertTrue(game.driver._training_scrolled)
                self.assertEqual(game.back_calls, [(X, 'indirect')])   # 只返回一次
                self.assertEqual(game.sessions, [X, A])                # 同目标相邻项不再导航
                self.assertEqual(game.claims, {A: 1})
                self.assertEqual(game.energy, 210)                     # 跳过不改变余额与预算
                self.assertIsNone(self.report.stop)
                notes = [e.note for e in self.report.items if e.status == 'skipped']
                self.assertIn('没有副本直达按钮', notes[0])
                for note in notes[1:]:
                    self.assertTrue(note.startswith('同上：'))
                    self.assertIn('没有副本直达按钮', note)
                self.assertEqual(result.count('未入场，已跳过'), len(notes))

    def test_adjacent_reuse_needs_confirmed_return(self):
        # 返回未确认时仍停止整个队列，相邻同目标项不沿用跳过。
        X = '腐化实验'
        game = FakeGame(self, unavailable={X}, scroll_first={X})
        back = game.back

        def stuck(*args, **kwargs):
            game.state = Scene('stuck')
            return back(*args, **kwargs)
        game.back = stuck
        self.run_queue([item(X, 1), item(X, 1), item(A, 1)], game=game)
        self.assertEqual([e.status for e in self.report.items], ['stopped', 'pending', 'pending'])
        self.assertEqual(game.sessions, [X])
        self.assertIn('未确认回到大世界或主菜单', self.report.stop)

    def test_unavailable_non_adjacent_repeat_is_not_reused(self):
        # 非相邻的同一目标不沿用跳过（中间已到过别处）；腐化实验分处两处在启动前就被拒绝。
        game = FakeGame(self, unavailable={B})
        self.run_queue([item(B, 1), item(A, 1), item(B, 1)], game=game)
        self.assertEqual([e.status for e in self.report.items], ['skipped', 'done', 'skipped'])
        self.assertEqual(game.back_calls, [(B, 'indirect'), (B, 'indirect')])
        self.assertFalse(self.report.items[2].note.startswith('同上'))
        with self.assertRaisesRegex(tq.QueueError, '只能出现在一处'):
            tq.read({tq.ENABLE: True, tq.QUEUE: [item('腐化实验', 1), item(A, 1), item('腐化实验', 1)]})

    def test_unconfirmed_return_after_skip_stops_queue(self):
        game = FakeGame(self, unavailable={B})
        original = game.click

        def click(name, point, guard):
            original(name, point, guard)
            if game.state.page == 'indirect':
                game.state = Scene('stuck')
        game.click = click
        game.open_session_original = game.open_session

        def open_session(*args, **kwargs):
            session = game.open_session_original(*args, **kwargs)
            sample = session.sample

            def stuck(reward=False, *, leaving=False):
                if game.state.page == 'stuck':
                    raise tr.TargetUnavailable('没有副本直达按钮，未前往或追踪')
                return sample(reward, leaving=leaving)
            session.sample = stuck
            return session
        game.open_session = open_session
        result = self.run_queue([item(A, 1), item(B, 1), item(C, 1)], game=game)
        self.assertEqual(game.claims, {A: 1})
        self.assertEqual(game.sessions, [A, B])
        self.assertIn('未确认回到大世界或主菜单', self.report.stop)
        self.assertTrue(result.endswith('3. 潜质探索·燃烧实验：未开始'))

    def test_interruption_before_second_item_stops_whole_queue(self):
        with self.assertRaisesRegex(RuntimeError, '失去前台'):
            self.run_queue([item(A, 1), item(B, 1)], stop_at_item=2)
        self.assertEqual(self.game.claims, {A: 1})
        self.assertNotIn(B, {target for target, _ in self.game.moves})  # 第 2 项没有任何输入
        self.assertEqual(self.game.back_calls, [])
        self.assertEqual(self.report.items[0].status, 'done')
        self.assertIn('失去前台', self.report.stop)
        self.assertFalse(self.journal.has_pending())

    def test_unclear_previous_receipt_keeps_record_and_never_reclaims(self):
        with self.assertRaisesRegex(RuntimeError, '未确认历练下一步'):
            self.run_queue([item(A, 2), item(B, 1)], unclear=(A, 1))
        self.assertEqual(self.game.claims, {A: 1})       # 只提交一次
        self.assertEqual(self.game.sessions, [A])        # 不开始下一项
        self.assertTrue(self.journal.has_pending())       # 待核记录保留
        self.assertEqual(self.report.items[0].receipt.submitted, True)
        self.assertEqual(self.report.items[0].receipt.verified, False)
        self.assertEqual(self.report.paid(), 1)
        self.assertIn('未开始', self.report.text())
        # 再次调用：有待核记录时队列在任何输入前停止（独立入口启动时另有 journal.assert_clear）。
        game = FakeGame(self)
        self.run_queue([item(B, 1)], game=game)
        self.assertEqual((game.moves, game.sessions), ([], []))
        self.assertIn('待核验', self.report.stop)

    def test_adjacent_same_target_continues_at_entrance_with_checked_balance(self):
        result = self.run_queue([item(A, 1), item(A, 1), item(B, 1)])
        self.assertEqual(self.game.claims, {A: 2, B: 1})
        self.assertEqual(self.count('training_list', A), 1)
        self.assertEqual(self.count('training_travel', A), 1)
        self.assertEqual(self.count('training_enter', A), 2)
        self.assertNotIn('停止', result)
        # 入口读数与上一项扣减不符：同一副本接续时停止整个队列，不跳到下一项。
        game = FakeGame(self)
        original = game.click

        def click(name, point, guard):
            original(name, point, guard)
            if name == 'training_result':
                game.energy -= 5  # 期间另有花费
        game.click = click
        self.run_queue([item(A, 1), item(A, 1), item(B, 1)], game=game)
        self.assertEqual(game.claims, {A: 1})
        self.assertIn('扣减不符', self.report.stop)
        self.assertEqual(game.back_calls, [])
        self.assertEqual(game.sessions, [A, A])

    def test_reserve_applies_across_items(self):
        # 余额 120、预留 60：只够两场；第 2 项开始前按预计余额（未核实）停止，不导航。
        self.run_queue([item(A, 2), item(B, 2)], game=FakeGame(self, energy=120), budget=240, reserve=60)
        self.assertEqual(self.game.claims, {A: 2})
        self.assertIn('低于预留 60', self.report.stop)
        self.assertIn('未核实', self.report.stop)  # 按预计余额在任何导航前停止
        self.assertEqual(self.game.sessions, [A])
        self.assertEqual(self.report.items[1].status, 'pending')

    def test_editing_queue_mid_run_stops(self):
        with self.assertRaisesRegex(RuntimeError, '历练队列、倍率、授权、预算或预留精力变化'):
            self.run_queue([item(A, 1), item(B, 1)], edit_at_item=2)
        self.assertEqual(self.game.claims, {A: 1})
        self.assertNotIn(B, {target for target, _ in self.game.moves})


@unittest.skipIf(tr is None, '需要 NumPy')
class DailyWordingTests(unittest.TestCase):
    def test_daily_direct_only_start_message_is_unchanged(self):
        # 一键日常从详情页起步时的原提示保持不变（队列另有自己的措辞）。
        task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE}, info_set=Mock(), sleep=Mock())
        folder = self.enterContext(TemporaryDirectory())
        journal = ActionJournal(Path(folder)/'p.json', Path(folder)/'l.txt')
        first = Scene('enter', (1675, 987), 240, 4)
        with self.assertRaises(tr.TrainingSkip) as caught:
            tr.execute(task, SimpleNamespace(), Mock(), journal, lambda reward=False: first, lambda: None,
                       direct_only=True)
        self.assertEqual(str(caught.exception), '一键日常需从历练列表核对直达传送，未接管现场')
        self.assertIsInstance(caught.exception, tr.NotFromList)
        self.assertNotIsInstance(caught.exception, tr.TargetUnavailable)

    def test_only_no_direct_travel_is_marked_target_unavailable(self):
        # 真实 recognize：只有前往/追踪或最近图钉时抛 TargetUnavailable（仍是 TrainingSkip，原调用方不变）。
        for shown in (('training_notice', 'training_indirect'), ('training_track', 'training_nearby')):
            with self.subTest(shown=shown), self.assertRaises(tr.TargetUnavailable) as caught:
                tr.recognize(None, SimpleNamespace(), lambda name, *a: name in shown and (1, 1))
            self.assertIsInstance(caught.exception, tr.TrainingSkip)
        # 真实 execute：只有本项列表点击后读到的不可直达提示保留 TargetUnavailable；
        # 点击前已有的间接地图、点击未生效、等不到传送页都是普通 TrainingSkip（文字不变，一键日常不受影响）。
        now = [0.]
        task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE}, info_set=Mock(),
                               sleep=lambda n: now.__setitem__(0, now[0]+n))
        folder = self.enterContext(TemporaryDirectory())
        journal = ActionJournal(Path(folder)/'p.json', Path(folder)/'l.txt')
        listed = Scene('list', (872, 458), 240)
        for start, after_click, kind in ((listed, 'indirect', tr.TargetUnavailable),
                                         (listed, Scene(), tr.TrainingSkip),
                                         (listed, listed, tr.TrainingSkip),
                                         ('indirect', None, tr.TrainingSkip)):
            state = [start]

            def sample(reward=False):
                if state[0] == 'indirect':
                    raise tr.TargetUnavailable('没有副本直达按钮，未前往或追踪')
                return state[0]
            native = SimpleNamespace(click_client=lambda name, point, guard, after=after_click: state.__setitem__(0, after))
            with self.subTest(start=start, after=after_click), patch.object(tr, 'monotonic', lambda: now[0]), \
                    self.assertRaises(kind) as caught:
                tr.execute(task, native, Mock(), journal, sample, lambda: None, direct_only=True)
            self.assertEqual(type(caught.exception), kind)
            self.assertEqual(caught.exception.page_timeout, isinstance(after_click, Scene))


@unittest.skipIf(tr is None, '需要 NumPy')
class QueueSessionTests(unittest.TestCase):
    """open_session 的 leaving 只把上一副本入口改按大世界识别。"""

    def test_leaving_reinterprets_previous_entrance_only_when_navigable(self):
        window = SimpleNamespace(hwnd=7)
        native = SimpleNamespace(size=(1920, 1080), hwnd_window=window, target=7, check=Mock())
        features = SimpleNamespace(check_size=lambda frame: True, feature_exists=lambda name: True)
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        task = SimpleNamespace(config={'总超时（秒）': 60}, executor=SimpleNamespace(
            feature_set=features, method=SimpleNamespace(hwnd_window=window)),
            next_frame=lambda: frame, check_exit_policy=Mock(), info_set=Mock())
        settings = Mock()
        with patch.object(tr.FrameGate, 'accept', lambda self, f, *a, **k: f), \
                patch.object(tr, 'check_key_runtime'), \
                patch.object(tr, 'recognize', return_value=Scene('open_prompt')) as recognize, \
                patch.object(training_nav, 'navigation_scene', return_value=Scene('world')), \
                acquire_window_lease() as lease:
            session = tr.open_session(task, native, lease, target=B, settings=settings, navigable=True)
            self.assertEqual(session.sample().page, 'open_prompt')
            self.assertEqual(session.sample(leaving=True).page, 'world')
            plain = tr.open_session(task, native, lease, target=B, settings=settings)
            self.assertEqual(plain.sample(leaving=True).page, 'open_prompt')
            self.assertFalse(recognize.call_args.kwargs['landing'])
            session.sample(landing=True)
            self.assertTrue(recognize.call_args.kwargs['landing'])
            session.sample(leaving=True)
            self.assertFalse(recognize.call_args.kwargs['landing'])
        self.assertTrue(settings.call_count >= 6)  # 每次取帧前后都核对设置


@unittest.skipIf(tr is None, '需要 NumPy')
class QueueReturnSettingsTests(unittest.TestCase):
    """training_return.back 接受队列的设置核对，不再按一键日常下拉框比较目标。"""

    def test_back_uses_queue_settings_instead_of_dropdown(self):
        from tests.test_training_return import ReturnTests
        from src.daily_flow.modules import training_return
        harness = ReturnTests('test_pin_cancel_once_and_skip_to_menu')
        harness.setUp()
        harness.task.config[tr.TARGET] = '潜质探索'  # 下拉框与队列项不同
        settings = Mock()
        states = [('menu', None)]*3
        lease = self.enterContext(acquire_window_lease())
        with patch.object(training_return, 'recognize', side_effect=states), \
                patch('src.daily_flow.modules.training_return.check_key_runtime'):
            page = training_return.back(harness.task, harness.native, lease, harness.gateway, B,
                                        keep_menu=True, settings=settings)
        self.assertEqual(page, 'menu')
        self.assertTrue(settings.called)
        settings.side_effect = RuntimeError('历练队列、倍率、授权、预算或预留精力变化，本轮停止')
        with patch.object(training_return, 'recognize', side_effect=states), \
                patch('src.daily_flow.modules.training_return.check_key_runtime'), \
                self.assertRaisesRegex(RuntimeError, '队列'):
            training_return.back(harness.task, harness.native, lease, harness.gateway, B,
                                 keep_menu=True, settings=settings)
        self.assertEqual(harness.inputs, [])
        # 不传 settings 时保持原行为：下拉框与目标不符即停止。
        with patch.object(training_return, 'recognize', side_effect=states), \
                patch('src.daily_flow.modules.training_return.check_key_runtime'), \
                self.assertRaisesRegex(RuntimeError, '历练目标或授权已变化'):
            training_return.back(harness.task, harness.native, lease, harness.gateway, B, keep_menu=True)


@unittest.skipIf(tr is None, '需要 NumPy')
class StandaloneQueueTaskTests(display.StandaloneTrainingDisplayTests):
    # 复用父类的 TrainingTask 构造与替身，不重复运行父类测试。
    test_new_config_is_single_and_description_matches = None
    test_estimate_is_shown_before_training_and_reasons_block_promise = None

    def info(self):
        return dict(c.args for c in self.task.info_set.call_args_list)

    def test_without_queue_the_old_single_target_path_is_used(self):
        self.assertEqual(self.task.default_config[tq.QUEUE], [])
        expected = tr.estimate({**self.task.default_config, tr.ALLOW: True}).text()
        self.assertIs(self.task.default_config[tq.ENABLE], False)
        for saved in ({}, {tq.QUEUE: []}, {tq.QUEUE: [item(B, 2)]}, {tq.ENABLE: False, tq.QUEUE: ['无法识别']}):
            config = {**self.task.default_config, tr.ALLOW: True, **saved}
            if not saved:
                config.pop(tq.QUEUE)
                config.pop(tq.ENABLE)
            self.task.config = config
            self.task.info_set.reset_mock()
            with self.subTest(saved=saved), patch.object(tr, 'run_training', return_value='单目标') as single, \
                    patch.object(tq, 'run_queue') as queue:
                self.task.run()
                queue.assert_not_called()
                single.assert_called_once()
                self.assertEqual(single.call_args.kwargs['target'], tr.EXERCISE)
                self.assertIs(single.call_args.kwargs['prepare'], self.module.prepare)
                self.assertNotIn('direct_only', single.call_args.kwargs)
                self.assertEqual(self.info()[tr.ESTIMATE], expected)
                self.assertNotIn(tq.PLAN, self.info())
                self.assertIn('单目标', self.info()['结果'])

    def test_enabled_but_emptied_queue_refuses_instead_of_single_target(self):
        # OK 列表编辑器会丢弃不在选项中的条目；全部被丢弃后队列为空，已启用时不改走单目标。
        self.task.config = {**self.task.default_config, tr.ALLOW: True, tq.ENABLE: True, tq.QUEUE: []}
        with patch.object(tr, 'run_training') as single, patch.object(tq, 'run_queue') as queue:
            self.task.run()
        single.assert_not_called()
        queue.assert_not_called()
        self.assertEqual(self.info()[tr.VERIFIED], '未开始')
        self.assertIn('队列为空', self.info()[tr.STOP])

    def test_invalid_queue_refuses_before_any_training(self):
        self.task.config = {**self.task.default_config, tr.ALLOW: True, tq.ENABLE: True, tq.QUEUE: ['实战锻炼 2']}
        with patch.object(tr, 'run_training') as single, patch.object(tq, 'run_queue') as queue:
            self.task.run()
        single.assert_not_called()
        queue.assert_not_called()
        self.assertEqual(self.info()[tr.VERIFIED], '未开始')
        self.assertIn('第 1 项无法识别', self.info()[tr.STOP])
        self.assertIn('不消耗精力', self.info()[tr.ESTIMATE])
        # 未授权：队列不做战斗接手，直接拒绝。
        self.task.config = {**self.task.default_config, tq.ENABLE: True, tq.QUEUE: [item(A, 1)]}
        with patch.object(tq, 'run_queue') as queue:
            self.task.run()
        queue.assert_not_called()
        self.assertIn('允许消耗精力领奖', self.info()[tr.STOP])

    def test_plan_is_shown_before_start_and_report_after(self):
        seen = {}

        def run(task, native, lease, journal, plan, report, *, prepare):
            seen.update(self.info())
            self.assertIs(prepare, self.module.prepare)
            report.items[0].status = 'done'
            report.items[0].receipt = tr.TrainingReceipt(entered=True, submitted=True, verified=True, exited=True)
            report.items[1].status = 'stopped'
            report.items[1].note = '预算或剩余精力不足以领取下一场，已停止'
            report.stop = '第 2 项未打满：预算或剩余精力不足以领取下一场，已停止'
            return report.text()

        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.BUDGET: 120,
                            tq.ENABLE: True, tq.QUEUE: [item(A, 1), item(B, 2)]}
        with patch.object(tq, 'run_queue', side_effect=run), patch.object(tr, 'run_training') as single:
            self.task.run()
        single.assert_not_called()
        self.assertIn('队列 2 项', seen[tr.ESTIMATE])
        self.assertIn('本轮预计最多 3 场、90 精力', seen[tr.ESTIMATE])
        self.assertIn('2. 日常筹备·资金筹集 计划 2 场', seen[tq.PLAN])
        info = self.info()
        self.assertEqual(info[tr.VERIFIED], '1/3')
        self.assertIn('第 2 项未打满', info[tr.STOP])
        self.assertIn('1. 日常筹备·实战锻炼：已核验 1/1 场', info[tq.RESULT])
        self.assertIn('预算或剩余精力不足以领取下一场', info['结果'])

    def test_error_shows_per_item_progress_then_propagates(self):
        def fail(task, native, lease, journal, plan, report, *, prepare):
            report.items[0].status = 'stopped'
            report.items[0].receipt.submitted = True
            report.stop = '第 1 项：领取结果未明'
            raise RuntimeError('领取结果未明')

        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.BUDGET: 120,
                            tq.ENABLE: True, tq.QUEUE: [item(A, 1), item(B, 1)]}
        with patch.object(tq, 'run_queue', side_effect=fail), self.assertRaisesRegex(RuntimeError, '未明'):
            self.task.run()
        info = self.info()
        self.assertEqual(info[tr.VERIFIED], '0/2')
        self.assertEqual(info[tr.STOP], '第 1 项：领取结果未明')
        self.assertIn('2. 日常筹备·资金筹集：未开始', info[tq.RESULT])
        self.assertIn('｜提交结果不明：', info['结果'])  # #149：异常停止也写明结果，不写成已完成


@unittest.skipIf(tr is None or not HAS_OK, '需要 NumPy 与 OK 运行库')
class QueueSavedConfigTests(unittest.TestCase):
    """OK 真实 Config：旧 json 补入空队列，保存的队列原样保留。"""

    def load(self, default, saved, folder):
        from ok.util.config import Config
        if saved is not None:
            Path(folder, 'TrainingTask.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
        return Config('TrainingTask', default, folder=folder)

    def test_old_json_gets_empty_queue_and_saved_queue_survives(self):
        default = display._training_task()[1].default_config
        folder = self.enterContext(TemporaryDirectory())
        old = self.load(default, {tr.ALLOW: True, tr.RATE: tr.DOUBLE}, folder)
        self.assertEqual(old[tq.QUEUE], [])
        self.assertEqual(tq.read(dict(old)), ())
        self.assertIsNone(tq.estimate(dict(old)))
        self.assertEqual(tr.estimate(dict(old)).text(), tr.estimate({**dict(old), tq.QUEUE: None}).text())
        queue = [item(B, 2), item(A, 1)]
        self.assertIs(old[tq.ENABLE], False)
        old[tq.QUEUE] = queue
        old[tq.ENABLE] = True
        again = self.load(default, None, folder)
        self.assertEqual(again[tq.QUEUE], queue)
        # 旧 json 的预算是 0：多场队列须先填写总预算，不按默认值猜测。
        self.assertIn('须填写本轮总精力预算', tq.estimate(dict(again)).text())
        # 类型不符（例如手改成字符串）时 OK 回到默认空队列，即原单目标行为。
        broken = self.load(default, {tq.QUEUE: '实战锻炼 2'}, folder)
        self.assertEqual(broken[tq.QUEUE], [])


@unittest.skipIf(tr is None or not HAS_OK or importlib.util.find_spec('PySide6') is None,
                 '需要 OK 运行库与 PySide6')
class QueueEditorOffscreenTests(unittest.TestCase):
    """离屏构造 OK 原生设置编辑器：队列显示为可增删、排序的列表，修改后写入配置文件。"""

    def test_native_list_editor_adds_reorders_and_saves(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from ok.util.config import Config
        try:
            from ok.ui.qt.tasks.config_editors import ListEditor, config_editor
        except Exception as error:  # OK 界面库在此环境不完整
            self.skipTest(f'OK 界面不可用：{type(error).__name__}')
        task = display._training_task()[1]
        folder = self.enterContext(TemporaryDirectory())
        config = Config('TrainingTask', task.default_config, folder=folder)
        editor = config_editor(task.config_type, task.config_description, config, tq.QUEUE,
                               config[tq.QUEUE], task)
        self.assertIsInstance(editor, ListEditor)
        self.assertEqual(editor.options_available, list(tq.OPTIONS))
        self.assertTrue(editor.allow_duplication)
        editor._list_modified([item(A, 2), item(B, 3), item(A, 2)])   # 添加（可重复）
        editor._list_modified([item(B, 3), item(A, 2)])               # 删除与上移
        app.processEvents()
        saved = json.loads(Path(folder, 'TrainingTask.json').read_text(encoding='utf-8'))
        self.assertEqual(saved[tq.QUEUE], [item(B, 3), item(A, 2)])
        self.assertEqual([i.target for i in tq.read({**saved, tq.ENABLE: True})], [B, A])
        editor._list_modified(['手写的副本 · 2 场'])  # 不在选项中的条目被编辑器丢弃
        self.assertEqual(config[tq.QUEUE], [])
        # 已启用时空队列拒绝启动，不静默改走单目标。
        config[tq.ENABLE] = True
        with self.assertRaisesRegex(tq.QueueError, '队列为空'):
            tq.read(dict(config))


if __name__ == '__main__':
    unittest.main()
