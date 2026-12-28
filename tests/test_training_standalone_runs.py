"""独立「自动历练」的场数设置、核验场数与停止原因显示。只用替身，不开界面、不发输入。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from tests import test_training_cost_display as display

tr = display.tr


@unittest.skipIf(tr is None, '需要 NumPy')
class StandaloneRunsTests(display.StandaloneTrainingDisplayTests):
    # 复用父类的 TrainingTask 构造与替身，不重复运行父类测试。
    test_new_config_is_single_and_description_matches = None
    test_estimate_is_shown_before_training_and_reasons_block_promise = None

    def info(self):
        return dict(c.args for c in self.task.info_set.call_args_list)

    def test_old_standalone_config_gets_single_run_defaults(self):
        self.assertEqual((self.task.default_config[tr.RUNS], self.task.default_config[tr.BUDGET]), (1, 0))
        # OK Config.verify_config 对缺失键补默认值、保留类型相符的旧值，结果等同于下面的合并。
        old = {**self.task.default_config, tr.ALLOW: True, tr.RATE: tr.DOUBLE}
        plan = tr.estimate(old)
        self.assertEqual((plan.runs, plan.max_runs, plan.max_energy), (1, 1, 60))
        self.assertIn('单场', plan.text())

    def test_run_passes_receipt_and_shows_verified_rounds_and_reason(self):
        def train(task, *args, receipt, **kwargs):
            receipt.planned_runs = 3
            receipt.submitted = receipt.verified = receipt.exited = True
            receipt.later_rounds.append(tr.TrainingReceipt(entered=True, submitted=True, verified=True, exited=True))
            return '第 1 场：已核验\n第 2 场：已核验\n预算或剩余精力不足以领取下一场，已停止'

        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.RUNS: 3, tr.BUDGET: 60}
        with patch.object(tr, 'run_training', side_effect=train):
            self.task.run()
        info = self.info()
        self.assertIn('2 场', info[tr.ESTIMATE])
        self.assertEqual(info[tr.VERIFIED], '2/3')
        self.assertEqual(info[tr.STOP], '预算或剩余精力不足以领取下一场，已停止')

    def test_full_plan_has_no_stop_reason_and_takeover_shows_reason(self):
        def done(task, *args, receipt, **kwargs):
            receipt.planned_runs = 1  # 真实 run_training 读出策略后写入
            receipt.submitted = receipt.verified = receipt.exited = True
            return '已按单倍提交'

        self.task.config = {**self.task.default_config, tr.ALLOW: True}
        with patch.object(tr, 'run_training', side_effect=done):
            self.task.run()
        self.assertEqual(self.info()[tr.VERIFIED], '1/1')
        self.assertNotIn(tr.STOP, self.info())
        self.task.info_set.reset_mock()
        def takeover(task, *args, receipt, **kwargs):
            receipt.planned_runs = 1
            return '无入场前精力基线或未授权，战斗已停止，未领取或放弃奖励'

        with patch.object(tr, 'run_training', side_effect=takeover):
            self.task.run()
        self.assertEqual(self.info()[tr.VERIFIED], '0/1')
        self.assertIn('未领取', self.info()[tr.STOP])

    def test_error_mid_chain_shows_count_and_reason_then_propagates(self):
        def fail(task, *args, receipt, **kwargs):
            receipt.planned_runs = 3
            receipt.submitted = receipt.verified = receipt.exited = True
            receipt.later_rounds.append(tr.TrainingReceipt(entered=True, submitted=True))
            raise RuntimeError('领取结果未明')

        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.RUNS: 3, tr.BUDGET: 90}
        with patch.object(tr, 'run_training', side_effect=fail), self.assertRaisesRegex(RuntimeError, '未明'):
            self.task.run()
        self.assertEqual(self.info()[tr.VERIFIED], '1/3')
        self.assertEqual(self.info()[tr.STOP], '领取结果未明')

    def test_invalid_multi_run_budget_stops_before_input(self):
        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.RUNS: 3, tr.BUDGET: 0}
        with patch.object(tr, 'run_training', side_effect=tr.TrainingSkip('连续挑战须填写本轮总精力预算')):
            self.task.run()
        self.assertIn('总精力预算', self.info()['结果'])
        self.assertIn('总精力预算', self.info()[tr.ESTIMATE])


    def real_run(self, budget, runs=3, prepare_error=None, **change):
        """经真实 run_training 在任何输入前停止；prepare 只记录是否被调用。"""
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        executor = SimpleNamespace(interaction=SimpleNamespace(foreground_input=Mock(return_value=native)),
                                   feature_set=Mock())
        self.enterContext(patch.object(type(self.task), 'executor', property(lambda _: executor), create=True))
        prepare = Mock(side_effect=prepare_error)
        self.enterContext(patch.object(self.module, 'prepare', prepare))
        self.task.config = {**self.task.default_config, tr.ALLOW: True, tr.RUNS: runs, tr.BUDGET: budget, **change}
        self.task.run()
        return prepare

    def test_budget_below_one_round_stops_before_input_and_shows_planned_runs(self):
        prepare = self.real_run(20)
        prepare.assert_not_called()
        self.assertEqual(self.info()[tr.VERIFIED], '0/3')
        self.assertIn('低于单场费用', self.info()[tr.STOP])
        # 授权后预算不足时连接手也不做；提示只想接手当前战斗可关闭授权。
        self.assertIn(f'关闭「{tr.ALLOW}」', self.info()[tr.STOP])
        self.assertIn(f'关闭「{tr.ALLOW}」', self.info()[tr.ESTIMATE])

    def test_skip_during_prepare_keeps_planned_runs(self):
        prepare = self.real_run(90, prepare_error=tr.TrainingSkip('不在可识别的历练入口'))
        prepare.assert_called_once()
        self.assertEqual(self.info()[tr.VERIFIED], '0/3')
        self.assertIn('不在可识别的历练入口', self.info()[tr.STOP])

    def test_invalid_policy_shows_not_started_with_reason(self):
        prepare = self.real_run(0)
        prepare.assert_not_called()
        self.assertEqual(self.info()[tr.VERIFIED], '未开始')
        self.assertIn('总精力预算', self.info()[tr.STOP])

    def test_unauthorized_takeover_ignores_run_settings(self):
        prepare = self.real_run(20, prepare_error=tr.TrainingSkip('模拟停止'), **{tr.ALLOW: False})
        prepare.assert_called_once()  # 原单场接手流程照常进入，不领奖、不续战
        self.assertEqual(self.info()[tr.VERIFIED], '0/1')

    def test_budget_hint_is_short(self):
        text = self.task.config_description[tr.BUDGET]
        self.assertIn('含首场', text)
        self.assertIn('多场必填', text)
        self.assertLessEqual(len(text), 40)

if __name__ == '__main__':
    unittest.main()
