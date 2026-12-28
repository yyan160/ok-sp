"""#189 读开箱提示和物品列表。文字识别的结果由用例给出，不代表真实画面里能读得这样准。

替身返回 OK 的 Box，坐标相对传入的那一小块；装有 OK 时另用真实的 OCR.ocr 走一遍，核对两者一致。
"""
import inspect
from pathlib import Path
from types import SimpleNamespace as NS
import unittest

import numpy as np

from src.daily_flow.modules.exploration import chest_read as cr
from src.daily_flow.modules.exploration.chest_read import NONE, OPEN, OTHER, SHOWN, UNSURE, Items, Prompt, read_items, read_prompt
from src.resolution import normalize_frame

try:
    from ok import Box
    from ok.task.task import OCR
except ImportError:
    Box = OCR = None

ROOT = Path(__file__).resolve().parents[1]
FRAME = np.random.default_rng(1).integers(60, 200, (1080, 1920, 3), dtype=np.uint8)


def word(text, left, y, right=None, sure=1., high=20):
    """画面上的一段文字：左、行中心、右。"""
    return text, sure, left, left + 21 * len(text) if right is None else right, y, high


KEY, CHEST = word('F', 937, 564, 953), word('开启宝箱', 1058, 563, 1145)


def count_right(number):
    return 1797 + 11.5 * len(str(number))


def row(name, number, index=0, split=True, left=1674, sure=1.):
    y, end = 408 + 42 * index, count_right(number)
    if split:
        return [word(name, left, y, sure=sure), word(f'x{number}', 1779, y, end, sure)]
    return [word(f'{name}x{number}', left, y, end, sure)]


class Task:
    """task.ocr 的替身：只返回传入那一小块里的字。"""

    def __init__(self, *words):
        self.words, self.calls = words, []

    def inside(self, area, threshold):
        x, y, r, b = area
        return [(text, sure, left - x, right - x, mid - high / 2 - y, high) for text, sure, left, right, mid, high in self.words
                if sure >= threshold and x <= left and right <= r and y <= mid <= b]

    def ocr(self, *, frame, threshold, log, screenshot):
        area = next(a for a in (cr.PROMPT, cr.ITEMS) if frame.shape[:2] == (a[3] - a[1], a[2] - a[0]))
        self.calls.append((area, threshold, log, screenshot))
        make = Box or (lambda x, y, width, height, confidence, name: NS(
            x=x, y=y, width=width, height=height, confidence=confidence, name=name))
        return [make(round(left), round(top), round(right - left), high, confidence=sure, name=text)
                for text, sure, left, right, top, high in self.inside(area, threshold)]


def prompt(*words, frame=FRAME):
    return read_prompt(frame, Task(*words))


def items(*rows, frame=FRAME):
    return read_items(frame, Task(*(one for each in rows for one in (each if isinstance(each, list) else [each]))))


class PromptTests(unittest.TestCase):
    def test_open_a_chest_with_its_key(self):
        self.assertEqual(prompt(KEY, CHEST), Prompt(OPEN, 'F', '开启宝箱'))
        self.assertEqual(prompt(word('G', 937, 564, 953), CHEST), Prompt(OPEN, 'G', '开启宝箱'))
        self.assertEqual(prompt(word('Ｆ', 937, 564, 953), word('开启 宝箱', 1058, 563, 1145)).kind, OPEN)

    def test_other_prompts(self):
        for text in ('交谈', '拾取', '传送', '调查', '启动机关', '退房离店'):
            with self.subTest(text):
                self.assertEqual(prompt(KEY, word(text, 1058, 563)), Prompt(OTHER, 'F', text))

    def test_anything_else_is_not_confirmed(self):
        for name, words in {
                '按键没读到': [CHEST], '只有按键': [KEY], '按键读得不准': [word('F', 937, 564, 953, .5), CHEST],
                '文字读得不准': [KEY, word('开启宝箱', 1058, 563, 1145, .7)],
                '少一个字': [KEY, word('开启宝', 1058, 563)], '多一个字': [KEY, word('开启宝箱里', 1058, 563)],
                '错一个字': [KEY, word('开启保箱', 1058, 563)], '相近的另一种': [KEY, word('开启邮筒', 1058, 563)],
                '带价格': [KEY, CHEST, word('20', 1220, 563)], '带价格，连在一起': [KEY, word('开启宝箱20', 1058, 563)],
                '两个提示': [KEY, CHEST, word('拾取', 1058, 606)], '两个提示，另一个很淡': [KEY, CHEST, word('拾取', 1058, 606, sure=.35)],
                '两个提示都带按键': [KEY, CHEST, word('E', 937, 606, 953), word('交谈', 1058, 606)],
                '不在这一行': [word('F', 937, 610, 953), word('开启宝箱', 1058, 610, 1145)],
                '文字偏了': [KEY, word('开启宝箱', 1100, 563)], '按键偏了': [word('F', 900, 564, 916), CHEST],
                '次序反了': [word('开启宝箱', 937, 563), word('F', 1058, 564)],
                '按键是一个词': [word('Esc', 930, 564, 960), CHEST],
                '英文': [KEY, word('OpenChest', 1058, 563)], '日文': [KEY, word('宝箱を開く', 1058, 563)],
                '街上的招牌': [word('咖啡馆', 1200, 500)], '有一点像字': [word('K', 1010, 556, 1040, .4)]}.items():
            with self.subTest(name):
                self.assertEqual(prompt(*words), Prompt())

    def test_scenery_read_as_one_huge_letter_is_ignored(self):
        huge = word('W', 900, 564, 1300, .6, high=140)
        self.assertEqual(prompt(huge), Prompt(NONE))
        self.assertEqual(prompt(huge, KEY, CHEST).kind, OPEN)
        self.assertEqual(prompt(word('W', 900, 564, 1300, .6, high=40)), Prompt())
        # 多个字的高框可能是两行提示并在一起：不能当作没有。
        self.assertEqual(prompt(word('F开启宝箱', 937, 564, 1145, .95, high=64)), Prompt())
        self.assertEqual(prompt(word('F', 937, 564, 953, high=61), word('开启宝箱', 1058, 563, 1145, high=61)), Prompt())

    def test_nothing_there(self):
        self.assertEqual(prompt(), Prompt(NONE))
        self.assertEqual(prompt(word('任务', 1700, 500)), Prompt(NONE))  # 别处的字不管


