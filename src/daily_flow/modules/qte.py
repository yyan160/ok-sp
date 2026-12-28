"""剧情和战斗里的 QTE：圆盘中间一个 F，位置不固定。只认 F，实录 7 次都是它。

两种玩法：蓄力型要按住约 1.3 秒，圆盘变暗，满了自己消失；连打型每按一下圆盘闪黄，要一直按。
按下后看有没有闪黄就能分出来，不必事先知道是哪种。"""
from functools import lru_cache
from pathlib import Path
import numpy as np

from src.daily_flow.reconnect import monotonic, release_on_reconnect

KEY = .78   # 键帽相似度：实录 0.80 以上；大世界的「F 拾取」也有 0.9，所以还要看圆盘
EDGE = 12.  # 圆盘边缘在各方向上一致的亮度变化：QTE 最低 22，其余 755 张最高 5（同一批画面也用来定标准）
YELLOW = 40.
HOLD = 2.2  # 按住最多这么久；没消失就改成连打
GONE = .4   # 连续这么久看不到才算结束，火光会短暂盖住
LIMIT = 12.
GIVE_UP = 'QTE 一直没结束，请自己按一下'
_KEYCAP = Path(__file__).resolve().parents[3]/'assets/templates/sp_auto_ride_nav_key_1920x1080_927_546.png'
_ANGLES = np.linspace(0, 2*np.pi, 96, endpoint=False)
_RADII = np.arange(58, 90)
_COS, _SIN = np.outer(_RADII, np.cos(_ANGLES)), np.outer(_RADII, np.sin(_ANGLES))


@lru_cache(maxsize=1)
def _keycaps():
    import cv2
    image = cv2.imdecode(np.fromfile(_KEYCAP, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError('缺少按键模板 ride_nav_key')
    image = image[4:32, 4:32]
    return (cv2.resize(image, (14, 14), interpolation=cv2.INTER_AREA),
            [cv2.resize(image, None, fx=s, fy=s) for s in (.94, 1., 1.06)])


def _polar(image, x, y):
    import cv2
    return cv2.remap(image, (x+_COS).astype(np.float32), (y+_SIN).astype(np.float32), cv2.INTER_LINEAR,
                     borderMode=cv2.BORDER_REPLICATE).astype(np.float32)


def find(frame):
    """返回 QTE 圆盘在 1920×1080 画面中的中心，没有时返回 None。先在半尺寸画面里找 F，再核对周围是不是圆盘。"""
    import cv2
    small, caps = _keycaps()
    gray = cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY)
    score = cv2.matchTemplate(cv2.resize(gray, (960, 540), interpolation=cv2.INTER_AREA), small, cv2.TM_CCOEFF_NORMED)
    for _ in range(4):
        _, top, _, (x, y) = cv2.minMaxLoc(score)
        if top < .55:
            return None
        score[max(0, y-8):y+9, max(0, x-8):x+9] = -1
        x0, y0 = max(0, 2*x-6), max(0, 2*y-6)
        window = gray[y0:y0+42, x0:x0+42]
        if min(window.shape) < 32:
            continue
        best, cx, cy = 0., 0., 0.
        for cap in caps:
            _, value, _, (a, b) = cv2.minMaxLoc(cv2.matchTemplate(window, cap, cv2.TM_CCOEFF_NORMED))
            if value > best:
                best, cx, cy = value, x0+a+cap.shape[1]/2, y0+b+cap.shape[0]/2
        if best < KEY:
            continue
        rings = _polar(gray, cx, cy)
        if np.abs(np.median(rings[4:]-rings[:-4], axis=1))[2:24].max() >= EDGE:
            return round(cx), round(cy)
    return None


def yellow(frame, center):
    """圆盘边缘是不是黄的。火光偏橙（红远多于绿），不算。"""
    b, g, r = np.median(_polar(frame[:, :, :3], *center)[2:10].reshape(-1, 3), axis=0)
    return 2*g-b-r >= YELLOW


_left = None  # 放弃后留给玩家的圆盘：最后一次看到它的时刻。战斗和剧情两个开关共用


def unfinished(frame):
    """上次没按完的圆盘还在不在。确认消失满 GONE 秒之前都算在，期间不再接手。"""
    global _left
    if _left is None:
        return False
    now = monotonic()
    if find(frame):
        _left = now
    elif now-_left > GONE:
        _left = None
    return _left is not None


def play(task, native, read, guard, center):
    """接着按到圆盘消失。read() 给出下一帧。返回说明；玩家自己在按键时返回 None。"""
    global _left
    began = seen = monotonic()
    taps, mash = 0, False
    task.info_set('状态', '看到 QTE，按 F')

    def look():
        nonlocal seen, center, mash
        frame = read()
        spot = find(frame)
        if spot:
            seen, center = monotonic(), spot
            mash = mash or yellow(frame, spot)
        return monotonic()-seen > GONE

    with release_on_reconnect():
        try:
            native.activity_keys(('f',), HOLD, guard, lambda: look() or mash)
            while monotonic()-seen <= GONE:
                if monotonic()-began > LIMIT:
                    _left = monotonic()
                    return GIVE_UP
                taps += 1
                native.activity_keys(('f',), .06, guard)
                look()
            return f'QTE 结束，连按 {taps} 次' if mash else 'QTE 结束'
        except RuntimeError as error:
            if '手动按键' not in str(error):
                raise
    return None
