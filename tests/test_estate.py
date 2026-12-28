from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.estate import CITY, DONE, EMPTY, ESTATE, HOME, MENU, READY, TODO, UNKNOWN, EstateSession, View, amount_stable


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

    def test_natural_amount_growth_stabilizes_ready_and_cooldown(self):
        # 2026-12-28 实机高倍率/慢 OCR 样本（约 211/分钟，1.38-2.13s/帧）
        f1 = View(ESTATE, (10339, 394), (211, 8), (44160, 801894), True, None, (50000, 30000), 6, False, False)
        f2 = replace(f1, amount=(10344, 394))
        self.assertEqual(self.s.feed(f1, 10.5).page, UNKNOWN)
        res = self.s.feed(f2, 12.63)
        self.assertEqual(res.page, ESTATE)
        self.assertEqual(res.items[0].state, READY)
        self.assertEqual(self.s.before, f2)
        self.assertTrue(amount_stable(replace(f1, amount=(10385, 394)), replace(f1, amount=(10393, 394)), 1.38))

        # 冷却中自然增长稳定为 TODO，精确模式清零后涨字仍绝不误判 DONE
        s_cd = EstateSession()
        c1 = View(ESTATE, (214, 12), (211, 8), (44160, 801894), False, 240, (50000, 30000), 6, False, False)
        c2 = replace(c1, amount=(221, 12), cooldown=238)
        self.assertEqual(s_cd.feed(c1, 1.0).page, UNKNOWN)
        self.assertEqual(s_cd.feed(c2, 3.0).items[0].state, TODO)

        s_exact = EstateSession()
        b1 = View(ESTATE, (100, 20), (211, 8), (1000, 500), True, None, (50000, 30000), 6, False, False)
        p1 = replace(b1, amount=(0, 0), balance=(1100, 520), available=False, cooldown=299)
        p2 = replace(p1, amount=(3, 0), cooldown=298)
        s_exact.feed(b1, 1.0)
        s_exact.feed(b1, 1.5)
        s_exact.feed(p1, 2.5)
        self.assertNotEqual(s_exact.feed(p2, 3.5).items[0].state, DONE)
        self.assertFalse(s_exact.verified)

    def test_abnormal_amount_changes_remain_unstable(self):
        base = View(ESTATE, (10344, 394), (211, 8), (44160, 801894), True, None, (50000, 30000), 6, False, False)
        cases = (
            ('收益回退', base, replace(base, amount=(10340, 394)), 2.0),
            ('超速率跳变', base, replace(base, amount=(10844, 394)), 2.0),
            ('零速率栏增长', replace(base, rate=(211, 0)), replace(base, rate=(211, 0), amount=(10349, 395)), 2.0),
            ('全零速率增长', replace(base, rate=(0, 0)), replace(base, rate=(0, 0), amount=(10345, 394)), 2.0),
            ('金额缺失', replace(base, amount=(10344, None)), replace(base, amount=(10349, None)), 2.0),
            ('零时长增长', base, replace(base, amount=(10345, 394)), 0.0),
            ('负时长增长', base, replace(base, amount=(10345, 394)), -0.1),
            ('超长间隔', base, replace(base, amount=(10350, 394)), 13.0),
            ('NaN 时长', base, replace(base, amount=(10345, 394)), float('nan')),
        )
        for label, prev, cur, dt in cases:
            with self.subTest(label=label):
                self.assertFalse(amount_stable(prev, cur, dt))
        # (0, 0) 与可领帧不得配对稳定
        s = EstateSession()
        s.feed(replace(base, amount=(0, 0)), 1.0)
        self.assertEqual(s.feed(replace(base, amount=(3, 0)), 2.0).page, UNKNOWN)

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
