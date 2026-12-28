"""#16 多分辨率：用模拟窗口核对绑定尺寸、移动后的点击落点和 OCR 裁区，不连接游戏。

estate_live 依赖 Windows 运行库。这里在隔离的 sys.modules 中用桩模块加载一份副本，
因此在任何系统上都能运行，也不会替换真实环境中已导入的模块。
"""
import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from src.resolution import unsupported_reason

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None

ROOT = Path(__file__).resolve().parents[1]
SIZES = ((1280, 720), (1366, 768), (1920, 1080))
HWND = 42


class FakeDesktop:
    """一个可以移动的游戏窗口。客户区左上角在屏幕上的位置由 origin 决定。"""

    def __init__(self, size):
        self.size = size
        self.origin = (100, 80)

    def to_screen(self, hwnd, point):
        assert hwnd == HWND
        return point[0] + self.origin[0], point[1] + self.origin[1]

    def window_at(self, pos):
        x, y = pos[0] - self.origin[0], pos[1] - self.origin[1]
        return HWND if 0 <= x < self.size[0] and 0 <= y < self.size[1] else 0


def load_live(desktop):
    """在桩模块环境里加载 estate_live 的独立副本。"""
    def module(name, **attrs):
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    class Interaction:
        def __init__(self, *args, **kwargs):
            raise AssertionError('测试不应创建真实输入')

    stubs = {
        'psutil': module('psutil', Process=lambda pid: SimpleNamespace(
            create_time=lambda: 1., exe=lambda: 'C:\\Game\\SilverPalaceClient-Win64-Shipping.exe')),
        'pywintypes': module('pywintypes', error=OSError),
        'win32api': module('win32api', GetAsyncKeyState=lambda key: 0),
        'win32gui': module('win32gui', ClientToScreen=desktop.to_screen, WindowFromPoint=desktop.window_at,
                           IsWindow=lambda hwnd: True, IsWindowVisible=lambda hwnd: True,
                           IsIconic=lambda hwnd: False, GetWindowText=lambda hwnd: 'SilverPalace',
                           GetClientRect=lambda hwnd: (0, 0) + tuple(desktop.size),
                           GetClassName=lambda hwnd: 'UnrealWindow'),
        'win32process': module('win32process', GetWindowThreadProcessId=lambda hwnd: (1, 4321)),
        'win32security': module('win32security'),
        'ok': module('ok'),
        'ok.device': module('ok.device'),
        'ok.device.capture_methods': module('ok.device.capture_methods'),
        'ok.device.capture_methods.windows_graphics': module(
            'ok.device.capture_methods.windows_graphics', WindowsGraphicsCaptureMethod=type('WGC', (), {})),
        'ok.device.interaction_methods': module('ok.device.interaction_methods'),
        'ok.device.interaction_methods.pynput': module(
            'ok.device.interaction_methods.pynput', PynputInteraction=Interaction),
    }
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location('estate_live_under_test', ROOT / 'src' / 'estate_live.py')
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
    return live


def make_driver(live, desktop):
    """跳过构造函数中的 Windows 检查，只保留 click_client 用到的状态。"""
    driver = object.__new__(live.LiveInput)
    driver.target, driver.size, driver.point = HWND, desktop.size, None
    driver.capture = SimpleNamespace(get_abs_cords=lambda x, y: desktop.to_screen(HWND, (x, y)))
    driver.clicks = []
    driver.clickable = lambda: True
    driver.check = lambda: None
    driver._any_input_held = lambda: False
    driver._cursor_near = lambda target_screen, tol: True
    # OK 的 Pynput 在移动时才把客户区坐标换成屏幕坐标，这里按当时的窗口位置换算。
    driver.move = lambda x, y: driver.clicks.append(desktop.to_screen(HWND, (x, y)))
    driver.click = lambda **kwargs: None
    return driver