class ItemsTests(unittest.TestCase):
    ROWS = [row('木料', 4), row('旧地图碎片', 130, 1, split=False), row('粗绳子', 9, 2, split=False)]

    def test_rows_with_names_and_counts(self):
        self.assertEqual(items(*self.ROWS), Items(SHOWN, (('木料', 4), ('旧地图碎片', 130), ('粗绳子', 9))))
        self.assertEqual(items(row('甲乙', 1)), Items(SHOWN, (('甲乙', 1),)))

    def test_scrolling_name_is_reported_as_read(self):
        seen = items([word('碎片旧', 1674, 408), word('地', 1752, 408), word('x37', 1779, 408, count_right(37))], row('木料', 8, 1))
        self.assertEqual(seen, Items(SHOWN, (('碎片旧地', 37), ('木料', 8))))

    def test_marker_beside_the_list_is_ignored(self):
        marker = word('田', 1650, 470, 1662, .7)
        self.assertEqual(items(marker), Items(NONE))
        self.assertEqual(items(*self.ROWS, marker).kind, SHOWN)
        self.assertEqual(items(word('田', 1700, 470, 1720, .7)), Items())  # 标记移到列表的位置：分不清

    def test_anything_else_is_not_confirmed(self):
        good = row('甲乙', 10)
        for name, rows in {
                '数量没读到': [good, word('丙丁', 1674, 450)], '名称没读到': [good, word('x20', 1779, 450, count_right(20))],
                '乘号没读到': [good, [word('丙丁', 1674, 450), word('130', 1779, 450, count_right(130))]],
                '数量为零': [row('甲乙', 0)], '数量前面多个零': [word('甲乙x05', 1674, 408, count_right(15))],
                '两行并在一起': [word('甲乙x3丙丁x4', 1674, 430, count_right(4), high=64)],
                '一行很淡': [good, row('丙丁', 3, 1, sure=.5)], '只有很淡的字': [word('K', 1757, 408, sure=.4)],
                '行距不对': [good, word('丙丁x3', 1674, 470, count_right(3))],
                '中间缺一行': [good, row('丙丁', 3, 2)],
                '聊天': [word('来个队友', 1674, 408), word('有人吗', 1674, 450)], '聊天里有数量': [word('求组队x2', 1674, 408, 1765)],
                '任务文字': [word('寻找线索', 1674, 408), word('150m', 1674, 450)], '任务进度': [word('收集木材3/10', 1674, 408, 1810)],
                '右边没对齐': [word('甲乙x2', 1674, 408, 1840)], '英文': [word('Goldx10', 1674, 408, count_right(10))],
                '小数': [word('甲乙x1.5', 1674, 408, count_right(100))]}.items():
            with self.subTest(name):
                self.assertEqual(items(*rows), Items())

    def test_count_misread_by_a_digit_is_not_confirmed(self):
        # 右边按真实位数对齐，读出来却少一位或多一位。
        for true, read in ((5200, 520), (5200, 52000), (61, 6), (61, 611), (7, 71), (300, 30)):
            with self.subTest(true=true, read=read):
                self.assertEqual(items([word('甲乙', 1674, 408), word(f'x{read}', 1779, 408, count_right(true))]), Items())
        for off, kind in ((4, SHOWN), (-4, SHOWN), (6, UNSURE), (-6, UNSURE)):
            self.assertEqual(items([word('甲乙x61', 1674, 408, count_right(61) + off)]).kind, kind, off)

    def test_nothing_there(self):
        self.assertEqual(items(), Items(NONE))
        self.assertEqual(items(word('声望提升', 900, 60)), Items(NONE))  # 顶部横幅不在这一块


