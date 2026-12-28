"""独立历练的离屏说明与预计消耗，以及 OK 保存配置在新默认值下的保留。不开界面、不发输入。"""
from contextlib import contextmanager
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.journal import NoPendingJournal
from tests.test_coffee_pending_isolation import _ok_task_modules

try:
    from src.daily_flow.modules import training_run as tr
except ModuleNotFoundError as exc:
    if exc.name != 'numpy':
        raise
    tr = None

HAS_OK = importlib.util.find_spec('ok') is not None


def _training_task():
    """在替身或真实 OK 上构造 TrainingTask，只跳过 BaseTask 的运行环境初始化。"""
    from contextlib import ExitStack

    stubs = _ok_task_modules()
    if stubs:
        errors = ModuleType('ok.task.exceptions')
        errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
        stubs.update({'ok.task': ModuleType('ok.task'), 'ok.task.exceptions': errors})

    def base_init(self, *args, **kwargs):
        self.default_config, self.config_type, self.config_description = {}, {}, {}
        self.description = ''

    with ExitStack() as cleanup:
        # 真实 OK 会延迟导入任务基类。整表回滚会让下一次加载的 TriggerTask 继承另一份 BaseTask。
        if stubs:
            import src.tasks as tasks
            names = ('BaseSPTask', 'CombatTask', 'TrainingTask')
            for key in (*stubs, *('src.tasks.' + name for name in names)):
                if key in sys.modules:
                    cleanup.callback(sys.modules.__setitem__, key, sys.modules.pop(key))
                else:
                    cleanup.callback(sys.modules.pop, key, None)
            for name in names:
                cleanup.enter_context(patch.object(tasks, name, None, create=True))
            sys.modules.update(stubs)
        module = importlib.import_module('src.tasks.TrainingTask')
        with patch('src.tasks.CombatTask.BaseSPTask.__init__', base_init), \
                patch('src.tasks.CombatTask.icon', return_value=None):
            task = module.TrainingTask()
    return module, task


@unittest.skipIf(tr is None, '需要 NumPy')
class StandaloneTrainingDisplayTests(unittest.TestCase):
    def setUp(self):
        self.module, self.task = _training_task()
        self.task.default_config['按培养目标选副本'] = False  # 这里和子类只测下拉框里的副本
        self.task.info_set = Mock()
        self.task.exit_after_task = False
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]))
        executor = SimpleNamespace(interaction=SimpleNamespace(foreground_input=Mock(return_value=native)))
        self.enterContext(patch.object(type(self.task), 'executor', property(lambda _: executor), create=True))

        @contextmanager
        def lease():
            yield Mock()
        self.enterContext(patch.object(self.module, 'acquire_window_lease', lease))
        self.enterContext(patch.object(self.module, 'ActionJournal', NoPendingJournal))

    def shown(self):
        return dict(c.args for c in self.task.info_set.call_args_list).get(tr.ESTIMATE)

    def test_new_config_is_single_and_description_matches(self):
        self.assertEqual(self.task.default_config[tr.RATE], tr.SINGLE)
        self.assertIs(self.task.default_config[tr.ALLOW], False)
        instructions = getattr(self.task, 'instructions', None) or ''
        self.assertIn('默认单倍 30', instructions)
        self.assertIn('双倍 60', instructions)
        self.assertIn('F10', self.task.description)
        self.assertEqual((self.task.default_config[tr.RUNS], self.task.default_config[tr.BUDGET]), (1, 0))

    def test_estimate_is_shown_before_training_and_reasons_block_promise(self):
        seen = []

        def train(task, *args, **kwargs):
            seen.append(self.shown())
            return '模拟结果'

        with patch.object(tr, 'run_training', side_effect=train) as run:
            for change, expected in (({tr.ALLOW: True}, '单倍 30 精力/场 · 单场 · 本轮预计最多 1 场、30 精力'),
                                     ({tr.ALLOW: True, tr.RATE: tr.DOUBLE}, '最多 1 场、60 精力')):
                self.task.config = {**self.task.default_config, **change}
                self.task.run()
                self.assertIn(expected, seen[-1])
                self.assertIn('不是实际扣除', seen[-1])
            self.task.config = dict(self.task.default_config)
            self.task.run()
            self.assertIn('未授权', seen[-1])
            self.assertNotIn('最多', seen[-1])
            self.assertEqual(run.call_count, 3)
            for change, reason in ((({'日常筹备': '请选择副本'}), '副本'),
                                   ({tr.TARGET: '重案回顾', '重案回顾': '永恒与瞬息'}, '重案回顾')):
                self.task.config = {**self.task.default_config, tr.ALLOW: True, **change}
                self.task.run()
                self.assertIn(reason, self.shown())
                self.assertNotIn('最多', self.shown())
            self.assertEqual(run.call_count, 3)


