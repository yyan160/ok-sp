"""读交互提示和右侧的物品列表（#189）。未接入任何任务。

只读画面里的两小块文字，不发送输入。「没有」和「读到了」一样要有把握：读不准、位置不对、多出别的字，
都答「不能确认」。调用方须做到：
- 先确认是大世界页面，菜单和加载画面上的答案没有意义
- 「没有」要连续两次、相隔 0.1 秒以上才算：刚淡入或快消失时字太淡，一次读不到不算
- 核对返回的按键正是要按的那个（读到的是大写）。「开启宝箱」不等于免费，价格可能写在别处
"""
from dataclasses import dataclass
from math import isfinite
import re
from unicodedata import normalize

import cv2

NONE, UNSURE = 'none', 'unsure'
OPEN, OTHER = 'open', 'other'  # 提示：开启宝箱；另一种
SHOWN = 'shown'  # 物品列表
CHEST = '开启宝箱'

# 1920×1080 下的位置，初值。画面先按项目现有办法换算成这个尺寸。
PROMPT, ITEMS = (880, 470, 1400, 660), (1625, 390, 1880, 620)
LINE, KEY_AT, TEXT_FROM, OFF = 564, 945, 1057, 12  # 提示的行中心、按键中心、文字左边，允许差几像素
NAME_FROM, COUNT_END, DIGIT, ROW = 1668, 1797, 11.5, 42  # 名称左边、数量右边（另加每位数字的宽度）、行距
EDGE = 5  # 数量右边允许差几像素，须小于半位数字：否则少读、多读一位也看不出来
FAINT, SURE = .3, .8  # 低到前者的字也读出来：有一点像字就不能说「没有」；达到后者才算读准
TALL = 60  # 这两处的字不到 30 像素高。比它高的单个字是把街景看成了字，不算；多个字可能是两行并在一起，不能确认
FLAT = 3.  # 灰度标准差低于它是黑屏、白屏或加载，读不到字不等于没有


@dataclass(frozen=True)
class Prompt:
    kind: str = UNSURE
    key: str = ''
    text: str = ''


@dataclass(frozen=True)
class Items:
    kind: str = UNSURE
    rows: tuple = ()  # (读到的名称, 数量)。名称太长会滚动，只读得到一部分，不能用来比对


@dataclass(frozen=True)
class _Word:
    text: str
    sure: float
    left: float
    right: float
    y: float


def _words(frame, task, area):
    """这一块里的字，按从左到右；画面不对、没有内容或结果不能用时为 None。"""
    shape = getattr(frame, 'shape', ())
    if len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3 or not callable(getattr(task, 'ocr', None)):
        return None
    x, y, r, b = area
    part = frame[y:b, x:r, :3]
    if cv2.cvtColor(part, cv2.COLOR_BGR2GRAY).std() < FLAT:
        return None
    found = task.ocr(frame=part, threshold=FAINT, log=False, screenshot=False)
    if found is None:  # 真实接口没读到字时返回空列表
        return None
    words = []
    for w in found:
        text = ''.join(normalize('NFKC', w.name or '').split())
        if any(n is None or not isfinite(n) for n in (w.confidence, w.x, w.y, w.width, w.height)):  # 可能是 numpy 的数
            return None
        if w.height > TALL and len(text) > 1:
            return None
        if text and w.height <= TALL:
            words.append(_Word(text, w.confidence, x + w.x, x + w.x + w.width, y + w.y + w.height / 2))
    return sorted(words, key=lambda word: word.left)


def read_prompt(frame, task):
    words = _words(frame, task, PROMPT)
    if words is None:
        return Prompt()
    if not words:
        return Prompt(NONE)
    if len(words) != 2 or any(word.sure < SURE or abs(word.y - LINE) > OFF for word in words):
        return Prompt()  # 多个提示、价格、说明，或正在淡入淡出
    key, name = words
    if (not re.fullmatch('[A-Z0-9]', key.text) or abs((key.left + key.right) / 2 - KEY_AT) > OFF
            or abs(name.left - TEXT_FROM) > OFF or not re.fullmatch('[一-鿿]{2,}', name.text)):
        return Prompt()
    if name.text == CHEST:
        return Prompt(OPEN, key.text, name.text)
    # 与「开启宝箱」有两个字相同的，可能是读错，也可能是别的箱子：不猜。
    return Prompt() if len(set(name.text) & set(CHEST)) >= 2 else Prompt(OTHER, key.text, name.text)


def read_items(frame, task):
    words = _words(frame, task, ITEMS)
    if words is None:
        return Items()
    words = [word for word in words if word.right >= NAME_FROM]  # 左边是图标和任务标记，常被读成一个字
    if not words:
        return Items(NONE)
    rows = []
    for word in sorted(words, key=lambda word: word.y):
        if rows and word.y - rows[-1][0].y < ROW / 2:
            rows[-1].append(word)
        else:
            rows.append([word])
    found = [_row(sorted(row, key=lambda word: word.left)) for row in rows]
    gaps = [(b[0].y - a[0].y) / ROW for a, b in zip(rows, rows[1:])]
    if None in found or any(abs(gap - 1) > .2 for gap in gaps):
        return Items()  # 有一行读不全就都不算：可能正在淡入淡出，也可能是聊天或任务文字
    return Items(SHOWN, tuple(found))


def _row(words):
    text = re.fullmatch(r'(.*[一-鿿].*)[xX]([1-9]\d{0,6})', ''.join(word.text for word in words))
    if (not text or min(word.sure for word in words) < SURE
            or abs(words[-1].right - COUNT_END - DIGIT * len(text[2])) > EDGE):
        return None
    return text[1], int(text[2])
