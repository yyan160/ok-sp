"""新界面：不该接时不接，接到一半出错时全部还原，拖动改的顺序真的存进设置。离屏运行，不碰游戏。"""
import ctypes
import gc
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look
from src.daily_flow import daily_order

QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy'))


class LookImports(unittest.TestCase):
    def test_components_have_no_import_cycle_even_inside_functions(self):
        from graphlib import TopologicalSorter
        from tests.test_architecture import ROOT, module_edges

        modules = dict(module_edges(path.relative_to(ROOT), path.read_bytes())
                       for path in (ROOT / 'src/look').glob('*.py'))
        graph = TopologicalSorter()
        for source, (_, edges) in modules.items():
            for _, target in edges:
                if not target.startswith('src.look.') and target != 'src.look':
                    continue
                # from src.look import shell 指向子模块，导入函数则指向定义它的模块。
                while target and target not in modules:
                    target = target.rpartition('.')[0]
                graph.add(source, target)
        graph.prepare()


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class LookTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from ok.ui.qt.kit import qss, theme
        from ok.ui.qt.kit.theme import DARK_TOKENS, LIGHT_TOKENS
        from ok.ui.qt.MainWindow import MainWindow
        from ok.ui.qt.tasks.tasks_page import TasksPage
        changes, after = look._patches()
        self.spots = [(qss, '_TEMPLATE'), (theme, 'accent'), (theme, 'color'), (TasksPage, '__init__'),
                      *((MainWindow, name) for name in ('__init__', 'add_page', 'remove_page', 'switch_to')),
                      *((owner, name) for owner, name, _ in (*changes, *after))]
        self.tokens = DARK_TOKENS, LIGHT_TOKENS
        self.before = self.state()
        self.addCleanup(lambda: look._undo and look.uninstall())

    def state(self):
        return [vars(owner).get(name) for owner, name in self.spots], [dict(tokens) for tokens in self.tokens]

    def assertUntouched(self):
        (spots, tokens), (old, colors) = self.state(), self.before
        for (owner, name), now, was in zip(self.spots, spots, old):
            self.assertIs(now, was, f'{getattr(owner, "__name__", owner)}.{name} 没有还原')
        self.assertEqual(tokens, colors)
        self.assertEqual((look._undo, look._wins, look._desks), ([], [], []))
        self.assertFalse(daily_order.shown)

    def test_original_interface_can_be_chosen_for_the_next_start(self):
        from ok.util.config import Config
        from ok.util.GlobalConfig import GlobalConfig
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(Config, 'config_folder', folder))
        self.assertTrue(look.wanted(folder))  # 没选过就是新界面
        saved = GlobalConfig([look.option()]).get_config(look.OPTION)
        self.assertTrue(saved[look.SWITCH] and look.wanted(folder))
        saved[look.SWITCH] = False  # 和在「设置」里关掉是同一个写法
        self.assertFalse(look.wanted(folder))
        saved[look.SWITCH] = True
        self.assertTrue(look.wanted(folder))
        Path(folder, look.OPTION + '.json').write_text('写坏了', encoding='utf-8')
        self.assertTrue(look.wanted(folder))

    def test_other_framework_version_is_left_alone(self):
        with patch.object(look, 'VERSION', '0.0.0'), patch.object(look, '_log') as log:
            self.assertFalse(look.install())
        log.assert_called_once()
        self.assertUntouched()

    def test_installation_preserves_component_order_in_both_groups(self):
        from src.look import pages, popups, settings, shell
        expected = [part.patches() for part in (shell, settings, popups, pages)]
        for actual, groups in zip(look._patches(), zip(*expected, strict=True), strict=True):
            self.assertEqual([(owner, name) for owner, name, _ in actual],
                             [(owner, name) for group in groups for owner, name, _ in group])

    def test_failure_half_way_restores_everything(self):
        changes, after = look._patches()
        seen = []

        def fail(_):
            seen.append(self.state())
            raise RuntimeError('接到一半')

        broken = [*changes, (changes[0][0], 'paintEvent', fail)]
        with patch.object(look, '_patches', return_value=(broken, after)), patch.object(look, '_log'):
            self.assertFalse(look.install())
        self.assertNotEqual(seen[0][0], self.before[0])  # 出错之前确实已经换了一批
        self.assertUntouched()

    def test_widgets_drawn_before_the_rollback_go_back_to_the_original(self):
        """Qt 会记住控件画过时用的函数。还原以后再画要走原来的，不能去找已经回收的，那样整个程序会崩。"""
        from PySide6.QtWidgets import QWidget
        seen = []

        class Box(QWidget):
            def paintEvent(self, _event):
                seen.append('原来的')

        look._undo.append(lambda: None)
        look._patch(Box, 'paintEvent', lambda old: lambda box, event: seen.append('新的'))
        box = Box()
        self.addCleanup(box.deleteLater)
        box.grab()
        self.assertEqual(set(seen), {'新的'})
        with patch.object(look, '_log'):
            look.uninstall()
        gc.collect()
        seen.clear()
        box.grab()
        self.assertEqual(set(seen), {'原来的'})

    def test_rollback_skips_deleted_widgets_and_keeps_reverse_order(self):
        from PySide6.QtWidgets import QWidget
        from shiboken6 import delete
        from src.look.shell import restore

        live, gone = QWidget(), QWidget()
        self.addCleanup(live.deleteLater)
        calls = []
        restore(live, lambda: calls.append('first'))
        restore(gone, lambda: calls.append('deleted'))
        restore(live, lambda: calls.append('last'))
        delete(gone)
        with patch.object(look, '_log'):
            look.uninstall()
            look.uninstall()
        self.assertEqual(calls, ['last', 'first'])
        self.assertUntouched()

    def test_header_shows_the_icon_of_the_program(self):
        from PySide6.QtGui import QColor, QIcon, QPixmap
        from ok.ui.qt.kit.window import KitWindow
        from src.look import shell
        window, picture = KitWindow(), QPixmap(64, 64)
        self.addCleanup(window.deleteLater)
        shell.portrait(window)
        for name in ('#c02030', '#2060c0'):
            picture.fill(QColor(name))
            window.setWindowIcon(QIcon(picture))
            shown = window.title_bar.icon_label.grab().toImage()
            self.assertEqual({shown.pixelColor(x, y).name() for x in (1, 18, 34) for y in (1, 18, 34)}, {name})

    def test_dragged_order_is_saved_and_can_be_undone(self):
        from ok import og
        from ok.ui.qt.tasks.tasks_page import TasksPage
        from ok.util.config import Config
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask
        self.enterContext(patch.object(Config, 'config_folder', self.enterContext(TemporaryDirectory())))
        executor = MagicMock(paused=True, current_task=None, exclusive_owner=None, basic_options={})
        task = DailyUnifiedTask(executor=executor, app=None)
        task.load_config()
        task._enabled = False
        executor.onetime_tasks, executor.trigger_tasks, executor.onetime_task_queue = [task], [], []
        executor.active_trigger_task_count.return_value = 0
        device = MagicMock()
        device.get_preferred_device.return_value = dict(device='windows', connected=True, resolution='3840x2160')
        for key, value in dict(executor=executor, task_manager=None, app=SimpleNamespace(tr=lambda s: s),
                               config={'gui_title': 'ok-sp助手'}, device_manager=device).items():
            self.enterContext(patch.object(og, key, value, create=True))
        self.assertTrue(look.install())
        page = TasksPage()
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.dispose)
        self.assertEqual(look._desks, [page])
        board = page.desk.board
        self.assertTrue({'声望奖励', '成就奖励'} <= {tile.key for tile in board.tiles})
        tile = next(tile for tile in board.tiles if tile.key == '邮件')
        mates, back = board.mates(tile), board.keep()
        others = [other.key for other in mates if other is not tile]
        board.shift(mates, mates.index(tile), 0 if mates.index(tile) else 1)
        board.told(tile, back)
        saved = daily_order.arranged(task.config)
        self.assertNotEqual(saved, list(daily_order.DEFAULT))
        self.assertEqual(task.config[daily_order.KEY], saved)
        self.assertEqual([key for key in saved if key in others], [key for key in daily_order.DEFAULT if key in others])
        back()
        self.assertEqual(daily_order.arranged(task.config), list(daily_order.DEFAULT))


if __name__ == '__main__':
    unittest.main()
