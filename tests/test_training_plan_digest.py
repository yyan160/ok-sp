"""历练精力消耗计划（PR #488）纳入断点保存/预览共用摘要的回归测试。

覆盖维护者复核要求：
- 生效中的模式、次数消耗清单、全部消耗清单（均含目标顺序）与领取倍率任一改变，旧断点摘要变化、
  恢复预览报 config_changed 且不得沿用旧授权；未改动时摘要与预览保持一致。
- 「旧版预算」迁移与旧式普通设置仍由原有预算/预留/授权/倍率/目标键摘要，升级本身不改变旧摘要；
  旧断点与 #491 已用预算、待核验锁继续有效。
- 畸形清单也按原值入摘要，绝不放宽为可执行。
"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from src import daily_resume_dialog as rdialog
from src.daily_flow import consumption_plan as cp
from src.daily_flow import daily_order
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.daily_checkpoint_runtime import (
    plan_order_and_digest,
    training_plan_digest_options,
)
from src.daily_flow.daily_resume import (
    BudgetSnapshot,
    CheckpointStore,
    from_daily_report,
)
from src.daily_flow.report import DailyReport

A, B, C = cp.TRAIN_TARGETS[:3]
CYCLE = '2026-12-26'
ACCOUNT = 'acct_digest_demo'


def _enabled(order=(('城市地产', True), ('自动历练', True))):
    return dict(order)


def _new_plan_config(*, mode=cp.MODE_COUNT, count=((A, 60), (B, 90)), all_targets=(A, B),
                     rate=cp.RATE_AUTO, enabled=True):
    return {
        '城市地产': True,
        '自动历练': enabled,
        '保存执行报告': False,
        cp.TRAIN_MODE_KEY: mode,
        cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(list(count)),
        cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(list(all_targets)),
        cp.RATE_KEY: rate,
    }


def _legacy_raw():
    return {
        '城市地产': True,
        '自动历练': True,
        '历练目标': '日常筹备',
        '日常筹备': A,
        '允许消耗精力领奖': True,
        '领取倍率': cp.SINGLE,
        cp.BUDGET: 180,
        cp.RESERVE: 30,
        '保存执行报告': False,
    }


def _partial_checkpoint(order, digest):
    report = DailyReport.create()
    modules = []
    for index, mod_id in enumerate(order):
        label = daily_order.KEYS.get(mod_id, mod_id)
        if index == 0:
            modules.append(ModuleResult(mod_id, ModuleStatus.COMPLETED, label, verified_actions=1, note='已核验'))
        else:
            modules.append(ModuleResult(mod_id, ModuleStatus.PENDING, label, note='未开始'))
    report.modules = modules
    report.finish('partial')
    return from_daily_report(
        report,
        order,
        cycle_key=CYCLE,
        account_digest=ACCOUNT,
        config_digest=digest,
        budget=BudgetSnapshot(enabled=True, confirmed=True, energy_used=30, energy_remaining=120,
                              source='shared_budget_374'),
        stop_reason='manual_f10',
    )


class TrainingPlanDigestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory()))
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = rdialog.journal_for(self.store.path)

    def _inspect(self, order, digest):
        return rdialog.inspect_resume(
            self.store,
            current_order=order,
            current_config_digest=digest,
            current_cycle_key=CYCLE,
            current_account_digest=ACCOUNT,
            current_budget=None,
            journal=self.journal,
        )

    def test_goal_and_filter_invalidate_only_effective_plans(self):
        for config in (_legacy_raw(), _new_plan_config(), _new_plan_config(mode=cp.MODE_ALL)):
            original = plan_order_and_digest(config)
            self.assertEqual(original, plan_order_and_digest({**config, cp.GOAL: False, cp.ONLY: True}))
            config[cp.GOAL] = True
            order, digest = plan_order_and_digest(config)
            self.assertNotEqual(digest, original[1])
            self.store.save(_partial_checkpoint(order, digest))
            config[cp.ONLY] = True
            self.assertEqual(self._inspect(*plan_order_and_digest(config)).reason_code, 'config_changed')

    def test_topup_only_tracks_manual_plan_while_daily_goal_is_off(self):
        from src.daily_flow import roam_topup as top
        cfg = _new_plan_config(mode=cp.MODE_ALL, enabled=False)
        cfg.update({'城中漫游/足迹': True, top.ENABLED_KEY: True, top.ENERGY: True,
                    cp.ALLOW: True, cp.GOAL: True, cp.ONLY: True})
        digest = training_plan_digest_options(cfg)
        self.assertEqual(digest[cp.TRAIN_ALL_PLAN_KEY], [A, B])
        self.assertNotIn(cp.GOAL, digest)
        self.assertNotIn(cp.ONLY, digest)
        active = training_plan_digest_options({**cfg, cp.AUTO: True})
        self.assertEqual(active, {**digest, cp.GOAL: True, cp.ONLY: True})

    def test_each_effective_plan_change_invalidates_old_checkpoint_and_unchanged_matches(self):
        """生效计划任一项改变：摘要变化 + 预览 config_changed；未改动：摘要一致且可继续。"""
        cfg = _new_plan_config()
        order, digest = plan_order_and_digest(cfg)
        self.assertEqual(order, ('estate', 'training'))
        self.assertEqual(plan_order_and_digest(cfg)[1], digest)  # 稳定
        self.assertTrue(training_plan_digest_options(cfg))

        checkpoint = _partial_checkpoint(order, digest)
        self.store.save(checkpoint)
        ok = self._inspect(order, digest)
        self.assertTrue(ok.has_checkpoint)
        self.assertTrue(ok.can_resume)
        self.assertEqual(ok.reason_code, 'ok')
        self.assertEqual(ok.done_titles, ('城市地产',))

        other_count = cp.training_count_to_config([(A, 60), (B, 60)])
        more_count = cp.training_count_to_config([(A, 60), (B, 90), (C, 30)])
        swapped_count = cp.training_count_to_config([(B, 90), (A, 60)])
        other_all = cp.training_all_to_config([A, B, C])
        swapped_all = cp.training_all_to_config([B, A])
        mutations = (
            ('切换为全部消耗', lambda c: c.__setitem__(cp.TRAIN_MODE_KEY, cp.MODE_ALL),
             lambda c: c.__setitem__(cp.TRAIN_MODE_KEY, cp.MODE_COUNT)),
            ('切换为未选择', lambda c: c.__setitem__(cp.TRAIN_MODE_KEY, cp.MODE_NONE),
             lambda c: c.__setitem__(cp.TRAIN_MODE_KEY, cp.MODE_COUNT)),
            ('次数清单单次消耗60→120', lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, other_count),
             lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, cp.training_count_to_config([(A, 60), (B, 90)]))),
            ('次数清单增删目标', lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, more_count),
             lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, cp.training_count_to_config([(A, 60), (B, 90)]))),
            ('次数清单目标顺序互换', lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, swapped_count),
             lambda c: c.__setitem__(cp.TRAIN_COUNT_PLAN_KEY, cp.training_count_to_config([(A, 60), (B, 90)]))),
            ('全部消耗清单增删目标', lambda c: c.__setitem__(cp.TRAIN_ALL_PLAN_KEY, other_all),
             lambda c: c.__setitem__(cp.TRAIN_ALL_PLAN_KEY, cp.training_all_to_config([A, B]))),
            ('全部消耗清单目标顺序互换', lambda c: c.__setitem__(cp.TRAIN_ALL_PLAN_KEY, swapped_all),
             lambda c: c.__setitem__(cp.TRAIN_ALL_PLAN_KEY, cp.training_all_to_config([A, B]))),
            ('领取倍率 自动→单倍', lambda c: c.__setitem__(cp.RATE_KEY, cp.SINGLE),
             lambda c: c.__setitem__(cp.RATE_KEY, cp.RATE_AUTO)),
            ('领取倍率 自动→双倍', lambda c: c.__setitem__(cp.RATE_KEY, cp.DOUBLE),
             lambda c: c.__setitem__(cp.RATE_KEY, cp.RATE_AUTO)),
            ('关闭自动历练', lambda c: c.__setitem__('自动历练', False),
             lambda c: c.__setitem__('自动历练', True)),
            ('关闭城市地产（顺序变化）', lambda c: c.__setitem__('城市地产', False),
             lambda c: c.__setitem__('城市地产', True)),
        )
        for label, change, revert in mutations:
            with self.subTest(mutation=label):
                change(cfg)
                try:
                    mut_order, mut_digest = plan_order_and_digest(cfg)
                    dlg_order, dlg_digest = rdialog.current_order_and_digest(cfg)
                    self.assertEqual((mut_order, mut_digest), (dlg_order, dlg_digest))
                    self.assertNotEqual(mut_digest, digest)
                    model = self._inspect(mut_order, mut_digest)
                    self.assertTrue(model.has_checkpoint)
                    self.assertFalse(model.can_resume)
                    self.assertFalse(model.can_execute_spending)
                    self.assertEqual(model.reason_code, 'config_changed')
                finally:
                    revert(cfg)
                self.assertEqual(plan_order_and_digest(cfg)[1], digest)  # 还原后旧摘要在次匹配
                back = self._inspect(order, digest)
                self.assertTrue(back.can_resume)

        # 恢复预览在旧摘要上仍能看到 #491 已用预算并保持禁消费（未改动时只读可见、不沿用）
        self.assertEqual(ok.effective_budget.energy_used, 30)

    def test_legacy_budget_config_is_not_changed_by_migration_or_new_default_keys(self):
        """旧配置迁移只补「旧版预算」标记：旧键原值保留、旧摘要不变；新默认关闭也不改变旧摘要。"""
        raw = _legacy_raw()
        order0, digest0 = plan_order_and_digest(raw)
        self.assertNotIn(cp.TRAIN_MODE_KEY, raw)

        migrated = dict(raw)
        notes = cp.migrate_training(raw, migrated)
        self.assertTrue(notes)
        self.assertEqual(migrated[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        for key in ('历练目标', '日常筹备', '允许消耗精力领奖', '领取倍率', cp.BUDGET, cp.RESERVE, '自动历练'):
            self.assertEqual(migrated[key], raw[key], key)
        self.assertEqual(plan_order_and_digest(migrated), (order0, digest0))
        self.assertEqual(training_plan_digest_options(migrated), {})

        # 迁移后的旧配置仍受旧预算/授权/预留保护：任一改动都会让摘要变化。
        for key, value in ((cp.BUDGET, 240), (cp.RESERVE, 0), ('允许消耗精力领奖', False), ('领取倍率', cp.DOUBLE)):
            changed = dict(migrated)
            changed[key] = value
            with self.subTest(old_key=key):
                self.assertNotEqual(plan_order_and_digest(changed)[1], digest0)
        # 旧配置中带一份非空的新清单也不会被摘要误当成生效的新计划（执行端仍走旧预算）。
        extra = dict(migrated)
        extra[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config([A, B])
        self.assertFalse(cp.new_plan_active(extra))
        self.assertEqual(plan_order_and_digest(extra)[1], digest0)

        # 旧式普通设置（尚未迁移、无「历练精力消耗」键）同样按旧摘要。
        self.assertFalse(cp.new_plan_active(raw))
        self.assertEqual(plan_order_and_digest(raw)[1], digest0)

        # 新默认配置：自动历练关闭 + 「全部消耗」+ 空清单，不因新增默认键而改变旧摘要；
        # 旧式自动历练开启但新清单皆空且仍选旧目标时也继续按旧摘要。
        default_new = {
            '城市地产': True, '自动历练': False, '保存执行报告': False,
            cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_COUNT_PLAN_KEY: '[]',
            cp.TRAIN_ALL_PLAN_KEY: '[]', cp.RATE_KEY: cp.RATE_AUTO,
        }
        before_keys = {k: v for k, v in default_new.items() if k not in (
            cp.TRAIN_MODE_KEY, cp.TRAIN_COUNT_PLAN_KEY, cp.TRAIN_ALL_PLAN_KEY)}
        self.assertEqual(plan_order_and_digest(default_new)[1], plan_order_and_digest(before_keys)[1])
        unmigrated_auto = {**raw}
        unmigrated_auto.update({cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.TRAIN_COUNT_PLAN_KEY: '[]',
                                cp.TRAIN_ALL_PLAN_KEY: '[]'})
        self.assertFalse(cp.new_plan_active(unmigrated_auto))
        self.assertEqual(plan_order_and_digest(unmigrated_auto)[1], digest0)

    def test_malformed_plan_values_remain_in_digest_and_never_widen(self):
        """畸形清单仍按原值进摘要：换成合法清单或另一种畸形值都会改变摘要。"""
        cfg = _new_plan_config()
        cfg[cp.TRAIN_COUNT_PLAN_KEY] = 'not-json'
        cfg[cp.TRAIN_ALL_PLAN_KEY] = '{"target": 1}'
        order, malformed = plan_order_and_digest(cfg)
        self.assertTrue(cp.new_plan_active(cfg))
        options = training_plan_digest_options(cfg)
        self.assertEqual(options[cp.TRAIN_ALL_PLAN_KEY], '{"target": 1}')
        self.assertEqual(options[cp.TRAIN_COUNT_PLAN_KEY], 'not-json')
        self.assertFalse(cp.training_plan(cfg).ok)

        valid = _new_plan_config()
        self.assertNotEqual(plan_order_and_digest(valid)[1], malformed)
        other = dict(cfg)
        other[cp.TRAIN_COUNT_PLAN_KEY] = '[]'
        self.assertNotEqual(plan_order_and_digest(other)[1], malformed)
        other2 = dict(cfg)
        other2[cp.TRAIN_ALL_PLAN_KEY] = '"x"'
        self.assertNotEqual(plan_order_and_digest(other2)[1], malformed)
        self.assertEqual(plan_order_and_digest(cfg), (order, malformed))


if __name__ == '__main__':
    unittest.main()
