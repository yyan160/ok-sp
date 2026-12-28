"""用小地图裁图在灰度大地图上定位（只读）。不取画面、不发输入、不决定能否移动。

小地图的比例、大小和是否旋转不写死，全部是 MinimapSpec 的必填参数，须由录像测得，不提供默认值。
Rules 的阈值只用合成图试过，接入录像前须重新校准。在用真实录像校准之前，
「已确认」（confirmed）只表示通过了这里的规则，不是移动许可。

「未确认」时 position 一律为 None；candidate 只供排查，不能用来移动。
"""
from dataclasses import dataclass
from math import ceil, cos, degrees, hypot, isfinite, radians, sin

import cv2
import numpy as np

from src.daily_flow.frame_gate import _same_capture, _stamp_problem
from src.daily_flow.modules.exploration.geo import angle_diff

GROUND = 'ground'  # 调用方对楼层的判断；本模块看不出楼层，其他任何值都按楼层不明处理

REASONS = {
    'ok': '已确认',
    'confirming': '等待连续新帧核实',
    'stale': '重复或过期的画面',
    'invalid': '画面或捕获时间无效',
    'gap': '画面间隔过长',
    'floor': '楼层不明',
    'flat': '黑屏或没有纹理',
    'no_match': '与地图对不上（菜单、遮挡或地图外）',
    'covered': '小地图局部对不上，可能被遮挡',
    'ambiguous': '有相似位置，无法区分',
    'edge': '贴近地图边缘，无法核对',
    'jump': '位置突变',
    'external': '调用方要求重新定位',
}


@dataclass(frozen=True)
class MinimapSpec:
    """小地图的样子，须由录像测得。长度单位为裁图像素（裁图是以小地图中心为中心的正方形）。"""
    scale: float            # 每个裁图像素对应几个地图像素
    outer: float            # 可用圆形区域半径
    inner: float            # 中心被玩家箭头盖住的半径
    rotates: bool           # 地图是否随镜头或角色转动；False 表示上方恒为北
    rotation_means: str = 'unknown'  # 转动时上方代表 camera 镜头、character 角色还是 unknown

    def __post_init__(self):
        if not all(isfinite(v) for v in (self.scale, self.outer, self.inner)):
            raise ValueError('小地图参数须为有限数值')
        if self.scale <= 0 or not 0 <= self.inner < self.outer:
            raise ValueError('小地图参数无效')
        if type(self.rotates) is not bool or self.rotation_means not in ('unknown', 'camera', 'character'):
            raise ValueError('小地图旋转方式无效')
        if not self.rotates and self.rotation_means != 'unknown':
            raise ValueError('地图不转动时，其方向不能代表镜头或角色朝向')


@dataclass(frozen=True)
class Rules:
    """判定阈值，均为合成图上的初值。距离单位为地图像素。"""
    score_min: float = 0.60       # 整体相关系数下限
    margin_min: float = 0.10      # 与其他位置的最高相关系数至少相差多少
    mismatch_ratio: float = 0.40  # 不吻合程度（1－相关系数）至多是次优位置的多少倍；拦住地图外的相似画面
    exclusion: float = 16.0       # 相距超过它才算另一个位置
    sector_score: float = 0.35    # 八个扇区各自的相关系数下限
    sector_ratio: float = 0.85    # 有纹理的扇区中须吻合的比例
    sectors_needed: int = 6       # 至少有几个扇区有纹理
    texture_min: float = 6.0      # 灰度标准差下限
    border_margin: float = 0.05   # 圆伸出地图的位置，同一块画面的相关系数至少低多少才不算相似
    angle_apart: float = 20.0     # 相差超过它才算另一个方向
    angle_margin: float = 0.08    # 与其他方向的最高相关系数至少相差多少
    confirm_frames: int = 3       # 连续多少个独立新帧才确认
    speed: float = 60.0           # 每秒最大位移
    slack: float = 6.0            # 位移判断的固定余量
    max_gap: float = 1.0          # 相邻画面最大间隔（秒），超过就重新定位
    track_gap: float = 0.25       # 间隔不超过它才允许只在附近搜索（秒）
    surround: float = 150.0       # 附近搜索时，在可能位移之外再查这么远有没有相似处
    global_every: float = 1.0     # 最多隔多久必须全图核对一次（秒）
    max_age: float = 0.5          # 已确认的位置多久后失效（秒）

    def __post_init__(self):
        if type(self.confirm_frames) is not int or self.confirm_frames < 2:
            raise ValueError('confirm_frames 至少为 2，单帧不能确认位置')
        if self.surround <= self.slack + self.speed * self.track_gap:
            raise ValueError('surround 须大于附近搜索允许的位移，否则查不出相似街区')


