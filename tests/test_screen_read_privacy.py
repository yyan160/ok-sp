"""诊断 OCR/预览路径必须复用框架 blur_area 保护 UID，不暴露给可复制文本。"""
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

try:
    import numpy as np
except ModuleNotFoundError:
    np = None

from src.config import blur_area
from src.tasks import PreviewTask as preview_module
from src.tasks import ScreenReadTask as module


@unittest.skipIf(np is None, '需要 NumPy')
class ScreenReadPrivacyTests(unittest.TestCase):
    def test_ocr_and_preview_receive_blurred_frame(self):
        # 合成 1920x1080 帧，UID 区域填满高亮标记；原始帧不得被改写。
        frame = np.full((1080, 1920, 3), 40, np.uint8)
        uid = (30, 1045, 240, 1078)
        frame[uid[1]:uid[3], uid[0]:uid[2]] = (255, 255, 255)
        raw = frame.copy()

        ocr_input = []
        emitted = []
        task = module.ScreenReadTask.__new__(module.ScreenReadTask)
        task.config = {'最低置信度（%）': 60, '同时预览截图': True}
        task.info_set = lambda *_args: None
        task.log_info = lambda *_args: None
        task.log_error = lambda *_args: None
        task.next_frame = lambda: frame
        task.ocr = lambda frame=None, **_kw: (ocr_input.append(frame), [])[1]

        fake_og = SimpleNamespace(
            config={'blur_area': blur_area},
            global_config=None,
            my_app=SimpleNamespace(ready=SimpleNamespace(emit=lambda *a: emitted.append(a))),
        )
        with patch.object(module, 'og', fake_og):
            task.run()

        # 原始帧未被改写
        self.assertTrue(np.array_equal(frame, raw))
        self.assertEqual(len(ocr_input), 1)
        self.assertEqual(len(emitted), 1)
        ocr_frame, preview = ocr_input[0], emitted[0][0]
        self.assertIsNotNone(preview)
        # 交给 OCR 和预览的帧，UID 区都不应保留原始白色标记
        self.assertLess(int(ocr_frame[uid[1]:uid[3], uid[0]:uid[2]].max()), 200,
                        'OCR 输入帧的 UID 区应已被模糊')
        self.assertTrue(np.array_equal(ocr_frame, preview),
                        '预览帧应与 OCR 输入一致，同样已脱敏')
        # 非 UID 区域应保持不变
        self.assertTrue(np.array_equal(ocr_frame[:1000], raw[:1000]))


@unittest.skipIf(np is None, '需要 NumPy')
class PreviewTaskPrivacyTests(unittest.TestCase):
    def test_preview_receives_blurred_frame(self):
        frame = np.full((1080, 1920, 3), 40, np.uint8)
        uid = (30, 1045, 240, 1078)
        frame[uid[1]:uid[3], uid[0]:uid[2]] = (255, 255, 255)
        raw = frame.copy()

        emitted = []
        task = preview_module.PreviewTask.__new__(preview_module.PreviewTask)
        task.config = {'保存到截图目录': False}
        task.info_set = lambda *_args: None
        task.log_info = lambda *_args: None
        task.log_error = lambda *_args: None
        task.next_frame = lambda: frame
        task.screenshot = lambda *_args, **_kw: self.fail('未开启保存到截图目录')

        fake_og = SimpleNamespace(
            config={'blur_area': blur_area},
            global_config=None,
            my_app=SimpleNamespace(ready=SimpleNamespace(emit=lambda *a: emitted.append(a))),
        )
        with patch.object(preview_module, 'og', fake_og):
            task.run()

        self.assertTrue(np.array_equal(frame, raw), '原始帧不得被改写')
        self.assertEqual(len(emitted), 1)
        preview = emitted[0][0]
        self.assertIsNotNone(preview)
        self.assertLess(int(preview[uid[1]:uid[3], uid[0]:uid[2]].max()), 200,
                        '预览帧的 UID 区应已被模糊')
        self.assertTrue(np.array_equal(preview[:1000], raw[:1000]))


