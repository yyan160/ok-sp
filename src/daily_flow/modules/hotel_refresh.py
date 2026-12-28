"""旅馆三选一刷新按钮与入住招待券的只读识别，不发送输入。"""
import re

from src.daily_flow.ocr import read_region_words as _read

# 实测 1920x1080 客户区三选一「刷新」控件坐标：
# 按钮金边 x=1223..1541, y=965..1021；上方「20 | 剩余次数: 3/3」x=1285..1483, y=932..952；
# 右上角入住招待券余额「200」x=1679..1770, y=48..69。
REFRESH_INFO_BOX = (1230, 908, 1545, 958)
REFRESH_BTN_BOX = (1220, 962, 1545, 1024)
REFRESH_BORDER_BOX = (1221, 963, 1544, 1023)
REFRESH_POINT = (1382, 993)
TICKET_BALANCE_BOX = (1645, 30, 1780, 90)
REFRESH_MAX_COST = 50
_REFRESH_INFO_RE = re.compile(r'^(\d+)\D{0,4}剩余次数[:：]?\s*(\d+)\s*/\s*(\d+)$')


def parse_refresh_info(text: str | None) -> tuple[int, int, int] | None:
    """解析刷新按钮上方的费用与剩余次数，如 ``20|剩余次数：3/3`` -> ``(20, 3, 3)``。

    价格 OCR 漏读时直接返回 ``None``，绝不当作 0 元绕过费用与余额核对。
    """
    if not text:
        return None
    cleaned = ''.join(str(text).split()).replace('丨', '|').replace('｜', '|')
    m = _REFRESH_INFO_RE.match(cleaned)
    if not m:
        return None
    cost = int(m.group(1))
    left, total = int(m.group(2)), int(m.group(3))
    if total < 1 or left < 0 or left > total:
        return None
    return cost, left, total


def ticket_balance(frame, task) -> int | None:
    """读取三选一页面右上角的入住招待券余额；读不到时返回 None。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920) or not callable(getattr(task, 'ocr', None)):
        return None
    raw = ''.join(_read(frame, task, *TICKET_BALANCE_BOX)).strip()
    digits = re.sub(r'[^0-9]', '', raw)
    return int(digits) if digits and len(digits) <= 6 else None


def _refresh_enabled(frame) -> bool:
    """核验刷新按钮是可点的金边亮态（实测亮态 ~271 像素，置灰禁用态为 0）。"""
    x0, y0, x1, y1 = REFRESH_BORDER_BOX
    roi = frame[y0:y1, x0:x1, :3]
    b, g, r = roi[:, :, 0].astype(int), roi[:, :, 1].astype(int), roi[:, :, 2].astype(int)
    gold = ((r > 180) & (g > 170) & (r - b > 15)).sum()
    return int(gold) >= 100


def refresh_button(frame, task, kind) -> tuple[tuple[int, int], int, int] | None:
    """识别三选一页面的「刷新」按钮位置、剩余次数与单次费用。

    返回 ``((x, y), remaining, cost)``（仅在按钮亮起、剩余次数 >= 1、
    且付费时费用 <= ``REFRESH_MAX_COST`` 且右上角余额足够时返回），否则返回 ``None``。
    """
    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not hasattr(frame, '__array_interface__') or not callable(getattr(task, 'ocr', None))):
        return None
    if not _refresh_enabled(frame):
        return None
    btn_text = ''.join(_read(frame, task, *REFRESH_BTN_BOX)).strip()
    if btn_text not in ('R刷新', '刷新'):
        return None
    info = parse_refresh_info(''.join(_read(frame, task, *REFRESH_INFO_BOX)))
    if info is None:
        return None
    cost, left, _total = info
    if left <= 0:
        return None
    if cost > 0:
        if cost > REFRESH_MAX_COST:
            return None
        coins = ticket_balance(frame, task)
        if coins is None or coins < cost:
            return None
    return REFRESH_POINT, left, cost