@dataclass(frozen=True)
class Match:
    """单帧匹配结果。reason 为 ok 只表示这一帧匹配清楚，不是已确认的位置。"""
    reason: str
    position: tuple | None = None
    rotation: float | None = None  # 小地图上方在地图上的方向角；None 表示无法判断
    score: float = 0.0
    runner_up: float = 0.0
    agree: float = 0.0

    @property
    def ok(self):
        return self.reason == 'ok'

    @property
    def confidence(self):
        """0～1，只用于比较高低，不是概率。"""
        margin = min(1.0, max(0.0, self.score - self.runner_up) / 0.3)
        return round(max(0.0, self.score) * margin * self.agree, 4)


@dataclass(frozen=True)
class Fix:
    """一帧的定位结论。confirmed 为假时 position 和各方向都是 None。"""
    confirmed: bool
    reason: str
    stamp: float | None
    epoch: int
    position: tuple | None = None          # 地图像素 (u, v)
    map_rotation: float | None = None      # 小地图上方的方向角，不等于镜头或角色朝向
    camera_heading: float | None = None    # 仅当 MinimapSpec 写明转动代表镜头时才有
    character_heading: float | None = None  # 仅当 MinimapSpec 写明转动代表角色时才有
    confidence: float = 0.0
    candidate: tuple | None = None         # 未确认的候选位置，仅供排查


BORDER_SCOUTED = 12  # 地图四边合计最多细查几个
BORDER_WORTH = 0.45  # 粗比较低于它的边缘位置不再细比
BORDER_GAIN = 0.15  # 细比最多比粗比高多少
BORDER_SEEN = 0.2   # 圆至少有多少在地图内才比较
SCOUTED = 64  # 全图初筛保留的候选数；少了会漏掉相似街区，见 tasks/188-explore-locate


def _disc_sum(window, mask):
    return cv2.matchTemplate(window, mask, cv2.TM_CCORR)


def verdict(rules, score, runner_up, used, agree):
    """单帧能否接受，只看分数。used、agree 为有纹理的扇区数和其中吻合的比例。"""
    if score < rules.score_min:
        return 'no_match'
    if (used < rules.sectors_needed or score - runner_up < rules.margin_min
            or 1 - score > rules.mismatch_ratio * (1 - runner_up)):
        return 'ambiguous'
    return 'ok' if agree >= rules.sector_ratio else 'covered'


def usable_crop(crop, spec):
    return (isinstance(crop, np.ndarray) and crop.dtype == np.uint8
            and (crop.ndim == 2 or crop.ndim == 3 and crop.shape[2] in (3, 4))
            and crop.shape[0] == crop.shape[1] >= 2 * spec.outer)


