"""趁空闲把已核对过的页面搭好、排好版。"""
from src.look.motion import clock
from src.start_queue import busy

REST = 6  # 连着六次（每次 200 毫秒）鼠标没动、也没有动画，才算空闲


class Ahead:
    def __init__(self, win, shots):
        from PySide6.QtCore import QTimer
        self.win, self.shots, self.done = win, shots, set()
        self.job = self.at = None
        self.calm = 0
        self.timer = QTimer(win, interval=200)
        self.timer.timeout.connect(self.look)
        self.sync()

    def sync(self):
        win = self.win
        self.done.intersection_update(win._pages.values())
        self.timer.start()

    def stop(self):
        self.timer.stop()
        clock.drop(self.job)

    def idle(self):
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QApplication
        win = self.win
        return (win.isVisible() and win.isActiveWindow() and not clock.moving and self.at == QCursor.pos()
                and not QApplication.mouseButtons().value and not QApplication.activePopupWidget()
                and not win.app.start_controller.starting and win.executor.paused
                and win.executor.current_task is None and not busy(win.executor))

    def look(self):
        from PySide6.QtGui import QCursor
        if clock.jobs or not self.idle():
            self.at, self.calm = QCursor.pos(), 0
            return
        self.calm += 1
        if self.calm < REST:
            return
        self.calm = REST - 2
        win = self.win
        # 只搭本地控件。工坊在首次显示时才联网，日志留到打开时再读，其他页面不调用工厂。
        pages = (win.setting_tab, getattr(win, 'notification_tab', None),
                 getattr(win, 'workshop_tab', None), win.log_page)
        for page in pages:
            if page in win._pages.values() and page not in self.done:
                if page is win.stack.currentWidget() or page.property('skip_transition'):
                    self.done.add(page)
                    continue
                self.job = self.ready(page)
                clock.work(self.job)
                return
        self.timer.stop()

    def ready(self, page):
        """排队后和每段绘制前再看一次，任务开始或页面被移走就停。"""
        def allowed():
            return (page in self.win._pages.values() and page is not self.win.stack.currentWidget()
                    and self.idle())

        if not allowed():
            return
        if page is not self.win.log_page and not page.is_built():
            page.page()
            yield
            if not allowed():
                return
        page.setGeometry(self.win.stack.contentsRect())
        for _ in self.shots(page):
            yield
            if not allowed():
                return
        self.done.add(page)
