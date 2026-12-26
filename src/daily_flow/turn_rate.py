"""视角真的转了多少度：拿转之前、转之后的两张画面来比。量出来的比例全程序共用。

同样的鼠标移动量，游戏转多少度并不固定：跟镜头灵敏度成正比；玩家手动过鼠标以后，程序单独发的一次横移又会被放大约 4.2 倍，
停手也不恢复（12-25 实机：灵敏度 5 时每单位 .0062 度，手动过以后 .0261 度）。所以先用 calm 让它恢复，再当场量。"""
from math import cos, radians, sin
import time
from types import SimpleNamespace

import cv2
import numpy as np

START = .0062                   # 还没量过时先当作每个鼠标单位转这么多度
LOWEST, HIGHEST = .0008, .08    # 灵敏度 1～10、放大和没放大都在这个范围里
FASTEST = .0135                 # 灵敏度开到最大，没被放大时也不会超过这个
FURTHEST = 35.                  # 两张画面差这么多度以内才比得出来
SETTLE = .35                    # 转视角有时要这么多秒才转完
CALM = (.05,)*8                 # 恢复时来回动几下，每下以后隔多少秒；隔 .02～.06 秒才有用
PROBE = 600                     # 量的时候先转多少单位；转得太少看不准就加到五倍
FOCAL = 960                     # 1920×1080 画面的焦距
BOOM, SHOULDER = 2.3, .73       # 镜头在角色身后、右侧多少米；背后有墙时会被顶近
TOP, BOTTOM, LEFT, RIGHT = 60, 480, 380, 1800       # 只比这一块：没有左边的字、角色和近处的地面


class TurnRate:
    """现在每个鼠标单位转多少度。known 表示这次运行里量过；settled 是以前先恢复、再量定的几种比例。"""
    def __init__(self):
        self.value, self.known, self.settled = START, False, []

    @property
    def usual(self):
        """现在的比例就是以前量定过的某一种。"""
        return any(abs(self.value/v-1) < .15 for v in self.settled)

    def units(self, degrees):
        """要转 degrees 度该发多少单位，右正左负。"""
        return round(degrees/self.value)

    def learn(self, units, degrees):
        """发出 units 个单位、画面转了 degrees 度。比例合理就记下，返回记下了没有。"""
        value = degrees/units
        if not LOWEST <= value <= HIGHEST:
            return False
        self.value, self.known = value, True
        return True


TURN = TurnRate()


def _points(picture):
    grey = cv2.cvtColor(picture[TOP:BOTTOM, LEFT:RIGHT, :3], cv2.COLOR_BGR2GRAY)
    grey = cv2.resize(grey, None, fx=.5, fy=.5, interpolation=cv2.INTER_AREA)
    keys, marks = cv2.SIFT_create(1500, contrastThreshold=.02).detectAndCompute(grey, None)
    return np.float64([k.pt for k in keys]).reshape(-1, 2)*2+(LEFT, TOP), marks


def _fit(rays, seen, angles, pitch, booms, loose):
    """镜头离角色 booms 里每一种距离、angles 里每一个转角下，有多少对点符合「镜头绕着角色转」。

    一个点从前一张看是 rays，从后一张看是 seen。镜头自己也挪了位置，所以后一张里它只能落在一条线上，
    落在线上哪里由远近决定，偏离这条线多少像素则与远近无关。偏得越少得分越高，超过 loose 像素不得分。"""
    tilt = np.float32([[1, 0, 0], [0, cos(radians(pitch)), -sin(radians(pitch))], [0, sin(radians(pitch)), cos(radians(pitch))]])
    (x, y, z), (a, b, c) = (rays@tilt.T).T, (seen@tilt.T).T
    turn = np.radians(np.float32(angles))[:, None]
    s, k, sh, kh = np.sin(turn), np.cos(turn), np.sin(turn/2), np.cos(turn/2)
    p, q, scores = (c*k-a*s)*y, (a*k+c*s)*y, []
    for boom in np.float32(booms):
        right, ahead = SHOULDER*sh+boom*kh, SHOULDER*kh-boom*sh      # 转过去时镜头往哪个方向挪；只看方向，不看多远
        level = ahead*x-right*z
        off = p*right-q*ahead+b*level
        scores.append(np.maximum(0, 1-off*off*(FOCAL/loose)**2/((SHOULDER**2+boom**2)*y*y+level*level)).sum(axis=1))
    return np.array(scores)


