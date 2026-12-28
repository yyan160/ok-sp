"""最后一轮退房后，按大厅红点领取两项免费奖励。"""
import re

import cv2
import numpy as np

from src.daily_flow.reconnect import monotonic, recoveries
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal_parse import HOTEL_FREE
from src.daily_flow.modules import gift_ui, hotel_entry
from src.daily_flow.modules.hotel_entry import _text
from src.daily_flow.ocr import blank_hint

CFG_FREE = '领取旅馆免费奖励'
WEEKLY, POINTS = 'hotel_weekly', 'hotel_points'
CORNER = (1845, 61)
CLOSE_WEEKLY = '关闭每周报酬', CORNER  # 每周第一次进大厅会自己弹出来
ENTRIES = {WEEKLY: (130, 315), POINTS: (110, 420)}
HEADER = (100, 29, 297, 98)


def _button(frame):
    mask = cv2.inRange(frame[30:90, 1815:1875, :3], (75, 150, 185), (255, 255, 255))
    return button_shape(mask)


def button_shape(mask):
    """右上角金色按钮。叉号的四瓣在中间，回箭头的弯在右边、长横在下边。"""
    parts = (mask > 0).reshape(4, 15, 4, 15).sum(axis=(1, 3))
    if parts[1:3, 1:3].min() > 40 and parts[2, 3] < 25 and parts[3, 1:3].sum() < 40:
        return 'close'
    if parts[1, 1] > 45 and parts[2, 1] < 15 and parts[2, 3] > 40 and parts[3, 1:3].sum() > 65:
        return 'back'


def _difficulty(frame, task):
    """停在哪个层级的登记页；保留着一局、能续订的不算。"""
    level = hotel_entry.page_level(frame, task) if _button(frame) == 'back' else None
    return level if level and hotel_entry.outside_run(frame, task, None) else None


def _dot(frame, x, y):
    red = cv2.inRange(frame[y-17:y+17, x-17:x+17, :3], (0, 0, 175), (120, 135, 255))
    blobs = cv2.connectedComponentsWithStats(red)[2][1:]
    if cv2.countNonZero(red) < 10:
        return False
    if sum(8 <= w <= 20 and 8 <= h <= 20 and area >= .55*w*h for _, _, w, h, area in blobs) == 1:
        return True


def is_lobby(frame, task):
    # 每周报酬浮层后面也能读到大厅文字，标题必须仍然明亮。
    return (_button(frame) == 'close' and (frame[29:98, 100:297, :3].min(axis=2) > 160).sum() >= 200
            and hotel_entry.HOTEL in _text(frame, task, HEADER)
            and (hotel_entry.entry_action(frame, task, None) or [None])[0] in hotel_entry.OPEN_LEVEL)


def lobby(frame, task):
    if not is_lobby(frame, task):
        return None
    dots = {WEEKLY: _dot(frame, 177, 290), POINTS: _dot(frame, 137, 395)}
    return dots if None not in dots.values() else None


def can_close(frame, task, kind):
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return False
    if kind == WEEKLY:
        return _button(frame) == 'close' and _text(frame, task, (568, 311, 793, 377)) == '每周报酬'
    return _button(frame) == 'back' and _text(frame, task, HEADER) == '积分兑换'


def back_page(frame, task):
    """能从右上角退回的旅馆页面。登记和续订都只认返回箭头，保留原来的进度。"""
    if _button(frame) == 'back':
        return hotel_entry.page_level(frame, task)
    if can_close(frame, task, WEEKLY):  # 弹窗后面也能读到大厅的字
        return '每周报酬'
    if is_lobby(frame, task):
        return hotel_entry.HOTEL


def page(frame, task, kind):
    if not can_close(frame, task, kind):
        return False
    if kind == WEEKLY:
        return _text(frame, task, (1540, 734, 1663, 779)) == '功绩进度'
    return _text(frame, task, (255, 579, 416, 636)) == '积分等级'


def _reached(frame):
    """积分兑换的奖励行会左右滚动，停的位置不固定。按卡片下面涂满金色的等级条找已到的那几格，相邻两格差 144。"""
    gold = cv2.inRange(frame[903:925, 100:1800, :3], (70, 130, 155), (173, 223, 242)) > 0
    # 等级数字是深色的，数字上下仍露出金色；个别数字会断开一两列，补上。
    columns = (gold.sum(axis=0) >= 5).astype(np.uint8)[None] * 255
    columns = cv2.morphologyEx(cv2.copyMakeBorder(columns, 0, 0, 9, 9, cv2.BORDER_CONSTANT), cv2.MORPH_CLOSE, np.ones((1, 7), np.uint8))[0]
    ends = np.flatnonzero(np.diff(np.r_[False, columns > 0, False])) + 100 - 9
    bars = [(int(b)-62, b-a) for a, b in zip(ends[::2], ends[1::2]) if 108 <= b-a <= 130]
    whole = [x for x, width in bars if width >= 118]
    if not whole:
        return []
    # 右边沿离格子中心 62。没到的那格只涂一段，右边沿对不上间隔，去掉。
    first = whole[0] + round(float(np.median([(x-whole[0]+72) % 144 - 72 for x in whole])))
    return [first + 144*round((x-first)/144) for x, _ in bars if abs((x-first+72) % 144 - 72) <= 4]


