"""PR1 历练精力消耗计划的离线测试：纯规划、旧配置无损迁移与默认值合规。不发输入、不调用 OCR。"""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from src.daily_flow import consumption_plan as cp
from src.daily_flow.modules import training_options, training_run as tr
from src.daily_flow.modules.training_run import DOUBLE, SINGLE


T0, T1, T2 = '凶手的执意', '资金筹集', '实战锻炼'
G0 = cp.training_category(T0)


def train_count(entries=((T0, 90), (T1, 60)), rate=cp.RATE_AUTO):
    return {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: rate,
            cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(entries),
            cp.TRAIN_ALL_PLAN_KEY: '[]'}


def train_all(targets=(T0, T1, T2)):
    return {cp.TRAIN_MODE_KEY: cp.MODE_ALL, cp.RATE_KEY: cp.RATE_AUTO,
            cp.TRAIN_COUNT_PLAN_KEY: '[]', cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config(targets)}


def old_daily(**changes):
    config = {training_options.AUTO: True, training_options.TARGET: G0, G0: T0,
              tr.ALLOW: True, tr.RATE: SINGLE, tr.BUDGET: 180, tr.RESERVE: 30, tr.RUNS: 3}
    config.update(changes)
    return config


def new_task():
    task = SimpleNamespace(default_config={}, config_type={}, config_description={}, config_tooltip={})
    tr.configure(task, daily=True)
    from src import consumption_ui
    consumption_ui.configure_training(task)
    return task


class TrainingScheduleTests(unittest.TestCase):
    def test_goal_previews_hide_the_backup_and_keep_the_spending_plan(self):
        for config, energy, expected in ((train_count(((T0, 30), (T1, 30))), None, '共 2 场'),
                                         (train_all(), 95, '2 场'), (train_all(()), None, '全部消耗'),
                                         (old_daily(**{cp.TRAIN_MODE_KEY: cp.MODE_LEGACY}), None, '180 精力')):
            config[cp.GOAL] = True
            plan = cp.training_plan(config, energy)
            self.assertTrue(plan.ok, plan.error)
            self.assertIn('按培养目标', plan.title)
            self.assertIn(expected, plan.text)
            self.assertNotIn(T0, plan.text)
            self.assertNotIn(T1, plan.text)
        self.assertFalse(cp.training_plan({**train_all((T0, T0)), cp.GOAL: True}).ok)
        self.assertFalse(cp.training_plan({**train_count(((T0, 30),), DOUBLE), cp.GOAL: True}).ok)

    def test_auto_charges_prefer_double_then_single(self):
        self.assertEqual(cp.training_auto_charges(102), (60, 30))
        self.assertEqual(cp.training_auto_charges(95), (60, 30))
        self.assertEqual(cp.training_auto_charges(179), (60, 60, 30))
        self.assertEqual(cp.training_auto_charges(59), (30,))
        self.assertEqual(cp.training_auto_charges(29), ())
        for bad in (-1, True, '60', 60.0):
            with self.assertRaises(ValueError):
                cp.training_auto_charges(bad)

    def test_split_spreads_units_in_selection_order(self):
        self.assertEqual(cp.split_training_runs((T0, T1), 95), ((T0, 2), (T1, 1)))
        self.assertEqual(cp.split_training_runs((T0, T1), 88), ((T0, 1), (T1, 1)))
        self.assertEqual(cp.split_training_runs((T0, T1), 25), ((T0, 0), (T1, 0)))

    def test_grouped_runs_double_first_odd_last_single(self):
        # 170→5份：A=3份→双倍+单倍(2场)，B=2份→双倍(1场)，同副本连续成组。
        self.assertEqual(cp.grouped_training_runs((T0, T1), 170), (T0, T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 95), (T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 65), (T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 179), (T0, T0, T1))
        self.assertEqual(cp.grouped_training_runs((T0, T1), 25), ())

    def test_pure_allocator_refuses_empty_duplicates_and_negative_energy(self):
        for targets, energy in (([], 120), ((T0, T0), 120), ((T0,), -1), ((T0,), '60')):
            with self.subTest(targets=targets, energy=energy):
                with self.assertRaises(ValueError):
                    cp.split_training_runs(targets, energy)


