"""弹出来的东西：从点的地方长出来、半路能折返、动的时候真的那个已经能用；关掉系统动画时直接到位。离屏运行，不碰游戏。"""
import ctypes
import importlib.util
import os
import unittest
from unittest.mock import patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look

QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy'))


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class PopupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from PySide6.QtWidgets import QPushButton, QStackedWidget, QWidget
        from src.look import motion
        self.clock = motion.clock
        self.enterContext(patch.object(self.clock, 'manual', True))
        self.enterContext(patch.object(motion, 'animations', lambda: self.moves))
        for module in ('controls', 'popups'):
            self.enterContext(patch(f'src.look.{module}.animations', lambda: self.moves))
        self.moves = True
        self.addCleanup(self.clock.moving.clear)
        self.addCleanup(lambda: look._undo and self.back_to_the_original())
        self.addCleanup(self.app.sendPostedEvents, None, 52)  # DeferredDelete
        self.assertTrue(look.install())
        self.win = QWidget()
        self.addCleanup(self.win.deleteLater)
        self.win.resize(900, 700)
        self.win.stack = QStackedWidget(self.win)
        self.win.stack.setGeometry(0, 60, 900, 640)
        for _ in range(2):
            self.win.stack.addWidget(QWidget())
        self.button = QPushButton('打开', self.win)
        self.button.setGeometry(40, 10, 120, 34)
        self.win.show()

    def back_to_the_original(self):
        with patch.object(look, '_log'):
            look.uninstall()

    def step(self, seconds):
        for _ in range(round(seconds * 120)):
            self.clock.step(1 / 120)
        self.app.processEvents()

    def settle(self):
        self.clock.settle()
        self.app.sendPostedEvents(None, 52)
        self.app.processEvents()
        self.assertFalse(self.clock.moving)

    def card(self, rows=2):
        from PySide6.QtWidgets import QPushButton, QVBoxLayout
        from ok.ui.qt.kit.popover import Popover
        card = Popover(self.win)
        card.setFixedWidth(320)
        QVBoxLayout(card)
        card.rows = []
        for _ in range(rows):
            self.add_row(card, QPushButton())
        return card

    def add_row(self, card, row):
        row.setFixedHeight(40)
        card.layout().addWidget(row)
        row.show()
        card.rows.append(row)

    def spot(self, widget):
        from PySide6.QtCore import QPoint, QRect
        return QRect(widget.mapTo(self.win, QPoint()), widget.size())

    def test_card_grows_out_of_its_button_and_can_be_used_at_once(self):
        card = self.card()
        card.popup(self.button, above=False)
        bed = card.bed
        self.assertTrue(self.spot(self.button).contains(bed.shape(1)[0].toRect()))
        self.assertIs(self.win.childAt(self.spot(card.rows[1]).center()), card.rows[1])  # 还没长出来就点得到
        seen = []
        for _ in range(12):
            self.step(1 / 60)
            seen.append(bed.shape(1)[0].height())
        self.assertEqual(seen, sorted(seen))
        self.settle()
        self.assertEqual(bed.shape(1)[0].toRect(), card.geometry())
        self.assertIsNone(card.graphicsEffect())  # 换回真的了

    def test_close_button_inside_the_card_works(self):
        card = self.card()
        card.rows[0].clicked.connect(card.close_popover)
        card.popup(self.button, above=False)
        self.settle()
        card.rows[0].click()
        self.assertFalse(card.isVisible())
        self.assertTrue(card.bed.isVisible())  # 真的马上关掉，画出来的收回去
        self.settle()
        self.assertFalse(card.bed.isVisible())

    def test_turning_round_half_way_starts_from_where_it_is(self):
        card = self.card()
        card.popup(self.button, above=False)
        self.step(.1)
        for change, sign in ((card.close_popover, -1), (lambda: card.popup(self.button, above=False), 1),
                             (card.close_popover, -1)):
            before = card.bed.grow.x
            change()
            self.assertEqual(card.bed.grow.x, before)
            self.step(.08)
            self.assertGreater(sign * (card.bed.grow.x - before), 0)
        self.settle()
        self.assertFalse(card.isVisible() or card.bed.isVisible())

    def test_card_follows_when_its_content_grows_and_its_button_moves(self):
        from PySide6.QtWidgets import QPushButton
        card = self.card()
        card.popup(self.button, above=False)
        self.settle()
        low = card.bed.shape(1)[0].bottom()
        self.add_row(card, QPushButton())
        self.app.processEvents()
        self.assertGreater(card.geometry().bottom(), low + 30)  # 真的已经在最后的位置上
        self.assertAlmostEqual(card.bed.shape(1)[0].bottom(), low, delta=1)  # 画出来的还没动
        self.settle()
        self.assertEqual(card.bed.shape(1)[0].toRect(), card.geometry())
        self.button.move(140, 10)
        self.app.processEvents()
        self.assertEqual(card.x(), 140)
        self.assertAlmostEqual(card.bed.shape(1)[0].x(), 40, delta=1)
        self.settle()
        self.assertEqual(card.bed.shape(1)[0].toRect(), card.geometry())

    def test_card_move_then_growth_with_a_timer_left_running(self):
        from PySide6.QtWidgets import QPushButton
        from src.look import motion
        card = self.card()
        card.popup(self.button, above=False)
        self.settle()
        before = card.geometry()
        self.button.move(140, 10)
        self.add_row(card, QPushButton())
        self.app.processEvents()
        # 前一个窗口启动的定时器晚到一帧，手动拨钟时不该跟着走。
        with patch.object(self.clock, 'manual', False):
            self.clock._wake()
        self.addCleanup(self.clock.timer.stop)
        with patch.object(motion, 'perf_counter', return_value=self.clock.last + .014):
            self.clock.timer.timeout.emit()
        self.assertEqual(card.bed.shape(1)[0].x(), before.x())
        self.assertEqual(card.x(), self.button.x())
        self.assertGreater(card.height(), before.height())
        self.settle()
        self.assertEqual(card.bed.shape(1)[0].toRect(), card.geometry())
        self.assertEqual(card.x(), self.button.x())

    def test_help_keeps_the_text_and_scrolls_when_it_is_long(self):
        from types import SimpleNamespace
        from src.look.popups import Help
        self.button.setGeometry(700, 80, 44, 44)
        card = Help(self.win)
        words = '从大世界开始，看 https://example.com/a 的说明。'
        for text, long in ((words, False), (words * 80, True)):
            card.tell(SimpleNamespace(name='一键日常', instructions=text))
            card.popup(self.button, above=False)
            self.settle()
            self.assertEqual(card.title.text(), '一键日常')
            self.assertIn('<a href="https://example.com/a">https://example.com/a</a>', card.text.text())
            self.assertTrue(card.text.openExternalLinks())
            self.assertEqual(card.geometry().right(), self.button.geometry().right())  # 右边对齐，长在按钮下面
            self.assertGreater(card.y(), self.button.geometry().bottom())
            self.assertLess(card.geometry().bottom(), self.win.height())
            self.assertEqual(card.area.verticalScrollBar().maximum() > 0, long)
            card.close_popover()
            self.settle()

    def test_card_is_shown_the_old_way_when_the_drawing_fails(self):
        from src.look import popups
        self.enterContext(patch.object(look, '_using', [self.win]))
        self.enterContext(patch.object(look, '_log'))
        self.enterContext(patch.object(popups.Bed, 'appear', side_effect=RuntimeError('画不出来')))
        card = self.card()
        card.popup(self.button, above=False)
        self.assertTrue(card.isVisible())
        self.assertIsNone(card.graphicsEffect())
        self.assertFalse(card.property('glass'))

    def test_optional_transition_failure_keeps_the_original_logger(self):
        from src.look import popups
        error = RuntimeError('过渡失败')

        def fail():
            raise error

        with patch('ok.Logger.get_logger') as logger:
            self.assertIsNone(popups.quietly(fail))
        logger.assert_called_once_with('src.look')
        logger.return_value.error.assert_called_once_with('弹出的过渡没有做成', error)

    def test_page_change_and_smaller_window_do_not_leave_an_old_picture(self):
        card = self.card()
        card.popup(self.button, above=False)
        self.settle()
        card.close_popover()
        self.step(.05)
        self.assertIsNotNone(card.bed.back)
        self.win.stack.setCurrentIndex(1)
        self.assertIsNone(card.bed.back)  # 底下换了页，旧照片不能再盖着
        self.settle()
        card.popup(self.button, above=False)
        self.step(.1)
        self.win.resize(700, 500)
        self.app.processEvents()
        self.assertFalse(card.bed.moving)
        self.assertEqual(card.bed.shape(1)[0].toRect(), card.geometry())

    def test_everything_is_in_place_at_once_without_animations(self):
        from ok.ui.qt.kit import show_toast
        from ok.ui.qt.kit.dialogs import Dialog
        self.moves = False
        card = self.card()
        card.popup(self.button, above=False)
        self.assertEqual(card.bed.shape(1)[0].toRect(), card.geometry())
        self.assertIsNone(card.graphicsEffect())
        card.close_popover()
        self.assertFalse(card.isVisible() or card.bed.isVisible())
        dialog = Dialog(self.win, '标题', '内容')
        dialog.open()
        self.assertIsNone(dialog.__dict__.get('twin'))
        toast = show_toast(self.win, '内容', duration=0)
        self.assertIsNone(toast.graphicsEffect())
        self.assertFalse(self.clock.moving)

    def test_dialog_comes_from_the_pressed_button_and_answers_at_once(self):
        from src.look import popups
        from ok.ui.qt.kit import Button
        from ok.ui.qt.kit.dialogs import Dialog
        button = Button('删除', parent=self.win)
        button.setGeometry(700, 600, 90, 34)
        button.show()
        dialog = Dialog(self.win, '删除？', '删掉后找不回来。')
        button.clicked.connect(dialog.open)
        button.pressed.emit()
        button.clicked.emit()
        twin = dialog.twin
        self.assertEqual(twin.shape(1)[0].toRect(), self.spot(button))
        self.assertIs(self.win.childAt(self.spot(dialog.cancel_button).center()), dialog.cancel_button)
        self.step(.1)
        before = twin.grow.x
        dialog.cancel_button.click()
        self.assertFalse(dialog.isVisible())  # 答完马上就算数，不等动画
        self.assertEqual(twin.grow.x, before)
        self.settle()
        self.assertEqual(self.win.findChildren(popups.Rise), [])

    def test_dialog_that_nobody_clicked_for_opens_from_the_middle(self):
        from src.look import controls
        from ok.ui.qt.kit.dialogs import Dialog
        controls.Ink.last = None, None, 0.
        dialog = Dialog(self.win, '标题', '内容')
        dialog.open()
        start, end = dialog.twin.shape(1)[0], self.spot(dialog.panel)
        self.assertTrue(end.contains(start.toRect()))
        self.assertGreater(start.width(), end.width() * .9)

    def test_toasts_slide_up_into_the_gap(self):
        from ok.ui.qt.kit import show_toast
        from ok.ui.qt.kit.feedback import toast_host
        first, second = (show_toast(self.win, text, duration=0) for text in ('一', '二'))
        self.settle()
        twin, low = toast_host(self.win).twin, second.y()
        self.assertTrue(twin.isHidden() and first.graphicsEffect() is second.graphicsEffect() is None)
        first.close()
        self.app.sendPostedEvents(None, 52)
        self.assertLess(second.y(), low)  # 真的已经补上去了
        self.assertAlmostEqual(twin.parts[second].y.x, low, delta=1)  # 画出来的从原处往上滑
        self.assertEqual(twin.parts[first].seen.to, 0)
        self.settle()
        self.assertTrue(twin.isHidden())
        self.assertIsNone(second.graphicsEffect())


if __name__ == '__main__':
    unittest.main()
