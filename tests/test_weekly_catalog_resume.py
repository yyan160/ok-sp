"""重案回顾登记到日常目录后的排序、断点与共享预算回归。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src.daily_flow import consumption_plan as cp
from src.daily_flow import daily_order
from src.daily_flow import daily_resume as resume
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_checkpoint_runtime import plan_order_and_digest
from src.daily_flow.modules import weekly_review_runner as wr
from src.daily_flow.report import DailyReport

A, B = wr.DUNGEONS
CYCLE = '2026-12-26'
ACCOUNT = 'acct_hash_catalog'


def _config(**overrides):
    config = {
        '邮件': True,
        '自动历练': True,
        '自动重案回顾': True,
        cp.WEEK_MODE_KEY: cp.MODE_ALL,
        cp.WEEK_COUNT_PLAN_KEY: '[]',
        cp.WEEK_COUNT_KEYS[A]: 1,
        cp.WEEK_COUNT_KEYS[B]: 1,
        wr.STAGE_KEY: wr.STAGE,
        wr.ASSEMBLE_KEY: False,
    }
    config.update(overrides)
    return config


def _checkpoint(order, digest, *, budget=None, report=None):
    report = report or DailyReport.create()
    return resume.from_daily_report(
        report, order, cycle_key=CYCLE, account_digest=ACCOUNT,
        config_digest=digest, budget=budget,
    )


class WeeklyCatalogResumeTests(unittest.TestCase):
    def test_catalog_keeps_weekly_between_achievement_and_training(self):
        daily = daily_order.DAILY
        self.assertEqual(daily_order.MODULES['weekly_review'], '自动重案回顾')
        self.assertEqual(daily.index('自动重案回顾'), daily.index('成就奖励') + 1)
        self.assertEqual(daily.index('自动重案回顾'), daily.index('自动历练') - 1)
        self.assertEqual(daily_order.KEYS['weekly_review'], '自动重案回顾')

    def test_mixed_daily_checkpoint_round_trip_and_preview_keep_weekly_review(self):
        config = _config()
        order, digest = plan_order_and_digest(config)
        self.assertEqual(order, ('mail', 'weekly_review', 'training'))
        report = DailyReport.create()
        report.modules.append(ModuleResult(
            'mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED,
            1, 1, returned_home=True,
        ))
        checkpoint = _checkpoint(order, digest, report=report)
        folder = Path(self.enterContext(TemporaryDirectory()))
        store = resume.CheckpointStore(folder / 'daily-resume.json')
        store.save(checkpoint)
        loaded = store.load()
        self.assertEqual(loaded, checkpoint)
        self.assertEqual(tuple((item.module_id, item.title, item.state) for item in loaded.items), (
            ('mail', '邮件', 'done'),
            ('weekly_review', '自动重案回顾', 'not_started'),
            ('training', '自动历练', 'not_started'),
        ))

        preview = resume.preview_resume(
            loaded, current_cycle_key=CYCLE, current_account_digest=ACCOUNT,
            current_config_digest=digest, current_order=order, live_pending_records=(),
        )
        self.assertTrue(preview.can_resume)
        self.assertEqual(preview.reason_code, 'ok')
        self.assertEqual(tuple(item.module_id for item in preview.done), ('mail',))
        self.assertEqual(tuple(item.module_id for item in preview.not_started), ('weekly_review', 'training'))
        self.assertEqual(tuple(item.title for item in preview.not_started), ('自动重案回顾', '自动历练'))

        changed = plan_order_and_digest(_config(**{cp.WEEK_COUNT_KEYS[A]: 2}))[1]
        self.assertNotEqual(changed, digest)
        stale = resume.preview_resume(
            loaded, current_cycle_key=CYCLE, current_account_digest=ACCOUNT,
            current_config_digest=changed, current_order=order, live_pending_records=(),
        )
        self.assertFalse(stale.can_resume)
        self.assertEqual(stale.reason_code, 'config_changed')

    def test_resume_budget_treats_weekly_review_as_energy(self):
        order, digest = plan_order_and_digest(_config())
        report = DailyReport.create()
        report.modules.append(ModuleResult(
            'mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED,
            1, 1, returned_home=True,
        ))
        used = resume.BudgetSnapshot(
            confirmed=True, energy_used=60, energy_remaining=0,
            idle_trip_used=20, idle_trip_remaining=20,
        )
        checkpoint = _checkpoint(order, digest, report=report, budget=used)
        folder = Path(self.enterContext(TemporaryDirectory()))
        store = resume.CheckpointStore(folder / 'daily-resume.json')
        store.save(checkpoint)
        loaded = store.load()
        for mode, runnable in (('resume', ()), ('new_round', ('mail',))):
            with self.subTest(mode=mode):
                plan = resume.decide_resume(
                    loaded, mode=mode, current_cycle_key=CYCLE, current_account_digest=ACCOUNT,
                    current_config_digest=digest, current_order=order, current_budget=used,
                    live_pending_records=(),
                )
                self.assertTrue(plan.allowed)
                self.assertEqual(plan.runnable_module_ids, runnable)
                steps = {step.module_id: step for step in plan.steps}
                self.assertEqual(steps['weekly_review'].action, 'skip_budget_exhausted')
                self.assertEqual(steps['weekly_review'].resource_kind, 'energy')
                self.assertEqual(steps['weekly_review'].budget_remaining, 0)
                self.assertEqual(steps['training'].action, 'skip_budget_exhausted')
                self.assertEqual(steps['training'].resource_kind, 'energy')
                self.assertEqual(steps['mail'].action, 'skip_done' if mode == 'resume' else 'run')


if __name__ == '__main__':
    unittest.main()
