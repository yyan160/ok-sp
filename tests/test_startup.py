"""桌面启动提示、首次绘制和识别预热。窗口只在离屏平台绘制。"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from src import start_card, startup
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
class CardTests(unittest.TestCase):
    """助手和卡片进程之间怎么交接。这里不真的开进程。"""

    def setUp(self):
        self.card = Mock(**{'poll.return_value': None})
        self.popen = self.enterContext(patch.object(startup.subprocess, 'Popen', return_value=self.card))
        self.folder = Path(__file__).parent

    def told(self):
        return [call.args[0] for call in self.card.stdin.write.call_args_list]

    def test_card_gets_the_window_once_and_second_click_does_nothing(self):
        def run(close):
            second = Mock()
            startup.desktop(second, self.folder)
            second.assert_not_called()
            self.assertFalse(self.told())
            self.assertTrue(close(1234))
            self.assertFalse(close(5678))

        startup.desktop(run, self.folder)
        self.popen.assert_called_once()
        command = self.popen.call_args.args[0]
        self.assertEqual((Path(command[-2]).name, command[-1]), ('start_card.py', str(self.folder)))
        self.assertEqual(self.told(), [b'1234\n'])
        self.card.stdin.close.assert_called_once_with()

    def test_error_before_window_closes_the_card(self):
        with self.assertRaisesRegex(RuntimeError, '启动失败'):
            startup.desktop(Mock(side_effect=RuntimeError('启动失败')), self.folder)
        self.assertEqual(self.told(), [b'0\n'])

    def test_program_starts_without_a_working_card(self):
        for fault in ('打不开', '已经退出', '管道断了'):
            with self.subTest(fault):
                self.popen.side_effect = OSError if fault == '打不开' else None
                self.card.poll.return_value = 1 if fault == '已经退出' else None
                self.card.stdin.write.side_effect = OSError if fault == '管道断了' else None
                seen = []
                startup.desktop(lambda close: seen.append(close(1)), self.folder)
                self.assertEqual(seen, [False])


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows 的画图接口')
class DrawingTests(unittest.TestCase):
    """真的画出卡片，不开窗口。"""

    def picture(self, card, *state):
        import ctypes
        import numpy as np
        canvas = card.draw(*state) if state else card.base
        return np.frombuffer(ctypes.string_at(canvas.bits, canvas.w*canvas.h*4), np.uint8).reshape(canvas.h, canvas.w, 4).astype(int)

    def test_four_looks_are_readable_at_every_scale(self):
        import numpy as np
        folder = Path(__file__).parents[1]
        for look, night in start_card.LOOK:
            for scale in (1., 1.5, 2.):
                with self.subTest(look=look, night=night, scale=scale), \
                        patch.object(start_card, 'look', return_value=start_card.LOOK[look, night]):
                    card = start_card.Card(folder, scale)
                    image, pad = self.picture(card, .5, 0.), start_card.PAD
                    self.assertFalse(image[0].any() or image[:, 0].any())        # 四周是透明的
                    inside = image[round((pad+3)*scale):round((pad+start_card.HIGH-3)*scale),
                                   round((pad+92)*scale):round((pad+180)*scale)]
                    self.assertTrue((inside[..., 3] == 255).all())
                    gray = inside[..., :3].mean(2)                                # 字和底分得开
                    self.assertGreater(abs(np.percentile(gray, 99.5 if night else .5)-np.median(gray)), 140)

    def test_ring_grows_with_progress(self):
        card = start_card.Card(Path(__file__).parents[1], 2.)
        base = self.picture(card)
        changed = [(abs(self.picture(card, done, 0.)-base).max(2) > 24).sum() for done in (0., .25, .5, .75, 1.)]
        self.assertEqual(changed, sorted(changed))
        self.assertGreater(changed[-1], changed[0]*2)

    def test_look_follows_the_saved_choice(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            configs = Path(folder, 'configs')
            configs.mkdir()
            for look, night in start_card.LOOK:
                Path(configs, 'look.json').write_text(json.dumps({'background': look}, ensure_ascii=False), 'utf-8')
                Path(configs, 'ui_config.json').write_text(json.dumps({'theme': 'dark' if night else 'light'}), 'utf-8')
                self.assertIs(start_card.look(Path(folder)), start_card.LOOK[look, night])
            for file in configs.iterdir():
                file.write_text('坏了', 'utf-8')
            self.assertIn(start_card.look(Path(folder)), (start_card.LOOK['纯色', True], start_card.LOOK['纯色', False]))

    def test_card_needs_only_the_standard_library(self):
        """小进程不读第三方包，才能在主程序忙着导入时马上出来。"""
        import ast
        tree = ast.parse(Path(start_card.__file__).read_text('utf-8'))
        names = {name.name.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for name in node.names}
        names |= {node.module.split('.')[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        self.assertLessEqual(names, sys.stdlib_module_names)


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows 的画图接口')
class HandOverTests(unittest.TestCase):
    """卡片进程自己的一轮：用模拟时钟走，窗口换成记录。"""

    def play(self, line, at=2., *, zoomed=False, animations=True, memory=None):
        clock, shown, lifted, told = [0.], [], [], threading.Event()
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        if memory is not None:
            (folder/'cache').mkdir()
            (folder/'cache'/'start_seconds.txt').write_text(memory)

        class Window:
            scale, user = 1., Mock(**{'IsZoomed.return_value': zoomed})

            def __init__(window):
                window.user.GetWindowRect.side_effect = lambda _, place: place.__setitem__(slice(0, 4), (300, 200, 900, 700))
                window.user.SystemParametersInfoW.side_effect = lambda a, b, found, c: setattr(found._obj, 'value', animations)

            def show(window, canvas, alpha, drop):
                shown.append((clock[0], alpha, drop))
                self.pass_time(clock, at, told)

            def lift(window, main, place, drop, alpha):
                lifted.append((main, drop and place[1]+drop, alpha))

            def wait(window, began, least):
                clock[0] += least

        def pause(seconds):
            clock[0] += seconds
            self.pass_time(clock, at, told)

        stdin = SimpleNamespace(readline=lambda: told.wait(5) and line)
        with patch.object(start_card, 'Window', Window), patch.object(start_card.sys, 'stdin', stdin), \
                patch.object(start_card, 'time', SimpleNamespace(perf_counter=lambda: clock[0], sleep=pause)):
            start_card.run(folder)
        file = folder/'cache'/'start_seconds.txt'
        return clock[0], shown, lifted, file.read_text() if file.is_file() else None

    @staticmethod
    def pass_time(clock, at, told):
        if clock[0] >= at and not told.is_set():
            told.set()
            time.sleep(.05)  # 等读标准输入的线程收下

    def test_window_floats_up_into_its_own_place(self):
        end, shown, lifted, saved = self.play('77\n')
        self.assertLess(end, 2.+start_card.SWAP+.2)
        self.assertEqual({main for main, _, _ in lifted}, {77})
        alphas, tops = [a for _, _, a in lifted], [y for _, y, _ in lifted if y]
        self.assertEqual((alphas, alphas[0], alphas[-1]), (sorted(alphas), 0, 255))
        self.assertGreater(tops[0], 200)
        self.assertEqual(lifted[-1][1], 0, '最后停在原来的位置')
        self.assertAlmostEqual(shown[0][1], 0.)
        self.assertGreater(max(alpha for _, alpha, _ in shown), .99)
        self.assertAlmostEqual(shown[-1][1], 0., places=2)
        self.assertAlmostEqual(float(saved), 2., delta=.1)

    def test_maximised_window_only_fades(self):
        _, _, lifted, _ = self.play('77\n', zoomed=True)
        self.assertEqual({y for _, y, _ in lifted}, {None})
        self.assertEqual(lifted[-1][2], 255)

    def test_program_that_ends_early_takes_the_card_away(self):
        for line in ('', '0\n'):
            end, shown, lifted, saved = self.play(line, memory='坏了' if line else '3')
            self.assertLess(end, 2.+start_card.OUT+.2)
            self.assertFalse(lifted)
            self.assertAlmostEqual(shown[-1][1], 0., places=2)
            self.assertEqual(saved, '坏了' if line else '3')

    def test_without_animations_everything_is_in_place_at_once(self):
        _, shown, lifted, _ = self.play('77\n', animations=False)
        self.assertEqual({(alpha, drop) for _, alpha, drop in shown}, {(1., 0.)})
        self.assertEqual([alpha for _, _, alpha in lifted], [255])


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

        startup.create(factory, config, lambda hwnd: calls.append('关闭') or bool(hwnd))
        self.assertEqual(config['ocr'], build_config('test.exe')['ocr'])
        preview.on_show_main_window(window)
        self.assertTrue(controller.ocr_loading())
        self.assertFalse(calls)
        self.assertEqual(window.windowOpacity(), 0)     # 画好以前看不见空窗口
        window.show()
        until = time.monotonic()+3
        while not executor._ocr_init_thread and time.monotonic() < until:
            self.app.processEvents()
        self.assertEqual(window.windowOpacity(), 1)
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
