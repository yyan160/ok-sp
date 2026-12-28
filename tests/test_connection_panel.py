"""连接面板里「启用标记框」的叫法。用框架原来的面板离屏核对，不连游戏。"""
import os
from types import SimpleNamespace
import unittest

try:
    from PySide6.QtCore import QCoreApplication, QTranslator
    from PySide6.QtWidgets import QApplication, QLabel, QWidget
    from ok.ui.qt.shell.connection import ConnectionPopover
    from src.preview import explain_boxes
except ImportError as error:
    raise unittest.SkipTest(f'需要 ok-script 界面：{error}')

NAME = '在游戏画面上画出识别框'


class Chinese(QTranslator):
    def translate(self, context, source, disambiguation=None, n=-1):
        return {'Enable Boxes': '启用标记框'}.get(source, '')

    def isEmpty(self):
        return False


class BoxesSwitchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def names(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        popover = ConnectionPopover(window)
        before = [label.text() for label in popover.findChildren(QLabel)]
        explain_boxes(SimpleNamespace(run_bar=SimpleNamespace(popover=popover)))
        after = [label.text() for label in popover.findChildren(QLabel)]
        return popover, before, after

    def test_the_switch_says_what_it_does(self):
        for translator in (None, Chinese(self.app)):
            with self.subTest(chinese=translator is not None):
                if translator:
                    QCoreApplication.installTranslator(translator)
                    self.addCleanup(QCoreApplication.removeTranslator, translator)
                popover, before, after = self.names()
                old = '启用标记框' if translator else 'Enable Boxes'
                self.assertEqual(before.count(old), 1)
                self.assertEqual(after, [NAME if text == old else text for text in before])  # 其余文字不动
                self.assertEqual(popover.boxes_switch.accessibleName(), NAME)
                self.assertIn('平时关着', popover.boxes_switch.toolTip())


if __name__ == '__main__':
    unittest.main()
