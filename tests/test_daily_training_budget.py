"""#142 一键日常历练不设场数：按实际余额、领取倍率、剩余预算和预留精力逐场续战。

用替身 execute 模拟每场的入场余额与结算回执，只验证续战决策；不连接游戏、不发输入。
"""
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import NoPendingJournal

try:
    from src.daily_flow.modules import daily_training, training_run as tr
    from tests import test_daily_training
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    tr = None


class Game:
    """入场前读到的余额、每场扣费和回执。outcomes[i] 决定第 i 场的回执。"""

    def __init__(self, task, balance, outcomes=None, on_round=None):
        self.task, self.balance, self.outcomes = task, balance, outcomes or {}
        self.on_round = on_round or {}
        self.calls = []

    def execute(self, task, native, lease, journal, sample, guard, *, receipt, expected_energy=None,
                reserve=0, **kwargs):
        index = len(self.calls)
        self.calls.append(expected_energy)
        fee = tr.cost(task)
        if expected_energy is not None and expected_energy != self.balance:
            raise tr.TrainingSkip('精力读数和上场扣减不符')  # 真实 execute 同样不入场
        if self.balance < fee or (reserve and self.balance - fee < reserve):
            raise tr.TrainingSkip('入场前核实余额不足或低于预留')
        outcome = self.outcomes.get(index, 'ok')
        receipt.entered = True
        receipt.energy_before = None if outcome == 'unread' else self.balance
        if outcome == 'unclear':
            receipt.submitted = True
            raise RuntimeError('历练领取结果不明，不重试')
        receipt.submitted = True
        receipt.verified = outcome != 'unverified'
        receipt.exited = receipt.verified
        if receipt.verified:
            self.balance -= fee
        if index in self.on_round:
            self.on_round[index](self)
        return '已核验'


@skipIf(tr is None, '需要 NumPy')
class DailyBudgetRunTests(TestCase):
    def run_daily(self, balance, *, rate=None, budget=180, reserve=0, outcomes=None, on_round=None, runs=None):
        config = {tr.ALLOW: True, tr.RATE: rate or tr.SINGLE, tr.BUDGET: budget, tr.RESERVE: reserve}
        if runs is not None:
            config[tr.RUNS] = runs  # 旧版残留的场数键对一键日常不起作用
        task = SimpleNamespace(config=config, info_set=Mock())
        game = Game(task, balance, outcomes, on_round)
        receipt = tr.TrainingReceipt()
        with patch.object(tr, 'execute', side_effect=game.execute):
            try:
                policy = tr.RunPolicy.read(task, daily=True)
                message = tr.run_rounds(policy, task, Mock(), Mock(), NoPendingJournal(), Mock(), lambda: None,
                                        target=tr.EXERCISE, receipt=receipt, direct_only=True)
            except RuntimeError as error:
                message = error
        verified = sum(r.verified for r in receipt.rounds)
        return game, receipt, verified, message

    def test_authorised_daily_exceeds_three_rounds(self):
        for balance, budget, rate, expected in ((240, 180, tr.SINGLE, 6), (240, 480, tr.SINGLE, 8),
                                                (480, 480, tr.SINGLE, 16), (240, 240, tr.DOUBLE, 4)):
            with self.subTest(balance=balance, budget=budget, rate=rate):
                game, receipt, verified, _ = self.run_daily(balance, rate=rate, budget=budget, runs=3)
                self.assertEqual(verified, expected)
                self.assertGreater(verified, 3)
                self.assertEqual(len(game.calls), expected)
                # 第二场起都以上场核验后的余额为基线。
                self.assertEqual(game.calls[1:], [balance - i*tr.cost(SimpleNamespace(config={tr.RATE: rate}))
                                                  for i in range(1, expected)])

    def test_budget_stops_before_overspending(self):
        game, receipt, verified, message = self.run_daily(240, budget=100)
        self.assertEqual((verified, len(game.calls)), (3, 3))
        self.assertEqual(receipt.planned_runs, 3)
        game, receipt, verified, message = self.run_daily(240, budget=0)
        self.assertEqual((verified, len(game.calls)), (1, 1))  # 预算 0 只打一场，不是不限量

    def test_balance_stops_when_next_round_is_unaffordable(self):
        game, receipt, verified, message = self.run_daily(100)
        self.assertEqual((verified, len(game.calls)), (3, 3))
        self.assertIs(getattr(receipt, 'limit_reached', None), True)
        self.assertIn('不足以领取下一场', message)

    def test_reserve_stops_and_is_checked_against_verified_balance(self):
        game, receipt, verified, message = self.run_daily(240, budget=480, reserve=90)
        self.assertEqual(verified, 5)  # 240→90，下一场会低于预留
        self.assertIs(getattr(receipt, 'limit_reached', None), True)
        self.assertIn('低于预留 90', message)

    def test_multiplier_or_authorisation_change_stops_further_spending(self):
        for change in ({tr.RATE: tr.DOUBLE}, {tr.ALLOW: False}, {tr.RATE: '无效'}):
            with self.subTest(change=change):
                game, receipt, verified, message = self.run_daily(
                    240, on_round={0: lambda game, c=change: game.task.config.update(c)})
                self.assertEqual((verified, len(game.calls)), (1, 1))
                self.assertIs(getattr(receipt, 'limit_reached', None), False)
                self.assertIn('已变化', message)

    def test_abnormal_receipts_stop_without_another_round(self):
        for outcome in ('unverified', 'unread'):
            with self.subTest(outcome=outcome):
                game, receipt, verified, message = self.run_daily(240, outcomes={1: outcome})
                self.assertEqual(len(game.calls), 2)
                self.assertIs(getattr(receipt, 'limit_reached', None), False)
        game, receipt, verified, message = self.run_daily(240, outcomes={2: 'unclear'})
        self.assertIsInstance(message, RuntimeError)
        self.assertEqual((verified, len(game.calls)), (2, 3))

    def test_unexpected_balance_does_not_continue(self):
        # 上一场后实际余额与扣减不符（如另有消耗）：下一场不入场。
        game, receipt, verified, message = self.run_daily(240, on_round={0: lambda game: setattr(game, 'balance', 199)})
        self.assertEqual((verified, len(game.calls)), (1, 2))
        self.assertIn('不符', message)

    def test_verified_reserve_refusal_on_later_round_is_a_normal_limit(self):
        # 审查 N2：入场前核实余额后因预留拒绝，与预计值停止同样算正常到达上限；读数不符仍是异常。
        limit = getattr(tr, 'LimitReached', None)
        self.assertIsNotNone(limit, '缺少区分正常上限的拒绝类型')
        self.assertTrue(issubclass(limit, tr.TrainingSkip))
        for error, expected in ((limit('入场前核实余额 60，扣除本场 30 后低于预留 45，未进入'), True),
                                (tr.TrainingSkip('精力读数和上场扣减不符（应剩 210），不继续挑战'), False),
                                (tr.TrainingSkip('入场前未确认精力与授权，未进入'), False)):
            with self.subTest(error=str(error)):
                game = Game(None, 240)
                original = game.execute

                def execute(*args, error=error, **kwargs):
                    if len(game.calls) == 1:
                        game.calls.append(None)
                        raise error
                    return original(*args, **kwargs)
                task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.BUDGET: 180}, info_set=Mock())
                receipt = tr.TrainingReceipt()
                with patch.object(tr, 'execute', side_effect=execute):
                    message = tr.run_rounds(tr.RunPolicy.read(task, daily=True), task, Mock(), Mock(),
                                            NoPendingJournal(), Mock(), lambda: None, target=tr.EXERCISE,
                                            receipt=receipt, direct_only=True)
                self.assertEqual(len(game.calls), 2)
                self.assertIs(getattr(receipt, 'limit_reached', None), expected)
                self.assertIn('第 2 场未入场', message)

    def test_standalone_keeps_round_count(self):
        task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE, tr.RUNS: 3, tr.BUDGET: 180},
                               info_set=Mock())
        game = Game(task, 240)
        policy = tr.RunPolicy.read(task)
        with patch.object(tr, 'execute', side_effect=game.execute):
            tr.run_rounds(policy, task, Mock(), Mock(), NoPendingJournal(), Mock(), lambda: None,
                          target=tr.EXERCISE, receipt=tr.TrainingReceipt())
        self.assertEqual(len(game.calls), 3)


