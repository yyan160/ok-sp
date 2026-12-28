"""只模拟一键日常与历练交接，不创建真实游戏输入实例。"""
import weakref
import json
import re
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow import consumption_plan as cp
from src.daily_flow.actions import ActionGateway, acquire_window_lease
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.journal import NoPendingJournal
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.window_retry import blocked
from tests.test_daily_flow_estate import load_task

AUTO = '自动历练'  # 一键日常的历练开关（#142）

try:
    import numpy as np
    from src.daily_flow.modules import daily_training, training_goal as tg, training_run as tr
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    tr = None


@skipIf(tr is None, '需要 NumPy')
class DailyTrainingTests(TestCase):
    def setUp(self):
        self.task, _ = load_task()
        self.window = SimpleNamespace(hwnd=7, visible_monitors=[])
        self.native = SimpleNamespace(hwnd_window=self.window, target=7, size=(1920,1080), check=Mock())
        self.task.executor.interaction = SimpleNamespace(foreground_input=Mock(return_value=self.native))
        self.task.executor.method = SimpleNamespace(hwnd_window=self.window)
        self.task.executor.feature_set = Mock()
        self.task.executor.next_frame = lambda: np.zeros((1080,1920,3), np.uint8)
        self.task.config['自动执行授权'] = True
        self.task.config[AUTO] = True  # 以下用例都已开启自动历练；默认关闭见下一项
        self.gateway = ActionGateway(self.task, NoPendingJournal())

    def test_defaults_keep_training_off_until_enabled_and_authorized(self):
        self.assertEqual(getattr(tr.training_options, 'AUTO', None), AUTO)
        default = self.task.default_config
        self.assertIs(default[AUTO], False)
        self.assertEqual(self.task.config_type[AUTO]['sub_configs'], {True: [tg.GOAL, tr.TARGET, tr.ALLOW]})
        self.assertIs(default[tg.GOAL], True)
        self.assertIs(default[tg.ONLY], True)
        self.assertEqual(default[tr.TARGET], tr.training_options.DEFAULT_GROUP)
        self.assertEqual(default['日常筹备'], tr.training_options.CHOOSE)
        self.assertEqual(self.task.config_type[tr.TARGET]['options'], [*tr.training_options.GROUPS])
        self.assertEqual(default[tr.RATE], tr.SINGLE)
        self.assertNotIn(tr.RUNS, default)  # 一键日常不设场数
        self.assertEqual(default[tr.BUDGET], 180)
        self.assertEqual(default[tr.RESERVE], 0)
        self.assertIs(default[tr.ALLOW], False)
        for key in ('城市地产', '邮件', '城中漫游/足迹', '侦探行令', '保存执行报告', tr.combat.ATTACK,
                    tr.combat.OPTIONAL['parry'], tr.combat.OPTIONAL['dodge']):
            self.assertIs(default[key], True, key)
        self.task.config = dict(default, **{'自动执行授权': True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE,
                                            tr.ALLOW: True})
        self.assertNotIn('training', [m.module_id for m in self.task.build_modules()])  # 开关关闭
        self.task.config[AUTO] = True
        self.assertIn('training', [m.module_id for m in self.task.build_modules()])
        for allow, rate in ((False,tr.DOUBLE), (True,0), (True,59), (True,61), ('true',tr.SINGLE)):
            self.task.config.update({tr.ALLOW:allow, tr.RATE:rate})
            modules = [m.module_id for m in self.task.build_modules()]
            self.assertNotIn('training', modules)
            self.assertIn('roam', modules)
        # 旧字典没有开关时，「不刷」仍表示关闭。
        legacy = {k: v for k, v in self.task.config.items() if k != AUTO}
        self.task.config = dict(legacy, **{tr.TARGET: tr.OFF, tr.ALLOW: True, tr.RATE: tr.SINGLE})
        self.assertNotIn('training', [m.module_id for m in self.task.build_modules()])
        self.task.executor.interaction.foreground_input.assert_not_called()

    def test_offscreen_description_and_estimate_follow_saved_config(self):
        """不开界面：读取任务说明、选项说明和运行前写入的预计消耗，核对数字与实际策略同源。"""
        self.assertIn('F10', self.task.description)
        instructions = getattr(self.task, 'instructions', None) or ''
        self.assertIn('不设固定场数', instructions)
        self.assertNotIn('三场', self.task.description + instructions)
        self.assertIn('填 0 只打一场', self.task.config_tooltip[tr.BUDGET])
        shown = lambda: dict(c.args for c in self.task.info_set.call_args_list)[tr.ESTIMATE]
        self.task.config = dict(self.task.default_config)
        self.task.build_modules()
        self.assertIn('未启用', shown())
        selected = {AUTO: True, tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE}
        for change, expected in (({tr.ALLOW:True}, '单倍 30 精力/场 · 预算 180 · 本轮预计最多 6 场、180 精力'),
                                 ({tr.ALLOW:True, tr.RATE:tr.DOUBLE}, '最多 3 场、180 精力'),
                                 ({tr.ALLOW:True, tr.RATE:tr.DOUBLE, tr.BUDGET:100}, '最多 1 场、60 精力'),
                                 ({tr.ALLOW:True, tr.BUDGET:0}, '单场 · 本轮预计最多 1 场、30 精力'),
                                 ({tr.ALLOW:True, tr.BUDGET:480}, '最多 16 场、480 精力')):
            self.task.config = {**self.task.default_config, '自动执行授权': True, **selected, **change}
            self.assertIn('training', [m.module_id for m in self.task.build_modules()])
            self.assertIn(expected, shown())
            self.assertIn('不是实际扣除', shown())
            self.assertNotIn('计划', shown())
        for change, reason in (({tr.ALLOW:False}, '未授权'), ({tr.ALLOW:True, tr.BUDGET:481}, '预算设置无效'),
                               ({tr.ALLOW:True, tr.BUDGET:True}, '预算设置无效'),
                               ({tr.ALLOW:True, tr.RATE:tr.DOUBLE, tr.BUDGET:30}, '低于单场')):
            self.task.config = {**self.task.default_config, **selected, **change}
            self.task.build_modules()
            self.assertIn(reason, shown())
            self.assertNotIn('最多', shown())
        self.task.executor.interaction.foreground_input.assert_not_called()

    def test_one_receipt_then_home_before_roam(self):
        self.task.config[tg.GOAL] = False
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE, tr.ALLOW:True, tr.RATE:tr.DOUBLE})
        modules = self.task.build_modules()
        names = [m.module_id for m in modules]
        self.assertEqual(names[names.index('mail'):names.index('roam')+1], ['mail','reputation','achievement','training','gift','roam'])
        trainer = modules[names.index('training')]
        seen = []
        def train(task, native, lease, journal, *, prepare, target, receipt, direct_only):
            self.assertIs(task, self.task)
            self.assertIs(native, self.native)
            self.assertIs(journal, self.gateway.journal)
            self.assertTrue(direct_only)
            self.assertTrue(task._daily_simple_confirmed)
            self.assertIs(prepare, daily_training.training_nav.prepare)
            lease.assert_valid()
            receipt.submitted = receipt.verified = receipt.exited = True
            seen.append((target,lease))
            return '已核对双倍结算'
        def roam(task, lease, gateway):
            seen.append(('roam',lease))
            return ModuleResult('roam', ModuleStatus.COMPLETED, returned_home=True)
        follower = SimpleNamespace(module_id='roam',title='漫游',order=40,
                                   evidence_level=EvidenceLevel.PC_TEST,run=roam)
        mode = self.task.prepare_daily.__globals__['battle_mode']
        with patch.object(mode,'available',return_value=True), \
                patch.object(mode,'ensure_simple') as ensure, \
                patch.object(tr,'run_training',side_effect=train), \
                patch.object(self.task, 'in_world', return_value=True) as home:
            report = DailyOrchestrator(self.task,[follower,trainer],self.gateway).run()
        ensure.assert_called_once()
        self.assertEqual([n for n,_ in seen],[tr.EXERCISE,'roam'])
        self.assertIs(seen[0][1],seen[1][1])
        self.assertEqual(home.call_count,2)
        self.assertEqual(report.verified_count,1)
        with acquire_window_lease() as lease:
            self.assertEqual(trainer.run(self.task,lease,self.gateway).status, ModuleStatus.FAILED)

    def test_no_follow_up_after_unknown_or_unconfirmed_home(self):
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE,tr.ALLOW:True,tr.RATE:tr.DOUBLE})
        self.task._daily_simple_confirmed = True
        def simulate(task,native,lease,journal,*,receipt,**kwargs):
            receipt.submitted = True
            receipt.verified = receipt.exited = confirmed
            return '模拟结果'
        for confirmed in (False,True):
            with acquire_window_lease() as lease, patch.object(tr,'run_training',side_effect=simulate), \
                    patch.object(self.task, 'in_world', return_value=False):
                result = daily_training.DailyTraining(tr.EXERCISE).run(self.task,lease,self.gateway)
                self.assertFalse(result.returned_home)
                self.assertEqual(result.status, ModuleStatus.NOT_RETURNED if confirmed else ModuleStatus.UNCERTAIN)

    def test_unreadable_training_level_skips_to_roam_after_safe_return(self):
        from src.daily_flow.modules import training_return
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE, tr.ALLOW:True, tr.RATE:tr.DOUBLE})
        trainer = daily_training.DailyTraining(tr.EXERCISE)
        follower = SimpleNamespace(module_id='roam',title='漫游',order=40, supports_menu=True,
                                   evidence_level=EvidenceLevel.PC_TEST, run=Mock(return_value=ModuleResult(
                                       'roam', ModuleStatus.COMPLETED, returned_home=True)))
        mode = self.task.prepare_daily.__globals__['battle_mode']
        with patch.object(mode,'available',return_value=True), patch.object(mode,'ensure_simple'), \
                patch.object(tr,'run_training',side_effect=tr.TrainingSkip('未确认最高难度')), \
                patch.object(training_return,'back',return_value='menu') as back:
            report = DailyOrchestrator(self.task,[trainer,follower],self.gateway).run()
        self.assertTrue(back.call_args.kwargs['keep_menu'])
        self.assertEqual(report.modules[0].status,ModuleStatus.SKIPPED_NO_WORK)
        self.assertTrue(report.modules[0].returned_menu)
        self.assertEqual(report.verified_count,0)
        follower.run.assert_called_once()

    def test_only_single_direct_button_accepts_selected_map(self):
        import numpy as np
        frame = np.full((1080,1920,3), 44, np.uint8)
        frame[890:930, 1540:1710] = 228
        frame[961:1013, 1420:1838] = 174, 210, 228
        frame[975:1000, 1460:1480] = 200, 240, 250
        frame[980:995, 1600:1650] = 44
        names = {'training_travel', 'training_travel_cost', 'training_direct_left',
                 'training_direct_right', 'training_flame_map'}
        hit = lambda name,*a,**kw: (1624,986) if name in names else None
        for target in tr.TARGETS:
            scene = tr.recognize(frame, self.task, hit, target=target)
            self.assertEqual(scene.page, 'travel' if target == '燃烧实验' else 'unknown')
        faded = frame.copy()
        faded[890:930, 1540:1710] = 155  # 提高对比度再叠一半黑色，标价和暗底相差 111。
        self.assertIsNone(tr.training_targets.direct(faded, hit))
        names.remove('training_direct_left')
        self.assertIsNone(tr.training_targets.direct(frame, hit))
        names.update({'training_direct_left','training_track','training_nearby'})
        with self.assertRaisesRegex(RuntimeError, '没有副本直达按钮'):
            tr.recognize(frame, self.task, hit, target='燃烧实验')

    def test_wrong_target_never_falls_back_to_exercise_or_nearby_pin(self):
        def hit(name,*args,**kwargs):
            return (30,30) if name in {'training_notice','training_indirect'} else None
        with self.assertRaisesRegex(RuntimeError,'没有副本直达按钮'):
            tr.recognize(None,self.task,hit)
        with patch.object(tr.training_targets,'recognize',return_value=tr.Scene()) as lookup:
            other = tr.TARGETS[1]
            tr.recognize(None,self.task,lambda *args:None,target=other)
            self.assertEqual(lookup.call_args.args[-1],other)
            tr.recognize(None,self.task,lambda *args:None,target='未开放')
            lookup.assert_called_once()

    def test_target_change_or_expired_lease_stops_before_navigation(self):
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.TARGETS[1],tr.ALLOW:True,tr.RATE:tr.DOUBLE})
        self.task._daily_simple_confirmed = True
        with acquire_window_lease() as lease:
            old = daily_training.DailyTraining(tr.EXERCISE)
            self.assertIs(old.run(self.task,lease,self.gateway).status,ModuleStatus.NOT_AUTHORIZED)
            self.gateway.deadline = 0
            selected = daily_training.DailyTraining(tr.TARGETS[1])
            self.assertIs(selected.run(self.task,lease,self.gateway).status,ModuleStatus.FAILED)
        self.task.executor.interaction.foreground_input.assert_not_called()

    def test_daily_requires_direct_travel_even_after_opening_preparation(self):
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE,tr.ALLOW:True,tr.RATE:tr.DOUBLE})
        scene = [tr.Scene('prep',(344,420),240)]
        moves=[]
        def send(name,point,guard):
            guard()
            moves.append(name)
            scene[0] = (tr.Scene('list',(872,458),240) if name=='training_prep'
                        else tr.Scene('open_prompt'))
        native = SimpleNamespace(click_client=send)
        clock = [0]
        self.task.sleep = lambda _: clock.__setitem__(0,clock[0]+1)
        with patch.object(tr,'monotonic',side_effect=lambda:clock[0]), self.assertRaisesRegex(RuntimeError,'直接快速移动'):
            tr.execute(self.task,native,Mock(),NoPendingJournal(),lambda reward:scene[0],lambda:None,direct_only=True)
        self.assertEqual(moves,['training_prep','training_list'])


