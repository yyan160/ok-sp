"""纯数据安装与分享。目录、下载和投稿文件都在本地生成。"""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from src import axis_local, workshop_axis as wa, workshop_cloud as cloud, workshop_installed as records, workshop_page
from src.daily_flow import axis
from tests.test_workshop_axis import AXIS, CONTENT, DESKTOP, TEXT, payload, work


class Local(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = axis.Store(self.root / 'axes')
        self.path = self.root / 'workshop' / 'installed.json'
        self.client = cloud.Client('https://one.example', self.root, previews=workshop_page.PREVIEWS)
        self.publish(wa.export(AXIS))
        self.item = cloud.parse(self.row)
        self.client.request = self.request

    def publish(self, content, **changes):
        self.row = work(content, **changes)
        self.content = content

    def request(self, endpoint, **kwargs):
        if endpoint == 'works?tab=all':
            return {'items': [self.row]}
        if endpoint == 'works/31':
            return {'versions': [self.row]}
        self.assertEqual(endpoint, 'download/'+str(self.row['revision']))
        self.assertTrue(kwargs['public'])
        return self.content

    def install(self):
        data = records.download(self.client, self.item)
        return wa.install(data, self.client.origin, self.item, self.store)

    def files(self):
        return {p: p.read_bytes() for p in self.root.rglob('*') if p.is_file()}


class Installs(Local):
    def test_opening_without_loop_uses_format_two_and_installs_without_selecting(self):
        found = replace(AXIS, loop=())
        content = wa.export(found)
        self.assertEqual(json.loads(content)['schema'], 2)
        self.publish(content, schema=2)
        self.item = cloud.parse(self.row)
        old = cloud.Client(folder=self.root, previews={('axis', 1): wa.preview})
        old.request = self.request
        with self.assertRaisesRegex(ValueError, '不支持该作品类型或格式版本'):
            old.preview(self.item)
        self.assertIn('没有循环，只打启动', self.client.preview(self.item))
        self.assertNotIn('直接进入循环', wa.public_text(found))
        name, _ = self.install()
        self.assertEqual(self.store.load(name), found)
        self.assertEqual(axis_local.selected(self.store), '')

    def test_published_by_name_and_code_and_first_install_does_not_choose(self):
        (item,), _ = self.client.listing()
        self.assertTrue(item.matches('测试队'))
        self.assertEqual(item, self.client.by_code('31'))
        self.assertEqual(self.client.preview(item), wa.preview(payload()))
        name, local_id = self.install()
        before = self.files()
        self.assertEqual(self.install(), (name, local_id))
        self.assertEqual(before, self.files())
        self.assertEqual(self.store.load(name), AXIS)
        self.assertEqual(axis_local.selected(axis.Store(self.store.folder)), '')
        row, = records.load(self.path)
        digest = sha256((self.store.folder / (name+'.axis')).read_bytes()).hexdigest()
        self.assertEqual(row, records.Record('https://one.example', 'test-axis', 'SP-31', '1.2.0', 41,
                                             'axis', 1, item.sha256, item.author, item.name, local_id, digest,
                                             (self.store.folder / (name+'.axis')).read_bytes().decode()))
        self.store.use(name)
        self.assertEqual(axis_local.selected(self.store), name)

    def test_deleting_selected_axis_does_not_activate_a_workshop_copy(self):
        for schema, seconds in ((1, 1.5), (2, .17)):
            with self.subTest(schema=schema):
                self.store = axis.Store(self.root / str(schema) / 'axes')
                self.store.save(replace(AXIS, name='Local'))
                self.store.use('Local')
                found = replace(AXIS, name='A-workshop', opening=(),
                                loop=(axis.Step('switch', 1), axis.Step('attack', seconds=seconds)))
                content = wa.export(found)
                self.assertEqual(json.loads(content)['schema'], schema)
                self.publish(content, schema=schema)
                self.item = cloud.parse(self.row)
                name, local_id = self.install()
                self.assertEqual(axis_local.selected(self.store), 'Local')

                self.store.delete('Local')
                reopened = axis.Store(self.store.folder)
                self.assertEqual(axis_local.selected(reopened), '')
                self.assertEqual(self.install(), (name, local_id))
                self.assertEqual(axis_local.selected(reopened), '')
                self.assertEqual(reopened.load(name), found)
                reopened.use(name)
                self.assertEqual(axis_local.selected(reopened), name)

    def test_implicit_choice_still_finds_a_regular_local_axis(self):
        self.publish(wa.export(replace(AXIS, name='A-workshop')))
        self.item = cloud.parse(self.row)
        self.store.save(replace(AXIS, name='Local'))
        self.store.use('Local')
        self.install()
        self.store.save(replace(AXIS, name='Z-local'))
        self.store.delete('Local')
        self.assertEqual(axis_local.selected(self.store), 'Z-local')
        (self.store.folder / self.store.USING).unlink()
        self.assertEqual(axis_local.selected(self.store), 'Z-local')
        self.store.use('')
        self.assertEqual(axis_local.selected(self.store), '')

    def test_same_title_other_service_and_new_version_are_separate(self):
        mine = replace(AXIS, opening=())
        self.store.save(mine)
        first, _ = self.install()
        self.assertEqual(first, '测试队 2')
        self.client.origin = 'https://two.example'
        self.assertEqual(self.install()[0], '测试队 3')
        self.client.origin = 'https://one.example'
        self.publish(CONTENT, revision=42, version='v2.0.0')
        self.item = cloud.parse(self.row)
        self.assertEqual(self.install()[0], '测试队 v2.0.0')
        self.assertEqual(self.store.load('测试队'), mine)
        self.assertEqual(axis_local.selected(self.store), '测试队')
        self.assertEqual(len({r.local_id for r in records.load(self.path)}), 3)

    def test_rename_and_edit_keep_identity_but_same_file_name_cannot_take_over(self):
        name, local_id = self.install()
        changed = replace(AXIS, name='改过的', opening=())
        axis_local.edit(self.store, changed, name)
        self.store.delete(name)
        self.store.save(AXIS)
        self.assertEqual(self.install(), ('改过的', local_id))
        self.assertEqual(self.store.load('改过的'), changed)
        self.store.delete('改过的')
        self.assertEqual(self.install()[0], '测试队 2')
        self.assertEqual(self.store.load(name), AXIS)
        self.assertEqual(len(records.load(self.path)), 1)

    def test_preview_does_not_authorize_a_changed_or_withdrawn_version(self):
        self.store.save(replace(AXIS, name='甲队'))
        before = self.files()
        for change in [dict(version='2.0.0'), dict(hash='b'*64), dict(revision=42), dict(schema=2),
                       dict(kind='plugin'), dict(status='withdrawn'), dict(bytes=len(CONTENT)+1)]:
            with self.subTest(change=change):
                self.publish(CONTENT)
                self.client.preview(self.item)
                self.row.update(change)
                self.assertRaises(ValueError, self.install)
                self.assertEqual(self.files(), before)
        self.publish(CONTENT)
        for broken in (CONTENT[:-1], CONTENT[:-1]+b'!', b''):
            self.content = broken
            self.assertRaisesRegex(ValueError, '摘要', self.install)
        with patch.object(self.client, 'data', side_effect=ConnectionError):
            self.assertRaises(ConnectionError, self.install)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.store.using(), '甲队')

    def test_republished_same_version_cannot_replace_original(self):
        self.install()
        before = self.files()
        self.publish(wa.export(replace(AXIS, opening=())))
        self.item = cloud.parse(self.row)
        self.assertRaisesRegex(records.RecordError, '同一版本', self.install)
        self.assertEqual(self.files(), before)

    def test_unsupported_actions_schema_or_long_fields_do_not_install(self):
        for text, schema in [(TEXT.replace('技能', '未知动作'), 1), (TEXT, 3), (TEXT.replace('测试队', '轴'*41), 1)]:
            with self.subTest(schema=schema):
                self.publish(json.dumps(dict(kind='axis', schema=schema, data=payload(text))).encode(), schema=schema)
                self.item = cloud.parse(self.row)
                with self.assertRaisesRegex(ValueError, self.item.minimum):
                    workshop_page.explained(lambda: self.client.preview(self.item), item=self.item)
                self.assertRaises(ValueError, self.install)
                self.assertEqual(self.files(), {})

    def test_broken_record_is_kept_and_reported(self):
        self.path.parent.mkdir()
        for n, raw in enumerate((b'{', b'[{}]', b'null', b'\xff'), 1):
            self.path.write_bytes(raw)
            with self.assertRaisesRegex(records.RecordError, '备份'):
                workshop_page.explained(self.install, writing=True)
            self.assertIn(raw, [f.read_bytes() for f in self.path.parent.glob('*.bak')])
            self.assertEqual(len(self.files()), n)
            self.assertFalse(self.store.names())

    def test_disk_full_locked_choice_and_locked_record_restore_exact_files(self):
        self.store.save(replace(AXIS, name='甲队'))
        before = self.files()
        for target, method in [(axis.Store, 'use'), (axis.Store, 'save'), (records, 'save')]:
            with self.subTest(method=method), patch.object(target, method, side_effect=OSError('磁盘已满')):
                self.assertRaises(OSError, self.install)
                self.assertEqual(self.files(), before)
        self.install()
        self.client.origin = 'https://two.example'
        before = self.files()
        with patch.object(Path, 'replace', side_effect=PermissionError):
            self.assertRaises(PermissionError, self.install)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.store.using(), '甲队')

    def test_conflict_after_picking_a_free_name_preserves_both_files_and_choice(self):
        self.store.save(replace(AXIS, name='甲队'))
        self.store.use('原来的轴已移走')
        self.store.save(AXIS)
        before = self.files()
        with patch.object(self.store, 'free', return_value=AXIS.name):
            with self.assertRaises(FileExistsError):
                self.install()
        self.assertEqual(self.files(), before)

    def test_rollback_leaves_a_recording_that_reused_the_installed_name(self):
        recording = replace(AXIS, opening=())

        def fail(path, rows):
            self.store.delete(AXIS.name)
            axis_local.create(self.store, recording, select=False)
            raise OSError('磁盘已满')

        with patch.object(records, 'save', fail):
            self.assertRaises(OSError, self.install)
        self.assertEqual(self.store.load(recording.name), recording)
        self.assertEqual(axis_local.selected(self.store), '')
        self.assertFalse(self.path.exists())

    def test_failed_edit_preserves_the_number_and_content(self):
        name, _ = self.install()
        before = self.files()
        with patch.object(Path, 'replace', side_effect=PermissionError):
            self.assertRaises(PermissionError, axis_local.edit, self.store, replace(AXIS, opening=()), name)
        self.assertEqual(self.files(), before)

    def test_failed_rename_preserves_a_choice_written_in_place(self):
        self.store.save(AXIS)
        self.store.save(replace(AXIS, name='乙队'))

        def fail(name):
            self.assertEqual(self.store.using(), '新名字')
            if change:
                self.store.use('乙队')
            raise PermissionError

        for change in (False, True):
            self.store.use(AXIS.name)
            with self.subTest(change=change), patch.object(self.store, 'delete', fail):
                self.assertRaises(PermissionError, axis_local.rename, self.store, AXIS, '新名字')
                self.assertEqual(self.store.using(), '乙队' if change else AXIS.name)

    def test_failed_rename_keeps_one_original_and_its_choice(self):
        """选择文件写不进、旧文件删不掉，都退回原样，同一版本仍找得到原来那份。"""
        name, local_id = self.install()
        self.store.save(replace(AXIS, name='甲队'))
        failures = {'选择写不进': (Path, 'replace'), '旧文件删不掉': (axis.Store, 'delete'), '存不下': (axis.Store, 'save')}
        for using in (name, '甲队', ''):
            self.store.use(using)
            before = self.files()
            for reason, (target, method) in failures.items():
                if method == 'replace' and using != name:
                    continue        # 没在用的，改名不碰选择文件
                with self.subTest(reason, using=using):
                    with patch.object(target, method, side_effect=PermissionError):
                        self.assertRaises(PermissionError, axis_local.rename, self.store, AXIS, '新名字')
                    self.assertEqual(self.files(), before)
                    self.assertEqual(self.install(), (name, local_id))
                    self.assertEqual(axis_local.selected(self.store), using)
        self.store.use(name)
        self.assertEqual(axis_local.rename(self.store, AXIS, '甲队'), '甲队 2')
        self.assertEqual(self.install(), ('甲队 2', local_id))
        self.assertEqual((axis_local.selected(self.store), self.store.names()), ('甲队 2', ['甲队', '甲队 2']))

    def test_failed_rename_without_a_recorded_choice_leaves_none(self):
        self.store.save(AXIS)
        before = self.files()
        with patch.object(axis.Store, 'delete', side_effect=PermissionError):
            self.assertRaises(PermissionError, axis_local.rename, self.store, AXIS, '新名字')
        self.assertEqual(self.files(), before)

    def test_notes_and_private_information_in_public_preview(self):
        for note in ('账号小白', '12345678', r'C:\测试', 'name@example', '/用户/文档'):
            step = replace(AXIS.loop[0], note=note)
            found = replace(AXIS, loop=(step, *AXIS.loop[1:]), opening=())
            text = wa.public_text(found)
            self.assertIn('备注：'+note, text)
            self.assertIn('私人信息', text)
            self.assertIn('没有开场动作', text)
        self.assertNotIn('私人信息', wa.public_text(AXIS))
        self.assertRaises(ValueError, wa.export, replace(AXIS, name='测试#隐藏'))


