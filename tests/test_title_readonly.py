"""本机与子会话共用标题识别。冷启动验证不创建真实窗口或输入驱动。"""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest


class TitleReaderTests(unittest.TestCase):
    def isolated(self, code):
        result = subprocess.run(
            [sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c',
             'import sys; sys.path.insert(0, sys.argv[1])\n' + code, str(Path(__file__).resolve().parents[1])],
            capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_enter_game_does_not_load_child_session(self):
        # 只 import launcher 查不到登录函数内的反向导入。让已运行的游戏走非标题页返回路径。
        self.isolated("""
from types import SimpleNamespace as NS
from unittest.mock import patch
from src import launcher

sys.modules['src.monthly_card'] = NS(MonthlyCard=lambda task: NS(target=lambda frame: None))
for path in ('client.exe', 'D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe'):
    driver = NS(identity=NS(path=path), hwnd_window=NS(visible_monitors=[]),
                size=(1920, 1080), check=lambda: None)
    driver.hwnd_window.visible_monitors.append(driver)
    task = NS(executor=None, next_frame=lambda: None)
    with patch('src.daily_flow.frame_gate.FrameGate.accept', return_value=None) as gate:
        launcher.enter_game(NS(foreground_input=lambda: driver), task, already_running=True)
        gate.assert_called_once()
    assert not driver.hwnd_window.visible_monitors
assert launcher._global_title_point(()) is None
blocked = {'src.child_session_agent', 'src.child_session_runtime', 'src.child_title'}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
""")

    def test_reader_is_portable_without_input_or_ocr_runtime(self):
        self.isolated("""
from src import title_readonly as reader
assert reader.title_screen(None, None) == ('unreadable', ())
assert not reader.title_entry_snapshot(None, None)
assert reader.task_start_page(None, None) is None
assert reader.global_title_target(()) == (None, None)
blocked = {'src.launcher', 'src.game_start', 'src.child_session_runtime', 'src.child_session_agent',
           'src.child_title', 'src.estate_live', 'ok', 'numpy', 'cv2', 'win32gui', 'PySide6'}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
""")

    def test_child_entry_keeps_the_original_reader_names(self):
        from src import child_session_runtime as rt, title_readonly as reader

        for name in ('title_screen', 'task_start_page', 'title_entry_snapshot'):
            self.assertIs(getattr(rt, '_' + name), getattr(reader, name))
        for name in ('TITLE_BUTTON_TEXT', 'TITLE_ENTRY_CENTER', 'TITLE_LOAD_TIMEOUT', 'TITLE_OCR_THRESHOLD'):
            self.assertEqual(getattr(rt, name), getattr(reader, name))


class GlobalTargetTests(unittest.TestCase):
    @staticmethod
    def box(name, x, y, width=60, height=24, confidence=.99):
        return SimpleNamespace(name=name, x=x, y=y, width=width, height=height, confidence=confidence)

    def setUp(self):
        self.title = [self.box('白银之城', 737, 434, 440, 106),
                      *(self.box(name, 1836, 258 + i * 100)
                        for i, name in enumerate(('公告', '设置', '登出', '修复')))]
        self.server = self.box('Asia', 906, 874, 108)
        self.prompt = self.box('Click to Start', 744, 742, 432, 40, .90)

    def check(self, boxes, kind=None, point=None):
        from src import launcher, title_readonly
        self.assertEqual(title_readonly.global_title_target(boxes), (kind, point))
        self.assertEqual(launcher._global_title_point(boxes), point)

    def test_server_required_for_wake_but_optional_for_visible_prompt(self):
        self.check(self.title)
        self.check(self.title + [self.server], 'wake', (960, 660))
        for server in ([], [self.server]):
            self.check(self.title + server + [self.prompt], 'confirm', (960, 762))
        for bad in (self.box('Asia', 830, 874), self.box('Asia', 906, 838),
                    self.box('Asia', 780, 874, 361), self.box('Asia', 906, 860, 108, 51)):
            self.check(self.title + [bad])

    def test_dialog_duplicate_server_or_missing_label_blocks_both_actions(self):
        for prompt in ([], [self.prompt]):
            boxes = self.title + [self.server] + prompt
            for i in range(len(self.title)):
                self.check(boxes[:i] + boxes[i + 1:])
            self.check(boxes + [self.box('停服维护公告', 820, 300, 280, 40)])
            self.check(boxes + [self.server])

    def test_prompt_must_be_unique_confident_and_inside_the_strict_bounds(self):
        boxes = self.title + [self.server]
        self.check(boxes + [self.prompt, self.prompt])
        for change in (dict(confidence=.899), dict(x=639), dict(x=849), dict(y=580),
                       dict(y=800), dict(width=99), dict(height=11)):
            with self.subTest(change=change):
                self.check(boxes + [SimpleNamespace(**(vars(self.prompt) | change))])
        # 错位落在区服栏区域内的 CLICKTOSTART 不能被误计为区服栏而触发唤醒，也不能绕过重复提示拒绝。
        in_server_band = self.box('Click to Start', 890, 868, 140, 28, .99)
        self.check(self.title + [in_server_band])
        self.check(self.title + [self.prompt, in_server_band])
        self.check(self.title + [self.server, self.box(None, 900, 700, 100, 20, None)], 'wake', (960, 660))