class Matcher:
    """先在缩小的地图上找候选，再逐个细化。全图搜索和局部跟踪用同一套逻辑，只是搜索范围不同。"""

    def __init__(self, ground, spec, rules=Rules()):
        if not isinstance(ground, np.ndarray) or ground.ndim != 2 or ground.dtype != np.uint8:
            raise ValueError('地图须为 8 位灰度图')
        self.spec, self.rules = spec, rules
        self.radius = spec.outer * spec.scale
        if 2 * self.radius < 40 or 2 * self.radius + 8 > min(ground.shape):
            raise ValueError('小地图覆盖范围过小，或大于整张地图')
        self.coarse = self._factor(36)
        self.fine = self._factor(110)
        # 全图初筛用更小的地图：小地图直径约 24 像素，只负责列出足够多的候选，不做判断。
        self.scout = max(self.coarse, int(2 * self.radius / 24))
        self.levels = {f: self._shrink(ground, f) for f in {self.coarse, self.fine}}
        self._strips = {}
        self.whole = self._shrink(ground, self.scout)  # 初筛级别、不延长的地图，用来比较边缘处
        self.margin = 0
        if self.scout != self.coarse:
            # 初筛的像素大，取整后四周各有一两格放不下模板，贴边的位置会看不到。先把地图四周延长再缩小，
            # 使初筛范围大于后两级的可用范围。延长部分只影响初筛排序，细查和判断都用原来的地图。
            self.margin, (h, w) = 2 * self.scout, ground.shape
            self.levels[self.scout] = self._shrink(cv2.copyMakeBorder(
                ground, self.margin, self.margin + -h % self.scout, self.margin, self.margin + -w % self.scout,
                cv2.BORDER_REPLICATE), self.scout)
        self.masks = {f: self._mask(f) for f in self.levels}
        self.angles = self._turns(self.coarse)
        self.step = 360 / len(self.angles) if spec.rotates else 0.0
        self.scout_angles = self._turns(self.scout)

    def _factor(self, wanted):
        f = 1
        while 2 * self.radius / (2 * f) >= wanted:
            f *= 2
        return f

    def _turns(self, f):
        """第 f 级要试的方向：相邻两个方向在圆边缘相差约 2 像素。"""
        if not self.spec.rotates:
            return np.zeros(1)
        n = ceil(360 / degrees(2 * f / self.radius))
        return np.arange(n) * (360 / n)

    @staticmethod
    def _shrink(ground, f):
        h, w = (n // f for n in ground.shape)
        return ground if f == 1 else cv2.resize(ground[:h * f, :w * f], (w, h), interpolation=cv2.INTER_AREA)

    def _mask(self, f):
        half = ceil(self.radius / f)
        yy, xx = np.mgrid[-half:half + 1, -half:half + 1]
        r = np.hypot(xx, yy) * f / self.spec.scale
        return ((r <= self.spec.outer) & (r >= self.spec.inner)).astype(np.float32)

    def _template(self, crop, f, angle):
        """把裁图转正并缩放到第 f 级地图的像素；中心像素对应玩家位置。"""
        n = self.masks[f].shape[0]
        k, a = f / self.spec.scale, radians(angle)
        # 地图偏移 → 裁图偏移，是 geo.minimap_to_map 的逆。
        m = np.array([[k * cos(a), k * sin(a), 0], [-k * sin(a), k * cos(a), 0]], np.float64)
        center = (crop.shape[0] - 1) / 2
        m[:, 2] = center - m[:, :2] @ np.array([(n - 1) / 2] * 2)
        if k > 1.2:  # 缩小前先模糊，避免混叠
            crop = cv2.GaussianBlur(crop, (0, 0), 0.3 * k)
        return cv2.warpAffine(crop, m, (n, n), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_REPLICATE)

    def _window(self, f, center=None, radius=None):
        """返回 (窗口, 首个可用中心的列, 行)；中心为第 f 级像素下标。窗口放不下模板时返回 None。"""
        level, half = self.levels[f], self.masks[f].shape[0] // 2
        h, w = level.shape
        x0, y0, x1, y1 = half, half, w - half - 1, h - half - 1
        if center is not None:
            cx, cy, r = center[0] / f - 0.5, center[1] / f - 0.5, radius / f
            x0, y0 = max(x0, int(np.floor(cx - r))), max(y0, int(np.floor(cy - r)))
            x1, y1 = min(x1, ceil(cx + r)), min(y1, ceil(cy + r))
        if x1 < x0 or y1 < y0:
            return None
        part = level[y0 - half:y1 + half + 1, x0 - half:x1 + half + 1]
        return part.astype(np.float32) - 128.0, x0, y0

    def _spread(self, window, mask):
        """每个位置上，圆内地图灰度的离差平方和开方；没有纹理的位置给无穷大，相关系数随之为 0。"""
        n = float(mask.sum())
        s1 = _disc_sum(window, mask)
        var = _disc_sum(window * window, mask) - s1 * s1 / n
        return np.where(var > n * self.rules.texture_min ** 2 / 4, np.sqrt(np.maximum(var, 1e-6)), np.inf)

    @staticmethod
    def _ncc(window, spread, template, mask):
        t = (template - float((template * mask).sum() / mask.sum())) * mask
        norm = float(np.sqrt((t * t).sum()))
        score = cv2.matchTemplate(window, t.astype(np.float32), cv2.TM_CCORR)
        return score / (np.float32(norm) * spread) if norm >= 1e-3 else np.zeros_like(score)

    def _coarse(self, crop, near, radius):
        """返回按相关系数排序的候选 [(分数, 位置, 角度)]，彼此相距超过 exclusion。"""
        templates = {}
        if near is not None or self.scout == self.coarse:
            best = self._sweep(crop, self.coarse, self.angles, near, radius, templates)
            return self._peaks(best, self.coarse, 8) if best else []
        # 全图：先在更小的地图上列出 SCOUTED 个候选，再各自回到 coarse 级，只试相近的方向。
        best = self._sweep(crop, self.scout, self.scout_angles, None, None, templates)
        found = []
        spread = 180 / len(self.scout_angles) + self.step
        half, size = self.masks[self.coarse].shape[0] / 2 * self.coarse, self.levels[self.coarse].shape[::-1]
        for _, position, angle in self._peaks(best, self.scout, SCOUTED, floor=0.0, drop=2.0) if best else []:
            # 贴边的相似处，初筛的最高点可能落在延长部分里。移回粗级别的可用范围，否则细查够不到它。
            position = tuple(min(max(p - self.margin, half), n * self.coarse - half) for p, n in zip(position, size))
            angles = self.angles[angle_diff(self.angles, angle) <= spread] if self.spec.rotates else self.angles
            local = self._sweep(crop, self.coarse, angles, position, self.scout + self.coarse, templates)
            found += self._peaks(local, self.coarse, 1) if local else []
        found.sort(key=lambda peak: -peak[0])
        peaks = []
        for peak in found:
            if peak[0] < found[0][0] - 0.35 or len(peaks) == 8:
                break
            if all(hypot(peak[1][0] - p[1][0], peak[1][1] - p[1][1]) > self.rules.exclusion for p in peaks):
                peaks.append(peak)
        return peaks

    def _sweep(self, crop, f, angles, near, radius, templates):
        """第 f 级上每个位置在各方向中的最高分，返回 (分数, 方向, x0, y0)；没有可用位置时返回 None。"""
        mask = self.masks[f]
        found = self._window(f, near, radius)
        if found is None:
            return None
        window, x0, y0 = found
        spread = self._spread(window, mask)
        best, turn = None, np.full(spread.shape, angles[0], np.float32)
        for angle in angles:
            if (f, angle) not in templates:
                templates[f, angle] = self._template(crop, f, angle)
            score = self._ncc(window, 1.0, templates[f, angle], mask)
            if best is None:
                best = score
            else:
                np.copyto(turn, angle, where=score > best)
                np.maximum(best, score, out=best)
        # spread 与方向无关，最后统一除一次；没有纹理处为无穷大，相除后分数为 0。
        return best / spread, turn, x0, y0

    def _peaks(self, swept, f, count, floor=0.2, drop=0.35):
        best, turn, x0, y0 = swept
        peaks, gap = [], max(2, ceil(self.rules.exclusion / f))
        while len(peaks) < count:
            _, score, _, (x, y) = cv2.minMaxLoc(best)
            if score < floor or (peaks and score < peaks[0][0] - drop):
                break
            peaks.append((score, ((x + x0 + 0.5) * f, (y + y0 + 0.5) * f), float(turn[y, x])))
            best[max(0, y - gap):y + gap + 1, max(0, x - gap):x + gap + 1] = -1
        return peaks

    def _surface(self, crop, position, angle, reach):
        """细级别上 position 附近的相关系数面，返回 (面, x0, y0) 或 None。"""
        found = self._window(self.fine, position, reach)
        if found is None:
            return None
        window, x0, y0 = found
        mask = self.masks[self.fine]
        spread = self._spread(window, mask)
        return self._ncc(window, spread, self._template(crop, self.fine, angle), mask), x0, y0

    def _peak(self, surface):
        """相关系数面的最高点，用抛物线求亚像素位置。"""
        s, x0, y0 = surface
        _, score, _, (x, y) = cv2.minMaxLoc(s)

        def shift(a, b, c):
            d = a - 2 * b + c
            return 0.0 if d >= 0 else max(-0.5, min(0.5, 0.5 * (a - c) / d))
        dx = shift(s[y, x - 1], s[y, x], s[y, x + 1]) if 0 < x < s.shape[1] - 1 else 0.0
        dy = shift(s[y - 1, x], s[y, x], s[y + 1, x]) if 0 < y < s.shape[0] - 1 else 0.0
        return float(score), (float(x + x0 + 0.5 + dx) * self.fine, float(y + y0 + 0.5 + dy) * self.fine)

    def _refine(self, crop, peak):
        _, position, angle = peak
        best = None
        reach = 1.5 * self.coarse + 2 * self.fine
        spans = [[-0.6, -0.2, 0.2, 0.6], [-0.15, 0.15], [-0.07, 0.07]] if self.spec.rotates else [[0.0]]
        for span in spans:
            base = best[2] if best else angle
            for k in span:
                turned = (base + k * self.step) % 360
                surface = self._surface(crop, best[1] if best else position, turned,
                                        reach if best is None or span is spans[0] else 2 * self.fine)
                if surface is None:
                    continue
                score, at = self._peak(surface)
                if best is None or score > best[0]:
                    best = score, at, turned
        return best

    def _sectors(self, crop, position, angle):
        """八个扇区分别与地图比较，返回 (有纹理的扇区数, 吻合比例)。"""
        f, mask = self.fine, self.masks[self.fine]
        n = mask.shape[0]
        patch = cv2.getRectSubPix(self.levels[f], (n, n),
                                  (position[0] / f - 0.5, position[1] / f - 0.5), patchType=cv2.CV_32F)
        template = self._template(crop, f, angle)
        yy, xx = np.mgrid[:n, :n] - n // 2
        sector = ((np.arctan2(yy, xx) + np.pi) / (np.pi / 4)).astype(int) % 8
        used = agree = 0
        for i in range(8):
            pick = (sector == i) & (mask > 0)
            a, b = patch[pick], template[pick]
            a, b = a - a.mean(), b - b.mean()
            if np.sqrt((a * a).mean()) < self.rules.texture_min:
                continue
            used += 1
            norm = float(np.sqrt((a * a).sum() * (b * b).sum()))
            agree += norm > 0 and float((a * b).sum()) / norm >= self.rules.sector_score
        return used, agree / used if used else 0.0

    def _rotation_gap(self, crop, position, rotation):
        """同一位置上，当前方向比其他方向的最高分高多少；圆形广场等处可能分不出方向。"""
        f, mask = self.coarse, self.masks[self.coarse]
        window, _, _ = self._window(f, position, 1.5 * f)
        spread = self._spread(window, mask)
        own = other = -1.0
        for angle in self.angles:
            score = float(self._ncc(window, spread, self._template(crop, f, angle), mask).max())
            if angle_diff(angle, rotation) <= self.rules.angle_apart:
                own = max(own, score)
            else:
                other = max(other, score)
        return own - other

    def _border_rival(self, crop, position, angle, near, reach):
        """玩家可能站在地图边缘、圆形区域伸出地图的地方。那里不能给出位置，但要参与比较：

        只比圆仍在地图内的那部分画面。若边缘处与接受的位置差不多一样吻合，就分不清是哪一处。"""
        turning, f = self.spec.rotates, self.fine
        found = self._partial(crop, self.scout, self.scout_angles, near, reach, 6)
        for score, at, turn in sorted(found, key=lambda peak: -peak[0])[:BORDER_SCOUTED]:
            if score < BORDER_WORTH - 0.1:
                break
            wide = 180 / len(self.scout_angles) + self.step
            angles = self.angles[angle_diff(self.angles, turn) <= wide] if turning else self.angles
            for score, spot, close in self._partial(crop, self.coarse, angles, at, self.scout + self.coarse):
                worth = self._same_part(crop, position, angle, spot, close) - self.rules.border_margin - BORDER_GAIN
                if score < max(BORDER_WORTH, worth):
                    continue
                exact = close + np.linspace(-0.5, 0.5, 5) * self.step if turning else self.angles
                for score, spot, close in self._partial(crop, f, exact, spot, 1.5 * self.coarse + f):
                    if score >= self._same_part(crop, position, angle, spot, close) - self.rules.border_margin:
                        return True
        return False

    def _same_part(self, crop, position, angle, spot, close):
        """接受的位置上，只用「圆放在 spot 时仍在地图内」的那部分画面算出的相关系数。"""
        f, mask = self.fine, self.masks[self.fine]
        n, (h, w) = mask.shape[0], self.levels[f].shape
        yy, xx = np.mgrid[:n, :n] - n // 2
        turn = radians(angle - close)  # 同一块画面在两处的朝向不同，先转到 spot 的朝向再看是否在地图内
        u = spot[0] / f - 0.5 + cos(turn) * xx + sin(turn) * yy
        v = spot[1] / f - 0.5 - sin(turn) * xx + cos(turn) * yy
        part = (mask > 0) & (u > -0.5) & (u < w - 0.5) & (v > -0.5) & (v < h - 0.5)
        patch = cv2.getRectSubPix(self.levels[f], (n, n), (position[0] / f - 0.5, position[1] / f - 0.5),
                                  patchType=cv2.CV_32F)
        a, b = patch[part], self._template(crop, f, angle)[part]
        a, b = a - a.mean(), b - b.mean()
        return float((a * b).sum() / np.sqrt(max((a * a).sum() * (b * b).sum(), 1e-6)))

    @staticmethod
    def _strip(level, mask, area):
        """地图边缘的一条：(图像, 地图内像素数, 灰度和, 离差平方和, 求模板在地图内部分之和的函数)。伸出地图处为 0。"""
        (h, w), size = level.shape, mask.shape[0]
        half, (left, top, right, bottom) = size // 2, area
        xs, ys = np.arange(left, right + 1), np.arange(top, bottom + 1)
        image = np.zeros((len(ys) + 2 * half, len(xs) + 2 * half), np.float32)
        a, b = top - half, left - half
        rows, cols = slice(max(0, a), min(h, bottom + half + 1)), slice(max(0, b), min(w, right + half + 1))
        image[rows.start - a:rows.stop - a, cols.start - b:cols.stop - b] = level[rows, cols].astype(np.float32) - 128.0
        # 地图是矩形，所以模板落在地图内的部分也是矩形，用积分图求和，不必再做一次相关运算。
        i0, i1 = np.clip(half - xs, 0, size), np.clip(w + half - xs, 0, size)
        j0, j1 = np.clip(half - ys, 0, size), np.clip(h + half - ys, 0, size)

        def inside(values):
            whole = cv2.integral(values, sdepth=cv2.CV_64F)
            rows = (whole[j1] - whole[j0]).astype(np.float32)
            return rows[:, i1] - rows[:, i0]
        n = np.maximum(inside(mask), 1.0)
        mean = _disc_sum(image, mask)
        return image, n, mean, _disc_sum(image * image, mask) - mean * mean / n, inside

    def _partial(self, crop, f, angles, near, reach, count=1):
        """圆伸出地图（或取整后放不下）的中心，只算地图内部分的相关系数。

        沿地图四边分别看，每边返回最高的 count 处 [(分数, 位置, 方向)]；中心可在地图外。"""
        level, mask = self.whole if f == self.scout else self.levels[f], self.masks[f]
        (h, w), half = level.shape, mask.shape[0] // 2
        past = half // 2 + 1  # 再往外，圆在地图内的部分不到 BORDER_SEEN
        x0, y0, x1, y1 = -past, -past, w - 1 + past, h - 1 + past
        if near is not None:
            cx, cy, r = near[0] / f - 0.5, near[1] / f - 0.5, reach / f
            x0, y0 = max(x0, int(np.floor(cx - r))), max(y0, int(np.floor(cy - r)))
            x1, y1 = min(x1, ceil(cx + r)), min(y1, ceil(cy + r))
        top, bottom, left, right = half, h - 1 - half, half, w - 1 - half
        areas = ((x0, y0, x1, min(y1, top - 1)), (x0, max(y0, bottom + 1), x1, y1),
                 (x0, max(y0, top), min(x1, left - 1), min(y1, bottom)),
                 (max(x0, right + 1), max(y0, top), x1, min(y1, bottom)))
        need, floor, peaks = BORDER_SEEN * float(mask.sum()), self.rules.texture_min ** 2 / 4, []
        turned = None
        for side, area in enumerate(areas):
            left, top, right, bottom = area
            if right < left or bottom < top:
                continue
            # 与画面无关的量只算一次：地图条带、圆在地图内的像素数、灰度和、离差平方和。
            strip = self._strips.get((f, side)) if near is None else None
            if strip is None:
                strip = self._strip(level, mask, area)
                seen = (strip[1] >= need) & (strip[3] > strip[1] * floor)
                if near is None and seen.any():  # 地图边缘常有大片水面，只留有纹理的一段
                    ys, xs = np.flatnonzero(seen.any(axis=1)), np.flatnonzero(seen.any(axis=0))
                    area = int(left + xs[0]), int(top + ys[0]), int(left + xs[-1]), int(top + ys[-1])
                    strip = self._strip(level, mask, area)
                    seen = (strip[1] >= need) & (strip[3] > strip[1] * floor)
                strip = *strip, seen, area[0], area[1]
                if near is None:
                    self._strips[f, side] = strip
            image, n, mean, spread, inside, seen, left, top = strip
            if not seen.any():
                continue
            if turned is None:
                turned = [self._template(crop, f, angle) - 128.0 for angle in angles]
            best, turn = np.full(n.shape, -1, np.float32), np.zeros(n.shape, np.float32)
            for angle, t in zip(angles, turned):
                part = t * mask
                total = inside(part)
                own = inside(part * t) - total * total / n
                score = np.where(seen & (own > n * floor), (_disc_sum(image, part) - mean * total / n)
                                 / np.sqrt(np.maximum(spread * own, 1e-6)), -1.0)
                np.copyto(turn, angle, where=score > best)
                np.maximum(best, score, out=best, casting='same_kind')
            gap = max(2, ceil(self.rules.exclusion / f))
            for _ in range(count):
                _, value, _, (x, y) = cv2.minMaxLoc(best)
                if value <= 0:
                    break
                peaks.append((value, ((x + left + 0.5) * f, (y + top + 0.5) * f), float(turn[y, x])))
                best[max(0, y - gap):y + gap + 1, max(0, x - gap):x + gap + 1] = -1
        return peaks

    def _at_edge(self, position):
        """圆形区域须完整落在地图内。真实位置在界外时，最高点会停在边界上，位置不可信。"""
        h, w = self.levels[self.fine].shape
        half = self.masks[self.fine].shape[0] // 2
        x, y = position[0] / self.fine - 0.5, position[1] / self.fine - 0.5
        return min(x - half, y - half, w - half - 1 - x, h - half - 1 - y) < 1

    def locate(self, crop, near=None, radius=None):
        """crop 为以小地图中心为中心的正方形裁图（灰度或 BGR，不修改）。

        给出 near、radius 时，位置须在 radius 内，但会一并查到 surround 之外：附近有相似处就不接受。"""
        rules, spec = self.rules, self.spec
        if not usable_crop(crop, spec):
            raise ValueError('裁图须为 8 位灰度或 BGR 正方形，且不小于小地图可用区域')
        if crop.ndim == 3:
            crop = cv2.cvtColor(crop[..., :3], cv2.COLOR_BGR2GRAY)
        crop = crop.astype(np.float32)
        yy, xx = np.mgrid[:crop.shape[0], :crop.shape[1]] - (crop.shape[0] - 1) / 2
        r = np.hypot(xx, yy)
        if crop[(r <= spec.outer) & (r >= spec.inner)].std() < rules.texture_min:
            return Match('flat')
        reach = None if near is None else radius + rules.surround
        refined = [b for b in (self._refine(crop, p) for p in self._coarse(crop, near, reach)) if b]
        if not refined:
            return Match('no_match')
        score, position, rotation = max(refined, key=lambda b: b[0])
        if score < rules.score_min:
            return Match('no_match', position, None, score)

        def far(p):
            return hypot(p[0] - position[0], p[1] - position[1]) > rules.exclusion
        others = [b[0] for b in refined if far(b[1])]
        # 沿直路等方向可以滑动的地方，附近的分数同样很高，也算无法区分。
        surface, x0, y0 = self._surface(crop, position, rotation, 3 * rules.exclusion)
        gy, gx = np.mgrid[:surface.shape[0], :surface.shape[1]]
        away = np.hypot((gx + x0 + 0.5) * self.fine - position[0],
                        (gy + y0 + 0.5) * self.fine - position[1]) > rules.exclusion
        if away.any():
            others.append(float(surface[away].max()))
        runner_up = max(others, default=0.0)
        used, agree = self._sectors(crop, position, rotation)
        reason = 'edge' if self._at_edge(position) else verdict(rules, score, runner_up, used, agree)
        if reason == 'ok' and near is not None and hypot(position[0] - near[0], position[1] - near[1]) > radius:
            reason = 'jump'
        if reason == 'ok' and self._border_rival(crop, position, rotation, near, reach):
            reason = 'ambiguous'
        if not spec.rotates:
            rotation = 0.0
        elif reason != 'ok' or self._rotation_gap(crop, position, rotation) < rules.angle_margin:
            rotation = None
        return Match(reason, position, rotation, score, runner_up, agree)


class Tracker:
    """把单帧匹配变成「已确认」或「未确认」。

    - 确认：连续 confirm_frames 个独立新帧，各自全图搜索，位移都在速度上限内。
    - 确认后，间隔很短时只查附近，附近（surround）有相似处就失锁；间隔超过 track_gap，或距上次
      全图核对满 global_every，改为全图搜索，全图另有相似处或位移过大也失锁。
    - 任一新帧不合格或画面无效就立即失锁，旧位置作废，epoch 加一，之后从头确认，不使用旧位置。
    - 只有同一次捕获的重复画面和过期时间戳不改变状态；已确认的位置过了 max_age 自然失效。
    - 限制：短间隔内移到 surround 之外的相似街区，最迟要到下一次全图核对才发现。
      内容相同但时间不同的画面按新帧处理，画面冻结看不出来，移动时须由调用方核对画面确有变化。
    """

    def __init__(self, matcher):
        self.matcher, self.rules = matcher, matcher.rules
        self.epoch = 0
        self._fix = None       # 最近一次确认
        self._pending = None   # (位置, 时间, 已连续帧数)
        self._global_at = None  # 最近一次全图核对的时间
        self._frame = self._stamp = None

    @property
    def locked(self):
        return self._fix is not None

    def is_current(self, fix, now):
        """fix 是否仍是最新的已确认位置且未过期。now 与 stamp 须用同一时钟。这不等于允许移动。"""
        return (fix is not None and fix is self._fix and fix.confirmed
                and 0 <= now - fix.stamp <= self.rules.max_age)

    def lose(self, reason='external'):
        """作废当前位置并从头确认。调用方遇到加载、传送、失焦等情况时也应调用。"""
        if self._fix is not None:
            self.epoch += 1
        self._fix = self._pending = None
        return Fix(False, reason, self._stamp, self.epoch)

    def _reach(self, seconds):
        return self.rules.slack + self.rules.speed * seconds

    def observe(self, crop, stamp, floor=None):
        """处理一帧。stamp 为该帧的捕获时间（秒，须递增）；floor 只有等于 GROUND 才继续定位。

        取帧失败时传 None，同样会作废当前位置。"""
        problem = _stamp_problem(stamp, self._stamp)
        if problem == 'invalid' or not usable_crop(crop, self.matcher.spec):
            return self.lose('invalid')
        if problem or _same_capture(crop, self._frame):
            return Fix(False, 'stale', None, self.epoch)
        previous, self._frame, self._stamp = self._stamp, crop, stamp
        try:
            return self._advance(crop, stamp, floor, previous)
        except Exception:
            self.lose()  # 匹配出错不能留下旧位置；异常照常抛出，不掩盖问题
            raise

    def _advance(self, crop, stamp, floor, previous):
        gap = previous is not None and stamp - previous > self.rules.max_gap
        if gap:
            self.lose()
        if floor != GROUND:
            return self.lose('floor')
        lost = match = None
        if self._fix is not None:
            old = self._fix
            reach = self._reach(stamp - old.stamp)
            if stamp - old.stamp > self.rules.track_gap or stamp - self._global_at >= self.rules.global_every:
                found = match = self.matcher.locate(crop)
                near = found.ok and self._distance(found.position, old.position) <= reach
                lost = None if near else 'jump' if found.ok else found.reason
                if near:
                    self._global_at = stamp
            else:
                found = self.matcher.locate(crop, old.position, reach)
                lost = None if found.ok else found.reason
            if lost is None:
                self._fix = self._confirm(found, stamp)
                return self._fix
            self.lose()
        match = match or self.matcher.locate(crop)
        if not match.ok:
            self._pending = None
            return self._unsure(match, lost or match.reason, stamp)
        count = 1
        reason = 'jump' if lost else 'gap' if gap else 'confirming'
        if self._pending is not None:
            position, when, seen = self._pending
            if self._distance(match.position, position) <= self._reach(stamp - when):
                count = seen + 1
            else:
                reason = 'jump'
        self._pending = match.position, stamp, count
        if count < self.rules.confirm_frames:
            return self._unsure(match, reason, stamp)
        self._pending = None
        self._global_at = stamp
        self._fix = self._confirm(match, stamp)
        return self._fix

    @staticmethod
    def _distance(a, b):
        return hypot(a[0] - b[0], a[1] - b[1])

    def _unsure(self, match, reason, stamp):
        return Fix(False, reason, stamp, self.epoch, confidence=match.confidence, candidate=match.position)

    def _confirm(self, match, stamp):
        means = self.matcher.spec.rotation_means
        return Fix(True, 'ok', stamp, self.epoch, match.position, match.rotation,
                   match.rotation if means == 'camera' else None,
                   match.rotation if means == 'character' else None, match.confidence, match.position)