def rewards(frame, kind):
    """金框左上和右下同时亮、进度条已满才可领。已领有绿色的勾。第三项是已到、还没打勾的，不看金框。"""
    if kind == WEEKLY:
        columns, y, radius, bar = (588, 737, 888, 1036, 1186, 1334), 503, 52, 413
    else:
        columns, y, radius, bar = _reached(frame), 834, 62, 913
    ready, done, left = [], [], []
    for x in columns:
        strip = frame[bar-7:bar+7, x+35:x+56, :3]
        if cv2.countNonZero(cv2.inRange(strip, (70, 130, 155), (173, 223, 242))) < 210:
            continue
        b, g, r = cv2.split(frame[y-30:y+30, x-30:x+30, :3].astype(np.int16))
        if ((g > 156) & (g-r > 19) & (g-b > 70)).sum() > 250:
            done.append((x, y))
            continue
        left.append((x, y))
        d = radius + 5
        gold = cv2.inRange(frame[y-d:y+d, x-d:x+d, :3], (60, 159, 204), (255, 255, 255))
        if cv2.countNonZero(gold[:18, :55]) > 40 and cv2.countNonZero(gold[-13:, -49:]) > 60:
            ready.append((x, y))
    return ready, done, left


def received(frame, task):
    title = frame[220:253, 905:1015, :3]
    return (cv2.countNonZero(cv2.inRange(title, (30, 150, 190), (190, 255, 255))) > 300
            and _text(frame, task, gift_ui.GOT_AREA) == '已获得'
            and blank_hint(_text(frame, task, gift_ui.GOT_HINT_AREA), '点击空白区域关闭'))


class _Changed(Exception):
    """光标落位时页面或目标变化，停止输入。"""


def collect(task, native, journal, read, guard):
    def wait(test, seconds=3):
        until = monotonic() + seconds
        for _ in range(16 if seconds <= 3 else 32):
            frame = read()
            if test(frame):
                return frame
            if monotonic() >= until:
                break
            task.sleep(.18)

    def click(label, point, still):
        def check():
            guard()
            # 光标落上去后按钮会亮一下，那一瞬间可能认不出来，多看几张。
            if task.config.get(CFG_FREE, True) is not True or (native.point is not None and wait(still, 1) is None):
                raise _Changed
        native.click_client('hotel_' + label, point, check)
        task.sleep(.35)

    def at_lobby(frame):
        return lobby(frame, task) is not None

    def wait_lobby():
        previous = None
        seen = False

        def stable(frame):
            nonlocal previous, seen
            dots = lobby(frame, task)
            if dots is not None:
                seen = True
                if (dots, recoveries()) == previous:
                    return True
            previous = dots, recoveries()
            return False

        frame = wait(stable)
        if frame is None:
            notes.append('旅馆大厅画面未稳定，已停手' if seen else '未确认回到旅馆大厅')
        return frame

    def at_level(frame):
        return _difficulty(frame, task)

    def claim(kind, record):
        name = HOTEL_FREE[kind]

        def entry(frame):
            return ((lobby(frame, task) or {}).get(kind)
                    and (kind == WEEKLY or re.fullmatch(r'Lv\.?[0-9]+', _text(frame, task, (69, 385, 185, 436)))))

        def opened(frame):
            return page(frame, task, kind)

        def target(frame):
            if opened(frame):
                ready = rewards(frame, kind)[0]
                return ready[0] if ready else None

        if not entry(read()):
            return '入口没认准，未领取'
        click(name, ENTRIES[kind], entry)
        last = None

        def settled(frame):
            nonlocal last
            before, last = last, (target(frame), recoveries())
            return last[0] is not None and last == before

        # 金框一闪一闪，灭的时候有两秒多认不出来。
        frame = wait(settled, 6)
        if frame is None:
            return '没认出可领的奖励'
        point = target(frame)

        plan = ActionPlan(kind, 'claim', name, 'reward', '已获得，奖励打勾或大厅红点消失', mutating=True)
        token = record.begin(plan)
        click('领取' + name, point, lambda f: opened(f) and point in rewards(f, kind)[2])

        def claimed(frame):
            if opened(frame):
                ready, done, _ = rewards(frame, kind)
                return not ready and point in done
            return (lobby(frame, task) or {}).get(kind) is False

        for seen in range(5):
            frame = wait(lambda f: received(f, task) or (seen and claimed(f)))
            if frame is None:
                break
            if not received(frame, task):
                record.confirm(token, plan.expected_effect)
                return '已领取'
            click('关闭已获得', gift_ui.BLANK, lambda f: received(f, task))
        record.mark_uncertain(token, '未核实已获得和领取标记')
        return '领取结果不明，已保留记录'

    notes = []
    try:
        frame = wait(lambda f: at_level(f) or at_lobby(f))
        if frame is None:
            return '没认出层级页或大厅，未领免费奖励'
        back = at_level(frame)
        if back:
            click('返回旅馆大厅', CORNER, at_level)
            frame = wait_lobby()
            if frame is None:
                return '，'.join(notes + ['未领免费奖励'])
        for kind, name in HOTEL_FREE.items():
            if not lobby(frame, task)[kind]:
                continue
            record = journal.for_module(kind)
            if record.has_pending():
                notes.append(name + '有待核验记录，已跳过')
                continue
            result = claim(kind, record)
            notes.append(name + result)
            frame = read()
            if can_close(frame, task, kind):
                click('关闭' + name, CORNER, lambda f: can_close(f, task, kind))
            elif not at_lobby(frame):
                return '，'.join(notes + ['没认出返回按钮，已停手'])
            frame = wait_lobby()
            if frame is None:
                return '，'.join(notes)
            if record.has_pending():
                break
        if back:
            click(f'返回{back}层级', hotel_entry.PLATES[back], at_lobby)
            if wait(at_level) is None:
                notes.append(f'未确认回到{back}层级')
    except _Changed:
        notes.append('领奖画面或设置变了，已停手')
    return '，'.join(notes) or '没有可领的免费奖励'