class TrainingPlanTests(unittest.TestCase):
    def test_none_never_authorizes(self):
        for config in ({}, {cp.TRAIN_MODE_KEY: cp.MODE_NONE, cp.TRAIN_COUNT_PLAN_KEY: '[]'}):
            self.assertFalse(cp.training_plan(config).ok)
            self.assertIsNotNone(cp.execution_reason_for_training(config))

    def test_count_and_all_have_bounded_executors(self):
        self.assertTrue(cp.training_plan(train_count()).ok)
        self.assertIsNone(cp.execution_reason_for_training(train_count()))
        self.assertTrue(cp.training_plan(train_all()).ok)
        self.assertIsNone(cp.execution_reason_for_training(train_all()))

    def test_count_mode_supports_multiple_categories_targets_and_budgets(self):
        config = train_count(((T0, 90), (T1, 60)))
        self.assertEqual(cp.training_count_entries_from_config(config), ((T0, 90), (T1, 60)))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok)
        self.assertIn('次数消耗 · 2 个副本 · 预计 150 精力', plan.title)
        self.assertIn(f'1. {G0} · {T0}：预计 90 精力 → 双倍 1 场 + 单倍 1 场', plan.text)
        self.assertIn(f'2. {cp.training_category(T1)} · {T1}：预计 60 精力 → 双倍 1 场', plan.text)
        self.assertIn('合计 2 个副本，预计消耗 150 精力、共 3 场', plan.text)
        self.assertIn('逐场结算为准', plan.text)
        self.assertEqual(plan.allocations, ((T0, 2), (T1, 1)))

    def test_count_mode_rate_rules_apply_to_each_row(self):
        entries = ((T0, 120), (T1, 30))
        single = cp.training_plan(train_count(entries, SINGLE))
        self.assertTrue(single.ok)
        self.assertEqual(single.allocations, ((T0, 4), (T1, 1)))
        self.assertIn('双倍', cp.training_plan(train_count(((T0, 120),), DOUBLE)).text)
        bad = cp.training_plan(train_count(((T0, 60), (T1, 30)), DOUBLE))
        self.assertFalse(bad.ok)
        self.assertIn(T1, bad.error)
        self.assertIn('60 的倍数', bad.error)
        self.assertFalse(cp.training_plan(train_count(rate='三倍')).ok)

    def test_count_mode_validates_each_energy_and_target(self):
        for entries in ((), ((T0, 0),), ((T0, 45),), ((T0, 75),), ((T0, 9991),),
                        ((T0, 30), (T0, 60)), (('不存在', 30),), (('永恒与瞬息', 30),),
                        ((T0, True),), ((T0, '60'),)):
            with self.subTest(entries=entries):
                if entries and type(entries[0][1]) is not int:
                    config = {cp.TRAIN_MODE_KEY: cp.MODE_COUNT, cp.RATE_KEY: cp.RATE_AUTO,
                              cp.TRAIN_ALL_PLAN_KEY: '[]',
                              cp.TRAIN_COUNT_PLAN_KEY: json.dumps([{'target': t, 'energy': e} for t, e in entries],
                                                                 ensure_ascii=False)}
                else:
                    config = train_count(entries)
                self.assertFalse(cp.training_plan(config).ok)
        config = train_count()
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_COUNT_PLAN_KEY: '不是JSON'}).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_COUNT_PLAN_KEY: '[{"target":"%s","count":2}]' % T0}).ok)

    def test_all_mode_only_stores_category_dungeon_choices(self):
        config = train_all((T0, T1))
        self.assertEqual(cp.training_all_targets_from_config(config), (T0, T1))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.allocations, ())  # 尚未提供实际精力时不编造场数。
        self.assertIn('全部消耗 · 已选 2 个副本', plan.title)
        self.assertIn(f'1. {G0} · {T0}', plan.text)
        self.assertIn(f'2. {cp.training_category(T1)} · {T1}', plan.text)
        self.assertIn('每30精力记1次', plan.text)
        self.assertIn('偶数 n → 领 n/2 次双倍', plan.text)
        self.assertIn('奇数 n → 领 (n-1)/2 次双倍 + 1 次单倍', plan.text)
        self.assertIn('尽量平分', plan.text)
        self.assertNotIn('当前精力', plan.text)
        self.assertEqual(config[cp.TRAIN_ALL_PLAN_KEY], '[{"target":"%s"},{"target":"%s"}]' % (T0, T1))

    def test_all_mode_divides_all_actual_energy_by_thirty_then_splits_evenly(self):
        config = train_all((T0, T1, T2))
        plan = cp.training_plan(config, energy=210)
        self.assertTrue(plan.ok)
        self.assertEqual(plan.allocations, ((T0, 2), (T1, 1), (T2, 1)))
        self.assertIn('当前精力 210 → 4 场', plan.title)
        self.assertIn(f'{T0} ×2 场（1 次双倍 + 1 次单倍）', plan.text)
        self.assertIn(f'{T1} ×1 场（1 次双倍）', plan.text)
        self.assertIn('逐场结算', plan.text)

    def test_all_mode_remainders_and_extra_runs_follow_declared_rule(self):
        config = train_all((T0, T1, T2))
        self.assertEqual(cp.training_plan(config, energy=180).allocations, ((T0, 1), (T1, 1), (T2, 1)))
        self.assertEqual(cp.training_plan(config, energy=65).allocations, ((T0, 1), (T1, 1), (T2, 0)))
        plan = cp.training_plan(config, energy=95)
        self.assertEqual(plan.allocations, ((T0, 1), (T1, 1), (T2, 1)))
        self.assertIn('当前精力 95 → 3 场', plan.title)
        self.assertIn('不足 30 的 5 精力不计', plan.text)
        low = cp.training_plan(config, energy=29)
        self.assertTrue(low.ok)
        self.assertEqual(low.allocations, ((T0, 0), (T1, 0), (T2, 0)))
        self.assertIn('不足 30，本次不执行任何场次', low.text)
        self.assertEqual(cp.training_plan(train_all((T1, T2)), energy=185).allocations, ((T1, 2), (T2, 2)))

    def test_all_mode_rejects_bad_config_and_bad_runtime_energy(self):
        one = cp.training_plan(train_all((T0,)))
        self.assertTrue(one.ok)
        self.assertEqual(one.allocations, ())
        self.assertEqual(cp.training_plan(train_all((T0,)), energy=61).allocations, ((T0, 1),))
        for targets in ((), (T0, T0), ('不存在',), ('永恒与瞬息',)):
            with self.subTest(targets=targets):
                self.assertFalse(cp.training_plan(train_all(targets)).ok)
        config = train_all((T0,))
        self.assertFalse(cp.training_plan(config, energy=-1).ok)
        self.assertFalse(cp.training_plan(config, energy='120').ok)
        self.assertFalse(cp.training_plan(config, energy=True).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_ALL_PLAN_KEY: '[{"target":"%s","count":3}]' % T0}).ok)
        self.assertFalse(cp.training_plan({**config, cp.TRAIN_ALL_PLAN_KEY: '{"target":"x"}'}).ok)
        self.assertFalse(cp.training_plan({cp.TRAIN_MODE_KEY: cp.MODE_ALL}).ok)


