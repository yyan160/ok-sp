"""通过 Qt 队列把任务结果传给主线程，复用框架截图查看器。"""
from dataclasses import replace

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QTimer, Signal, Slot, Qt
from PySide6.QtGui import QImage
from src.daily import Observation
from src.daily_flow.failure import ResultView
from src.daily_flow.journal import is_pending_block
from src.overview import (PENDING_PAGE_TITLE, Overview, PendingPage, PendingWatch, attach_pending_entry,
                          confirming, show_blocked_prompt)
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QVBoxLayout, QPlainTextEdit
from ok.ui.qt.debug.diagnosis_page import ScreenshotView


def explain_boxes(window):
    """连接面板里的「启用标记框」看不出是什么。误开后满屏方框，又找不到在哪关。"""
    popover = window.run_bar.popover
    old = QCoreApplication.translate('StartTab', 'Enable Boxes')
    for label in popover.findChildren(QLabel):
        if label.text() == old:
            label.setText('在游戏画面上画出识别框')
            for widget in (label, popover.boxes_switch):
                widget.setToolTip('排查问题时用，把程序正在看的地方框出来，不影响识别。平时关着。')
            popover.boxes_switch.setAccessibleName(label.text())


class Preview(QObject):
    ready = Signal(object, object)
    blocked = Signal(str, str)

    def __init__(self, exit_event):
        super().__init__()
        self.first_paint = None
        self.dialog = None
        self.pending_page = None
        self.waiting = None
        self.ready.connect(self.show_result, Qt.ConnectionType.QueuedConnection)
        self.blocked.connect(self.show_blocked, Qt.ConnectionType.QueuedConnection)

    def eventFilter(self, window, event):
        if event.type() == QEvent.Type.Paint:
            window.removeEventFilter(self)
            painted, self.first_paint = self.first_paint, None
            QTimer.singleShot(0, lambda: painted(window))
        return False

    def on_show_main_window(self, window):
        if self.first_paint:
            window.setWindowOpacity(0)  # 先画好再淡入，不让空窗口先冒出来
            window.installEventFilter(self)
        QApplication.setWindowIcon(window.windowIcon())
        self.window = window
        self.dialog = None
        from ok import og
        from src import update_notice
        update_notice.install(window)
        if getattr(window, 'config', {}).get('oksp_timer_trigger'):
            # OK 3.0.26 首次显示时会询问更新源、显示新版说明。手动检查仍可用。
            window._start_background_checks = lambda: None
            window.show_startup_version_change_notice = lambda: None
        from src.windows import install_auto_connect, install_game_start
        install_game_start(og.app)
        try:
            install_auto_connect()
        except Exception:
            pass
        try:
            from src import log_overlay
            log_overlay.install()
        except Exception:
            pass  # 日志小窗只是显示，装不上不影响启动
        try:
            from src import axis_overlay
            axis_overlay.install()
        except Exception:
            pass  # 打轴提示条同上
        try:
            explain_boxes(window)
        except Exception:
            pass  # 框架换了面板结构时保留原来的叫法
        self.pending_watch = PendingWatch(window)  # #68：有待核验记录时提示并给出只读入口
        # #143：主界面左侧常驻入口，关闭提示或重启后仍能找到。旧框架没有 add_page 时只保留其他入口。
        if callable(getattr(window, 'add_page', None)):
            page = PendingPage()
            try:
                window.add_page(page, 'alert', PENDING_PAGE_TITLE, 'run')
            except Exception:  # 入口页加不上时保留提示和结果窗口里的入口，不影响启动
                page.deleteLater()
            else:
                self.pending_page = page
                self.pending_watch.page = page
            self._add_axis_page(window)
            self._add_gacha_page(window)
            self._add_route_editor_page(window)
            if getattr(window, 'plugin_tab', None) is not None:
                from src.workshop_page import add_workshop
                add_workshop(window)
        from ok.core.events import communicate
        communicate.notification.connect(self._on_notification)

    def _add_axis_page(self, window):
        try:
            from ok.ui.qt.shell.lazy_page import LazyPage
            from src.axis_page import TITLE, build_page
            page = LazyPage(build_page)
            page.setObjectName('ok_sp_axis')
            window.add_page(page, 'timer', TITLE, 'run')
            window.axis_tab = page
        except Exception:  # 编辑页打不开不影响其他任务
            from ok.util.logger import Logger
            Logger.get_logger(__name__).exception('打轴页没有加载')

    def _add_gacha_page(self, window):
        """抽卡总结：第一次点开时才搭页面、读记录，不拖慢启动。"""
        try:
            from ok.ui.qt.shell.lazy_page import LazyPage
            from src.gacha import TITLE
            page = LazyPage(self._gacha_page)
            page.setObjectName('ok_sp_gacha_page')
            window.add_page(page, 'layers', TITLE, 'run')
        except Exception:  # 这一页加不上不影响其他任务
            from ok.util.logger import Logger
            Logger.get_logger(__name__).exception('抽卡总结页没有加载')

    @staticmethod
    def _gacha_page():
        from src.gacha.page import GachaPage
        return GachaPage()

    def _add_route_editor_page(self, window):
        """路线编辑：离线合成编辑页，第一次点开时才搭页面，不连接游戏、不加载定位算法。"""
        try:
            from ok.ui.qt.shell.lazy_page import LazyPage
            from src.route_editor_page import TITLE
            page = LazyPage(self._route_editor_page)
            page.setObjectName('ok_sp_route_editor')
            window.add_page(page, 'globe', TITLE, 'run')
        except Exception:  # 编辑页加不上不影响其他任务
            from ok.util.logger import Logger
            Logger.get_logger(__name__).exception('路线编辑页没有加载')

    @staticmethod
    def _route_editor_page():
        from src.route_editor_page import build_desktop_page
        return build_desktop_page()

    def _on_notification(self, message, title=None, error=False, *_args, **_kwargs):
        """任务因待核验记录报错停止时，转到主线程弹出直达该笔记录的提示（#143）。只读。"""
        if error and is_pending_block(message):
            self.blocked.emit(message, title if isinstance(title, str) else '')

    @Slot(str, str)
    def show_blocked(self, message, title):
        result, self.waiting = self.waiting, None
        if result is None:
            show_blocked_prompt(message, task=title)
        elif show_blocked_prompt(message, task=title, result=result) is None and not confirming():
            self.show_result(None, replace(result, prompted=False))  # 记录已不在，提示不会出现

    def show_waiting(self):
        """受阻提示没有随后到达时，仍用结果窗口显示。"""
        if self.waiting is not None:
            result, self.waiting = self.waiting, None
            self.show_result(None, replace(result, prompted=False))

    @Slot(object, object)
    def show_result(self, frame, text):
        if isinstance(text, ResultView) and text.prompted:  # 详情放进紧接着的 #143 提示，不开第二个窗口（#149）
            self.waiting = text
            QTimer.singleShot(2000, self.show_waiting)
            return
        if self.dialog is not None:
            self.dialog.close()
        dialog = QDialog(self.window)
        self.dialog = dialog
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.finished.connect(lambda _: setattr(self, 'dialog', None))
        layout = QVBoxLayout(dialog)
        if frame is not None:
            h, w = frame.shape[:2]
            view = ScreenshotView()
            fmt = QImage.Format.Format_BGR888 if frame.shape[2] == 3 else QImage.Format.Format_RGB32
            view.set_image(None, QImage(frame.data, w, h, frame.strides[0], fmt).copy())
            layout.addWidget(view, 3)
            dialog.setWindowTitle(f'截图预览 · {w} × {h}')
            screen = self.window.screen().availableGeometry()
            dialog.resize(min(960, int(screen.width() * .8)), min(660, int(screen.height() * .8)))
        else:
            dialog.setWindowTitle('OCR 识别结果')
            dialog.resize(560, 360)
        if isinstance(text, Observation):
            activity = isinstance(text, ResultView) and text.page != '一键日常'
            dialog.setWindowTitle(f'{text.page} · 执行结果' if activity else '日常总览 · ' + text.page)
            if activity:  # 独立活动停止后只提示，不抢游戏或玩家正在用的窗口焦点（#149）
                dialog.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            if frame is None:
                screen = self.window.screen().availableGeometry()
                dialog.resize(min(900, int(screen.width()*.82)), min(580, int(screen.height()*.75)))
            result = Overview()
            result.show_observation(text)
            layout.addWidget(result, 3)
        elif text:
            if frame is None and text.startswith('城市地产 · 独立窗口'):
                dialog.setWindowTitle('自动地产 · 独立窗口验收')
            elif frame is None and text.startswith('城市地产 · 游戏窗口'):
                dialog.setWindowTitle('自动地产收益领取 · 执行结果')
            result = QPlainTextEdit()
            result.setReadOnly(True)
            result.setPlainText(text)
            layout.addWidget(result, 1)
        attach_pending_entry(layout)
        dialog.show()
