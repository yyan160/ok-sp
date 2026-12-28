"""补足足迹前只读漫游列表。领取仍只看首屏。"""
import re

from src.daily import DONE, TODO, Item
from src.daily_flow.modules.roam_paging import MAX_SCROLLS, SCROLL_POINT
from src.daily_flow.modules.roam_reader import _footprint_total
from src.daily_flow.window_retry import INTERRUPTIONS, hard_stop

# 1080p 每格 18.4 像素，行距 168。每次留出重叠行，最多等 0.9 秒就能停稳。
TICKS = 8


def _tick(frame, y):
    # 灰勾的两笔都应比上方的底色亮。只在满进度且足迹图标变暗时检查。
    def light(x, dy):
        return frame[y+dy-3:y+dy+4, x-3:x+4, :3].mean()
    return all(light(x, dy) > light(x, dy-30) + 6
               for x, dy in ((1480, 20), (1510, 40), (1570, 0), (1600, -30)))


def read_rows(frame, ocr):
    """用足迹图标定位，单行读名称、进度、加分和按钮。上下裁掉文字的行不计。"""
    import cv2
    import numpy as np

    red = frame[:, :, 2].astype('float32')
    contrast = red[:, 1240:1290].max(1) - red[:, 1200:1230].mean(1)
    lines = np.flatnonzero(contrast[287:862] > 32) + 287
    rows = []
    for band in np.split(lines, np.flatnonzero(np.diff(lines) > 5) + 1):
        if not 50 <= len(band) <= 64:
            continue
        y = int((band[0] + band[-1]) // 2)
        if not 335 <= y <= 802:
            continue

        def crop(left, top, right, bottom):
            part = red[y+top:y+bottom, left:right]
            ink = part - np.median(part)
            text = np.clip(ink * 240 / max(1, ink.max()), 0, 255).astype('uint8')
            return cv2.cvtColor(text, cv2.COLOR_GRAY2BGR)

        blocks = [crop(540, -46, 915, -12), crop(566, 26, 749, 60),
                  crop(1304, -20, 1380, 20), crop(1485, -21, 1599, 22)]
        name, progress, bonus, button = [
            ''.join(text.split()) if score >= .90 else '' for text, score in ocr.ocr(blocks, det=False)[0]]
        ratio = re.fullmatch(r'进度([0-9]+)/([1-9][0-9]*)', progress)
        if not name or not ratio or not re.fullmatch(r'\+[1-9][0-9]{0,2}', bonus):
            continue
        n, goal = map(int, ratio.groups())
        if n == goal and contrast[band].max() < 125 and _tick(frame, y):
            state, button = DONE, DONE
        elif n < goal and button in ('前往', '进行中'):
            state = TODO
        else:
            continue
        rows.append(Item(name, f'{n}/{goal} · 足迹 {bonus}', button, state, '任务'))
    return tuple(rows)


def collect(read, scroll, enough):
    """每页保留重叠行。遇到已领行、列表不动或已找齐时回到原位。"""
    found = {}
    top = previous = read()
    turns = 0
    while True:
        names = [item.name for item in previous]
        if len(set(names)) != len(names) or any(a.state == DONE and b.state == TODO
                                               for a, b in zip(previous, previous[1:])):
            found.clear()
            break
        if any(item.name in found and found[item.name] != item for item in previous):
            found.clear()
            break
        found.update((item.name, item) for item in previous)
        if (not previous or any(item.state == DONE for item in previous)
                or enough(found.values()) or turns >= MAX_SCROLLS):
            break
        scroll(False)
        turns += 1
        current = read()
        if current == previous:
            break
        if not any(current[:size] == previous[-size:] for size in range(1, min(len(current), len(previous))+1)):
            found.clear()
            break
        previous = current
    for _ in range(turns):
        scroll(True)
    if turns and read() != top:
        return ()
    return tuple(found.values())


class _Unreadable(Exception):
    pass


def scan(reader, total, enough):
    """沿用领取的窗口、帧检查和弹层识别。只给滚轮放行，读完恢复原识别器。"""
    from src.daily_flow.player_input import PlayerInput

    driver = reader.driver
    task = reader.task
    moving = False

    def page(frame, task, hit, home, menu, label):
        if (home or menu or label or not hit('roam', 290, 191, 497, 281)
                or not hit('foot', 215, 732, 352, 880)):
            return False
        if moving:
            return True
        if hit('roam_claim', 1470, 300, 1601, 823, threshold=.82):
            return False
        try:
            if _footprint_total(frame, task) == total:
                return read_rows(frame, task.executor.ocr_lib('default'))
        except (IndexError, TypeError, ValueError, RuntimeError):
            pass
        return False

    page.overlay_title = lambda frame, task: False

    def guard():
        driver.guard(input_required=True)
        driver.gateway.journal.assert_clear()
        driver.native.clickable()
        if INTERRUPTIONS.hard_stop or INTERRUPTIONS.blocked:
            raise RuntimeError(INTERRUPTIONS.hard_stop or INTERRUPTIONS.blocked)
        if person.any_input:
            raise hard_stop('检测到手动操作键盘或鼠标')

    def read():
        guard()
        rows = reader()
        same = isinstance(rows, tuple) and reader() == rows
        guard()
        if not same:
            raise _Unreadable
        return rows

    def scroll(upward):
        nonlocal moving
        moving = True
        count = driver.native._scroll_once(SCROLL_POINT, guard, ticks=TICKS,
                                           still_list=lambda: reader() is True, upward=upward)
        if count != TICKS:
            guard()
            raise _Unreadable
        task.sleep(.9)
        moving = False

    old = reader.read_page
    try:
        with PlayerInput() as person:
            reader.read_page = page
            return collect(read, scroll, enough)
    except _Unreadable:
        return ()
    finally:
        reader.read_page = old
