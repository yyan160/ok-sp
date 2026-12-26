"""把每张画面与第一张比较：镜头有没有动，指定的几个位置还是不是原样（#189）。未接入任何任务。

只读画面，不发送输入，也不认识宝箱：位置由调用方给出，结论只有「与第一张相同」「已变样且稳定」和
「不知道」。宁可多答不知道，也不把动过的镜头说成没动、把被挡住的位置说成空了。
"""
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

SAME, GONE, UNKNOWN = 'same', 'gone', 'unknown'
SIZE = 1920, 1080
# 常驻界面和交互提示所在的区域（左、上、右、下）。它们不随镜头移动，不能作地标。
FIXED = ((0, 0, 370, 340), (0, 740, 340, 1080), (1740, 740, 1920, 1080), (1380, 0, 1920, 130),
         (870, 505, 1400, 610))

# 以下都是初值，等更多画面再校准。
PATCH, STEP = 48, 24  # 地标小块的边长和间隔
REACH = 4  # 找地标时上下左右各看几个像素
AWAY = 24  # 地标在这么远以内须独一无二，否则平移后仍可能对上
ALIKE = .9  # 相关系数达到它才算同一小块
CONTRAST = 6.  # 灰度标准差低于它的小块没有内容
MIN_PATCHES, MIN_QUARTERS, MIN_EACH = 24, 3, 3  # 地标太少，或不到三个四分之一画面各有几块，不下结论
MAX_PATCHES = 200  # 够多时均匀取这么多，省时间
STILL_SHARE = .35  # 至少这么多地标留在原位（误差 1 像素）
MOVED_SHARE = .2  # 挪了位置的不能超过留在原位的这个比例
TILE, MIN_TILES, MIN_ABOVE = 30, 6, 3  # 位置内的小格边长；位置内、上方至少要有几个可靠的小格
KEPT, CHANGED = .8, .5  # 小格与第一张的相关系数：不低于前者算原样，低于后者算变了
SETTLED = 10.  # 小格与这段时间里每一次相比，平均差不超过它才算稳定
LOOKS, GAP = 2, .1  # 开始变化之前先看几次，挑出可靠的小格；两次之间至少隔几秒
SETTLE = 1.  # 变样以后要稳定这么多秒，正在消失、打开的途中不算
SAME_SHARE, LEFT_SHARE, GONE_SHARE = .5, .25, .4  # 算原样；算变样时最多剩多少原样、至少多少变了且稳定
ABOVE, ABOVE_SHARE = 60, .7  # 位置正上方这么高的一条须大多不变，否则可能有人站在前面


@dataclass(frozen=True)
class Seen:
    still: bool = False  # 为假只表示不能确认
    spots: tuple = ()  # 与给出的位置一一对应


def _touch(x, y, size, box, margin=0):
    return (x < box[0] + box[2] + margin and x + size > box[0] - margin
            and y < box[1] + box[3] + margin and y + size > box[1] - margin)


def _free(x, y, size, boxes, margin=0):
    """小块在画面内，不碰固定界面和这些位置。"""
    return (0 <= x <= SIZE[0] - size and 0 <= y <= SIZE[1] - size
            and not any(x < r and x + size > a and y < b and y + size > c for a, c, r, b in FIXED)
            and not any(_touch(x, y, size, box, margin) for box in boxes))


def _match(gray, part, x, y, reach):
    """part 在 (x, y) 附近最像的地方：(相关系数, 偏离几像素)。画面这里没有内容时为 0。"""
    size = len(part)
    if gray[y:y + size, x:x + size].std() < CONTRAST:
        return 0., 0
    left, top = max(0, x - reach), max(0, y - reach)
    found = cv2.matchTemplate(gray[top:y + size + reach, left:x + size + reach], part, cv2.TM_CCOEFF_NORMED)
    _, score, _, (column, row) = cv2.minMaxLoc(found)
    return score, max(abs(left + column - x), abs(top + row - y))


def _landmark(gray, x, y):
    """有内容，而且附近没有另一处与它相像。重复的花纹、栏杆和长直边都不算。"""
    part = gray[y:y + PATCH, x:x + PATCH]
    if part.std() < 2 * CONTRAST:
        return False
    left, top = max(0, x - AWAY), max(0, y - AWAY)
    found = cv2.matchTemplate(gray[top:y + PATCH + AWAY, left:x + PATCH + AWAY], part, cv2.TM_CCOEFF_NORMED)
    row, column = y - top, x - left
    found[max(0, row - 1):row + 2, max(0, column - 1):column + 2] = 0
    return found.max() < ALIKE


