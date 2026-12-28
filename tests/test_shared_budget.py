"""#374 合成读数，不证明实际到账。"""
import unittest

from src.daily_flow.reward_budget import ResourceBudget


class SharedBudgetTests(unittest.TestCase):
    def test_reserve_and_task_limit_both_apply(self):
        travel = ResourceBudget(40, 70)
        self.assertEqual(travel.available(balance=100, authorized=100), 30)
        self.assertEqual(travel.available(balance=100, authorized=5), 5)
        self.assertFalse(travel.begin('coffee:1', 40, balance=100, authorized=40))
        self.assertFalse(travel.begin('coffee:1', 20, balance=100, authorized=0))
        self.assertIsNone(travel.pending)

    def test_handoff_never_refills_global_limit(self):
        travel = ResourceBudget(40, 0)
        stamina = ResourceBudget(90, 30)
        self.assertTrue(travel.begin('coffee:1', 20, balance=100, authorized=20))
        self.assertTrue(stamina.begin('training:1', 60, balance=120, authorized=60))
        self.assertTrue(travel.confirm('coffee:1', balance=80, verified=True))
        self.assertFalse(travel.confirm('coffee:1', balance=80, verified=True))
        self.assertFalse(travel.begin('coffee:1', 20, balance=100, authorized=40))
        self.assertEqual(travel.available(balance=120, authorized=50), 20)
        self.assertTrue(travel.begin('vine:2', 20, balance=120, authorized=50))
        self.assertTrue(travel.confirm('vine:2', balance=100, verified=True))
        self.assertEqual((travel.spent, travel.remaining), (40, 0))
        self.assertTrue(stamina.confirm('training:1', balance=60, verified=True))
        self.assertTrue(stamina.begin('weekly:2', 30, balance=60, authorized=30))
        self.assertEqual(stamina.spent, 60)

    def test_unverified_or_conflicting_receipt_keeps_lock_even_on_resume(self):
        for token, balance, verified in [('wrong', 80, True), ('a', None, True), ('a', 100, True),
                                         ('a', 79, True), ('a', 80, False), ('a', 80, 1)]:
            with self.subTest(token=token, balance=balance, verified=verified):
                budget = ResourceBudget(40, 0)
                self.assertTrue(budget.begin('a', 20, balance=100, authorized=20))
                self.assertFalse(budget.confirm(token, balance=balance, verified=verified))
                resumed = ResourceBudget.resume(budget.snapshot())
                self.assertEqual(resumed.pending, 'a')
                self.assertEqual(resumed.available(balance=100, authorized=40), 0)
                self.assertFalse(resumed.begin('b', 20, balance=100, authorized=20))
                self.assertEqual(resumed.spent, 0)
                self.assertTrue(resumed.confirm('a', balance=80, verified=True))
                restored = ResourceBudget.resume(resumed.snapshot())
                self.assertEqual(restored.remaining, 20)
                self.assertFalse(restored.begin('a', 20, balance=80, authorized=20))

    def test_invalid_values_never_authorize(self):
        for value in (None, False, True, -1, '20', 20.0):
            with self.assertRaises(ValueError):
                ResourceBudget(value, 0)
            budget = ResourceBudget(40, 0)
            self.assertEqual(budget.available(balance=value, authorized=20), 0)
            self.assertEqual(budget.available(balance=100, authorized=value), 0)
            self.assertFalse(budget.begin('a', value, balance=100, authorized=40))
        self.assertFalse(ResourceBudget(0, 0).begin('a', 5, balance=100, authorized=5))

    def test_corrupt_snapshot_rejected(self):
        for invalid in (None, {}, {'limit': 40}, {'limit': 40, 'reserve': 0, 'entries': [['a', 10, 30, True]]}):
            with self.assertRaises(ValueError):
                ResourceBudget.resume(invalid)

    def test_json_round_trip_rejects_duplicates_and_spending_while_pending(self):
        import json
        budget = ResourceBudget(40, 70)
        self.assertTrue(budget.begin('coffee:1', 20, balance=100, authorized=20))
        state = json.loads(json.dumps(budget.snapshot()))
        self.assertEqual(ResourceBudget.resume(state).pending, 'coffee:1')
        state['entries'].append(['vine:2', 5, 80, 75])
        with self.assertRaises(ValueError):
            ResourceBudget.resume(state)
        state['entries'][0][-1] = 80
        self.assertEqual(ResourceBudget.resume(state).spent, 25)
        state['entries'][1][0] = 'coffee:1'
        with self.assertRaises(ValueError):
            ResourceBudget.resume(state)
        self.assertEqual(budget.pending, 'coffee:1')
        self.assertEqual(budget.spent, 0)