def turned(before, after):
    """从 before 到 after 视角横着转了多少度，右正左负；对不上、转得太多都返回 None。两张都是 1920×1080。

    镜头绕着角色转，近处的东西看起来只转了一小半，所以不能直接拿画面里挪了多少当转角。
    背后有墙时镜头会被顶到离角色只有几十厘米，所以镜头离多远也一起认。"""
    (p, a), (q, b) = _points(before), _points(after)
    if min(len(p), len(q)) < 12:
        return None
    pairs = [m for m, n in cv2.BFMatcher().knnMatch(a, b, k=2) if m.distance < .7*n.distance]
    p, q = p[[m.queryIdx for m in pairs]], q[[m.trainIdx for m in pairs]]
    if len(p) < 12:
        return None
    rays, seen = (np.c_[(v-(960, 540))/FOCAL, np.ones(len(v))] for v in (p, q))
    seen /= np.linalg.norm(seen, axis=1)[:, None]
    rays, seen = np.float32(rays), np.float32(seen)
    angle = pitch = score = 0.
    boom = BOOM
    # 先粗后细：转角、镜头往上看多少度、镜头距离乘几倍、放宽到几个像素、最多用几个点
    for angles, pitches, booms, loose, most in (
            (np.arange(-FURTHEST-1, FURTHEST+1.1, .25), np.arange(-32, 33, 4.), (1, .48, .22), 6, 250),
            (np.arange(-1.5, 1.51, .1), np.arange(-4, 4.1, 1.), (.7, 1, 1.4), 3, 500),
            (np.arange(-.6, .61, .05), np.arange(-1, 1.1, .25), (.85, 1, 1.18), 1.5, 2000)):
        some = slice(None, None, len(p)//most+1)
        booms = np.multiply(booms, boom)
        tries = np.array([_fit(rays[some], seen[some], angles+angle, tilt, booms, loose) for tilt in pitches+pitch])
        i, j, k = np.unravel_index(tries.argmax(), tries.shape)
        pitch, boom, angle, score = float(pitches[i]+pitch), float(booms[j]), float(angles[k]+angle), float(tries.max())
    return angle if score >= max(12, .35*len(p)) and abs(angle) <= FURTHEST else None


def calm(native, guard, wait=time.sleep):
    """来回动几下，每下很小，让游戏不再放大程序发的横移。约 .4 秒，视角回到原处。"""
    for i, gap in enumerate(CALM):
        native.view_turn(2 if i % 2 else -2, guard)
        wait(gap)


def measure(native, picture, guard, wait=time.sleep, *, steady=True):
    """站着不动时先让游戏恢复，再原地转一小下、转回来，量出比例记进 TURN。量不出来返回 False，比例不变。

    30 帧时常常恢复不了，好好的也可能被弄成放大。所以还在放大就再来，最多三次；最后仍在放大，也已经按放大后的
    比例量好，照样转得准。现在记着的是量定过的比例时，先不恢复、只量一下，还是某一种量定过的就接着用。
    picture() 取一张刚截到的 1920×1080 画面。页面被挡住时返回 None，立即停止测量。
    steady 为 False 时不恢复，只量刚才那一下是按什么比例转的。一次约 1.4 秒。"""
    for i in range(0 if TURN.usual or not steady else 1, 4 if steady else 1):       # 0 是先只量一下
        if i:
            calm(native, guard, wait)
        if not _probe(native, picture, guard, wait):
            return False
        if TURN.usual or i and TURN.value < FASTEST:
            break
    if steady and not TURN.usual:
        TURN.settled.append(TURN.value)
    return True


def ready(native, picture, guard, wait=time.sleep):
    """要开始转视角前站着核对一次：按记着的比例转 3 度再转回来，对得上就接着用；变成了量定过的另一种，就改用那一种，
    不去恢复；都不是，或者还没量过，就 measure。

    参数同 measure。页面被挡住就不再量。量不出来返回 False。不管结果怎样，视角都转回原处。"""
    before, sent = picture(), 0
    if before is None:
        return False

    def turn(units, guard):
        nonlocal sent
        native.view_turn(units, guard)
        sent += units

    if TURN.known:
        units = TURN.units(3)
        turn(units, guard)
        wait(SETTLE)
        after = picture()
        turn(-units, guard)
        wait(SETTLE)
        if after is None:
            return False
        angle = turned(before, after)
        if angle is not None and (abs(angle-3) < 1 or TURN.learn(units, angle) and TURN.usual):
            return True
    good = measure(SimpleNamespace(view_turn=turn), picture, guard, wait)
    if sent:        # 量到一半页面被挡住，刚才那一下还没转回来
        native.view_turn(-sent, guard)
        wait(SETTLE)
    return good


def _probe(native, picture, guard, wait):
    """转过去再转回来，两次要对得上；试几次都不行返回 False。"""
    units, last = PROBE, picture()
    if last is None:
        return False
    for _ in range(4):
        angles = []
        for step in (units, -units):
            native.view_turn(step, guard)
            wait(SETTLE)
            now = picture()
            if now is None:
                return False
            angles.append(turned(last, now))
            last = now
        if None in angles:
            continue
        there, back = angles
        angle = (there-back)/2
        if abs(there+back) > max(.2, .15*abs(angle)):       # 去和回差得多：画面自己在动
            continue
        if angle >= (1.5 if units == PROBE else .7):
            return TURN.learn(units, angle)
        units = PROBE*5
    return False
