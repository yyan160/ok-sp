"""每轮选层级前，只用会员印章点亮画面里的会员特权。"""
from dataclasses import dataclass
from math import dist
import re

import cv2
import numpy as np

from src.daily_flow.reconnect import monotonic
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import PendingOperationError
from src.daily_flow.modules import hotel_free
from src.daily_flow.modules.hotel_entry import _text

CFG_PERKS = '自动点会员特权'
KIND = 'hotel_perks'
ENTRY, CLOSE, ACTIVATE = (127, 210), (1845, 50), (1628, 985)
CENTER, SELECTED = (960, 540), (690, 540)
NAME, TAG = (1500, 142, 1830, 200), (1514, 199, 1625, 238)
EFFECT, BUTTON = (1378, 288, 1860, 405), (1558, 959, 1700, 1011)
BALANCE, PRICE = (1682, 23, 1760, 73), (1631, 911, 1708, 948)


@dataclass(frozen=True)
class Offer:
    name: str
    effect: str
    stamps: int
    price: int


def page(frame, task):
    # 浅色背景也很亮，取红蓝之差看金色叉号；鼠标停在叉号上时它变成近白色。这里的叉比大厅高约 10 像素。
    b, g, r = cv2.split(frame[20:80, 1816:1876, :3])
    gold = (cv2.subtract(r, b) > 45) & (r > 175)
    pale = (r > 232) & (g > 225) & (b > 170)
    return ('close' in (hotel_free.button_shape(gold), hotel_free.button_shape(pale))
            and _text(frame, task, (101, 28, 230, 81)) == '会员特权')


def dot(frame):
    return hotel_free._dot(frame, 181, 187)


