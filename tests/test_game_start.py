from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.config import GAME_EXE
from src.game_start import (
    LauncherPlay, LauncherWindow, TAPTAP_URL, _click_screen_point, _exposed,
    _extract_play_box, native_launcher, request_start,
)


class GameStartTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.desktop = Path(temp.name).resolve()
        self.shortcut = self.desktop / '白银之城.url'
        self.sent = []

    def install(self, url=TAPTAP_URL):
        self.shortcut.write_text('[InternetShortcut]\nURL=' + url + '\nIconIndex=0', encoding='utf-16')

    def start(self, *processes):
        return request_start(self.desktop, processes, lambda url: self.sent.append(url) or True)

    def test_only_fixed_taptap_target(self):
        self.install()
        self.start()
        self.assertEqual(self.sent, [TAPTAP_URL])

    def test_bad_shortcuts_never_dispatch(self):
        with self.assertRaises(RuntimeError):
            self.start()
        for url in ('file:///x', TAPTAP_URL.replace('754910', '1'), TAPTAP_URL + '&x=1',
                    TAPTAP_URL + '\nURL=other', TAPTAP_URL.replace('true', 'false')):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                self.install(url)
                self.start()
        self.assertFalse(self.sent)

    def test_existing_game_or_launcher_is_not_started_twice(self):
        self.install()
        for name, path in ((GAME_EXE.upper(), None),
                           ('launcher.exe', 'D:/TapTap/PC Games/754910/taptap/Launcher.exe'),
                           ('Launcher.exe', 'D:/SilverPalaceLauncherGlobal/Launcher.exe'),
                           ('SilverPalaceLauncherGlobal.exe', None)):
            self.start(SimpleNamespace(info={'name': name}, exe=lambda: path))
        self.assertFalse(self.sent)

    def test_matching_native_install_starts_signed_launcher_not_client(self):
        root = self.desktop / 'SilverPalaceLauncherCN'
        game = root / 'Silver Palace' / 'SilverPalace' / 'Binaries' / 'Win64' / GAME_EXE
        game.parent.mkdir(parents=True)
        game.touch()
        launcher = root / 'Launcher.exe'
        launcher.touch()
        unrelated = self.desktop / GAME_EXE
        unrelated.touch()
        self.assertIsNone(native_launcher(unrelated))
        dispatch = Mock(return_value=True)
        with patch('src.game_start.trusted_native_launcher', return_value=True) as check:
            request_start(self.desktop, (), Mock(), game_path=str(game), open_launcher=dispatch)
            check.assert_called_once_with(launcher)
            dispatch.assert_called_once_with(launcher)
        dispatch.reset_mock()
        with patch('src.game_start.trusted_native_launcher', return_value=False):
            with self.assertRaisesRegex(RuntimeError, '签名'):
                request_start(self.desktop, (), Mock(), game_path=str(game), open_launcher=dispatch)
            dispatch.assert_not_called()

    def test_reuses_native_launcher_process_with_no_window(self):
        proc = SimpleNamespace(info={'name': 'SilverPalaceLauncherCN.exe'})
        self.assertIn('启动器', self.start(proc))
        self.assertFalse(self.sent)

    @patch.dict(sys.modules, {'winreg': None})
    def test_missing_global_launcher_does_not_fall_back_to_taptap(self):
        self.install()
        root = self.desktop / 'SilverPalaceLauncherGlobal'
        game = root / 'Silver Palace' / 'SilverPalace' / 'Binaries' / 'Win64' / GAME_EXE
        game.parent.mkdir(parents=True)
        game.touch()
        dispatch = Mock()
        with self.assertRaisesRegex(RuntimeError, '国际服安装目录'):
            request_start(self.desktop, (), lambda url: self.sent.append(url) or True,
                          game_path=game, open_launcher=dispatch)
        dispatch.assert_not_called()
        self.assertFalse(self.sent)

    def test_protocol_error_does_not_retry(self):
        self.install()
        with self.assertRaises(RuntimeError):
            request_start(self.desktop, (), lambda url: self.sent.append(url))
        self.assertEqual(self.sent, [TAPTAP_URL])

    def test_portable_start_does_not_require_psutil(self):
        self.install()
        with patch.dict(sys.modules, {'psutil': None}):
            self.start()
            self.start(SimpleNamespace(info={'name': GAME_EXE.upper()}))
        self.assertEqual(self.sent, [TAPTAP_URL])


