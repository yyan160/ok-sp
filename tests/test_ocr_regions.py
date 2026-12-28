"""局部读字：同一张画面同一处只读一次，和上一张一模一样的地方不重读，有一点变化就重读。"""
import unittest
from types import SimpleNamespace

import numpy as np

from src.daily_flow import ocr
from src.daily_flow.modules import bounty_ui, gift_ui


class PointTests(unittest.TestCase):
    """用像素记下原图坐标，裁图和中心点以迁移前的悬赏读数为准。"""
    area = (51, 63, 131, 103)

    def setUp(self):
        y, x = np.mgrid[:160, :200]
        self.frame = np.dstack((x, y, x+y, x)).astype(np.uint8)
        self.boxes = [SimpleNamespace(name=' 图\t破　幕\nＡ', x=3, y=4, width=9, height=7),
                      SimpleNamespace(name='破幕记录', x=39, y=10, width=12, height=8)]

    def ocr(self, *, frame, threshold, log, screenshot):
        self.seen = frame.shape, frame[0, 0, :2].tolist(), frame[-1, -1, :2].tolist(), threshold
        self.assertFalse(log)
        self.assertFalse(screenshot)
        return self.boxes

    def test_bounty_exports_the_shared_functions(self):
        self.assertIs(bounty_ui.read, ocr.read)
        self.assertIs(bounty_ui.find, ocr.find)

    def test_crop_and_round_after_adding_the_origin(self):
        words = ocr.read(self.frame, self, self.area)
        self.assertEqual(self.seen, ((40, 80, 3), [51, 63], [130, 102], .8))
        self.assertEqual(words, [('图破幕Ａ', (58, 70)), ('破幕记录', (96, 77))])
        self.assertEqual(ocr.read_region_words(self.frame, self, *self.area), ('图破幕A', '破幕记录'))
        self.assertEqual(self.seen, ((80, 160, 3), [51, 63], [130, 102], .75))

    def test_scale(self):
        words = ocr.read(self.frame, self, self.area, scale=2.5)
        self.assertEqual(self.seen, ((100, 200, 3), [51, 63], [130, 102], .8))
        self.assertEqual(words, [('图破幕Ａ', (54, 66)), ('破幕记录', (69, 69))])

    def test_tilt_uses_the_original_frame_even_with_scale(self):
        for scale, points in ((1, [(58, 70), (96, 77)]), (2, [(55, 67), (74, 70)])):
            with self.subTest(scale=scale):
                words = ocr.read(self.frame, self, self.area, tilt=14, scale=scale, threshold=.5)
                self.assertEqual(self.seen, ((40, 80, 3), [47, 73], [133, 92], .5))
                self.assertEqual([point for _, point in words], points)

    def test_only_one_box_may_contain_the_text(self):
        first, second = self.boxes
        for boxes in ([first, second], [first, first], [], None):
            self.boxes = boxes
            self.assertIsNone(ocr.find(self.frame, self, self.area, '破幕'))
        second.name = '其他'
        self.boxes = [first, second]
        self.assertEqual(ocr.find(self.frame, self, self.area, '破幕', scale=2.5), (54, 66))
        self.assertIsNone(gift_ui.find(self.frame, self, self.area, '破幕'))
        first.name = '破？幕'
        self.assertIsNone(ocr.find(self.frame, self, self.area, '破幕'))


class RegionTests(unittest.TestCase):
    def setUp(self):
        self.calls = 0
        self.addCleanup(ocr.keep, None)

    def read(self, frame, area=(10, 10, 60, 40)):
        def words(**_):
            self.calls += 1
            return [SimpleNamespace(name=f'第{self.calls}次')]
        return ocr.read_region_words(frame, SimpleNamespace(ocr=words), *area)

    def test_same_pixels_are_read_once(self):
        first = ocr.keep(np.zeros((100, 100, 3), np.uint8))
        self.assertEqual([self.read(first), self.read(first)], [('第1次',)]*2)
        self.assertEqual(self.read(first, (0, 0, 50, 30)), ('第2次',))        # 换个位置要读
        second = ocr.keep(first.copy())
        self.assertEqual(self.read(second), ('第1次',))                       # 下一张画面，这一块没变
        third = first.copy()
        third[20, 20] = 1
        self.assertEqual(self.read(ocr.keep(third)), ('第3次',))              # 只变了一个点也重读
        self.assertEqual(self.read(ocr.keep(first.copy())), ('第4次',))       # 只和紧挨着的上一张比

    def test_reused_buffer_is_not_mistaken_for_the_old_picture(self):
        frame = ocr.keep(np.zeros((100, 100, 3), np.uint8))
        self.read(frame)
        frame[20, 20] = 9                                                     # 截图程序把新画面写进了同一块内存
        self.assertEqual(self.read(ocr.keep(frame)), ('第2次',))

    def test_other_pictures_are_always_read(self):
        ocr.keep(np.zeros((100, 100, 3), np.uint8))
        frame = np.zeros((100, 100, 3), np.uint8)
        self.assertEqual([self.read(frame), self.read(frame)], [('第1次',), ('第2次',)])


if __name__ == '__main__':
    unittest.main()
