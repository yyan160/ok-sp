"""任务列和本次进度。用真的任务设置，手拨时钟，离屏检查交接的两帧。"""
import ctypes
import os
from tempfile import TemporaryDirectory
from time import perf_counter
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

if os.name == 'nt':
    ctypes.windll.kernel32.SetErrorMode(0x8007)

from src import look
from src.look.motion import clock
from tests.test_look import QT


class MemoryPlans:
    """只在窗口检查里代替磁盘存储。"""
    active = timer = base = '日常'
    cleared = False

    def __init__(self, task):
        self.task, self.data = task, {}
        self.touched()

    @property
    def names(self):
        return list(self.data)

    def count(self, name):
        from src.daily_flow.daily_order import DEFAULT
        return sum(self.data[name].get(k) is True for k in DEFAULT)

    def touched(self):
        if not self.cleared:
            self.data[self.active] = dict(self.task.config)

    def switch(self, name):
        self.active, self.cleared = name, False
        for key, value in self.data[name].items():
            if self.task.config.get(key) != value:
                self.task.config[key] = value

    def clear(self):
        from src.daily_flow.daily_order import DEFAULT
        self.cleared = True
        for k in DEFAULT:
            self.task.config[k] = False

    def restore(self):
        self.switch(self.active)

    def borrow_selection(self, key):
        from src.daily_flow.daily_order import DEFAULT
        config = self.task.config
        before = {k: config[k] for k in DEFAULT}
        config.update({k: k == key for k in DEFAULT})
        return lambda: config.update(before)

    def add(self, name):
        self.active, self.cleared = name, False
        self.touched()

    def rename(self, old, new):
        self.active = new
        self.data = {new if k == old else k: v for k, v in self.data.items()}
        if old == self.base:
            self.base = new
        if old == self.timer:
            self.timer = new

    def delete(self, name):
        del self.data[name]
        self.switch(self.base)

    def set_timer(self, name):
        self.timer = name


