"""旅馆里看门标和物品标记：在画面哪里、房间换没换、画面动没动、能不能按 F。

标记是立在门或物品上方的图标和名字，远近大小不同，会被头、人和别的标记挡住一部分；左上角的字总在最上层。
都取三种颜色里最暗的一种来比：白字仍是白的，暖色的灯、墙和金边变暗。
一个标记拆成前两个字、后两个字、图标三块，各比各的，认准一块就知道整个标记在哪里。
"""
from collections import deque
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import cv2
import numpy as np

from src.daily_flow.reconnect import monotonic
from src.daily_flow.modules.hotel_door import counter
from src.daily_flow.modules.hotel_gate import Gates
from src.daily_flow.modules.hotel_walk import GATE, Door, Look
from src.daily_flow.key_vision import F_TEMPLATE as KEY, f_prompt

ASSETS = Path(__file__).resolve().parents[3]/'assets/templates'
MARKS = 'sp_auto_hotel_marks_1920x1080_0_0.png'        # 每行一种标记，字高 48，名字中心在 (132, 140)
PROMPT = 'sp_auto_hotel_prompt_1920x1080_78_294.png'   # 「选择一扇门进入下一房间」，字和描边以外为 0
WORDS = (0, 45), (61, 104), (103, 147), (181, 228)     # 其中「选择」「扇门」「进入」「房间」各占哪几列
ROW, FULL = 164, 48
KIND = ('战斗门', '精英门', '首领门', '精英门', '补给门', '事件门',     # 各行是什么，第四行是「战斗·困难」
        '住宿激励', '退房离店', '恢复生命值', '战斗门')
SHOP, TABLE, LONG = 4, 8, 9                            # 商人头上也是「补给商店」，与补给门同一行；餐桌；「无伤战斗」这类名字
START = '开战点'                                       # 进门后按 F 开打的沙漏，头上的名字和进来的那扇门一样
EVENT = '事件门'                                       # 事件房里的电话或人，头上的名字和图标也和事件门一样
HEAD, TAIL, ICON, LOW = 0, 1, 2, 3                     # 标记的几块：前两个字、后两个字、图标、图标的下面六成
MIDDLE = 82, 174                                       # 各块占哪几列
NAME = {HEAD: (33, 132), TAIL: (132, 231), ICON: MIDDLE}
PARTS = ({HEAD: (82, 183), ICON: MIDDLE}, NAME, {HEAD: (33, 132), TAIL: (132, 231)},
         {HEAD: (25, 126), TAIL: (138, 239), ICON: MIDDLE}, NAME, NAME,
         NAME, NAME, {HEAD: (9, 108), TAIL: (156, 254), ICON: MIDDLE}, {TAIL: (132, 231), ICON: MIDDLE})
DRAWN = {(LONG, TAIL): 1, (LONG, ICON): 0, (LONG, LOW): 0}  # 前两个字不认，后两个字和图标用别的行的图
FIGHT = {0: HEAD, 1: TAIL, 2: TAIL, 3: HEAD, LONG: TAIL}   # 哪几行的哪一块是「战斗」
NAMES = (0, HEAD), (1, HEAD), (2, HEAD), (SHOP, HEAD), (SHOP, TAIL), (5, HEAD), (5, TAIL), (TABLE, HEAD)   # 找门时认哪几块
ICONS = (0, LOW), (1, LOW), (SHOP, LOW), (5, LOW)      # 名字认不出来时单独认图标。厂房大门的横梁会挡住图标上沿，所以只比下面六成
SURE, LIKELY = .85, .7   # 录像里认对的一块多在 .90 以上，认错的名字最高 .75、图标最高 .73；像七成时要另一块也认准
SIZES = [11.5*1.16**i for i in range(-1, 11)]          # 每个字 10～54 像素，最小的在四十米左右；门标在进门以前到不了 40
TOP = 500                                              # 这一行以上按所有常用字号找


class Mark(NamedTuple):
    row: int
    x: float        # 名字中心
    y: float
    size: float     # 每个字多少像素


@lru_cache(None)
def _picture(name):
    return cv2.imdecode(np.fromfile(ASSETS/name, np.uint8), cv2.IMREAD_GRAYSCALE)