class FrameTests(unittest.TestCase):
    def test_unusable_picture_is_not_confirmed_and_not_read(self):
        dark = np.random.default_rng(2).integers(0, 3, (1080, 1920, 3), dtype=np.uint8)
        for name, frame in {'没有画面': None, '没有换算尺寸': FRAME[:720, :1280], '全黑': FRAME * 0, '几乎全黑': dark, '灰度画面': FRAME[:, :, 0],
                            '全白': np.full_like(FRAME, 255)}.items():
            with self.subTest(name):
                task = Task(KEY, CHEST)
                self.assertEqual((read_prompt(frame, task), read_items(frame, task), task.calls), (Prompt(), Items(), []))
        self.assertEqual((read_prompt(FRAME, NS()), read_items(FRAME, NS(ocr=None))), (Prompt(), Items()))

    def test_other_sizes_are_converted_first(self):
        for size in ((1280, 720), (2560, 1440), (3840, 2160)):
            with self.subTest(size):
                frame = normalize_frame(np.resize(FRAME, (size[1], size[0], 3)))
                self.assertEqual(prompt(KEY, CHEST, frame=frame).kind, OPEN)

    def test_only_two_small_strips_are_read_once_each(self):
        task = Task()
        read_prompt(FRAME, task), read_items(FRAME, task)
        self.assertEqual(task.calls, [(cr.PROMPT, cr.FAINT, False, False), (cr.ITEMS, cr.FAINT, False, False)])
        for x, y, r, b in (cr.PROMPT, cr.ITEMS):
            self.assertLess((r - x) * (b - y), 1920 * 1080 / 20)

    def test_numpy_numbers_are_fine(self):
        found = [NS(name=name, x=np.float32(x), y=np.int32(84), width=np.float32(wide), height=np.int32(20), confidence=np.float32(.9))
                 for name, x, wide in (('F', 57, 16), ('开启宝箱', 178, 87))]
        self.assertEqual(read_prompt(FRAME, NS(ocr=lambda **kwargs: found)).kind, OPEN)

    def test_unusable_results_are_not_taken_as_nothing_there(self):
        def box(**change):
            return NS(**{'name': '开启宝箱', 'x': 178, 'y': 83, 'width': 87, 'height': 20, 'confidence': .9, **change})
        nan = float('nan')
        for found in (None, [box(confidence=None)], [box(confidence=nan)], [box(x=nan)], [box(height=nan)], [box(name='字', height=nan)]):
            with self.subTest(found):
                task = NS(ocr=lambda **kwargs: found)
                self.assertEqual((read_prompt(FRAME, task), read_items(FRAME, task)), (Prompt(), Items()))

    def test_failing_recognition_is_not_taken_as_nothing_there(self):
        def broken(**kwargs):
            raise RuntimeError('识别引擎出错')
        for read in (read_prompt, read_items):
            with self.assertRaises(RuntimeError):
                read(FRAME, NS(ocr=broken))

    @unittest.skipIf(OCR is None, '需要 OK 运行库：核对替身与真实 OCR.ocr 一致')
    def test_real_ocr_method_gives_the_same_answers(self):
        class Real(OCR):
            def __init__(self, fake):  # 只换掉识别引擎，裁图、坐标、门槛和 Box 都走真实代码
                self.fake, self.ocr_default_threshold = fake, .2
                self._executor = NS(blocked_by_pause=lambda: False, text_fix={}, ocr_po_translation=None, locale='zh_CN',
                                    config={'ocr': {'default': {'lib': 'onnxocr'}}}, ocr_lib=lambda name='default': NS(ocr=self.engine))

            debug, log_debug, executor = False, False, property(lambda self: self._executor)

            def engine(self, image):
                area = next(a for a in (cr.PROMPT, cr.ITEMS) if image.shape[:2] == (a[3] - a[1], a[2] - a[0]))
                lines = [([[left, top], [right, top], [right, top + high], [left, top + high]], (text, sure))
                         for text, sure, left, right, top, high in self.fake.inside(area, 0)]
                return [lines or None]
        accepted = inspect.signature(OCR.ocr).parameters
        self.assertLessEqual(set(inspect.signature(Task.ocr).parameters), set(accepted))
        faint = word('拾取', 1058, 606, sure=.2)  # 低于门槛的字由 OK 去掉
        for words in ((), (KEY, CHEST), (KEY, CHEST, faint), (KEY, word('交谈', 1058, 563)), (CHEST,),
                      tuple(one for each in ItemsTests.ROWS for one in each)):
            with self.subTest(words):
                fake = Task(*words)
                self.assertEqual((read_prompt(FRAME, Real(fake)), read_items(FRAME, Real(fake))),
                                 (read_prompt(FRAME, fake), read_items(FRAME, fake)))


class NotWiredTests(unittest.TestCase):
    def test_nothing_in_the_app_refers_to_the_module(self):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]

        def mentions(name):
            return {path.name for path in files if name in path.read_text(encoding='utf8')} - {name + '.py'}
        self.assertTrue(mentions('frame_gate'))  # 对照
        self.assertEqual(mentions('chest_read'), {'chest_view.py'})


if __name__ == '__main__':
    unittest.main()