class DefaultsAndComplianceTests(unittest.TestCase):
    def test_new_defaults_keep_withholding_and_default_all_mode(self):
        task = new_task()
        config = task.default_config
        self.assertIs(config[training_options.AUTO], False)
        self.assertIs(config[tr.ALLOW], False)
        self.assertEqual(config[tr.RATE], SINGLE)  # 官方原有倍率默认与选项保留
        self.assertEqual(config[tr.BUDGET], 180)
        self.assertEqual(config[tr.RESERVE], 0)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)  # 维护者裁决：新消耗默认全部
        self.assertEqual(config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(config[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertEqual(task.config_type[cp.RATE_KEY]['options'], list(cp.RATE_OPTIONS))
        self.assertEqual(task.config_type[cp.RATE_KEY]['options'], [SINGLE, DOUBLE, cp.RATE_AUTO])
        self.assertEqual(task.config_type[cp.TRAIN_MODE_KEY]['options'], list(cp.MODES))
        # 官方「自动历练」子配置原样保留：旧目标、授权仍可见可配。
        self.assertEqual(task.config_type[training_options.AUTO]['sub_configs'],
                         {True: [cp.GOAL, tr.TARGET, tr.ALLOW]})
        self.assertEqual(task.config_type[cp.TRAIN_MODE_KEY]['options'][0], cp.MODE_NONE)
        self.assertTrue(task.default_config[cp.TRAIN_PREVIEW_KEY])

    def test_old_target_dropdown_and_rate_remain_visible_native_fields(self):
        task = new_task()
        from src.daily_flow.modules.training_targets import TARGET
        from src.daily_flow.modules.training_catalog import GROUPS
        for key in (TARGET, *GROUPS):
            spec = task.config_type[key]
            self.assertEqual(spec['type'], 'drop_down')
            self.assertTrue(spec.get('options'))
            self.assertFalse(spec.get('hidden', False))
        # 旧「允许消耗精力领奖」「本轮精力预算」「预留精力」「领取倍率」仍是原生可见字段。
        self.assertIs(task.default_config[tr.ALLOW], False)
        self.assertEqual(task.default_config[tr.RATE], SINGLE)
        self.assertEqual(task.default_config[tr.BUDGET], 180)
        self.assertEqual(task.default_config[tr.RESERVE], 0)
        self.assertIn(tr.RATE, task.config_type)
        self.assertIn(tr.BUDGET, task.config_type)
        self.assertIn(tr.RESERVE, task.config_type)

    def test_no_plan_never_authorizes(self):
        config = dict(new_task().default_config)
        config[training_options.AUTO] = True
        task = SimpleNamespace(config=config)
        self.assertTrue(cp.training_plan(config).ok)
        self.assertFalse(tr.authorized(task))
        config[cp.GOAL] = False
        self.assertFalse(tr.authorized(task))
        self.assertFalse(cp.training_plan(config).ok)
        config[cp.TRAIN_MODE_KEY] = cp.MODE_NONE
        self.assertFalse(tr.authorized(task))
        self.assertFalse(cp.training_plan(config, energy=240).ok)
        self.assertTrue(tr.new_plan_active(config))

    def test_all_mode_requires_allow_authorization_even_with_targets(self):
        config = train_all((T0,))
        config.update({training_options.AUTO: True, tr.ALLOW: True,
                       cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((T0,))})
        task = SimpleNamespace(config=config)
        self.assertTrue(tr.authorized(task))
        config[tr.ALLOW] = False
        self.assertFalse(tr.authorized(task))
        config[tr.ALLOW] = True
        config[cp.TRAIN_ALL_PLAN_KEY] = '[]'
        self.assertFalse(cp.training_plan(config).ok)
        self.assertFalse(tr.authorized(task))

    def test_count_mode_estimate_and_authorization(self):
        config = train_count(((T0, 90),), SINGLE)
        config.update({training_options.AUTO: True, tr.ALLOW: True})
        task = SimpleNamespace(config=config)
        self.assertTrue(tr.authorized(task))
        reason = tr.estimate(config, daily=True).reason
        self.assertIn('次数消耗', reason)
        self.assertIn('预计 90 精力', reason)
        self.assertIn('单倍 3 场', reason)
        config[tr.ALLOW] = False
        self.assertFalse(tr.authorized(task))

    def test_plan_active_needs_auto_switch(self):
        config = train_all((T0,))
        config.update({training_options.AUTO: False, tr.ALLOW: True})
        self.assertFalse(tr.new_plan_active(config))
        config[training_options.AUTO] = True
        self.assertTrue(tr.new_plan_active(config))

    def test_legacy_in_memory_config_without_new_fields_keeps_old_path(self):
        # 兼容旧式普通设置（旧版保存/旧测试）：自动历练开启、选了旧目标、新清单为空 → 仍按旧策略。
        config = old_daily()
        config.update({training_options.AUTO: True, tr.RATE: SINGLE, tr.BUDGET: 480})
        config[cp.TRAIN_MODE_KEY] = cp.MODE_ALL
        config[cp.TRAIN_COUNT_PLAN_KEY] = '[]'
        config[cp.TRAIN_ALL_PLAN_KEY] = '[]'
        self.assertFalse(tr.new_plan_active(config))
        task = SimpleNamespace(config=config)
        self.assertTrue(tr.authorized(task))
        self.assertEqual(tr.cost(task), 30)
        self.assertIn('预计最多', tr.estimate(config, daily=True).text())

    def test_legacy_path_also_requires_old_allow(self):
        config = old_daily(**{tr.ALLOW: None, training_options.AUTO: True})
        config[cp.TRAIN_MODE_KEY] = cp.MODE_ALL
        config[cp.TRAIN_COUNT_PLAN_KEY] = '[]'
        config[cp.TRAIN_ALL_PLAN_KEY] = '[]'
        self.assertFalse(tr.new_plan_active(config))
        self.assertFalse(tr.authorized(SimpleNamespace(config=config)))


class MigrationTests(unittest.TestCase):
    def legacy_import(self, raw):
        config = dict(raw)
        notes = cp.migrate_training(raw, config)
        return config, notes

    def test_old_valid_settings_preserved_and_marked_legacy_budget(self):
        raw = old_daily()
        config, notes = self.legacy_import(raw)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        for key in (training_options.AUTO, training_options.TARGET, G0, tr.ALLOW, tr.RATE, tr.BUDGET, tr.RESERVE, tr.RUNS):
            self.assertEqual(config[key], raw[key], key)  # 原有字段一字不动，授权不被关闭
        self.assertNotIn(cp.TRAIN_COUNT_PLAN_KEY, config)  # 不生成新清单
        self.assertNotIn(cp.TRAIN_ALL_PLAN_KEY, config)
        self.assertTrue(notes)
        self.assertNotIn(cp.TRAIN_MODE_KEY, raw)  # 迁移不修改 raw
        task = SimpleNamespace(config=config)
        self.assertFalse(tr.new_plan_active(config))  # 不走新清单执行器
        self.assertTrue(tr.authorized(task))
        self.assertEqual(tr.cost(task), 30)
        estimate = tr.estimate(config, daily=True)
        self.assertEqual((estimate.max_runs, estimate.max_energy), (6, 180))
        self.assertIn('预计最多 6 场', estimate.text())

    def test_legacy_import_keeps_old_budget_and_rate_semantics(self):
        # 与官方旧路径完全一致（预算、预留、倍率、预算 0 只打一场），不放大、不改写。
        for change, expected in (({tr.BUDGET: 90, tr.RESERVE: 30}, (3, 90)),
                                 ({tr.BUDGET: 480, tr.RESERVE: 0}, (16, 480)),
                                 ({tr.BUDGET: 0, tr.RESERVE: 0}, (1, 30)),
                                 ({tr.RATE: DOUBLE, tr.BUDGET: 180, tr.RESERVE: 0}, (3, 180)),
                                 ({tr.RATE: DOUBLE, tr.BUDGET: 0, tr.RESERVE: 0}, (1, 60))):
            with self.subTest(change=change):
                raw = old_daily(**change)
                config, _ = self.legacy_import(raw)
                task = SimpleNamespace(config=config)
                estimate = tr.estimate(config, daily=True)
                self.assertIsNone(estimate.reason)
                self.assertEqual((estimate.max_runs, estimate.max_energy), expected)
                self.assertEqual(config[tr.BUDGET], change[tr.BUDGET])
                self.assertEqual(config[tr.RATE], change.get(tr.RATE, SINGLE))
                self.assertEqual(config[tr.RESERVE], change.get(tr.RESERVE, 30))
                self.assertTrue(tr.authorized(task))

    def test_migration_never_widens_invalid_or_auto_rate(self):
        # 旧版 cost() 对自动选择/非法倍率返回 None：一场也不允许。迁移不改倍率，也不放宽。
        for rate in (cp.RATE_AUTO, '三倍', '', None, 30, True):
            with self.subTest(rate=rate):
                raw = old_daily(**{tr.RATE: rate})
                config, _ = self.legacy_import(raw)
                self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
                task = SimpleNamespace(config=config)
                self.assertIsNone(tr.cost(task))
                self.assertFalse(tr.authorized(task))
                self.assertIsNotNone(tr.estimate(config, daily=True).reason)
                self.assertFalse(cp.training_plan(config).ok)
                self.assertEqual(config[tr.RATE], rate)  # 不改写旧倍率

    def test_migration_never_widens_invalid_budget(self):
        # 旧版仅接受 0..480 的整数预算；非法值在官方旧路径里直接报设置无效，迁移不放宽。
        for budget in (481, 9990, -30, True, '180', 180.0, None):
            with self.subTest(budget=budget):
                raw = old_daily(**{tr.BUDGET: budget})
                config, _ = self.legacy_import(raw)
                estimate = tr.estimate(config, daily=True)
                self.assertIsNotNone(estimate.reason)
                self.assertIn('预算设置无效', estimate.reason)
                self.assertFalse(cp.training_plan(config).ok)
                self.assertEqual(config[tr.BUDGET], budget)

    def test_migration_never_widens_invalid_reserve_or_missing_target(self):
        raw = old_daily(**{tr.RESERVE: 9999})
        config, _ = self.legacy_import(raw)
        self.assertIn('预留精力设置无效', tr.estimate(config, daily=True).reason)
        self.assertFalse(cp.training_plan(config).ok)
        from src.daily_flow.modules.training_targets import OFF
        raw = old_daily(**{G0: '不存在的副本'})
        config, _ = self.legacy_import(raw)
        self.assertIsNotNone(tr.estimate(config, daily=True).reason)
        self.assertNotIn(training_options.selected(config, daily=True), cp.TRAIN_TARGETS)
        raw = old_daily(**{training_options.TARGET: OFF})
        config, _ = self.legacy_import(raw)
        self.assertEqual(training_options.selected(config, daily=True), OFF)
        self.assertIn('未启用', tr.estimate(config, daily=True).reason)

    def test_migration_only_touches_old_configs(self):
        fresh = {}
        self.assertEqual(cp.migrate_training({}, fresh), [])
        self.assertEqual(fresh, {})
        # 带新键（包括已选新模式）的配置不再被迁移成旧版预算。
        for mode in (cp.MODE_NONE, cp.MODE_COUNT, cp.MODE_ALL, cp.MODE_LEGACY):
            already = {cp.TRAIN_MODE_KEY: mode, tr.RATE: SINGLE, tr.BUDGET: 90}
            before = dict(already)
            self.assertEqual(cp.migrate_training(already, already), [])
            self.assertEqual(already, before)
        # 与历练无关的新配置不写任何键：默认「全部消耗」仍由 default_config 提供。
        unrelated = {'邮件': True, '城市地产': False}
        config = dict(unrelated)
        self.assertEqual(cp.migrate_training(unrelated, config), [])
        self.assertEqual(config, unrelated)

    def test_migration_with_reserve_and_disallowed_keeps_every_field(self):
        raw = old_daily(**{tr.ALLOW: False, tr.RESERVE: 60})
        config, notes = self.legacy_import(raw)
        self.assertIs(config[tr.ALLOW], False)
        self.assertEqual(config[tr.RESERVE], 60)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        self.assertTrue(notes)
        task = SimpleNamespace(config=config)
        self.assertFalse(tr.new_plan_active(config))
        self.assertFalse(tr.authorized(task))
        self.assertIn('未授权', tr.estimate(config, daily=True).reason)
        # 未授权只停止执行，不删除或改写任何旧设置。
        self.assertEqual({k: config[k] for k in raw}, raw)

    def test_migrate_daily_and_new_plan_together_do_not_widen(self):
        # #142 前的旧文件：不刷且带旧授权 → 官方 migrate_daily 关闭授权；新迁移不得重新打开。
        from src.daily_flow.modules.training_targets import OFF
        raw = {training_options.TARGET: OFF, G0: T0, tr.ALLOW: True, tr.RATE: SINGLE,
               tr.BUDGET: 180, tr.RUNS: 3}
        config = dict(raw)
        tr.migrate_daily(raw, config)
        cp.migrate_training(raw, config)
        self.assertIs(config[training_options.AUTO], False)
        self.assertIs(config[tr.ALLOW], False)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        self.assertFalse(tr.authorized(SimpleNamespace(config=config)))

    def test_legacy_run_bookkeeping_is_not_reused(self):
        # 旧「连续挑战场数」保留在配置里，但一键日常仍按官方旧预算路径（不读它）。
        raw = old_daily(**{tr.RUNS: 8, tr.BUDGET: 180})
        config, _ = self.legacy_import(raw)
        self.assertEqual(config[tr.RUNS], 8)
        self.assertEqual(config[tr.BUDGET], 180)
        estimate = tr.estimate(config, daily=True)
        self.assertEqual((estimate.max_runs, estimate.max_energy), (6, 180))

    def test_legacy_plan_preview_reads_old_estimate_without_writing(self):
        raw = old_daily()
        config, _ = self.legacy_import(raw)
        before = dict(config)
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok)
        self.assertIn('旧版预算', plan.title)
        self.assertIn('预计最多', plan.title)
        self.assertEqual(config, before)
        # 倍率无效或预算非法时试算直接拒绝，不承诺任何场次。
        self.assertFalse(cp.training_plan({**config, tr.RATE: cp.RATE_AUTO}).ok)
        self.assertFalse(cp.training_plan({**config, tr.BUDGET: 481}).ok)


class ExecutorGateTests(unittest.TestCase):
    def setUp(self):
        self.lease = SimpleNamespace(assert_valid=lambda: None)
        journal = SimpleNamespace(assert_clear=lambda: None, has_pending=lambda: False)
        self.gateway = SimpleNamespace(journal=journal, expired=lambda: False)

    def _run(self, module, config):
        from src.daily_flow.modules import daily_training
        task = SimpleNamespace(config=config, info_set=Mock())
        return module.run(task, self.lease, self.gateway)

    def test_all_executor_refuses_without_allow_before_any_input(self):
        from src.daily_flow.contracts import ModuleStatus
        from src.daily_flow.modules.daily_training import DailyTrainingAll
        config = train_all((T0,))
        config.update({training_options.AUTO: True, tr.ALLOW: False})
        result = self._run(DailyTrainingAll((T0,)), config)
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)

    def test_count_executor_refuses_invalid_plan_before_any_input(self):
        from src.daily_flow.contracts import ModuleStatus
        from src.daily_flow.modules.daily_training import DailyTrainingCount
        config = train_count(((T0, 45),), SINGLE)
        config.update({training_options.AUTO: True, tr.ALLOW: True})
        result = self._run(DailyTrainingCount(SINGLE, ((T0, 45),)), config)
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)

    def test_count_executor_refuses_stale_rate_snapshot(self):
        from src.daily_flow.contracts import ModuleStatus
        from src.daily_flow.modules.daily_training import DailyTrainingCount
        config = train_count(((T0, 90),), SINGLE)
        config.update({training_options.AUTO: True, tr.ALLOW: True})
        result = self._run(DailyTrainingCount(DOUBLE, ((T0, 90),)), config)
        self.assertEqual(result.status, ModuleStatus.NOT_AUTHORIZED)


if __name__ == '__main__':
    unittest.main()