class Watch:
    """以第一张画面为基准。boxes 是要看的位置 (x, y, 宽, 高)，画面为 1920×1080 的 BGR。

    GONE 只表示这里与第一张不同、已经稳定，且正上方没有变。它不能证明原来的东西去了哪里：
    换成另一样静止的东西，或被一样不动、又没有高出这个位置的东西挡住，看起来也是这样。
    """

    def __init__(self, first, boxes):
        self.gray = self._read(first)
        self.boxes = tuple(tuple(int(n) for n in box) for box in boxes)
        marks = [(x, y) for y in range(0, SIZE[1], STEP) for x in range(0, SIZE[0], STEP)
                 if _free(x, y, PATCH, self.boxes, ABOVE) and _landmark(self.gray, x, y)]
        self.marks = marks[::-(-len(marks) // MAX_PATCHES) or 1]
        self.tiles = [(self._tiles(i, box), self._tiles(i, (box[0], box[1] - ABOVE, box[2], ABOVE)))
                      for i, box in enumerate(self.boxes)]
        self.looks, self.past, self.settled = 0, [], False  # past：最近 SETTLE 秒里的画面
        self.last, self.when = self.gray, None

    @staticmethod
    def _read(frame):
        if getattr(frame, 'shape', None) != (SIZE[1], SIZE[0], 3):
            raise ValueError('需要 1920×1080 的彩色画面')
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    def _tiles(self, index, box):
        others = self.boxes[:index] + self.boxes[index + 1:]
        return [(x, y) for y in range(box[1], box[1] + box[3] - TILE + 1, TILE)
                for x in range(box[0], box[0] + box[2] - TILE + 1, TILE)
                if _free(x, y, TILE, others) and self._part(self.gray, x, y).std() >= CONTRAST]

    @staticmethod
    def _part(gray, x, y, size=TILE):
        return gray[y:y + size, x:x + size]

    @staticmethod
    def _spread(marks):
        quarters = Counter((2 * x + PATCH > SIZE[0], 2 * y + PATCH > SIZE[1]) for x, y in marks)
        return len(marks) >= MIN_PATCHES and sum(n >= MIN_EACH for n in quarters.values()) >= MIN_QUARTERS

    @property
    def ready(self):
        """第一张的地标够不够作基准。"""
        return self._spread(self.marks)

    def look(self, frame, now):
        """now 是取到画面的时间（秒）。与上一次一模一样的画面、隔得太近的画面都不下结论。"""
        gray, unknown = self._read(frame), Seen(False, (UNKNOWN,) * len(self.boxes))
        frozen = np.array_equal(gray, self.last)
        self.last = gray
        if frozen or (self.when is not None and now - self.when < GAP):
            return unknown
        self.when = now
        if not self._still(gray):
            self.past.clear()
            return unknown
        while len(self.past) > 1 and now - self.past[1][0] >= SETTLE:
            self.past.pop(0)
        self.settled = bool(self.past) and now - self.past[0][0] >= SETTLE
        spots = tuple(self._spot(gray, *tiles) for tiles in self.tiles)
        self.looks += 1
        self.past.append((now, gray))
        return Seen(True, spots)

    def _still(self, gray):
        placed, moved = [], 0
        for x, y in self.marks:
            score, away = _match(gray, self._part(self.gray, x, y, PATCH), x, y, REACH)
            if score >= ALIKE:
                placed += [(x, y)] if away <= 1 else []
                moved += away > 1
        return (self._spread(placed) and len(placed) >= STILL_SHARE * len(self.marks)
                and moved <= MOVED_SHARE * len(placed))

    def _calm(self, gray, x, y):
        return self.settled and all(cv2.absdiff(self._part(gray, x, y), self._part(old, x, y)).mean() <= SETTLED
                                    for _, old in self.past)

    def _spot(self, gray, inside, above):
        def scores(tiles):
            return [_match(gray, self._part(self.gray, x, y), x, y, 1)[0] for x, y in tiles]
        now, over = scores(inside), scores(above)
        if self.looks < LOOKS:  # 一开始就在变的小格（角色、特效、路人）不可靠，去掉
            inside[:] = [tile for tile, score in zip(inside, now) if score >= KEPT]
            above[:] = [tile for tile, score in zip(above, over) if score >= KEPT]
            return SAME if len(inside) >= MIN_TILES else UNKNOWN
        if len(inside) < MIN_TILES:
            return UNKNOWN
        kept = sum(score >= KEPT for score in now) / len(now)
        if kept >= SAME_SHARE:
            return SAME
        changed = sum(score < CHANGED and self._calm(gray, *tile) for score, tile in zip(now, inside)) / len(now)
        clear = len(above) >= MIN_ABOVE and sum(score >= KEPT for score in over) >= ABOVE_SHARE * len(over)
        return GONE if kept <= LEFT_SHARE and changed >= GONE_SHARE and clear else UNKNOWN
