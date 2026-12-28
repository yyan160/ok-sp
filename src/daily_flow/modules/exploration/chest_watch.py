"""把每张画面与第一张比较：镜头有没有动，指定的几个位置是不是还和原来一样（#189）。未接入任何任务。

只读画面，不发送输入，也不认识宝箱：位置由调用方给出。两个答案都只有「是」和「不能确认」。
宁可多答不能确认，也不把动过的镜头说成没动、把变了的位置说成没变。
"""
from collections import Counter
from dataclasses import dataclass
from itertools import islice

import cv2
import numpy as np

SIZE = 1920, 1080
# 常驻界面和交互提示所在的区域（左、上、右、下）。它们不随镜头移动，不能作地标。
FIXED = ((0, 0, 370, 340), (0, 740, 340, 1080), (1740, 740, 1920, 1080), (1380, 0, 1920, 130),
         (870, 505, 1400, 610))

# 以下都是初值，等更多画面再校准。
PATCH, STEP = 48, 24  # 地标小块的边长和间隔
REACH = 4  # 找地标时上下左右各看几个像素
AWAY = 24  # 地标在这么远以内须独一无二，否则平移后仍可能对上
WIDE = 240  # 选中的地标再往这么远处找，仍须独一无二
ALIKE = .9  # 相关系数达到它才算同一小块
CONTRAST = 6.  # 灰度标准差低于它的小块没有内容
MIN_PATCHES, MIN_QUARTERS, MIN_EACH = 24, 3, 3  # 地标太少，或不到三个四分之一画面各有几块，不下结论
MAX_PATCHES, MAX_TRIED = 80, 160  # 够多时均匀取这么多；最多试这么多块，省时间
STILL_SHARE = .35  # 总数和三个四分之一画面里，都至少有这么多地标留在原位（误差 1 像素）
MOVED_SHARE = .2  # 挪了位置的不能超过留在原位的这个比例
# 位置底边附近和下方、左右这么远以内的地面：至少几块地标，多少须留在原位；最多看几块；自己周围几像素内相像不要紧
NEAR, MIN_NEAR, NEAR_SHARE, MAX_NEAR, LOOSE = 300, 8, .5, 40, 5
TILE, MIN_TILES = 30, 6  # 位置内的小格边长；至少几个可靠的小格
KEPT, SAME_SHARE = .8, .8  # 小格的相关系数达到前者算原样；可靠的小格至少有后者那么多原样
LOOKS, LOST_SHARE = 2, 1 / 3  # 开始变化之前先看几次，挑出可靠的小格；去掉的超过后者就不用这个位置


@dataclass(frozen=True)
class Seen:
    still: bool = False  # 镜头与第一张相比没有动
    same: tuple = ()  # 与给出的位置一一对应：还和第一张一样
    ground: tuple = ()  # 同上：它脚下那一带的地标还在原处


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


def _alone(gray, x, y, contrast=2 * CONTRAST, loose=1, reach=AWAY):
    """有内容，而且 reach 以内（loose 像素以外）没有另一处与它相像。重复的花纹、栏杆和长直边都不算。

    平移一整个周期时，重复的花纹会全部对上。在原图上逐处比较，不先缩小：缩小会漏掉细密花纹的副本。
    """
    part = gray[y:y + PATCH, x:x + PATCH]
    if part.std() < contrast:
        return False
    left, top = max(0, x - reach), max(0, y - reach)
    found = cv2.matchTemplate(gray[top:y + PATCH + reach, left:x + PATCH + reach], part, cv2.TM_CCOEFF_NORMED)
    row, column = y - top, x - left
    found[max(0, row - loose):row + loose + 1, max(0, column - loose):column + loose + 1] = 0
    return found.max() < ALIKE


def _quarters(marks):
    return Counter((2 * x + PATCH > SIZE[0], 2 * y + PATCH > SIZE[1]) for x, y in marks)