@unittest.skipIf(tr is None or not HAS_OK, '需要 NumPy 与 OK 运行库')
class SavedConfigTests(unittest.TestCase):
    """用 OK 真实的 Config 读取已保存的 json，确认新默认值只用于缺失的键。"""

    def load(self, name, default, saved):
        from ok.util.config import Config
        folder = self.enterContext(TemporaryDirectory())
        if saved is not None:
            Path(folder, f'{name}.json').write_text(json.dumps(saved, ensure_ascii=False), encoding='utf-8')
        return Config(name, default, folder=folder)

    def test_saved_choices_survive_and_new_configs_start_single(self):
        from tests.test_daily_flow_estate import load_task
        daily = load_task()[0].default_config
        standalone = _training_task()[1].default_config
        for name, default in (('DailyUnifiedTask', daily), ('TrainingTask', standalone)):
            self.assertEqual(self.load(name, default, None)[tr.RATE], tr.SINGLE)
            self.assertIs(self.load(name, default, None)[tr.ALLOW], False)
            self.assertEqual(self.load(name, default, {})[tr.RATE], tr.SINGLE)
            kept = self.load(name, default, {tr.RATE: tr.DOUBLE, tr.ALLOW: True})
            self.assertEqual((kept[tr.RATE], kept[tr.ALLOW]), (tr.DOUBLE, True))
            off = self.load(name, default, {tr.RATE: tr.DOUBLE})
            self.assertIs(off[tr.ALLOW], False)
        # 一键日常旧 json 的 5 场、预算 0 不会入场。OK 加载时丢弃场数键，单看预算 0 会变成「只打一场」，
        # 所以任务入口在加载前取原始值迁移：关闭授权，不能借迁移开始扣费。
        raw = {tr.TARGET: '日常筹备', '日常筹备': tr.EXERCISE, tr.RUNS: 5, tr.BUDGET: 0, tr.RATE: tr.DOUBLE,
               tr.ALLOW: True}
        kept = self.load('DailyUnifiedTask', daily, raw)
        self.assertNotIn(tr.RUNS, kept)
        self.assertEqual((kept[tr.BUDGET], kept[tr.RATE], kept[tr.ALLOW]), (0, tr.DOUBLE, True))
        self.assertTrue(hasattr(tr, 'migrate_daily'), '缺少一键日常旧场数迁移')
        tr.migrate_daily(raw, kept)
        self.assertIs(kept[tr.ALLOW], False)
        self.assertEqual(tr.estimate(dict(kept, **{'自动历练': True}), daily=True).max_energy, 0)
        # 独立入口的旧 json 没有场数和预算键：补入 1 场、预算 0，仍只打一场。
        old = self.load('TrainingTask', standalone, {tr.RATE: tr.DOUBLE, tr.ALLOW: True})
        self.assertEqual((old[tr.RUNS], old[tr.BUDGET], old[tr.RATE]), (1, 0, tr.DOUBLE))
        self.assertEqual((tr.estimate(dict(old)).max_runs, tr.estimate(dict(old)).max_energy), (1, 60))
        kept = self.load('TrainingTask', standalone, {tr.RUNS: 3, tr.BUDGET: 60, tr.ALLOW: True})
        self.assertEqual(tr.estimate(dict(kept)).max_runs, 2)


if __name__ == '__main__':
    unittest.main()