@skipUnless(DESKTOP, '需要桌面框架')
class PageCase(Local):
    def setUp(self):
        super().setUp()
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])
        from src.preview import Preview
        from src.look import motion
        self.enterContext(patch.object(motion.clock, 'still', True))
        self.enterContext(patch('ok.core.script_packager.scan_import_folders', return_value=[]))
        self.enterContext(patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}))
        self.enterContext(patch.object(axis, 'Store', return_value=self.store))
        self.manager = Mock(_busy=False)
        self.window = SimpleNamespace(plugin_tab=self.manager, add_page=Mock(), switch_to=Mock())
        Preview(None)._add_axis_page(self.window)
        self.tab = self.window.axis_tab
        self.assertIs(self.tab, self.window.add_page.call_args.args[0])
        self.addCleanup(self.tab.deleteLater)
        self.addCleanup(self.tab.hide)

    def build(self, modern):
        if modern:
            from src import look
            self.enterContext(patch.object(look, '_log'))
            self.assertTrue(look.install())
            self.addCleanup(look.uninstall)
        self.shop = workshop_page.build_page(self.window, client=self.client)
        self.addCleanup(self.shop.deleteLater)
        self.addCleanup(self.shop.close)
        self.shop.populate((self.item,), '测试')
        self.shop.resize(1000, 700)
        self.shop.show()
        self.app.processEvents()

    def finish(self):
        operation, done = self.manager._start_job.call_args.args
        done(operation())
        self.app.processEvents()

    def press(self, widget, key):
        from PySide6.QtCore import Qt, QEvent
        from PySide6.QtGui import QKeyEvent
        widget.setFocus()
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            self.app.sendEvent(widget, QKeyEvent(kind, key, Qt.NoModifier))
        self.app.processEvents()


