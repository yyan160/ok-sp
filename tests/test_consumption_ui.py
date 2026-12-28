"""「历练精力消耗」内嵌设置与旧配置迁移（离屏 Qt，不连接游戏、不输入）。"""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

HAS_OK = importlib.util.find_spec('ok') is not None
HAS_QT = HAS_OK and importlib.util.find_spec('PySide6') is not None

from src import consumption_ui as ui
from src.daily_flow import consumption_plan as cp
from src.daily_flow.modules import training_options, training_run as tr

AUTO = training_options.AUTO
ALLOW = tr.ALLOW
TARGET = tr.TARGET
BUDGET = tr.BUDGET
RESERVE = tr.RESERVE
RATE = tr.RATE
SINGLE = tr.SINGLE
DOUBLE = tr.DOUBLE
GROUP = cp.TRAINING_GROUPS[0][0]
TARGET0 = cp.TRAIN_TARGETS[0]
TARGET1 = cp.TRAIN_TARGETS[1]


def _qt_app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _shown(form):
    return [key for key, widget in form.config_widget_by_key.items() if widget.isVisible()]


def _old_saved(**changes):
    saved = {
        AUTO: True,
        TARGET: '日常筹备',
        '日常筹备': '实战锻炼',
        ALLOW: True,
        RATE: SINGLE,
        BUDGET: 90,
        RESERVE: 30,
    }
    saved.update(changes)
    return saved


class _TaskCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not HAS_QT:
            raise unittest.SkipTest('需要带 PySide6 的 ok-script 环境')
        from ok.ui.qt.tasks.config_form import ConfigForm
        from ok.util.config import Config
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask
        cls.ConfigForm = ConfigForm
        cls.Config = Config
        cls.DailyUnifiedTask = DailyUnifiedTask

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.object(self.Config, 'config_folder', self.folder.name)
        patcher.start()
        self.addCleanup(patcher.stop)

    def raw_task(self, saved=None):
        if saved is not None:
            path = os.path.join(self.folder.name, 'DailyUnifiedTask.json')
            with open(path, 'w', encoding='utf-8') as handle:
                json.dump(saved, handle, ensure_ascii=False)
        task = self.DailyUnifiedTask(executor=SimpleNamespace(scene=None), app=None)
        task.load_config()
        return task


