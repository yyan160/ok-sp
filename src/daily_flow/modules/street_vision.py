"""街上找伪装成路人的怪物时要看的画面：小地图外圈、观察时顶部的徽记、「揭发」。只读画面，不发输入。

小地图随镜头转，正上方就是镜头正前方。外圈平时不上色；附近有伪装者时变红，附近有东西可拿时变金。
上色后圈外多一个尖角，指向最近的那一个。尖角只有大小两档，不是连续变化；再近就没有尖角，只剩向外扩散的波纹。
距离由录像里路人走过的时间和人在画面里的高矮推算，误差约三成。
坐标为 1920×1080，数值取自 12-23 的 4K 街头录像（未入库），缩成 2K、1K 后结果相同；12-25 逛街录像里没有误认。"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

CENTER, BOX = (190., 142.5), (54, 6, 330, 276)     # 小地图中心，以及连同圈外尖角在内的范围
INNER, OUTER = 78, 130                             # 展开这一圈半径：米白细线在 81，上色的圈 83～88，尖角从 91 往外
PLAIN, RED, GOLD = 'plain', 'red', 'gold'
FAR, NEAR, BESIDE = 'far', 'near', 'beside'        # 约 7～20 米、3～7 米、3 米以内
SHARE = .5          # 圈上过半的角度是这个颜色才算。实测上色时 .67 以上，平时最高 .32
DARK = 110          # 红圈和红尖角的绿、蓝都比这暗。晚霞的天和它前面没上色的圈也偏红，但绿、蓝在 120 以上
LINE, GILT = 11, 25     # 细线、金圈比两侧亮多少才算小地图在。细线：有 13 以上，没有时最高 9；金圈：31 以上，其他最高 19
BIG = 135           # 尖角的面积：小的最大 122，大的最小 143
NOISE = 250         # 尖角以外的红点多于这么多是波纹正在扩散，这一帧的尖角不可信。平时最高 14，扩散时 467 以上

AIM, LOCK, EXPOSE, MARK = 'aim', 'lock', 'expose', 'mark'
ASSETS = Path(__file__).resolve().parents[3]/'assets/templates'
GLYPHS = {AIM: ('sp_auto_street_aim_1920x1080_937_24.png', (905, 5, 1015, 100)),       # 顶部的徽记，对上人后变大
          LOCK: ('sp_auto_street_lock_1920x1080_929_27.png', (905, 5, 1015, 100)),
          EXPOSE: ('sp_auto_street_expose_1920x1080_922_900.png', (900, 885, 1040, 945)),
          MARK: ('sp_auto_street_mark_1920x1080_948_392.png', (890, 320, 1060, 500))}      # 揭发后锁在正中的红标
GLYPH = .7          # 1260 张：对上人 .95 以上，其他最高 .52；「揭发」.90 以上，其他最高 .40；没对上人 .80 以上，淡入淡出时 .60；
#                     红标 33 张：锁在正中 .95 以上，其他最高 .61


@dataclass(frozen=True)
class Ring:
    color: str                  # PLAIN、RED 或 GOLD
    reach: str | None = None    # 上色时离多远：FAR、NEAR、BESIDE
    angle: float | None = None  # 在镜头正前方左右多少度，右为正；BESIDE 时看不出方向


@lru_cache(maxsize=1)
def _spread():
    turn, radius = np.radians(np.arange(360)), np.arange(INNER, OUTER)
    x = CENTER[0]-BOX[0]+np.outer(radius, np.sin(turn))
    y = CENTER[1]-BOX[1]-np.outer(radius, np.cos(turn))
    return x.astype('float32'), y.astype('float32')


def _painted(area, color, strength):
    """这个颜色的地方。红圈的绿和蓝一样暗，所以橙色的图标、屋顶和晚霞都不算；金圈的红和绿一样亮。"""
    blue, green, red = area[..., 0], area[..., 1], area[..., 2]
    if color == RED:
        rest = np.maximum(green, blue)
        return (red-rest > strength) & (abs(green-blue) < 30) & (rest < DARK)
    return (np.minimum(red, green)-blue > strength) & (np.minimum(red, green) > 100)


def _redness(area):
    return area[..., 2]-np.maximum(area[..., 0], area[..., 1])


def _color(disc):
    """外圈的颜色；没有小地图时为 None。先看细线或金圈是不是比两侧都亮，菜单和过场里碰巧同色的背景就不会算进来。"""
    light = np.median(disc.min(axis=2), axis=1)
    if light[5:8].max()-max(light[2], light[11]) >= GILT and _painted(disc[5:8].mean(axis=0), GOLD, 30).mean() >= SHARE:
        return GOLD
    if light[2:5].max()-max(light[0], light[6]) < LINE:
        return None
    ring, beyond = disc[5:11].mean(axis=0), disc[34:48].mean(axis=0)
    redder = _redness(ring)-_redness(beyond) > 30       # 红墙前面没上色的圈也红，但不比墙红。真的红圈有八成以上比外面红，红墙前一成
    return RED if (_painted(ring, RED, 30) & redder).mean() >= SHARE else PLAIN


def read_ring(frame):
    """小地图外圈现在的样子。没有大世界的小地图（菜单、过场、战斗、观察中）时为 None。"""
    x, y, r, b = BOX
    disc = cv2.remap(frame[y:b, x:r, :3], *_spread(), cv2.INTER_LINEAR).astype(np.int16)   # 行是半径，列是顺时针角度
    color = _color(disc)
    if color in (None, PLAIN):
        return color and Ring(PLAIN)
    paint = _painted(disc[13:], color, 50)
    height = np.where(paint.all(axis=0), len(paint), paint.argmin(axis=0))     # 从圈边往外连着多少个像素
    peak = int(height.argmax())
    left = right = 0
    while left < 60 and height[(peak-left-1) % 360] > 3:
        left += 1
    while right < 60 and height[(peak+right+1) % 360] > 3:
        right += 1
    span = np.arange(peak-left, peak+right+1)
    weight = np.maximum(height[span % 360]-3, 0)
    others = paint[3:].sum()-paint[3:, np.arange(peak-left-15, peak+right+16) % 360].sum()
    if len(span) < 3 or others > NOISE:
        return Ring(color, BESIDE)
    angle = ((span*weight).sum()/weight.sum()+180) % 360-180
    return Ring(color, NEAR if weight.sum() >= BIG else FAR, round(float(angle), 1))


@lru_cache(maxsize=None)
def _glyph(name):
    return cv2.imdecode(np.fromfile(ASSETS/GLYPHS[name][0], np.uint8), cv2.IMREAD_GRAYSCALE)


def _seen(frame, name):
    x, y, r, b = GLYPHS[name][1]
    blue, green, red = cv2.split(frame[y:b, x:r, :3])
    # 徽记和字近白，取最暗的颜色，彩色背景就压下去了；红标看红比别的颜色多多少
    paint = cv2.subtract(red, cv2.max(blue, green)) if name == MARK else cv2.min(cv2.min(blue, green), red)
    return float(cv2.matchTemplate(paint, _glyph(name), cv2.TM_CCOEFF_NORMED).max()) >= GLYPH


def watching(frame):
    """按住观察以后：LOCK 是对上了伪装者，画面变慢、别处变暗；AIM 是还没对上，普通路人一直是这样
    （12-25 实机：准星停在路人身上 2.5 秒也对不上）。没在观察时为 None。"""
    return next((state for state in (LOCK, AIM) if _seen(frame, state)), None)


def can_expose(frame):
    """准星下方出现了「揭发」：按左键就开打。"""
    return _seen(frame, EXPOSE)


def targeted(frame):
    """揭发以后换成战斗形态，被揭发的人头上的红标锁在画面正中。"""
    return _seen(frame, MARK)
