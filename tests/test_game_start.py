from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.config import GAME_EXE
from src.game_start import TAPTAP_URL, _exposed, native_launcher, request_start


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
