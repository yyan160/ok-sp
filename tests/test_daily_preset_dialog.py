"""测试日常方案的应用边界。只写临时文件，不操作游戏。"""
import importlib.util
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import daily_preset_dialog as dialog
from src.daily_flow import daily_presets as plans
from tests.test_daily_presets import settings


class Config(dict):
    def validate(self, key, value):
        return True

    def __setitem__(self, key, value):
        raise AssertionError('不能逐项保存到磁盘')


class ApplyTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.config = Config(settings())
        self.config.config_file = self.path = folder / 'DailyUnifiedTask.json'
        self.path.write_text(json.dumps(self.config), encoding='utf-8')
        self.config.update({'高级设置': True})
        self.original = dict(self.config)
        self.before = self.path.read_bytes()
        self.task = SimpleNamespace(config=self.config)
        self.other = SimpleNamespace(config={'消耗模式': '全部', '部分领取次数': 1})
        self.enterContext(patch.object(dialog.extras, 'task_of', return_value=self.other))
        self.busy = self.enterContext(patch.object(dialog, 'busy', return_value=False))
        self.data = plans.capture(dict(self.config, 邮件=False, 地产协助=True))

    def unchanged(self):
        self.assertEqual(dict(self.config), self.original)
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_review_shows_goal_and_local_permission(self):
        from src.daily_flow import consumption_plan as cp
        self.config.update({cp.GOAL: True, cp.ONLY: False, cp.RATE: cp.RATE_AUTO})
        data = plans.capture({**self.config, cp.ONLY: True, '自动历练': True})
        shown = dialog.review(self.task, data)
        self.assertIn('按培养目标（仅当前危情等级）', dict(shown.lines)['历练目标'])
        self.assertNotIn('实战锻炼', str(shown.lines))
        self.assertIn('自动选择', dict(shown.lines)['精力设置'])
        self.assertNotIn(cp.ALLOW, shown.patch)
        self.assertIn('未允许', dict(shown.lines)['历练授权'])

    def test_review_and_result_agree_when_this_machine_has_a_list(self):
        from src.daily_flow import consumption_plan as cp
        target = next(iter(cp.TRAIN_TARGETS))
        old = plans.capture({**self.config, '日常筹备': plans.training_options.CHOOSE})
        self.config.update({cp.GOAL: False, cp.ONLY: True, cp.TRAIN_MODE_KEY: cp.MODE_ALL,
                            cp.TRAIN_ALL_PLAN_KEY: json.dumps([{'target': target}])})
        shown = dialog.review(self.task, old)
        self.assertEqual(dict(shown.lines)['历练目标'], '按本机的全部消耗清单')
        self.assertNotIn(cp.GOAL, shown.patch)
        self.config.update({cp.TRAIN_ALL_PLAN_KEY: '[]'})
        shown = dialog.review(self.task, old)
        self.assertIn('按培养目标（仅当前危情等级）', dict(shown.lines)['历练目标'])
        self.assertIs(shown.patch[cp.GOAL], True)

    def test_apply_once_and_keep_local_settings(self):
        shown = dialog.review(self.task, self.data)
        self.unchanged()
        self.assertIn(('新增', '地产协助'), shown.lines)
        self.assertIn(('取消', '邮件'), shown.lines)
        with patch('os.replace', wraps=os.replace) as replace:
            dialog.apply(self.task, self.data, shown, False)
            replace.assert_called_once()
        self.assertIs(self.config, self.task.config)
        self.assertTrue(self.config['高级设置'])
        saved = json.loads(self.path.read_bytes())
        self.assertNotIn('高级设置', saved)
        expected = dict(self.original, 邮件=False, 地产协助=True)
        del expected['高级设置']
        self.assertEqual(saved, expected)

    def test_block_before_and_during_write(self):
        shown = dialog.review(self.task, self.data)
        for checks in [[True], [False, True]]:
            self.busy.side_effect = checks
            with self.assertRaisesRegex(ValueError, '排队'):
                dialog.apply(self.task, self.data, shown, False)
            self.unchanged()

    def test_failed_save_or_validator_does_not_apply(self):
        shown = dialog.review(self.task, self.data)
        with patch('os.replace', side_effect=PermissionError()):
            self.assertRaises(PermissionError, dialog.apply, self.task, self.data, shown, False)
        self.unchanged()
        with patch.object(self.config, 'validate', return_value=False):
            self.assertRaises(ValueError, dialog.apply, self.task, self.data, shown, False)
        self.unchanged()

    def test_newer_or_damaged_config_not_overwritten(self):
        shown = dialog.review(self.task, self.data)
        for raw in [b'{', b'[]', json.dumps(dict(self.original, 允许消耗精力领奖=True)).encode(),
                    json.dumps(dict(self.original, 允许消耗精力领奖=0)).encode()]:
            self.path.write_bytes(raw)
            self.assertRaises(ValueError, dialog.apply, self.task, self.data, shown, False)
            self.assertEqual(self.original, self.config)
            self.assertEqual(raw, self.path.read_bytes())

    def test_spending_and_changed_external_settings_need_fresh_confirmation(self):
        data = plans.capture(dict(self.config, 速清空闲行程=True))
        shown = dialog.review(self.task, data)
        self.assertIn('全部可用行程', str(shown.warnings))
        self.assertRaises(ValueError, dialog.apply, self.task, data, shown, False)
        self.other.config.update(消耗模式='部分')
        self.assertRaises(ValueError, dialog.apply, self.task, data, shown, True)
        self.unchanged()
        shown = dialog.review(self.task, data)
        dialog.apply(self.task, data, shown, True)
        self.assertFalse(self.config['允许消耗精力领奖'])
        self.assertFalse(self.config['礼物不够就去买'])
        self.assertEqual(self.other.config, {'消耗模式': '部分', '部分领取次数': 1})

    def test_gift_defaults_and_hotel_rewards(self):
        gift = dialog._spending({'每日送礼': True}, {})
        self.assertIn('可买', str(gift))
        self.other.config.update(自动领取宝箱奖励=True, 领奖倍率='双倍领取', 刷取次数=3)
        data = plans.capture(dict(self.config, 希尔伯特旅馆=True))
        shown = dialog.review(self.task, data)
        self.assertIn('3 轮', str(shown.warnings))
        self.other.config.update(刷取次数=99)
        self.assertRaises(ValueError, dialog.apply, self.task, data, shown, True)
        self.unchanged()

    def test_unavailable_task_blocks_preview(self):
        with patch.object(dialog.extras, 'task_of', return_value=None):
            with self.assertRaisesRegex(ValueError, '自动悬赏'):
                dialog.review(self.task, self.data)
        self.unchanged()

    @unittest.skipUnless(all(importlib.util.find_spec(m) for m in ('ok', 'PySide6')), '需要 OK 和 Qt')
    def test_dialog_cancel_or_apply(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from ok.ui.qt.kit import Dialog
        app = QApplication.instance() or QApplication([])
        desk = QWidget()
        self.addCleanup(desk.deleteLater)
        desk.resize(900, 560)
        desk.close_sheet, desk.reload, desk.hint = Mock(), Mock(), Mock()
        desk.task = self.task
        store = plans.Store(self.path.with_name('daily_presets.json'))
        store.save_copy('工作日', self.data)

        def inspect(widget):
            self.assertIn('地产协助', widget.summary.toPlainText())
            self.assertEqual(widget.combo.currentText(), '工作日')
            return False

        with patch.object(Dialog, 'exec', inspect):
            dialog.show_presets(desk)
        self.unchanged()
        desk.reload.assert_not_called()
        with patch.object(Dialog, 'exec', lambda widget: widget.validate()):
            dialog.show_presets(desk)
        desk.reload.assert_called_once()
        self.assertFalse(self.config['邮件'])
        app.processEvents()