class Pages(PageCase):
    def test_new_look_by_code_scrolls_open_page_without_activating(self):
        from PySide6.QtCore import Qt
        self.store.save(replace(AXIS, name='常用队'))
        self.store.use('常用队')
        self.build(True)
        page = self.tab.page()
        self.tab.resize(1000, 700)
        self.tab.show()
        self.app.processEvents()
        bar = page.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.assertGreater(bar.value(), 0)
        self.tab.hide()
        self.shop.search.setText('SP-31')
        self.press(self.shop.search, Qt.Key_Return)
        self.finish()
        self.finish()
        sheet = self.shop.gallery.sheet
        self.assertIn('循环第 6 步', sheet.preview_content.cells[-1].accessibleName())
        self.assertEqual(sheet.action.accessibleName(), '安装到打轴')
        self.assertEqual(self.store.names(), ['常用队'])
        self.press(sheet.action, Qt.Key_Return)
        self.finish()
        self.assertIn('已安装', sheet.note.text())
        self.assertEqual(sheet.action.accessibleName(), '前往打轴')
        self.press(sheet.action, Qt.Key_Space)
        self.window.switch_to.assert_called_once_with(self.tab)
        self.tab.show()
        self.app.processEvents()
        self.assertEqual(page.axis, AXIS)
        self.assertEqual(bar.value(), 0)
        self.assertEqual(page.names.currentText(), '测试队')
        self.assertEqual(page.mode.text(), '查看中')
        self.assertEqual(self.store.using(), '常用队')
        with patch.object(self.store, 'delete', side_effect=PermissionError):
            page.title.setText('我的改名')
            page.rename()
        self.assertEqual((page.title.text(), page.mode.text()), ('测试队', '查看中'))
        self.assertEqual(self.store.names(), ['常用队', '测试队'])
        page.title.setText('我的改名')
        page.rename()
        page.change(opening=())
        self.assertEqual(self.install()[0], '我的改名')
        self.assertEqual(self.store.using(), '常用队')
        self.press(page.use_button, Qt.Key_Space)
        self.assertEqual(self.store.using(), '我的改名')
        self.manager._install_prepared.assert_not_called()

    def test_axis_follows_description_and_cells_are_read_only(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QAccessible
        from PySide6.QtWidgets import QLabel, QToolTip
        self.build(True)
        self.shop.details(self.item)
        self.finish()
        self.app.processEvents()
        sheet = self.shop.gallery.sheet
        body = sheet.scroll.widget()
        author = next(w for w in body.findChildren(QLabel) if self.item.description in w.text())
        positions = [w.mapTo(body, w.rect().topLeft()).y() for w in
                     (sheet.banner, sheet.buttons['follow'], author, sheet.preview_content, sheet.more)]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(sheet.install_notice.text(), wa.INSTALL_NOTICE)
        self.assertIs(sheet.install_notice.parentWidget(), sheet.action.parentWidget())
        self.assertFalse(sheet.scroll.isAncestorOf(sheet.install_notice))
        self.assertEqual(sheet.scroll.verticalScrollBar().value(), 0)
        cells = sheet.preview_content.cells
        self.assertEqual(len(cells), len(AXIS.steps))
        for i, cell in enumerate(cells):
            words = QAccessible.queryAccessibleInterface(cell).text(QAccessible.Name)
            self.assertIn(wa.line(AXIS, i), words)
            self.assertIn(words, cell.toolTip())
            self.assertFalse(cell.acceptDrops())
        self.assertIn('没亮就跳过', cells[2].accessibleName())
        self.assertIn('紧跟上一步', cells[6].accessibleName())
        with patch.object(QToolTip, 'showText') as tip:
            self.press(sheet.buttons['follow'], Qt.Key_Tab)
            self.assertTrue(cells[0].hasFocus())
            self.press(cells[0], Qt.Key_Right)
            self.assertTrue(cells[1].hasFocus())
            self.assertEqual(tip.call_args.args[1], cells[1].toolTip())
            self.press(cells[2], Qt.Key_Tab)
            self.assertTrue(cells[3].hasFocus())
            for key in (Qt.Key_Return, Qt.Key_Space, Qt.Key_Delete):
                self.press(cells[3], key)
        self.assertEqual(self.manager._start_job.call_count, 1)
        self.assertFalse(self.files())

    def test_long_axis_wraps_to_exact_height_and_keeps_focus_visible_in_four_colors(self):
        from ok.ui.qt.kit import theme
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel, QWidget
        from src.axis_overlay import COLORS
        from src.look import glass, style
        from src.look.controls import short
        found = axis.parse('队伍: 灰姑娘, 汀思黎, 馨西亚二世, 库拉蒂\n'
                           + '灰姑娘 技能, 绝技?, 普攻 3秒, 闪避\n+馨西亚二世 技能, 绝技?, 普攻 2秒, 闪避\n'*4)
        self.publish(wa.export(found))
        self.item = cloud.parse(self.row)
        self.build(True)
        self.shop.resize(860, 612)
        self.shop.details(self.item)
        self.finish()
        self.app.processEvents()
        sheet = self.shop.gallery.sheet
        preview = sheet.preview_content
        self.assertEqual(sheet.grow.x, 1)
        self.assertIn('没有开场动作，直接进入循环', [w.text() for w in preview.findChildren(QLabel)])
        members = [w for w in preview.findChildren(QWidget) if ' 号 ' in w.accessibleName()]
        self.assertEqual([w.accessibleName() for w in members], [f'{i} 号 {n}' for i, n in enumerate(found.team, 1)])
        self.assertEqual(len({w.y() for w in members}), 1)
        self.assertEqual(short(found.team[2], 13, 600, members[2].width()-50), found.team[2])
        cells = preview.cells
        self.assertEqual(len(cells), 40)
        board = cells[0].parentWidget()
        self.assertGreater(cells[-1].y(), 0)
        self.assertEqual(board.height(), cells[-1].geometry().bottom()+1)
        self.assertTrue(all(board.rect().contains(c.geometry()) for c in cells))
        self.assertEqual(sheet.scroll.horizontalScrollBar().maximum(), 0)
        self.assertTrue(sheet.rect().contains(sheet.panel.geometry()))
        self.addCleanup(theme.set_theme, theme.mode)
        self.addCleanup(style.fill)
        self.addCleanup(glass.state.update, set=glass.state['set'])
        for _, base, dark in glass.SETS:
            glass.state['set'] = base
            style.fill()
            theme.set_theme('dark' if dark else 'light')
            theme._refresh()
            self.app.processEvents()
            image = board.grab().toImage()
            for i in (0, 5):
                point = cells[i].pos()
                d = image.devicePixelRatio()
                color = image.pixelColor(round((point.x()+37)*d), round((point.y()+66)*d))
                self.assertEqual(color.name().upper(), COLORS[found.slot(i)])
        self.press(cells[0], Qt.Key_Down)
        self.assertGreater(self.app.focusWidget().y(), 0)
        self.press(cells[-2], Qt.Key_Right)
        self.assertTrue(cells[-1].hasFocus())
        self.assertGreater(sheet.scroll.verticalScrollBar().value(), 0)
        view = sheet.scroll.viewport()
        self.assertTrue(view.rect().contains(cells[-1].mapTo(view, cells[-1].rect().bottomRight())))

    def test_short_share_fits_both_rows_and_original_still_shows_text(self):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtWidgets import QScrollArea
        from src import axis_share, look
        self.build(True)
        self.shop.resize(860, 612)

        def inspect(dialog):
            dialog.open()
            self.app.processEvents()
            area = dialog.panel.findChild(QScrollArea)
            self.assertEqual(area.verticalScrollBar().maximum(), 0)
            cells = area.widget().cells
            self.assertEqual(len(cells), len(AXIS.steps))
            self.assertEqual(cells[-1].y(), 0)
            self.assertLessEqual(area.height(), cells[-1].parentWidget().geometry().bottom()+2)
            dialog.reject()
            return False

        with patch.object(Dialog, 'exec', inspect), patch.object(axis_share, 'Client', return_value=self.client):
            axis_share.share(self.shop, AXIS)
        look.uninstall()
        dialog = Dialog(self.shop, '分享到工坊', '', scroll_message=True)
        self.addCleanup(dialog.deleteLater)
        axis_share.preview(dialog, AXIS)
        self.assertEqual(dialog.message_label.text(), wa.public_text(AXIS))

    def test_share_shows_notes_as_text_and_keeps_tab_inside_dialog(self):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel, QScrollArea
        from src import axis_share
        self.build(True)
        self.shop.resize(860, 612)
        notes = ('等黄圈', '账号<b>小白</b>')
        steps = [replace(step, note=note) for step, note in zip(AXIS.loop, notes)]
        found = replace(AXIS, loop=(*steps, *AXIS.loop[2:], *AXIS.loop*6))
        dialog = Dialog(self.shop, '分享到工坊', '', width=580, scroll_message=True)
        self.addCleanup(dialog.deleteLater)
        axis_share.preview(dialog, found)
        dialog.open()
        self.app.processEvents()
        area = dialog.panel.findChild(QScrollArea)
        preview = area.widget()
        self.assertIn('私人信息', dialog.message_label.text())
        self.assertNotIn('循环 ·', dialog.message_label.text())
        self.assertTrue(dialog.rect().contains(dialog.panel.geometry()))
        self.assertGreater(area.verticalScrollBar().maximum(), 0)
        self.assertFalse(area.isAncestorOf(dialog.ok_button))
        self.assertEqual(area.horizontalScrollBar().maximum(), 0)
        cells = preview.cells
        board = cells[-1].parentWidget()
        image = board.grab().toImage()
        for i, note in enumerate(notes):
            cell = cells[len(found.opening)+i]
            self.assertIn('备注：'+note, cell.accessibleName())
            label, = [w for w in preview.findChildren(QLabel) if w.text().endswith(note)]
            self.assertEqual(label.textFormat(), Qt.PlainText)
            self.assertGreater(label.y(), board.geometry().bottom())
            self.assertFalse(label.wordWrap())
            d = image.devicePixelRatio()
            dot = image.pixelColor(round((cell.x()+(63 if i == 0 else 11))*d), round(11*d))
            self.assertEqual(dot.name(), '#ffd479')
        self.assertIn('&lt;b&gt;', cells[4].toolTip())
        self.press(dialog.ok_button, Qt.Key_Tab)
        self.assertTrue(cells[0].hasFocus())
        self.press(cells[0], Qt.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.press(cells[-1], Qt.Key_Tab)
        self.assertTrue(dialog.cancel_button.hasFocus())
        self.press(dialog.cancel_button, Qt.Key_Backtab)
        self.assertTrue(cells[-1].hasFocus())
        self.press(cells[-1], Qt.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertFalse(self.files())

    def test_original_dialog_first_install_and_explicit_choice(self):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtCore import Qt
        self.build(False)
        self.shop.details(self.item)
        with patch.object(Dialog, 'exec', return_value=True):
            self.finish()
        self.finish()
        success, = [d for d in self.shop.findChildren(Dialog) if d.isVisible()]
        self.assertEqual(success.title_label.text(), '已安装')
        self.assertFalse(self.tab.is_built())
        self.press(success, Qt.Key_Return)
        self.window.switch_to.assert_called_once_with(self.tab)
        page = self.tab.page()
        self.assertEqual(page.axis, AXIS)
        self.assertEqual(page.active, '')
        self.assertEqual(axis_local.selected(self.store), '')
        page.use_button.click()
        self.assertEqual(axis_local.selected(self.store), '测试队')

    def test_invalid_schema_and_actions_never_use_plugin(self):
        from PySide6.QtWidgets import QLabel
        toast = self.enterContext(patch('ok.ui.qt.kit.show_toast'))
        self.build(True)
        self.shop.details(replace(self.item, schema=3))
        sheet = self.shop.gallery.sheet
        self.assertFalse(sheet.action.isEnabled())
        self.assertTrue(any(self.item.minimum in w.text() for w in sheet.findChildren(QLabel) if w.isVisible()))
        self.manager._start_job.assert_not_called()
        sheet.dismiss()
        self.publish(CONTENT.replace('技能'.encode(), '飞行'.encode()))
        self.shop.details(cloud.parse(self.row))
        with self.assertRaisesRegex(ValueError, self.item.minimum) as error:
            self.finish()
        self.manager._start_job.call_args.kwargs['on_error'](str(error.exception))
        self.assertIn(self.item.minimum, toast.call_args.args[1])
        self.assertFalse(self.shop.running)
        sheet = self.shop.gallery.sheet
        sheet.action.click()
        self.assertIs(self.shop.gallery.sheet, sheet)
        self.assertTrue(self.shop.running)
        self.manager._confirm_import.assert_not_called()
        self.assertFalse(self.files())

    def test_broken_records_are_explained_on_the_page(self):
        from ok.ui.qt.kit import Dialog
        self.enterContext(patch('ok.ui.qt.kit.show_toast'))
        self.build(False)
        self.path.parent.mkdir()
        self.path.write_bytes(b'{')
        self.shop.details(self.item)
        with patch.object(Dialog, 'exec', return_value=True):
            self.finish()
        with self.assertRaises(records.RecordError) as error:
            self.finish()
        self.manager._start_job.call_args.kwargs['on_error'](str(error.exception))
        self.assertIn('备份', self.shop.info.text())
        self.assertFalse(self.shop.running)
        self.assertFalse(self.store.names())

    def test_share_cancel_write_error_and_success(self):
        from ok.ui.qt.kit import Dialog
        from PySide6.QtGui import QDesktopServices
        from PySide6.QtWidgets import QFileDialog
        from src import axis_share
        page = self.tab.page()
        self.assertFalse(page.share_button.isEnabled())
        page.create(axis.Axis())
        self.assertFalse(page.share_button.isEnabled())
        page.create(AXIS)
        self.assertTrue(page.share_button.isEnabled())
        out = self.root / '投稿.json'
        with (patch.object(Dialog, 'exec', return_value=False) as confirm,
              patch.object(QFileDialog, 'getSaveFileName', return_value=('', '')) as choose,
              patch.object(QDesktopServices, 'openUrl') as browser, patch('ok.ui.qt.kit.show_toast') as tip,
              patch.object(axis_share, 'Client', return_value=self.client)):
            page.share_button.click()
            choose.assert_not_called()
            confirm.return_value = True
            page.share_button.click()
            choose.return_value = str(out), ''
            with patch.object(records, 'write', side_effect=OSError):
                page.share_button.click()
            browser.assert_not_called()
            self.assertFalse(out.exists())
            page.share_button.click()
            self.assertEqual(out.read_bytes(), CONTENT)
            self.assertEqual(browser.call_args.args[0].toString(), self.client.origin+'/?share=1')
            self.assertIn(out.name, tip.call_args.args[1])
            self.assertEqual(self.store.using(), '测试队')

    def test_pasted_opening_is_ready_to_share_and_preview(self):
        from PySide6.QtWidgets import QApplication, QLabel
        from src.look import axis_preview
        page = self.tab.page()
        found = replace(AXIS, loop=())
        with patch.object(QApplication, 'clipboard') as clip, patch('ok.ui.qt.kit.show_toast'):
            clip.return_value.text.return_value = axis.dump(found)
            page.in_button.click()
            page.out_button.click()
            clip.return_value.setText.assert_called_once_with(axis.dump(found))
        self.assertEqual(self.store.load(page.axis.name), found)
        self.assertTrue(page.share_button.isEnabled())
        self.assertIn('启动后重复，留空时「程序打」接着普攻', [w.text() for w in page.findChildren(QLabel)])
        preview = axis_preview.build(found, page.scroll, found.name)
        self.addCleanup(preview.deleteLater)
        self.assertIn('没有循环，只打启动', [w.text() for w in preview.findChildren(QLabel)])
        self.assertEqual(len(preview.cells), len(found.opening))

    def test_clipboard_copy_does_not_inherit_workshop_identity(self):
        from PySide6.QtWidgets import QApplication
        name, _ = self.install()
        page = self.tab.page()
        clip = Mock()
        with patch.object(QApplication, 'clipboard', return_value=clip), patch('ok.ui.qt.kit.show_toast'):
            page.out_button.click()
            clip.setText.assert_called_once_with(axis.dump(AXIS))
            clip.text.return_value = axis.dump(AXIS)
            page.in_button.click()
        self.assertEqual(page.axis.name, '测试队 2')
        self.assertEqual(self.install()[0], name)
        self.assertEqual(axis_local.identity(self.store.folder / '测试队 2.axis'), '')
