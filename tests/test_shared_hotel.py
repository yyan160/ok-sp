"""#374 旅馆和历练共享精力，使用原有合成结算页与临时待核记录。"""
from unittest import TestCase
from unittest.mock import patch

from src.daily_flow import reward_budget
from tests import test_hotel_reward as sim


class SharedHotelTests(TestCase):
    setUp = sim.ClaimOnceTests.setUp
    click = sim.ClaimOnceTests.click
    claim = sim.ClaimOnceTests.claim

    def test_training_then_hotel_and_limit(self):
        shared = reward_budget.ResourceBudget(120, 0)
        self.assertTrue(shared.begin('training', 60, balance=239, authorized=60))
        self.assertTrue(shared.confirm_charge('training', 60, verified=True))
        with patch.object(reward_budget, 'shared_resource', return_value=shared):
            self.assertEqual(self.claim(*[sim.offer()]*4, sim.GOT, sim.GOT), (60, ''))
            self.assertEqual(shared.spent, 120)
            self.pressed.clear()
            cost, note = self.claim(*[sim.offer(119)]*3)
            self.assertIsNone(cost)
            self.assertIn('共享额度', note)
            self.assertFalse(self.pressed)
            self.assertFalse(self.journal.has_pending())

    def test_reserve_blocks_double_and_hover_change_releases_unsent(self):
        shared = reward_budget.ResourceBudget(180, 60)
        self.config[sim.special.CFG_REWARD_MULT] = sim.DOUBLE
        with patch.object(reward_budget, 'shared_resource', return_value=shared):
            self.assertIsNone(self.claim(*[sim.offer()]*3)[0])
            self.assertEqual(self.claim(*[sim.offer(180)]*3, {})[0], 0)
        self.assertFalse(self.pressed)
        self.assertFalse(self.journal.has_pending())
        self.assertIsNone(shared.pending)
        self.assertEqual(shared.spent, 0)
