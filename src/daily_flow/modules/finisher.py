"""敌人被打崩后身上的红圈 F（追击提示）。提示跟着敌人移动，位置不固定。

先在半尺寸画面里粗找 F 键帽，核对四周的红底和白环，再回到原尺寸精确比对键帽。半尺寸只差半个像素，分数就会掉很多，
不能单独作准。白环是倒计时，会逐渐缺口，因此只要求看得到一部分；键帽不透明，模板只取键帽，不含会变的背景。"""
from functools import lru_cache
from pathlib import Path

import numpy as np

TOP, BOTTOM = 80, 940   # 不看底部血条和技能栏（1080p 坐标）
ROUGH, TRIES = .55, 6   # 半尺寸只用来挑候选
KEY, RED, RING = .85, .80, .30
_KEYCAP = Path(__file__).resolve().parents[3]/'assets/templates/sp_auto_ride_nav_key_1920x1080_927_546.png'
_Y, _X = np.mgrid[-20:21, -20:21]
_R = np.hypot(_X, _Y)
_INNER = (_R > 9) & (_R < 14)
_ANGLES = np.arange(0, 360, 6)*np.pi/180
_STEPS = np.arange(12, 19.1, .5)
_RY = np.rint(20+np.outer(np.sin(_ANGLES), _STEPS)).astype(int)
_RX = np.rint(20+np.outer(np.cos(_ANGLES), _STEPS)).astype(int)


@lru_cache(maxsize=1)
def _keycaps():
    """半尺寸一张，原尺寸三张（25、26、27 像素）。"""
    import cv2
    image = cv2.imdecode(np.fromfile(_KEYCAP, np.uint8), cv2.IMREAD_GRAYSCALE) if _KEYCAP.is_file() else None
    if image is None:
        raise RuntimeError('缺少按键模板 ride_nav_key')
    small, *full = (cv2.resize(image[4:32, 4:32], (n, n), interpolation=cv2.INTER_AREA) for n in (13, 25, 26, 27))
    return small, full


def surround(half, x, y):
    """键帽四周红底占比、白环可见比例。half 为半尺寸画面，(x, y) 为键帽中心。"""
    if not (20 <= x < half.shape[1]-20 and 20 <= y < half.shape[0]-20):
        return 0., 0.
    patch = half[y-20:y+21, x-20:x+21, :3].astype(np.int16)
    red = float(np.mean((patch[..., 2]-np.maximum(patch[..., 0], patch[..., 1]))[_INNER] > 25))
    rays = patch.min(axis=2)[_RY, _RX]
    return red, float(np.mean(rays.max(axis=1)-np.median(rays, axis=1) > 40))


def keycap_score(area, x, y):
    """原尺寸画面中 (x, y) 附近几像素内键帽的最高相似度。"""
    import cv2
    patch = cv2.cvtColor(area[max(0, y-20):y+20, max(0, x-20):x+20, :3], cv2.COLOR_BGR2GRAY)
    return max(float(cv2.matchTemplate(patch, key, cv2.TM_CCOEFF_NORMED).max()) for key in _keycaps()[1])


def candidates(frame):
    """半尺寸里像键帽的几处，从最像的开始：(x, y, 红底, 白环)，坐标为 1920×1080 画面。"""
    import cv2
    key, area = _keycaps()[0], frame[TOP:BOTTOM, :, :3]
    half = cv2.resize(area, (960, (BOTTOM-TOP)//2), interpolation=cv2.INTER_AREA)
    score = cv2.matchTemplate(cv2.cvtColor(half, cv2.COLOR_BGR2GRAY), key, cv2.TM_CCOEFF_NORMED)
    for _ in range(TRIES):
        _, top, _, (x, y) = cv2.minMaxLoc(score)
        if top < ROUGH:
            return
        yield (2*(x+6)+1, TOP+2*(y+6)+1, *surround(half, x+6, y+6))
        score[max(0, y-5):y+6, max(0, x-5):x+6] = -1


def find(frame):
    """返回提示在 1920×1080 画面中的中心，没有或拿不准时返回 None。"""
    for x, y, red, ring in candidates(frame):
        if red >= RED and ring >= RING and keycap_score(frame, x, y) >= KEY:
            return x, y
    return None
