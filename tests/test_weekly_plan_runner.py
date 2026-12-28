"""WeeklyPlanModule 的离线编排测试：不读画面、不发输入；只证明逐场授权/计数/停手逻辑。"""
import unittest
from types import SimpleNamespace

from src.daily_flow import consumption_plan as cp, reward_budget
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.modules import weekly_plan_runner as wpr
from src.daily_flow.modules import weekly_review
from src.daily_flow.modules.weekly_review import WeeklyLedger


D0, D1 = weekly_review.DUNGEONS[:2]


def config(d0=0, d1=0, mode=cp.MODE_ALL):
    return {cp.WEEK_MODE_KEY: mode, cp.WEEK_COUNT_PLAN_KEY: '[]',
            cp.WEEK_COUNT_KEYS[D0]: d0, cp.WEEK_COUNT_KEYS[D1]: d1}


def result(status, *, actions=1, verified=1, home=True, note='完成'):
    return ModuleResult('weekly_review', status, '重案回顾（每周）', EvidenceLevel.PC_TEST,
                        actions=actions, verified_actions=verified, returned_home=home, note=note)


class FakeSingle:
    calls = []
    script = []

    def __init__(self, ledger, *, dungeon, claim_allowed):
        self.args = (ledger, dungeon, claim_allowed)
        FakeSingle.calls.append((ledger, dungeon, claim_allowed))

    def run(self, task, lease, gateway, *, keep_menu=False):
        outcome = FakeSingle.script.pop(0)
        if callable(outcome):
            outcome = outcome(task) or outcome
        return outcome


