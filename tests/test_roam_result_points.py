"""#440 只读足迹建议。用真实日常报告和合成结果行，不连接游戏。"""
import unittest

from src.daily import DONE, ROAM, Item, Observation
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import DailyReport
from src.daily_flow.roam_topup import advise_from_observation


class RoamResultPointsTests(unittest.TestCase):
    @staticmethod
    def advice(note, *, pending=False):
        report = DailyReport.create()
        report.modules = [ModuleResult('roam', ModuleStatus.COMPLETED, '城中漫游/足迹', note=note)]
        report.finish('completed')
        return advise_from_observation(report.to_observation(), pending=pending)

    def assert_unknown(self, advice):
        self.assertEqual(advice.status, 'unconfirmed')
        self.assertFalse(advice.confirmed)
        self.assertIsNone(advice.current_points)
        self.assertIsNone(advice.deficit)
        self.assertFalse(advice.suggestions)

    def test_tiers_and_missing_points_never_supply_a_total(self):
        for note in ('足迹 100 档', '足迹60档', '足迹  80   档礼盒', '足迹 20 档、足迹 40 档',
                     '足迹 60\n档', '足迹 60\t档', '足迹 100\u3000档',
                     '还差 40 足迹', '距 100 档还差 40', '足迹 +20', '足迹 ？'):
            with self.subTest(note=note):
                self.assert_unknown(self.advice(note))

    def test_explicit_total_and_tier_can_coexist(self):
        for note, total in (
            ('足迹 100 档；初始 20，足迹 60，距 100 档还差 40', 60),
            ('足迹60/100，足迹 80 档尚未领取，还差 40 足迹', 60),
            ('足迹 0/100', 0), ('足迹  100 / 100', 100),
            ('足迹 120，已达 100 档', 120), ('足迹 60；足迹 60', 60),
            ('足迹 100 档尚未领取；足迹 60 点', 60),
        ):
            with self.subTest(note=note):
                advice = self.advice(note)
                self.assertTrue(advice.confirmed)
                self.assertEqual((advice.current_points, advice.deficit), (total, max(0, 100 - total)))

    def test_malformed_and_conflicting_numbers_do_not_confirm_progress(self):
        for note in ('足迹 1000', '足迹 0050', '足迹 60.5', '足迹 60 / 120', '足迹 30/1000',
                     '足迹 60，足迹 80', '足迹 60，足迹 1000', '足迹 60…',
                     '还差 20 足迹；足迹 60，距 100 档还差 40'):
            with self.subTest(note=note):
                self.assert_unknown(self.advice(note))
        self.assertEqual(self.advice('足迹 60/100', pending=True).status, 'blocked_pending')

    def test_roam_page_does_not_truncate_a_malformed_total(self):
        for value in ('足迹合计 1000', '足迹合计 100.5'):
            with self.subTest(value=value):
                rows = tuple(Item(f'足迹 {n} 档', value, '勾选模板', DONE, '奖励') for n in (20, 40, 60, 80, 100))
                self.assert_unknown(advise_from_observation(Observation(ROAM, rows)))