@skipIf(tr is None, '需要 NumPy')
class DailyGoalTests(TestCase):
    def setUp(self):
        DailyTrainingTests.setUp(self)
        self.task._daily_simple_confirmed = True
        self.task.config[tr.ALLOW] = True
        self.choose = self.enterContext(patch.object(tg, 'choose', return_value='纯化实验'))
        self.back = self.enterContext(patch.object(daily_training.training_return, 'back', return_value='world'))
        self.enterContext(patch.object(daily_training, '_back_in_world', return_value=True))

    def modules(self):
        return [m for m in self.task.build_modules() if m.module_id == 'training']

    def play(self, **kwargs):
        with acquire_window_lease() as lease:
            return self.modules()[0].run(self.task, lease, self.gateway, **kwargs)

    def test_goal_needs_both_switches_and_a_valid_spending_plan(self):
        original = self.task.config.copy()
        for change in ({AUTO: False}, {tr.ALLOW: False}, {cp.TRAIN_MODE_KEY: cp.MODE_NONE},
                       {cp.TRAIN_MODE_KEY: cp.MODE_COUNT}, {cp.TRAIN_ALL_PLAN_KEY: '坏清单'}):
            self.task.config = {**original, **change}
            self.assertEqual(self.modules(), [], change)
        self.choose.assert_not_called()
        self.task.executor.interaction.foreground_input.assert_not_called()

    def test_goal_leaves_weekly_plan_alone(self):
        self.task.config.update({'自动重案回顾': True, cp.WEEK_MODE_KEY: cp.MODE_COUNT, '永恒与瞬息次数': 1})
        modules = {m.module_id: m for m in self.task.build_modules()}
        self.assertIn('按培养目标', modules['training'].title)
        self.assertEqual(modules['weekly_review'].entries, (('永恒与瞬息', 1),))
        self.choose.assert_not_called()

    def test_default_goal_takes_priority_and_switching_off_uses_saved_target(self):
        self.task.config.update({tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE})
        with patch.object(tr, 'run_training', return_value='停在入口') as run:
            self.assertIn('按培养目标', self.modules()[0].title)
            self.play()
            self.assertEqual(run.call_args.kwargs['target'], '纯化实验')
            self.task.config[tg.GOAL] = False
            self.play()
            self.assertEqual(run.call_args.kwargs['target'], tr.EXERCISE)
        self.choose.assert_called_once()

    def test_unreadable_or_empty_without_backup_skips_and_continues(self):
        for error, reason in ((tr.TrainingSkip('未读到培养目标列表'), '未读到培养目标列表'),
                              (tg.NoGoal('没有可打目标'), '没选备用副本')):
            self.choose.side_effect = error
            self.task.config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config(
                () if isinstance(error, tg.NoGoal) else ('资金筹集',))
            follower = SimpleNamespace(module_id='roam', title='漫游', order=40, supports_menu=True,
                                       evidence_level=EvidenceLevel.PC_TEST, run=Mock(return_value=ModuleResult(
                                           'roam', ModuleStatus.COMPLETED, returned_home=True)))
            with patch.object(tr, 'run_training') as run:
                report = DailyOrchestrator(self.task, [*self.modules(), follower], self.gateway).run()
            self.assertEqual(report.modules[0].status, ModuleStatus.SKIPPED_NO_WORK)
            self.assertIn(reason, report.modules[0].note)
            self.assertEqual(report.action_count, 0)
            run.assert_not_called()
            follower.run.assert_called_once()
        self.assertEqual(self.back.call_count, 2)

    def test_no_goal_keeps_the_list_and_reports_fallback(self):
        from src.daily_flow.report import DailyReport, result_rows
        self.choose.side_effect = tg.NoGoal('没有可打目标')
        entries = (('资金筹集', 30), ('动机分析', 60))
        self.task.config.update({cp.TRAIN_MODE_KEY: cp.MODE_COUNT, tr.RATE: cp.RATE_AUTO,
                                 cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(entries)})
        def play(*args, receipt, charge_limits, **kw):
            receipt.verified = receipt.submitted = receipt.exited = True
            receipt.charged = charge_limits[0]
            return '已核验'

        with patch.object(tr, 'run_training', side_effect=play) as run:
            result = self.play()
        self.choose.assert_called_once()
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertEqual([(c.kwargs['target'], c.kwargs['charge_limits']) for c in run.call_args_list],
                         [('资金筹集', (30,)), ('动机分析', (60,))])
        report = DailyReport.create()
        report.modules.append(result)
        self.assertIn('改打', str(result_rows(report)))
        self.assertIn('动机分析', result.title)

    def test_unavailable_needs_safe_return_and_shares_potions(self):
        self.choose.side_effect = ['资金筹集', '纯化实验']
        self.task.config[cp.TRAIN_MODE_KEY] = cp.MODE_LEGACY
        with patch.object(tg, 'leave', return_value=True) as leave, patch.object(
                tr, 'run_training', side_effect=[tr.TargetUnavailable('没有副本直达按钮'), '停在入口']) as run:
            result = self.play()
        leave.assert_called_once()
        self.assertEqual(self.choose.call_args.args[-1], ['资金筹集'])
        first, second = (c.kwargs for c in run.call_args_list)
        self.assertIs(first['potions'], second['potions'])
        self.assertEqual(second['chosen'](), '纯化实验')
        self.assertIn('纯化实验', result.title)

    def test_no_second_return_or_retry_when_leave_failed(self):
        with patch.object(tg, 'leave', return_value=False), patch.object(
                tr, 'run_training', side_effect=tr.TargetUnavailable('没有副本直达按钮')):
            self.assertEqual(self.play().status, ModuleStatus.NOT_RETURNED)
        self.choose.assert_called_once()
        self.back.assert_not_called()

    def test_authorization_withdrawn_while_reading_never_starts_training(self):
        def withdraw(*args):
            self.task.config[tr.ALLOW] = False
            return '纯化实验'
        self.choose.side_effect = withdraw
        with patch.object(tr, 'run_training') as run:
            self.assertEqual(self.play().status, ModuleStatus.FAILED)
        run.assert_not_called()

    def test_window_resume_keeps_selected_target(self):
        self.task.wait_window_ready = Mock(return_value=True)
        self.task.recover_daily = Mock(return_value=None)
        self.task.config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config(('资金筹集',))
        def train(*args, receipt, **kwargs):
            if run.call_count == 1:
                raise blocked('所选窗口不在前台，已停止输入。')
            receipt.verified = receipt.submitted = receipt.exited = True
            return '已核验'

        with patch.object(tr, 'run_training', side_effect=train) as run:
            report = DailyOrchestrator(self.task, self.modules(), self.gateway).run()
        self.choose.assert_called_once()
        self.assertEqual([c.kwargs['target'] for c in run.call_args_list], ['纯化实验'] * 2)
        self.assertEqual(report.verified_count, 1)
        self.assertIn('纯化实验', report.modules[0].title)
        self.assertNotIn('资金筹集', report.modules[0].title)


