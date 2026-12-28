"""旅馆左下角支援轮盘。只在房间战斗中读，按键由公共战斗派发。"""
import numpy as np

AUTO = '自动放支援技'
ORDER = '支援技顺序'
ORDERS = ('轮流', '2 号优先', '3 号优先', '4 号优先')


def read(frame):
    """返回（层数，蓝色占比）。看不清和轮盘消失都返回 None，不能当成消耗了一层。"""
    import cv2
    # 归一到 1080p 后圆心约 (209, 894)。先看三个头像下方的黑底亮字键帽。
    cx, cy = 209, 894
    for dx, dy in ((-102, 43), (2, 117), (75, 15)):
        x, y = cx+dx, cy+dy
        key = frame[y-9:y+9, x-9:x+9, :3]
        if (key.max(2) < 70).sum() < 90 or (key.min(2) > 110).sum() < 10:
            return None

    # 摆正倾斜约 10 度的数字和水面。只量数字两侧，避开白字和描边。
    area = frame[cy-40:cy+40, cx-40:cx+40, :3]
    disc = cv2.warpAffine(area, cv2.getRotationMatrix2D((40, 40), -10, 1), (80, 80))
    sides = np.hstack((disc[14:66, 12:24], disc[14:66, 56:68])).astype(np.int16)
    blue, green, red = sides.transpose(2, 0, 1)
    water = (blue-red > 42) & (green-red > 22)
    fill = float(water.mean())

    # 每一竖约 6 像素宽，双竖中心相距约 14 像素。留出轮盘晃动的余量。
    white = disc[25:55, 22:58].min(2) > 145
    columns = np.flatnonzero(white.mean(0) > .8) - 18
    if not len(columns):
        # 不足一层时圆盘缩小、颜色变淡。须仍看到底部淡蓝色，黑屏或遮挡不能确认消耗。
        b, g, r = disc[55:67, 25:55].mean((0, 1))
        if white.mean() < .03 and fill < .3 and min(b, g)-r > 12:
            return 0, fill
        return None
    if (water | (sides.max(2) < 85)).mean() < .75:
        return None
    if fill < .3 or min(water[-12:, :12].mean(), water[-12:, 12:].mean()) < .55:
        return None
    bars = np.split(columns, np.flatnonzero(np.diff(columns) > 1)+1)
    if abs(columns[0]+columns[-1]) > 10 or not all(4 <= len(bar) <= 9 for bar in bars):
        return None
    if len(bars) == 1 or (len(bars) == 2 and 11 <= bars[1].mean()-bars[0].mean() <= 16 and fill > .65):
        return len(bars), fill


class Support:
    """同一房间重新接管时保留顺序和失败次数。只有看到消耗才轮到下一位，换了房间接着上一间轮。"""

    def __init__(self, config, before=None):
        order = config.get(ORDER, ORDERS[0])
        self.enabled = config.get(AUTO, True) is True and order in ORDERS
        self.keys = order[0] if order in ORDERS[1:] else before.keys if before else '234'
        self.count = self.misses = 0
        self.pending = None
        self.last = -1.

    def observe(self, task, now, reading):
        if self.pending is not None:
            level, fill = self.pending
            if now - self.last > 1.2:
                self.pending = None
                self.misses += 1
                if self.misses == 2:
                    self.enabled = False
                    task.log_info('连续两次没看到轮盘能量下降，这间房不再放支援技。')
            elif reading and (reading[0] < level or reading[1] < fill - .25):
                self.pending = None
                self.misses = 0
                self.keys = self.keys[1:] + self.keys[0]
        if self.enabled and not self.pending and reading and reading[0] and now - self.last >= 1.:
            return self.keys[0]

    def sent(self, task, now, reading):
        self.last, self.pending = now, reading
        self.count += 1
        task.info_set('支援技次数', self.count)
