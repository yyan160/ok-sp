"""重案回顾生效消耗计划纳入断点摘要的回归：有效变化才让旧断点失效。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src import daily_resume_dialog as rdialog
from src.daily_flow import consumption_plan as cp
from src.daily_flow.daily_checkpoint_runtime import (
    plan_order_and_digest,
    weekly_plan_digest_options,
)
from src.daily_flow.daily_resume import CheckpointStore
from src.daily_flow.modules import weekly_review_runner as wr
from tests.test_training_plan_digest import CYCLE, ACCOUNT, _partial_checkpoint

A, B = wr.DUNGEONS


def _config(**overrides):
    config = {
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


class WeeklyPlanDigestTests(unittest.TestCase):
    def test_effective_weekly_plan_changes_invalidate_old_digest(self):
        base = _config()
        baseline = plan_order_and_digest(base)[1]
        self.assertEqual(plan_order_and_digest(dict(base))[1], baseline)
        self.assertTrue(weekly_plan_digest_options(base))
        mutations = (
            ('关闭自动重案回顾', {'自动重案回顾': False}),
            ('改阶段', {wr.STAGE_KEY: '三阶'}),
            ('次数 1→2', {cp.WEEK_COUNT_KEYS[A]: 2}),
            ('另一副本次数 1→0', {cp.WEEK_COUNT_KEYS[B]: 0}),
            ('全部→次数消耗', {cp.WEEK_MODE_KEY: cp.MODE_COUNT}),
        )
        for label, change in mutations:
            with self.subTest(change=label):
                self.assertNotEqual(plan_order_and_digest(_config(**change))[1], baseline)

        # 未选择时没有消费授权；从有效计划切回未选择必须改变摘要。
        self.assertNotEqual(plan_order_and_digest(_config(**{cp.WEEK_MODE_KEY: cp.MODE_NONE}))[1], baseline)

    def test_ineffective_fields_do_not_change_digest(self):
        """关闭时的隐藏次数、全部消耗时被忽略的旧清单都不影响实际授权，不使断点失效。"""
        disabled = _config(**{'自动重案回顾': False})
        d0 = plan_order_and_digest(disabled)[1]
        self.assertEqual(weekly_plan_digest_options(disabled), {})
        self.assertEqual(plan_order_and_digest({**disabled, cp.WEEK_COUNT_KEYS[A]: 3})[1], d0)
        self.assertEqual(plan_order_and_digest({**disabled, cp.WEEK_MODE_KEY: cp.MODE_COUNT})[1], d0)

        all_mode = _config(**{cp.WEEK_MODE_KEY: cp.MODE_ALL})
        all_digest = plan_order_and_digest(all_mode)[1]
        legacy = cp.weekly_count_to_config([(B, 3)])
        self.assertEqual(plan_order_and_digest({**all_mode, cp.WEEK_COUNT_PLAN_KEY: legacy})[1], all_digest)

        # 次数消耗下，旧逐行清单非空时覆盖两个界面次数；只改被覆盖的闲置次数不改变实际授权。
        count_mode = _config(**{cp.WEEK_MODE_KEY: cp.MODE_COUNT,
                                cp.WEEK_COUNT_PLAN_KEY: cp.weekly_count_to_config([(A, 1)])})
        count_digest = plan_order_and_digest(count_mode)[1]
        self.assertEqual(plan_order_and_digest({**count_mode, cp.WEEK_COUNT_KEYS[B]: 3})[1], count_digest)
        # 改生效的旧逐行清单顺序/次数或阶段时必须变化。
        self.assertNotEqual(plan_order_and_digest({**count_mode, cp.WEEK_COUNT_PLAN_KEY: cp.weekly_count_to_config([(B, 1)])})[1], count_digest)
        self.assertNotEqual(plan_order_and_digest({**count_mode, wr.STAGE_KEY: '二阶'})[1], count_digest)

    def test_checkpoint_preview_reports_config_changed(self):
        cfg = _config()
        digest = plan_order_and_digest(cfg)[1]
        order = ('weekly_review',)
        tmp = Path(self.enterContext(TemporaryDirectory()))
        store = CheckpointStore(tmp / 'daily-resume.json')
        journal = rdialog.journal_for(store.path)
        store.save(_partial_checkpoint(order, digest))

        def inspect(current_digest):
            return rdialog.inspect_resume(
                store, current_order=order, current_config_digest=current_digest,
                current_cycle_key=CYCLE, current_account_digest=ACCOUNT,
                current_budget=None, journal=journal,
            )

        ok = inspect(digest)
        self.assertTrue(ok.has_checkpoint)
        self.assertTrue(ok.can_resume)
        self.assertEqual(ok.reason_code, 'ok')

        changed_digest = plan_order_and_digest(_config(**{cp.WEEK_COUNT_KEYS[A]: 2}))[1]
        changed = inspect(changed_digest)
        self.assertTrue(changed.has_checkpoint)
        self.assertFalse(changed.can_resume)
        self.assertFalse(changed.can_execute_spending)
        self.assertEqual(changed.reason_code, 'config_changed')
        # 没有授权变化的闲置次数修改恢复后仍匹配原断点摘要。
        hidden = plan_order_and_digest(_config(**{'自动重案回顾': False}))[1]
        self.assertEqual(hidden, plan_order_and_digest(_config(**{'自动重案回顾': False, cp.WEEK_COUNT_KEYS[A]: 3}))[1])


if __name__ == '__main__':
    unittest.main()
