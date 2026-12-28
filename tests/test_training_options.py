"""分组联动与目标解析；不创建真实任务或输入设备。"""
from types import SimpleNamespace
from unittest import TestCase

from src.daily_flow.modules import training_options
from src.daily_flow.modules.training_options import (
    CHOOSE, DEFAULT_GROUP, EXERCISE, GROUPS, OFF, TARGET, configure, selected,
)

AUTO = '自动历练'  # 一键日常的历练开关（#142）


def migrate_daily(raw, config):
    migrate = getattr(training_options, 'migrate_daily', None)
    assert migrate is not None, '缺少一键日常「不刷」迁移'
    return migrate(raw, config)


class TrainingOptionsTests(TestCase):
    def configured(self, daily):
        task = SimpleNamespace(default_config={}, config_type={}, config_description={})
        configure(task, daily=daily)
        return task

    def test_defaults_and_no_implicit_migration(self):
        for daily, expected in ((True, None), (False, EXERCISE)):
            task = self.configured(daily)
            # 一键日常的分类默认停在「请选择副本」，开启自动历练后仍须手动选副本。
            self.assertEqual(selected(task.default_config, daily=daily), expected)
            self.assertEqual(selected({}, daily=daily), OFF if daily else EXERCISE)
            self.assertEqual(task.default_config[TARGET], DEFAULT_GROUP)
            for bad in ('', None, EXERCISE, '未知分类', []):
                config = {**task.default_config, TARGET: bad}
                self.assertIsNone(selected(config, daily=daily))
            self.assertIsNone(selected({TARGET: DEFAULT_GROUP}, daily=daily))

    def test_two_level_dropdowns_are_identical_in_daily_and_standalone(self):
        daily, standalone = self.configured(True), self.configured(False)
        for task in (daily, standalone):
            parent = task.config_type[TARGET]
            self.assertEqual(parent['type'], 'drop_down')
            self.assertEqual(parent['options'], list(GROUPS))
            self.assertEqual(parent['sub_configs'], {group: [group] for group in GROUPS})
            for group, choices in GROUPS.items():
                self.assertEqual(task.config_type[group], {'type': 'drop_down', 'options': [CHOOSE, *choices]})

    def test_daily_switch_hides_and_disables_training(self):
        config = {AUTO: False, TARGET: DEFAULT_GROUP, DEFAULT_GROUP: EXERCISE}
        self.assertEqual(selected(config, daily=True), OFF)
        for value in (None, 'true', 1, []):
            self.assertEqual(selected({**config, AUTO: value}, daily=True), OFF)
        self.assertEqual(selected({**config, AUTO: True}, daily=True), EXERCISE)
        self.assertEqual(selected({**config, AUTO: True, TARGET: OFF}, daily=True), OFF)
        self.assertEqual(selected({**config, AUTO: False}), EXERCISE)  # 独立历练没有这个开关

    def test_daily_migration_maps_old_off_choice_to_switch(self):
        for raw, auto, target in (({TARGET: OFF}, False, DEFAULT_GROUP), ({}, False, DEFAULT_GROUP),
                                  ({TARGET: '潜质探索'}, True, '潜质探索'), ({TARGET: 3}, False, DEFAULT_GROUP),
                                  ({TARGET: '旧目标'}, True, '旧目标')):
            with self.subTest(raw=raw):
                config = {**self.configured(True).default_config, **raw, AUTO: False}
                if not isinstance(raw.get(TARGET), str):
                    config[TARGET] = DEFAULT_GROUP  # OK 对类型不符的值补默认
                self.assertTrue(migrate_daily(raw, config))
                self.assertIs(config[AUTO], auto)
                self.assertEqual(config[TARGET], target)
        config = {AUTO: True, TARGET: OFF}
        self.assertEqual(migrate_daily({AUTO: True, TARGET: OFF}, config), [])  # 新版文件不再迁移
        self.assertEqual(config, {AUTO: True, TARGET: OFF})

    def test_submenus_follow_the_active_group_only(self):
        task = self.configured(True)
        parent = task.config_type[TARGET]
        self.assertNotIn(OFF, parent['options'])
        self.assertNotIn(OFF, parent['sub_configs'])
        config = {**task.default_config, AUTO: True}
        for group, choices in GROUPS.items():
            self.assertEqual(parent['sub_configs'][group], [group])
            self.assertEqual(task.config_type[group]['options'], [CHOOSE, *choices])
            config[TARGET] = group
            self.assertIsNone(selected(config, daily=True))
            for name in choices:
                config[group] = name
                self.assertEqual(selected(config, daily=True), name)
        config[TARGET] = OFF
        self.assertEqual(selected(config, daily=True), OFF)
        self.assertIn('不自动开战', task.config_description['重案回顾'])

    def test_stale_other_group_and_bad_child_are_never_used(self):
        for daily in (True, False):
            config = self.configured(daily).default_config.copy()
            config[DEFAULT_GROUP] = EXERCISE
            other = next(group for group in GROUPS if group != DEFAULT_GROUP)
            config[TARGET] = other
            self.assertIsNone(selected(config, daily=daily))
            for invalid in (None, '', CHOOSE, EXERCISE, ['错误选项']):
                config[other] = invalid
                self.assertIsNone(selected(config, daily=daily))
            config[TARGET] = DEFAULT_GROUP
            self.assertEqual(selected(config, daily=daily), EXERCISE)