@unittest.skipUnless(sys.platform == 'win32', '需要 Windows Win32 窗口命中测试')
class LauncherExposureTests(unittest.TestCase):
    def setUp(self):
        self.target = SimpleNamespace(hwnd=16, pid=17)
        self.button = SimpleNamespace(
            CurrentBoundingRectangle=SimpleNamespace(left=100, top=200, right=300, bottom=248))

    def test_interior_points_all_hitting_the_launcher_root_are_exposed(self):
        with patch('win32gui.WindowFromPoint', return_value=500) as hit, \
            patch('win32gui.GetAncestor', return_value=16), \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, 17)):
            self.assertTrue(_exposed(self.button, self.target))
            self.assertGreaterEqual(hit.call_count, 100)
            for call in hit.call_args_list:
                x, y = call.args[0]
                self.assertTrue(100 < x < 300 and 200 < y < 248)

    def test_overlay_or_other_process_window_covering_any_sample_is_rejected(self):
        seen = []

        def covered_midway(point):
            seen.append(point)
            return 600 if len(seen) == 40 else 500

        with patch('win32gui.WindowFromPoint', side_effect=covered_midway), \
             patch('win32gui.GetAncestor', side_effect=lambda hwnd, _flag: 16 if hwnd == 500 else 99), \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, 17)):
            self.assertFalse(_exposed(self.button, self.target))
            self.assertEqual(len(seen), 40)
        with patch('win32gui.WindowFromPoint', return_value=500), \
             patch('win32gui.GetAncestor', return_value=16), \
             patch('win32process.GetWindowThreadProcessId', return_value=(1, 99)):
            self.assertFalse(_exposed(self.button, self.target))

    def test_missing_tiny_or_failing_bounds_cannot_be_called_exposed(self):
        self.assertFalse(_exposed(SimpleNamespace(), self.target))
        self.button.CurrentBoundingRectangle = SimpleNamespace(left=100, top=200, right=104, bottom=248)
        self.assertFalse(_exposed(self.button, self.target))
        self.button.CurrentBoundingRectangle = SimpleNamespace(left=100, top=200, right=300, bottom=248)
        with patch('win32gui.WindowFromPoint', side_effect=OSError('desktop unavailable')):
            self.assertFalse(_exposed(self.button, self.target))


LEFTDOWN, LEFTUP = 0x0002, 0x0004


