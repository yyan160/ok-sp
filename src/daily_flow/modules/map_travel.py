"""地图快速传送：玩家在地图上点开一个地点后，替他点「快速移动」，或点「前往」并确认。

输入为归一化后的 1920×1080 帧。先看右侧详情栏的金色竖边，再按字形比对按钮，全程不读字，每帧约 1 毫秒。
按钮有金底黑字、黑底白字两种，字形相同、明暗相反，所以相似度取绝对值。模板沿用历练导航的三张小图。
坐标和分数取自 4K 实录（未入库）。"""
from functools import lru_cache
from pathlib import Path

import numpy as np

TRAVEL, GOTO, CONFIRM = '快速移动', '前往', '确认'
EDGE_X = range(1318, 1327)
EDGE_ROWS = slice(100, 900)
EDGE_MIN = 25.      # 实录 860 帧：详情栏打开时 65–72，其他画面最高 20；淡入到三分之一就算
TITLE = (1360, 30, 1800, 240)
_TEMPLATES = Path(__file__).resolve().parents[3] / 'assets/templates'
# 名称：(模板, 查找范围)
MARKS = {TRAVEL: ('sp_auto_training_travel_1920x1080_1574_967.png', (1540, 955, 1702, 1022)),
         GOTO: ('sp_auto_training_nearby_1920x1080_1463_970.png', (1440, 955, 1540, 1022)),
         '提示': ('sp_auto_training_indirect_1920x1080_879_510.png', (860, 495, 1240, 565))}
MARK_MIN = .7       # 实录：该点的按钮和提示最低 .83，其他画面最高 .55
CONFIRM_POINT = (1130, 640)
RETRY = .15         # 点了没反应，隔多久再点：刚淡入时字已经认得出，但游戏还不收点击
TRIES = 10
FADE = 1.           # 取消确认框后，详情栏淡入完要多久
GONE = 1.           # 详情栏和确认框都不见多久，才算这次结束


def panel_open(frame):
    """地图右侧的地点详情栏开着：左边缘是一条贯穿上下的金色细线。"""
    rows = frame[EDGE_ROWS, EDGE_X.start:EDGE_X.stop + 5, :3].astype(np.int16)
    light = rows.sum(axis=2) // 3
    gold = rows[..., 2] - rows[..., 0]
    n = len(EDGE_X)
    return float(np.median(np.minimum(light[:, :n] - light[:, 5:5+n], gold[:, :n]), axis=0).max()) >= EDGE_MIN


def title_mark(frame):
    x0, y0, x1, y1 = TITLE
    return frame[y0:y1, x0:x1, :3].max(axis=2) > 130


def same_title(a, b):
    """同一个地点。两个地点可能只差地名里一两个字，所以数不同的点，不看平均。"""
    return a is not None and b is not None and int((a != b).sum()) < 60


@lru_cache(maxsize=None)
def _mark(name):
    import cv2
    image = cv2.imdecode(np.fromfile(_TEMPLATES / MARKS[name][0], np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError(f'缺少画面模板 {MARKS[name][0]}')
    return image


def find_mark(frame, name):
    """(相似度, 中心点)。明暗相反的同一字形也算。"""
    import cv2
    x0, y0, x1, y1 = MARKS[name][1]
    ref = _mark(name)
    gray = cv2.cvtColor(frame[y0:y1, x0:x1, :3], cv2.COLOR_BGR2GRAY)
    scores = np.abs(cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED))
    y, x = np.unravel_index(int(scores.argmax()), scores.shape)
    return float(scores[y, x]), (int(x0 + x + ref.shape[1] // 2), int(y0 + y + ref.shape[0] // 2))


def panel_button(frame):
    """详情栏里要点的按钮：('快速移动'|'前往', 中心点)；没有就是 None。"""
    for name in (TRAVEL, GOTO):
        score, point = find_mark(frame, name)
        if score >= MARK_MIN:
            return name, point
    return None


def confirm_button(frame):
    """「是否快速移动到距离最近的思维图钉处并追踪目标？」的「确认」。别的提示框一律不碰。"""
    return (CONFIRM, CONFIRM_POINT) if find_mark(frame, '提示')[0] >= MARK_MIN else None


class Travel:
    """记住这个地点点过没有。同一个地点只办一次：玩家取消后栏还开着，不会又替他点。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.title = None       # 正在处理的地点
        self.done = False
        self.tries = 0
        self.clicked_at = None
        self.gone_since = None
        self.dialog = False     # 上一眼是不是确认框
        self.fade_until = 0.

    def look(self, frame, now):
        """这一帧该点什么：(名称, 中心点) 或 None。"""
        confirm = confirm_button(frame)
        if confirm:
            self.gone_since = None
            if not self.dialog:  # 刚弹出来，重新计次
                self.dialog, self.done, self.tries, self.clicked_at = True, False, 0, None
            return confirm if self._due(now) else None
        if panel_open(frame):
            self.gone_since = None
            title = title_mark(frame)
            if self.dialog:     # 从确认框退回来：玩家取消了，这个地点不再点
                self.reset()
                self.done, self.fade_until = True, now + FADE
            if now < self.fade_until:   # 栏还在淡入，标题每帧都在变
                self.title = title
            elif not same_title(self.title, title):
                self.reset()
                self.title = title
            return panel_button(frame) if self._due(now) else None
        if self.gone_since is None:
            self.gone_since = now
        elif now - self.gone_since >= GONE:
            self.reset()
        return None

    def still(self, frame, name):
        """按下前用新画面再核对：还是同一个地点、同一个按钮（或同一个确认框）才能点。"""
        confirm = confirm_button(frame)
        if name == CONFIRM:
            return confirm is not None
        if confirm or not panel_open(frame) or not same_title(self.title, title_mark(frame)):
            return False
        button = panel_button(frame)
        return button is not None and button[0] == name

    def _due(self, now):
        return not self.done and self.tries < TRIES and (self.clicked_at is None or now - self.clicked_at >= RETRY)

    def clicked(self, now):
        self.tries += 1
        self.clicked_at = now