@unittest.skipUnless(QT, '需要 OK 和 Qt')
class DeskTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def key(self, widget, key):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            self.app.sendEvent(widget, QKeyEvent(kind, key, Qt.NoModifier))

    def setUp(self):
        from PySide6.QtGui import QPainter
        from PySide6.QtWidgets import QWidget
        from ok import og
        from ok.core.events import communicate
        from ok.ui.qt.kit import theme
        from ok.ui.qt.tasks.tasks_page import TasksPage
        from ok.util.config import Config
        from src.look import controls, glass, melt, motion
        from src.tasks.AssistTask import CombatAssist
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask
        from src.tasks.HotelTask import HotelTask
        from src.tasks.TrainingTask import TrainingTask

        self.enterContext(patch('src.daily_flow.daily_plans.Plans', MemoryPlans))
        self.moves = True
        for module in (motion, controls, melt):
            self.enterContext(patch.object(module, 'animations', lambda: self.moves))
        self.enterContext(patch.object(clock, 'manual', True))
        self.enterContext(patch.object(Config, 'config_folder', self.enterContext(TemporaryDirectory())))
        executor = MagicMock(current_job=None, paused=True, current_task=None, exclusive_owner=None, basic_options={})
        executor.active_trigger_task_count.return_value = 0
        executor.onetime_task_queue = []
        for key, value in dict(executor=executor, task_manager=None, app=SimpleNamespace(tr=lambda s: s),
                               config={'gui_title': 'ok-sp助手'}, device_manager=MagicMock()).items():
            self.enterContext(patch.object(og, key, value, create=True))
        tasks = [kind(executor=executor, app=None) for kind in (DailyUnifiedTask, TrainingTask, HotelTask, CombatAssist)]
        executor.onetime_tasks, executor.trigger_tasks = tasks[:3], tasks[3:]
        if self._testMethodName in ('test_single_run_stop_settings', 'test_every_settings_page_has_a_way_back'):
            from src.tasks.GatherTask import GatherTask
            from src.tasks.HerdTask import HerdTask
            from src.tasks.WorkshopRouteTask import WorkshopRouteTask
            self.routes = [cls(executor=executor, app=None) for cls in (GatherTask, HerdTask, WorkshopRouteTask)]
            for route in self.routes:
                route.load_config()
                route._enabled = False
            executor.onetime_tasks.extend(self.routes)
        for task in tasks:
            task.load_config()
            task._enabled = False
        self.daily, self.training, self.hotel, self.story = tasks
        from src.tasks.CombatTask import CombatTask
        self.single = CombatTask(executor=executor, app=None)
        self.single.load_config()
        self.single._enabled = False
        executor.onetime_tasks.append(self.single)

        class Window(QWidget):
            def look_paint(self, p):
                p.fillRect(self.rect(), theme.color('window'))
                p.drawPixmap(0, 0, glass.sky(self.width(), self.height(), self.devicePixelRatioF(),
                                             glass.state['set'], glass.dark()))

            def paintEvent(self, _):
                with QPainter(self) as p:
                    self.look_paint(p)

        self.enterContext(patch.object(look, '_log'))
        self.assertTrue(look.install())
        self.win = Window()
        self.win.dock = SimpleNamespace(pages={})
        self.addCleanup(self.win.deleteLater)
        self.addCleanup(clock.settle)
        self.addCleanup(look.uninstall)
        self.addCleanup(self.win.hide)
        self.win.resize(1060, 720)
        self.page = TasksPage(self.win)
        self.addCleanup(self.assertNotIn, self.page._on_task_event, communicate.task._subscribers)
        self.addCleanup(self.page.dispose)
        self.page.setGeometry(self.win.rect())
        self.desk = self.page.desk
        self.win.show()
        self.app.processEvents()
        clock.settle()

    def key_click(self, widget, key):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            self.app.sendEvent(widget, QKeyEvent(kind, key, Qt.NoModifier))

    def pick(self, task):
        self.desk.list.picked.emit(task)
        self.assertIs(self.page.selected_task, task)
        self.assertIs(self.desk.list.chosen, task)

    def click(self, widget, at, *, double=False, release_at=None):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QMouseEvent
        first = QEvent.MouseButtonDblClick if double else QEvent.MouseButtonPress
        end = at if release_at is None else release_at
        for kind, pos, down in ((first, at, Qt.LeftButton), (QEvent.MouseButtonRelease, end, Qt.NoButton)):
            self.app.sendEvent(widget, QMouseEvent(kind, pos, widget.mapToGlobal(pos), Qt.LeftButton, down, Qt.NoModifier))

    @staticmethod
    def minus(tile):
        return tile.icon_box(tile.rect()).center()

    def tab(self, n):
        from PySide6.QtCore import QPointF
        tabs = self.desk.tabs
        self.click(tabs, QPointF((tabs.edges[n] + tabs.edges[n + 1]) / 2, tabs.height() / 2))
        self.assertEqual(tabs.current, n)

    def piece(self):
        job = clock.jobs[0]
        if next(job, job) is job:
            clock.drop(job)

    def full_board(self):
        from importlib import import_module
        from src import task_registry as registry
        from src.daily_flow import extras
        from src.look.today import Today

        executor = self.daily.executor
        for item in registry.TASKS.values():
            module, name = item.entry
            if name in extras.TASKS.values() and name != 'HotelTask':
                task = getattr(import_module(module), name)(executor=executor, app=None)
                task.load_config()
                task._enabled = False
                executor.onetime_tasks.append(task)
        d = self.desk
        d.board.hide()
        d.board = Today(d, self.daily, d.right)
        for tile in d.board.tiles:
            if not tile.plain:
                self.daily.config[tile.key] = True
        d.board.resume()
        d.board.show()
        d.counted()
        d.arrange()
        clock.settle()
        self.assertGreaterEqual(len(d.board.tiles), 16)
        self.assertTrue(all(t.key is not None for t in d.board.tiles))
        return d.board

    def size_window(self, w, h):
        self.win.resize(w, h)
        self.page.setGeometry(self.win.rect())
        self.app.processEvents()
        clock.settle()

    def wheel(self, board, pixels=False, settle=True, angle=-120):
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        at = QPointF(board.rect().center())
        event = QWheelEvent(at, board.mapToGlobal(at), QPoint(0, (55 if angle > 0 else -55) if pixels else 0),
                            QPoint(0, 0 if pixels else angle), Qt.NoButton, Qt.NoModifier,
                            Qt.ScrollUpdate, False)
        self.app.sendEvent(board, event)
        if settle:
            clock.settle()

    def smooth_move(self, b, action):
        tiles = [t for t in b.tiles if t.o.to]
        before = [t.rect().top() for t in tiles]
        action()
        self.assertEqual(before, [t.rect().top() for t in tiles])
        for _ in range(120):
            clock.step(1 / 120)
            after = [t.rect().top() for t in tiles]
            self.assertLess(max(abs(a - z) for a, z in zip(before, after)), 24)
            before = after
        clock.settle()

    def test_daily_board_shrinks_smoothly(self):
        b = self.full_board()
        self.size_window(900, 600)
        clock.settle()
        b.bar.setValue(b.bar.maximum())
        # 首次拿掉会新增一组的名字和一行卡片，再拿掉一整行才会缩短。
        b.change(b.line()[-1])
        clock.settle()
        b.bar.setValue(b.bar.maximum())
        end = b.offset
        for _ in range(b.columns()[0]):
            last = [t for t in b.line() if b.picked(t)][-1]
            self.smooth_move(b, lambda: b.change(last))
            if b.offset < end:
                break
        self.assertLess(b.offset, end)
        self.assertEqual(b.offset, b.bar.maximum())

    def test_daily_board_scroll_while_sheet_closes(self):
        b = self.full_board()
        self.size_window(900, 600)
        clock.settle()
        from src.look.desk import Sheet
        self.desk.sheet = Sheet(self.desk, b, next(t for t in b.tiles if not t.keys), 0)
        clock.settle()
        sheet = self.desk.sheet
        area = sheet.geometry().intersected(sheet.host.rect())
        self.wheel(b, settle=False)
        for frame in range(24):
            clock.step(1 / 60)
            image = sheet.host.grab(area).toImage()
            black = sum(image.pixelColor(x, y).lightness() < 3
                        for x in range(0, image.width(), 10) for y in range(0, image.height(), 10))
            self.assertLess(black, 10, frame)
        clock.settle()
        self.assertGreater(b.offset, 0)
        self.assertIsNone(self.desk.sheet)

    def test_scrolling_sheet_closes_in_place(self):
        b = self.full_board()
        # 留三项在下面，否则宽窗口恰好放得下整个清单。
        for tile in [t for t in b.line() if not t.keys][:3]:
            b.change(tile)
        clock.settle()
        for size in ((900, 600), (1200, 672)):
            self.shell_size(*size)
            for direction in (1, -1):
                for action in ('wheel', 'touchpad', 'bar-wheel', 'track', 'drag', 'esc', 'empty',
                               'press', 'run', 'resize', 'page'):
                    with self.subTest(size=size, direction=direction, action=action):
                        self.check_sheet_scroll(b, direction, action)
                        if action == 'run':
                            b.follow(False)
                        elif action == 'resize':
                            self.shell_size(*size)
                        elif action == 'page':
                            self.desk.visit('日常')
                            clock.settle()
                            b = self.desk.board
                        clock.settle()

    def test_helpers_sheet_closes_in_place(self):
        self.helpers()
        for action in ('wheel', 'drag', 'page'):
            with self.subTest(action=action):
                self.check_sheet_scroll(self.desk.shelf, 1, action)

    def check_sheet_scroll(self, b, direction, action):
        from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
        from PySide6.QtGui import QMouseEvent

        bar = b.bar
        limit = bar.maximum()
        self.assertGreater(limit, 0)
        start = 0 if direction > 0 else limit
        bar.setValue(start)
        visible = [t for t in b.tiles if QRectF(b.rect()).contains(t.rect())]
        if b is self.desk.shelf:
            # 辅助卡片平时直接进完整设置。用同一入口挂上真小窗，检查共用的滚动行为。
            self.desk.open_sheet(b, visible[0], 0)
        else:
            from src.look.desk import Sheet
            self.desk.sheet = Sheet(self.desk, b, visible[0], 0)
        clock.settle()
        sheet = self.desk.sheet
        self.assertTrue(sheet.on and sheet.ready)
        self.assertEqual(b.offset, start)
        anchor = sheet.small()

        def mouse(kind, at):
            button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
            buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
            self.app.sendEvent(bar, QMouseEvent(kind, at, bar.mapToGlobal(at), button, buttons, Qt.NoModifier))

        if action == 'esc':
            self.key_click(b, Qt.Key_Escape)
        elif action == 'empty':
            self.click(b, QPointF(2, 2))
        if action in ('esc', 'empty'):
            self.assertFalse(sheet.on)

        if action == 'drag':
            at = QPointF(4, 18 if direction > 0 else bar.height() - 18)
            end = QPointF(4, bar.height() - at.y())
            mouse(QEvent.MouseButtonPress, at)
            self.assertTrue(bar.isSliderDown())
            mouse(QEvent.MouseMove, end)
            target = limit - start
        elif action == 'track':
            from PySide6.QtWidgets import QStyle, QStyleOptionSlider
            option = QStyleOptionSlider()
            bar.initStyleOption(option)
            groove = bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarGroove, bar)
            self.click(bar, QPointF(4, groove.bottom() if direction > 0 else groove.top()))
            target = limit - start
        else:
            pixels = action == 'touchpad'
            for _ in range(2):
                self.wheel(bar if action == 'bar-wheel' else b, pixels, False, -120 * direction)
            target = start + direction * min(limit, 2 * (55 if pixels else b.step))
        self.assertFalse(sheet.on)
        self.assertTrue(sheet.ready)
        self.assertEqual(b.waiting, target)
        if action == 'press':
            self.click(b, QPointF(2, 2))
            target = start
        elif action == 'run':
            b.follow(True)
            target = 0
        elif action in ('page', 'resize'):
            if action == 'page':
                self.desk.visit('路线')
            else:
                self.win.resize(1200, 1000)
                self.page.setGeometry(self.win.rect())
            self.assertFalse(sheet.ready)
            self.assertFalse(b.sheets)
            self.assertIsNone(b.waiting)
            self.assertEqual(b.offset, start if action == 'page' else 0)
            clock.settle()
            return

        for frame in range(30):
            if not sheet.ready:
                break
            self.assertEqual(b.offset, start, frame)
            self.assertEqual(bar.value(), start, frame)
            self.assertEqual(sheet.small(), anchor, frame)
            clock.step(1 / 60)
        self.assertFalse(sheet.ready)
        self.assertFalse(b.sheets)
        self.assertIsNone(b.waiting)
        if action == 'drag':
            self.assertTrue(bar.isSliderDown())
            mouse(QEvent.MouseButtonRelease, end)
        for _ in range(30):
            before = b.offset
            clock.step(1 / 60)
            self.assertGreaterEqual((target - start) * (b.offset - before), 0)
            self.assertEqual(bar.value(), round(b.offset))
        clock.settle()
        self.assertEqual(b.offset, target)
        self.assertEqual(bar.value(), target)

    def test_short_daily_board_wheel_and_touchpad(self):
        from PySide6.QtCore import QRectF
        b = self.full_board()
        for size in ((1200, 672), (900, 600)):
            self.size_window(*size)
            for pixels in (False, True):
                with self.subTest(size=size, pixels=pixels):
                    b.bar.setValue(0)
                    clock.settle()
                    visible = [t for t in b.tiles if t.o.to]
                    self.assertEqual(min(t.rect().top() for t in visible), b.TOP)
                    reached = set()
                    for _ in range(24):
                        for t in visible:
                            if QRectF(b.rect()).contains(t.rect()):
                                self.assertIs(b.hit(t.rect().center()), t)
                                reached.add(t)
                        before = visible[0].rect().top()
                        self.wheel(b, pixels)
                        if visible[0].rect().top() == before:
                            break
                    self.assertEqual(reached, set(visible))
                    self.assertLessEqual(max(t.rect().bottom() for t in visible), b.height() - b.TOP)
                    self.assertNotIn(b.scroll, clock.moving)
        self.size_window(1200, 1000)
        self.assertEqual(b.offset, 0)

    def test_scrolled_daily_board_progress_and_click(self):
        from PySide6.QtCore import QRect
        from ok.ui.qt.common.config import cfg
        from ok.ui.qt.kit import theme
        from src.look import glass, style
        self.enterContext(patch.object(cfg, 'save'))
        self.enterContext(patch.object(cfg, 'theme_mode', cfg.theme_mode))
        self.enterContext(patch.dict(glass.state, saved=None))
        self.addCleanup(theme.set_theme, theme.mode)
        b = self.full_board()
        self.size_window(900, 600)
        self.progress()
        for name, color, dark in glass.SETS:
            with self.subTest(theme=name):
                style.choose(color, dark)
                b.bar.setValue(0)
                clock.settle()
                self.assertEqual(b.offset, 0)
                area = QRect(0, 0, self.win.width(), b.y())
                header = self.win.grab(area).toImage()
                b.bar.setValue(b.bar.maximum())
                self.assertEqual(header, self.win.grab(area).toImage())
                tile = next(t for t in b.tiles if t.key == '自动悬赏')
                was = b.picked(tile)
                self.click(b, self.minus(tile))
                clock.settle()
                self.assertNotEqual(was, b.picked(tile))
                self.assertTrue(self.desk.tabs.isHidden())
                b.show_only(True)
                clock.settle()
                self.assertEqual(b.offset, 0)

    def test_daily_board_fit_and_focus(self):
        from PySide6.QtCore import QRectF, Qt
        b = self.desk.board
        self.size_window(1200, 800)
        clock.settle()
        before = b.grab().toImage()
        self.wheel(b)
        self.assertEqual(before, b.grab().toImage())
        self.size_window(900, 600)
        clock.settle()
        for key in (Qt.Key_Right, Qt.Key_Left):
            for _ in b.tiles:
                self.key_click(b, key)
                clock.settle()
                self.assertTrue(QRectF(b.rect()).contains(b.focus.rect()))

    def test_daily_board_drag_at_edges(self):
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        b = self.full_board()
        self.size_window(900, 600)
        clock.settle()

        def mouse(kind, at):
            moving = kind == QEvent.MouseMove
            self.app.sendEvent(b, QMouseEvent(kind, at, b.mapToGlobal(at),
                               Qt.NoButton if moving else Qt.LeftButton,
                               Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton, Qt.NoModifier))

        first, *_, last = [t for t in b.line() if b.picked(t)]
        order = list(b.order)
        mouse(QEvent.MouseButtonPress, first.rect().center())
        mouse(QEvent.MouseMove, QPointF(first.rect().center().x(), b.height() - 2))
        clock.settle()
        self.assertEqual(b.offset, b.bar.maximum())
        self.assertGreater(b.offset, 0)
        self.key_click(b, Qt.Key_Escape)
        clock.settle()
        self.assertEqual(b.order, order)
        self.assertEqual(b.offset, 0)
        b.bar.setValue(b.bar.maximum())
        mouse(QEvent.MouseButtonPress, self.minus(last))
        at = QPointF(self.minus(first).x(), 2)
        mouse(QEvent.MouseMove, at)
        clock.settle()
        mouse(QEvent.MouseButtonRelease, at)
        clock.settle()
        self.assertEqual(b.offset, 0)
        self.assertEqual(last.no, 1)
        self.assertEqual(b.order[0], last.key)
        self.assertIsNone(b.held)
        self.assertTrue(b.picked(last))

    def test_daily_board_partial_sheet_and_return(self):
        from PySide6.QtCore import QRectF
        b = self.full_board()
        self.size_window(900, 600)
        clock.settle()
        tile = next(t for t in b.tiles if t.key == '希尔伯特旅馆')
        b.bar.setValue(round(tile.slot[1] - b.height() + 24))
        self.assertGreater(tile.rect().bottom(), b.height())
        def opening():
            b.open(tile)
            self.assertIsNone(self.desk.sheet)

        self.smooth_move(b, opening)
        self.assertTrue(QRectF(b.rect()).contains(tile.rect()))
        clock.settle()
        position = tile.rect()
        self.assertIsNone(self.desk.sheet)
        clock.settle()
        self.desk.fold()
        clock.settle()
        self.assertEqual(tile.rect(), position)

    def test_daily_schedule_opens_only_on_daily_page(self):
        self.pick(self.daily)
        clock.settle()
        button = self.desk.schedule
        self.assertTrue(button.isVisible())
        self.assertFalse(button.geometry().intersects(self.desk.go.geometry()))
        for at, label in (('05:00', '定时已开'), ('', '定时任务')):
            self.desk.timed(SimpleNamespace(at=at, repair=False))
            clock.settle()
            self.assertEqual(button.accessibleName(), label)
        with patch('src.daily_timer_ui.show_settings') as show:
            button.click()
            show.assert_called_once_with(self.desk, self.desk.timed)
        from ok import og
        d = self.desk
        with (patch.object(og, 'my_app', MagicMock(last=True), create=True) as app,
              patch.object(d, 'open_resume_preview') as resume):
            for name, action in (('恢复预览', resume), ('详细结果', app.show_last)):
                d.dots.click()
                clock.settle()
                labels = [label for label, _ in d.menu.items]
                self.assertNotIn('时间上限和报告', labels)
                d.menu._choose(labels.index(name))
                clock.settle()
                action.assert_called_once_with()
        self.pick(self.training)
        self.assertTrue(button.isHidden())

    def test_heading_and_buttons_lead_and_only_the_last_click_builds(self):
        from src.look import desk
        d = self.desk
        old = d.list.a.x
        with patch.object(desk, 'Field', wraps=desk.Field) as field:
            self.pick(self.story)
            self.assertTrue(d.power.isVisible() and d.go.isHidden())
            self.pick(self.training)
            self.assertTrue(d.go.isVisible() and d.power.isHidden())
            self.pick(self.hotel)
            self.assertEqual(d.title.now, '希尔伯特旅馆')
            self.assertEqual(d.sub.now, desk.summary(self.hotel))
            self.assertEqual(len(clock.jobs), 1)
            self.assertFalse(field.called)
            clock.step(1 / 60)
            self.assertNotEqual(d.list.a.x, old)
            self.assertTrue(.4 < d.title.move.x < 1)
            self.assertTrue(0 < d.stage.out.x < 1)
            self.assertGreaterEqual(d.stage.y(), 75)
            pieces = 0
            while clock.jobs:
                count = field.call_count
                self.assertFalse(d.stage.springs)
                self.piece()
                self.assertLessEqual(field.call_count - count, 1)
                pieces += 1
            self.assertGreater(pieces, field.call_count + 2)
            self.assertGreater(field.call_count, 1)
            self.assertTrue(all(call.args[0] is self.hotel for call in field.call_args_list))
            self.assertTrue(d.stage.springs)
        clock.settle()
        self.assertIs(d.cards.body.task, self.hotel)

    def test_hotel_advanced_groups_match_live_card_and_combat_settings(self):
        from src.look.advanced import sections
        from src.look.desk_meta import regular
        grouped = {}
        for name, task, keys in sections('旅馆', {'HotelTask': self.hotel}):
            self.assertIs(task, self.hotel)
            grouped[name] = keys
        self.assertEqual(grouped['选人和登记'], ['旅馆自动选人', '旅馆目标阵容', '配队推荐', '选人后自动登记'])
        self.assertEqual(grouped['选牌和支援'], ['旅馆智能选卡', '自动刷新三选一', '伤害类型偏向', '优先牌名',
                                                '自动放支援技', '支援技顺序'])
        actual = [key for keys in grouped.values() for key in keys]
        self.assertFalse(set(actual).intersection(regular(self.hotel)))
        self.assertCountEqual(actual + regular(self.hotel), [
            *[k for k in self.hotel.default_config if not k.startswith('_') and k not in ('高级设置', 'X（降低档数）')],
            '配队推荐'])

    def test_replacing_a_partial_page_and_rolling_back_cancel_work(self):
        from shiboken6 import isValid
        d = self.desk
        self.pick(self.training)
        while not d.making:
            self.piece()
        self.piece()
        partial = d.making
        self.pick(self.hotel)
        self.app.sendPostedEvents(None, 52)
        self.assertFalse(isValid(partial))
        clock.settle()
        self.assertIs(d.cards.body.task, self.hotel)
        self.pick(self.training)
        look.uninstall()
        self.assertFalse(clock.jobs)
        self.assertTrue(self.page.timer.isActive())

    def test_roam_sheet_shows_only_topup_and_its_enabled_options(self):
        from src.daily_flow import roam_topup as top
        self.pick(self.daily)
        clock.settle()
        board = self.desk.board
        board.open(next(t for t in board.tiles if t.key == '城中漫游/足迹'))
        self.assertIsNone(self.desk.came)       # 平时只有一条，开小窗，不进整页
        sheet = self.desk.sheet
        self.assertEqual([v % 4 for v in sheet.geometry().getRect()], [0] * 4)      # 放大 125%～175% 也落在整像素上，边上不留线
        for enabled in (False, True, False):
            sheet.fields[0].control.setChecked(enabled)
            clock.settle()
            self.assertEqual([f.key for f in sheet.fields], list(top.DEFAULTS) if enabled else [top.ENABLED_KEY])
            for field in sheet.fields:
                self.assertEqual((field.name, field.text), (field.key, top.DESCRIPTIONS[field.key]))
                self.assertTrue(field.parts().get('text'))

    def test_every_manual_task_opens(self):
        """左边能点的手动任务都点一遍，各自只显示自己的设置。"""
        from importlib import import_module
        from src import task_registry as registry
        self.enterContext(patch.object(clock, 'timer', MagicMock()))        # 手拨时钟时没有真的计时器
        for item in registry.TASKS.values():
            if item.kind != registry.MANUAL:
                continue
            with self.subTest(item.name):
                module, name = item.entry
                task = getattr(import_module(module), name)(executor=self.daily.executor, app=None)
                task.load_config()
                task._enabled = False
                self.pick(task)
                while clock.jobs:
                    clock.settle()
                clock.settle()
                self.assertEqual(self.desk.daily, name == 'DailyUnifiedTask')
                if not self.desk.daily:
                    keys = [f.key for f in self.desk.cards.body.fields]
                    self.assertEqual(bool(keys), name != 'CombatTask')
                    self.assertLessEqual(set(keys), {*task.config, *task.config_type})
                    self.assertNotIn('允许自动修改小地图锁定', keys)
                    self.assertNotIn('总超时（秒）', keys)
                    self.assertFalse(set(keys).intersection(('技能 E', '大招 Q', '左键长按普攻')))

    def test_weekly_review_page_shows_its_own_settings(self):
        from src.daily_flow import consumption_plan as cp
        from src.daily_flow.modules import weekly_review_runner
        from src.tasks.WeeklyReviewTask import WeeklyReviewTask
        task = WeeklyReviewTask(executor=self.daily.executor, app=None)
        task.load_config()
        task._enabled = False
        task.config[cp.WEEK_MODE_KEY] = cp.MODE_COUNT
        self.pick(task)
        clock.settle()
        self.assertEqual(self.desk.words, ['设置', '本次进度'])
        from src.look.weekly import Allocation
        fields = self.desk.cards.body.fields
        panel, = [field for field in fields if isinstance(field, Allocation)]
        self.assertLessEqual({cp.WEEK_MODE_KEY, weekly_review_runner.STAGE_KEY}, {f.key for f in fields})
        # 两关仍是原生次数控件，现在同属一块分配面板。
        self.assertEqual([f.key for f in panel.fields], list(cp.WEEK_COUNT_KEYS.values()))
        self.assertTrue(all(f.control.isVisibleTo(self.desk.cards.body) for f in panel.fields))
        for field in panel.fields:
            field.control.turn(1)
            self.assertEqual(task.config[field.key], 1)
        self.assertEqual(panel.cost, '最多 120 精力')

    def test_recent_pages_refresh_settings_and_daily_choices(self):
        d, board = self.desk, self.desk.board
        self.pick(self.hotel)
        clock.settle()
        cards = d.cards
        field = next(f for f in cards.body.fields if f.key == '自动领取宝箱奖励')
        self.pick(self.training)
        clock.settle()
        self.hotel.config[field.key] = True
        self.pick(self.hotel)
        clock.settle()
        self.assertIs(d.cards, cards)
        self.assertIn(field, d.cards.body.fields)
        self.assertTrue(field.control.isChecked())
        self.assertIn('领奖倍率', [f.key for f in d.cards.body.fields])
        self.daily.config['邮件'] = False
        self.pick(self.daily)
        clock.settle()
        self.assertIs(d.board, board)
        mail = next(t for t in board.tiles if t.key == '邮件')
        self.assertEqual(mail.on.x, 0)
        self.assertTrue(d.tabs.isHidden())
        self.assertEqual(sum(board.picked(t) for t in board.tiles), 5)

    # 提示条单独读取系统动画开关，确保点击时它还在收起。
    @patch('src.look.popups.animations', lambda: True)
    def test_idle_settings_clear_daily_buttons_in_window_buffer(self):
        from PySide6.QtCore import QEvent, QPoint, QRect, QRectF
        from PySide6.QtWidgets import QStackedWidget
        from ok.ui.qt.common.config import cfg
        from ok.ui.qt.kit import theme
        from ok.ui.qt.kit.feedback import show_toast, toast_host
        from src.look import glass, style
        from src.tasks.ActivityTask import CoffeeIdleTask

        self.enterContext(patch.object(cfg, 'save'))
        self.enterContext(patch.object(cfg, 'theme_mode', cfg.theme_mode))
        self.enterContext(patch.dict(glass.state, saved=None))
        self.addCleanup(theme.set_theme, theme.mode)
        d, win = self.desk, self.win
        win.stack = QStackedWidget(win)
        win.stack.hide()
        toast_host(win).top_margin = 56
        self.pick(self.hotel)
        clock.settle()
        idle = CoffeeIdleTask(executor=self.daily.executor, app=None)
        idle.load_config()
        idle._enabled = False
        self.daily.executor.onetime_tasks.append(idle)
        d.rebuild()
        self.pick(self.daily)
        clock.settle()
        tile = next(t for t in d.board.tiles if t.task is self.hotel)
        buttons = d.schedule, d.go

        def pixels():
            self.app.processEvents()
            # QWidget.grab 会重画，读不到窗口里上一次留下的像素。
            frame = win.screen().grabWindow(win.winId()).toImage()
            scale = win.devicePixelRatioF()
            area = QRectF(strip.topLeft() * scale, strip.size() * scale).toAlignedRect()
            if not frame.rect().contains(area):
                # 离屏窗口在高分屏上可能只返回左上角，改读屏幕中的窗口范围。
                pos = win.mapToGlobal(QPoint())
                frame = win.screen().grabWindow(0, pos.x(), pos.y(), win.width(), win.height()).toImage()
            self.assertTrue(frame.rect().contains(area))
            return frame.copy(area)

        for name, color, dark in glass.SETS:
            style.choose(color, dark)
            for size in (1200, 800), (900, 560):
                with self.subTest(name=name, size=size):
                    win.resize(*size)
                    self.page.setGeometry(win.rect().adjusted(100, 60, 0, 0))
                    self.app.processEvents()
                    clock.settle()
                    strip = QRect(d.right.mapTo(win, QPoint()), d.right.size())
                    strip.setHeight(d.board.y())  # 标题下方的卡片会为弹窗自动滚动
                    strip.adjust(0, 0, -14, 0)  # 不比较窗口右边缘的淡出带
                    d.board.reveal(tile)
                    clock.settle()
                    d.board.setFocus()  # 保持两次截图的键盘焦点一致
                    original = pixels()
                    positions = [b.geometry() for b in buttons]
                    self.assertTrue(all(b.isVisible() for b in buttons))
                    self.app.processEvents()
                    # 收起提示条时会拍下标题栏。此时点「全部设置」，旧图不能盖住新标题。
                    toast = show_toast(win, '操作完成', title='提示', duration=0)
                    clock.settle()
                    toast.close()
                    self.app.sendPostedEvents(None, QEvent.DeferredDelete)
                    overlay = toast_host(win).twin
                    self.assertTrue(overlay.moving)
                    d.board.open(tile)
                    clock.step(.12)
                    self.assertTrue(d.stage.isVisible())
                    for moving in (True, False):
                        if not moving:
                            clock.settle()
                        actual = pixels()
                        self.assertTrue(all(b.isHidden() for b in buttons))
                        self.assertTrue(d.back.isVisible())
                        self.assertNotEqual(original, actual)
                        if moving:
                            overlay.live()  # 同一帧只去掉提示条的背景，保留提示文字
                        win.update(strip)
                        self.assertEqual(actual, pixels(), f'展开中={moving}')
                    d.back.click()
                    clock.settle()
                    self.assertTrue(all(b.isVisible() for b in buttons))
                    self.assertEqual(positions, [b.geometry() for b in buttons])
                    d.board.setFocus()
                    self.assertEqual(original, pixels())

    def test_multi_selection_keeps_original_values_in_option_order(self):
        from src.look.controls import Field
        spec = {'type': 'multi_selection', 'options': [4, '1', 1]}
        task = SimpleNamespace(config={'选项': []}, default_config={'选项': []}, config_type={'选项': spec})
        field = Field(task, '选项', parent=self.win)
        field.control.changed.emit(['1', '4'])
        self.assertEqual(task.config['选项'], [4, '1', 1])

    def test_list_editors_keep_names_and_modify_button_on_one_line(self):
        from src.daily_flow.modules import gift_plan as gift
        from src.daily_flow.modules import training_queue as queue
        from src.look.controls import Field

        board = self.desk.board
        tile = next(t for t in board.tiles if t.key == gift.ENABLED)
        tile.task.config[gift.ENABLED] = True
        board.open(tile)
        clock.settle()
        self.assertIsNone(self.desk.sheet)
        clock.settle()
        fields = {f.key: f for f in self.desk.cards.body.fields}
        names = ['阿斯特丽德', '馨西亚二世', '咯噔队长', '汀思黎']
        from src.look.advanced import Group, sections
        self.assertNotIn(gift.SKIP, fields)
        _, owner, keys = next(row for row in sections('日常', {'DailyUnifiedTask': self.daily}) if gift.SKIP in row[2])
        group = Group(owner, keys, lambda _: None, self.win)
        group.show()
        for key in (gift.ONLY, gift.SKIP):
            if key == gift.SKIP:
                fields = {f.key: f for f in group.fields}
            field = fields[key]
            editor = field.editor
            editor.options_available = names
            for count in (1, 4):
                editor._list_modified(names[:count])
                for size in ((1200, 800), (900, 560), (1600, 1000)):
                    with self.subTest(key=key, count=count, size=size):
                        self.win.resize(*size)
                        self.page.setGeometry(self.win.rect().adjusted(100, 60, 0, 0))
                        group.resize(self.win.width() - 320, group.height())
                        self.app.processEvents()
                        clock.settle()
                        label, button = editor.list_label, editor.modify_button
                        self.assertGreaterEqual(label.width(), label.fontMetrics().horizontalAdvance(names[0]))
                        self.assertGreaterEqual(button.width(), button.sizeHint().width())
                        self.assertEqual(button.mapTo(field, button.rect().topRight()).x(),
                                         fields[gift.ANY if key == gift.SKIP else gift.BUY].control.geometry().right())
                        self.assertFalse(label.wordWrap())
                        self.assertTrue(label.text().startswith(names[0]))
                        self.assertTrue(label.text().endswith((names[count - 1], '…')))
        row = Field(self.training, queue.QUEUE, parent=self.win)
        row.resize(440, 76)
        row.show()
        item = next(iter(queue.OPTIONS))
        row.editor._list_modified([item] * 4)
        self.app.processEvents()
        self.assertTrue(row.editor.list_label.text().endswith('…'))
        self.assertEqual(self.training.config[queue.QUEUE], [item] * 4)

    def test_daily_full_settings_only_control_an_existing_run(self):
        from src.look.desk import base
        d, daily = self.desk, self.daily
        buttons = d.go, d.dots, d.schedule
        start = self.enterContext(patch.object(base, 'start_task'))
        stop = self.enterContext(patch.object(base, 'stop_task'))
        for key in ('希尔伯特旅馆', '自动历练'):
            with self.subTest(key=key):
                positions = [b.geometry() for b in buttons]
                d.board.open(next(t for t in d.board.tiles if t.key == key))
                clock.settle()
                self.assertIsNone(d.sheet)
                self.assertTrue(d.go.isHidden())
                clock.settle()
                d.refresh()
                self.assertTrue(d.back.isVisible())
                self.assertTrue(d.go.isHidden())
                d.go.click()
                start.assert_not_called()

                daily._enabled = daily.running = True
                daily._paused = False
                d.refresh()
                self.assertTrue(d.go.isVisible())
                self.assertEqual(d.go.accessibleName(), '停止')
                d.go.click()
                stop.assert_called_once_with(daily)
                daily._paused = True
                d.refresh()
                self.assertTrue(d.go.isVisible())
                self.assertEqual(d.go.accessibleName(), '继续')
                d.go.click()
                start.assert_called_once_with(daily, d)
                start.reset_mock()
                stop.reset_mock()
                daily._enabled = daily.running = daily._paused = False
                d.go.click()  # 日常刚结束，按钮还没刷新
                start.assert_not_called()
                self.assertTrue(d.go.isHidden())
                d.list.play.emit(self.training)  # 左边列表里的小三角照旧能开始
                start.assert_called_once_with(self.training, d)
                start.reset_mock()
                d.back.click()
                clock.settle()
                self.assertTrue(d.go.isVisible())
                self.assertEqual(d.go.accessibleName(), '运行')
                self.assertEqual(positions, [b.geometry() for b in buttons])

    def test_daily_hotel_lead_is_the_same_setting(self):
        board = self.desk.board
        tile = next(t for t in board.tiles if t.key == '希尔伯特旅馆')
        for keys in (tile.keys, tile.every):
            self.assertIn('主 C', keys)
            self.assertNotIn('旅馆自动选人', keys)
        board.open(tile)
        field = next(f for f in self.desk.cards.body.fields if f.key == '主 C')
        field.control.picked.emit(field.choices.index('侦探'))
        self.assertEqual(self.hotel.config['主 C'], '侦探')
        self.desk.close_sheet(True)
        self.pick(self.hotel)
        clock.settle()
        keys = [f.key for f in self.desk.cards.body.fields]
        self.assertIn('主 C', keys)
        self.assertNotIn('旅馆自动选人', keys)

    def test_daily_training_goal_in_quick_and_full_settings(self):
        from src.daily_flow import consumption_plan as cp
        from src.look import desk
        self.daily.config['自动历练'] = True
        tile = next(t for t in self.desk.board.tiles if t.key == '自动历练')
        # 没有授权就不会打：卡片要写明，小窗里直接能打开，不用进「全部设置」找。
        self.assertIn('选花多少精力', tile.words())
        self.desk.board.open(tile)
        field = self.desk.cards.body.fields[0]
        field.control.picked.emit(field.choices.index(cp.MODE_ALL))
        self.assertIs(self.daily.config[cp.ALLOW], True)
        self.desk.close_sheet(True)
        self.assertIn('按培养目标', tile.words())
        self.daily.config[cp.ALLOW] = False
        self.assertIs(self.daily.config[cp.ONLY], True)
        from src import daily_extended_ui
        from src.look.advanced import sections
        advanced = [k for _, task, group in sections('日常', {'DailyUnifiedTask': self.daily})
                    if task is self.daily for k in group]
        self.assertIn(cp.ONLY, advanced)
        self.assertIn(cp.TRAIN_PREVIEW_KEY, advanced)
        for keys in (tile.keys, tile.every):
            shown = daily_extended_ui.sheet_field_keys(self.daily, desk.shown(self.daily, keys))
            self.assertIn(cp.GOAL, shown)
            self.assertNotIn(cp.ONLY, shown)
            self.assertNotIn(cp.ALLOW, shown)
        self.assertIs(self.daily.config[cp.ALLOW], False)

    def test_cached_settings_add_or_remove_only_the_dependent_row(self):
        d = self.desk
        self.pick(self.training)
        clock.settle()
        body = d.cards.body
        kept = body.fields[0]
        for on in (False, True):
            self.pick(self.hotel)
            clock.settle()
            self.training.config['按培养目标选副本'] = on
            self.pick(self.training)
            clock.settle()
            self.assertIs(d.cards.body, body)
            self.assertIs(body.fields[0], kept)
            self.assertEqual('仅显示当前危情等级所需材料' in [f.key for f in body.fields], on)

    def test_scrolling_or_editing_discards_the_old_picture(self):
        d = self.desk
        self.pick(self.training)
        clock.settle()
        self.assertIsNotNone(d.stage.last)
        d.cards.verticalScrollBar().setValue(24)
        self.assertIsNone(d.stage.last)
        self.pick(self.hotel)
        clock.settle()
        self.assertIsNotNone(d.stage.last)
        next(f for f in d.cards.body.fields if f.key == '自动领取宝箱奖励').control.click()
        self.assertIsNone(d.stage.last)

    def test_only_a_few_pages_without_running_timers_are_kept(self):
        from PySide6.QtCore import QTimer
        d = self.desk
        timer = QTimer(d.board, interval=10000)
        timer.start()
        self.pick(self.training)
        clock.settle()
        self.assertNotIn(self.daily, d.cache)
        for task in (self.hotel, self.story, self.daily, self.training):
            self.pick(task)
            clock.settle()
            self.assertLessEqual(len(d.cache), 3)
            self.assertTrue(all(v.isHidden() for v in d.cache.values()))

    def progress(self):
        self.desk.task.info['结果'] = '已完成'
        self.desk.refresh()
        clock.settle()

    def check_turn(self, n):
        from PySide6.QtCore import QPoint, QRect
        d, stage = self.desk, self.desk.stage
        thumb = d.tabs.a.x
        self.tab(n)
        self.assertTrue(stage.isVisible())
        self.assertGreater(stage.y(), d.tabs.geometry().bottom())
        self.assertTrue(d.tabs.ink.drops)
        clock.step(1 / 60)
        self.assertNotEqual(d.tabs.a.x, thumb)
        self.assertNotEqual(d.tabs.a.x, d.tabs.a.to)
        clock.toil(float('inf'))
        self.assertTrue(stage.springs)
        area = QRect(stage.mapTo(self.win, QPoint()), stage.size())
        last = None
        for _ in range(60):
            clock.step(1 / 60)
            frame = self.win.grab(area).toImage()
            if stage.isHidden():
                self.assertEqual(last, frame)
                break
            last = frame
        else:
            self.fail('一秒后还没有交还页面')
        clock.settle()

    def test_progress_keeps_the_tabs_live_and_hands_over_the_exact_last_frame(self):
        from ok.ui.qt.common.config import cfg
        from ok.ui.qt.kit import theme
        from src.look import glass, style
        self.enterContext(patch.object(cfg, 'save'))
        self.enterContext(patch.object(cfg, 'theme_mode', cfg.theme_mode))
        self.enterContext(patch.dict(glass.state, saved=None))
        self.addCleanup(theme.set_theme, theme.mode)
        for name, color, dark in glass.SETS:
            with self.subTest(name=name):
                style.choose(color, dark)
                self.pick(self.daily)
                clock.settle()
                self.progress()
                self.assertTrue(self.desk.tabs.isHidden())
                self.assertTrue(self.desk.board.isVisible())
                self.pick(self.hotel)
                clock.settle()
                self.progress()
                for n in (1, 0):
                    self.check_turn(n)

    def test_quick_turns_and_a_click_on_a_returning_tile(self):
        d = self.desk
        self.progress()
        for task in (self.hotel, self.daily, self.hotel, self.daily):
            self.pick(task)
            clock.toil(float('inf'))
            for _ in range(4):
                clock.step(1 / 60)
            self.assertTrue(d.stage.isVisible())
            self.assertEqual(d.board is not None, task is self.daily)
        board = d.board
        self.assertTrue(board.only)
        self.assertEqual(board.count.x, 1)
        for t in board.tiles:
            self.assertEqual(t.o.x, 1)
            self.assertEqual(t.m.x, int(board.picked(t)))
            if board.picked(t):
                self.assertEqual((t.x.x, t.y.x), t.slot)
        tile = next(t for t in board.tiles if t.key == '邮件')
        self.click(board, self.minus(tile))
        self.assertFalse(board.picked(tile))
        self.assertTrue(d.stage.isHidden())
        clock.settle()
        self.assertEqual(tile.m.x, 0)
        self.assertTrue(d.tabs.isHidden())

    def test_settings_can_turn_back_mid_frame_and_accept_an_edit(self):
        d = self.desk
        self.pick(self.hotel)
        clock.settle()
        self.progress()
        self.tab(1)
        for n in (0, 1, 0):
            clock.toil(float('inf'))
            for _ in range(4):
                clock.step(1 / 60)
            before = d.stage.grab().toImage()
            self.tab(n)
            self.assertEqual(before, d.stage.grab().toImage())
        field = next(f for f in d.cards.body.fields if f.key == '自动领取宝箱奖励')
        field.control.click()
        self.assertTrue(self.hotel.config[field.key])
        self.assertTrue(d.stage.isHidden())
        clock.settle()
        self.assertTrue(d.cards.isVisible() and d.info.isHidden())

    def test_progress_can_appear_and_disappear_during_a_turn(self):
        d = self.desk
        self.pick(self.hotel)
        clock.toil(float('inf'))
        self.assertTrue(d.stage.isVisible())
        d.task.info['结果'] = '已完成'
        d.refresh()
        self.assertTrue(d.stage.isHidden())
        self.assertTrue(d.tabs.isVisible())
        self.tab(1)
        d.task.info.clear()
        d.refresh()
        clock.settle()
        self.assertTrue(d.tabs.isHidden() and d.info.isHidden() and d.cards.isVisible())
        self.assertEqual(d.cards.y(), 88)
        self.assertFalse(clock.jobs)

    def test_without_animations_the_target_is_ready_in_the_click(self):
        d = self.desk
        self.moves = False
        for task, tabs in ((self.training, (1, 0)), (self.daily, ())):
            self.pick(task)
            self.assertTrue((d.board or d.cards).isVisible())
            self.progress()
            if task is self.daily:
                self.assertTrue(d.tabs.isHidden() and d.stage.isHidden())
                self.assertFalse(clock.jobs or clock.moving)
            for n in tabs:
                self.tab(n)
                self.assertTrue(d.stage.isHidden())
                self.assertFalse(clock.jobs or clock.moving)
                self.assertEqual(d.info.isVisible(), n == len(d.words) - 1)

    def test_trigger_task_help_button_is_not_covered_by_power_toggle(self):
        d = self.desk
        d.show_task(self.story, True)
        clock.settle()
        self.app.processEvents()
        self.assertTrue(d.power.isVisible() and d.dots.isVisible())
        self.assertFalse(d.power.geometry().intersects(d.dots.geometry()))
        self.assertLess(d.dots.geometry().right(), d.power.geometry().left())
        self.assertLessEqual(d.room, d.dots.x())
        self.assertIs(d.right.childAt(d.dots.geometry().center()), d.dots)
        d.dots.click()
        d.menu._choose([name for name, _ in d.menu.items].index('使用说明'))
        clock.settle()
        self.assertIsNotNone(d.note)
        self.assertTrue(d.note.isVisible())
        self.assertIn('剧情和街头', d.note.text.text())
        d.note.close_popover()
        clock.settle()

    def segment(self, bar, index):
        from PySide6.QtCore import QPointF
        self.click(bar, QPointF((bar.edges[index] + bar.edges[index + 1]) / 2, bar.height() / 2))
        clock.settle()
        self.assertEqual(bar.current, index)

    def test_today_keeps_the_groups_below(self):
        """还没加的照原来的分组摆，旅馆、红藤这些单项单独一组在最下面；一组加完了名字收起来，再出来时就在原位。"""
        from src.daily_flow import extras
        b = self.full_board()
        names = [name for name, *_ in b.parts]
        last = next(i for i, name in enumerate(names) if any(t.group == i and t.key in extras.TASKS for t in b.tiles))
        self.assertEqual({t.key for t in b.tiles if t.group == last}, set(extras.TASKS))
        shown = lambda: [name for name, _, seen in b.parts if seen.to]
        self.assertEqual(shown(), [])
        vine, mail = (next(t for t in b.tiles if t.key == key) for key in ('红藤秘弈', '邮件'))
        self.click(b, self.minus(vine))
        self.assertEqual(shown(), [names[last]])
        self.assertEqual(b.parts[last][1].x, b.parts[last][1].to)
        clock.settle()
        self.assertLess(b.parts[last][1].x, vine.slot[1])
        b.reveal(mail)
        clock.settle()
        self.click(b, self.minus(mail))
        clock.settle()
        self.assertEqual(shown(), [names[mail.group], names[last]])
        self.assertLess(mail.slot[1], b.parts[last][1].x)
        for tile in (mail, vine):
            b.reveal(tile)
            clock.settle()
            self.click(b, self.minus(tile))
            clock.settle()
        self.assertEqual(shown(), [])

    def test_daily_only_a_click_inside_the_minus_removes_the_card(self):
        from PySide6.QtCore import QPointF
        d, b = self.desk, self.desk.board
        mail = next(t for t in b.tiles if t.key == '邮件')
        rect, icon = mail.rect(), self.minus(mail)
        before = dict(d.plans.data[d.plans.active])
        # 点已选卡片主体：展开设置，不移除
        self.click(b, rect.center())
        clock.settle()
        self.assertTrue(b.picked(mail))
        self.assertIsNotNone(d.sheet)
        self.assertIs(d.sheet.tile, mail)
        d.close_sheet(True)
        clock.settle()
        # 图标区域外按压/拖出图标释放：不移除
        for start, end in ((icon + QPointF(19, 0), icon + QPointF(21, 0)),
                           (icon + QPointF(21, 0), icon + QPointF(19, 0))):
            with self.subTest(start=start, end=end):
                self.click(b, start, release_at=end)
                self.assertTrue(b.picked(mail))
                self.assertFalse(d.sheet or d.came)
        b.hover(None)
        clock.settle()
        self.assertFalse(mail.action.x)
        self.assertEqual(d.plans.data[d.plans.active], before)
        # 点左侧图标内边缘：移除
        self.click(b, icon + QPointF(19, 19))
        clock.settle()
        self.assertFalse(b.picked(mail))
        # 点未选卡片主体：展开设置，不添加
        self.click(b, mail.rect().center())
        clock.settle()
        self.assertFalse(b.picked(mail))
        self.assertIsNotNone(d.sheet)
        self.assertIs(d.sheet.tile, mail)
        d.close_sheet(True)
        clock.settle()
        # 未选卡片从图标内拖出：不添加、不展开
        icon = self.minus(mail)
        self.click(b, icon + QPointF(10, 0), release_at=icon + QPointF(24, 0))
        clock.settle()
        self.assertFalse(b.picked(mail))
        self.assertFalse(d.sheet or d.came)
        # 点左侧图标：添加
        self.click(b, icon)
        clock.settle()
        self.assertTrue(b.picked(mail))

    def test_daily_cards_moving_into_place_do_not_take_the_click(self):
        b = self.desk.board
        first, second, *_ = [t for t in b.line() if b.picked(t)]
        at = self.minus(first)
        with patch('src.look.today.monotonic', return_value=1.):
            self.click(b, at)
            self.click(b, at, double=True)  # 原卡还没飞走，也不能把它又加回来
            clock.settle()
            self.assertFalse(b.picked(first))
            self.assertIs(b.hit(at), second)
            self.click(b, at)
            self.assertTrue(b.picked(second))
            # 换个位置可以立刻移除，即使此时有另一张卡片从下方经过。
            front, passing, *_ = [t for t in b.tiles if b.picked(t) and t is not second]
            passing.x.jump(front.x.x)
            passing.y.jump(front.y.x)
            passing.dive.jump(.5)
            self.click(b, self.minus(front))
            self.assertTrue(b.picked(passing))
            self.assertFalse(b.picked(front))
            # 未选区原地连点同样防误添加
            clock.settle()
            unpicked = [t for t in b.tiles if not b.picked(t)]
            u1 = unpicked[0]
            b.reveal(u1)
            clock.settle()
            u_at = self.minus(u1)
            self.click(b, u_at)
            self.click(b, u_at, double=True)
            clock.settle()
            self.assertTrue(b.picked(u1))
            if len(unpicked) > 1:
                u2 = unpicked[1]
                if b.hit(u_at) is u2:
                    self.click(b, u_at)
                    self.assertFalse(b.picked(u2))

    def test_today_add_remove_and_sizes(self):
        from src.look.today import TIGHT, LOOSE
        b = self.desk.board
        mail = next(t for t in b.tiles if t.key == '邮件')
        for size in ((1200, 800), (900, 600)):
            self.size_window(*size)
            for on in (False, True):
                b.reveal(mail)
                clock.settle()
                self.click(b, self.minus(mail))
                clock.settle()
                self.assertIs(self.daily.config['邮件'], on)
                self.assertFalse(mail.action.x)
                self.assertEqual(mail.seat[0], int(not on))
                i = int(not on)
                self.assertLessEqual(TIGHT[i], mail.rect().height())
                self.assertLessEqual(mail.rect().height(), LOOSE[i])
                self.assertEqual(mail.rect().top() < b.parts[mail.group][1].x - b.offset, on)

    def test_card_missing_a_choice_still_unticks(self):
        b = self.desk.board
        review = next(t for t in b.tiles if t.name == '重案回顾')
        self.click(b, self.minus(review))       # 点左侧图标加上，还没选花多少精力，设置自己打开
        clock.settle()
        self.desk.fold()
        self.desk.close_sheet()
        clock.settle()
        self.assertTrue(b.picked(review) and review.needs)
        b.reveal(review)
        clock.settle()
        self.click(b, self.minus(review))
        clock.settle()
        self.assertFalse(b.picked(review) or self.desk.came or self.desk.sheet)

    def test_weekly_counts_authorize_only_the_requested_weekly_runs(self):
        from src.daily_flow import consumption_plan as cp
        from src.look.weekly import Allocation
        board = self.desk.board
        tile = next(t for t in board.tiles if t.name == '重案回顾')
        board.open(tile)
        clock.settle()
        panel, = [f for f in self.desk.sheet.fields if isinstance(f, Allocation)]
        self.assertEqual(panel.counts, (0, 0))
        self.assertFalse(board.picked(tile))
        self.assertFalse(cp.weekly_plan(self.daily.config).ok)
        self.assertFalse(self.desk.sheet.once.isEnabled())
        panel.fields[0].control.turn(1)
        clock.settle()
        self.assertTrue(self.desk.sheet.once.isEnabled())
        self.assertEqual(panel.cost, '最多 60 精力')
        first, second = cp.WEEK_COUNT_KEYS
        self.assertEqual(cp.weekly_plan(self.daily.config).allocations, ((first, 1), (second, 0)))
        self.assertFalse(self.daily.config[cp.ALLOW])
        self.assertFalse(board.picked(tile))

    def test_today_energy(self):
        from src.daily_flow import consumption_plan as cp
        b = self.desk.board
        train = next(t for t in b.tiles if t.key == cp.AUTO)
        for i, mode in ((1, cp.MODE_COUNT), (0, cp.MODE_ALL)):
            self.click(b, train.rect().center())
            clock.settle()
            self.assertFalse(b.picked(train))
            body = self.desk.cards.body
            field = body.fields[0]
            self.assertEqual(field.control.accessibleName(), '花多少精力')
            if i:
                self.assertFalse(self.desk.once.isEnabled())
            self.assertNotIn(cp.TRAIN_PREVIEW_KEY, [f.key for f in body.fields])
            field.control.picked.emit(field.choices.index(mode))
            self.assertIs(self.daily.config[cp.ALLOW], True)
            self.assertEqual(self.daily.config[cp.TRAIN_MODE_KEY], mode)
            if mode == cp.MODE_ALL:
                self.assertTrue(self.desk.once.isEnabled())
            if i:
                self.assertIsNotNone(body.plan)
                body.plan.add_button.click()
                clock.settle()
                self.assertTrue(self.desk.once.isEnabled())
                self.assertLess(body.plan.geometry().bottom(), body.fields[body.plan_after].y())
                body.plan.widgets[0]['remove'].click()
                clock.settle()
                self.assertFalse(self.desk.once.isEnabled())
                self.desk.plan_toggle.click()
                clock.settle()
                self.assertTrue(b.picked(train))
                self.desk.fold()
                clock.settle()
                self.click(b, self.minus(train))
                clock.settle()
                self.assertFalse(b.picked(train))

    def test_unified_hover_action_and_body_opens_settings(self):
        b, d = self.desk.board, self.desk
        mail = next(t for t in b.tiles if t.key == '邮件')
        train = next(t for t in b.tiles if t.name == '自动历练')
        self.assertTrue(b.picked(mail))
        self.assertFalse(b.picked(train))
        # 悬停未选卡：左侧显示 + 动作，移到图标上 hot 为 1
        b.hover(train.rect().center())
        clock.settle()
        self.assertEqual(train.action.x, 1)
        self.assertFalse(train.action_picked)
        self.assertEqual(train.hot.x, 0)
        b.hover(self.minus(train))
        clock.settle()
        self.assertEqual(train.hot.x, 1)
        # 悬停已选卡：左侧显示 - 动作，移到图标上 hot 为 1
        b.hover(mail.rect().center())
        clock.settle()
        self.assertEqual(mail.action.x, 1)
        self.assertTrue(mail.action_picked)
        self.assertEqual(mail.hot.x, 0)
        b.hover(self.minus(mail))
        clock.settle()
        self.assertEqual(mail.hot.x, 1)
        # 点未选大卡主体：整页展开且未加入
        self.click(b, train.rect().center())
        clock.settle()
        self.assertIs(d.came, train)
        self.assertFalse(b.picked(train))

    def test_sheet_plan_toggle_beside_once(self):
        b, d = self.desk.board, self.desk
        mail = next(t for t in b.tiles if t.key == '邮件')
        self.assertTrue(b.picked(mail))
        self.click(b, mail.rect().center())
        clock.settle()
        sheet = d.sheet
        self.assertIsNotNone(sheet)
        toggle, once = sheet.plan_toggle, sheet.once
        self.assertIsNotNone(toggle)
        self.assertTrue(toggle.isVisible() and once.isVisible())
        self.assertEqual(toggle.y(), once.y())
        self.assertLess(toggle.width(), once.width())
        self.assertLess(toggle.geometry().right(), once.x())
        self.assertEqual(toggle.say.text, '移出')
        toggle.click()
        clock.settle()
        self.assertIsNone(d.sheet)
        self.assertFalse(b.picked(mail))
        # 再次点未选卡主体打开小窗：按钮变为「加入」
        self.click(b, mail.rect().center())
        clock.settle()
        sheet = d.sheet
        self.assertIsNotNone(sheet)
        self.assertEqual(sheet.plan_toggle.say.text, '加入')
        sheet.plan_toggle.click()
        clock.settle()
        self.assertIsNone(d.sheet)
        self.assertTrue(b.picked(mail))

    def test_unfold_plan_toggle_beside_once_and_esc_returns(self):
        from PySide6.QtCore import Qt
        b, d = self.desk.board, self.desk
        train = next(t for t in b.tiles if t.name == '自动历练')
        self.assertFalse(b.picked(train))
        self.click(b, train.rect().center())
        clock.settle()
        self.assertIs(d.came, train)
        toggle, once, back = d.plan_toggle, d.once, d.back
        self.assertTrue(toggle.isVisible() and once.isVisible() and back.isVisible())
        self.assertLess(toggle.height(), once.height())
        self.assertLess(back.geometry().right(), toggle.x())
        self.assertLess(toggle.geometry().right(), once.x())
        self.assertEqual(toggle.say.text, '加入')
        # 原地点击「加入」，不离开整页
        toggle.click()
        clock.settle()
        self.assertIs(d.came, train)
        self.assertTrue(b.picked(train))
        self.assertEqual(toggle.say.text, '移出')
        # 按 Esc 返回一键日常并保留加入状态
        self.key_click(d.cards, Qt.Key_Escape)
        clock.settle()
        self.assertIsNone(d.came)
        self.assertTrue(b.picked(train))
        # 再进去移出并按 Esc 返回
        self.click(b, train.rect().center())
        clock.settle()
        self.assertEqual(d.plan_toggle.say.text, '移出')
        d.plan_toggle.click()
        clock.settle()
        self.assertFalse(b.picked(train))
        self.assertEqual(d.plan_toggle.say.text, '加入')
        self.key_click(d, Qt.Key_Escape)
        clock.settle()
        self.assertIsNone(d.came)
        self.assertFalse(b.picked(train))

    def test_today_keyboard_space_toggles_and_enter_opens(self):
        from PySide6.QtCore import Qt
        b, d = self.desk.board, self.desk
        mail = next(t for t in b.tiles if t.key == '邮件')
        b.focus = mail
        was = b.picked(mail)
        self.key_click(b, Qt.Key_Space)
        clock.settle()
        self.assertNotEqual(b.picked(mail), was)
        self.key_click(b, Qt.Key_Space)
        clock.settle()
        self.assertEqual(b.picked(mail), was)
        self.key_click(b, Qt.Key_Return)
        clock.settle()
        self.assertIsNotNone(d.sheet)
        self.assertIs(d.sheet.tile, mail)
        d.close_sheet(True)

    def test_plan_row_right_click_opens_menu(self):
        from PySide6.QtCore import QPoint
        d = self.desk
        d.change_plan(d.plans.add, '周末')
        clock.settle()
        first = d.plan_row.buttons[0]
        self.assertEqual(first.name, '日常')
        d.menu = None
        first.customContextMenuRequested.emit(QPoint(10, 10))
        self.assertIsNotNone(d.menu)
        self.assertTrue(d.menu.isVisible())
        d.menu.hide()

    def test_today_progress_and_advice(self):
        from src.daily_flow.contracts import ModuleResult, ModuleStatus
        from tests.test_plain import run_task
        b = self.desk.board
        mail = next(t for t in b.tiles if t.key == '邮件')
        task = run_task()
        self.daily.daily_report, self.daily.daily_round = task.daily_report, task.daily_round
        self.daily.daily_round.plan = ['邮件']
        self.daily.daily_now = ('邮件', 0)
        self.daily.running = True
        b.follow(True)
        self.assertTrue(mail.live and mail.glow.to)
        self.click(b, mail.rect().center())
        self.click(b, self.minus(mail))
        self.assertTrue(b.picked(mail))
        self.daily.running = False
        b.follow(False)
        self.assertFalse(mail.live or mail.glow.to)
        self.assertEqual(mail.kind, 'look')
        self.daily.daily_now = None
        task.daily_report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED))
        b.follow(False)
        self.assertEqual(mail.kind, 'ok')
        self.assertEqual(mail.say.now, '领好了')
        task.daily_report.modules[0].status = ModuleStatus.UNCERTAIN
        b.follow(False)
        clock.settle()
        self.assertEqual(mail.kind, 'look')
        self.assertFalse(mail.keys)
        side = mail.rect().center()
        side.setX(mail.rect().right() - 20)
        self.click(b, side)
        clock.settle()
        self.assertTrue(b.picked(mail))
        self.assertEqual(self.desk.sheet.ask.accessibleName(), '去游戏里看一眼有没有到账。')
        self.desk.close_sheet()
        clock.settle()
        self.click(b, self.minus(mail))
        clock.settle()
        self.assertFalse(b.picked(mail))

    def test_keyboard_plans_timer_and_instant_clear(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QComboBox
        from src import daily_timer as timer, daily_timer_ui
        from src.look.desk import base
        d = self.desk
        self.moves = False
        self.assertTrue(d.clear_button.accessibleName())
        d.clear_button.setFocus()
        self.key(d.clear_button, Qt.Key_Space)
        self.assertTrue(d.plans.cleared)
        self.assertEqual(d.clear_button.fade.x, 1)
        self.assertEqual(d.plan_row.lit.x, 0)
        self.assertEqual(d.board.triangle.x, 1)
        for t, button in d.board.single_buttons.items():
            self.assertTrue(button.isVisible())
            self.assertTrue(button.focusPolicy() & Qt.TabFocus)
            self.assertIn(t.name, button.accessibleName())
            self.assertEqual((t.x.x, t.y.x), t.slot)
        with patch.object(base, 'start_task') as start:
            button = d.board.single_buttons[d.board.tiles[0]]
            button.setFocus()
            self.key(button, Qt.Key_Space)
            start.assert_called_once_with(self.daily, d)
        first, plus = d.plan_row.buttons
        self.assertIn('日常', first.accessibleName())
        self.assertTrue(plus.accessibleName())
        first.setFocus()
        self.key(first, Qt.Key_Space)
        self.assertFalse(d.plans.cleared)
        d.change_plan(d.plans.add, '周末')
        with patch.object(timer, 'run_request'), patch.object(timer, 'last_message', return_value=''):
            dialog = daily_timer_ui.show_settings(d)
            choice = dialog.findChild(QComboBox)
            self.assertEqual(choice.accessibleName(), '跑哪一套')
            self.assertEqual(choice.currentText(), '日常')
            self.assertEqual([choice.itemText(i) for i in range(choice.count())], d.plans.names)
            choice.textActivated.emit('周末')
            self.assertEqual(d.plans.timer, '周末')
            dialog.close()
            dialog.deleteLater()

    def test_old_training_rounds_and_battle_choices(self):
        from src.daily_flow import consumption_plan as cp
        from src.daily_flow.modules import training_queue as queue, training_run as run, combat
        from src.look.desk_meta import adopt_training
        old, config = self.training.config, self.daily.config
        keys = (combat.LOCK_ONCE, '大招 Q', '技能 E')
        self.assertFalse(set(keys).intersection(config))
        shared = self.daily.shared_preferences
        self.assertEqual([shared[k] for k in keys], [False, True, True])
        targets = [k for k in cp.TRAIN_TARGETS if any(name == k for _, name, _ in queue.OPTIONS.values())][:2]
        visits = list(zip(targets, [3, 2]))
        self.assertEqual(len(visits), 2)
        for rate in (run.SINGLE, run.DOUBLE):
            old[queue.ENABLE] = True
            old[queue.QUEUE] = [queue.label(cp.training_category(t), t, n) for t, n in visits]
            old[run.RATE], old[run.BUDGET] = rate, 480
            config[cp.TRAIN_COUNT_PLAN_KEY] = '[]'
            adopt_training(self.daily, self.training)
            self.assertEqual(list(cp.training_plan({**config, cp.AUTO: True}).allocations), visits)
            self.assertFalse(old[queue.QUEUE] or old[queue.ENABLE] or config[cp.ALLOW])
        d = self.desk
        tile = next(t for t in d.board.tiles if t.key == cp.AUTO)
        d.board.open(tile)
        clock.settle()
        body = d.cards.body
        self.assertFalse(set(keys).intersection(f.key for f in body.fields))
        self.assertIs(shared, self.training.shared_preferences)
        self.assertEqual([shared[k] for k in keys], [False, True, True])
        self.assertEqual(body.fields[0].control.accessibleName(), '花多少精力')

    def test_settings_open_from_the_arrow_without_adding_the_card(self):
        """有设置的卡片最右边一律有「›」：没加上、清空以后，点它都只进设置。"""
        from src.look.desk import base
        self.pick(self.daily)
        clock.settle()
        d, b = self.desk, self.desk.board
        tile = next(t for t in b.tiles if t.name == '自动历练')
        for cleared in (False, True):
            if cleared:
                d.clear_button.click()
                clock.settle()
            self.assertFalse(b.picked(tile))
            b.reveal(tile)
            clock.settle()
            point = tile.rect().center()
            point.setX(tile.rect().right() - 24)
            with patch.object(base, 'start_task') as start:
                self.click(b, point)
                clock.settle()
            start.assert_not_called()
            self.assertIs(d.came, tile)
            self.assertFalse(b.picked(tile))
            d.back.click()
            clock.settle()
            self.assertIsNone(d.came)
            self.assertFalse(b.picked(tile))
        plain = next(t for t in b.tiles if t.name == '邮件')
        self.assertFalse(plain.keys)
        point = plain.rect().center()
        point.setX(plain.rect().right() - 24)
        self.assertEqual(b.zone(plain, point), 'set')

    def test_daily_two_clicks_run_just_one_card(self):
        from src.daily_flow import consumption_plan as cp, plain
        from src.look.desk import base
        d, b = self.desk, self.full_board()
        self.size_window(900, 600)
        plain.answer(self.daily, cp.AUTO, 'all')
        self.daily.config[next(iter(cp.WEEK_COUNT_KEYS.values()))] = 1
        self.daily.config[cp.WEEK_MODE_KEY] = cp.MODE_ALL
        b.change(next(t for t in b.tiles if t.name == '邮件'))
        clock.settle()
        before = dict(self.daily.config)
        saved = dict(d.plans.data[d.plans.active])
        positions = [(t.key, t.slot, t.no) for t in b.line() if b.picked(t)]
        calls = []

        def start(task, parent):
            self.assertEqual([(t.key, t.slot, t.no) for t in b.line() if b.picked(t)], positions)
            calls.append((task, [t.key for t in b.tiles if self.daily.config[t.key]]))

        self.enterContext(patch.object(base, 'start_task', start))
        for tile in b.tiles:
            with self.subTest(name=tile.name):
                b.reveal(tile)
                clock.settle()
                at = tile.rect().center()
                at.setX(tile.rect().right() - 24)
                self.click(b, at)
                clock.settle()
                self.assertFalse(calls)
                self.assertEqual(self.daily.config, before)
                if tile.full_page():
                    self.assertIs(d.came, tile)
                    self.assertLess(d.back.height(), d.once.height())
                    self.assertLess(d.back.geometry().right(), d.once.x())
                    button = d.once
                else:
                    self.assertIs(d.sheet.tile, tile)
                    self.assertEqual(bool(d.sheet.fields), bool(tile.keys))
                    button = d.sheet.once
                self.assertTrue(button.isVisible() and button.isEnabled())
                self.assertEqual(button.accessibleName(), '单次运行')
                self.assertIs(self.win.childAt(button.mapTo(self.win, button.rect().center())), button)
                self.click(button, button.rect().center())
                clock.settle()
                self.assertEqual(len(calls), 1)
                target, picked = calls.pop()
                self.assertIs(target, tile.task)
                if target is self.daily:
                    self.assertEqual(picked, [tile.key])
                self.assertEqual(self.daily.config, before)
                self.assertEqual(d.plans.data[d.plans.active], saved)
                self.assertFalse(d.plans.cleared)
                self.assertIsNone(d.sheet)
                if d.came:
                    d.back.click()
                    clock.settle()

    def test_card_does_not_start_over_queued_task_or_stop_another(self):
        from src.look.desk import base
        d, task = self.desk, self.hotel
        tile = next(t for t in d.board.tiles if t.task is task)
        d.board.open(tile)
        clock.settle()
        start = self.enterContext(patch.object(base, 'start_task'))
        stop = self.enterContext(patch.object(base, 'stop_task'))
        task.executor.onetime_task_queue.append(self.training)
        d.once.click()
        start.assert_not_called()
        task.executor.onetime_task_queue.clear()
        d.refresh()
        start.side_effect = lambda target, parent: setattr(target, '_enabled', True)
        d.once.click()
        start.assert_called_once_with(task, d)
        self.assertTrue(d.once.isHidden())
        self.assertEqual(d.go.accessibleName(), '停止')
        d.go.click()
        stop.assert_called_once_with(task)
        task._enabled = False
        d.go.click()
        start.assert_called_once()
        self.assertTrue(d.once.isVisible())

    def test_plan_actions_and_one_at_a_time(self):
        from src.daily_flow import consumption_plan as cp, daily_order
        from src.look.desk import base
        from src.look.today import DO
        from src.tasks.ActivityTask import CoffeeTask, CoffeeIdleTask, VineTask
        from src.tasks.BountyTask import BountyTask
        from src.tasks.StreetHuntTask import StreetHuntTask
        d = self.desk
        self.pick(self.training)
        clock.settle()
        for cls in (CoffeeTask, CoffeeIdleTask, VineTask, BountyTask, StreetHuntTask):
            other = cls(executor=self.daily.executor, app=None)
            other.load_config()
            other._enabled = False
            self.daily.executor.onetime_tasks.append(other)
        d.rebuild()
        self.pick(self.daily)
        clock.settle()
        b = d.board
        self.assertEqual({t.key for t in b.tiles}, set(daily_order.DEFAULT))
        self.assertEqual([x.name for x in d.plan_row.buttons], ['日常', None])
        before = [t.key for t in b.walk() if b.picked(t)]
        self.daily.executor.onetime_task_queue.append(self.training)
        d.refresh()
        self.assertFalse(d.clear_button.isEnabled() or d.plan_row.isEnabled())
        self.assertIn('排队', d.sub.now)
        self.daily.executor.onetime_task_queue.clear()
        d.refresh()
        d.clear_button.click()
        clock.settle()
        self.assertFalse(any(map(b.picked, b.tiles)))
        calls = []

        def start(task, parent):
            calls.append((task, [t.key for t in b.line() if self.daily.config[t.key]], dict(task.config)))

        with patch.object(base, 'start_task', start):
            for tile in b.tiles:
                b.reveal(tile)
                clock.settle()
                point = tile.rect().center()
                point.setX(tile.rect().right() - DO)
                settings = {k: tile.task.config[k] for k in tile.settings() if k in tile.task.config}
                button = b.single_buttons[tile]
                self.assertIn(tile.name, button.accessibleName())
                self.assertTrue(button.isEnabled())
                self.click(b, point)
                clock.settle()
                if tile.key in (cp.AUTO, daily_order.KEYS['weekly_review']):
                    self.assertFalse(calls)
                    if tile.key == cp.AUTO:
                        self.assertIs(d.came, tile)
                        field = d.cards.body.fields[0]
                        field.control.picked.emit(field.choices.index(cp.MODE_ALL))
                        run = d.once
                    else:
                        self.assertIs(d.sheet.tile, tile)
                        d.sheet.fields[0].fields[0].control.turn(1)
                        run = d.sheet.once
                    clock.settle()
                    settings = {k: tile.task.config[k] for k in tile.settings() if k in tile.task.config}
                    run.click()
                    clock.settle()
                    if d.came:
                        d.back.click()
                        clock.settle()
                self.assertEqual(len(calls), 1, tile.name)
                task, picks, config = calls.pop()
                self.assertIs(task, tile.task)
                self.assertEqual(picks, [tile.key] if task is self.daily else [])
                self.assertEqual(settings, {k: config[k] for k in settings})
                self.assertFalse(any(map(b.picked, b.tiles)))
            for tile in (b.tiles[3], b.tiles[0], b.tiles[2]):
                b.change(tile)
            clock.settle()
            d.go.click()
            self.assertEqual(calls[0][1], ['城市地产', '邮件', '声望奖励'])
            self.assertEqual([t.no for t in b.line() if b.picked(t)], [1, 2, 3])
        d.clear_button.click()
        clock.settle()
        self.assertEqual(before, [t.key for t in b.walk() if b.picked(t)])
        d.change_plan(d.plans.rename, '日常', '平日')
        self.assertEqual(d.plans.base, '平日')
        d.change_plan(d.plans.add, '周末')
        d.change_plan(d.plans.delete, '周末')
        self.assertEqual(d.plans.active, '平日')

    def test_single_card_keeps_its_choice_until_the_start_is_over(self):
        from ok import og
        from src.look.desk import base
        d, b = self.desk, self.desk.board
        mail = next(t for t in b.tiles if t.key == '邮件')
        self.daily.config['城市地产'] = True
        before = dict(self.daily.config)
        controller = SimpleNamespace(starting=True)
        with patch.object(og, 'app', SimpleNamespace(start_controller=controller)), patch.object(base, 'start_task') as start:
            d.run_one(mail)
            start.assert_not_called()
            self.assertEqual(dict(self.daily.config), before)
            controller.starting = False
            start.side_effect = lambda *_: setattr(controller, 'starting', True)
            d.run_one(mail)
            start.assert_called_once_with(self.daily, d)
            d.refresh()
            clock.settle()
            self.assertEqual([t.key for t in b.tiles if self.daily.config[t.key]], ['邮件'])
            self.assertEqual([t.key for t in b.tiles if b.picked(t)], [t.key for t in b.tiles if before[t.key]])
            controller.starting = False
            d.refresh()
        self.assertEqual(dict(self.daily.config), before)

    def test_cancelled_single_returns_selection_after_start_without_another_refresh(self):
        from ok import og
        from PySide6.QtCore import QEventLoop, QTimer
        from src.look.desk import base
        d, b = self.desk, self.desk.board
        mail = next(t for t in b.tiles if t.key == '邮件')
        self.daily.config['城市地产'] = True
        before = dict(self.daily.config)
        controller = SimpleNamespace(starting=False, is_task_pending=lambda task: controller.pending, pending=False)

        def start(*_):
            controller.starting = controller.pending = True

        with patch.object(og, 'app', SimpleNamespace(start_controller=controller)), patch.object(base, 'start_task', start):
            d.run_one(mail)
            controller.pending = False
            d.refresh()  # 取消先通知任务页，启动线程稍后才退出，不会再发任务通知。
            self.assertIsNotNone(d.temporary)
            d.hide()
            controller.starting = False
            loop = QEventLoop()
            QTimer.singleShot(600, loop.quit)
            loop.exec()
            self.assertIsNone(d.temporary)
            self.assertEqual(dict(self.daily.config), before)

    def test_switching_cards_does_not_render_every_few_pixels(self):
        """按双倍像素画切页快照，限制重复绘制次数，不用机器快慢判定。"""
        from PySide6.QtGui import QPixmap
        from src.look.shell import at_once

        self.size_window(1200, 800)
        stage = self.desk.stage
        for name in ('日常', '辅助'):
            with self.subTest(name=name):
                self.desk.visit(name)
                clock.settle()
                view = self.desk.board or self.desk.shelf
                stage.base(88)
                stage.ground = QPixmap(stage.size() * 2)
                stage.ground.setDevicePixelRatio(2)
                stage.show()
                try:
                    with patch.object(view, 'render', wraps=view.render) as render:
                        shot = at_once(stage.take(view))
                    self.assertEqual(shot.size(), stage.ground.size())
                    self.assertGreater(render.call_count, 1)
                    self.assertLessEqual(render.call_count, 8)
                finally:
                    stage.stop()

    def test_card_switch_shows_the_first_row_before_the_next_tick(self):
        """松开按键时首行就能画，连续切页不会让过期的任务重画上一页。"""
        from src.look.shell import at_once

        desk, stage = self.desk, self.desk.stage
        self.addCleanup(clock.settle)
        for name in ('辅助', '日常', '辅助', '日常'):
            desk.visit(name)
            self.assertTrue(stage.isVisible(), name)
            self.assertIsNotNone(stage.after, name)
            self.assertGreater(stage.springs[0].x, .16)
            self.assertLess(stage.springs[0].x, 1)
            self.assertIn(stage.job, clock.jobs)
            if name == '日常':
                clock.toil(perf_counter() + 1)
                expected = at_once(stage.take(desk.board))
                self.assertEqual(stage.after.toImage(), expected.toImage())
                clock.settle()
        self.assertIs(desk.task, self.daily)
        self.assertTrue(desk.board.isVisible())
        self.assertTrue(stage.isHidden())

    def test_plan_row_is_not_covered_while_the_daily_page_comes_back(self):
        """切回「日常」时，过渡画面不能盖住「方案」那一排：盖住了只剩几个空框，过渡完字才突然冒出来。"""
        self.desk.visit('辅助')
        clock.settle()
        self.desk.visit('日常')
        stage, frames = self.desk.stage, 0
        self.assertFalse(stage.isHidden())
        while not stage.isHidden() and frames < 200:       # 从头到尾每一帧都看，中途再盖一次也不行
            order = self.desk.right.children()
            for widget in (self.desk.plan_row, self.desk.clear_button):
                self.assertTrue(widget.isHidden() or order.index(widget) > order.index(stage), frames)
            clock.toil(perf_counter() + 1)
            clock.step(.016)
            frames += 1
        self.assertTrue(stage.isHidden() and not self.desk.plan_row.isHidden())
        self.assertGreater(frames, 5)

    def test_every_settings_page_has_a_way_back(self):
        """命令行或热键直接打开某一项时，不是从哪一格点进来的，右上角也有返回，回到一键日常。"""
        # 生成采集页时会在长列表中间主动推一帧。手拨时钟没有创建 Qt 定时器。
        self.enterContext(patch.object(clock, 'timer', MagicMock()))
        d, gather = self.desk, self.routes[0]
        for origin, home in ((None, '一键日常'), ('路线', '路线')):
            with self.subTest(origin=origin):
                self.pick(self.daily)
                d.visit(origin or '日常')
                clock.settle()
                self.page.select_task(gather)
                clock.settle()
                self.assertFalse(d.back.isHidden())
                self.assertEqual(d.back.accessibleName(), home)
                self.assertEqual(d.back.height(), d.go.height())      # 和「运行」一样大
                d.fold()
                clock.settle()
                self.assertTrue(d.back.isHidden())
                self.assertEqual((d.task is self.daily, bool(d.shelf)), (origin is None, origin is not None))

    def test_single_run_stop_settings(self):
        from src.look.desk import base
        d = self.desk
        # 生成采集页时会在长列表中间主动推一帧。手拨时钟没有创建 Qt 定时器。
        self.enterContext(patch.object(clock, 'timer', MagicMock()))
        gather = self.routes[0]
        d.visit('路线')
        clock.settle()
        b = d.shelf
        hunt, pickup, record = b.tiles
        self.assertEqual([t.task for t in b.tiles], [self.routes[1], gather, None])
        self.assertFalse(pickup.switch.isEnabled())
        self.assertTrue(pickup.bar.isHidden())
        self.assertEqual(pickup.say.text, '点卡片按材料找路，或在下面录一条')
        with patch.object(base, 'start_task') as start, patch.object(base, 'stop_task') as stop:
            hunt.switch.click()
            start.assert_called_once_with(hunt.task, d)
            hunt.task._enabled, hunt.task._paused = True, False
            d.refresh()
            clock.settle()
            self.assertEqual(hunt.switch.accessibleName(), '停止')
            self.assertFalse(record.switch.isEnabled() or hunt.bar.isEnabled())
            hunt.switch.click()
            stop.assert_called_once_with(hunt.task)
            hunt.task._enabled = False
            d.refresh()
            self.click(b, pickup.rect().center())
            clock.settle()
            self.assertIs(d.sheet.task, gather)
            d.close_sheet(True)
            self.page.select_task(gather)       # 「…」里的更多采集设置
            clock.settle()
            self.assertIs(d.task, gather)
            self.assertIs(d.cards.body.task, gather)
            self.assertEqual((start.call_count, stop.call_count), (1, 1))

    def shell_size(self, w, h):
        self.win.resize(w, h)
        # shell.dress 的外边距、竖栏和间隔，以及 header 的 64 像素题头。
        self.page.setGeometry(self.win.rect().adjusted(20 + 84 + 16, 64 + 4, -20, -20))
        self.app.processEvents()
        clock.settle()

    def helpers(self):
        from src.tasks.AssistTask import AxisTask, CombatAssist, NearbyAssist, StoryAssist, TravelAssist
        executor = self.daily.executor
        for kind in (AxisTask, CombatAssist, StoryAssist, TravelAssist, NearbyAssist):
            task = kind(executor=executor, app=None)
            task.load_config()
            task._enabled = False
            executor.trigger_tasks.append(task)
            self.page.trigger_tasks.append(task)
        self.win.dock.pages = {'打轴': 'axis'}
        self.selected = self.enterContext(patch('src.axis_local.selected', return_value='第一套'))
        self.enterContext(patch('src.daily_flow.axis.Store'))
        self.shell_size(900, 600)
        self.desk.visit('辅助')
        clock.settle()
        return {type(t.task).__name__: t for t in self.desk.shelf.tiles}

    def test_helpers_that_fit_on_one_row_have_no_page_of_their_own(self):
        """自动剧情只有一个模式，快速传送只有开关，都在「辅助」那一行里。点它不再往里进一层，别处要打开它也停在这一页。"""
        tiles = self.helpers()
        for name in ('StoryAssist', 'TravelAssist'):
            with self.subTest(task=name):
                tile = tiles[name]
                tile.click(tile.rect().center())
                self.page.detail.show_task(tile.task, True)
                clock.settle()
                self.assertIsNone(self.desk.task)
                self.assertTrue(self.desk.shelf.isVisible())
        fight = tiles['CombatAssist']
        fight.click(fight.rect().center())
        clock.settle()
        self.assertIsNone(self.desk.task)
        self.assertTrue(self.desk.shelf.isVisible())

    def test_nearby_helper_opens_its_choices(self):
        tile = self.helpers()['NearbyAssist']
        self.assertEqual((tile.options, tile.deep), ([], True))
        self.assertFalse(tile.task.enabled)
        tile.click(tile.rect().center())
        clock.settle()
        self.assertIs(self.desk.task, tile.task)

    def test_helpers_switch(self):
        rows = self.helpers()
        fight, axis = rows['CombatAssist'], rows['AxisTask']
        # 不管开关外面有没有包着我们自己那一层，都当场启用，保留真实任务间的互斥。
        from src.look.desk import base
        with patch.object(base, 'set_trigger_enabled', lambda task, on: task.enable() if on else task.disable()):
            for tile, expected in ((fight, (True, False)), (axis, (False, True)), (axis, (False, False))):
                tile.switch.click()
                clock.settle()
                for row, on in zip((fight, axis), expected):
                    self.assertEqual((row.task.enabled, row.switch.isChecked(), row.on.x), (on, on, float(on)))

    def test_choose_axis_before_disabling_combat(self):
        rows = self.helpers()
        fight, axis = rows['CombatAssist'], rows['AxisTask']
        fight.task.enable()
        self.selected.return_value = ''
        with patch.object(self.desk, 'open_page') as opened:
            axis.switch.click()
            clock.settle()
            opened.assert_called_once_with('打轴')
        self.assertTrue(fight.task.enabled and fight.switch.isChecked())
        self.assertFalse(axis.task.enabled or axis.switch.isChecked())

    def test_helpers_options(self):
        rows = self.helpers()
        fight = rows['CombatAssist']
        from src.look.advanced import ACTIONS, Actions, sections
        from src.look.desk import base
        button, = fight.options
        self.assertEqual(button.accessibleName(), '只打一场')
        with patch.object(base, 'start_task') as start, patch.object(base, 'stop_task') as stop:
            button.click()
            start.assert_called_once_with(self.single, self.desk)
            self.single._enabled, self.single._paused = True, False
            self.desk.refresh()
            clock.settle()
            self.assertEqual(button.accessibleName(), '停止')
            button.click()
            stop.assert_called_once_with(self.single)
            self.single._enabled = False
        _, owner, _ = next(sections('战斗', {name: row.task for name, row in rows.items()}))
        field = Actions(owner, self.win)
        field.resize(680, 104)
        field.show()
        self.app.processEvents()
        chips = field.control
        self.assertEqual(chips.options, ['普攻', '技能 E', '大招 Q', '格挡', '闪避', '追击 F'])
        self.assertIs(owner.config, fight.task.shared_preferences)
        self.assertIs(owner.config, self.hotel.shared_preferences)
        axis = dict(rows['AxisTask'].task.config)
        for rect, key in zip(chips.spots, ACTIONS, strict=True):
            expected = dict(owner.config)
            expected[key] = not expected[key]
            self.click(chips, rect.center())
            clock.settle()
            self.assertEqual(dict(owner.config), expected)
            self.assertEqual(dict(rows['AxisTask'].task.config), axis)
        for kind, key, labels, values in (
                ('AxisTask', '谁来打', ['只提醒我', '替我打'], ['只提醒，我自己打', '程序打']),
                ('StoryAssist', '模式', ['跳过', '自动播放'], ['跳过', '自动播放'])):
            row = rows[kind]
            bar = row.options[0]
            self.assertEqual(bar.options, labels)
            for index in (1, 0):
                expected = dict(row.task.config)
                expected[key] = values[index]
                self.segment(bar, index)
                self.assertEqual(dict(row.task.config), expected)

    def test_helpers_layout_and_return(self):
        from PySide6.QtCore import QRectF
        rows = self.helpers()
        b = self.desk.shelf
        self.assertTrue(b.low)
        self.wheel(b)
        self.assertGreater(b.offset, 0)
        for row in rows.values():
            for option in row.options:
                self.assertGreater(option.y(), row.switch.geometry().bottom())
                self.assertTrue(row.rect().contains(QRectF(option.geometry())))
        link = rows['AxisTask'].link
        self.assertEqual(link.text, '第一套')
        b.hide()
        self.selected.return_value = '另一套'
        b.show()
        clock.settle()
        self.assertEqual(link.text, '另一套')