@unittest.skipUnless(HAS_QT, '需要带 PySide6 的 ok-script 环境')
class InlineTrainingPlanEditorTests(_TaskCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app = _qt_app()
        from src import task_settings
        task_settings.install()

    def make_form(self, saved=None):
        task = self.raw_task(saved)
        form = self.ConfigForm(task, task.config, task.default_config,
                               task.config_description, task.config_type)
        self.addCleanup(form.deleteLater)
        self.addCleanup(form.hide)
        form.resize(900, 1400)
        form.show()
        self.app.processEvents()
        return task, form

    def expand(self, form):
        switch = form.config_widget_by_key[AUTO].switch_button
        if not switch.isChecked():
            switch.setChecked(True)
        advanced = form.config_widget_by_key['高级设置'].switch_button
        if not advanced.isChecked():
            advanced.setChecked(True)
        self.app.processEvents()

    def editor(self, saved=None, mode=None):
        task, form = self.make_form(saved)
        self.expand(form)
        if mode is not None:
            combo = form.config_widget_by_key[cp.TRAIN_MODE_KEY].combo_box
            combo.setCurrentIndex(list(cp.MODES).index(mode))
            self.app.processEvents()
        return task, form, form.config_widget_by_key[cp.EDIT_TRAIN_PLAN_KEY]

    # ---- 默认布局 / 旧键保留 -------------------------------------------------

    def test_default_config_keeps_official_layout_and_old_keys(self):
        task = self.raw_task()
        self.assertIs(task.default_config[AUTO], False)
        self.assertIs(task.default_config[ALLOW], False)
        self.assertEqual(task.default_config[RATE], SINGLE)
        self.assertEqual(task.default_config[BUDGET], 180)
        self.assertEqual(task.default_config[RESERVE], 0)
        self.assertIn(True, task.config_type[AUTO]['sub_configs'])
        self.assertIn(TARGET, task.config_type[AUTO]['sub_configs'][True])
        # 「历练精力消耗」是新增的普通下拉，不把官方旧键挂到它下面。
        self.assertEqual(task.config_type[cp.TRAIN_MODE_KEY]['type'], 'drop_down')
        self.assertEqual(list(task.config_type[cp.TRAIN_MODE_KEY]['options']), list(cp.MODES))
        self.assertNotIn('sub_configs', task.config_type[cp.TRAIN_MODE_KEY])
        # 旧倍率两项在前、默认仍为单倍；自动选择排最后。
        self.assertEqual(list(task.config_type[RATE]['options']), list(cp.RATE_OPTIONS))
        self.assertEqual(list(cp.RATE_OPTIONS), [SINGLE, DOUBLE, cp.RATE_AUTO])
        # 新配置默认「全部消耗」，但自动历练仍关闭。
        self.assertEqual(task.default_config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)
        self.assertEqual(task.default_config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(task.default_config[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertIs(task.config[AUTO], False)
        self.assertEqual(task.config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)

        task, form = self.make_form()
        before = _shown(form)
        # 自动历练默认关闭：常用区只显示总开关和「高级设置」，旧目标/授权随开关展开。
        self.assertEqual(before, [AUTO, '高级设置'])
        form.config_widget_by_key[AUTO].switch_button.setChecked(True)
        self.app.processEvents()
        self.assertEqual(_shown(form),
                         [AUTO, cp.GOAL, cp.ONLY, '历练目标', '日常筹备', ALLOW, '高级设置'])
        form.config_widget_by_key['高级设置'].switch_button.setChecked(True)
        self.app.processEvents()
        shown = _shown(form)
        for key in (cp.TRAIN_MODE_KEY, tr.RATE, tr.BUDGET, tr.RESERVE,
                    cp.EDIT_TRAIN_PLAN_KEY, cp.TRAIN_PREVIEW_KEY):
            self.assertIn(key, shown)
        editor = form.config_widget_by_key[cp.EDIT_TRAIN_PLAN_KEY]
        self.assertIsInstance(editor, ui.InlineTrainingPlanEditor)
        self.assertEqual(editor.mode, cp.MODE_ALL)
        self.assertEqual(editor.rows, [])
        self.assertEqual(task.config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)

    def test_goal_updates_inline_preview_without_erasing_manual_selection(self):
        task, form, editor = self.editor(mode=cp.MODE_ALL)
        editor.add_row()
        original = task.config[cp.TRAIN_ALL_PLAN_KEY]
        switch = form.config_widget_by_key[cp.GOAL].switch_button
        for on in (False, True):
            switch.setChecked(on)
            self.app.processEvents()
            self.assertEqual('按培养目标' in editor.summary.text(), on)
            self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY], original)
            self.assertIs(task.config[ALLOW], False)

    def test_old_settings_keep_their_dungeon_until_goal_is_enabled(self):
        task, form = self.make_form(_old_saved())
        self.assertIs(task.config[cp.GOAL], False)
        self.assertNotIn(cp.ONLY, _shown(form))
        self.assertNotIn('按培养目标', tr.estimate(task.config, daily=True).text())
        form.config_widget_by_key[cp.GOAL].switch_button.setChecked(True)
        self.app.processEvents()
        self.assertIn(cp.ONLY, _shown(form))
        self.assertIs(task.config[cp.ONLY], True)
        self.assertEqual(task.config['日常筹备'], '实战锻炼')
        self.assertIn('按培养目标', tr.estimate(task.config, daily=True).text())

    def test_editor_values_persist_in_hidden_plan_keys(self):
        task, form, editor = self.editor(mode=cp.MODE_COUNT)
        editor.add_row()
        self.app.processEvents()
        self.assertEqual(editor.rows, [{'target': TARGET0, 'energy': 30}])
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY],
                         '[{"target":"%s","energy":30}]' % TARGET0)
        editor.widgets[0]['target'].setCurrentText(TARGET1)
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY],
                         '[{"target":"%s","energy":30}]' % TARGET1)
        editor.widgets[0]['energy'].setValue(90)
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY],
                         '[{"target":"%s","energy":90}]' % TARGET1)
        self.assertEqual(editor.rows[0], {'target': TARGET1, 'energy': 90})
        self.assertIn('90 精力', editor.summary.text())
        # 固定双倍下 90 不是 60 的倍数：摘要提示，不静默改数。
        combo = form.config_widget_by_key[RATE].combo_box
        combo.setCurrentIndex(list(cp.RATE_OPTIONS).index(DOUBLE))
        self.app.processEvents()
        self.assertIn('60 的倍数', editor.summary.text())
        combo.setCurrentIndex(list(cp.RATE_OPTIONS).index(cp.RATE_AUTO))
        self.app.processEvents()
        self.assertNotIn('60 的倍数', editor.summary.text())

    def test_category_change_resets_target_and_remove_deletes_row(self):
        task, form, editor = self.editor(mode=cp.MODE_COUNT)
        editor.add_row()
        editor.add_row()
        self.assertEqual(len(editor.rows), 2)
        self.assertEqual([row['target'] for row in editor.rows], [TARGET0, TARGET1])
        # 改分类：新副本落到该分类的第一个目标。
        group = cp.TRAINING_GROUPS[1][0]
        editor.widgets[0]['category'].setCurrentText(group)
        self.assertEqual(editor.rows[0]['target'], cp.TRAINING_GROUPS[1][1][0])
        self.assertEqual(editor.widgets[0]['category'].currentText(), group)
        saved = json.loads(task.config[cp.TRAIN_COUNT_PLAN_KEY])
        self.assertEqual(saved[0]['target'], cp.TRAINING_GROUPS[1][1][0])
        # 点「移除」搬走对应行并写回配置。
        editor.widgets[0]['remove'].click()
        self.assertEqual([row['target'] for row in editor.rows], [TARGET1])
        saved = json.loads(task.config[cp.TRAIN_COUNT_PLAN_KEY])
        self.assertEqual([item['target'] for item in saved], [TARGET1])

    def test_all_mode_rows_have_no_energy_and_cover_every_target(self):
        task, form, editor = self.editor({cp.GOAL: False}, mode=cp.MODE_ALL)
        self.assertTrue(editor.add_button.isVisible())
        self.assertTrue(editor.add_button.isEnabled())
        total = len(cp.TRAIN_TARGETS)
        for index in range(total):
            editor.add_row()
            self.app.processEvents()
            self.assertEqual(len(editor.rows), index + 1)
            self.assertNotIn('energy', editor.widgets[-1])
            self.assertNotIn('energy', editor.widgets[-1].keys())
        self.assertEqual([row['target'] for row in editor.rows], list(cp.TRAIN_TARGETS))
        # 所有副本都已在清单内：添加按钮变灰，不再出现重复行。
        self.assertFalse(editor.add_button.isEnabled())
        editor.add_row()
        self.assertEqual(len(editor.rows), total)
        # 全部消耗清单只有 target；不带逐副本次数。
        self.assertTrue(all(set(item) == {'target'} for item in
                            json.loads(task.config[cp.TRAIN_ALL_PLAN_KEY])))
        editor.widgets[0]['remove'].click()
        self.assertEqual(len(editor.rows), total - 1)
        self.assertTrue(editor.add_button.isEnabled())
        self.app.processEvents()
        self.assertIn('已选 %d 个副本' % (total - 1), editor.summary.text())

    def test_switching_mode_rebuilds_editor_and_keeps_each_list(self):
        task, form, editor = self.editor(mode=cp.MODE_COUNT)
        editor.add_row()
        editor.widgets[0]['energy'].setValue(60)
        combo = form.config_widget_by_key[cp.TRAIN_MODE_KEY].combo_box
        combo.setCurrentIndex(list(cp.MODES).index(cp.MODE_ALL))
        self.app.processEvents()
        self.assertEqual(editor.mode, cp.MODE_ALL)
        self.assertEqual(editor.rows, [])
        self.assertTrue(editor.add_button.isVisible())
        editor.add_row()
        self.assertEqual(editor.rows, [{'target': TARGET0}])
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY],
                         '[{"target":"%s","energy":60}]' % TARGET0)
        self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY], '[{"target":"%s"}]' % TARGET0)
        # 切回次数消耗：重建为原来的清单和控制项。
        combo.setCurrentIndex(list(cp.MODES).index(cp.MODE_COUNT))
        self.app.processEvents()
        self.assertEqual(editor.mode, cp.MODE_COUNT)
        self.assertEqual(editor.rows, [{'target': TARGET0, 'energy': 60}])
        self.assertEqual(editor.widgets[0]['energy'].value, 60)
        # 切到未选择 / 旧版预算：没有清单控件与添加按钮，摘要清空且不崩。
        for mode in (cp.MODE_NONE, cp.MODE_LEGACY):
            combo.setCurrentIndex(list(cp.MODES).index(mode))
            self.app.processEvents()
            self.assertEqual(editor.mode, mode)
            self.assertEqual(editor.rows, [])
            self.assertEqual(editor.widgets, [])
            self.assertFalse(editor.add_button.isVisible())
            self.assertEqual(editor.summary.text(), '')
            editor.add_row()
            self.assertEqual(editor.rows, [])
        # 两种清单在切模式期间都没有被清掉。
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY],
                         '[{"target":"%s","energy":60}]' % TARGET0)
        self.assertEqual(task.config[cp.TRAIN_ALL_PLAN_KEY], '[{"target":"%s"}]' % TARGET0)

    def test_saved_count_plan_round_trips_into_editor(self):
        saved = _old_saved(**{cp.GOAL: False})
        saved.pop(TARGET)
        saved.pop('日常筹备')
        saved[RATE] = cp.RATE_AUTO
        saved[cp.TRAIN_MODE_KEY] = cp.MODE_COUNT
        saved[cp.TRAIN_COUNT_PLAN_KEY] = cp.training_count_to_config(((TARGET0, 60), (TARGET1, 30)))
        task, form, editor = self.editor(saved)
        self.assertEqual(editor.mode, cp.MODE_COUNT)
        self.assertEqual(editor.rows, [{'target': TARGET0, 'energy': 60},
                                       {'target': TARGET1, 'energy': 30}])
        self.assertEqual([widget['energy'].value for widget in editor.widgets], [60, 30])
        self.assertEqual([widget['target'].currentText() for widget in editor.widgets],
                         [TARGET0, TARGET1])
        self.assertIn('已选 2 个副本', editor.summary.text())
        self.assertIn('90 精力', editor.summary.text())
        # 旧配置迁移后是「旧版预算」：编辑器不生成清单，旧预算/预留仍原样保留。
        task, form = self.make_form(_old_saved())
        self.expand(form)
        editor = form.config_widget_by_key[cp.EDIT_TRAIN_PLAN_KEY]
        self.assertEqual(task.config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        self.assertEqual(editor.mode, cp.MODE_LEGACY)
        self.assertEqual(editor.rows, [])
        self.assertFalse(editor.add_button.isVisible())
        self.assertEqual(editor.summary.text(), '')
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(task.config[BUDGET], 90)
        self.assertEqual(task.config[RESERVE], 30)
        self.assertIs(task.config[ALLOW], True)
        self.assertFalse(tr.new_plan_active(task.config))
        estimate = tr.estimate(task.config, daily=True)
        self.assertEqual((estimate.max_runs, estimate.max_energy), (3, 90))

    def test_size_hints_and_responsive_row(self):
        task, form, editor = self.editor({cp.GOAL: False}, mode=cp.MODE_COUNT)
        editor.resize(430, 1)
        self.app.processEvents()
        empty_height = editor.fit_height(430)
        self.assertGreaterEqual(empty_height, 44)
        editor.add_row()
        editor.widgets[0]['energy'].setValue(120)
        self.app.processEvents()
        one_height = editor.fit_height(430)
        self.assertGreater(one_height, empty_height)
        editor.add_row()
        editor.add_row()
        self.app.processEvents()
        three_height = editor.fit_height(430)
        self.assertGreater(three_height, one_height)
        self.assertGreaterEqual(editor.preferred_width(), 300)
        self.assertGreaterEqual(editor.width(), 300)
        editor.resize(editor.preferred_width(), three_height)
        self.app.processEvents()
        self.assertTrue(editor.isVisible())
        self.assertEqual(len(editor.rows), 3)
        self.assertEqual([widget['energy'].value for widget in editor.widgets],
                         [120, 30, 30])
        self.assertIn('180 精力', editor.summary.text())
        # 窄行折成两行，宽行恢复单行。
        holder = editor.widgets[0]['category'].parentWidget()
        holder.resize(120, 44)  # resizeEvent 同步触发重排；随后外层布局会恢复实际宽度
        self.assertTrue(holder.compact())
        holder.resize(900, 44)
        self.assertFalse(holder.compact())
        self.app.processEvents()
        self.assertFalse(holder.compact())
        editor._remove(0)
        self.app.processEvents()
        self.assertEqual(len(editor.rows), 2)
        self.assertGreaterEqual(editor.fit_height(430), 44)
        self.assertIn('60 精力', editor.summary.text())
        # 空清单的提示摘要应在窄宽下折行而不被裁掉。
        for _ in range(2):
            editor._remove(0)
        self.app.processEvents()
        self.assertEqual(editor.rows, [])
        self.assertIn('尚未选择副本', editor.summary.text())
        self.assertTrue(editor.summary.wordWrap())
        self.assertGreaterEqual(editor.fit_height(300), 44)

    def test_preview_button_reports_plan_or_problem(self):
        task, form = self.make_form({cp.GOAL: False})
        form.config_widget_by_key[AUTO].switch_button.setChecked(True)
        form.config_widget_by_key['高级设置'].switch_button.setChecked(True)
        self.app.processEvents()
        editor = form.config_widget_by_key[cp.EDIT_TRAIN_PLAN_KEY]
        editor.add_row()
        task.config[ALLOW] = True
        with patch.object(ui.QMessageBox, 'information') as info, \
                patch.object(ui.QMessageBox, 'warning') as warn:
            ui.training_preview_buttons(task)[0]['callback']()
            self.assertTrue(info.called or warn.called)
        with patch.object(ui.QMessageBox, 'information') as info, \
                patch.object(ui.QMessageBox, 'warning') as warn:
            info.reset_mock()
            warn.reset_mock()
            ui.training_preview_buttons(task)[0]['callback']()
            self.assertTrue(info.called)
            self.assertFalse(warn.called)
            text = info.call_args[0][2]
            self.assertIn('全部消耗', text)
            self.assertIn(TARGET0, text)
        # 清单变空后试算给出问题提示，不宣称可执行。
        editor.widgets[0]['remove'].click()
        self.app.processEvents()
        with patch.object(ui.QMessageBox, 'information') as info, \
                patch.object(ui.QMessageBox, 'warning') as warn:
            ui.training_preview_buttons(task)[0]['callback']()
            self.assertFalse(info.called)
            self.assertTrue(warn.called)
            self.assertIn('尚未选择副本', warn.call_args[0][2])

    def test_four_themes_refresh_editor_without_crashing(self):
        from ok.ui.qt.common.config import cfg
        from ok.ui.qt.kit import theme
        from src.look import glass, style
        task, form, editor = self.editor(mode=cp.MODE_COUNT)
        editor.add_row()
        self.app.processEvents()
        original = theme.mode
        self.addCleanup(theme.set_theme, original)
        sheets = []
        with ExitStack() as stack:
            stack.enter_context(patch.object(cfg, 'save'))
            stack.enter_context(patch.object(cfg, 'theme_mode', cfg.theme_mode))
            stack.enter_context(patch.dict(glass.state, saved=None))
            for name, color, dark in glass.SETS:
                style.choose(color, dark)
                self.app.processEvents()
                self.assertFalse(editor.isHidden())
                self.assertEqual(editor.mode, cp.MODE_COUNT)
                self.assertEqual(len(editor.rows), 1)
                self.assertIn('color:rgba(', editor.summary.styleSheet())
                sheets.append(editor.summary.styleSheet())
        self.assertEqual(len(glass.SETS), 4)
        self.assertGreaterEqual(len(set(sheets)), 2)
        # 换肤后继续编辑/添加仍然工作。
        editor.add_row()
        self.app.processEvents()
        self.assertEqual(len(editor.rows), 2)
        self.assertEqual(task.config[cp.TRAIN_COUNT_PLAN_KEY].count('target'), 2)

    def test_inline_widget_hook_only_for_plan_editor(self):
        task, form = self.make_form()
        self.assertIsNone(ui.create_inline_widget(form, tr.BUDGET))
        self.assertIsNone(ui.create_inline_widget(SimpleNamespace(task=None), cp.EDIT_TRAIN_PLAN_KEY))
        widget = ui.create_inline_widget(form, cp.EDIT_TRAIN_PLAN_KEY)
        self.assertIsInstance(widget, ui.InlineTrainingPlanEditor)
        self.addCleanup(widget.deleteLater)
        self.app.processEvents()
        self.assertEqual(widget.mode, cp.MODE_ALL)
        self.assertEqual(widget.rows, [])
        self.assertFalse(widget.add_button.isHidden())


@unittest.skipUnless(HAS_QT, '需要带 PySide6 的 ok-script 环境')
class SavedTrainingConfigMigrationTests(_TaskCase):
    def test_legacy_saved_config_keeps_budget_reserve_allow_and_executes_old_policy(self):
        task = self.raw_task(_old_saved())
        config = task.config
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        self.assertIs(config[AUTO], True)
        self.assertEqual(config[TARGET], '日常筹备')
        self.assertEqual(config['日常筹备'], '实战锻炼')
        self.assertIs(config[ALLOW], True)
        self.assertEqual(config[RATE], SINGLE)
        self.assertEqual(config[BUDGET], 90)
        self.assertEqual(config[RESERVE], 30)
        self.assertEqual(config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(config[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertFalse(tr.new_plan_active(config))
        self.assertTrue(tr.authorized(task))
        self.assertEqual(tr.cost(task), 30)
        estimate = tr.estimate(config, daily=True)
        self.assertIsNone(estimate.reason, estimate.reason)
        self.assertEqual((estimate.max_runs, estimate.max_energy), (3, 90))
        self.assertEqual(estimate.reserve, 30)
        self.assertIn('3 场', estimate.text())
        self.assertIn('90 精力', estimate.text())
        policy = tr.RunPolicy.read(task, daily=True)
        self.assertEqual((policy.cost, policy.runs, policy.budget, policy.reserve),
                         (30, 3, 90, 30))
        self.assertEqual(policy.remaining(0, 120), 3)
        self.assertEqual(policy.remaining(0, 110), 2)
        self.assertEqual(policy.remaining(0, 89), 1)
        self.assertEqual(policy.remaining(0, 59), 0)  # 扣 30 后只剩 29 < 预留 30
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok, plan.error)
        self.assertIn('旧版预算', plan.title)

    def test_legacy_invalid_rate_or_budget_is_not_widened(self):
        # 旧版「领取倍率」若是新增的自动/未知值，旧策略无法付费 → 不执行，不放宽成一场。
        for rate in (cp.RATE_AUTO, '旧倍率'):
            task = self.raw_task(_old_saved(**{RATE: rate}))
            config = task.config
            self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
            self.assertEqual(config[RATE], rate)
            self.assertIsNone(tr.cost(task))
            self.assertFalse(tr.authorized(task))
            estimate = tr.estimate(config, daily=True)
            self.assertEqual(estimate.max_runs, 0)
            self.assertTrue(estimate.reason)
            self.assertFalse(cp.training_plan(config).ok)
        # 旧预算非法（481 / -30）→ 候选上限为 0，且策略在入场前就拒绝。
        for budget in (481, -30):
            task = self.raw_task(_old_saved(**{BUDGET: budget}))
            self.assertEqual(task.config[BUDGET], budget)
            estimate = tr.estimate(task.config, daily=True)
            self.assertEqual(estimate.max_runs, 0)
            self.assertIn('预算设置无效', estimate.reason)
            with self.assertRaises(tr.TrainingSkip):
                tr.RunPolicy.read(task, daily=True)
        # 字符串预算（非整数）在内存配置里同样被拒绝，不静默当 180 放宽。
        task = self.raw_task(_old_saved())
        broken = dict(task.config)
        broken[BUDGET] = '180'
        estimate = tr.estimate(broken, daily=True)
        self.assertEqual(estimate.max_runs, 0)
        self.assertIn('预算设置无效', estimate.reason)
        with self.assertRaises(tr.TrainingSkip):
            tr.RunPolicy.read(SimpleNamespace(config=broken), daily=True)
        # 非法预留同样在入场前拒绝，不因迁移被清零。
        negative = dict(task.config)
        negative[RESERVE] = -1
        self.assertEqual(tr.estimate(negative, daily=True).max_runs, 0)
        with self.assertRaises(tr.TrainingSkip):
            tr.RunPolicy.read(SimpleNamespace(config=negative), daily=True)
        # 旧预算 0 仍沿用官方语义「只打一场」，不是新计划生成的放宽。
        task = self.raw_task(_old_saved(**{BUDGET: 0}))
        policy = tr.RunPolicy.read(task, daily=True)
        self.assertEqual((policy.runs, policy.budget), (1, 30))

    def test_new_task_defaults_to_all_mode_with_auto_off_until_configured(self):
        task = self.raw_task()
        config = task.config
        self.assertIs(config[AUTO], False)
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)
        self.assertEqual(config[cp.TRAIN_COUNT_PLAN_KEY], '[]')
        self.assertEqual(config[cp.TRAIN_ALL_PLAN_KEY], '[]')
        self.assertFalse(tr.authorized(task))
        self.assertIn('未启用', tr.estimate(config, daily=True).reason)
        # 按培养目标能生成计划，但仍需单独授权。
        config[AUTO] = True
        self.assertTrue(tr.new_plan_active(config))
        self.assertFalse(tr.authorized(task))
        self.assertIn('按培养目标', cp.training_plan(config).title)
        config[cp.GOAL] = False
        self.assertFalse(cp.training_plan(config).ok)
        self.assertTrue(tr.estimate(config, daily=True).reason)
        # 全部消耗：选副本 + 授权后才按新计划执行，默认全部消耗。
        config[cp.TRAIN_ALL_PLAN_KEY] = cp.training_all_to_config((TARGET0, TARGET1))
        self.assertTrue(tr.new_plan_active(config))
        self.assertFalse(tr.authorized(task))  # 尚未授权
        config[ALLOW] = True
        self.assertTrue(tr.authorized(task))
        self.assertEqual(tr.cost(task), 30)
        policy = tr.RunPolicy.read(task, daily=True)
        self.assertEqual((policy.cost, policy.runs), (30, tr.AUTO_DAILY_RUNS))
        plan = cp.training_plan(config)
        self.assertTrue(plan.ok, plan.error)
        self.assertIn('全部消耗', plan.title)
        full = cp.training_plan(config, 95)
        self.assertTrue(full.ok, full.error)
        self.assertEqual([(target, count) for target, count in full.allocations],
                         [(TARGET0, 1), (TARGET1, 1)])
        self.assertIn('2 场', full.title)
        self.assertIn('全部消耗', tr.estimate(config, daily=True).reason)

    def test_migrated_config_reload_stays_legacy_even_with_new_keys_present(self):
        # 迁移写回后（配置里已有「历练精力消耗=旧版预算」），再次读取仍按旧预算执行。
        first = self.raw_task(_old_saved())
        saved = dict(first.config)
        self.assertEqual(saved[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        # 另存一份含新键的旧配置做二次加载。
        second = self.raw_task({k: saved[k] for k in (
            AUTO, TARGET, '日常筹备', ALLOW, RATE, BUDGET, RESERVE,
            cp.TRAIN_MODE_KEY, cp.TRAIN_COUNT_PLAN_KEY, cp.TRAIN_ALL_PLAN_KEY)})
        config = second.config
        self.assertEqual(config[cp.TRAIN_MODE_KEY], cp.MODE_LEGACY)
        self.assertEqual(config[BUDGET], 90)
        self.assertEqual(config[RESERVE], 30)
        self.assertIs(config[ALLOW], True)
        estimate = tr.estimate(config, daily=True)
        self.assertIsNone(estimate.reason, estimate.reason)
        self.assertEqual((estimate.max_runs, estimate.max_energy), (3, 90))
        # 新格式配置（全部消耗 + 清单）不会被误标成旧版预算。
        modern = self.raw_task({
            AUTO: True, ALLOW: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
            cp.TRAIN_ALL_PLAN_KEY: cp.training_all_to_config((TARGET0,)),
        })
        self.assertEqual(modern.config[cp.TRAIN_MODE_KEY], cp.MODE_ALL)
        self.assertTrue(tr.new_plan_active(modern.config))
        self.assertTrue(tr.authorized(modern))


if __name__ == '__main__':
    unittest.main()