def rings(frame, panel):
    """找黄圈围住的圆形暗面。只看内轮廓，圈外的火花、实心金色节点都不算。"""
    tree = frame[:, :1375 if panel else 1920, :3]
    b, g, r = cv2.split(tree)
    yellow = cv2.inRange(tree, (0, 204, 235), (215, 255, 255))
    yellow[cv2.subtract(r, b) <= 40] = 0
    yellow[cv2.subtract(r, g) >= 44] = 0
    yellow = cv2.morphologyEx(yellow, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, hierarchy = cv2.findContours(yellow, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    points = []
    for i, contour in enumerate(contours):
        if hierarchy[0, i, 3] < 0:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        if not (65 <= w <= 155 and abs(w-h) <= 6 and .73*w*h <= cv2.contourArea(contour) <= .83*w*h):
            continue
        cx, cy = x+w//2, y+h//2
        if (cx < 340 and cy > 920 or 70 < cx < 160 and 270 < cy < 800
                or cy < 110 and (cx < 240 or cx > 1550)):
            continue
        d = w//3
        if (tree[cy-d:cy+d, cx-d:cx+d].max(axis=2) < 120).mean() > .6:
            points.append((cx, cy))
    return sorted(points, key=lambda p: dist(p, SELECTED if panel else CENTER))


def _number(frame, task, area):
    text = _text(frame, task, area)
    return int(text) if re.fullmatch('[0-9]{1,5}', text) else None


def _stamp(region):
    return cv2.countNonZero(cv2.inRange(region, (0, 0, 145), (110, 130, 255))) > 80


def balance(frame, task):
    if _stamp(frame[30:70, 1640:1680, :3]):
        return _number(frame, task, BALANCE)


def _priced(frame, task):
    return (page(frame, task) and _text(frame, task, TAG) == '可激活'
            and _text(frame, task, BUTTON) == '激活' and _stamp(frame[912:945, 1612:1641, :3]))


def too_dear(frame, task):
    """面板写着「可激活」，但剩下的印章不够付标价。"""
    if _priced(frame, task):
        stamps, price = balance(frame, task), _number(frame, task, PRICE)
        return stamps is not None and price is not None and stamps < price


def offer(frame, task):
    if not _priced(frame, task):
        return None
    # 买不起时也写着「可激活」，但价格是红字，按钮是黑底。
    if (frame[911:948, 1641:1708, :3].min(axis=2) > 150).sum() < 20:
        return None
    for x in (1460, 1680):
        wing = frame[970:1003, x:x+100, :3]
        if (cv2.inRange(wing, (118, 175, 205), (255, 255, 255)) > 0).mean() < .8:
            return None
    stamps, price = balance(frame, task), _number(frame, task, PRICE)
    name, effect = _text(frame, task, NAME), _text(frame, task, EFFECT).rstrip('。.')
    if (name and effect and price and stamps and price <= stamps
            and _near(rings(frame, True), SELECTED)):
        return Offer(name, effect, stamps, price)


def activated(frame, task, item):
    return (page(frame, task) and _text(frame, task, NAME) == item.name
            and _text(frame, task, TAG) == '已激活' and balance(frame, task) == item.stamps-item.price)


def _near(points, target):
    hits = [p for p in points if dist(p, target) <= 10]
    return hits[0] if len(hits) == 1 else None


class _Skip(Exception):
    """这次不再加点，交回旅馆流程。"""


class _Short(Exception):
    """印章不够点下一个，正常收尾。"""


def allocate(task, native, journal, frame, read, guard, level=None):
    """只处理这一趟大厅。返回 False 时本次启动不再尝试。"""
    def wait(test, seconds=3):
        until = monotonic() + seconds
        for _ in range(16):
            fresh = read()
            if test(fresh):
                return fresh
            if monotonic() >= until:
                break
            task.sleep(.18)

    def click(label, point, still):
        def check():
            guard()
            # 黄圈一闪一闪，光标落上去叉号也会变色，有的画面正好认不出来，多看几张。
            if native.point is not None and wait(still, 1) is None:
                raise _Skip('画面变了，已跳过')
            if point != CLOSE and task.config.get(CFG_PERKS, True) is not True:
                raise _Skip('设置已关闭')
            guard()
        native.click_client('hotel_' + label, point, check)
        task.sleep(.4)

    def entry(f):
        return (hotel_free.is_lobby(f, task) and dot(f)
                and _text(f, task, (74, 189, 182, 225)) == '会员特权')

    def choose(f, panel):
        # 先看离中心最近的。每点一次，整棵树平移，刚选的节点移到面板左边的中心。
        # 保留这一轮的顺序，按节点间的相对距离在新画面找回下一个黄圈。
        points = rings(f, panel)
        previous = item = None
        for target in points:
            point = target
            if previous:
                moved = SELECTED[0]+target[0]-previous[0], SELECTED[1]+target[1]-previous[1]
                f = wait(lambda new: _near(rings(new, True), moved), 1)
                if f is None:
                    return item  # 移到画面外，或者被顶上的阴影盖住了，就点眼前这个
                point = _near(rings(f, True), moved)
            click('查看会员特权', point, lambda new: page(new, task) and _near(rings(new, panel), point))
            panel = True
            f = wait(lambda new: too_dear(new, task)
                     or offer(new, task) and (not item or _text(new, task, NAME) != item.name))
            if f is None:
                raise _Skip('没核对上特权、印章或激活按钮，已跳过')
            if too_dear(f, task):
                raise _Short
            item = offer(f, task)
            if '解锁' not in item.effect:  # 直接加成先点，「解锁更多的限定礼宾卡」这类往后放
                return item
            previous = target
        return item

    def settled():
        """打开后整棵树还会滑进来大半秒。最近的黄圈隔一次读图没动，才开始找。黄圈会闪，偶尔有一次认不出。"""
        seen = []

        def still(new):
            points = rings(new, False)
            if points:
                seen.append(points[0])
            return len(seen) > 1 and points and dist(*seen[-2:]) <= 3
        return wait(still)

    def spend(record):
        if wait(lambda new: page(new, task)) is None:
            raise _Skip('没认出会员特权页，已跳过')
        f = settled()
        if f is None:
            raise _Skip('没看到黄圈，可能在画面外，不拖动画面')
        for count in range(60):
            item = choose(f, count > 0)
            if item is None:
                if not count:
                    raise _Skip('没看到黄圈，可能在画面外，不拖动画面')
                return
            left = item.stamps-item.price
            plan = ActionPlan(KIND, 'activate', '会员特权', '激活',
                              f'{item.name}已激活，会员印章从{item.stamps}减到{left}', mutating=True)
            try:
                token = record.begin(plan)
            except (OSError, PendingOperationError):
                raise _Skip('没能写入待核验记录，未点击激活')
            click('激活会员特权', ACTIVATE, lambda new: offer(new, task) == item)
            f = wait(lambda new: activated(new, task, item))
            try:
                if f is None:
                    record.mark_uncertain(token, '未核实已激活和印章扣减')
                    raise _Skip('激活结果不明，已保留记录')
                record.confirm(token, plan.expected_effect)
            except (OSError, PendingOperationError):
                raise _Skip('没能更新待核验记录，请手动核对')
            task.log_info(f'会员特权：点了{item.name}（{item.effect}），还剩 {left} 个印章')
            if not left:
                return
            task.sleep(.35)
            f = read()
            if not page(f, task):
                raise _Skip('没认出会员特权页，已跳过')

    def leave():
        """关掉特权页，回到大厅。点一次没关上就再点，最多三次。"""
        f = wait(lambda new: page(new, task) or hotel_free.is_lobby(new, task))
        for _ in range(3):
            if f is None or not page(f, task):
                break
            click('关闭会员特权', CLOSE, lambda new: page(new, task))
            f = wait(lambda new: hotel_free.is_lobby(new, task))
            if f is None:
                f = read()
        return f if f is not None and hotel_free.is_lobby(f, task) else None

    problem, opened, short = '', False, False
    try:
        if level:
            click('返回旅馆大厅', hotel_free.CORNER, lambda f: hotel_free._difficulty(f, task) == level)
            frame = wait(lambda f: hotel_free.is_lobby(f, task))
            if frame is None:
                raise _Skip('没认出旅馆大厅，已跳过')
        if dot(frame) is False:
            return True
        if not entry(frame):
            raise _Skip('没认准入口，已跳过')
        record = journal.for_module(KIND)
        if record.has_pending():
            raise _Skip('有待核验记录，已跳过')
        opened = True
        click('打开会员特权', ENTRY, entry)
        spend(record)
    except _Short:
        short = True
        task.log_info('会员特权：剩下的印章不够点下一个，先留着')
    except _Skip as error:
        problem = str(error)

    if opened:
        try:
            lobby = leave()
            if lobby is None:
                problem = problem or '没确认回到旅馆大厅'
            elif not problem and not short and dot(lobby):
                task.log_info('会员特权：还有红点，黄圈可能在画面外，不拖动画面')
        except _Skip as error:
            problem = problem or str(error)
    if problem:
        task.log_info('会员特权：' + problem)
    return not problem
