"""模拟领奖窗口与城中动向，使用真实的待核记录和共享预算。"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow import reward_budget
from tests import test_street_hunt as sim


@unittest.skipIf(sim.hunt is None, '需要 NumPy 与 OpenCV')
class SharedStreetTests(sim.Records):
    def setUp(self):
        super().setUp()
        self.street = sim.Street(page='offer')
        self.budget = reward_budget.ResourceBudget(30, 0)
        self.pending = self.journal.for_module('street')
        self.task = SimpleNamespace(config={sim.hunt.CLAIMS: 3}, sleep=self.street.sleep,
                                    info_set=lambda *_: None,
                                    main_page=lambda frame, *_: sim.pc_ui.read_pc(frame).page,
                                    in_world=lambda frame, *_: frame.page == 'world')
        native = self.enterContext(sim.stage(self.street))
        self.run_hunt = sim.hunt.HuntRun(self.task, native, SimpleNamespace(), self.journal,
                                        sim.hunt.settings(self.task.config), person=self.street)
        self.enterContext(patch.object(reward_budget, 'shared_resource', self.resource))

    def resource(self, task, name):
        self.assertIs(task, self.task)
        self.assertEqual(name, 'idle_trip')
        return self.budget

    def claim(self, price=20):
        self.street.page, self.street.price = 'offer', price
        self.run_hunt.claim(price, self.street.button)

    def test_receipts_charge_each_price_and_stop_before_an_extra_record(self):
        self.enterContext(patch("src.daily_flow.journal.time.time_ns", return_value=1766275200123456789))
        self.claim(10)
        self.claim()
        self.assertEqual(self.budget.spent, 30)
        with patch.object(self.run_hunt.journal, 'begin') as begin:
            self.claim(10)      # 额度确实用完：点「放弃」关掉窗口，不领也不报错
        begin.assert_not_called()
        self.assertEqual((self.street.log.count('giveup'), self.street.page), (1, 'world'))
        self.assertEqual(self.run_hunt.short, '共享额度剩余 0，不足 10')
        self.assertEqual(self.street.log.count('claim'), 2)
        self.assertFalse(self.pending.has_pending())

    def test_reserve_blocks_before_journal(self):
        self.budget = reward_budget.ResourceBudget(30, self.street.trips - 19)
        reason = self.budget.blocked(20, balance=self.street.trips, authorized=60)
        self.claim()
        self.assertEqual((self.run_hunt.short, self.street.page), (reason, 'world'))
        self.assertFalse(self.pending.has_pending())
        self.assertNotIn('claim', self.street.log)

    def test_refused_binding_prevents_input(self):
        def refuse(token, *args, **kwargs):
            self.assertTrue(self.pending.has_pending())
            return False
        with patch.object(self.budget, 'begin', refuse), self.assertRaises(RuntimeError):
            self.claim()
        self.assertNotIn('claim', self.street.log)
        self.assertFalse(self.pending.has_pending())

    def test_balance_changes_during_hover(self):
        self.street.sudden = dict(trips=10)
        with self.assertRaises(RuntimeError):
            self.claim()
        self.assertNotIn('claim', self.street.log)
        self.assertEqual(self.budget.spent, 0)
        self.assertIsNone(self.budget.pending)

    def test_missing_receipt_uses_exact_observed_balance_including_zero(self):
        self.street.silent, self.street.trips = True, 20
        self.claim()
        self.assertEqual(self.budget.spent, 20)
        self.assertFalse(self.pending.has_pending())

    def simulate_recovery(self):
        self.street.silent = True
        original = self.street.on_claim

        def recover(point):
            original(point)
            self.street.trips += 1

        self.street.on_claim = recover

    def test_disabled_keeps_original_recovery_tolerance(self):
        self.budget = None
        self.simulate_recovery()
        self.claim()
        self.assertEqual(self.run_hunt.claimed, [20])
        self.assertFalse(self.pending.has_pending())

    def test_changed_cap_cannot_confirm_the_exact_price(self):
        self.street.silent, self.street.trips, self.street.cap = True, 117, 350
        original = self.street.on_claim

        def change(point):
            original(point)
            self.street.cap = 300

        self.street.on_claim = change
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.claim()
        self.assertEqual((self.street.trips, self.budget.spent), (97, 0))
        self.assertTrue(self.pending.has_pending())
        self.assertTrue(self.budget.pending)

    def test_refused_charge_confirmation_keeps_both_records(self):
        with patch.object(self.budget, 'confirm_charge', return_value=False), self.assertRaisesRegex(RuntimeError, '不重试'):
            self.claim()
        self.assertTrue(self.pending.has_pending())
        self.assertTrue(self.budget.pending)
        self.assertEqual(self.street.log.count('claim'), 1)

    def test_one_point_difference_stays_pending_and_cannot_repeat(self):
        self.simulate_recovery()
        with self.assertRaisesRegex(RuntimeError, '不重试'):
            self.claim()
        self.assertTrue(self.pending.has_pending())
        self.assertTrue(self.budget.pending)
        self.assertEqual(self.budget.spent, 0)
        with self.assertRaises(RuntimeError):
            self.claim()
        self.assertEqual(self.street.log.count('claim'), 1)
