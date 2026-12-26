"""认大世界里要走去的目标：画面里的标记、贴在屏幕边缘的标记、小地图上的同款图标和离目标的距离。

只读画面，不发输入。标记有三种，由调用方指明跟哪一种，同时在画面里也不会混：
- QUEST：任务栏里正在追踪的任务，菱形。样子取自同一张画面里任务栏自己的图标，不另存模板，所以主线（米白）、
  支线（青）、对决强敌（粉）通用，画面缩放带来的清晰度差别也一并抵消。距离读任务栏上的。
- BOUNTY：悬赏目标身上的白色四角星，灰蓝底牌，不进任务栏。样子固定，按量得的形状画出来比对。距离读星下方的。
- PATROL：正在追踪的高危人员巡逻点，纯白边的菱形，里面是狼人、蜡尸或女妖的头像。只认白边，三种通用。小地图上一直有，
  走到约 15 米内会消失。距离按小地图上离中心多远算，图标贴着外圈时才读画面里标记下方的。
数值由 12-23、12-24、12-25 的本机录像和 12-24 的六张悬赏实机截图量得。悬赏目标在画面外时是什么样还没有见过。
"""
import re
from dataclasses import dataclass
from functools import lru_cache
from math import atan2, ceil, degrees, hypot

import cv2
import numpy as np

from src.daily_flow.ocr import read_region_words

QUEST, BOUNTY, PATROL = 'quest', 'bounty', 'patrol'

ICON_X = 68.6                       # 任务栏图标的中心；第一条 y 为 254.3，往下每条 +171
PANEL = (40, 220, 98, 760)          # 在这一竖条里找图标
WORLD, MAP = .91, .61               # 画面里、小地图上的图标相对任务栏图标的大小
STAR, STAR_MAP = .5, .335           # 画面里、小地图上的悬赏标记相对 4K 原图的大小
BORDER, BORDER_MAP = .96, .88       # 画面里、小地图上的巡逻点白边相对 _border 的大小
RING = (960, 497, 701, 324)         # 目标在画面外时标记贴着的椭圆：中心和半径
MAP_AT = (190, 141, 66)             # 小地图中心，以及远处目标的图标所在的外圈半径
FOCAL = 975                         # 画面内偏移换算成角度用的焦距
PITCH = .25                         # 默认镜头俯角的正弦，只在小地图认不出时用来估计画面外目标的方向
BADGE = (124, 88, 76)               # 悬赏标记底牌的颜色（BGR）
DIAMOND, GLYPH, TINT = 60, .8, 25   # 轮廓或白线的反差、图案相似度、颜色差的界限
WHITE, NEUTRAL = 140, 10            # 巡逻点白边至少这么亮、三个颜色最多差这么多：实测最多差 9，任务标记最少差 11
WHITE_RISE, WHITE_RISE_MAP = 75, 50     # 白边的反差：画面里 81 以上，别的最高 67；小地图上 59 以上，别的白色东西最高 49
MAP_METRES = .563                   # 小地图上每像素多少米


@dataclass(frozen=True)
class Marker:
    x: int                          # 标记在 1920×1080 画面里的位置
    y: int
    edge: bool                      # 贴在边缘椭圆上：目标在画面外，位置只表示方向
    bearing: float                  # 目标在镜头正前方左右多少度，右为正，正后方为 ±180
    rough: bool                     # 方位只由边缘位置估出，镜头俯角不是默认值时可能前后颠倒
    metres: int | None              # 离目标的距离；读不到为 None
    score: float


def _grid(reach, scale):
    """画菱形核用的细网格：(半边长, 横坐标, 纵坐标, 把遮罩缩成归一核的函数)。"""
    n, fine = ceil(reach*scale)+1, 4
    axis = (np.arange((2*n+1)*fine)+.5)/fine-n-.5

    def kernel(mask):
        area = mask.astype('float32').reshape(2*n+1, fine, 2*n+1, fine).mean((1, 3))
        return area/area.sum()
    return n, *np.meshgrid(axis/scale, axis/scale), kernel


