from unittest import TestCase
from types import SimpleNamespace
from unittest.mock import patch
from src.training import refine_target_prices
from src.daily import observe


class TrainingTargetTests(TestCase):
    def test_target_price_requires_scoped_crop(self):
        def box(text, x, y):
            return SimpleNamespace(name=text, x=x-5, y=y-5, width=10, height=10,
                                   center=lambda: (x, y), copy=lambda name: box(name, x, y))
        boxes = [box('历练',135,78), box('培养还需获取资源',649,316), box('日常筹备',350,424),
                 box('重案回顾',350,813), box('资金筹集',657,450), box('前往',1524,450),
                 box('实战锻炼',654,645), box('前往',1524,645), box('230',1372,450), box('230',1372,645)]
        self.assertNotIn('显示消耗', observe(boxes, 1920,1080).report())
        class Frame:
            shape = (1080,1920,3)
            def __getitem__(self, key): return key
        with patch.dict('sys.modules', cv2=SimpleNamespace(resize=lambda *a, **kw: None)):
            read = iter([[box('30',10,10)], [box('31',10,10)]])
            revised = refine_target_prices(Frame(), boxes, lambda _: next(read))
        report = observe(revised,1920,1080).report()
        self.assertIn('培养目标 · 资金筹集 · 显示消耗 30', report)
        self.assertIn('培养目标 · 实战锻炼 · 消耗未知', report)
        self.assertEqual(boxes[-2].name, '230')
