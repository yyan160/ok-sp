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
class LanguageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_pages_are_found_in_every_language(self):
        """#1074：框架自带的页名随界面语言变，「设置」按钮和设置里的几页都不能跟着消失。"""
        from PySide6.QtWidgets import QLabel, QWidget
        from ok.ui.qt.kit import NavigationView
        from ok.ui.qt.shell.nav_icons import nav_icon
        from src.look import shell
        fixed = {'tasks_page': '任务', 'plugin_tab': '插件', 'diagnosis_page': '诊断', 'log_page': '日志',
                 'notification_tab': '通知', 'child_session_tab': '子会话', 'setting_tab': '设置', 'about_tab': '关于'}
        for words in (('任务', '插件', '诊断', '日志', '通知', '子会话', '设置', '关于'),
                      ('任務', '外掛程式', '診斷', '日誌', '通知', '子工作階段', '設定', '關於'),
                      ('Tasks', 'Plugins', 'Diagnosis', 'Log', 'Notification', 'Child Session', 'Settings', 'About')):
            with self.subTest(words[6]):
                win = QWidget()
                self.addCleanup(win.deleteLater)
                win.look_paint, win.navigation, win._pages = lambda p: None, NavigationView(), {}
                win.navigation.add_section('run', '运行')

                def add(key, text, page):
                    win._pages[key] = page
                    win.navigation.add_item(key, text, nav_icon('file'), 'run')

                for (attr, short), text in zip(fixed.items(), words):
                    page = QLabel(text, win)
                    setattr(win, attr, page)
                    add('key_' + attr, text, page)
                for text in ('打轴', '高级设置', '系统'):       # 我们自己的页，名字不翻译
                    add(text, text, QLabel(text, win))
                win.navigation.set_current('key_setting_tab')
                dock = shell.Dock(win)
                dock.sync()
                self.assertEqual({short: 'key_' + attr for attr, short in fixed.items()} | {n: n for n in ('打轴', '高级设置', '系统')},
                                 dock.pages)
                self.assertIn('设置', dock.names)
                self.assertIn('子会话', dock.names)
                self.assertEqual(dock.now, '设置')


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

    def window(self, more=()):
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
        for title in ('任务', '抽卡', '日志', '设置', *more):
            page = LazyPage(lambda: self.built.append(1) or QLabel('设置')) if title == '设置' else QLabel(title)
            page.setObjectName(title)
            win._pages[title] = page
            win.stack.addWidget(page)
            win.navigation.add_item(title, title, nav_icon('file'), 'run')
        task = win._pages['任务']
        task.desk = SimpleNamespace(page=task, origin=None, visit=lambda name: None)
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
        self.click(win.dock, '抽卡')
        self.assertEqual(win.dock.top.to, win.dock.spots()['抽卡'].top())  # 松手时亮块已经出发
        self.assertEqual(self.seen, [])  # 费时的换页还没开始
        self.wait(lambda: self.seen)
        self.rest(win)
        self.assertEqual((win.dock.now, win.navigation.current_key()), ('抽卡', '抽卡'))
        self.assertTrue(win._pages['抽卡'].isVisible())

    def test_only_the_last_click_on_the_way_counts(self):
        win = self.window()
        self.click(win.dock, '抽卡')
        self.click(win.dock, '设置')
        self.wait(lambda: self.seen)
        self.rest(win)
        self.assertEqual([name for name, _ in self.seen], ['设置'])
        self.click(win.dock, '日常')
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
            self.click(win.dock, '抽卡')
            self.click(win.dock, '设置')
        self.assertEqual(self.seen, [('抽卡', 0), ('设置', 1)])
        with patch.object(clock, 'still', True), patch.object(self.shell, 'last') as photo:
            self.click(win.dock, '日常')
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
        self.assertEqual((self.built, self.seen, win.dock.now), ([], [], '日常'))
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

    def settings(self, pending=0):
        """带着「设置」那几页的窗口，和它左边那一列。"""
        from src.look.settings import Side
        win = self.window(('通知', '诊断', '关于'))
        win.side = Side(win)
        return win, win.side

    def test_system_settings_have_their_own_page(self):
        from ok import og
        from ok.ui.qt.MainWindow import MainWindow
        from src.look.advanced import Advanced, CATEGORIES, Group, sections

        self.assertNotIn('系统', CATEGORIES)
        win, side = self.settings()
        win._pages['任务'].desk.daily_task = object()
        win._pages['任务'].desk.board = None
        config = {'日志小窗': False}
        option = SimpleNamespace(default_config=config.copy(), config_type={}, config_description={})
        store = SimpleNamespace(config_options={'高级': option}, get_config={'高级': config}.__getitem__)
        self.enterContext(patch.object(og, 'executor', SimpleNamespace(global_config=store)))
        groups = list(sections('系统', {}))
        self.assertEqual([title for title, _, _ in groups], ['启动和结束', '显示和快捷键', '窗口和输入'])
        system = Advanced(win, system=True)
        MainWindow.add_page(win, system, 'settings', '系统', 'run')
        win.dock.sync()
        self.click(win.dock, '设置')
        self.rest(win)
        self.press(side, '系统')
        self.rest(win)
        self.assertIs(win.stack.currentWidget(), system)
        self.assertIsNone(system.tabs)
        field, = system.scroll.widget().findChild(Group).fields
        field.control.click()
        self.rest(win)
        self.assertTrue(config['日志小窗'])
        self.press(side, '设置')
        self.rest(win)
        self.press(side, '系统')
        self.rest(win)
        field, = system.scroll.widget().findChild(Group).fields
        self.assertTrue(field.control.isChecked())

    def test_the_pages_of_settings_stand_in_one_column(self):
        from src.look.settings import PAD
        win, side = self.settings()
        self.assertTrue(side.isHidden())
        self.assertEqual(win.stack.contentsMargins().left(), 0)
        self.click(win.dock, '设置')
        self.rest(win)
        self.assertEqual(side.names, ['设置', '通知', '日志', '关于'])
        self.assertFalse(side.isHidden())
        page = win._pages['设置']
        self.assertGreaterEqual(page.mapTo(win.stack, page.rect().topLeft()).x() + PAD, side.box('设置').right() + 20)  # 页面让出这一列
        for name in side.names:
            self.assertGreaterEqual(side.box(name).height(), 44)
        before = side.lit.rect(side.box('设置')).top()
        self.press(side, '日志')
        self.assertEqual(side.lit.top.x, before)        # 亮块从原来的地方滑过去，不是一下跳到
        self.rest(win)
        self.assertEqual((side.now, win.stack.currentWidget().objectName()), ('日志', '日志'))
        self.assertEqual(side.lit.rect(side.box('日志')), side.box('日志'))
        self.assertIn('日志', side.accessibleName())
        self.click(win.dock, '抽卡')
        self.rest(win)
        self.assertTrue(side.isHidden())
        self.assertEqual(win.stack.contentsMargins().left(), 0)

    def test_the_route_editor_belongs_to_routes_and_not_to_settings(self):
        win = self.window(('路线编辑', '诊断'))
        self.assertEqual(win.dock.place('路线编辑'), '路线')
        self.assertIn('路线编辑', win.dock.pages)
        from src.look.settings import Side
        self.assertNotIn('路线编辑', Side.ORDER)

    def test_arrow_keys_walk_down_the_column(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        win, side = self.settings()
        self.click(win.dock, '设置')
        self.rest(win)
        for key, name in ((Qt.Key_Down, '通知'), (Qt.Key_Up, '设置'), (Qt.Key_Up, '关于')):
            self.app.sendEvent(side, QKeyEvent(QEvent.KeyPress, key, Qt.NoModifier))
            self.rest(win)
            self.assertEqual(side.now, name)

    def test_the_column_is_in_place_at_once_without_animations(self):
        win, side = self.settings()
        for module in ('src.look.motion', 'src.look.shell'):
            self.enterContext(patch(module + '.animations', return_value=False))
        self.click(win.dock, '设置')
        self.press(side, '关于')
        self.assertEqual((side.now, side.shade), ('关于', 1))
        self.assertEqual(side.lit.rect(side.box('关于')), side.box('关于'))
        self.assertFalse(clock.moving)

    def press(self, side, name):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QMouseEvent
        at = side.box(name).center()
        for kind, down in (QEvent.MouseButtonPress, Qt.LeftButton), (QEvent.MouseButtonRelease, Qt.NoButton):
            self.app.sendEvent(side, QMouseEvent(kind, at, side.mapToGlobal(at), Qt.LeftButton, down, Qt.NoModifier))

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
        self.assertEqual(len(ground.plates()), 1)       # 只有竖栏垫玻璃，页面底下不再垫一整块
        image = QPixmap(win.size())
        with patch.object(ground, 'compose', wraps=ground.compose) as compose, QPainter(image) as painter:
            ground.draw(painter)
            ground.draw(painter)
            self.assertEqual(compose.call_count, 1)
            win.dock.resize(win.dock.width(), win.dock.height() - 40)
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
