"""地产协助要读的画面：地产页右上角的协助图标、协助报告、协助总览和选人页。只读画面，不发输入。

坐标为 1920×1080，取自 4K 实录（未入库）。"""
from dataclasses import dataclass, field
import re
from typing import Any

from src.daily_flow.modules.gift_ui import find, read

CLAIMABLE, FREE, RUNNING, FULL, UNKNOWN = '可领', '空闲', '进行中', '已满', '未知'
OVERVIEW, PICK = '协助总览', '角色列表'      # 左上角的页名
REPORT = '协助报告'                         # 领取后弹出的报告，标题在上方中间

# 点击位置
ICON, TAB, START = (1838, 160), (164, 151), (1624, 989)  # 地产页的协助图标；总览的「协助」页签；「开始协助」
AGAIN, CLOSE = (1214, 989), (706, 988)      # 协助报告的「一键协助」和「关闭」
# 文字区域
TITLE_AREA, REPORT_AREA = (60, 38, 260, 94), (780, 200, 1130, 275)
BADGE_AREA, HINT_AREA = (1790, 190, 1885, 222), (1480, 130, 1795, 205)  # 协助图标的下面和左边
LIMIT_AREA, NAMES_AREA, BUTTONS_AREA = (1570, 128, 1850, 172), (335, 190, 800, 1000), (1570, 190, 1825, 1000)
START_AREA, PRICE_AREA = (1410, 961, 1838, 1017), (1400, 560, 1880, 961)    # 选人页的按钮；按钮和奖励之间，平时没有字
DONE_AREA, AGAIN_AREA = (553, 285, 900, 850), (1060, 961, 1368, 1017)   # 协助报告里的地产名，下面到完整的最后一行；「一键协助」
DONE_REWARD, DONE_FACES = (556, 69), ((1089, 44), (1209, 44))   # 协助报告一行里第一件奖励和两个头像：横坐标，比地产名低多少
BUTTON_X, NAME_Y, TIME_Y, BUTTON_Y = 1697, 232, 256, 320    # 总览第一行
ROWS, ROW_STEP = 4, 197.5                   # 按行距一屏放得下四行，实录里只有两行
ROW_REWARD, ROW_FACES = (344, 318), ((1245, 290), (1365, 290))  # 第一行的第一件奖励和两个头像
REWARD, SLOTS = (1751, 487), ((1570, 324), (1690, 324))     # 选人页的第一件奖励和协助小队的两个位置
CARD_X, CARD_Y, CARD_DX, CARD_DY = 380, 230, 424, 255   # 第一张角色卡的中间，和到右边、下边一张的距离
NOTE_Y = 44                                 # 卡上那句收益说明比中间低多少
CARD_ROWS = 3                               # 第四行只露出一半，读不到说明


@dataclass(frozen=True)
class Count:
    busy: int                   # 派出去几组
    total: int                  # 最多几组

    def __str__(self):
        return f'{self.busy}/{self.total}'


@dataclass(frozen=True)
class Row:
    name: str                   # 哪处地产
    button: str                 # 按钮上的字，读不到时为空
    timed: bool                 # 有没有剩余时间
    point: tuple[int, int]
    reward: Any = field(default=None, compare=False, repr=False)    # 第一件奖励的小图，每处地产不一样
    faces: tuple = field(default=(), compare=False, repr=False)     # 两个头像的小图

    @property
    def state(self):
        return {('召回', True): RUNNING, ('协助', False): FREE}.get((self.button, self.timed), UNKNOWN)


@dataclass(frozen=True)
class Done:
    """协助报告里的一行。"""
    name: str                   # 哪处地产完成了
    reward: Any = field(default=None, compare=False, repr=False)
    faces: tuple = field(default=(), compare=False, repr=False)


@dataclass(frozen=True)
class Overview:
    count: Count
    rows: tuple[Row, ...]


@dataclass(frozen=True)
class Team:
    filled: int                 # 协助小队站了几个人
    ready: bool                 # 「开始协助」亮没亮
    reward: Any = field(default=None, compare=False, repr=False)
    faces: tuple = field(default=(), compare=False, repr=False)


def _cut(frame, x, y):
    """头像或奖励正中的一小块。派出后「协助开始」的动画会盖到头像边上，取大了就对不准。"""
    return frame[y-18:y+18, x-18:x+18, :3].copy()


def alike(one, other):
    """两张小图是不是同一张，允许错开 4 像素。一片纯色和什么都对得上，不算。"""
    import cv2
    return other.std() > 10 and cv2.matchTemplate(one, other[4:-4, 4:-4], cv2.TM_CCOEFF_NORMED).max() > .9


def same_team(one, other):
    return len(one) == len(other) and all(map(alike, one, other))


def page(frame, task):
    """协助总览、选人页或协助报告，其他画面为 None。协助总览的页名上方还有一行「城市地产」。"""
    for area, names in ((TITLE_AREA, (OVERVIEW, PICK)), (REPORT_AREA, (REPORT,))):
        texts = [text for text, _ in read(frame, task, area)]
        if name := next((name for name in names if name in texts), None):
            return name
    return None