@skipIf(tr is None, '需要 NumPy')
class DailyModuleStatusTests(TestCase):
    """接到 DailyTraining：按上限正常停下记为完成；未授权不进入历练。"""

    def setUp(self):
        test_daily_training.DailyTrainingTests.setUp(self)
        self.task.config.update({tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True,
                                 tr.RATE: tr.SINGLE, tr.BUDGET: 480})
        self.task._daily_simple_confirmed = True

    def play(self, balance, outcomes=None):
        game = Game(self.task, balance, outcomes)

        def train(task, native, lease, journal, *, target, receipt, direct_only, **kwargs):
            policy = tr.RunPolicy.read(task, daily=direct_only)
            with patch.object(tr, 'execute', side_effect=game.execute):
                return tr.run_rounds(policy, task, native, lease, journal, Mock(), lambda: None,
                                     target=target, receipt=receipt, direct_only=direct_only)

        with acquire_window_lease() as lease, patch.object(tr, 'run_training', side_effect=train), \
                patch.object(self.task, 'in_world', return_value=True):
            return game, daily_training.DailyTraining(tr.EXERCISE).run(self.task, lease, self.gateway)

    def test_balance_limited_run_of_more_than_three_is_completed(self):
        game, result = self.play(150)
        self.assertEqual(len(game.calls), 5)
        self.assertEqual((result.status, result.verified_actions), (ModuleStatus.COMPLETED, 5))

    def test_unverified_receipt_is_uncertain_not_completed(self):
        game, result = self.play(240, {1: 'unverified'})
        self.assertEqual(len(game.calls), 2)
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)

    def test_unauthorised_never_starts(self):
        self.task.config[tr.ALLOW] = False
        with patch.object(tr, 'run_training') as run, acquire_window_lease() as lease:
            result = daily_training.DailyTraining(tr.EXERCISE).run(self.task, lease, self.gateway)
        run.assert_not_called()
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.task.executor.interaction.foreground_input.assert_not_called()