@unittest.skipIf(np is None, '需要 NumPy')
class OcrButtonPrivacyTests(unittest.TestCase):
    """连接状态里的「OCR」按钮由框架提供，结果会写进日志和 ocr_result.txt。"""
    def press(self, frame, paused=False, blur=blur_area):
        import ok
        from ok.ui.qt.shell import diagnostics
        from ok.ui.qt.util import Alert
        from src import ocr_button
        self.addCleanup(setattr, diagnostics, '_ocr_log', diagnostics._ocr_log)
        ocr_button.install()
        seen, alerts, opened = [], [], []
        # 和框架的 ocr 一样：没给画面就自己取没遮过的那张
        task = SimpleNamespace(ocr=lambda frame=None, **kw: seen.append((raw if frame is None else frame, kw)) or [box])
        box, raw = SimpleNamespace(name='旅馆', confidence=.99), frame
        with TemporaryDirectory() as folder:
            og = SimpleNamespace(config={'blur_area': blur}, global_config=None,
                                 ok=SimpleNamespace(screenshot=SimpleNamespace(screenshot_folder=folder)),
                                 executor=SimpleNamespace(paused=paused, frame=frame, get_all_tasks=lambda: [task]))
            with patch.object(ok, 'og', og), patch.object(diagnostics, 'open_explorer_folder', opened.append), \
                    patch.object(Alert, 'alert_info', alerts.append), patch.object(Alert, 'alert_error', alerts.append):
                diagnostics.ocr_log()
                for thread in [t for t in threading.enumerate() if t.name == 'OcrLog']:
                    thread.join(20)
            file = Path(folder, 'ocr_result.txt')
            return seen, alerts, opened, file.read_text(encoding='utf-8') if file.exists() else None

    def test_uid_is_hidden_before_the_text_is_read_and_logged(self):
        for width, height in ((3840, 2160), (2560, 1440), (1920, 1080), (1280, 720)):
            with self.subTest(width=width):
                frame = np.full((height, width, 3), 40, np.uint8)
                uid = np.s_[height*1045//1080+1:height*1078//1080, width*30//1920+1:width*240//1920]
                frame[uid] = 255
                raw = frame.copy()
                seen, alerts, opened, text = self.press(frame)
                self.assertEqual((len(seen), len(alerts), len(opened)), (1, 1, 1), alerts)
                view, options = seen[0]
                self.assertEqual(options, {'log': True, 'screenshot': True})
                self.assertLess(int(view[uid].max()), 200)
                self.assertTrue(np.array_equal(view[:height*1000//1080], raw[:height*1000//1080]))
                self.assertTrue(np.array_equal(frame, raw), '原始帧不得被改写')
                self.assertTrue(text.startswith('旅馆, '), text)

    def test_nothing_is_read_when_the_uid_could_not_be_hidden(self):
        from ok import Box
        broken = {'没有设置': None, '不是函数': 'blur', '没有给出区域': lambda w, h: None, '计算出错': lambda w, h: 1/0,
                  '区域在画面外': lambda w, h: Box(w+10, h+10, to_x=w+50, to_y=h+50), '区域不对': lambda w, h: [object()]}
        for name, blur in broken.items():
            with self.subTest(name):
                seen, alerts, opened, text = self.press(np.full((1080, 1920, 3), 40, np.uint8), blur=blur)
                self.assertEqual((seen, opened, text), ([], [], None))
                self.assertEqual(alerts, ['没能遮住左下角的 UID，这次没有认字。'])

    def test_nothing_is_read_without_a_picture_or_while_paused(self):
        for frame, paused in ((None, False), (np.zeros((1080, 1920, 3), np.uint8), True)):
            seen, alerts, opened, text = self.press(frame, paused)
            self.assertEqual((seen, len(alerts), opened, text), ([], 1, [], None))


if __name__ == '__main__':
    unittest.main()