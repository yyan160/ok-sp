"""#144 核对 ok-script 3.0.26 原生调窗与尺寸检查的实际行为，不连接游戏。

HwndWindow、StartController 和 TaskExecutor 的方法都是真实代码，只替换 pywin32 和取窗口
边框、SetWindowPos 两个平台函数。升级 ok-script 后本文件失败，说明接入依据需要重新核对。
"""
import importlib
import importlib.util
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.resolution import (BASE, MAX_SIZE, MIN_SIZE, NATIVE_SUPPORTED_RESOLUTION, RESIZE_TO, client_point,
                            supported_size, unsupported_reason)

HAS_OK = all(importlib.util.find_spec(name) for name in ('ok', 'numpy', 'cv2', 'PySide6'))
if HAS_OK:
    import numpy as np
    import ok  # noqa: F401
SIZES = ((1280, 720), (1366, 768), (1920, 1080), (2560, 1440), (3840, 2160))
SCALES = (1, 1.25, 1.5, 2)


class ToleranceTest(unittest.TestCase):
    def test_resize_targets_are_supported(self):
        self.assertTrue(all(supported_size(size) for size in RESIZE_TO))
        self.assertEqual(sorted(RESIZE_TO, reverse=True), list(RESIZE_TO))
        self.assertNotIn('resize_to', NATIVE_SUPPORTED_RESOLUTION)

    def test_native_tolerance_is_wider_than_the_project(self):
        """原生 1% 覆盖项目的 0.5%；二者之间的尺寸只有项目规则会拒绝。"""
        native = lambda w, h: abs(w / h - 16 / 9) <= .01 * 16 / 9 and w >= MIN_SIZE[0] and h >= MIN_SIZE[1]
        gap = 0
        for h in range(MIN_SIZE[1], MAX_SIZE[1] + 1, 7):
            for w in range(round(h * 1.74), round(h * 1.82)):
                if supported_size((w, h)):
                    self.assertTrue(native(w, h), (w, h))
                elif native(w, h) and w <= MAX_SIZE[0]:
                    gap += 1
        self.assertGreater(gap, 0)
        self.assertTrue(native(1610, 900) and unsupported_reason((1610, 900)))