def _count(frame, task, area, label):
    m = re.search(label + r'(\d)/(\d)$', ''.join(text for text, _ in read(frame, task, area)))
    return Count(int(m[1]), int(m[2])) if m else None


def badge(frame, task):
    """地产页协助图标下面的次数。有完成的等着领时，那里只有一个数字，读不出次数。"""
    return _count(frame, task, BADGE_AREA, '^')


def finished(frame, task):
    """协助图标左边有没有写「协助完成，可领取奖励」。平时那里只有地图。"""
    return any('协助完成' in text for text, _ in read(frame, task, HINT_AREA))


def entrance(frame, task):
    """地产页上协助这一块的状态。只看协助图标周围，和左上角的普通收益无关。"""
    if finished(frame, task):
        return CLAIMABLE
    count = badge(frame, task)
    if count is None or count.busy > count.total:
        return UNKNOWN
    return FREE if count.busy < count.total else FULL


def overview(frame, task):
    """协助总览的次数和每一行。停在别的页签时没有次数，和没读全一样为 None。"""
    count = _count(frame, task, LIMIT_AREA, '协助上限[：:]') if page(frame, task) == OVERVIEW else None
    if count is None:
        return None
    names, buttons, rows = read(frame, task, NAMES_AREA), read(frame, task, BUTTONS_AREA), []
    for i in range(ROWS):
        down = round(ROW_STEP*i)
        at = lambda texts, y: ''.join(text for text, point in texts if abs(point[1] - y - down) < 12)
        if name := at(names, NAME_Y):
            rows.append(Row(name, at(buttons, BUTTON_Y), bool(re.fullmatch(r'\d+:\d\d:\d\d', at(buttons, TIME_Y))),
                            (BUTTON_X, BUTTON_Y + down), _cut(frame, ROW_REWARD[0], ROW_REWARD[1] + down),
                            tuple(_cut(frame, x, y + down) for x, y in ROW_FACES)))
    return Overview(count, tuple(rows)) if rows else None


def running(view, done):
    """协助报告里的这两个人是不是又在同一处地产计时。同一个地名在两页上可能读得不一样，用第一件奖励认地产。"""
    return any(row.state == RUNNING and alike(row.reward, done.reward) and same_team(row.faces, done.faces)
               for row in view.rows)


def report(frame, task):
    """协助报告的每一行。后面地图上的地名会暗暗地透出来，奖励的数量也在这一列，所以只认亮着的、旁边有两个头像的名字。"""
    if page(frame, task) != REPORT:
        return ()
    lit, rows = lambda x, y: _cut(frame, x, y).max() > 170, []
    for name, (x, y) in read(frame, task, DONE_AREA):
        faces = [(left, y + down) for left, down in DONE_FACES]
        if not name.isdigit() and all(lit(*point) for point in ((x, y), *faces)):
            rows.append(Done(name, _cut(frame, DONE_REWARD[0], y + DONE_REWARD[1]), tuple(_cut(frame, *point) for point in faces)))
    return tuple(rows)


def again(frame, task):
    """「一键协助」按钮上只有这四个字。多出来的字可能是价格，不点。"""
    return [text for text, _ in read(frame, task, AGAIN_AREA)] == ['一键协助']


def cards(frame, task):
    """看得全的角色卡，照游戏的顺序，有额外收益的提到前面。说明看不懂的不算。"""
    bonus, plain = [], []
    for y in range(CARD_Y, CARD_Y + CARD_DY*CARD_ROWS, CARD_DY):
        for text, point in sorted(read(frame, task, (235, y+NOTE_Y-25, 1310, y+NOTE_Y+25)), key=lambda item: item[1]):
            if '收益' in text:
                (plain if '没有' in text else bonus).append((CARD_X + CARD_DX*round((point[0]-CARD_X)/CARD_DX), y))
    return tuple(bonus + plain)


def _taken(frame, x, y):
    """协助小队的这个位置有没有人。空位是一块纯色加中间的「＋」，避开它看四角。"""
    return max(frame[y+dy:y+dy+22, x+dx:x+dx+22, :3].std() for dx in (-30, 8) for dy in (-30, 8)) > 10


def team(frame, task):
    """选人页右边的协助小队。不在选人页时为 None。"""
    if page(frame, task) != PICK or find(frame, task, START_AREA, '开始协助') is None:
        return None
    return Team(sum(_taken(frame, *slot) for slot in SLOTS), bool(frame[966:1012, 1440:1520, 2].mean() > 150),
                _cut(frame, *REWARD), tuple(_cut(frame, *slot) for slot in SLOTS))


def free_of_charge(frame, task):
    """按钮上只有「开始协助」，它和奖励之间也没有别的字。多出来的字可能是价格，不点。"""
    return [text for text, _ in read(frame, task, START_AREA)] == ['开始协助'] and not read(frame, task, PRICE_AREA)
