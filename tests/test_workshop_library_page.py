"""两种工坊页面共用确认、后台检查和前往打轴。"""
from unittest.mock import patch

from src import axis_local, workshop_axis as wa
from tests.test_workshop_axis import AXIS
from tests.test_workshop_install import PageCase
from tests.test_workshop_library import EDIT, V2


class InstalledPages(PageCase):
    def start(self, modern, legacy=False):
        from PySide6.QtCore import Qt
        name, _ = self.install()
        if legacy:
            import json
            rows = json.loads(self.path.read_bytes())
            rows[0].pop('original')
            self.path.write_text(json.dumps(rows))
        axis_local.edit(self.store, EDIT, name)
        self.store.use(name)
        old = self.row
        self.publish(wa.export(V2), revision=42, version='2.0.0')
        def request(endpoint, **kwargs):
            if endpoint == 'works/31':
                return {'versions': [self.row, old]}
            if endpoint == 'download/41':
                return wa.export(AXIS)
            return self.request(endpoint, **kwargs)
        self.client.request = request
        self.build(modern)
        self.shop.refresh.click()
        self.assertTrue(self.shop.running)
        self.assertEqual(self.store.load(name), EDIT)
        self.finish()
        if modern:
            self.assertEqual(self.shop.view.options[-1], '已安装 · 1')
            self.shop.view.set_current(3, False)
            self.press(self.shop.view, Qt.Key_Right)
        else:
            self.assertEqual(self.shop.view.itemText(4), '已安装 · 1 个更新')
            self.shop.view.setCurrentIndex(4)
        self.finish()
        self.assertTrue(self.shop.library.isVisible())
        self.assertFalse(self.shop.scroll.isVisible())

    def button(self, text):
        from PySide6.QtWidgets import QAbstractButton
        return next(b for b in self.shop.library.findChildren(QAbstractButton)
                    if b.accessibleName().startswith(text) or b.text() == text)

    def cycle(self, modern):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtCore import Qt
        self.start(modern)
        self.press(self.button('插件在这里管理'), Qt.Key_Space)
        self.window.switch_to.assert_called_with(self.manager)
        self.press(self.button('前往使用'), Qt.Key_Space)
        self.window.switch_to.assert_called_with(self.tab)
        self.assertEqual(self.tab.page().axis, EDIT)
        messages = []
        def answer(dialog):
            messages.append((dialog.ok_button.text(), dialog.message_label.text()))
            return accept
        with patch.object(Dialog, 'exec', answer):
            for action, result in [('更新', V2), ('回退', AXIS), ('卸载', None)]:
                accept = False
                before = self.files()
                self.press(self.button(action), Qt.Key_Space)
                self.assertFalse(self.shop.running)
                self.assertEqual(self.files(), before)
                accept = True
                self.press(self.button(action), Qt.Key_Space)
                self.finish()
                self.finish()
                if result:
                    self.assertEqual(self.tab.page().axis, result)
                else:
                    self.assertNotIn(AXIS.name, self.store.names())
                    self.assertEqual(self.tab.page().active, AXIS.name+' 副本')
                    self.assertIn(AXIS.name+' 副本', self.shop.info.text())
                    self.assertIn('普通本地轴', messages[-1][1])
        self.assertEqual(messages[0][0], '留一份副本再更新')
        self.assertIn('新增', messages[0][1])
        self.assertIn('删掉', messages[0][1])
        self.assertIn('改成', messages[0][1])
        self.assertFalse(self.shop.entries)
        self.manager._install_prepared.assert_not_called()
        if modern:
            self.shop.view._pick(0)
        else:
            self.shop.view.setCurrentIndex(0)
        self.finish()
        self.assertTrue(self.shop.scroll.isVisible())
        self.assertFalse(self.shop.library.isVisible())

    def test_open_checks_in_background_and_keeps_catalog_if_local_check_fails(self):
        from src import workshop_page
        self.install()
        self.publish(wa.export(V2), revision=42, version='2.0.0')
        self.shop = workshop_page.build_page(self.window, client=self.client, online=True)
        self.addCleanup(self.shop.deleteLater)
        self.addCleanup(self.shop.close)
        with patch.object(self.client, 'data') as download:
            self.shop.show()
            self.app.processEvents()
            self.assertTrue(self.shop.running)
            self.finish()
            self.assertEqual(self.shop.view.itemText(4), '已安装 · 1 个更新')
            self.assertEqual(self.store.load(AXIS.name), AXIS)
            self.shop.hide()
            self.shop.show()
            self.app.processEvents()
            self.assertTrue(self.shop.running)
            self.finish()
            download.assert_not_called()
        self.path.write_bytes(b'{')
        self.shop.refresh.click()
        self.finish()
        self.assertIn('备份', self.shop.info.text())
        self.assertEqual(self.shop.items[0].version, '2.0.0')

    def test_no_choice_after_removing_only_copy(self):
        from ok.ui.qt.kit import Dialog
        name, _ = self.install()
        self.store.use(name)
        self.build(False)
        self.tab.page()
        self.shop.view.setCurrentIndex(4)
        self.finish()
        with patch.object(Dialog, 'exec', return_value=True):
            self.button('卸载').click()
        self.finish()
        self.finish()
        self.assertEqual(self.tab.page().mode.text(), '未选用')
        self.assertEqual(self.store.names(), [])

    def test_refresh_keeps_the_recording_draft_open(self):
        from dataclasses import replace
        from ok.ui.qt.kit import Dialog
        self.start(False)
        page = self.tab.page()
        page.draft = replace(AXIS, name='录制草稿', loop=())
        page.reload(page.draft.name)
        with patch.object(Dialog, 'exec', return_value=True):
            self.button('更新').click()
        self.finish()
        self.finish()
        self.assertIs(page.axis, page.draft)
        self.assertEqual(page.active, AXIS.name)
        self.assertEqual(self.store.load(AXIS.name), V2)

    def test_pending_recovery_blocks_editing_until_files_are_checked(self):
        from src.workshop_installed import RecordError
        self.install()
        with patch.object(axis_local, 'recover', side_effect=RecordError('备份不完整')):
            page = self.tab.page()
            self.assertFalse(page.isEnabled())
            self.assertIn('备份', page.status.text())
        page.reload()
        self.assertTrue(page.isEnabled())
        self.assertEqual(page.axis, AXIS)

    def test_legacy_comparison_waits_for_click_and_cancel_skips_update(self):
        from ok.ui.qt.kit import Dialog
        with patch.object(self.client, 'data', wraps=self.client.data) as download:
            self.start(False, legacy=True)
            download.assert_called_once_with(self.item)  # 只有最初手动安装的那次
            download.reset_mock()
            before = self.files()
            self.button('更新').click()
            with patch.object(Dialog, 'exec', autospec=True, return_value=False) as confirm:
                self.finish()
            self.assertIn('删掉', confirm.call_args.args[0].message_label.text())
            download.assert_called_once_with(self.item)
            self.assertEqual(self.files(), before)

    def test_original(self):
        self.cycle(False)

    def test_modern(self):
        self.cycle(True)

    def test_offline_refresh_keeps_last_result(self):
        self.start(True)
        with patch.object(self.client, 'request', side_effect=ConnectionError):
            self.shop.refresh.click()
            self.finish()
        self.assertIn('上次结果', self.shop.entries[0].state)
        self.assertFalse(self.button('更新').isEnabled())
        self.assertTrue(self.button('卸载').isEnabled())
        self.assertEqual(self.store.load(AXIS.name), EDIT)

    def test_four_colors_and_two_sizes_without_motion(self):
        from ok.ui.qt.kit import theme
        from src.look import glass, style
        self.start(True)
        self.addCleanup(theme.set_theme, theme.mode)
        self.addCleanup(style.fill)
        self.addCleanup(glass.state.update, set=glass.state['set'])
        colors = set()
        for _, base, dark in glass.SETS:
            glass.state['set'] = base
            style.fill()
            theme.set_theme('dark' if dark else 'light')
            theme._refresh()
            for w, h in [(1000, 700), (1400, 930)]:
                self.shop.resize(w, h)
                self.app.processEvents()
                image = self.shop.grab().toImage()
                button = self.button('更新')
                colors.add(image.pixelColor(button.mapTo(self.shop, button.rect().topLeft())+button.rect().center()).name())
                self.assertEqual(self.shop.library.horizontalScrollBar().maximum(), 0)
                for title in ('前往使用', '更新', '回退', '卸载'):
                    b = self.button(title)
                    self.assertTrue(b.isVisible())
                    self.assertTrue(b.parentWidget().rect().contains(b.geometry()))
        self.assertGreater(len(colors), 1)