@lru_cache(None)
def _piece(row, part, size):
    """标记的一块缩到每个字 size 像素：图、遮罩、它的中心离名字中心多远。"""
    x, r = PARTS[row].get(part, MIDDLE)
    y, b = {ICON: (0, 96), LOW: (36, 96)}.get(part, (115, 164))
    k = size/FULL
    row = DRAWN.get((row, part), row)
    image = _picture(MARKS)[row*ROW+y:row*ROW+b, x:r]
    small = cv2.resize(image, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    mask = cv2.resize((image > 0).astype(np.uint8), small.shape[::-1], interpolation=cv2.INTER_NEAREST) if part in (ICON, LOW) else None
    return small, mask, ((x+r)/2-132)*k, ((y+b)/2-140)*k


def _white(image):
    blue, green, red = cv2.split(image[:, :, :3])
    return cv2.min(cv2.min(blue, green), red)


def _ink(white):
    """每一点比周围白多少，按周围离纯白还剩多少来算：名字后面是亮的、一直在动的膜时，笔画也和在暗墙上一样清楚。"""
    ground = cv2.morphologyEx(white, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    return ((white.astype(np.float32)-ground)*255/np.maximum(255.-ground, 48)).astype(np.uint8)


def _half(image):
    return cv2.resize(image, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)


def _match(image, template, mask=None):
    """最像的一处：(相似度, 中心 x, 中心 y)。"""
    h, w = template.shape
    if image.shape[0] < h or image.shape[1] < w:
        return 0., 0., 0.
    scores = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED, mask=mask)
    if mask is not None:
        scores[~np.isfinite(scores)] = 0
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    return score, x+(w-1)/2, y+(h-1)/2


def _cut(image, x, y, w, h):
    """以 (x, y) 为中心裁一块，返回图和左上角。"""
    left, top = max(0, round(x-w/2)), max(0, round(y-h/2))
    return image[top:max(top, round(y+h/2)), left:max(left, round(x+w/2))], left, top


def _rough(half, row, part, sizes):
    """在缩小一半的图里大致找最像的两处：[(相似度, 标记)]，坐标按原大小。"""
    found = []
    for size in sizes:
        piece, mask, dx, dy = _piece(row, part, round(size*2)/4)
        score, x, y = _match(half, piece, None if part == LOW else mask)       # 带遮罩要慢两倍多：单独找图标时粗找不带，细比再带
        found.append((score, Mark(row, 2*(x-dx)+.5, 2*(y-dy)+.5, size)))
    found.sort(key=lambda f: -f[0])
    first = found[0][1]
    return found[:1]+[f for f in found if abs(f[1].x-first.x) > first.size or abs(f[1].y-first.y) > first.size][:1]


def _check(white, part, mark, reach=4, scales=(.92, .95, .975, 1., 1.025, 1.05, 1.08)):
    """假定标记在 mark 处，仔细比其中一块：(相似度, 按这一块重新算出的标记)。"""
    best = 0., mark
    for scale in scales:
        size = round(mark.size*scale*4)/4
        piece, mask, dx, dy = _piece(mark.row, part, size)
        image, left, top = _cut(white, mark.x+dx, mark.y+dy, piece.shape[1]+2*reach, piece.shape[0]+2*reach)
        score, x, y = _match(image, piece, mask)
        if score > best[0]:
            best = score, Mark(mark.row, left+x-dx, top+y-dy, size)
    return best


def _sure(white, part, score, mark):
    """认出其中一块以后，确定是哪种标记；拿不准时为 None。"""
    if score < LIKELY:
        return None
    if FIGHT.get(mark.row) == part:                       # 「战斗」也可能是「精英战斗」这类名字的一半
        x = mark.x+_piece(mark.row, part, mark.size)[2]

        def others(row):
            way = Mark(row, x-_piece(row, FIGHT[row], mark.size)[2], *mark[2:])
            return max(_check(white, p, way, 3, (1.,))[0] for p in PARTS[row] if p != FIGHT[row]), way
        fits, way = max(map(others, FIGHT), key=lambda f: f[0])
        # 走到门前图标会出画面，已经知道前面还有两个字的照旧算。
        mark = way if fits > .6 else mark if mark.row == LONG else Mark(0, x, *mark[2:])
    elif part == LOW and mark.row == 0 and _check(white, TAIL, mark._replace(row=3), 3, (1.,))[0] > .6:
        mark = mark._replace(row=3)                       # 「战斗·困难」的图标和「战斗」一样，看后面还有没有「困难」
    if score < SURE and max(_check(white, p, mark, 3)[0] for p in PARTS[mark.row] if p != part) < SURE:
        return None
    return mark


def _spots(white):
    """有纯白细笔画的几块地方。"""
    thin = cv2.morphologyEx(white, cv2.MORPH_TOPHAT, np.ones((9, 9), np.uint8))
    dense = cv2.resize((thin > 75).astype(np.uint8)*255, None, fx=.125, fy=.125, interpolation=cv2.INTER_AREA)
    dense = cv2.dilate((dense > 25).astype(np.uint8), np.ones((3, 5), np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(dense)
    return [(max(0, 8*x-10), max(0, 8*y-6), 8*(x+w)+10, 8*(y+h)+6) for x, y, w, h, area in stats[1:].tolist() if area > 18]


def _search(white, words, sizes):
    """整张画面里找这几块，返回认准的标记，和图标、名字各自最像的有多像。"""
    found = []
    spots = [(x, y, r, min(b, TOP), sizes) for x, y, r, b in _spots(white[:TOP])]
    if len(white) > TOP:
        # 远门的字高约 11～14 像素，往上多看一行，免得切断名字。
        start = TOP-20
        spots.extend((x, y+start, r, b+start, sizes[:2]) for x, y, r, b in _spots(white[start:]))
    for x, y, r, b, scales in spots:
        half = _half(white[y:b, x:r])
        for row, part in words:
            for score, mark in _rough(half, row, part, scales):
                if score > .55:
                    score, mark = _check(white, part, mark._replace(x=x+mark.x, y=y+mark.y))
                    found.append((score, part, mark))
    marks = []
    for score, part, mark in sorted(found, key=lambda f: -f[0]):
        mark = _sure(white, part, score, mark)
        if mark and all(abs(mark.x-m.x) > 2*m.size or abs(mark.y-m.y) > m.size for m in marks):
            marks.append(mark)
    return marks, [max((score for score, part, _ in found if (part == LOW) == icon), default=0.) for icon in (True, False)]


def _prompt_line(line):
    """「选择一扇门进入下一房间」有多像、向右偏多少。

    窗口大小不同，字距也不同（1080p 时整句短 5 像素），整句一起比会错开，所以每两个字各比各的，取第三像的。"""
    prompt = _picture(PROMPT)
    found = []
    for x, r in WORDS:
        word = prompt[:, x:r]
        score, at, _ = _match(line[:, x:r+64], word, (word > 0).astype(np.uint8))
        found.append((score, round(at-(r-x-1)/2)-32))
    score = sorted(found)[1][0]
    return score, next(shift for s, shift in found if s >= score)       # 靠左的字离房号近，偏得一样多


def _person(mark):
    """「补给商店」也挂在商人头上，只有门标的一半高：同样大小的字，位置更低。字小于 20 时离得远，分不清，当成门。"""
    slant = 960/(960**2+(mark.x-960)**2)**.5            # 偏在一边的字会显得更大、更高
    size = mark.size*slant
    return size > 20 and (540-mark.y)*slant < 25*size-280


def _key(frame):
    """粗看有没有 F 键。"""
    gray = cv2.cvtColor(frame[505:585, 925:965, :3], cv2.COLOR_BGR2GRAY)
    return _match(gray, _picture(KEY)[3:29, 4:30])[0] > .6


def _prompt(frame):
    """有没有交互提示的 F 键。没有时 f_prompt 要四十多毫秒，走路时每张都看太慢，先粗比一次排除。"""
    return _key(frame) and f_prompt(frame)


def _row(kind):
    if kind == START:
        return 0                                          # 沙漏头上写的是「战斗」
    return SHOP if kind == '补给商店' else KIND.index(kind)


class DoorEyes:
    """每次取一张新画面。不带 door 时站着认全部门标；带 door 时只找这一扇，先看它该在的地方。

    kind 给出「住宿激励」「退房离店」「补给商店」（商人）「恢复生命值」「开战点」或 EVENT 时，只看这一种标记，不看门。
    ahead(画面) 核对左上角是不是已经换成下一间的房号：脚碰到门槛就换，人可能还在门外，被门框挡着。
    shop 说这间是不是补给房，不知道时为 None，看画面判断。
    """

    def __init__(self, capture, task, kind=None, clock=monotonic, ahead=None, shop=None):
        self.capture, self.task, self.kind, self.clock, self.ahead = capture, task, kind, clock, ahead
        self.bottom = TOP if kind else 552  # 远门的名字贴近第 540 行，再留一行小字
        self.count = 0
        self.number = None                  # 开始时左上角的房间号
        self.known = shop is not None
        self.shop = bool(shop)              # 这间房里有商人，「补给商店」不是门
        self.marks = []                     # 上次看到的标记：整张认时是全部，跟着走时是那一个
        self.merchant = []                  # 这张画面里商人头上的标记
        self.gates = Gates()                # 门标认不出来时看门洞
        self.saw = 0., 0.                   # 上一张里图标、名字最像的有多像
        self.past = deque(maxlen=8)         # 最近几张的 (时间, 缩小的画面)

    def __call__(self, door=None):
        frame = self.capture()
        now = self.clock()
        self.count += 1
        seen, gates, saw = [], (), ()
        self.saw, self.merchant = (0., 0.), []
        if door is None:
            seen = self._all(frame)
            if self.kind is None and not seen:
                gates = self.gates(frame, _key(frame), self.shop)
                if len(self.gates.shots) > 1:             # 在同一个地方的第二张起，换一种认法再试
                    seen = self._again(frame, gates != ())
                if gates:                                 # 商人站在近处时裙摆一直在动，也像门洞
                    gates = tuple(g for g in gates if all(abs(g.x-m.x) > 4*m.size for m in self.merchant))
                gates, saw = () if seen else gates, (*self.saw, self.gates.best)
            self.marks = seen
        elif 0 <= door.x < 1920 and door.y >= 0:
            seen = self._follow(frame, door)
            self.marks = seen or self.marks
        doors = tuple(Door(self.kind or KIND[m.row], m.x, m.y, m.size) for m in seen)
        here = self._here(frame)
        onward = not here and self.ahead is not None and self.ahead(frame)
        if not here and not onward and self.ahead:        # 图没比上时读字：读得出房号，又不是下一间的，就还在这间房
            here = counter(frame, self.task) is not None
        return Look(now, self.count, here or onward, doors, door is None, self._still(frame, now), gates, saw, frame,
                    prompt=self.kind is not None and _prompt(frame), next=onward, fresh=self.fresh)

    def fresh(self):
        """等转完后再取新画面，只核对房号，不找门标。碰到门口的光以后，房号已经是下一间的也行。"""
        frame = self.capture()
        here = self._here(frame) or self.ahead is not None and self.ahead(frame)
        return frame if here and self.number is not None else None

    # ---- 标记 ----
    def _wide(self, frame, words, ink=False):
        """环视或跟丢时，沿画面全宽找标记。"""
        white = _white(frame[:self.bottom])
        white[100:345, :330] = 0                          # 左上角的字另看
        sizes = SIZES if self.kind else SIZES[1:10]
        if self.kind == '住宿激励':                        # 画面边上宝箱名字压着壁灯，粗找时容易跳过 35 像素这一档
            sizes = [*sizes, 35.]
        marks, saw = _search(_ink(white) if ink else white, words, sizes)
        if not marks and self.kind in ('住宿激励', '退房离店'):
            # 大厅里仰着看，远处的名字会落在画面中线以下。和上半部重叠一行字，免得从中间切断。
            start = TOP-60
            lower = _white(frame[start:640])
            if _key(frame):                               # F 旁边也写着同样的名字
                lower[520-start:600-start, 1020:1340] = 0
            marks, scores = _search(lower, words, sizes)
            saw = map(max, saw, scores)
            marks = [m._replace(y=m.y+start) for m in marks]
        self.saw = tuple(map(max, saw, self.saw))
        merchant = [m for m in marks if m.row == SHOP and _person(m)]
        self.merchant += merchant
        if self.kind == '补给商店':
            return merchant
        if not self.known:                  # 商人离得远时只看高低分不清；有餐桌的也一定是补给房
            self.shop = self.shop or bool(merchant) or any(m.row == TABLE for m in marks)
        return [m for m in marks if not (self.shop and m.row == SHOP)]

    def _all(self, frame):
        if self.kind == START:
            return [m for m in self._wide(frame, ((0, HEAD), (1, HEAD))) if m.row in FIGHT]
        if self.kind:
            row = _row(self.kind)
            return self._wide(frame, ((row, HEAD), (row, TAIL)))
        marks = [m for m in self._wide(frame, NAMES) if m.row != TABLE]
        if marks and all(KIND[m.row] != '战斗门' for m in marks):     # 宝箱的标记常盖住「战斗」的名字：再看图标，免得去打困难的
            marks += [m for m in self._wide(frame, ICONS[:2])
                      if all(abs(m.x-o.x) > 2*m.size or abs(m.y-o.y) > m.size for o in marks)]
        return marks

    def _again(self, frame, moving):
        """照平常的认法没有门标：图标单独认；画面里有东西在动时，名字可能压在门洞的膜上，和它周围比着再认。认准的标准不变。"""
        marks = self._wide(frame, ICONS)
        if moving and not marks:
            marks = self._wide(frame, NAMES, True)
        return [m for m in marks if m.row != TABLE]

    def _follow(self, frame, door):
        """先在预计的位置附近找，找不到再看整幅上半部。朝门洞走时只看它上方，哪种门标都认。"""
        if door.kind == GATE:
            white = _white(frame[:self.bottom])
            white[100:345, :330] = 0
            image, left, top = _cut(white, door.x, door.y-20, 460, 320)
            marks = (_search(image, NAMES, SIZES[1:10])[0] or _search(image, ICONS, SIZES[1:10])[0]
                     or _search(_ink(image), NAMES, SIZES[1:10])[0])
            marks = [m._replace(x=left+m.x, y=top+m.y) for m in marks]
            return [m for m in marks if m.row != TABLE and not (m.row == SHOP and (self.shop or _person(m)))]
        known = [m for m in self.marks if self.kind or KIND[m.row] == door.kind]
        old = min(known, key=lambda m: abs(m.x-door.x)+abs(m.y-door.y), default=Mark(_row(door.kind), 0, 0, 18))
        image, left, top = _cut(frame[:self.bottom], door.x, door.y-40, 260, 240)
        plain = _white(image)
        names = [part for part in PARTS[old.row] if part != ICON]
        for white, parts in (plain, PARTS[old.row]), (plain, [LOW]*(ICON in PARTS[old.row])), (_ink(plain), names):
            half = _half(white)
            for part in parts:
                score, mark = _rough(half, old.row, part, [old.size*k for k in (.87, .93, 1., 1.07, 1.15, 1.23)])[0]
                if score > .55:
                    score, mark = _check(white, part, mark, 3)
                    mark = _sure(white, part, score, mark)
                    if mark and mark.row == old.row:
                        return [mark._replace(x=left+mark.x, y=top+mark.y)]
        marks = self._wide(frame, [(old.row, part) for part in names])
        return sorted((m for m in marks if m.row == old.row), key=lambda m: abs(m.x-door.x))[:1]

    # ---- 固定位置的字和按键 ----
    def _here(self, frame):
        """房间号没变；找门时提示那句话也还在。只比笔画和贴着笔画的黑边，后面是亮墙还是黑影都一样。"""
        white = _white(frame[142:325, 10:350])            # 转视角时这些字会一起左右晃
        shift = 0
        if self.kind is None:
            score, shift = _prompt_line(white[149:180, 36:328])
            if score < .6:
                return False
        strip = np.maximum(white[:46], 120)
        if self.number is None:
            core = strip[1:45, 37+shift:99+shift]         # 房间号是纯白的，「/12」是灰的
            strokes = (core > .8*core.max()).astype(np.uint8)
            if not 50 < strokes.sum() < 600:              # 没有房间号，或正好和亮墙混在一起
                return self.kind is None
            self.number = core, cv2.dilate(strokes, np.ones((3, 3), np.uint8))
        return _match(strip[:, 4:132], *self.number)[0] > .75

    # ---- 画面动没动 ----
    def _still(self, frame, now):
        """与 0.12 秒以前的画面比，人物以外几乎没变。隔得太近时走动也变得很少，所以不直接比上一张。"""
        gray = cv2.cvtColor(frame[160:800, 480:1680, :3], cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, (150, 80), interpolation=cv2.INTER_AREA).astype('float32')
        tiles = gray.reshape(8, 10, 15, 10).transpose(0, 2, 1, 3).reshape(120, 100)
        before = next((old for t, old in reversed(self.past) if now-t >= .12), None)
        self.past.append((now, tiles))
        if before is None:
            return False
        rich = np.minimum(before.std(axis=1), tiles.std(axis=1)) >= 4
        return bool(rich.sum() >= 30 and np.median(abs(tiles-before).mean(axis=1)[rich]) <= 2.5)