@lru_cache(maxsize=8)
def _outline(scale):
    """菱形的四条亮边（各一个核）、紧贴其内的暗圈，以及四边合在一起。"""
    n, x, y, kernel = _grid(17, scale)
    far = abs(x)+abs(y)
    line = (far >= 13.4) & (far <= 15.2)
    sides = [kernel(line & (x*a > 1.2) & (y*b > 1.2)) for a in (-1, 1) for b in (-1, 1)]
    return n, sides, kernel((far >= 8.8) & (far <= 10.6) & (y <= 0)), kernel(line)


@lru_cache(maxsize=4)
def _border(scale):
    """巡逻点白边的四条边，每条三个核：边本身、紧贴里侧、紧贴外侧。"""
    n, x, y, kernel = _grid(18.6, scale)
    far = abs(x)+abs(y)
    return n, [[kernel((far >= near) & (far <= away) & (x*a > 1.2) & (y*b > 1.2))
                for near, away in ((12.8, 14.8), (8, 10.4), (16.6, 18.6))] for a in (-1, 1) for b in (-1, 1)]


def _peaks(rise, floor=DIAMOND):
    """反差够大的各处，由强到弱，彼此隔开半个图标。"""
    found = []
    while True:
        _, best, _, (x, y) = cv2.minMaxLoc(rise)
        if best < floor:
            return found
        found.append((x, y))
        rise[max(0, y-14):y+15, max(0, x-14):x+15] = 0


def _diamonds(frame, box, scale):
    """box 内所有「四条边都比内圈亮」的菱形中心，由强到弱。"""
    n, sides, inner, _ = _outline(scale)
    x, y, r, b = box
    gray = frame[y:b, x:r, :3].min(axis=2).astype('float32')
    dark = cv2.matchTemplate(gray, inner, cv2.TM_CCORR)
    rise = np.minimum.reduce([cv2.matchTemplate(gray, side, cv2.TM_CCORR) for side in sides])-dark
    return [(x+px+n, y+py+n) for px, py in _peaks(rise)]


def _whites(frame, box, scale, floor):
    """box 内纯白边的菱形中心：至少三条边比里外两侧都亮。余下一条可能被方位字母或小地图上别的图标盖住。"""
    n, sides = _border(scale)
    x, y, r, b = box
    area = frame[y:b, x:r, :3]
    gray = area.min(axis=2).astype('float32')
    rise = []
    for side in sides:
        line, inner, outer = (cv2.matchTemplate(gray, kernel, cv2.TM_CCORR) for kernel in side)
        rise.append(line-np.maximum(inner, outer))
    whole, found = sum(side[0] for side in sides)/4, []
    for px, py in _peaks(np.partition(rise, 1, axis=0)[1], floor):
        tint = np.tensordot(whole, area[py:py+2*n+1, px:px+2*n+1], 2)
        if tint.min() >= WHITE and np.ptp(tint) <= NEUTRAL:
            found.append((x+px+n, y+py+n))
    return found


def tracked(frame):
    """任务栏上各条追踪目标图标的 y，自上而下。没有任务栏（菜单、过场、战斗）时为空。"""
    return sorted(y for x, y in _diamonds(frame, PANEL, 1.) if abs(x-ICON_X) <= 3)


def _tint(frame, x, y, scale):
    """轮廓四条边的平均颜色。"""
    n, _, _, line = _outline(scale)
    patch = frame[y-n:y+n+1, x-n:x+n+1, :3]
    return np.tensordot(line, patch, 2) if patch.shape[:2] == line.shape else np.full(3, -999.)


