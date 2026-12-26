"""桌面启动提示、首次绘制和识别预热。窗口只在离屏平台绘制。"""
import os
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from src import startup
from src.config import build_config


class EntryTests(unittest.TestCase):
    def test_only_plain_start_uses_the_picture(self):
        with patch.object(main, 'main') as run, patch.object(startup, 'desktop') as desktop, \
                patch.object(sys, 'platform', 'win32'), patch.dict(os.environ, {'OK_SP_GAME_EXE': ''}):
            for args in (['-t', '1', '-e'], ['--child-session'], ['--tools'], ['--combat'], ['-h']):
                with self.subTest(args=args), patch.object(sys, 'argv', ['main.py', *args]):
                    main.launch()
                    run.assert_called_once_with()
                    run.reset_mock()
            with patch.object(sys, 'argv', ['main.py']):
                os.environ['OK_SP_GAME_EXE'] = 'test.exe'
                main.launch()
                run.assert_called_once_with()
                desktop.assert_not_called()
                os.environ['OK_SP_GAME_EXE'] = ''
                with patch.object(main, '__file__', 'main.py'), patch.object(Path, 'resolve', return_value=Path('app/main.py')):
                    main.launch()
                desktop.assert_called_once_with(run, Path('app'))


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows 的窗口接口')
class PictureTests(unittest.TestCase):
    def setUp(self):
        self.gui = Mock()
        self.enterContext(patch.dict(sys.modules, {'win32gui': self.gui}))
        self.visible = threading.Event()
        self.gui.ShowWindow.side_effect = lambda *_: self.visible.set()
        self.folder = Path(__file__).parent

    def test_close_on_first_paint_and_ignore_second_click(self):
        import win32con

        def run(close):
            self.assertTrue(self.visible.wait(2))
            flags = self.gui.CreateWindowEx.call_args.args[0]
            self.assertTrue(flags & win32con.WS_EX_NOACTIVATE)
            self.gui.ShowWindow.assert_called_once_with(self.gui.CreateWindowEx.return_value, win32con.SW_SHOWNOACTIVATE)
            second = Mock()
            startup.desktop(second, self.folder)
            second.assert_not_called()
            self.gui.DestroyWindow.assert_not_called()
            close()
            self.gui.DestroyWindow.assert_called_once()

        startup.desktop(run, self.folder)
        self.gui.DestroyWindow.assert_called_once()

    def test_error_before_window_closes_picture(self):
        def fail(close):
            self.assertTrue(self.visible.wait(2))
            raise RuntimeError('启动失败')

        with self.assertRaisesRegex(RuntimeError, '启动失败'):
            startup.desktop(fail, self.folder)
        self.gui.DestroyWindow.assert_called_once()


@unittest.skipUnless(sys.platform == 'win32', '需要 OK 和 Qt')
class FirstPaintTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ['QT_QPA_PLATFORM'] = 'offscreen'
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_first_paint_before_ocr_and_only_once(self):
        from PySide6.QtWidgets import QWidget
        from ok import og
        from ok.task.TaskExecutor import TaskExecutor
        from src.preview import Preview

        calls = []

        class Window(QWidget):
            def paintEvent(self, event):
                calls.append('绘制')

        preview, window = Preview(None), Window()
        self.addCleanup(window.close)
        self.enterContext(patch.object(og, 'my_app', preview))
        for name in ('src.update_notice.install', 'src.windows.install_game_start', 'src.windows.install_auto_connect',
                     'src.log_overlay.install', 'src.axis_overlay.install', 'src.preview.PendingWatch', 'ok.core.events.communicate'):
            self.enterContext(patch(name))
        controller = SimpleNamespace()
        config = build_config('test.exe')
        executor = TaskExecutor.__new__(TaskExecutor)
        executor.config = config
        executor._ocr_init_thread = None
        executor._init_default_ocr = lambda: calls.append('识别')

        def factory(settings):
            executor.init_default_ocr()
            self.assertIsNone(executor._ocr_init_thread)
            return SimpleNamespace(task_executor=executor, app=SimpleNamespace(start_controller=controller))

        startup.create(factory, config, lambda: calls.append('关闭'))
        self.assertEqual(config['ocr'], build_config('test.exe')['ocr'])
        preview.on_show_main_window(window)
        self.assertTrue(controller.ocr_loading())
        self.assertFalse(calls)
        window.show()
        self.app.processEvents()
        self.app.processEvents()
        executor._ocr_init_thread.join(2)
        self.assertFalse(controller.ocr_loading())
        self.assertEqual(calls, ['绘制', '关闭', '识别'])
        window.repaint()
        self.app.processEvents()
        self.assertEqual(calls.count('识别'), 1)

    def test_axis_editor_waits_for_first_visit(self):
        from PySide6.QtWidgets import QWidget
        from src.preview import Preview
        host = Mock()
        with patch('src.axis_page.build_page', side_effect=QWidget) as build:
            Preview(None)._add_axis_page(host)
            page = host.add_page.call_args.args[0]
            self.assertEqual(page.objectName(), 'ok_sp_axis')
            build.assert_not_called()
            self.assertIs(page.page(), page.page())
            build.assert_called_once_with()

    def test_route_editor_waits_for_first_visit_without_loading_locator(self):
        from PySide6.QtWidgets import QWidget
        from src.preview import Preview
        host = Mock()
        for mod in ('src.daily_flow.modules.exploration.geo', 'src.daily_flow.modules.exploration.locate',
                    'src.daily_flow.modules.exploration.pack', 'src.daily_flow.modules.exploration.replay'):
            sys.modules.pop(mod, None)
        with patch('src.route_editor_page.build_desktop_page', side_effect=QWidget) as build:
            Preview(None)._add_route_editor_page(host)
            page = host.add_page.call_args.args[0]
            self.assertEqual(page.objectName(), 'ok_sp_route_editor')
            self.assertEqual(host.add_page.call_args.args[2], '路线编辑')
            build.assert_not_called()
            for mod in ('src.daily_flow.modules.exploration.geo', 'src.daily_flow.modules.exploration.locate',
                        'src.daily_flow.modules.exploration.pack', 'src.daily_flow.modules.exploration.replay'):
                self.assertNotIn(mod, sys.modules)
            self.assertIs(page.page(), page.page())
            build.assert_called_once_with()
