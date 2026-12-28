"""新界面换页：亮块先走，费时的活分段做，只看最后一次点的；没打开过的页面趁空闲先备好。离屏运行，不碰游戏。"""
import ctypes
import importlib.util
import os
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look
from src.look.motion import Clock, clock

QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'ok', 'numpy'))


class PieceTests(unittest.TestCase):
    def test_slow_work_is_done_piece_by_piece_and_the_latest_first(self):
        own, done = Clock(), []
        own.manual = True

        def job(name):
            for i in range(2):
                done.append(f'{name}{i}')
                yield

        first, second = job('先'), job('后')
        own.work(first)
        own.toil(0)
        self.assertEqual(done, [])  # 这一拍没有时间了
        own.work(second)
        own.toil(perf_counter() + 5)
        self.assertEqual(done, ['后0', '后1', '先0', '先1'])
        self.assertEqual(own.jobs, [])


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class TurnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.look import shell
        self.addCleanup(lambda: look._undo and look.uninstall())
        self.assertTrue(look.install())
        for module in ('src.look.motion', 'src.look.shell'):  # 跑测试的电脑可能关了动画效果
            self.enterContext(patch(module + '.animations', return_value=True))
        self.shell, self.seen, self.built = shell, [], []

    def window(self):
        """够换页用的小窗口：真的导航、真的页面切换，三页，最后一页第一次打开才搭。"""
        from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget
        from ok.ui.qt.kit import AnimatedStackedWidget, NavigationView
        from ok.ui.qt.MainWindow import MainWindow
        from ok.ui.qt.shell.lazy_page import LazyPage
        from ok.ui.qt.shell.nav_icons import nav_icon

        class Window(QWidget):
            switch_to, _build_lazy_page = MainWindow.switch_to, MainWindow._build_lazy_page

        win = Window()
        self.addCleanup(win.deleteLater)
        self.addCleanup(win.hide)
        win.look_paint, win.isActiveWindow = lambda p: None, lambda: True
        win.navigation, win.stack, win._pages = NavigationView(), AnimatedStackedWidget(), {}
        win.navigation.add_section('run', '运行')
        for title in ('任务', '日志', '设置'):
            page = LazyPage(lambda: self.built.append(1) or QLabel('设置')) if title == '设置' else QLabel(title)
            page.setObjectName(title)
            win._pages[title] = page
            win.stack.addWidget(page)
            win.navigation.add_item(title, title, nav_icon('file'), 'run')
        win.setting_tab, win.log_page = win._pages['设置'], win._pages['日志']
        win.app = SimpleNamespace(start_controller=SimpleNamespace(starting=False))
        win.executor = SimpleNamespace(paused=True, current_task=None)
        row = QHBoxLayout(win)
        win.dock = self.shell.Dock(win)
        row.addWidget(win.dock)
        row.addWidget(win.stack)
        win.navigation.set_current('任务')
        win.dock.sync()
        win.resize(600, 500)
        win.show()
        self.app.processEvents()
        win.stack.currentChanged.connect(lambda i: self.seen.append((win.stack.widget(i).objectName(), len(self.built))))
        return win

    def click(self, dock, name):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QMouseEvent
        at = dock.spots()[name].center()
        for kind, down in (QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton):
            self.app.sendEvent(dock, QMouseEvent(kind, at, dock.mapToGlobal(at), Qt.LeftButton, down, Qt.NoModifier))

    def wait(self, done):
        until = perf_counter() + 10
        while not done() and perf_counter() < until:
            self.app.processEvents()
        self.assertTrue(done())

    def rest(self, win):
        self.wait(lambda: not clock.moving and not clock.jobs and not clock.later)
        self.assertIsNone(getattr(win.stack, 'flow', None))

    def test_the_highlight_leaves_at_once_and_the_page_follows(self):
        win = self.window()
        self.click(win.dock, '日志')
        self.assertEqual(win.dock.top.to, win.dock.spots()['日志'].top())  # 松手时亮块已经出发
        self.assertEqual(self.seen, [])  # 费时的换页还没开始
        self.wait(lambda: self.seen)
        self.rest(win)
        self.assertEqual((win.dock.now, win.navigation.current_key()), ('日志', '日志'))
        self.assertTrue(win._pages['日志'].isVisible())

    def test_only_the_last_click_on_the_way_counts(self):
        win = self.window()
        self.click(win.dock, '日志')
        self.click(win.dock, '设置')
        self.wait(lambda: self.seen)
        self.rest(win)
        self.assertEqual([name for name, _ in self.seen], ['设置'])
        self.click(win.dock, '任务')
        self.wait(lambda: len(self.seen) > 1)  # 进场到一半又点回去
        self.click(win.dock, '设置')
        self.rest(win)
        self.assertEqual((win.stack.currentWidget().objectName(), win.dock.now), ('设置', '设置'))

    def test_an_unbuilt_page_is_built_before_the_old_one_goes(self):
        win = self.window()
        self.click(win.dock, '设置')
        self.wait(lambda: self.seen)
        self.assertEqual(self.seen, [('设置', 1)])  # 换过去的时候已经搭好，看不到空底
        self.rest(win)

    def test_without_animations_the_page_is_there_at_once(self):
        win = self.window()
        with patch.object(self.shell, 'animations', return_value=False):
            self.click(win.dock, '日志')
            self.click(win.dock, '设置')
        self.assertEqual(self.seen, [('日志', 0), ('设置', 1)])
        with patch.object(clock, 'still', True), patch.object(self.shell, 'last') as photo:
            self.click(win.dock, '任务')
            photo.assert_not_called()
        self.assertFalse(clock.jobs)

    def test_pages_are_prepared_only_while_nobody_is_busy_here(self):
        from PySide6.QtCore import QPoint
        from src.look import ahead
        win = self.window()
        self.rest(win)
        ready, places = ahead.Ahead(win, self.shell.shots), [QPoint(5, 5)]
        ready.timer.stop()

        def looks(times, move=0):
            for _ in range(times):
                places[0] += QPoint(move, 0)
                ready.look()
                self.rest(win)

        with patch('PySide6.QtGui.QCursor') as cursor:
            cursor.pos.side_effect = lambda: QPoint(places[0])
            looks(40, move=1)  # 鼠标一直在动
            win.isActiveWindow = lambda: False
            looks(40)  # 在玩游戏，窗口不在最前面
            self.assertEqual(self.built, [])
            win.isActiveWindow = lambda: True
            looks(40)
        self.assertEqual(self.built, [1])
        self.assertEqual((self.seen, win.stack.currentWidget().objectName()), ([], '任务'))

    def test_starting_and_running_interrupt_preparation(self):
        win = self.window()
        self.rest(win)
        self.shell.started(win)
        ready = win.ahead
        ready.timer.stop()
        win.app.start_controller.starting = True
        for _ in range(20):
            ready.look()
        self.assertFalse(clock.jobs)
        win.app.start_controller.starting = False
        for _ in range(10):
            ready.look()
        self.assertIn(ready.job, clock.jobs)
        win.executor.onetime_tasks = [SimpleNamespace(enabled=True)]
        self.rest(win)
        self.assertFalse(self.built)
        win.executor.onetime_tasks = []
        win.executor.paused, win.executor.current_task = False, object()  # 实时辅助在看画面，不耽误搭页面
        job = ready.ready(win.setting_tab)
        next(job)
        self.assertEqual(self.built, [1])
        win.executor.current_job = object()
        with self.assertRaises(StopIteration):
            next(job)
        self.assertNotIn(win.setting_tab, ready.done)

    def test_only_known_pages_are_prepared_and_new_pages_get_a_turn(self):
        from ok.ui.qt.shell.lazy_page import LazyPage
        from PySide6.QtWidgets import QLabel
        win = self.window()
        self.rest(win)
        win.log_page._loaded = False
        win.log_page._load_tail = lambda: self.fail('提前读了日志')
        win._pages['插件'] = LazyPage(lambda: self.fail('提前启动了插件'))
        self.shell.started(win)
        ready = win.ahead
        for _ in range(20):
            ready.look()
            self.rest(win)
        self.assertFalse(ready.timer.isActive())
        self.assertFalse(win.log_page._loaded)
        old = win._pages.pop('设置')
        win.stack.removeWidget(old)
        self.shell.turned(win)
        self.assertNotIn(old, ready.done)
        page = win.setting_tab = win._pages['设置'] = LazyPage(lambda: QLabel('新设置'))
        page.setObjectName('设置')
        win.stack.addWidget(page)
        self.shell.turned(win)
        self.assertTrue(ready.timer.isActive())
        for _ in range(12):
            ready.look()
            self.rest(win)
        self.assertTrue(page.is_built())

    def test_workshop_waits_until_shown_to_read_login_and_fetch(self):
        from unittest.mock import Mock
        from src import workshop_page
        win = self.window()
        self.rest(win)
        win.plugin_tab = Mock(_busy=False)
        win.add_page = lambda page, *_: win.stack.addWidget(page)
        workshop_page.add_workshop(win)
        page = win.workshop_tab
        win._pages[page.objectName()] = page
        with (patch.object(workshop_page, 'Client') as client,
              patch('ok.core.script_packager.scan_import_folders', return_value=[]),
              patch('ok.core.plugin_staging.pending_plugin_changes', return_value={})):
            self.shell.started(win)
            ready = win.ahead
            ready.timer.stop()
            for _ in range(20):
                ready.look()
                self.rest(win)
            self.assertIn(page, ready.done)
            self.assertTrue(page.is_built())
            client.assert_not_called()
            win.plugin_tab._start_job.assert_not_called()
            win.switch_to(page)
            self.wait(lambda: win.plugin_tab._start_job.called)
            self.rest(win)
            client.assert_called_once()

    def test_removed_destination_is_not_built_or_shown(self):
        win = self.window()
        self.click(win.dock, '设置')
        win.stack.removeWidget(win._pages.pop('设置'))
        self.rest(win)
        self.assertEqual((self.built, self.seen, win.dock.now), ([], [], '任务'))
        win.dock.go('设置', '设置')

    def test_removing_the_entering_page_stops_its_animation(self):
        win = self.window()
        win.switch_to(win.log_page)
        flow = win.stack.flow
        win.stack.removeWidget(win._pages.pop('日志'))
        self.shell.turned(win)
        self.assertIsNone(win.stack.flow)
        self.assertNotIn(flow.job, clock.jobs)
        self.rest(win)

    def test_rollback_cancels_preparation_and_turns(self):
        win = self.window()
        self.rest(win)
        self.shell.started(win)
        ready = win.ahead
        for _ in range(10):
            ready.look()
        win.switch_to(win.log_page)
        self.click(win.dock, '设置')
        self.assertEqual(len(clock.jobs), 3)
        self.shell.stop_turns(win)
        self.assertFalse(ready.timer.isActive())
        self.assertFalse(clock.jobs)
        self.assertFalse(hasattr(win.stack, 'flow'))
        self.rest(win)
        self.assertFalse(self.built)

    def test_moving_glass_is_composed_once_for_the_same_frame(self):
        from PySide6.QtGui import QPainter, QPixmap
        win = self.window()
        ground = self.shell.Ground(win)
        ground.wide.to = 0
        image = QPixmap(win.size())
        with patch.object(ground, 'compose', wraps=ground.compose) as compose, QPainter(image) as painter:
            ground.draw(painter)
            ground.draw(painter)
            self.assertEqual(compose.call_count, 1)
            ground.wide.x = .5
            ground.draw(painter)
            self.assertEqual(compose.call_count, 2)

    def test_glass_has_no_lines_at_its_joints(self):
        """缩放 175% 时九宫格的接缝落在半个像素上，两边各盖一半会留下一条暗线。"""
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtGui import QPainter, QPixmap
        from src.look import glass
        picture = QPixmap(1050, 700)
        picture.setDevicePixelRatio(1.75)
        picture.fill(Qt.black)
        with QPainter(picture) as p:
            p.setRenderHints(self.shell.SMOOTH)
            glass.plate(p, QRectF(20, 20, 560, 360), 'panel', 1.75)
        image = picture.toImage()
        middle = {image.pixelColor(x, 560).name() for x in range(84, 966)}
        self.assertEqual(len(middle), 1)


if __name__ == '__main__':
    unittest.main()