def _glyph(frame, y, scale):
    """把任务栏图标缩成指定大小：四张错开半个像素的图和外形，以及图标中心在图里的位置。

    标记随镜头移动，很少正好落在整数像素上。只比整数位置时同一图标会掉到 0.80，错开半个像素后最低 0.89。"""
    up, down, half = ceil(18*scale), ceil(24*scale), ceil(18*scale)
    size = (2*half+1, up+down+1)
    source = cv2.GaussianBlur(frame[y-30:y+36, 30:108, :3], (0, 0), .35/scale)
    shape = np.array([(0, -17.2), (17.2, 0), (15.8, 6.8), (0, 23.4), (-15.8, 6.8), (-17.2, 0)])
    looks = []
    for dx, dy in ((0, 0), (.5, 0), (0, .5), (.5, .5)):
        matrix = np.float32([[1/scale, 0, ICON_X-30-(half+dx)/scale], [0, 1/scale, 30.3-(up+dy)/scale]])
        image = cv2.warpAffine(source, matrix, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP).min(axis=2)
        mask = np.zeros(size[::-1], np.uint8)
        cv2.fillPoly(mask, [np.round((shape*scale+(half+dx, up+dy))*256).astype(np.int32)], 1, shift=8)
        looks.append((image.astype('float32'), mask.astype('float32')))
    return looks, (half, up)


@lru_cache(maxsize=8)
def _star(scale):
    """悬赏标记的图案，格式同 _glyph。坐标以 4K 画面的像素计，原点在星的中心；scale 为 .5 时是 1080p 画面里的大小。"""
    turns, fine = np.array([1, 1j, -1, -1j]), 8
    spike = np.array([-22.2j, 4.7-10.1j, 2.4-9.6j, -13.9j, -2.4-9.6j, -4.7-10.1j])
    core = [p*k for k in turns for p in (-12.3-12.3j, -5.8j)]
    hole = [p*k for k in turns for p in (-4.4-4.4j, -2.5j)]
    right = [1.9-25.5j, 1.9-22.2j, 10.8-13.7j, 13.7-13.7j, 13.7-10.2j, 23.9-.5j, 25.7-.5j, 25.7+10j, 3.6+32.2j]
    badge = right+[-p.conjugate() for p in reversed(right)]
    paint = [(badge, BADGE[2]), ([22.9j, 4.2+30.3j, -4.2+30.3j], 132), *((spike*k, 255) for k in turns),
             (core, 255), (hole, BADGE[2])]
    up, down, half = ceil(27*scale), ceil(34*scale), ceil(27*scale)
    size = (up+down+1, 2*half+1)
    looks = []
    for dx, dy in ((0, 0), (.5, 0), (0, .5), (.5, .5)):
        def fill(canvas, points, value):
            at = np.array([(p.real, p.imag) for p in points])*scale+(half+dx+.5, up+dy+.5)
            cv2.fillPoly(canvas, [np.round((at*fine-.5)*16).astype(np.int32)], value, shift=4)
            return canvas

        def shrink(canvas):
            return canvas.reshape(size[0], fine, size[1], fine).mean((1, 3))
        big = np.zeros((size[0]*fine, size[1]*fine), np.float32)
        mask = (shrink(fill(big.copy(), badge, 1)) > .99).astype('float32')
        for points, value in paint:
            fill(big, points, value)
        looks.append((cv2.GaussianBlur(shrink(big), (0, 0), .65*scale), mask))
    return looks, (half, up)


@lru_cache(maxsize=4)
def _star_parts(scale):
    """星的白线和底牌空白处，各自归一。"""
    (image, mask), at = _star(scale)[0][0], _star(scale)[1]
    line, blank = (image > 215).astype('float32'), ((image < BADGE[2]+8) & (mask > 0)).astype('float32')
    return line/line.sum(), blank/blank.sum(), at


