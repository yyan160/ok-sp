from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.estate import CITY, DONE, EMPTY, ESTATE, HOME, MENU, READY, UNKNOWN, EstateSession, View


class EstateTests(unittest.TestCase):
    def setUp(self):
        self.s = EstateSession()
        self.t = 0
        self.first = View(ESTATE, (42, 0), (3, 0), (100, 50), True, None, (10, 20), 1)
        self.mid = replace(self.first, balance=(110, 70), milestone=EMPTY, red=True)
        self.paid = replace(self.mid, amount=(0, 0), balance=(152, 70), available=False, cooldown=299)

    def feed(self, *views):
        for view in views:
            self.t += .6
            result = self.s.feed(view, self.t)
        return result

    def test_route_and_two_rewards(self):
        for page in (HOME, MENU, CITY):
            self.assertEqual(self.feed(View(page), View(page)).page, page)
        self.feed(self.first, self.first, View(), self.mid)
        mid = self.feed(self.mid)
        self.assertIn('里程碑余额增量', mid.note)
        self.assertEqual(mid.items[0].state, READY)
        self.assertEqual(mid.items[-1].state, UNKNOWN)
        self.assertEqual(self.feed(View(), self.paid).page, UNKNOWN)
        result = self.feed(replace(self.paid, cooldown=298))
        self.assertEqual(result.items[0].state, DONE)
        self.assertIn('04:58', result.items[0].evidence)

    def test_missing_or_conflicting_evidence(self):
        for fields in [dict(balance=(152, 71)), dict(balance=(None, 70)), dict(amount=(0, None)),
                       dict(amount=(1, 0)), dict(rate=(2, 0)), dict(stage=2), dict(cooldown=None)]:
            with self.subTest(fields=fields):
                after = replace(self.paid, **fields)
                result = self.feed(View(MENU), self.mid, self.mid, after, after)
                self.assertNotEqual(result.items[0].state, DONE)
        self.assertNotEqual(self.feed(View(CITY), self.paid, self.paid).items[0].state, DONE)

    def test_expiry_and_animation(self):
        self.feed(self.mid, self.mid, View())
        self.t += 15
        self.assertNotEqual(self.feed(self.paid, self.paid).items[0].state, DONE)
        self.assertEqual(self.feed(replace(self.paid, cooldown=301)).page, UNKNOWN)
        self.assertFalse(replace(self.first, amount=(None, 0)).ready)
        self.assertFalse(replace(self.first, amount=(0, 0), red=True).ready)

    def test_shared_reader_uses_callers_frame_threshold_and_single_line_ocr(self):
        try:
            from src import estate_reader
        except ModuleNotFoundError as error:
            if error.name not in ('numpy', 'cv2', 'ok'):
                raise
            self.skipTest(f'需要本机 OK 识别环境：{error.name}')

        # 不让 Mock 保留整帧画面。不同哨兵区分原帧、区域与单行。
        frame, crop, line, features = object(), object(), object(), object()
        ocr = Mock(return_value=['地产'])
        engine = Mock()
        engine.ocr.return_value = ([('300', .96)], None)
        executor = SimpleNamespace(feature_set=features, ocr_lib=Mock(return_value=engine))
        task = SimpleNamespace(executor=executor, ocr=ocr)
        result = View(ESTATE), [], ['模板命中']

        def inspect(got, templates, read, recognize):
            self.assertIs(got, frame)
            self.assertIs(templates, features)
            self.assertEqual(read(crop), ['地产'])
            self.assertEqual(recognize(line), [('300', .96)])
            return result

        with patch.object(estate_reader, 'inspect', inspect):
            self.assertIs(estate_reader.read_estate(task, frame, .83), result)
        ocr.assert_called_once_with(frame=crop, threshold=.83)
        executor.ocr_lib.assert_called_once_with('default')
        engine.ocr.assert_called_once_with(line, det=False)

    def test_moving_income_arrows_are_not_receipt_animation(self):
        try:
            import numpy as np
            from src.estate_reader import _income_flying
        except ModuleNotFoundError as error:
            if error.name not in ('numpy', 'cv2', 'ok'):
                raise
            self.skipTest(f'需要本机 OK 识别环境：{error.name}')
        image = np.zeros((1080, 1920, 3), np.uint8)
        # 数字下缘与五个箭头共 230 个亮点，超过原 210 门槛。
        image[165:167, 380:405] = 255
        for x in (270, 278, 333, 341, 349):
            for i, shift in enumerate((0, 1, 3, 4, 5, 4, 3, 1, 0)):
                image[172+i, x+shift:x+shift+4] = 255
        self.assertFalse(_income_flying(image, True))
        self.assertTrue(_income_flying(image, False))
        image[182:188, 330:336] = 255
        self.assertTrue(_income_flying(image, True))
        image[182:188, 330:336] = 0
        image[165:185, 70:90] = 255
        self.assertTrue(_income_flying(image, True))
        image.fill(0)
        image[165:180, 280:296] = 255
        self.assertTrue(_income_flying(image, True))
