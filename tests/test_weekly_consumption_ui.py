"""周本消耗设置的离线测试：默认/迁移结构不依赖 Qt，原生数值框合计保护需 PySide6。"""
import importlib.util
import os
import unittest

from src.daily_flow import consumption_plan as cp

HAS_QT = importlib.util.find_spec('PySide6') is not None
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


def _dispose_widgets(*widgets):
    from shiboken6 import isValid
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication

    for widget in widgets:
        if widget is not None and isValid(widget):
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app = QApplication.instance()
    if app is not None:
        app.processEvents()


class WeeklyConsumptionConfigTests(unittest.TestCase):
    D0, D1 = '永恒与瞬息', '告别与焚毁'

    def test_week_both_modes_directly_render_counts_no_edit_button_or_hidden_plan(self):
        from src import consumption_ui

        class Task:
            config = {}
            config_type = {'自动重案回顾': {'sub_configs': {True: []}}}
            config_description = {}
            default_config = {cp.LEGACY_WEEK_EXPECTED_KEY: 60}

        task = consumption_ui.configure_weekly(Task())
        expect = [*cp.WEEK_COUNT_KEYS.values()]
        self.assertEqual(task.config_type[cp.WEEK_MODE_KEY]['sub_configs'][cp.MODE_COUNT], expect)
        self.assertEqual(task.config_type[cp.WEEK_MODE_KEY]['sub_configs'][cp.MODE_ALL], expect)
        self.assertNotIn(cp.WEEK_PREVIEW_KEY, expect)
        self.assertEqual([task.default_config[k] for k in cp.WEEK_COUNT_KEYS.values()], [0, 0])
        self.assertEqual(task.default_config[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        for old in (cp.WEEK_COUNT_PLAN_KEY, cp.WEEK_COUNT_EDIT_KEY, cp.WEEK_COUNT_TARGET_KEY,
                    cp.WEEK_COUNT_VALUE_KEY, cp.LEGACY_WEEK_EXPECTED_KEY):
            self.assertNotIn(old, task.config_type)
            self.assertNotIn(old, task.default_config)
            self.assertNotIn(old, task.config_description)
        for key in cp.WEEK_COUNT_KEYS.values():
            self.assertEqual(task.config_type[key], {'min': 0, 'max': cp.WEEKLY_MAX_COUNT, 'step': 1})
            self.assertIn('两项合计最多3次', task.config_description[key])
        self.assertEqual([b['text'] for b in task.config_type[cp.WEEK_PREVIEW_KEY]['buttons']], ['试算'])

    def test_configure_weekly_without_config_description_attribute_is_safe(self):
        """OK 的 Task 对象没有 config_description；配置仍需完整挂上且不抛错。"""
        from src import consumption_ui

        class Task:
            config = {}
            config_type = {}
            default_config = {cp.LEGACY_WEEK_EXPECTED_KEY: 60}

        task = consumption_ui.configure_weekly(Task())
        self.assertFalse(hasattr(task, 'config_description'))
        self.assertEqual(task.default_config[cp.WEEK_MODE_KEY], cp.MODE_NONE)
        self.assertEqual([task.default_config[k] for k in cp.WEEK_COUNT_KEYS.values()], [0, 0])
        self.assertNotIn(cp.LEGACY_WEEK_EXPECTED_KEY, task.default_config)
        self.assertIn(cp.MODE_COUNT, task.config_type[cp.WEEK_MODE_KEY]['sub_configs'])

    def test_week_count_uses_two_inline_numbers_for_both_modes(self):
        base = {self.D0 + '次数': 1, self.D1 + '次数': 1}
        for mode in (cp.MODE_COUNT, cp.MODE_ALL):
            plan = cp.weekly_plan({cp.WEEK_MODE_KEY: mode, **base})
            self.assertTrue(plan.ok, plan.text)
            self.assertEqual(plan.allocations, ((self.D0, 1), (self.D1, 1)))
            self.assertIn('2 次', plan.text)
            self.assertIn('120 精力', plan.text)
        absent = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 0, self.D1 + '次数': 0})
        self.assertFalse(absent.ok)
        only_second = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 0, self.D1 + '次数': 2})
        self.assertTrue(only_second.ok, only_second.text)
        self.assertEqual(only_second.allocations, ((self.D1, 2),))

    def test_weekly_total_over_three_is_rejected_not_silently_truncated(self):
        plan = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_ALL,
                               self.D0 + '次数': 3, self.D1 + '次数': 1})
        self.assertFalse(plan.ok)
        self.assertIn('3', plan.error)
        self.assertEqual(plan.allocations, ())
        self.assertTrue(cp.execution_reason_for_weekly({cp.WEEK_MODE_KEY: cp.MODE_NONE}))
        self.assertTrue(cp.execution_reason_for_weekly({cp.WEEK_MODE_KEY: cp.MODE_ALL,
                                                       self.D0 + '次数': 0, self.D1 + '次数': 0}))
        ok = {cp.WEEK_MODE_KEY: cp.MODE_COUNT, self.D0 + '次数': 2, self.D1 + '次数': 1}
        self.assertIsNone(cp.execution_reason_for_weekly(ok))