class PendingJournal(NoPendingJournal):
    """已提交未核验时由领奖流程写下的待核记录（只在内存中模拟）。"""
    pending = False

    def has_pending(self):
        return self.pending


@skipIf(tr is None, '需要 NumPy')
class ResumeCountTests(TestCase):
    """#105 历练核验后短暂失焦：恢复前后同一回执只计一次。"""

    def setUp(self):
        DailyTrainingTests.setUp(self)
        self.task.config.update({tr.TARGET:'日常筹备','日常筹备':tr.EXERCISE, tr.ALLOW:True, tr.RATE:tr.DOUBLE})
        self.task._daily_simple_confirmed = True
        self.task.wait_window_ready = Mock(return_value=True)
        self.task.recover_daily = Mock(return_value=None)
        self.calls = 0

    def play(self, script, journal=None):
        """script 每项代表一次进入 run_training：(核验场数, 是否失焦打断, 是否已提交未核验)。"""
        if journal is not None:
            self.gateway = ActionGateway(self.task, journal)
        trainer = daily_training.DailyTraining(tr.EXERCISE)

        def train(task, native, lease, journal, *, receipt, **kwargs):
            rounds, interrupted, unverified = script[self.calls]
            self.calls += 1
            receipt.planned_runs = max(rounds, 1)
            for index in range(rounds):
                one = receipt if index == 0 else tr.TrainingReceipt()
                one.entered = one.submitted = one.verified = one.exited = True
                if index:
                    receipt.later_rounds.append(one)
            if unverified:
                receipt.entered = receipt.submitted = True
                journal.pending = True
            if interrupted:
                raise blocked('所选窗口不在前台，已停止输入。')
            return '已核对结算'

        with patch.object(tr, 'run_training', side_effect=train), \
                patch.object(self.task, 'in_world', return_value=True):
            report = DailyOrchestrator(self.task, [trainer], self.gateway).run()
        return report

    def counts(self, report):
        """总览、逐项结果、任务页摘要与保存报告四处的 (动作, 核验)。"""
        module = report.modules[0]
        with TemporaryDirectory() as folder:
            saved = json.loads(report.save(folder).read_text(encoding='utf8'))
        summary = report.to_observation().note
        shown = re.search(r'动作 (\d+) / 已核验 (\d+)', summary).groups()
        return {(report.action_count, report.verified_count),
                (module.actions, module.verified_actions),
                tuple(map(int, shown)),
                (saved['action_count'], saved['verified_count']),
                (saved['modules'][0]['actions'], saved['modules'][0]['verified_actions'])}

    def test_verified_rounds_interrupted_before_exit_count_once(self):
        for rounds in (0, 1, 2):
            with self.subTest(rounds=rounds):
                self.calls = 0
                self.task.wait_window_ready.reset_mock()
                report = self.play([(rounds, True, False), (0, False, False)])
                self.assertEqual(self.counts(report), {(rounds, rounds)})
                # 已提交后重进只读拒绝，不再进入历练；未提交时才重新进入。
                self.assertEqual(self.calls, 1 if rounds else 2)
                self.assertEqual(self.task.wait_window_ready.call_count, 1)
                self.assertEqual(len(report.modules), 1)

    def test_two_consecutive_resumes_count_each_receipt_once(self):
        report = self.play([(0, True, False), (1, True, False)])
        self.assertEqual(self.calls, 2)
        self.assertEqual(self.task.wait_window_ready.call_count, 2)
        self.assertEqual(self.counts(report), {(1, 1)})
        self.assertEqual(sum('从该项继续' in note for note in report.notes), 2)

    def test_resume_then_completion_keeps_count_and_status(self):
        report = self.play([(0, True, False), (2, False, False)])
        self.assertEqual(self.calls, 2)
        self.assertEqual(report.modules[0].status, ModuleStatus.COMPLETED)
        self.assertEqual(report.overall_status, 'completed')
        self.assertEqual(self.counts(report), {(2, 2)})

    def test_submitted_unverified_still_stops_without_resume(self):
        journal = PendingJournal()
        report = self.play([(0, True, True), (1, False, False)], journal=journal)
        self.assertEqual(self.calls, 1)
        self.task.wait_window_ready.assert_not_called()
        self.task.recover_daily.assert_not_called()
        self.assertEqual(report.modules[0].status, ModuleStatus.UNCERTAIN)
        self.assertTrue(report.pending)
        self.assertTrue(journal.pending)  # 待核记录原样保留
        self.assertEqual(self.counts(report), {(1, 0)})

    def test_receipt_identity_survives_dropped_references(self):
        """回执身份不能依赖对象地址：中断后换新回执、旧回执被回收，两场不同的回执仍各计一次。"""
        trainer = daily_training.DailyTraining(tr.EXERCISE)
        calls = []

        def train(task, native, lease, journal, *, receipt, **kwargs):  # 普通函数：不留调用参数引用
            calls.append(None)
            receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
            if len(calls) == 1:
                raise blocked('所选窗口不在前台，已停止输入。')
            return '已核对结算'

        def wait(lease, gateway):
            # 模拟日后重构：每次重进用新回执，旧回执不再被任何对象引用。
            old = weakref.ref(trainer.receipt)
            trainer.receipt = None
            self.assertIsNone(old())  # 旧回执已被回收，CPython 可能把同一地址给新回执
            trainer.receipt = tr.TrainingReceipt()
            return True
        self.task.wait_window_ready = wait
        # CPython 是否复用刚释放的地址不确定；这里让本模块内的 id() 恒为同一值，固定复现地址复用。
        with patch.object(tr, 'run_training', new=train), \
                patch.object(daily_training, 'id', new=lambda obj: 4242, create=True), \
                patch.object(self.task, 'in_world', return_value=True):
            report = DailyOrchestrator(self.task, [trainer], self.gateway).run()
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.counts(report), {(2, 2)})

    def test_receipt_serial_keeps_equality_and_stays_out_of_repr(self):
        one, two = tr.TrainingReceipt(), tr.TrainingReceipt()
        self.assertNotEqual(one.serial, two.serial)
        self.assertEqual(one, two)  # 序号不参与相等比较，原有判断不变
        self.assertIsNone(tr.TrainingReceipt.__hash__)
        self.assertNotIn('serial', repr(one))
        self.assertEqual(tr.replace(one).serial == one.serial, False)  # 复制出的新回执另有序号
        result = daily_training.TrainingResult('training', ModuleStatus.FAILED, submitted_receipts=frozenset({1}),
                                               verified_receipts=frozenset({1}))
        self.assertNotIn('receipts', repr(result))

    def test_counts_before_training_are_kept(self):
        """前一模块中断前已完成的动作照常计入，不因历练去重被清零。"""
        earlier = SimpleNamespace(module_id='mail', title='邮件', order=30, supports_menu=False,
                                  evidence_level=EvidenceLevel.PC_TEST, calls=0)

        def mail(task, lease, gateway):
            earlier.calls += 1
            if earlier.calls == 1:
                blocked('所选窗口不在前台，已停止输入。')
                return ModuleResult('mail', ModuleStatus.FAILED, '邮件', returned_home=False,
                                    actions=2, verified_actions=2)
            return ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', returned_home=True,
                                actions=1, verified_actions=1)
        earlier.run = mail
        trainer = daily_training.DailyTraining(tr.EXERCISE)
        script = [(1, True, False)]

        def train(task, native, lease, journal, *, receipt, **kwargs):
            script.pop(0)
            receipt.entered = receipt.submitted = receipt.verified = receipt.exited = True
            raise blocked('所选窗口不在前台，已停止输入。')
        with patch.object(tr, 'run_training', side_effect=train):
            report = DailyOrchestrator(self.task, [earlier, trainer], self.gateway).run()
        self.assertEqual(earlier.calls, 2)
        self.assertEqual((report.action_count, report.verified_count), (4, 4))
        self.assertEqual([(m.module_id, m.actions) for m in report.modules], [('mail', 1), ('training', 1)])
