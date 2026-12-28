"""新任务页「自动历练」卡片的消耗计划适配（纯函数，不连接游戏、不需要 Qt）。

覆盖：卡片小结、展开后的键列表、卡片宽度、是否提供「全部设置」。
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from src import daily_extended_ui as extended
from src.daily_flow import consumption_plan as cp
from src.daily_flow.modules import training_options, training_run as tr

AUTO = training_options.AUTO
FIRST, SECOND = cp.TRAIN_TARGETS[0], cp.TRAIN_TARGETS[1]


def daily(config=None):
    """真实对象不需要；只需要 type(task).__name__ == 'DailyUnifiedTask'。"""
    DailyUnifiedTask = type('DailyUnifiedTask', (), {})
    task = DailyUnifiedTask()
    task.config = dict(config or {})
    return task


def other(config=None):
    task = SimpleNamespace()
    task.config = dict(config or {})
    return task


def tile(key):
    return SimpleNamespace(key=key)


class SummaryTests(unittest.TestCase):
    def test_off_and_unselected_modes(self):
        self.assertEqual(extended.training_summary(daily()), '未开启')
        self.assertEqual(extended.training_summary(daily({AUTO: False})), '未开启')
        self.assertEqual(
            extended.training_summary(daily({AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_NONE})),
            '已开启 · 还没选消耗方式')
        self.assertEqual(
            extended.training_summary(daily({AUTO: True, cp.TRAIN_MODE_KEY: '旧消耗方式'})),
            '消耗方式设置待调整')

    def test_count_mode_lists_copies_and_total_energy(self):
        entries = ((FIRST, 60), (SECOND, 30))
        config = {AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_COUNT,
                  cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(entries)}
        self.assertEqual(extended.training_summary(daily(config)),
                         f'次数消耗 · 2 个副本 · 共 90 精力')
        self.assertEqual(
            extended.training_summary(daily({AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_COUNT})),
            '次数消耗 · 还没选副本')
        # 非法清单/零预算不能展示成有效清单。
        broken = {AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_COUNT,
                  cp.TRAIN_COUNT_PLAN_KEY: cp.training_count_to_config(((FIRST, 0),))}
        self.assertEqual(extended.training_summary(daily(broken)), '次数消耗 · 还没选副本')
        self.assertEqual(
            extended.training_summary(daily({AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_COUNT,
                                             cp.TRAIN_COUNT_PLAN_KEY: 'not json'})),
            '次数消耗 · 还没选副本')

    def test_all_mode_lists_targets_not_runs(self):
        config = {AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                  cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((FIRST, SECOND))}
        self.assertEqual(extended.training_summary(daily(config)),
                         '全部消耗 · 2 个副本 · 余额决定场数')
        self.assertEqual(
            extended.training_summary(daily({AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL})),
            '全部消耗 · 还没选副本')

    def test_legacy_mode_keeps_old_budget_title(self):
        config = {AUTO: True, tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.ALLOW: True,
                  tr.RATE: tr.SINGLE, tr.BUDGET: 90, tr.RESERVE: 0,
                  cp.TRAIN_MODE_KEY: cp.MODE_LEGACY}
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok, plan.error)
        self.assertEqual(extended.training_summary(daily(config)), plan.title)
        self.assertIn('旧版预算 · 单倍 · 预计最多 3 场、90 精力', plan.title)
        broken = dict(config, **{tr.BUDGET: 999})
        self.assertEqual(extended.training_summary(daily(broken)), '旧版预算 · 暂不执行')

    def test_summary_accepts_extra_payload_arguments(self):
        config = {AUTO: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                  cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((FIRST,))}
        self.assertEqual(extended.training_summary(daily(config), None, ['x']),
                         '全部消耗 · 1 个副本 · 余额决定场数')


class SheetAdaptationTests(unittest.TestCase):
    KEYS = [AUTO, cp.TRAIN_MODE_KEY, cp.RATE_KEY, tr.ALLOW, cp.TRAIN_PREVIEW_KEY]

    def test_field_keys_insert_inline_editor_only_for_new_modes_on_daily(self):
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            with self.subTest(mode=mode):
                task = daily({cp.TRAIN_MODE_KEY: mode})
                self.assertEqual(
                    extended.sheet_field_keys(task, self.KEYS),
                    [AUTO, cp.TRAIN_MODE_KEY, cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, tr.ALLOW,
                     cp.TRAIN_PREVIEW_KEY])
        for mode in (cp.MODE_NONE, cp.MODE_LEGACY, None):
            task = daily({cp.TRAIN_MODE_KEY: mode} if mode else {})
            self.assertEqual(extended.sheet_field_keys(task, self.KEYS), self.KEYS)
        # 不是一键日常、没有消耗方式键、编辑器已经在列表里时都不改动。
        self.assertEqual(extended.sheet_field_keys(other({cp.TRAIN_MODE_KEY: cp.MODE_COUNT}),
                                                   self.KEYS), self.KEYS)
        self.assertEqual(extended.sheet_field_keys(
            daily({cp.TRAIN_MODE_KEY: cp.MODE_ALL}), [AUTO, cp.EDIT_TRAIN_PLAN_KEY]), [AUTO, cp.EDIT_TRAIN_PLAN_KEY])
        self.assertEqual(extended.sheet_field_keys(daily({cp.TRAIN_MODE_KEY: cp.MODE_ALL}), [AUTO]), [AUTO])

    def test_legacy_mode_offers_the_category_and_its_dungeon(self):
        """旧版预算照手选的副本打：看不到也改不了的话，玩家不知道它会去打哪个。"""
        picked = {tr.TARGET: '行装整顿', '行装整顿': '请选择副本', '日常筹备': tr.EXERCISE}
        page = [cp.GOAL, cp.TRAIN_MODE_KEY, cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, tr.BUDGET]
        legacy = daily({cp.TRAIN_MODE_KEY: cp.MODE_LEGACY, **picked})
        for keys in (page, [k for k in page if k != cp.EDIT_TRAIN_PLAN_KEY]):
            self.assertEqual(extended.sheet_field_keys(legacy, keys),
                             [cp.GOAL, cp.TRAIN_MODE_KEY, tr.TARGET, '行装整顿', cp.RATE_KEY, tr.BUDGET])
        legacy.config[tr.TARGET] = '日常筹备'          # 换了分类，跟着换成那一类的副本
        self.assertEqual(extended.sheet_field_keys(legacy, page)[2:4], [tr.TARGET, '日常筹备'])
        legacy.config[tr.TARGET] = '不刷'              # 旧设置里留下的值，没有对应的副本
        self.assertEqual(extended.sheet_field_keys(legacy, page)[2:4], [tr.TARGET, cp.RATE_KEY])
        for mode in (cp.MODE_COUNT, cp.MODE_ALL, cp.MODE_NONE):
            self.assertNotIn(tr.TARGET, extended.sheet_field_keys(daily({cp.TRAIN_MODE_KEY: mode, **picked}), page))

    def test_sheet_width_depends_on_mode(self):
        for mode, width in ((cp.MODE_COUNT, 430), (cp.MODE_ALL, 316), (cp.MODE_LEGACY, 316),
                            (cp.MODE_NONE, 316)):
            task = daily({cp.TRAIN_MODE_KEY: mode})
            with self.subTest(mode=mode):
                self.assertEqual(extended.sheet_width(task, tile(AUTO)), width)
                self.assertEqual(extended.sheet_width(task, tile('城市地产')), 316)
        self.assertEqual(extended.sheet_width(other({cp.TRAIN_MODE_KEY: cp.MODE_COUNT}), tile(AUTO)), 316)

    def test_full_page_hides_legacy_budget_unless_legacy_mode(self):
        raw = [cp.TRAIN_MODE_KEY, cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, tr.ALLOW,
               tr.BUDGET, tr.RESERVE]
        new = [cp.TRAIN_MODE_KEY, cp.EDIT_TRAIN_PLAN_KEY, cp.RATE_KEY, tr.ALLOW]
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            with self.subTest(mode=mode):
                task = daily({cp.TRAIN_MODE_KEY: mode})
                self.assertEqual(extended.sheet_field_keys(task, raw), new)
        none = daily({cp.TRAIN_MODE_KEY: cp.MODE_NONE})
        self.assertEqual(extended.sheet_field_keys(none, raw),
                         [cp.TRAIN_MODE_KEY, cp.RATE_KEY, tr.ALLOW])
        legacy = daily({cp.TRAIN_MODE_KEY: cp.MODE_LEGACY})
        self.assertEqual(extended.sheet_field_keys(legacy, raw),
                         [cp.TRAIN_MODE_KEY, cp.RATE_KEY, tr.ALLOW, tr.BUDGET, tr.RESERVE])

    def test_full_settings_offered_only_for_daily_training_tile(self):
        task = daily({cp.TRAIN_MODE_KEY: cp.MODE_COUNT})
        self.assertTrue(extended.has_full_settings(task, tile(AUTO)))
        self.assertFalse(extended.has_full_settings(task, tile('城市地产')))
        self.assertFalse(extended.has_full_settings(other({cp.TRAIN_MODE_KEY: cp.MODE_COUNT}), tile(AUTO)))


if __name__ == '__main__':
    unittest.main()