class WeeklyPlanModuleTests(unittest.TestCase):
    def setUp(self):
        self.original = wpr.weekly_review_runner.WeeklyReviewModule
        wpr.weekly_review_runner.WeeklyReviewModule = FakeSingle
        FakeSingle.calls = []
        FakeSingle.script = []
        self.ledger = WeeklyLedger.__new__(WeeklyLedger)
        self.task = SimpleNamespace(config=config(2, 1), weekly_only=True)

    def tearDown(self):
        wpr.weekly_review_runner.WeeklyReviewModule = self.original

    def run_module(self, entries=((D0, 2), (D1, 1))):
        module = wpr.WeeklyPlanModule(entries, ledger=self.ledger)
        return module.run(self.task, object(), object())

    def use_shared_budget(self, *, limit, reserve=0):
        self.task.config.update({reward_budget.ENABLED: True, reward_budget.ENERGY_LIMIT: limit,
                                 reward_budget.ENERGY_RESERVE: reserve})
        self.task.shared_budget = reward_budget.SharedBudget.start(self.task.config)
        return self.task.shared_budget.energy

    def test_budget_remaining_after_two_claims_finishes_before_third_battle(self):
        self.task.config = config(3, 0)
        self.use_shared_budget(limit=120)
        balances = iter((180, 120, 60))

        def completed_claim(task):
            before = next(balances)
            after = before - 60
            energy = task.shared_budget.energy
            token = f'claim-{before}'
            self.assertTrue(energy.begin(token, 60, balance=before, authorized=60))
            self.assertTrue(energy.confirm(token, balance=after, verified=True))
            return result(ModuleStatus.COMPLETED)

        FakeSingle.script = [completed_claim] * 3
        done = self.run_module(entries=((D0, 3),))
        self.assertIs(done.status, ModuleStatus.COMPLETED)
        self.assertEqual(len(FakeSingle.calls), 2)
        self.assertEqual((done.actions, done.verified_actions, done.returned_home), (2, 2, True))
        self.assertIn('共享精力预算不允许再领一场（共享额度剩余 0，不足 60）', done.note)
        self.assertEqual((self.task.shared_budget.energy.spent, self.task.shared_budget.energy.remaining), (120, 0))
        self.assertIsNone(self.task.shared_budget.energy.pending)
        self.assertFalse(self.task.shared_budget.locked)

    def test_verified_charge_without_exact_balance_stops_before_next_battle_after_regen(self):
        self.task.config = config(2, 0)
        energy = self.use_shared_budget(limit=120)

        def completed_claim(task):
            self.assertTrue(energy.begin('claim-regen', 60, balance=180, authorized=60))
            # 结算后自然恢复使精确扣减不成立，生产路径走固定价格到账核验，余额读数清空。
            self.assertTrue(energy.confirm_charge('claim-regen', 60, verified=True))
            return result(ModuleStatus.COMPLETED)

        FakeSingle.script = [completed_claim, lambda _: self.fail('余额受恢复影响时不应硬开下一场')]
        done = self.run_module(entries=((D0, 2),))
        self.assertIs(done.status, ModuleStatus.COMPLETED)
        self.assertEqual(len(FakeSingle.calls), 1)
        self.assertEqual((done.actions, done.verified_actions, done.returned_home), (1, 1, True))
        self.assertIn('扣费已核验、余额读数受自然恢复影响，无法精确预检下一场，未进入下一场。', done.note)
        self.assertIsNone(energy.balance)
        self.assertEqual((energy.spent, energy.remaining), (60, 60))
        self.assertIsNone(energy.pending)
        self.assertFalse(self.task.shared_budget.locked)

    def test_not_enough_energy_ends_the_plan_without_trying_the_other_dungeon(self):
        """精力不够时另一个副本也一样领不到：到此收尾，不算失败；前面领到的照算。"""
        poor = result(ModuleStatus.SKIPPED_NO_WORK, actions=0, verified=0, note='当前精力不够 60，没有进去打')
        for before, status in ((0, ModuleStatus.SKIPPED_NO_WORK), (1, ModuleStatus.COMPLETED)):
            with self.subTest(before=before):
                FakeSingle.calls, FakeSingle.script = [], [result(ModuleStatus.COMPLETED)]*before+[poor]
                done = self.run_module()
                self.assertIs(done.status, status)
                self.assertIs(done.returned_home, True)
                self.assertEqual(len(FakeSingle.calls), before+1)
                self.assertEqual(done.verified_actions, before)
                self.assertIn('精力不够 60', done.note)

    def test_revoked_second_battle_after_first_completed_is_partial(self):
        FakeSingle.script = [result(ModuleStatus.COMPLETED),
                             result(ModuleStatus.NOT_AUTHORIZED, actions=1, verified=0, home=False,
                                    note='领奖前复核当前入口授权/本轮周本计划未通过：次数已变化')]
        done = self.run_module()
        self.assertIs(done.status, ModuleStatus.PARTIAL)
        self.assertEqual(len(FakeSingle.calls), 2)
        self.assertEqual((done.actions, done.verified_actions, done.returned_home), (2, 1, False))
        self.assertIn(f'第 1 场 · {D0}：完成', done.note)
        self.assertIn('领奖前复核当前入口授权/本轮周本计划未通过：次数已变化', done.note)
        self.assertNotIn('第 2 场', done.note)

    def test_daily_toggle_off_after_first_claim_stops_before_second_battle(self):
        self.task = SimpleNamespace(
            config={**config(2, 0), wpr.DAILY_WEEKLY_TOGGLE_KEY: True}, weekly_only=False)

        def completed_then_turn_off(task):
            task.config[wpr.DAILY_WEEKLY_TOGGLE_KEY] = False
            return result(ModuleStatus.COMPLETED)

        FakeSingle.script = [completed_then_turn_off, lambda _: self.fail('总开关关闭后不应启动第二场')]
        done = self.run_module(entries=((D0, 2),))
        self.assertIs(done.status, ModuleStatus.PARTIAL)
        self.assertEqual(len(FakeSingle.calls), 1)
        self.assertEqual((done.actions, done.verified_actions), (1, 1))
        self.assertIn(f'第 1 场 · {D0}：完成', done.note)
        self.assertIn(f'一键日常的「{wpr.DAILY_WEEKLY_TOGGLE_KEY}」已关闭', done.note)
        self.assertNotIn('第 2 场', done.note)

    def test_zero_balance_after_prior_task_skips_before_first_weekly_battle(self):
        self.task.config = config(1, 0)
        energy = self.use_shared_budget(limit=120)
        self.assertTrue(energy.begin('training-before', 60, balance=60, authorized=60))
        self.assertTrue(energy.confirm('training-before', balance=0, verified=True))
        FakeSingle.script = [lambda _: self.fail('预算为零时不应进入周本')]
        done = self.run_module(entries=((D0, 1),))
        self.assertIs(done.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertEqual(FakeSingle.calls, [])
        self.assertEqual((done.actions, done.verified_actions, done.returned_home), (0, 0, True))
        self.assertIn('共享精力预算不允许再领一场（余额 0 扣除 60 后低于预留 0）', done.note)
        self.assertFalse(self.task.shared_budget.locked)

    def test_runs_entries_in_order_sharing_ledger_and_granting_claim(self):
        FakeSingle.script = [result(ModuleStatus.COMPLETED)] * 3
        done = self.run_module()
        self.assertIs(done.status, ModuleStatus.COMPLETED)
        self.assertEqual((done.actions, done.verified_actions, done.returned_home), (3, 3, True))
        self.assertEqual([call[1] for call in FakeSingle.calls], [D0, D0, D1])
        self.assertTrue(all(call[0] is self.ledger and call[2] is True for call in FakeSingle.calls))
        self.assertIn('已核验领奖并回到大世界 3 场', done.note)

    def test_cooldown_of_one_dungeon_continues_with_next_dungeon(self):
        FakeSingle.script = [result(ModuleStatus.SKIPPED_COOLDOWN, actions=0, verified=0,
                                    note=f'「{D0}」本周可收取次数为 0/3，已记录本周已用尽并回到大世界。'),
                             result(ModuleStatus.COMPLETED)]
        done = self.run_module()
        self.assertIs(done.status, ModuleStatus.COMPLETED)
        self.assertEqual((done.actions, done.verified_actions), (1, 1))
        self.assertEqual([call[1] for call in FakeSingle.calls], [D0, D1])
        self.assertIn('已用尽', done.note)

    def test_all_dungeons_exhausted_reports_skipped_cooldown_without_input_replay(self):
        self.task.config = config(2, 0)
        FakeSingle.script = [result(ModuleStatus.SKIPPED_COOLDOWN, actions=0, verified=0,
                                    note=f'「{D0}」本周可收取次数为 0/3，已记录本周已用尽并回到大世界。')]
        done = self.run_module(entries=((D0, 2),))
        self.assertIs(done.status, ModuleStatus.SKIPPED_COOLDOWN)
        self.assertEqual(len(FakeSingle.calls), 1)
        self.assertEqual((done.actions, done.verified_actions), (0, 0))

    def test_uncertain_or_failed_stops_immediately_and_aggregates_prior_actions(self):
        for status in (ModuleStatus.UNCERTAIN, ModuleStatus.FAILED, ModuleStatus.UNCONFIRMED,
                       ModuleStatus.NOT_RETURNED, ModuleStatus.NOT_IMPLEMENTED):
            with self.subTest(status=status):
                FakeSingle.calls = []
                FakeSingle.script = [result(ModuleStatus.COMPLETED),
                                     result(status, home=False, actions=1, verified=0,
                                            note='未确认/待核验结果')]
                self.task.config = config(2, 1)
                done = self.run_module()
                self.assertIs(done.status, status)
                self.assertEqual(len(FakeSingle.calls), 2)
                self.assertEqual((done.actions, done.verified_actions, done.returned_home), (2, 1, False))
                self.assertIn('未确认/待核验结果', done.note)

    def test_setting_change_mid_run_stops_before_any_more_input(self):
        def turn_off(task):
            task.config[cp.WEEK_MODE_KEY] = cp.MODE_NONE
        FakeSingle.script = [turn_off, result(ModuleStatus.COMPLETED)]
        # 第一场开战前计划有效；Fake 在返回前关掉设置，下一场必须先复核再停。
        saved = FakeSingle.run
        def after(self_, task, lease, gateway, *, keep_menu=False):
            saved(self_, task, lease, gateway, keep_menu=keep_menu)
            turn_off(task)
            return result(ModuleStatus.COMPLETED)
        FakeSingle.run = after
        try:
            done = self.run_module()
        finally:
            FakeSingle.run = saved
        self.assertIs(done.status, ModuleStatus.PARTIAL)
        self.assertEqual(len(FakeSingle.calls), 1)
        self.assertIn('尚未选择重案回顾', done.note)
        self.assertIn('已核验领奖并回到大世界 1 场', done.note) if '已核验' in done.note else None

    def test_invalid_or_mismatched_plan_is_not_authorized_before_constructing_runner(self):
        self.task.config = config(0, 0)
        done = self.run_module(entries=((D0, 1),))
        self.assertIs(done.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertEqual(FakeSingle.calls, [])
        self.task.config = config(2, 1)
        done = self.run_module(entries=((D0, 1),))
        self.assertIs(done.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertEqual(FakeSingle.calls, [])

    def test_assemble_switch_is_left_to_single_runner_and_does_not_expand_authorization(self):
        self.task.config[wpr.weekly_review_runner.ASSEMBLE_KEY] = True
        assemble_key = wpr.weekly_review_runner.ASSEMBLE_KEY
        FakeSingle.script = [result(ModuleStatus.NOT_IMPLEMENTED, actions=0, verified=0,
                                    note=f'「{assemble_key}」尚未实机验证')]
        done = self.run_module()
        self.assertIs(done.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertEqual(len(FakeSingle.calls), 1)


if __name__ == '__main__':
    unittest.main()