class DailyLedgerTests(unittest.TestCase):
    def test_legacy_config_and_rejected_values(self):
        from src.daily_flow import reward_budget as rb
        self.assertIsNone(rb.SharedBudget.start({'领取次数': 10}))
        self.assertIsNone(rb.SharedBudget.start({rb.TRIP_LIMIT: 100}))
        for value in (True, '0', -1, 301):
            with self.assertRaises(ValueError):
                rb.SharedBudget.start({rb.ENABLED: True, rb.TRIP_LIMIT: value})

    def test_resume_adapter_and_new_round(self):
        from src.daily_flow import reward_budget as rb
        from src.daily_flow.daily_resume import BudgetSnapshot
        config = {rb.ENABLED: True, rb.ENERGY_LIMIT: 90, rb.TRIP_LIMIT: 40}
        shared = rb.SharedBudget.start(config)
        self.assertTrue(shared.energy.begin('training:1', 60, balance=120, authorized=60))
        self.assertFalse(shared.energy.confirm_charge('training:1', 30, verified=True))
        self.assertTrue(BudgetSnapshot.from_shared_budget(shared).locked)
        self.assertTrue(shared.energy.confirm_charge('training:1', 60, verified=True))
        self.assertEqual(ResourceBudget.resume(shared.energy.snapshot()).remaining, 30)
        view = BudgetSnapshot.from_shared_budget(shared)
        self.assertEqual((view.energy_used, view.energy_remaining, view.idle_trip_remaining), (60, 30, 40))
        self.assertTrue(view.confirmed)
        self.assertEqual(rb.SharedBudget.start(config).energy_remaining, 90)
        self.assertEqual(shared.energy_remaining, 30)

    def test_daily_preview_report_and_cleanup(self):
        from unittest.mock import MagicMock, patch
        from src.daily_flow import reward_budget as rb
        from src.daily_flow.report import DailyReport
        try:
            from src.tasks import DailyUnifiedTask as module
        except ModuleNotFoundError as exc:
            if exc.name != 'ok':
                raise
            self.skipTest('需要 OK')
        executor = MagicMock()
        task = module.DailyUnifiedTask(executor=executor, app=None)
        task.config = {**task.default_config, '保存执行报告': False, '咖啡工坊': True,
                       rb.ENABLED: True, rb.TRIP_LIMIT: 40, rb.TRIP_RESERVE: 70}
        coffee = type('CoffeeTask', (), {'config': {'领取次数': 5}})()
        executor.onetime_tasks = [coffee]
        report = DailyReport.create().finish('completed')

        def run_extra(daily, result, keys):
            coffee.within = daily
            ledger = rb.shared_resource(coffee, 'idle_trip')
            self.assertTrue(ledger.begin('coffee', 20, balance=100, authorized=40))
            self.assertTrue(ledger.confirm('coffee', balance=80, verified=True))
            ledger.blocked(20, balance=80, authorized=20)
            coffee.within = None
            self.assertIsNone(rb.shared_resource(coffee, 'idle_trip'))
            return False

        with patch.object(module, 'DailyOrchestrator') as orchestrator, patch.object(module, 'ActionJournal') as journal, \
                patch.object(module.og, 'my_app', MagicMock(), create=True), \
                patch.object(module.DailyUnifiedTask, 'check_runtime'), patch.object(module.extras, 'run', run_extra):
            journal.return_value.for_module.return_value.has_pending.return_value = False
            orchestrator.return_value.run.return_value = report
            task.run()
        self.assertIn('预计最多消耗 40', task.info['共享行程预览'])
        self.assertIn('已核验消耗 20，剩余额度 20', task.info['共享行程结算'])
        self.assertIn('低于预留 70', task.info['共享行程结算'])
        self.assertIn(task.info['共享行程结算'], report.notes)
        task.clear_results()
        self.assertNotIn('共享行程结算', task.info)

    def test_fresh_round_reads_old_trip_lock_without_blocking_energy(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.daily_flow import reward_budget as rb
        from src.daily_flow.contracts import ActionPlan
        from src.daily_flow.journal import ActionJournal
        with TemporaryDirectory() as folder:
            journal = ActionJournal(Path(folder)/'pending.json', Path(folder)/'estate.txt')
            scope = journal.for_module('vine')
            token = scope.begin(ActionPlan('vine', 'vine_reward', 'result', 'vine_claim', '领奖', mutating=True))
            shared = rb.SharedBudget.start({rb.ENABLED: True, rb.TRIP_LIMIT: 40, rb.ENERGY_LIMIT: 60})
            shared.check_records(journal)
            self.assertTrue(shared.locked)
            self.assertEqual(shared.idle_trip.available(balance=200, authorized=40), 0)
            self.assertEqual(shared.energy.available(balance=200, authorized=60), 60)
            self.assertIn('待核验', list(shared.summary())[1])
            self.assertTrue(scope.has_pending())
            self.assertTrue(token)

    def test_settings_are_visible_only_when_enabled(self):
        from unittest.mock import MagicMock
        from src.daily_flow import reward_budget as rb
        try:
            from src.tasks.DailyUnifiedTask import DailyUnifiedTask
        except ModuleNotFoundError as exc:
            if exc.name not in ('ok', 'PySide6', 'pyappify'):
                raise
            self.skipTest(f'需要 {exc.name}')
        task = DailyUnifiedTask(executor=MagicMock(), app=None)
        task.config = dict(task.default_config)
        self.assertIn(rb.ENABLED, task.advanced_keys)
        self.assertEqual(task.config_type[rb.ENABLED]['sub_configs'][True], list(rb.MAXIMUM))
        self.assertFalse(task.config[rb.ENABLED])
        # OK 的桌面任务页依赖 Windows ctypes.windll。其他平台仍验证原生配置。
        import sys
        if sys.platform != 'win32':
            return
        from src.look import desk
        fields = next(row[5] for _, rows in desk.daily_items(task) for row in rows if row[1] == '运行')
        self.assertIn(rb.ENABLED, fields)
        self.assertFalse(task.config[rb.ENABLED])
        self.assertTrue(set(rb.MAXIMUM).isdisjoint(desk.shown(task, fields)))
        task.config[rb.ENABLED] = True
        self.assertTrue(set(rb.MAXIMUM).issubset(desk.shown(task, fields)))
