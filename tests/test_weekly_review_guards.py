"""维护者反例回归：独立周本不改写日常断点；领奖前/提交前动态授权撤销。"""
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.daily_flow import consumption_plan as cp
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.daily_resume import CheckpointStore
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import weekly_plan_runner as wpr
from src.daily_flow.modules.weekly_review import WeeklyLedger, WeeklyView
from tests.test_weekly_daily_integration import _load_weekly_review_task_class
from tests.test_weekly_review_runner import WeeklyClaimTests
from tests.test_weekly_review_runner import runner, tr, wr


class StandaloneWeeklyCheckpointTests(unittest.TestCase):
    D0 = wr.DUNGEONS[0]

    def test_standalone_exhausted_weekly_run_keeps_daily_resume_bytes_identical(self):
        cls = _load_weekly_review_task_class()
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            config_file = folder / 'config.json'
            config_file.write_text('{}', encoding='utf8')

            class Config(dict):
                pass

            task = cls()
            task.config = Config(task.default_config)
            task.config.update({
                cp.WEEK_MODE_KEY: cp.MODE_COUNT,
                cp.WEEK_COUNT_KEYS[self.D0]: 1,
                '保存执行报告': False,
            })
            task.config.config_file = str(config_file)
            resume = folder / 'daily-resume.json'
            original = b'{"sentinel":"daily-resume-byte-unchanged"}\n'
            resume.write_bytes(original)
            task.checkpoint_store = CheckpointStore(resume)
            ledger = WeeklyLedger(folder / 'weekly-review.json')
            ledger.record_exhausted(self.D0, '最高已解锁', WeeklyView(self.D0, 0, 3),
                                    now=datetime.now().astimezone())
            pending = folder / 'pending.json'
            module_globals = cls.run.__globals__
            original_journal = module_globals['ActionJournal']
            module_globals['ActionJournal'] = lambda: ActionJournal(pending)
            try:
                with patch.object(wpr, 'WeeklyLedger', lambda: ledger), patch.object(
                        wpr.weekly_review_runner, 'WeeklyReviewModule', wraps=runner.WeeklyReviewModule):
                    task.run()
            finally:
                module_globals['ActionJournal'] = original_journal
            self.assertEqual(resume.read_bytes(), original)
            self.assertFalse((folder / 'daily-resume.key').exists())
            self.assertFalse(pending.exists())


@unittest.skipIf(tr is None, '需要 NumPy')
class WeeklyPlanAuthorizationTests(WeeklyClaimTests):
    """WeeklyPlanModule 真实跑模拟战斗；授权在开战后被撤销时不得确认或扣费。"""

    def setUp(self):
        super().setUp()
        self.d0, self.d1 = wr.DUNGEONS[:2]

    def setUpPlan(self, *, weekly_only=False):
        self.task.weekly_only = weekly_only
        self.task.config.update({
            '自动重案回顾': True,
            cp.WEEK_MODE_KEY: cp.MODE_COUNT,
            cp.WEEK_COUNT_PLAN_KEY: '[]',
            cp.WEEK_COUNT_KEYS[self.d0]: 0,
            cp.WEEK_COUNT_KEYS[self.d1]: 1,
        })
        self.plan = wpr.WeeklyPlanModule(((self.d1, 1),), ledger=self.ledger)

    def runPlan(self, mutate, *, weekly_only=False, midwalk=False):
        self.setUpPlan(weekly_only=weekly_only)

        def run_battle(*args, **kwargs):
            self.game.state = 'victory'
            if not midwalk:
                mutate(self.task)
            return '战斗画面消失，已停止。共操作 3 次'

        if midwalk:
            original_tap = self.native.activity_tap_during_hold

            def tap(key, guard, *, down_time=.06):
                value = original_tap(key, guard, down_time=down_time)
                if self.game.state == 'panel':
                    mutate(self.task)
                return value

            self.native.activity_tap_during_hold = tap
        with patch.object(runner.combat, 'run_combat', autospec=True, side_effect=run_battle):
            with acquire_window_lease() as lease:
                return self.plan.run(self.task, lease, self.gateway)

    def assertStoppedWithoutClaim(self, result):
        self.assertIs(result.status, ModuleStatus.NOT_AUTHORIZED)
        self.assertEqual((result.actions, result.verified_actions), (1, 0))
        self.assertEqual(self.game.claim_clicks, 0)
        self.assertEqual(self.game.result_clicks, 0)
        self.assertFalse(self.gateway.journal.has_pending())
        self.assertEqual([c for c in self.native.calls if c[0] == 'click' and str(c[1]).startswith('weekly_claim')], [])

    def test_revoked_counts_before_claim_stops_without_confirm_or_charge(self):
        def revoke(task):
            task.config[cp.WEEK_COUNT_KEYS[self.d1]] = 0
        self.assertStoppedWithoutClaim(self.runPlan(revoke, weekly_only=True))

    def test_revoked_mode_before_submit_stops_without_confirm_or_charge(self):
        def revoke(task):
            task.config[cp.WEEK_MODE_KEY] = cp.MODE_NONE
        self.assertStoppedWithoutClaim(self.runPlan(revoke, weekly_only=True, midwalk=True))

    def test_daily_toggle_off_before_submit_stops_without_confirm_or_charge(self):
        def revoke(task):
            task.config['自动重案回顾'] = False
        self.assertStoppedWithoutClaim(self.runPlan(revoke, midwalk=True))

    def test_standalone_authorized_control_still_completes(self):
        done = self.runPlan(lambda task: None, weekly_only=True)
        self.assertIs(done.status, ModuleStatus.COMPLETED)
        self.assertEqual((done.actions, done.verified_actions), (1, 1))
        self.assertEqual(self.game.claim_clicks, 1)
        self.assertFalse(self.gateway.journal.has_pending())