def _stars(frame, box, scale):
    """box 内像悬赏标记的各处：白线比底牌亮，底牌颜色对，再比图案。返回 (相似度, 位置)。"""
    line, blank, (cx, cy) = _star_parts(scale)
    x, y, r, b = box
    area = frame[y:b, x:r, :3]
    rise = cv2.matchTemplate(area.min(axis=2).astype('float32'), line-blank, cv2.TM_CCORR)
    high, wide = line.shape
    hits = []
    for px, py in _peaks(rise):
        if abs(np.tensordot(blank, area[py:py+high, px:px+wide], 2)-BADGE).max() > TINT:
            continue
        near = x+px-5, y+py-5, x+px+wide+5, y+py+high+5
        score, _, at = _similar(frame, near, _star(scale))
        # 打开大地图时，图上的同款图标大 12%：更像那个大小的不是世界里的标记。
        if score >= GLYPH and score > _similar(frame, near, _star(scale*1.12))[0]:
            hits.append((score, at))
    return hits


def _similar(frame, box, glyph):
    """box 内与图案最像的位置和相似度，以及别处（隔开半个图标）的次高相似度。"""
    looks, (cx, cy) = glyph
    x, y, r, b = box
    gray = frame[max(0, y):b, max(0, x):r, :3].min(axis=2).astype('float32')
    high, wide = looks[0][0].shape
    if gray.shape[0] < high or gray.shape[1] < wide:
        return 0., 0., (0, 0)
    score = np.maximum.reduce([np.nan_to_num(cv2.matchTemplate(gray, image, cv2.TM_CCOEFF_NORMED, mask=mask),
                                             posinf=0, neginf=0) for image, mask in looks])
    _, best, _, (px, py) = cv2.minMaxLoc(score)
    gap = wide//2
    score[max(0, py-gap):py+gap+1, max(0, px-gap):px+gap+1] = 0
    return best, float(score.max()), (max(0, x)+px+cx, max(0, y)+py+cy)


def screen_bearing(x, y, edge):
    """只凭标记在画面里的位置估计目标方位。edge 时按默认俯角粗估，目标很高、很低或镜头俯角变过时会前后颠倒。"""
    return degrees(atan2(x-RING[0], (RING[1]-y)/PITCH) if edge else atan2(x-960, FOCAL))


def _on_map(frame, glyph):
    """小地图上同款图标相对正前方的角度。认不出为 None：被自己的箭头盖住，或用的是另一种图标（例如对决强敌）。"""
    cx, cy, rim = MAP_AT
    reach = rim+20
    best, other, (x, y) = _similar(frame, (cx-reach, cy-reach, cx+reach+1, cy+reach+1), glyph)
    if best < .7 or best-other < .1 or not 6 <= hypot(x-cx, y-cy) <= rim+5:
        return None
    return degrees(atan2(x-cx, cy-y))


def _metres(frame, task, box):
    """box 里的距离。恰好读到一个「数字m」才算。"""
    words = read_region_words(frame, task, *box)
    found = [int(m[1]) for w in words if (m := re.fullmatch(r'(\d{1,4})m', w))]
    return found[0] if len(found) == 1 else None


def _quests(frame, box, panel):
    """box 内与任务栏那个图标同色同图案的各处。返回 (相似度, 位置)。"""
    tint, glyph = _tint(frame, round(ICON_X), panel, 1.), _glyph(frame, panel, WORLD)
    hits = []
    for x, y in _diamonds(frame, box, WORLD):
        if abs(_tint(frame, x, y, WORLD)-tint).max() > TINT:
            continue
        score, _, at = _similar(frame, (x-19, y-19, x+20, y+25), glyph)
        if score >= GLYPH:
            hits.append((score, at))
    return hits