class WindowSizeTests(unittest.TestCase):
    def test_required_sizes_bind_and_unsupported_ratio_explains(self):
        for size in SIZES:
            with self.subTest(size=size):
                self.assertIsNone(unsupported_reason(size))
        self.assertIn('不是 16:9', unsupported_reason((1920, 1200)))
        self.assertIn('不是 16:9', unsupported_reason((2560, 1080)))

    def test_window_identify_binds_supported_boundary_sizes(self):
        # 绑定（Window.identify）不能比输入层的 0.5% 规则更严，否则支持的尺寸连接不上。
        for size in SIZES + ((1592, 900), (1608, 900), (3582, 2025)):
            with self.subTest(size=size):
                desktop = FakeDesktop(size)
                window = load_live(desktop).Window.identify(HWND)
                self.assertEqual(window.size, size)
                self.assertIsNone(unsupported_reason(window.size))

    def test_unsupported_ratio_bound_window_stops_with_reason(self):
        # 绑定时 1.5% 内的窗口能连接，但 0.5% 以外的在创建输入前停止并说明原因。
        desktop = FakeDesktop((1610, 900))
        live = load_live(desktop)
        window = live.Window.identify(HWND)
        with patch.object(live, '_selected', window), \
                patch.object(live, 'LOCK', SimpleNamespace(exists=lambda: False)):
            with self.assertRaisesRegex(RuntimeError, '不是 16:9.*未发送输入'):
                live.LiveInput(live.WindowsGraphicsCaptureMethod())
        with self.assertRaisesRegex(RuntimeError, '16:9'):
            load_live(FakeDesktop((1920, 1200))).Window.identify(HWND)

    def test_click_follows_window_size_and_position(self):
        target = (526, 192, 1100, 286)  # 基准 1920×1080 下的目标框
        center = ((target[0] + target[2]) // 2, (target[1] + target[3]) // 2)
        for size in SIZES:
            desktop = FakeDesktop(size)
            live = load_live(desktop)
            driver = make_driver(live, desktop)
            w, h = size
            box = (target[0] * w / 1920, target[1] * h / 1080, target[2] * w / 1920, target[3] * h / 1080)
            for origin in ((100, 80), (733, 412), (0, 0)):
                with self.subTest(size=size, origin=origin):
                    desktop.origin = origin
                    driver.click_client('mail_entry', center, lambda: None)
                    sx, sy = driver.clicks[-1]
                    cx, cy = sx - origin[0], sy - origin[1]
                    self.assertTrue(box[0] <= cx < box[2] and box[1] <= cy < box[3], (cx, cy, box))
                    self.assertEqual(desktop.window_at((sx, sy)), HWND)

    def test_click_is_converted_exactly_once(self):
        # 识别坐标 → 客户区像素只换算一次；屏幕坐标只再加窗口原点，缩放比例不参与。
        for size in SIZES + ((2560, 1440), (3840, 2160)):
            desktop = FakeDesktop(size)
            driver = make_driver(load_live(desktop), desktop)
            for point in ((0, 0), (960, 540), (1595, 731), (1919, 1079)):
                expected = round(point[0] * size[0] / 1920), round(point[1] * size[1] / 1080)
                if expected[0] >= size[0] or expected[1] >= size[1]:
                    continue
                with self.subTest(size=size, point=point):
                    driver.click_client('mail_entry', point, lambda: None)
                    self.assertEqual(driver.clicks[-1], desktop.to_screen(HWND, expected))

    def test_click_outside_client_is_refused(self):
        desktop = FakeDesktop((1366, 768))
        driver = make_driver(load_live(desktop), desktop)
        for point in ((1920, 10), (10, 1080), (-1, 10)):
            with self.subTest(point=point), self.assertRaises(RuntimeError):
                driver.click_client('mail_entry', point, lambda: None)
        self.assertEqual(driver.clicks, [])

    def test_unsupported_ratio_stops_before_any_input(self):
        desktop = FakeDesktop((1920, 1200))
        live = load_live(desktop)
        window = live.Window(HWND, 1, 1., 'C:\\Game\\' + live.GAME_EXE, 'SilverPalace', live.GAME_CLASS, desktop.size)
        capture = live.WindowsGraphicsCaptureMethod()
        with patch.object(live, '_selected', window), \
                patch.object(live, 'LOCK', SimpleNamespace(exists=lambda: False)):
            with self.assertRaisesRegex(RuntimeError, '不是 16:9.*未发送输入'):
                live.LiveInput(capture)

    @unittest.skipIf(cv2 is None, '需要 OpenCV 和 NumPy')
    def test_ocr_crop_frames_same_text_at_each_size(self):
        from src.daily_flow.frame_gate import FrameGate
        from src.daily_flow.ocr import read_region_words
        region = (526, 192, 1100, 286)  # 咖啡工坊读取名称的裁区
        text_box = (600, 215, 1000, 265)  # 基准坐标下的文字所在位置
        seen = {}
        for size in SIZES:
            w, h = size
            native = np.zeros((h, w, 3), dtype=np.uint8)
            # 按客户区尺寸直接绘制，模拟游戏在该分辨率下渲染，而不是缩放 1920×1080 截图。
            l, t = round(text_box[0] * w / 1920), round(text_box[1] * h / 1080)
            r, b = round(text_box[2] * w / 1920), round(text_box[3] * h / 1080)
            cv2.rectangle(native, (l, t), (r - 1, b - 1), (255, 255, 255), -1)
            frame = FrameGate().accept(native, client_size=size)
            crops = []
            task = SimpleNamespace(ocr=lambda frame, **kwargs: crops.append(frame) or [])
            read_region_words(frame, task, *region)
            crop = crops[0]
            ys, xs = np.where(crop[:, :, 0] >= 128)
            with self.subTest(size=size):
                self.assertEqual(crop.shape[:2], ((region[3] - region[1]) * 2, (region[2] - region[0]) * 2))
                # 文字完整在裁区内：四周留有空白，没有被裁边截断。
                self.assertGreater(xs.min(), 0)
                self.assertGreater(ys.min(), 0)
                self.assertLess(xs.max(), crop.shape[1] - 1)
                self.assertLess(ys.max(), crop.shape[0] - 1)
            seen[size] = (xs.min(), ys.min(), xs.max(), ys.max())
        base = seen[(1920, 1080)]
        for size, bounds in seen.items():
            with self.subTest(compare=size):
                # 裁区放大 2 倍，允许各边 6 像素（基准约 3 像素）的取整误差。
                self.assertTrue(all(abs(a - c) <= 6 for a, c in zip(bounds, base)), (bounds, base))


if __name__ == '__main__':
    unittest.main()