@unittest.skipUnless(HAS_OK, '需要 ok-script、NumPy、OpenCV 与 PySide6')
class NativeResizeTest(unittest.TestCase):
    def setUp(self):
        stubs = {name: Mock(name=name) for name in
                 ('win32api', 'win32con', 'win32gui', 'win32process', 'win32ui', 'pywintypes')}
        self.enterContext(patch.dict(sys.modules, stubs))
        for name in ('ok.device.capture_methods.hwnd_window', 'ok.device.capture_methods.bitblt_utils'):
            sys.modules.pop(name, None)
        self.native = importlib.import_module('ok.device.capture_methods.hwnd_window')
        from ok.core import start_controller
        self.controller_module = start_controller
        self.screen, self.scale, self.client, self.outer_calls = (2560, 1440), 1, (960, 540), []
        self.enterContext(patch.object(
            self.native.win32api, 'GetSystemMetrics', side_effect=lambda index: self.screen[index]))
        self.enterContext(patch.object(self.native, 'get_window_bounds', side_effect=lambda hwnd: self.bounds()))
        self.enterContext(patch.object(self.native, 'resize_window', side_effect=self.set_window_pos))
        self.enterContext(patch.object(self.native, 'show_title_bar'))
        window = self.window = object.__new__(self.native.HwndWindow)
        self.auto = True
        window.hwnd, window.exists, window._enforced_size = 42, True, None
        window.global_config = SimpleNamespace(get_config=lambda name: {'Auto Resize Game Window': self.auto})
        window.do_update_window_size = self.refresh
        self.refresh()

    def border(self):
        return round(16 * self.scale), round(39 * self.scale)

    def bounds(self):
        (w, h), (bx, by) = self.client, self.border()
        return 0, 0, w + bx, h + by, w, h, self.scale

    def refresh(self):
        w = self.window
        _, _, w.window_width, w.window_height, w.width, w.height, w.scaling = self.bounds()
        w.client_width, w.client_height = w.width, w.height

    def set_window_pos(self, hwnd, width, height):
        self.outer_calls.append((width, height))
        self.client = width - self.border()[0], height - self.border()[1]

    def test_resize_targets_the_client_area_at_each_dpi_scale(self):
        self.screen = (5120, 2880)
        for size in SIZES:
            for self.scale in SCALES:
                with self.subTest(size=size, scale=self.scale):
                    self.client = (960, 540)
                    self.refresh()
                    self.assertTrue(self.window.try_resize_to([size], force=True))
                    bx, by = self.border()
                    self.assertEqual(self.outer_calls[-1], (size[0] + bx, size[1] + by))
                    self.assertEqual((self.window.width, self.window.height), size)

    def test_first_size_that_fits_the_primary_screen_with_borders(self):
        for self.screen, expected in (((2560, 1440), (1920, 1080)), ((1920, 1080), (1600, 900)),
                                      ((1366, 768), (1280, 720))):
            with self.subTest(screen=self.screen):
                self.client = (960, 540)
                self.refresh()
                self.assertTrue(self.window.try_resize_to(list(RESIZE_TO)))
                self.assertEqual(self.client, expected)

    def test_option_off_blocks_auto_but_not_forced_resize(self):
        self.auto = False
        self.assertFalse(self.window.try_resize_to(list(RESIZE_TO)))
        self.assertEqual(self.outer_calls, [])
        self.assertTrue(self.window.try_resize_to([(1920, 1080)], force=True))

    def test_failure_returns_none_not_false(self):
        self.screen = (1920, 1080)
        self.assertIsNone(self.window.try_resize_to([(1920, 1080)], force=True))

    def controller(self, resize=None, supported=None):
        module = self.controller_module
        controller = object.__new__(module.StartController)
        controller.config = {'supported_resolution': supported} if supported is not None else {}
        controller.tr = lambda text: text
        capture = type('Capture', (module.BaseWindowsCaptureMethod,), {'__init__': lambda s: None})()
        capture._hwnd_window = self.window
        manager = SimpleNamespace(capture_method=capture, update_resolution_for_hwnd=lambda: None)
        from ok.task.TaskExecutor import TaskExecutor
        executor = object.__new__(TaskExecutor)
        executor.device_manager = manager
        self.enterContext(patch.object(module, 'og', SimpleNamespace(
            ok=SimpleNamespace(args={'resize': resize}), device_manager=manager, executor=executor,
            global_config=self.window.global_config)))
        self.alerts = self.enterContext(patch.object(module, 'alert_error'))
        self.enterContext(patch.object(module, 'alert_info'))
        return controller

    def test_request_enforces_size_and_reports_result(self):
        self.assertIsNone(self.controller().resize_to_requested_size())
        self.assertIsNone(self.window._enforced_size)
        self.auto = False
        self.assertIs(self.controller((1920, 1080)).resize_to_requested_size(), True)
        self.assertEqual((self.window._enforced_size, self.client), ((1920, 1080), (1920, 1080)))

    def test_failed_request_only_alerts_and_keeps_enforcing(self):
        self.screen = (1920, 1080)
        self.assertIs(self.controller((1920, 1080)).resize_to_requested_size(), False)
        self.alerts.assert_called_once()
        self.assertEqual(self.window._enforced_size, (1920, 1080))
        from src.startup_resize import release_enforced_size
        release_enforced_size(self.window)
        self.window.report_frame_size(960, 540, now=1e12)
        for now in (1e12 + 1, 1e12 + 10):
            self.assertFalse(self.window.check_enforced_size(now=now))
        self.assertEqual(self.outer_calls, [])

    def test_enforcement_double_follows_the_real_rules(self):
        """启动用例中的尺寸保持替身与真实 check_enforced_size 在随机帧、尺寸变化下逐步一致。"""
        import random
        from tests.test_startup_resize import Desktop, HwndDouble
        self.enterContext(patch.object(self.native, 'logger'))
        rng, acted = random.Random(144), 0
        for _ in range(60):
            now = 1000.0
            desktop = Desktop((960, 540))
            desktop.now = now
            double = HwndDouble(desktop)
            self.client = (960, 540)
            self.refresh()
            self.enterContext(patch.object(self.native.time, 'time', side_effect=lambda: now))
            double.enforce_size((1920, 1080))
            self.window.enforce_size((1920, 1080))
            for _ in range(200):
                now += rng.choice((.05, .25, .25, 1, 9))
                desktop.now = now
                if rng.random() < .3:
                    size = rng.choice(((960, 540), (1280, 720), (1920, 1080)))
                    desktop.size = self.client = size
                    self.refresh()
                if rng.random() < .5:
                    size = rng.choice((desktop.size, (960, 540)))
                    double.report_frame_size(*size)
                    self.window.report_frame_size(*size)
                result = double.check_enforced_size()
                self.assertEqual(result, self.window.check_enforced_size())
                self.assertEqual(desktop.size, self.client)
                acted += result
        self.assertGreater(acted, 50)

    def frame(self, size):
        return np.zeros((size[1], size[0], 3), np.uint8)

    def test_unconfigured_check_passes_everything(self):
        self.assertIsNone(self.controller().check_resolution(frame=self.frame((960, 540))))

    def test_project_config_reports_but_never_resizes(self):
        controller = self.controller(supported=NATIVE_SUPPORTED_RESOLUTION)
        for size in SIZES:
            self.assertIsNone(controller.check_resolution(frame=self.frame(size)), size)
        self.assertIn('960x540', controller.check_resolution(frame=self.frame((960, 540))))
        self.assertEqual(self.outer_calls, [])
        # 自动调窗关闭时原生检查只提示并放行，所以不能作为唯一的尺寸检查。
        self.auto = False
        self.assertIsNone(controller.check_resolution(frame=self.frame((960, 540))))

    def test_native_resize_to_would_accept_an_old_frame(self):
        """不写 resize_to 的原因：窗口调好后，原生检查不再核对帧就返回通过。"""
        controller = self.controller(supported={**NATIVE_SUPPORTED_RESOLUTION, 'resize_to': list(RESIZE_TO)})
        self.assertIsNone(controller.check_resolution(frame=self.frame((960, 540))))
        self.assertEqual(self.client, (1920, 1080))

    def test_supported_ratio_does_not_move_relative_coordinates(self):
        """配置 ratio 后，项目支持的尺寸都不会进入原生的比例修正分支。"""
        from ok.task.task import OCR as Task
        task = SimpleNamespace(executor=SimpleNamespace(device_manager=SimpleNamespace(supported_ratio=16 / 9)))
        for h in range(MIN_SIZE[1], MAX_SIZE[1] + 1):
            for w in range(round(h * 16 / 9 * .994), round(h * 16 / 9 * 1.006) + 1):
                if supported_size((w, h)):
                    task.width, task.height = w, h
                    self.assertFalse(Task.out_of_ratio(task), (w, h))

    def test_native_relative_click_truncates_and_is_not_equivalent(self):
        """原生 click_relative 向下取整，项目四舍五入：不能无损替换。"""
        differ = {size: sum(int(size[0] * (x / BASE[0])) != client_point((x, 0), size)[0] for x in range(BASE[0]))
                  for size in SIZES}
        self.assertGreater(differ[1280, 720], 0)
        self.assertGreater(differ[1366, 768], 0)


if __name__ == '__main__':
    unittest.main()