def _patrol(frame, task, box):
    """正在追踪的巡逻点。方位只看小地图；远处的图标贴着外圈，距离要看画面里的标记，它贴着画面边缘时下方没有数字。"""
    cx, cy, rim = MAP_AT
    reach = rim+20
    spots = [(degrees(atan2(x-cx, cy-y)), hypot(x-cx, y-cy), x, y) for x, y in
             _whites(frame, (cx-reach, cy-reach, cx+reach+1, cy+reach+1), BORDER_MAP, WHITE_RISE_MAP)
             if hypot(x-cx, y-cy) <= rim+5]
    if len(spots) == 1 and spots[0][1] <= rim-4:
        bearing, far, x, y = spots[0]
        return Marker(x, y, False, bearing, False, round(far*MAP_METRES), 1.)
    if not spots or len(spots) == 1 and (task is None or abs(spots[0][0]) >= 45):
        world = []
    else:
        world = _whites(frame, box, BORDER, WHITE_RISE)
    if len(spots) > 1 and len(world) == 1:      # 路过别的巡逻点时它也在小地图上，画面里却只标追踪的那个：取同一方向的图标
        x, y = world[0]
        way = screen_bearing(x, y, hypot((x-RING[0])/RING[2], (y-RING[1])/RING[3]) >= .985)
        spots = [min(spots, key=lambda spot: abs((spot[0]-way+180) % 360-180))]
    if len(spots) != 1:
        return None
    bearing, _, x, y = spots[0]
    metres = None
    if world and task and abs(bearing) < 45:
        wx, wy = world[0]
        metres = _metres(frame, task, (wx-48, wy+20, wx+49, wy+50)) if len(world) == 1 else None
    return Marker(x, y, False, bearing, False, metres, 1.)


def find_marker(frame, task=None, name='', kind=QUEST):
    """要跟的那个标记。看不到、对不上或分不清是哪一个时返回 None，不猜。

    kind 指明跟 QUEST、BOUNTY 还是 PATROL。任务栏同时有几条任务时，用 name 指明标题或目标文字里的字样。
    task 用来读文字，不给就没有距离。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    cx, cy, rx, ry = RING
    box = (cx-rx-20, cy-ry-20, cx+rx+21, cy+ry+30)
    if kind == PATROL:
        return _patrol(frame, task, box)
    if kind == BOUNTY:
        hits = _stars(frame, box, STAR)
    else:
        icons = tracked(frame)
        if name:
            icons = [y for y in icons if name in ''.join(read_region_words(frame, task, 92, y-22, 420, y+62))]
        if len(icons) != 1:
            return None
        hits = _quests(frame, box, icons[0])
    if len(hits) != 1:
        return None
    score, (x, y) = hits[0]
    around, edge = None, hypot((x-cx)/rx, (y-cy)/ry) >= .985
    if edge:
        around = _on_map(frame, _star(STAR_MAP) if kind == BOUNTY else _glyph(frame, icons[0], MAP))
    text = (x-48, y+20, x+49, y+50) if kind == BOUNTY else (88, icons[0]+55, 210, icons[0]+88)
    return Marker(x, y, edge, screen_bearing(x, y, edge) if around is None else around, edge and around is None,
                  _metres(frame, task, text) if task else None, round(score, 3))


class Stillness:
    """这一张画面与上一张相比几乎没变：站着不动或被挡住。走动、转视角时为 False；太暗太平看不出时也为 False。

    把画面中间分成 120 格，取有纹理的各格变化的中位数，所以自己原地跑步的动作、路人和雨雪不影响。
    录像里隔 0.2～0.5 秒的两张：站着多在 2 以内，走动最少 5、多在 10 以上。"""

    def __init__(self):
        self.last = None

    def __call__(self, frame):
        gray = cv2.cvtColor(frame[160:800, 480:1680, :3], cv2.COLOR_BGR2GRAY)
        gray = cv2.resize(gray, (150, 80), interpolation=cv2.INTER_AREA).astype('float32')
        tiles = gray.reshape(8, 10, 15, 10).transpose(0, 2, 1, 3).reshape(120, 100)
        before, self.last = self.last, tiles
        if before is None:
            return False
        rich = np.minimum(before.std(axis=1), tiles.std(axis=1)) >= 4
        return bool(rich.sum() >= 30 and np.median(abs(tiles-before).mean(axis=1)[rich]) <= 3)