class Watch:
    """以第一张画面为基准。boxes 是要看的位置 (x, y, 宽, 高)，画面为 1920×1080 的 BGR。

    「不能确认一样」不说明原因：东西没了、打开了、被挡住、太暗或正在变，都是这个答案。
    """

    def __init__(self, first, boxes):
        self.gray = self._read(first)
        self.boxes = tuple(tuple(int(n) for n in box) for box in boxes)
        marks = [(x, y) for y in range(0, SIZE[1], STEP) for x in range(0, SIZE[0], STEP)
                 if _free(x, y, PATCH, self.boxes, PATCH) and _alone(self.gray, x, y)]
        step = -(-len(marks) // MAX_PATCHES) or 1
        order = [mark for start in range(step) for mark in marks[start::step]]  # 先均匀取一遍，不够再补
        self.marks = list(islice((mark for mark in order[:MAX_TRIED] if _alone(self.gray, *mark, reach=WIDE)), MAX_PATCHES))
        self.tiles = [self._tiles(i, box) for i, box in enumerate(self.boxes)]
        self.ground = [self._ground(box) for box in self.boxes]
        self.enough = [max(MIN_TILES, len(tiles) - int(LOST_SHARE * len(tiles))) for tiles in self.tiles]
        self.looks, self.last = 0, self.gray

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

    def _ground(self, box):
        """箱子脚下那一带的地标：不高于底边，所以不会比箱子更远。远处的墙不动，不说明这里没动。"""
        x, y, w, h = box
        found = [(a, b) for b in range(max(0, y + h - PATCH), min(y + h + NEAR, SIZE[1]) - PATCH + 1, STEP)
                 for a in range(max(0, x - NEAR), min(x + w + NEAR, SIZE[0]) - PATCH + 1, STEP)
                 if _free(a, b, PATCH, self.boxes, TILE) and _alone(self.gray, a, b, CONTRAST, LOOSE)]
        found = found[::-(-len(found) // MAX_NEAR) or 1]
        return [(a, b) for a, b in found if _alone(self.gray, a, b, CONTRAST, LOOSE, WIDE)]

    @staticmethod
    def _part(gray, x, y, size=TILE):
        return gray[y:y + size, x:x + size]

    @staticmethod
    def _spread(marks):
        return len(marks) >= MIN_PATCHES and sum(n >= MIN_EACH for n in _quarters(marks).values()) >= MIN_QUARTERS

    @property
    def ready(self):
        """第一张的地标够不够作基准。"""
        return self._spread(self.marks)

    def look(self, frame):
        """与上一次一模一样的画面可能是卡住了，不下结论。"""
        gray = self._read(frame)
        frozen, self.last = np.array_equal(gray, self.last), gray
        if frozen or not self._still(gray):
            return Seen(False, *[(False,) * len(self.boxes)] * 2)
        ground = tuple(self._foot(gray, marks) for marks in self.ground)
        same = [self._same(gray, *spot) for spot in zip(self.tiles, self.enough)]
        self.looks += 1
        return Seen(True, tuple(a and b for a, b in zip(same, ground)), ground)

    def _find(self, gray, marks):
        """留在原位的地标，以及挪了位置的有几块。其余的找不到：被挡住，或挪得更远。"""
        placed, moved = [], 0
        for x, y in marks:
            score, away = _match(gray, self._part(self.gray, x, y, PATCH), x, y, REACH)
            if score >= ALIKE:
                placed += [(x, y)] if away <= 1 else []
                moved += away > 1
        return placed, moved

    def _still(self, gray):
        placed, moved = self._find(gray, self.marks)
        whole, left = _quarters(self.marks), _quarters(placed)
        held = sum(left[quarter] >= max(MIN_EACH, STILL_SHARE * count) for quarter, count in whole.items())
        return (len(placed) >= max(MIN_PATCHES, STILL_SHARE * len(self.marks)) and held >= MIN_QUARTERS
                and moved <= MOVED_SHARE * len(placed))

    def _foot(self, gray, marks):
        placed, _ = self._find(gray, marks)
        if self.looks < LOOKS:  # 一开始就被挡着的（角色、特效、路人）不可靠，去掉
            marks[:] = placed
        return len(marks) >= MIN_NEAR and len(placed) >= NEAR_SHARE * len(marks)

    def _same(self, gray, tiles, enough):
        kept = [tile for tile in tiles if _match(gray, self._part(self.gray, *tile), *tile, 1)[0] >= KEPT]
        if self.looks < LOOKS:
            tiles[:] = kept
        return len(tiles) >= enough and len(kept) >= SAME_SHARE * len(tiles)
