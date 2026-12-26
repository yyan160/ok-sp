"""新界面的设置页：亮块和页面滑到点的那一段、半路能折返、自己去滚就让开、关了动画直接到位、还原以后照旧。离屏运行。"""
import ctypes
import importlib.util
import os
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look

QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy'))


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class SettingsCase(unittest.TestCase):
    """一个放着设置页的小窗口。时钟用手拨，不看这台电脑有没有关掉动画。"""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ok import ConfigOption, og
        from ok.util.config import Config
        from ok.util.GlobalConfig import GlobalConfig
        from src.look import motion, settings
        self.enterContext(patch.object(Config, 'config_folder', self.enterContext(TemporaryDirectory())))
        options = [ConfigOption(f'第{n}组', {f'第{n}组开关': False, **{f'第{n}组第{i}项': True for i in range(4)}},
                                config_type={f'第{n}组开关': {'sub_configs': {True: [f'第{n}组第0项', f'第{n}组第1项']}}})
                   for n in range(5)]
        self.enterContext(patch.object(og, 'executor', MagicMock(global_config=GlobalConfig(options)), create=True))
        self.enterContext(patch.object(og, 'app', None, create=True))
        self.moves = True
        for module in (motion, settings):
            self.enterContext(patch.object(module, 'animations', lambda: self.moves))
        self.clock = motion.clock
        self.enterContext(patch.object(self.clock, 'manual', True))
        self.addCleanup(self.clock.settle)
        self.addCleanup(lambda: look._undo and look.uninstall())
        with patch.object(look, '_log'):
            self.assertTrue(look.install())
        self.page = self.open_page()
        self.bar, self.rail = self.page.scroll.verticalScrollBar(), self.page.rail

    def open_page(self):
        from ok.ui.qt.settings.settings_page import SettingsPage
        from PySide6.QtWidgets import QVBoxLayout, QWidget

        class Window(QWidget):
            def look_paint(self, _painter):
                pass

        self.win = win = Window()
        self.addCleanup(win.deleteLater)
        page = SettingsPage()
        layout = QVBoxLayout(win)
        layout.addWidget(page)
        win.resize(900, 420)
        win.show()
        self.app.processEvents()
        return page

    def step(self, seconds):
        for _ in range(round(seconds * 120)):
            self.clock.step(1 / 120)
        self.app.processEvents()

    def target(self, item):
        return min(self.bar.maximum(), item.target.y() - 8)


class SettingsLookTests(SettingsCase):
    def test_page_and_highlight_glide_to_the_clicked_entry(self):
        first, item = self.page.anchors[0], self.page.anchors[3]
        top = self.rail.mark()[0].top()
        item.click()
        self.assertEqual(self.bar.value(), 0)  # 还没走一步，什么都没跳
        self.assertEqual(self.rail.mark()[0].top(), top)
        self.step(.08)
        mark, spot = self.rail.mark()[0], self.rail.box(item)
        self.assertTrue(0 < self.bar.value() < self.target(item))
        self.assertTrue(top < mark.top() < spot.top())
        self.assertGreater(mark.height(), spot.height())  # 走在路上时拉长
        self.assertTrue(item.isChecked() and not first.isChecked())  # 路过的几行不跟着亮
        self.step(2)
        self.assertEqual(self.bar.value(), self.target(item))
        self.assertEqual(self.rail.mark()[0], self.rail.box(item))
        self.assertTrue(self.rail.reel.isHidden())
        self.assertFalse(self.clock.moving)

    def test_clicking_again_half_way_turns_round_without_a_jump(self):
        self.page.anchors[4].click()
        self.step(.1)
        before = self.bar.value()
        self.page.anchors[2].click()
        self.page.anchors[0].click()
        self.assertEqual(self.bar.value(), before)
        self.step(2)
        self.assertEqual(self.bar.value(), self.target(self.page.anchors[0]))
        self.assertIs(self.rail.now, self.page.anchors[0])
        self.assertFalse(self.clock.moving)

    def test_own_scrolling_takes_over_at_once(self):
        self.page.anchors[4].click()
        self.step(.1)
        self.bar.setValue(self.bar.value() + 30)
        at = self.bar.value()
        self.assertTrue(self.rail.reel.isHidden())
        self.step(1)
        self.assertEqual(self.bar.value(), at)
        self.assertLess(self.page.anchors.index(self.rail.now), 4)  # 亮块改跟着看到的那一段

    def test_entry_stays_lit_when_the_page_cannot_scroll_that_far(self):
        item = self.page.anchors[-2]
        self.win.resize(900, 700)
        self.app.processEvents()
        self.assertGreater(item.target.y() - 8, self.bar.maximum())
        item.click()
        self.step(2)
        self.assertEqual(self.bar.value(), self.bar.maximum())
        self.assertIs(self.rail.now, item)
        self.bar.setValue(0)
        self.assertIs(self.rail.now, self.page.anchors[0])

    def test_arrow_keys_move_the_highlight(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent

        def press(key):
            self.app.sendEvent(self.rail.now, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))

        press(Qt.Key_Down)
        self.assertIs(self.rail.now, self.page.anchors[1])
        press(Qt.Key_Up)
        press(Qt.Key_Up)
        self.assertIs(self.rail.now, self.page.anchors[-1])
        self.step(2)
        self.assertEqual(self.bar.value(), self.bar.maximum())

    def test_everything_is_in_place_at_once_without_animations(self):
        self.moves = False
        self.page.anchors[3].click()
        self.assertEqual(self.bar.value(), self.target(self.page.anchors[3]))
        self.assertTrue(self.rail.reel.isHidden())
        self.assertEqual(self.rail.mark()[0], self.rail.box(self.page.anchors[3]))
        self.assertFalse(self.clock.moving)

    def test_page_goes_back_to_the_original_after_a_rollback(self):
        from ok.ui.qt.settings.settings_page import AnchorItem, SettingsPage
        self.page.anchors[2].click()
        self.step(.05)
        with patch.object(look, '_log'):
            look.uninstall()
        self.assertEqual({'paintEvent', 'scroll_to'} & set(vars(SettingsPage)), {'scroll_to'})
        self.assertNotIn('paintEvent', vars(AnchorItem))
        self.assertTrue(self.rail.reel.isHidden())
        with patch.object(type(self.rail), 'entry') as entry, patch.object(type(self.rail), 'draw') as draw:
            self.page.grab()
        entry.assert_not_called()
        draw.assert_not_called()
        item = self.page.anchors[3]
        item.click()
        self.assertEqual(self.bar.value(), self.target(item))


if __name__ == '__main__':
    unittest.main()