class LauncherActivateAndOcrFallbackTests(unittest.TestCase):
    def setUp(self):
        self.launcher = Path('D:/Games/SilverPalaceLauncherCN/Launcher.exe')
        self.target = LauncherWindow(16, 17, 5.0, self.launcher, (1, 2, 3))
        self.play = LauncherPlay()
        self.seen = ([self.target], False)
        self.rect = (100, 100, 1380, 820)
        self.found = ((1200, 700), self.rect, None)
        self.enterContext(patch('src.game_start._game_process_present', return_value=False))
        self.enterContext(patch('src.game_start.trusted_native_launcher', return_value=True))
        self.enterContext(patch('src.game_start._user_input_busy', return_value=False))

    def test_background_and_minimized_launcher_is_activated_with_attempt_limit(self):
        with patch('src.game_start._launcher_windows', return_value=self.seen), \
             patch.object(self.play, '_in_front', side_effect=lambda t: (self.play._wait('background'), False)[1]), \
             patch('src.game_start._activate_launcher_window', return_value='foreground') as activate:
            for _ in range(6):
                self.play._next_poll = 0.0
                self.assertIsNone(self.play.poll(lambda: False))
            self.assertEqual(activate.call_count, 4)
            activate.assert_called_with(self.target)

    def test_tray_hidden_launcher_reopens_once_when_show_returns_reopen(self):
        def list_windows(*, include_hidden=False):
            return self.seen if include_hidden else ([], False)

        with patch('src.game_start._launcher_windows', side_effect=list_windows), \
             patch('src.game_start._activate_launcher_window', return_value='reopen') as activate, \
             patch('src.game_start.os.startfile', create=True) as startfile:
            self.assertIsNone(self.play.poll(lambda: False))
            self.play._next_poll = 0.0
            self.assertIsNone(self.play.poll(lambda: False))
            self.assertEqual(activate.call_count, 2)
            startfile.assert_called_once_with(str(self.launcher), cwd=str(self.launcher.parent))

    def test_hidden_launcher_from_another_region_is_not_activated(self):
        game_path = 'D:/Games/SilverPalaceLauncherCN/Silver Palace/SilverPalace/Binaries/Win64/SilverPalace.exe'
        play = LauncherPlay(game_path=game_path)
        hidden_global = LauncherWindow(18, 19, 5.0, Path('D:/Games/SilverPalaceLauncherGlobal/Launcher.exe'), (4, 5, 6))

        def list_windows(*, include_hidden=False):
            return ([hidden_global], False) if include_hidden else ([], False)

        with patch('src.game_start._launcher_windows', side_effect=list_windows), \
             patch('src.game_start._activate_launcher_window') as activate, \
             patch('src.game_start.os.startfile', create=True) as startfile:
            self.assertIsNone(play.poll(lambda: False))
            self.assertEqual(play.state, 'missing')
            activate.assert_not_called()
            startfile.assert_not_called()

    def test_poll_with_expected_launcher_stops_before_activation_or_ocr(self):
        unexpected = LauncherWindow(18, 19, 5.0, self.launcher, (4, 5, 6))
        with patch('src.game_start._launcher_windows', return_value=self.seen), \
             patch.object(self.play, '_in_front', return_value=True), \
             patch('src.game_start._activate_launcher_window') as activate, \
             patch('src.game_start._run_uia') as uia, \
             patch('src.game_start._ocr_find_play_point') as ocr:
            self.assertIsNone(self.play.poll(lambda: False, expected=unexpected))
            self.assertEqual(self.play.state, 'region')
            activate.assert_not_called()
            uia.assert_not_called()
            ocr.assert_not_called()

    def test_ocr_fallback_clicks_once_for_uia_no_button_no_invoke_and_unread_ui(self):
        for state in ('no_button', 'no_invoke', 'unread_ui'):
            with self.subTest(state=state):
                play = LauncherPlay()
                uia_side_effect = (
                    RuntimeError('uia timeout')
                    if state == 'unread_ui'
                    else (lambda fn, p=play, s=state: p._wait(s))
                )
                with patch('src.game_start._launcher_windows', return_value=self.seen), \
                     patch.object(play, '_in_front', return_value=True), \
                     patch('src.game_start._run_uia', side_effect=uia_side_effect), \
                     patch('src.game_start._ocr_find_play_point', return_value=self.found) as ocr, \
                     patch('src.game_start._point_belongs_to_window', return_value=True), \
                     patch('src.game_start._click_screen_point', return_value=True) as click:
                    self.assertEqual(play.poll(lambda: False), 'invoked')
                    self.assertEqual(play.state, 'invoked')
                    ocr.assert_called_once()
                    click.assert_called_once_with(self.target.hwnd, (1200, 700), rect=self.rect, pid=self.target.pid)
                    play._next_poll = 0.0
                    self.assertIsNone(play.poll(lambda: False))
                    click.assert_called_once()

    def test_ocr_fallback_skips_popup_label_disabled_covered_and_occluded(self):
        for state in ('popup', 'label', 'disabled', 'covered'):
            with self.subTest(state=state):
                play = LauncherPlay()
                with patch('src.game_start._launcher_windows', return_value=self.seen), \
                     patch.object(play, '_in_front', return_value=True), \
                     patch('src.game_start._run_uia', side_effect=lambda fn, s=state: play._wait(s, '更新')), \
                     patch('src.game_start._ocr_find_play_point') as ocr:
                    self.assertIsNone(play.poll(lambda: False))
                    self.assertEqual(play.state, state)
                    ocr.assert_not_called()

        # Occluded target point does not click and preserves original UIA state
        play = LauncherPlay()
        with patch('src.game_start._launcher_windows', return_value=self.seen), \
             patch.object(play, '_in_front', return_value=True), \
             patch('src.game_start._run_uia', side_effect=lambda fn: play._wait('no_button')), \
             patch('src.game_start._ocr_find_play_point', return_value=self.found), \
             patch('src.game_start._point_belongs_to_window', return_value=False), \
             patch('src.game_start._click_screen_point', return_value=True) as click:
            self.assertIsNone(play.poll(lambda: False))
            self.assertEqual(play.state, 'no_button')
            self.assertFalse(play.attempted)
            click.assert_not_called()

    def test_ocr_click_abort_resets_attempted_and_error_marks_uncertain(self):
        with patch('src.game_start._launcher_windows', return_value=self.seen), \
             patch.object(self.play, '_in_front', return_value=True), \
             patch('src.game_start._run_uia', side_effect=lambda fn: self.play._wait('no_button')), \
             patch('src.game_start._ocr_find_play_point', return_value=self.found), \
             patch('src.game_start._point_belongs_to_window', return_value=True), \
             patch('src.game_start._click_screen_point', return_value=False):
            self.assertIsNone(self.play.poll(lambda: False))
            self.assertFalse(self.play.attempted)
            self.assertEqual(self.play.state, 'no_button')

        with patch('src.game_start._launcher_windows', return_value=self.seen), \
             patch.object(self.play, '_in_front', return_value=True), \
             patch('src.game_start._run_uia', side_effect=lambda fn: self.play._wait('no_button')), \
             patch('src.game_start._ocr_find_play_point', return_value=self.found), \
             patch('src.game_start._point_belongs_to_window', return_value=True), \
             patch('src.game_start._click_screen_point', side_effect=OSError('send failed')):
            self.play._next_poll = 0.0
            self.assertEqual(self.play.poll(lambda: False), 'uncertain')
            self.assertTrue(self.play.attempted)
            self.assertEqual(self.play.state, 'uncertain')

    def test_extract_play_box_filters_non_play_top_and_duplicate(self):
        box = lambda x, y: [[x - 40, y - 15], [x + 40, y - 15], [x + 40, y + 15], [x - 40, y + 15]]
        center, _ = _extract_play_box([
            (box(1000, 650), ('开始游戏', 0.96)),
            (box(300, 200), ('开始游戏', 0.99)),  # 上半区公告忽略
            (box(900, 650), ('更新日志', 0.98)),
        ], 1280, 720)
        self.assertEqual(center, (1000.0, 650.0))

        for bad in (
            [(box(1000, 650), ('更新', 0.99))],
            [(box(1000, 650), ('登录', 0.99))],
            [(box(1000, 650), ('开始游戏', 0.50))],
            [(box(900, 650), ('开始游戏', 0.95)), (box(1100, 650), ('开始游戏', 0.95))],
        ):
            center, _ = _extract_play_box(bad, 1280, 720)
            self.assertIsNone(center)

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows Win32 API')
    def test_click_screen_point_allows_small_dpi_rounding_offset_and_rejects_large_or_busy(self):
        self.enterContext(patch('win32gui.GetWindowRect', return_value=self.rect))
        with patch('src.game_start._user_input_busy', return_value=False), \
             patch('src.game_start._point_belongs_to_window', return_value=True), \
             patch('win32gui.GetForegroundWindow', return_value=16), \
             patch('win32gui.GetCursorPos', return_value=(2008, 1015)), \
             patch('win32api.SetCursorPos') as set_pos, \
             patch('win32api.mouse_event') as mouse_ev, \
             patch('src.game_start.time.sleep'):
            self.assertTrue(_click_screen_point(16, (2007, 1016), rect=self.rect, pid=17))
            set_pos.assert_called_once_with((2007, 1016))
            self.assertEqual(mouse_ev.call_count, 2)

        with patch('src.game_start._user_input_busy', return_value=False), \
             patch('src.game_start._point_belongs_to_window', return_value=True), \
             patch('win32gui.GetForegroundWindow', return_value=16), \
             patch('win32gui.GetCursorPos', return_value=(2050, 1016)), \
             patch('win32api.SetCursorPos'), \
             patch('win32api.mouse_event') as mouse_ev, \
             patch('src.game_start.time.sleep'):
            self.assertFalse(_click_screen_point(16, (2007, 1016), rect=self.rect, pid=17))
            mouse_ev.assert_not_called()

        with patch('src.game_start._user_input_busy', return_value=True), \
             patch('win32api.SetCursorPos') as set_pos, \
             patch('win32api.mouse_event') as mouse_ev:
            self.assertFalse(_click_screen_point(16, (2007, 1016), rect=self.rect, pid=17))
            set_pos.assert_not_called()
            mouse_ev.assert_not_called()

    def _desk(self):
        """前台启动器的替身：识别和点击都走真实代码，每一步都可以让窗口移动或报错，记下光标和按键。"""
        import numpy as np
        desk = SimpleNamespace(rect=self.rect, texts=[('开始游戏', .99)], cursor=[], buttons=[], step=lambda name: None)

        def capture(_):
            left, top, right, bottom = desk.rect
            return np.zeros((bottom - top, right - left, 3), np.uint8), desk.rect

        def read(crop):
            height, width = crop.shape[:2]
            x, y = width * 3 / 4, height / 2
            box = [[x - 40, y - 15], [x + 40, y - 15], [x + 40, y + 15], [x - 40, y + 15]]
            desk.step('识别')
            return [[(box, text) for text in desk.texts]]

        def move(point):
            desk.cursor.append(point)
            desk.step('移动光标')

        for name, stub in {
            'src.game_start._launcher_windows': lambda **_: self.seen,
            'src.game_start._run_uia': lambda _: self.play._wait('no_button'),
            'src.game_start._capture_launcher_rect': capture,
            'src.game_start._get_ocr_lib': lambda **_: SimpleNamespace(ocr=read),
            'src.game_start._point_belongs_to_window': lambda *_: True,  # 旧坐标仍落在同一个窗口里
            'src.game_start.time.sleep': lambda _: desk.step('按住') if desk.buttons else None,
            'win32gui.IsIconic': lambda _: False,
            'win32gui.IsWindowEnabled': lambda _: True,
            'win32gui.GetForegroundWindow': lambda: self.target.hwnd,
            'win32gui.GetWindowRect': lambda _: desk.rect,
            'win32gui.GetCursorPos': lambda: desk.cursor[-1],
            'win32api.SetCursorPos': move,
            'win32api.mouse_event': lambda event, *_: desk.buttons.append(event),
        }.items():
            self.enterContext(patch(name, stub))
        return desk

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows Win32 API')
    def test_launcher_moved_or_resized_after_the_capture_is_read_again_instead_of_clicked(self):
        moved, resized = (240, 160, 1520, 880), (100, 100, 1700, 1000)
        for moment, rect in (('识别', moved), ('识别', resized), ('移动光标', moved), ('移动光标', resized)):
            with self.subTest(moment=moment, rect=rect):
                self.play = LauncherPlay()
                desk = self._desk()
                desk.step = lambda name: setattr(desk, 'rect', rect) if name == moment else None
                self.assertIsNone(self.play.poll(lambda: False))
                self.assertEqual(desk.buttons, [])
                self.assertEqual(desk.cursor, [] if moment == '识别' else [(1060, 640)])
                self.assertFalse(self.play.attempted)

                self.play._next_poll = 0.0
                self.assertEqual(self.play.poll(lambda: False), 'invoked')
                left, top, right, bottom = rect
                self.assertEqual(desk.cursor[-1], (left + (right - left) * 3 // 4, top + (bottom - top) * 3 // 4))
                self.assertEqual(desk.buttons, [LEFTDOWN, LEFTUP])

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows Win32 API')
    def test_error_while_the_button_is_down_releases_it_once_and_never_clicks_again(self):
        desk = self._desk()

        def fail(name):
            if name == '按住':
                raise OSError('interrupted')

        desk.step = fail
        self.assertEqual(self.play.poll(lambda: False), 'uncertain')
        self.assertEqual(desk.buttons, [LEFTDOWN, LEFTUP])
        for _ in range(3):
            self.play._next_poll = 0.0
            self.assertIsNone(self.play.poll(lambda: False))
        self.assertEqual(self.play.state, 'uncertain')
        self.assertEqual(desk.buttons, [LEFTDOWN, LEFTUP])

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows Win32 API')
    def test_log_of_a_failed_read_has_reason_and_score_but_no_other_text(self):
        for texts, reason in (
            ([('测试账号A', .98), ('开始游戏', .5)], '读到 1 处，置信度 [0.5]'),
            ([('测试账号A', .98), ('开始游戏', .9), ('开始游戏', .8)], '读到 2 处，置信度 [0.9, 0.8]'),
            ([('测试账号A', .98)], '没有读到'),
        ):
            with self.subTest(reason=reason):
                self.play = LauncherPlay()
                desk = self._desk()
                desk.texts = texts
                with self.assertLogs('src.game_start', 'INFO') as logs:
                    self.assertIsNone(self.play.poll(lambda: False))
                self.assertIn(reason, ''.join(logs.output))
                self.assertNotIn('测试账号A', ''.join(logs.output))
                self.assertEqual(desk.buttons, [])
