"""通过 ok-script 读取局部文字；保留既有裁图及规范化规则。"""
from unicodedata import normalize

import numpy as np


_kept = None, {}, {}   # 画面、这张上认过的、上一张上认过的：位置 → (那一块画面, 文字)


def keep(frame):
    """接下来几步都看这一张画面：同一处只认一次字，和上一张一模一样的地方也不重认。换了画面要重新调用。"""
    global _kept
    _kept = frame, {}, _kept[1]
    return frame


def blank_hint(text, expected):
    """「点击空」和末尾的「关闭」或「继续」要读对，中间最多错一个字。"""
    return (len(text) == len(expected) and text.startswith('点击空') and text.endswith(expected[-2:])
            and sum(a != b for a, b in zip(text[3:-2], expected[3:-2])) <= 1)


def read_region_words(frame, task, x, y, r, b):
    kept, known, before = _kept
    area, part = (x, y, r, b), frame[y:b, x:r, :3]
    if frame is not kept:
        return _words(part, task)
    if area not in known:
        old = before.get(area)
        same = old is not None and np.array_equal(old[0], part)
        known[area] = old if same else (part.copy(), _words(part, task))
    return known[area][1]


def _words(part, task):
    import cv2
    crop = cv2.resize(part, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    words = task.ocr(frame=crop, threshold=.75, log=False, screenshot=False)
    return tuple(''.join(normalize('NFKC', w.name).split()) for w in words or ())


# 地图右侧详情的地区行：从定位图标右边读起；下边不含那行装饰小字，它在 2K 窗口里会多读出一个「L08」。
PLACE_LINE = 1412, 112, 1640, 151


def region_is(frame, task, area, text):
    """这一块读出来只有 text 一行。识别图差一点不到门槛时再看一眼用，不降门槛；没有文字识别时算没读到。"""
    return callable(getattr(task, 'ocr', None)) and read_region_words(frame, task, *area) == (text,)
