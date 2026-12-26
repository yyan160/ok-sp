"""自定义路线编辑器离屏界面测试（#388）。只使用合成定位序列，不启动游戏，不发送输入。"""
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

from src.daily_flow.modules.exploration.route import (
    GROUND_FLOOR,
    MapResourceRef,
    Route,
    RoutePoint,
    RouteSegment,
    RouteStore,
    route_has_backtrack,
)
from src.daily_flow.modules.exploration.route_recorder import RouteEditorSession, synthetic_backtrack_scenario


@unittest.skipUnless(importlib.util.find_spec('PySide6'), '离屏界面测试需要 PySide6')
class RouteEditorPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = RouteStore(Path(tmp.name) / 'routes')
        self.scenario = synthetic_backtrack_scenario()

    def _make_page(self, **kwargs):
        from src.route_editor_page import build_page
        session = RouteEditorSession(self.store, **kwargs)
        page = build_page(session, scenario=self.scenario)
        self.addCleanup(page.deleteLater)
        page.resize(1100, 720)
        page.show()
        self.app.processEvents()
        return page

    def test_full_offline_workflow_three_segments_backtrack_preview_save_reopen_and_rerecord(self):
        page = self._make_page(
            expected_coord_version=self.scenario.resource.coord_version,
            expected_resource_id=self.scenario.resource.resource_id,
        )

        # 实时录制与单段试走在离线首版明确禁用
        self.assertFalse(page.live_record_button.isEnabled())
        self.assertFalse(page.trial_walk_button.isEnabled())
        self.assertIn('不发送游戏输入', page.capability_label.text())

        # 新建并录制三段含折返路线
        page.name_input.setText('临河三段折返验证')
        page.new_button.click()
        for _ in range(3):
            page.record_next_button.click()
        self.app.processEvents()

        self.assertEqual(page.segment_list.count(), 3)
        self.assertTrue(route_has_backtrack(page.session.route))
        self.assertTrue(page.session.traversable())
        self.assertIn('可离线回放', page.meta_label.text())
        self.assertIn('已连接', page.segment_list.item(1).text())

        # 停靠点新增、修改、删除（仅受支持动作）
        page.segment_list.setCurrentRow(1)
        page.stop_name_input.setText('支巷宝箱')
        page.stop_action_combo.setCurrentIndex(1)  # chest_interact
        page.stop_note_input.setText('折返点交互')
        page.add_stop_button.click()
        self.assertEqual(page.stop_list.count(), 1)
        self.assertIn('支巷宝箱', page.stop_list.item(0).text())

        page.stop_list.setCurrentRow(0)
        page.stop_name_input.setText('支巷宝箱（已核对）')
        page.update_stop_button.click()
        self.assertIn('已核对', page.stop_list.item(0).text())

        # 离线预览与离屏绘制检查
        page.preview_button.click()
        self.assertEqual(page.session.mode, 'previewing')
        page.preview_next_button.click()
        page.preview_next_button.click()
        page.preview_prev_button.click()
        self.app.processEvents()
        pixmap = page.canvas.grab()
        self.assertFalse(pixmap.isNull())
        summary = page.canvas.last_paint_summary
        self.assertTrue(summary['has_start'])
        self.assertTrue(summary['has_end'])
        self.assertTrue(summary['has_preview'])
        self.assertEqual(summary['walkable_segments'], 3)
        self.assertEqual(summary['broken_links'], 0)
        self.assertEqual(summary['stops'], 1)
        page.preview_button.click()  # 退出预览

        # 保存、另存与重新打开
        page.save_button.click()
        self.assertEqual(self.store.list_files(), ('route_1.json',))
        page.save_as_input.setText('linhe_backup')
        page.save_as_button.click()
        self.assertIn('linhe_backup.json', self.store.list_files())

        page.reopen_button.click()
        self.assertEqual(page.segment_list.count(), 3)
        self.assertEqual(page.stop_list.count(), 1)
        self.assertTrue(page.session.traversable())

        # 选中中段并单段重录（连续替换），检查前后连接仍正常
        page.segment_list.setCurrentRow(1)
        page.rerecord_button.click()
        self.app.processEvents()
        self.assertTrue(page.session.traversable())
        self.assertEqual(page.segment_list.count(), 3)
        page.canvas.grab()
        self.assertEqual(page.canvas.last_paint_summary['broken_links'], 0)

        # 删除停靠点
        page.stop_list.setCurrentRow(0)
        page.delete_stop_button.click()
        self.assertEqual(page.stop_list.count(), 0)

    def test_rerecord_mid_localization_failure_cancel_and_broken_link_visual(self):
        page = self._make_page(
            expected_coord_version=self.scenario.resource.coord_version,
            expected_resource_id=self.scenario.resource.resource_id,
        )
        page.new_button.click()
        for _ in range(3):
            page.record_next_button.click()
        page.save_button.click()
        intact_route = page.session.route

        # 1. 手动重录中段，喂入定位失效序列（产生缺口阻断）后取消 -> 原路线完好无损
        page.segment_list.setCurrentRow(1)
        page.begin_rerecord_manual(1)
        steps = page.feed_recording_fixes(self.scenario.rerecord_mid_with_loc_failure)
        self.assertTrue(any(s.status == 'paused' for s in steps))
        self.assertTrue(any(s.status == 'gap_blocked' for s in steps))
        page.canvas.grab()
        page.cancel_button.click()
        self.assertEqual(page.session.route, intact_route)
        self.assertTrue(page.session.traversable())

        # 2. 手动重录中段为后端断开的轨迹并提交 -> UI 明确标记断段，画布绘制红虚线断口
        page.begin_rerecord_manual(1)
        page.feed_recording_fixes(self.scenario.rerecord_mid_disconnected_after)
        page.finish_record_button.click()
        self.app.processEvents()
        self.assertFalse(page.session.traversable())
        self.assertIn('断开', page.diagnostic_label.text())
        self.assertIn('禁止试走', page.meta_label.text())
        page.canvas.grab()
        self.assertGreaterEqual(page.canvas.last_paint_summary['broken_links'], 1)

        # 重新打开恢复干净路线
        page.reopen_button.click()
        self.assertTrue(page.session.traversable())
        page.canvas.grab()
        self.assertEqual(page.canvas.last_paint_summary['broken_links'], 0)

    def test_incompatible_version_and_resource_still_previewable_with_warning(self):
        old_route = Route(
            name='旧坐标版本路线',
            resource=MapResourceRef('pack:old_v0', coord_version='20250101_000000', region_id='linhe', floor=GROUND_FLOOR),
            start=RoutePoint(100.0, 100.0),
            segments=(RouteSegment('seg_1', (RoutePoint(100.0, 100.0), RoutePoint(110.0, 105.0))),),
            route_id='legacy_coord',
        )
        fname = self.store.save(old_route)

        page = self._make_page(
            expected_coord_version=self.scenario.resource.coord_version,
            expected_resource_id=self.scenario.resource.resource_id,
        )
        page.open_route_file(fname)
        self.app.processEvents()
        self.assertEqual(page.session.route.name, '旧坐标版本路线')
        self.assertFalse(page.session.traversable())
        self.assertIn('坐标版本不匹配', page.diagnostic_label.text())
        self.assertIn('定位资源标识不匹配', page.diagnostic_label.text())
        pixmap = page.canvas.grab()
        self.assertFalse(pixmap.isNull())
        self.assertTrue(page.canvas.last_paint_summary['has_start'])

    def test_desktop_entry_works_without_map_resources_or_locator_and_fits_small_window(self):
        import sys
        from src.route_editor_page import build_desktop_page

        for mod in ('src.daily_flow.modules.exploration.geo', 'src.daily_flow.modules.exploration.locate',
                    'src.daily_flow.modules.exploration.pack', 'src.daily_flow.modules.exploration.replay'):
            sys.modules.pop(mod, None)

        tmp_cfg = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_cfg.cleanup)
        cfg_dir = Path(tmp_cfg.name)

        # 全新配置目录（无 map_resources、无游戏连接）也能新建、录制、重录、取消、保存并由新实例重新打开
        page = build_desktop_page(config_folder=cfg_dir)
        self.addCleanup(page.deleteLater)
        page.resize(900, 560)  # 最小窗口尺寸验证
        page.show()
        self.app.processEvents()

        # 打开离线编辑器不得加载定位四模块
        for mod in ('src.daily_flow.modules.exploration.geo', 'src.daily_flow.modules.exploration.locate',
                    'src.daily_flow.modules.exploration.pack', 'src.daily_flow.modules.exploration.replay'):
            self.assertNotIn(mod, sys.modules)

        self.assertFalse(page.live_record_button.isEnabled())
        self.assertFalse(page.trial_walk_button.isEnabled())
        self.assertIn('#188', page.live_record_button.text())
        self.assertIn('#190', page.trial_walk_button.text())
        self.assertIn('无需地图定位资源', page.capability_label.text())

        page.name_input.setText('无地图离线三段折返')
        page.new_button.click()
        for _ in range(3):
            page.record_next_button.click()
        page.segment_list.setCurrentRow(1)
        page.rerecord_button.click()
        # 取消一次未提交的断段重录
        page.begin_rerecord_manual(1)
        page.feed_recording_fixes(page.scenario.rerecord_mid_disconnected_after)
        page.cancel_button.click()
        page.save_button.click()
        self.app.processEvents()

        saved_files = list((cfg_dir / 'routes').glob('*.json'))
        self.assertEqual(len(saved_files), 1)
        self.assertFalse(page.grab().isNull())

        # 新实例重新打开，核对路线内容与断段提示
        page2 = build_desktop_page(config_folder=cfg_dir)
        self.addCleanup(page2.deleteLater)
        page2.open_route_file(saved_files[0].name)
        self.app.processEvents()
        self.assertEqual(page2.session.route.name, '无地图离线三段折返')
        self.assertEqual(len(page2.session.route.segments), 3)
        self.assertTrue(route_has_backtrack(page2.session.route))
        self.assertTrue(page2.session.traversable())


if __name__ == '__main__':
    unittest.main()
