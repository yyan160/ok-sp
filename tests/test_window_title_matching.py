"""窗口标题匹配：真实 OK find_hwnd 接受尾部空格，拒绝相似标题。只用内存中的假窗口数据，不枚举真实桌面。"""
import json
import sys
import types
import unittest
from unittest.mock import patch

from src import child_session_agent as agent, config as app_config
from src.config import GAME_CLASS, GAME_EXE, GAME_TITLE_RE


class TitlePatternTests(unittest.TestCase):
    def test_host_and_agent_use_the_same_pattern(self):
        self.assertEqual(agent.GAME_TITLE_RE.pattern, GAME_TITLE_RE.pattern)
        for title in ('SilverPalace', 'SilverPalace ', 'SilverPalace  ', 'SilverPalace \t '):
            with self.subTest(title=title):
                self.assertIsNotNone(GAME_TITLE_RE.search(title))
        for title in ('SilverPalace Helper', 'SilverPalace2', 'xSilverPalace', 'Silver Palace', 'silverpalace',
                      'SilverPalace\nHelper', 'SilverPalaces', ''):
            with self.subTest(title=title):
                self.assertIsNone(GAME_TITLE_RE.search(title))


@unittest.skipUnless(sys.platform == 'win32', 'Requires Windows and ok-script')
class WindowsFrameworkMatchingTests(unittest.TestCase):
    def setUp(self):
        self.rows = {}

    def add(self, title, *, exe=GAME_EXE, cls=GAME_CLASS, size=(1920, 1080)):
        hwnd = 100 + len(self.rows)
        self.rows[hwnd] = title, exe, cls, size
        return hwnd

    def find(self, title):
        from ok.util import win32_window
        known = lambda hwnd: hwnd in self.rows
        gui = types.SimpleNamespace(
            IsWindow=known, IsWindowEnabled=known, IsWindowVisible=known,
            GetClassName=lambda hwnd: self.rows[hwnd][2], GetWindowText=lambda hwnd: self.rows[hwnd][0],
            EnumWindows=lambda callback, extra: [callback(hwnd, extra) for hwnd in list(self.rows)])
        with patch.object(win32_window, 'win32gui', gui), \
                patch.object(win32_window, 'get_exe_by_hwnd',
                             lambda hwnd: (self.rows[hwnd][1], 'C:/Mock/' + self.rows[hwnd][1], '')), \
                patch.object(win32_window, 'get_window_bounds', lambda hwnd: (0, 0, 0, 0, *self.rows[hwnd][3], 1.0)), \
                patch.object(win32_window, 'get_player_id_from_cmdline', lambda cmd: 0):
            return win32_window.find_hwnd(title, [GAME_EXE], 0, 0, class_name=GAME_CLASS)[1]

    def test_host_and_child_entries_share_the_pattern(self):
        from src import windows
        for config in (windows.game_config(), windows.connect_child_session()):
            self.assertIs(config['windows']['title'], GAME_TITLE_RE)
            self.assertEqual((config['windows']['exe'], config['windows']['hwnd_class']), ([GAME_EXE], GAME_CLASS))

    def test_framework_accepts_trailing_spaces_that_a_string_title_misses(self):
        for title in ('SilverPalace', 'SilverPalace ', 'SilverPalace  '):
            with self.subTest(title=title):
                self.rows.clear()
                self.assertEqual(self.find(GAME_TITLE_RE), 0)
                hwnd = self.add(title)
                self.assertEqual(self.find(GAME_TITLE_RE), hwnd)
        self.assertEqual(self.find('SilverPalace'), 0)

    def test_framework_rejects_similar_titles_other_programs_and_classes(self):
        for wrong in (dict(title='SilverPalace Helper'), dict(title='SilverPalace2'), dict(title='xSilverPalace'),
                      dict(title='SilverPalace  ', exe='OtherGame.exe'),
                      dict(title='SilverPalace  ', cls='OtherWindow')):
            with self.subTest(wrong=wrong):
                self.rows.clear()
                self.add(**wrong)
                self.assertEqual(self.find(GAME_TITLE_RE), 0)
                real = self.add('SilverPalace  ')
                self.assertEqual(self.find(GAME_TITLE_RE), real)

    def test_child_window_spec_drops_the_compiled_title(self):
        """因此 agent 必须自己核对标题，见 tests/child_agent_e2e.py。"""
        from ok.child_session import host
        from src import windows
        spec = json.loads(json.dumps(host.window_spec(windows.connect_child_session()['windows'])))
        self.assertEqual(spec, {'exe': [GAME_EXE], 'hwnd_class': GAME_CLASS, 'title': None})

    def test_identity_keeps_the_raw_title(self):
        row = (555, 'SilverPalace  ', GAME_EXE, 'C:/Mock/' + GAME_EXE)
        self.assertEqual(app_config.game_window([row], lambda hwnd: GAME_CLASS), row)


if __name__ == '__main__':
    unittest.main()