@unittest.skipUnless(HAS_QT, '需要 PySide6')
class WeeklyTotalGuardTests(unittest.TestCase):
    """离屏原生数值框：单项到顶3，另一项再加时自动把前项挤回，合计永不超3。"""

    def setUp(self):
        self._widgets = []
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        _dispose_widgets(*reversed(self._widgets))

    def test_weekly_two_numbers_share_one_hard_total_of_three(self):
        from PySide6.QtCore import QObject, Signal
        from ok.ui.qt.kit.inputs import NumberBox
        from src import consumption_ui

        class Editor(QObject):
            value_changed = Signal(object)

            def __init__(self, key, config):
                super().__init__()
                self.key, self.config = key, config
                self.spin_box = NumberBox(0, 0, cp.WEEKLY_MAX_COUNT, 1)
                self.spin_box.valueChanged.connect(self.update_config)

            def update_config(self, value):
                self.config[self.key] = value
                self.value_changed.emit(value)

        class Form(QObject):
            pass

        form = Form()
        form.config = {}
        form.config_widget_by_key = {key: Editor(key, form.config) for key in cp.WEEK_COUNT_KEYS.values()}
        self.assertTrue(consumption_ui.install_weekly_total_guard(form))
        first, second = [form.config_widget_by_key[key].spin_box for key in cp.WEEK_COUNT_KEYS.values()]
        self._widgets.extend((first, second))
        for _ in range(4):
            first.setValue(first.value() + 1)
        self.app.processEvents()
        self.assertEqual((first.value(), second.value()), (3, 0))
        second.setValue(1)  # 用户正在改的“告别”保留1；超额从另一项“永恒”让出，合计仍3
        self.app.processEvents()
        self.assertEqual((first.value(), second.value()), (2, 1))
        self.assertEqual(list(form.config.values()), [2, 1])
        plan = cp.weekly_plan({cp.WEEK_MODE_KEY: cp.MODE_ALL, **form.config})
        self.assertTrue(plan.ok)
        self.assertEqual(sum(count for _, count in plan.allocations), 3)


@unittest.skipUnless(HAS_QT, '需要 PySide6')
class WeeklyLedgerDeskButtonTests(unittest.TestCase):
    def test_ledger_button_is_an_advanced_item_without_becoming_a_saved_setting(self):
        """原生按钮没有默认值，但属于高级设置；新界面必须列出/显示它，不能当作保存项。"""
        from types import SimpleNamespace
        from src.look import desk

        key = '重案回顾耗尽记录'
        task = SimpleNamespace(
            default_config={'开关': False, '次数': 1},
            config={'开关': False, '次数': 1},
            config_type={
                '开关': {'sub_configs': {True: ['次数']}},
                key: {'type': 'button', 'buttons': [{'text': '查看', 'callback': lambda *_: None}]},
            },
            advanced_keys=('次数', key),
        )
        self.assertNotIn(key, task.default_config)
        self.assertEqual(desk.common(task), ['开关'])
        groups = desk.groups(task)
        self.assertEqual([*(k for g in groups for k in g[2])], ['次数', key])
        self.assertEqual([*desk.shown(task, ['次数', key])], ['次数', key])


if __name__ == '__main__':
    unittest.main()
