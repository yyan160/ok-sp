"""工坊在两种界面中的入口、卡片和详情。只用合成目录，不打开浏览器。"""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import look, workshop, workshop_page
from src.workshop_cloud import parse
from tests.test_look import QT
from tests.test_workshop_axis import payload
from tests.test_workshop_cloud import record


def works(n):
    return tuple(parse(record(slug=f'w{i}', id=i+1, title=f'工具{i}', revision=i+1, likes=i,
                              tags=['精力' if i % 2 else '精力计算', '新手'])) for i in range(n))


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class GalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ok import og
        from ok.ui.qt.shell.lazy_page import LazyPage
        from src.look import motion
        self.manager, self.client = Mock(_busy=False), Mock()
        self.client.can_update.return_value = False
        self.client.supports_preview.return_value = True
        self.window = SimpleNamespace(plugin_tab=self.manager, switch_to=Mock(), app=SimpleNamespace(start_controller=None))
        self.enterContext(patch.object(og, 'executor', SimpleNamespace(onetime_tasks=[]), create=True))
        self.scan = self.enterContext(patch('ok.core.script_packager.scan_import_folders', return_value=[]))
        self.pending = self.enterContext(patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}))
        self.clock = motion.clock
        self.enterContext(patch.object(self.clock, 'manual', True))
        self.enterContext(patch.object(motion, 'animations', return_value=True))
        self.enterContext(patch.object(look, '_log'))
        self.assertTrue(look.install())
        self.addCleanup(lambda: look._undo and look.uninstall())
        self.addCleanup(self.clock.settle)
        self.lazy = LazyPage(lambda: workshop_page.build_page(self.window, client=self.client))
        self.lazy.setObjectName('ok_sp_workshop')
        self.addCleanup(self.lazy.deleteLater)
        self.addCleanup(self.lazy.hide)
        self.page = self.lazy.page()
        self.gallery = self.page.gallery
        self.lazy.resize(1000, 700)
        self.lazy.show()
        self.settle()

    def settle(self):
        self.app.processEvents()
        self.clock.settle()
        self.app.processEvents()

    def press(self, widget, key):
        """随包的 PySide6 没有 QtTest，自己发按下和松开。"""
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            self.app.sendEvent(widget, QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier))

    def click(self, widget, x, y):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        at, left = QPointF(x, y), Qt.MouseButton.LeftButton
        for kind, down in ((QEvent.Type.MouseButtonPress, left), (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
            self.app.sendEvent(widget, QMouseEvent(kind, at, widget.mapToGlobal(at), left, down, Qt.KeyboardModifier.NoModifier))

    def key(self, key):
        self.press(self.app.focusWidget(), key)
        self.settle()

    def mine(self, items):
        self.page.user = '小白'
        self.page.view._pick(1)
        self.manager._start_job.call_args.args[1]((items, '小白'))
        self.settle()

    def test_description_headings_lists_and_notes(self):
        from PySide6.QtGui import QTextDocument
        from PySide6.QtWidgets import QLabel
        text = ('点一下「一键分析」，取回国服《白银之城》最近半年的「破幕记录」，列出每个五星花了多少抽、离保底还差多少抽。'
                '　【怎么用】1. 在这台电脑上打开游戏登录一次，看到自己的角色就可以关掉。 2. 装好后重启助手，'
                '点左边「更多」里的「抽卡分析」（原版界面直接列在左边），再点「一键分析」。'
                '记录多时要等一两分钟，想停就点「取消」。 3. 以后再点一次就接着往后记。'
                '【读什么、发给谁、存在哪】· 读取：游戏和启动器存在这台电脑上的登录信息，只读不改。不读游戏内存。'
                ' · 依赖：助手自带的就够。　不想让工具读登录信息的，用自带的「抽卡总结」就行，它只看游戏画面。')
        notes = '首个版本。 · 一键取回最近半年的破幕记录，五个卡池都有 · 适配 v0.0.38 的新界面，关掉新界面时换成原版的样子'
        item = replace(works(1)[0], description=text, notes=notes)
        self.page.details(item)
        self.settle()
        labels = self.gallery.sheet.findChildren(QLabel)
        doc = QTextDocument()
        for original, entries, headings in [(text, 5, ['怎么用', '读什么、发给谁、存在哪']), (notes, 2, [])]:
            html = workshop_page.format_description(original)
            label, = [w for w in labels if w.text() == html]
            self.assertLessEqual(label.width(), 560)
            doc.setHtml(html)
            blocks = [doc.findBlockByNumber(i) for i in range(doc.blockCount())]
            strong = [b.text() for b in blocks if b.begin().fragment().charFormat().fontWeight() >= 600]
            self.assertEqual(strong, headings)
            indented = [b for b in blocks if b.blockFormat().textIndent() < 0]
            self.assertEqual(len(indented), entries)
            for b in indented:
                self.assertEqual(b.blockFormat().leftMargin(), -b.blockFormat().textIndent())
            self.assertGreaterEqual(blocks[0].blockFormat().lineHeight(), 150)
            self.assertEqual(len(blocks), len(headings)+entries+(2 if headings else 1))
        self.assertEqual((item.description, item.notes), (text, notes))

    def test_description_keeps_breaks_dates_versions_and_literal_text(self):
        from PySide6.QtGui import QTextDocument
        doc = QTextDocument()
        for text in ['', '就一句。', '没有标题　第二段', '第一行\r\n\r\n第三行\n第四行\n',
                     '红蔷薇·双人 v1.0.0，3.14 倍，2026.12.26 及 2026-12-28。', '<b>原文</b> &amp;']:
            doc.setHtml(workshop_page.format_description(text))
            self.assertEqual([line.strip() for line in doc.toPlainText().split('\n')],
                             text.replace('　', '\n').replace('\r\n', '\n').split('\n'))
        doc.setHtml(workshop_page.format_description('步骤：1. 选择红蔷薇·双人 2. 确认· 适配 v1.0.0· 提速 1.5 倍'))
        self.assertEqual([line.split()[0] for line in doc.toPlainText().splitlines()], ['步骤：', '1.', '2.', '·', '·'])

    def test_card_summary_ends_with_first_sentence(self):
        p = self.page
        for text, expected in [('好用。后面还有。', '好用。'), ('红蔷薇·双人 v1.0.0！ 2. 更多', '红蔷薇·双人 v1.0.0！'),
                               ('打开助手　【用法】点这里', '打开助手'), ('第一行\n第二行', '第一行'),
                               ('可用吗？可以。', '可用吗？'), ('就一句', '就一句'), ('', '')]:
            p.populate((replace(works(1)[0], description=text),), '目录')
            card = p.rows[0][1]
            self.assertEqual(card.summary, expected)
            self.assertIn(text, card.accessibleDescription())

    def test_long_tag_leaves_room_for_author_and_filters_by_full_name(self):
        tag = '新手第一周的历练目标与精力安排'
        self.page.populate((replace(works(1)[0], tags=(tag,)),), '目录')
        self.settle()
        card = self.page.rows[0][1]
        self.assertLessEqual(card.tag.width(), card.width()//3)
        self.assertIn(tag, card.tag.accessibleName())
        card.tag.click()
        self.assertEqual(self.gallery.tag, tag)
        self.assertEqual(len(self.page.rows), 1)

    def test_original_dialog_formats_description_and_keeps_author_line(self):
        from PySide6.QtGui import QTextDocument
        from ok.ui.qt.kit import Dialog
        look.uninstall()
        item = replace(works(1)[0], description='简介【怎么用】1. 先登录 2. 打开助手', notes='新增　第二段')
        doc = QTextDocument()

        def inspect(dialog):
            dialog.open()
            self.settle()
            doc.setHtml(dialog.message_label.text())
            self.assertLessEqual(dialog.message_label.width(), dialog.message_label.parentWidget().width())
            dialog.reject()

        with patch.object(Dialog, 'exec', inspect):
            self.page.details(item)
        lines = doc.toPlainText().splitlines()
        code = lines.index(item.sha256[:32])
        self.assertEqual(lines[code+1], item.sha256[32:])
        self.assertIn('已发布', lines[0])
        self.assertIn('怎么用', lines)
        self.assertIn('第二段', lines)

    def test_page_size_columns_and_reuse(self):
        p = self.page
        self.mine(())
        self.assertEqual(p.rows, [])
        self.assertIn('还没有投稿', self.gallery.heading.text())
        for width, columns in [(780, 2), (1000, 3), (1440, 4)]:
            self.lazy.resize(width, 700)
            for n in (1, 7, 60):
                p.populate(works(n), '目录')
                self.settle()
                self.assertEqual(p.content.columns, columns)
                showing = [card for card in p.content.cards if card.isVisible()]
                self.assertEqual(len(showing), min(n, 12))
                self.assertEqual(len({card.x() for card in showing}), min(n, columns))
                self.assertTrue(all(a.geometry().intersected(b.geometry()).isEmpty()
                                    for a in showing for b in showing if a != b))
        first = p.rows[0][1]
        p.next.click()
        self.assertEqual((p.offset, first.item.name), (12, '工具12'))
        self.assertEqual(self.gallery.position.text(), '第 2 页')
        for _ in range(3):
            p.next.click()
        self.assertEqual((p.offset, len(p.rows)), (48, 12))
        self.assertTrue(p.next.isHidden())
        p.prev.click()
        self.assertEqual(p.offset, 36)
        p.sort._choose(2)
        self.assertEqual((p.offset, first.item.name), (0, '工具59'))
        p.search.setText('工具32')
        self.assertIs(p.rows[0][1], first)
        self.assertEqual(first.item.name, '工具32')
        p.search.setText('不存在')
        self.assertIn('没有匹配', self.gallery.heading.text())
        self.assertEqual(len(p.content.cards), 12)

    def test_exact_tag_and_type_combine_with_search(self):
        from PySide6.QtWidgets import QLineEdit
        from src.look.workshop import Chip
        p, g = self.page, self.gallery
        p.populate(works(5), '目录')
        self.assertEqual(p.findChildren(QLineEdit), [p.search])
        p.search.setText('@helper 精力')
        self.assertEqual(len(p.rows), 5)
        p.rows[1][1].tag.click()
        self.assertEqual([item.id for item, _ in p.rows], ['w1', 'w3'])
        self.assertEqual(g.tag, '精力')
        self.assertTrue(g.clear.isVisible())
        p.category.chips[2].click()
        self.assertEqual(p.rows, [])
        p.category.chips[0].click()
        g.clear.click()
        self.assertEqual((len(p.rows), p.search.text()), (5, '@helper 精力'))
        self.assertTrue(g.clear.isHidden())
        p.rows[0][1].open()
        next(chip for chip in g.sheet.findChildren(Chip) if chip.text() == '#新手').click()
        self.assertIsNone(g.sheet)
        self.assertEqual(g.tag, '新手')
        self.assertEqual(len(p.rows), 5)

    def test_late_cover_follows_the_work_not_the_reused_card(self):
        from PySide6.QtCore import QBuffer, QIODevice, Qt
        from PySide6.QtGui import QImage
        p = self.page
        buf = QBuffer()
        buf.open(QIODevice.WriteOnly)
        image = QImage(80, 40, QImage.Format_RGB32)
        image.fill(Qt.red)
        self.assertTrue(image.save(buf, 'PNG'))
        self.client.cover.return_value = bytes(buf.data())
        a, b = works(2)
        a = replace(a, cover=True)
        p.populate((a, b), '目录')
        card = p.rows[0][1]
        p.search.setText('工具1')
        self.assertTrue(p.pool.waitForDone(2000))
        self.settle()
        self.client.cover.assert_called_once_with(a)
        self.assertIn(a.revision, p.images)
        self.assertIs(p.rows[0][1], card)

        def sample(widget):
            image = widget.grab().toImage()
            return image.pixelColor(image.width()//2, round(80*image.devicePixelRatio()))

        self.assertNotEqual(sample(card), Qt.red)
        p.search.clear()
        card.open()
        self.settle()
        self.assertEqual(sample(card), Qt.red)
        self.assertEqual(sample(self.gallery.sheet.banner), Qt.red)

    def test_more_menu_and_update_confirmation(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QLabel
        from src.look.controls import Menu
        p, g = self.page, self.gallery
        self.scan.return_value = [dict(file_name='w0', version='0.1')]
        self.client.can_update.return_value = True
        p.populate(works(1), '目录')
        g.more.click()
        self.settle()
        menu = self.app.focusWidget()
        self.assertIsInstance(menu, Menu)
        self.assertEqual([s for s, _ in menu.items], ['导入 ZIP', '管理已安装 (1)', '工坊网站'])
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Down)
        self.key(Qt.Key_Return)
        self.window.switch_to.assert_called_once_with(self.manager)
        self.manager._confirm_import.return_value = False
        p.rows[0][1].open()
        self.settle()
        self.assertEqual(g.sheet.action.accessibleName(), '更新')
        self.assertEqual(g.sheet.action.kind, p.share.kind)
        self.assertIn('插件可运行代码，请核对来源。', [w.text() for w in g.sheet.findChildren(QLabel)])
        self.manager._confirm_import.assert_not_called()
        g.sheet.action.click()
        self.manager._confirm_import.assert_called_once()
        self.manager._start_job.assert_not_called()
        self.assertTrue(g.sheet.action.isEnabled())
        self.manager._confirm_import.return_value = True
        g.sheet.action.click()
        self.assertEqual(g.sheet.action.accessibleName(), '更新中')
        self.assertFalse(g.sheet.action.isEnabled())
        self.manager._start_job.call_args.kwargs['on_error']('失败')
        self.assertIn('安装前检查失败', g.sheet.note.text())
        self.assertTrue(g.sheet.action.isEnabled())
        self.pending.return_value = {'w0': {'phase': 'pending'}}
        p.rebuild()
        self.assertEqual(g.sheet.action.accessibleName(), '待重启')
        self.assertEqual(g.sheet.action.symbol, 'tick')

    def test_keyboard_sheet_keeps_scroll_and_focus(self):
        from PySide6.QtCore import Qt
        p, g = self.page, self.gallery
        p.populate(works(12), '目录')
        self.settle()
        p.search.setFocus(Qt.TabFocusReason)
        self.key(Qt.Key_Tab)
        self.assertIs(self.app.focusWidget(), p.category.chips[0])
        target = p.rows[6][1]
        for _ in range(40):
            if target.hasFocus():
                break
            self.assertTrue(self.app.focusWidget().accessibleName())
            self.key(Qt.Key_Tab)
        self.assertTrue(target.hasFocus())
        bar = p.scroll.verticalScrollBar()
        at = bar.value()
        self.assertGreater(at, 0)
        self.key(Qt.Key_Return)
        self.assertTrue(g.sheet.back.hasFocus())
        self.key(Qt.Key_Tab)
        self.assertEqual(self.app.focusWidget().accessibleName(), '复制分享码')
        self.key(Qt.Key_Escape)
        self.assertIsNone(g.sheet)
        self.assertEqual(bar.value(), at)
        self.assertTrue(target.hasFocus())
        self.key(Qt.Key_Space)
        self.key(Qt.Key_Space)
        self.assertIsNone(g.sheet)
        self.manager._confirm_import.assert_not_called()

    def test_actions_on_a_reused_card_and_a_data_work(self):
        p = self.page
        plugin, axis, waiting = works(3)
        axis = replace(axis, kind='axis')
        self.pending.return_value = {'w1': {'phase': 'pending'}}
        p.populate((plugin, axis, replace(waiting, status='pending')), '目录')
        first = p.rows[0][1]
        self.assertEqual([c.action.text() for _, c in p.rows[:3]], ['安装', '预览', '待审核'])
        self.assertFalse(p.rows[2][1].action.isEnabled())
        p.search.setText('工具1')
        first.action.click()
        self.manager._confirm_import.assert_not_called()
        self.client.data.return_value = payload()
        operation = self.manager._start_job.call_args.args[0]
        operation()
        self.client.data.assert_called_once_with(axis)
        self.client.preview.assert_not_called()
        self.gallery.sheet.dismiss()
        p.working(False, '')
        p.search.clear()
        self.manager._confirm_import.return_value = False
        first.action.click()
        self.manager._confirm_import.assert_called_once()
        self.assertEqual(self.manager._start_job.call_count, 1)
        self.manager._confirm_import.return_value = True
        first.action.click()
        self.assertEqual(first.action.text(), '安装中')
        self.assertFalse(first.action.isEnabled())
        self.manager._start_job.call_args.kwargs['on_error']('失败')
        self.assertEqual(first.action.text(), '安装')
        self.pending.return_value = {'w0': {'phase': 'pending'}}
        p.rebuild()
        self.assertEqual(first.action.text(), '待重启')
        first.action.click()
        self.window.switch_to.assert_called_once_with(self.manager)
        self.pending.return_value = {'w0': {'phase': 'failed'}}
        p.rebuild()
        self.assertEqual(first.action.text(), '待处理')

    def test_loading_and_offline_retry(self):
        p, g = self.page, self.gallery
        p.fetch()
        self.assertTrue(p.content.loading)
        self.assertFalse(any(c.isVisible() for c in p.content.cards))
        self.manager._start_job.call_args.kwargs['on_error']('离线')
        self.assertTrue(g.retry.isVisible())
        self.assertFalse(p.content.loading)
        self.assertEqual(tuple(item for item, card in p.rows if card.isVisible()), workshop.EXAMPLES)
        g.retry.click()
        self.manager._start_job.call_args.args[1]((works(7), '小白'))
        self.assertTrue(g.retry.isHidden())
        self.assertEqual(p.account.accessibleName(), '@小白')
        self.assertEqual(len(p.rows), 9)

    def test_personal_tabs_wait_for_login_then_fetch_the_selected_one(self):
        from PySide6.QtGui import QDesktopServices
        p, g = self.page, self.gallery
        self.client.pairing.return_value = ('测试', 'AB1035D2', 'https://example.org/')
        with patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            for i in (1, 2, 3):
                p.view._pick(i)
                self.assertTrue(g.login.isVisible())
                self.assertIn(p.view.options[i][2:], g.hint.text())
            opened.assert_not_called()
            self.manager._start_job.assert_not_called()
            g.login.click()
            opened.assert_called_once()
        self.assertTrue(g.code.isVisible())
        self.assertEqual(g.code.text(), 'AB1035D2')
        self.assertTrue(g.timer.isActive())
        p.deadline -= 60
        g.tick()
        self.assertNotIn('5:00', g.hint.text())
        p.check_pair()
        self.manager._start_job.call_args.args[1](True)
        self.manager._start_job.call_args.args[0]()
        self.client.listing.assert_called_once_with('follow')
        self.assertFalse(g.timer.isActive())
        self.assertTrue(g.code.isHidden())

    def test_expired_session_and_pair_timeout(self):
        from PySide6.QtGui import QDesktopServices
        p, g = self.page, self.gallery
        self.mine(works(2))
        p.fetch()
        self.manager._start_job.call_args.args[1](((), ''))
        self.assertTrue(g.login.isVisible())
        self.assertIn('我的投稿', p.view.accessibleName())
        self.client.pairing.return_value = ('测试', '01234567', 'https://example.org/')
        with patch.object(QDesktopServices, 'openUrl', return_value=True):
            g.login.click()
        p.deadline = 0
        p.check_pair()
        self.assertFalse(g.timer.isActive())
        self.assertTrue(g.login.isVisible())
        self.assertTrue(p.account.isEnabled())
        self.assertIn('登录已超时', p.info.text())

    def test_share_code_rating_and_outside_click(self):
        from PySide6.QtCore import Qt
        p, g = self.page, self.gallery
        item = works(1)[0]
        self.client.by_code.return_value = item
        p.search.setText(item.code)
        self.press(p.search, Qt.Key_Return)
        operation, show = self.manager._start_job.call_args.args
        show(operation())
        self.settle()
        self.assertTrue(g.sheet.isVisible())
        self.click(g.sheet, 4, 4)
        self.settle()
        self.assertIsNone(g.sheet)
        p.user = '小白'
        p.details(item)
        self.settle()
        self.click(g.sheet.stars, 105, 17)
        self.manager._start_job.call_args.args[0]()
        self.client.vote.assert_called_once_with(item, 'stars', 4)

    def test_first_frame_only_needs_bundled_cards_then_reuses_a_full_page(self):
        page = workshop_page.build_page(self.window, online=True, client=self.client)
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.hide)
        self.assertEqual(len(page.content.cards), len(page.rows))
        self.assertLess(len(page.rows), 12)
        self.manager._start_job.assert_not_called()
        page.show()
        self.app.processEvents()
        self.assertIn(page.gallery.warm, self.clock.jobs)
        self.assertTrue(page.content.loading)
        self.assertEqual(page.content.count, 12)
        self.settle()
        cards = list(page.content.cards)
        self.manager._start_job.call_args.args[1]((works(13), ''))
        self.assertEqual([card for _, card in page.rows], cards)
        self.assertEqual(len(cards), 12)
        self.assertIsNotNone(page.share.kept)

    def transparent_image(self, widget):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QPixmap
        from PySide6.QtWidgets import QWidget
        pix = QPixmap(widget.size()*widget.devicePixelRatioF())
        pix.setDevicePixelRatio(widget.devicePixelRatioF())
        pix.fill(Qt.transparent)
        widget.render(pix, renderFlags=QWidget.DrawChildren)
        return pix.toImage()

    def assert_fade(self, fade):
        from PySide6.QtCore import Qt
        self.assertTrue(fade.isVisible())
        self.assertTrue(fade.testAttribute(Qt.WA_TransparentForMouseEvents))
        image = self.transparent_image(fade)
        self.assertLess(image.pixelColor(100, 0).alpha(), 16)
        self.assertGreater(image.pixelColor(100, image.height()-1).alpha(), 235)

    def test_fade_is_transparent_at_top_and_gone_at_end(self):
        p = self.page
        p.populate(works(12), '目录')
        self.settle()
        fade = self.gallery.fade
        self.assert_fade(fade)
        bar = p.scroll.verticalScrollBar()
        bar.setValue(bar.maximum())
        self.assertTrue(fade.isHidden())
        bar.setValue(0)
        self.assertTrue(fade.isVisible())

    def test_enter_refreshes_catalog_and_clear_search_keeps_tag(self):
        from PySide6.QtCore import Qt
        p = self.page
        p.populate(works(4), '目录')
        self.gallery.filter_tag('新手')
        self.assertFalse(hasattr(self.gallery, 'find'))
        self.assertGreater(p.search.textMargins().left(), 16)
        p.search.setText('工具3')
        self.assertEqual(len(p.rows), 1)
        self.manager._start_job.assert_not_called()
        self.press(p.search, Qt.Key_Return)
        operation, done = self.manager._start_job.call_args.args
        operation()
        self.client.listing.assert_called_once_with('all')
        done((works(6), ''))
        self.assertEqual([i.name for i, _ in p.rows], ['工具3'])
        clear, = p.search.actions()
        self.assertTrue(clear.isVisible())
        clear.trigger()
        self.assertEqual((p.search.text(), self.gallery.tag, len(p.rows)), ('', '新手', 6))
        self.assertFalse(clear.isVisible())

    def test_sheet_shade_follows_rounded_page_through_resize_and_dismiss(self):
        from src.look import glass
        self.page.details(works(1)[0])
        sheet = self.gallery.sheet

        def check():
            self.assertEqual(sheet.geometry(), self.page.rect())
            image = self.transparent_image(sheet)
            d = image.devicePixelRatio()
            r = glass.KIND['panel'][0]
            for x in (0, image.width()-1):
                for y in (0, image.height()-1):
                    dx, dy = -1 if x else 1, -1 if y else 1
                    self.assertEqual(image.pixelColor(x+dx*round(5*d), y+dy*round(5*d)).alpha(), 0)
                    for a, b in [(0, r), (r, 0), (10, 10)]:
                        self.assertGreater(image.pixelColor(x+dx*round(a*d), y+dy*round(b*d)).alpha(), 100)

        self.clock.step(.11)
        self.lazy.resize(860, 612)
        check()
        self.settle()
        check()
        sheet.dismiss()
        self.clock.step(.08)
        self.lazy.resize(1120, 740)
        check()
        self.settle()
        self.assertTrue(sheet.isHidden())

    def test_a_closed_sheet_is_not_written_to(self):
        import sys
        from PySide6.QtCore import QEvent
        for fast in (False, True):
            with self.subTest(fast=fast), patch.object(sys, 'excepthook') as failed:
                self.page.details(works(1)[0])
                self.settle()
                sheet, note = self.gallery.sheet, self.gallery.sheet.note
                self.page.info.setText('正在校验')
                self.assertEqual(note.text(), '正在校验')
                sheet.dismiss()
                if fast:
                    sheet.dismiss()     # 连按两次返回
                self.settle()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)
                self.page.info.setText('目录已更新')
                failed.assert_not_called()

    def test_sheet_fades_until_end_and_keeps_rating_visible_during_login(self):
        from PySide6.QtGui import QDesktopServices
        self.lazy.resize(860, 612)
        self.page.details(replace(works(1)[0], notes='增加精力恢复提醒。'))
        self.settle()
        sheet = self.gallery.sheet
        bar = sheet.scroll.verticalScrollBar()
        view = sheet.scroll.viewport()
        sheet.stars.click()
        self.settle()
        self.assertGreater(bar.maximum(), 0)
        self.assertTrue(view.rect().contains(sheet.stars.mapTo(view, sheet.stars.rect().center())))
        self.client.pairing.return_value = ('测试', 'A1B03F82', 'https://example.org/')
        with patch.object(QDesktopServices, 'openUrl', return_value=True):
            sheet.login.click()
        self.settle()
        self.assertTrue(view.rect().contains(sheet.stars.mapTo(view, sheet.stars.rect().center())))
        bar.setValue(bar.maximum())
        self.assertTrue(sheet.fade.isHidden())
        bar.setValue(0)
        self.assert_fade(sheet.fade)
        self.assertEqual(sheet.fade.geometry().bottom(), sheet.scroll.viewport().height()-1)
        self.gallery.tick()
        self.assertEqual(bar.value(), 0)

    def test_pairing_code_and_timeout_in_sheet_and_page(self):
        from PySide6.QtGui import QDesktopServices
        self.page.details(works(1)[0])
        self.settle()
        sheet = self.gallery.sheet
        sheet.buttons['saved'].click()
        self.client.pairing.return_value = ('测试', 'A1B03F82', 'https://example.org/')
        with patch.object(QDesktopServices, 'openUrl', return_value=True):
            sheet.login.click()
        self.settle()
        self.assertTrue(sheet.login.isHidden())
        self.assertEqual(sheet.note.text(), self.gallery.hint.text())
        for code, hint in [(sheet.code, sheet.note), (self.gallery.code, self.gallery.hint)]:
            self.assertTrue(code.isVisible())
            self.assertEqual(code.text(), 'A1B03F82')
            self.assertTrue(code.font().bold())
            self.assertGreaterEqual(code.font().pixelSize(), 2*hint.font().pixelSize())
            self.assertEqual(len({code.fontMetrics().horizontalAdvance(c) for c in code.text()}), 1)
        self.page.deadline = 0
        self.page.check_pair()
        self.settle()
        self.assertTrue(sheet.code.isHidden())
        self.assertTrue(sheet.login.isVisible())
        self.assertIn('超时', sheet.note.text())

    def test_cover_and_rating_move_together_above_actions(self):
        from PySide6.QtWidgets import QLabel
        item = replace(works(1)[0], name='抽卡分析：一键取回最近半年的破幕记录', author='作者', downloads=21)
        self.page.details(item)
        sheet = self.gallery.sheet
        title = next(w for w in sheet.findChildren(QLabel) if w.text() == item.name)
        image = sheet.banner
        for width in (1400, 780, 1000):
            self.lazy.resize(width, 700)
            self.settle()
            self.assertEqual(image.width()*3, image.height()*5)
            if width == 780:
                self.assertLessEqual(image.width(), 320)
                self.assertLess(image.geometry().bottom(), title.y())
            else:
                self.assertEqual(image.width(), 240)
                for w in (title, sheet.stars, sheet.average, sheet.downloads):
                    self.assertGreater(w.x(), image.geometry().right())
            for button in sheet.buttons.values():
                self.assertGreater(button.y(), max(image.geometry().bottom(), sheet.downloads.geometry().bottom()))

    def test_large_card_keeps_cover_at_most_twice_the_source_pixels(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QPixmap
        item = works(1)[0]
        picture = QPixmap(320, 192)
        picture.fill(Qt.red)
        self.page.images[item.revision] = picture
        self.lazy.resize(900, 700)
        self.page.populate((item,), '目录')
        self.settle()
        card = self.page.rows[0][1]
        self.assertGreater(card.width(), 360)
        shot = card.grab().toImage()
        d = shot.devicePixelRatio()
        self.assertEqual(shot.pixelColor(shot.width()//2, round(195*d)), Qt.red)
        self.assertNotEqual(shot.pixelColor(shot.width()//2+round(165*d), round(100*d)), Qt.red)

    def test_entire_cover_visible_on_card_and_in_details(self):
        from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
        from PySide6.QtGui import QImage, QPainter
        p = self.page
        for work, (w, h) in zip(works(3), [(320, 192), (120, 840), (1200, 120)]):
            item = replace(work, cover=True)
            image = QImage(w, h, QImage.Format_RGB32)
            image.fill(Qt.red)
            with QPainter(image) as painter:
                painter.fillRect(w//4, 0, w//2, h, Qt.cyan)
                painter.fillRect(w//4, h//4, w//2, h//2, Qt.blue)
            buf = QBuffer()
            buf.open(QIODevice.WriteOnly)
            self.assertTrue(image.save(buf, 'PNG'))
            self.client.cover.return_value = bytes(buf.data())
            p.details(item)
            self.assertTrue(p.pool.waitForDone(2000))
            self.settle()
            self.client.cover.assert_called_with(item)
            self.gallery.sheet.dismiss()
            p.populate((item,), '目录')
            card = p.rows[0][1]
            self.settle()
            card.open()
            self.settle()
            banner = self.gallery.sheet.banner
            width = min(card.width()-18, 320)
            area = QRectF((card.width()-width)/2, 9, width, width*3/5)
            self.assertFalse(area.intersects(QRectF(card.tag.geometry())))
            for widget, rect in [(card, area), (banner, QRectF(banner.rect()))]:
                shot = widget.grab().toImage()
                scale = min(rect.width()/w, rect.height()/h)
                x, y = rect.center().x(), rect.center().y()

                def at(dx, dy):
                    d = shot.devicePixelRatio()
                    return shot.pixelColor(int((x+w*scale*dx)*d), int((y+h*scale*dy)*d))

                self.assertEqual(at(0, 0), Qt.blue)
                for edge in (-.45, .45):
                    self.assertEqual(at(edge, 0), Qt.red)
                    self.assertEqual(at(0, edge), Qt.cyan)
                if w > 5*h/3:
                    self.assertNotEqual(at(0, .65), Qt.cyan)
                if w < 5*h/3:
                    self.assertNotEqual(at(.65, 0), Qt.red)
                corner = (rect.topLeft()*shot.devicePixelRatio()).toPoint()
                self.assertNotEqual(shot.pixelColor(corner), Qt.red)
            self.gallery.sheet.dismiss()
            self.settle()

    def test_mouse_keyboard_rating_and_retract(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        p = self.page
        item = replace(works(1)[0], stars=3, ratings=12, rating=4.3)
        p.user = '小白'
        p.details(item)
        self.settle()
        sheet = self.gallery.sheet
        stars = sheet.stars
        self.assertEqual((sheet.average.text(), sheet.count.text()), ('4.3', '12 人评分'))
        at = QPointF(135, 17)
        self.app.sendEvent(stars, QMouseEvent(QEvent.MouseMove, at, stars.mapToGlobal(at),
                                             Qt.NoButton, Qt.NoButton, Qt.NoModifier))
        self.assertEqual(stars.value, 5)
        self.app.sendEvent(stars, QEvent(QEvent.Leave))
        self.assertEqual(stars.value, 3)
        stars.setFocus(Qt.TabFocusReason)
        self.key(Qt.Key_Right)
        self.assertEqual(stars.value, 4)
        self.key(Qt.Key_Left)
        self.manager._start_job.assert_not_called()
        self.key(Qt.Key_Return)
        self.assertFalse(stars.isEnabled())
        operation, done = self.manager._start_job.call_args.args
        operation()
        self.client.vote.assert_called_once_with(item, 'stars', 0)
        done(None)
        updated = replace(item, stars=0, ratings=11, rating=4.4)
        self.manager._start_job.call_args.args[1](((updated,), '小白'))
        self.settle()
        self.assertIs(sheet, self.gallery.sheet)
        self.assertEqual((stars.value, sheet.average.text(), sheet.count.text()), (0, '4.4', '11 人评分'))
        self.click(stars, 45, 17)
        self.manager._start_job.call_args.args[0]()
        self.client.vote.assert_called_with(updated, 'stars', 2)

    def test_logged_out_rating_keeps_selection_and_page_without_sending(self):
        from PySide6.QtGui import QDesktopServices
        p = self.page
        items = works(30)
        p.populate(items, '目录')
        p.search.setText('工具')
        p.next.click()
        self.settle()
        p.scroll.verticalScrollBar().setValue(100)
        item, card = p.rows[4]
        card.open()
        self.settle()
        sheet = self.gallery.sheet
        with patch.object(QDesktopServices, 'openUrl', return_value=True) as opened:
            sheet.buttons['saved'].click()
            self.assertIn('收藏', sheet.login.accessibleName())
            self.click(sheet.stars, 105, 17)
            self.assertTrue(sheet.login.hasFocus())
            self.assertIn('4 星', sheet.login.accessibleName())
            opened.assert_not_called()
            self.manager._start_job.assert_not_called()
            self.client.pairing.return_value = ('测试', 'AB1035D2', 'https://example.org/')
            sheet.login.click()
            opened.assert_called_once()
        self.assertEqual(sheet.code.text(), 'AB1035D2')
        p.check_pair()
        self.manager._start_job.call_args.args[1](True)
        self.manager._start_job.call_args.args[1]((items, '小白'))
        self.settle()
        self.assertIs(sheet, self.gallery.sheet)
        self.assertTrue(sheet.code.isHidden())
        self.assertTrue(sheet.login.isHidden())
        self.assertTrue(sheet.stars.hasFocus())
        self.assertEqual((sheet.stars.value, sheet.item), (4, item))
        self.client.vote.assert_not_called()
        self.assertEqual(self.manager._start_job.call_count, 2)
        sheet.dismiss()
        self.settle()
        self.assertEqual((p.offset, p.search.text(), p.scroll.verticalScrollBar().value()), (12, '工具', 100))

    def test_vote_controls_wait_for_success_and_follow_the_server(self):
        from src.look.controls import SWITCH
        p = self.page
        p.user = '小白'
        item = replace(works(1)[0], likes=31, downloads=78, saved=True)
        p.details(item)
        self.settle()
        sheet = self.gallery.sheet
        self.assertEqual(sheet.downloads.text(), '78 次下载')
        self.assertIn('31', sheet.buttons['liked'].text())
        for key, value in [('liked', 1), ('saved', 0), ('follow', 1)]:
            button = sheet.buttons[key]
            self.assertEqual(button.on.feel, SWITCH)
            button.click()
            self.assertFalse(button.isEnabled())
            operation, done = self.manager._start_job.call_args.args
            operation()
            self.client.vote.assert_called_with(item, key, value)
            self.assertNotEqual(button.on.to, value)
            done(None)
            self.assertEqual(button.on.to, value)
            item = replace(item, likes=32, **{key: bool(value)})
            self.manager._start_job.call_args.args[1](((item,), '小白'))
            self.settle()
            self.assertEqual(button.on.x, value)
            self.assertEqual(button.accessibleName().startswith('取消'), bool(value))
        self.assertIn('32', sheet.buttons['liked'].text())
        sheet.buttons['liked'].click()
        self.manager._start_job.call_args.kwargs['on_error']('失败')
        self.assertEqual(sheet.buttons['liked'].on.x, 1)
        self.assertIn('操作失败', sheet.note.text())

    def test_short_and_long_details_keep_action_fixed_and_hide_internal_info(self):
        from PySide6.QtWidgets import QLabel
        from src.look import glass
        p = self.page
        short = replace(works(1)[0], minimum='0.0.0', notes='新增统计')
        with patch.object(glass, 'frost', wraps=glass.frost) as frost:
            p.details(short)
            self.settle()
            sheet = self.gallery.sheet
            frost.assert_called_once()
        self.assertEqual(sheet.action.kind, 'go')
        self.assertEqual(sheet.action.accessibleName(), '安装')
        self.assertEqual(sheet.more.accessibleName(), '更多信息')
        self.assertTrue(sheet.extra.isHidden())
        self.assertIn('已发布', sheet.extra.text())
        self.assertIn('最低版本 0.0.0', sheet.extra.text())
        self.assertIn('SHA-256', sheet.extra.text())
        height = sheet.panel.height()
        self.assertLess(height, p.height()-60)
        self.assertEqual(sheet.scroll.verticalScrollBar().maximum(), 0)
        sheet.more.click()
        self.settle()
        self.assertTrue(sheet.extra.isVisible())
        self.assertGreater(sheet.panel.height(), height)
        bar = sheet.scroll.verticalScrollBar()
        self.assertEqual(bar.value(), bar.maximum())
        sheet.more.click()
        self.settle()
        self.assertEqual(sheet.panel.height(), height)
        sheet.dismiss()
        self.settle()
        self.lazy.resize(780, 510)
        p.details(replace(short, minimum='999.0.0', description='长说明。'*350))
        self.settle()
        sheet = self.gallery.sheet
        self.assertFalse(sheet.action.isEnabled())
        self.assertTrue(any('999.0.0' in l.text() for l in sheet.findChildren(QLabel) if l.isVisible()))
        self.assertTrue(sheet.rect().contains(sheet.panel.geometry()))
        at = sheet.action.geometry()
        bar = sheet.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        self.settle()
        self.assertEqual(sheet.action.geometry(), at)
        self.assertGreater(at.top(), sheet.scroll.geometry().bottom())

    def test_unpublished_status_only_appears_under_more(self):
        self.page.details(replace(works(1)[0], status='pending'))
        self.settle()
        sheet = self.gallery.sheet
        self.assertEqual(sheet.action.accessibleName(), '暂不可用')
        self.assertFalse(sheet.action.isEnabled())
        self.assertFalse(sheet.action.toolTip())
        self.assertIn('待审核', sheet.extra.text())
        self.assertTrue(sheet.extra.isHidden())

    def test_closing_details_during_preview_does_not_offer_to_save(self):
        with patch('ok.ui.qt.kit.Dialog') as dialog:
            p = workshop_page.build_page(self.window, client=self.client)
            self.addCleanup(p.deleteLater)
            self.addCleanup(p.hide)
            p.show()
            p.details(replace(works(1)[0], kind='axis'))
            self.settle()
            self.assertTrue(p.running)
            p.gallery.sheet.dismiss()
            self.settle()
            self.manager._start_job.call_args.args[1]('预览')
            self.assertIsNone(p.gallery.sheet)
            dialog.assert_not_called()
            self.client.data.assert_not_called()
            self.assertFalse(p.running)

    def test_preview_saving_requires_separate_click_and_stays_in_sheet(self):
        from PySide6.QtWidgets import QLabel
        p = self.page
        item = replace(works(1)[0], kind='axis')
        self.client.by_code.return_value = item
        save = Mock(return_value=('练习', '编号'))
        saver = ('安装到打轴', save, '前往打轴')
        self.enterContext(patch.dict(workshop_page.SAVERS, {(item.kind, item.schema): saver}))
        self.client.data.return_value = payload()
        p.details(item)
        self.settle()
        sheet = self.gallery.sheet
        self.assertNotIn(workshop_page.WARNING, [w.text() for w in sheet.findChildren(QLabel)])
        self.assertFalse(sheet.action.isEnabled())
        self.assertTrue(p.running)
        operation, done = self.manager._start_job.call_args.args
        done(operation())
        self.settle()
        save.assert_not_called()
        self.client.data.assert_called_once_with(item)
        self.client.data.reset_mock()
        self.assertEqual(len(sheet.preview_content.cells), 9)
        self.assertTrue(sheet.preview_content.isVisible())
        self.assertEqual(sheet.scroll.verticalScrollBar().value(), 0)
        self.assertTrue(sheet.install_notice.isVisible())
        self.assertEqual(sheet.action.accessibleName(), '安装到打轴')
        sheet.action.click()
        self.assertEqual(sheet.action.accessibleName(), '安装中')
        operation, done = self.manager._start_job.call_args.args
        done(operation())
        self.settle()
        self.client.data.assert_called_once_with(item)
        save.assert_called_once_with(self.client.data.return_value, self.client.origin, item)
        self.assertEqual(sheet.action.accessibleName(), '前往打轴')
        self.assertTrue(sheet.install_notice.isHidden())
        self.assertAlmostEqual(sheet.note.geometry().center().y(), sheet.action.geometry().center().y(), delta=1)
        self.assertTrue(sheet.action.isEnabled())
        self.assertIn('已安装', sheet.note.text())
        self.assertIn('练习', sheet.note.text())
        self.manager._confirm_import.assert_not_called()

    def test_open_sheet_and_cards_follow_all_colors_without_motion(self):
        from ok.ui.qt.kit import theme
        from ok.ui.qt.kit.theme import contrast_ratio
        from src.look import glass, style
        from src.look.controls import tone
        p = self.page
        old, mode = glass.state['set'], theme.mode
        self.addCleanup(theme.set_theme, mode)
        self.addCleanup(style.fill)
        self.addCleanup(glass.state.update, set=old)
        with patch.object(self.clock, 'still', True):
            p.populate(works(1), '目录')
            item, card = p.rows[0]
            self.assertEqual(card.rise.x, 1)
            p.details(item)
            sheet = self.gallery.sheet
            self.assertEqual(sheet.grow.x, 1)
            colors = set()
            for _, base, dark in glass.SETS:
                glass.state['set'] = base
                style.fill()
                theme.set_theme('dark' if dark else 'light')
                theme._refresh()
                self.settle()
                colors.add(sheet.banner.grab().toImage().pixelColor(25, 25).name())
                self.assertEqual(tone('text'), theme.color('text'))
                for fg, bg in [('text', 'surface_alt'), ('text_secondary', 'surface'), ('on_go', 'go'),
                               ('on_go', 'go_end'), ('ink', 'pill'), ('ink', 'pill_end')]:
                    self.assertGreaterEqual(contrast_ratio(tone(fg), tone(bg)), 4.5)
            self.assertEqual(len(colors), 4)
            sheet.dismiss()
            self.assertTrue(sheet.isHidden())

    def test_rollback_and_original_layout(self):
        from PySide6.QtWidgets import QLineEdit
        look.uninstall()
        self.settle()
        original = workshop_page.build_page(self.window, client=self.client)
        self.addCleanup(original.deleteLater)
        for page in (self.page, original):
            self.assertIsNone(page.gallery)
            self.assertIsInstance(page.tag, QLineEdit)
            self.assertEqual(len(page.header_buttons), 4)
            self.assertEqual(page.cards.count(), len(page.items))


if __name__ == '__main__':
    unittest.main()
