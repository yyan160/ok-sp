"""离线评估：生成合成序列，或逐帧运行带参考点的素材，统计定位结果。

合成小地图是从同一张大地图裁出来再加干扰的，数字只反映算法，不代表游戏内的效果。
"""
from dataclasses import dataclass
from math import cos, hypot, radians, sin
import time

import cv2
import numpy as np

from src.daily_flow.modules.exploration.geo import angle_diff
from src.daily_flow.modules.exploration.locate import GROUND


@dataclass(frozen=True)
class Look:
    """合成小地图的干扰。真实小地图属于哪种未知。"""
    noise: float = 6.0       # 灰度噪声标准差
    gain: float = 0.8        # 对比度
    bias: float = 15.0       # 亮度偏移
    blur: float = 0.6        # 模糊（裁图像素）
    see_through: float = 0.0  # 混入随机背景的比例（半透明小地图）
    icons: int = 4           # 随机图标数


@dataclass(frozen=True)
class Sample:
    """truth 为 (u, v, 方向角)；None 表示这一帧不应确认位置。方向角可为 None（没有参考）。
    referenced 为假表示没有参考点，只计确认帧数，不算误差，也不计入有效比例。"""
    stamp: float
    crop: np.ndarray
    kind: str
    truth: tuple | None = None
    floor: str | None = GROUND
    referenced: bool = True


def synthetic_map(seed=1, width=1024, height=768):
    """用代码画出的街区图，不含任何游戏素材。"""
    rng = np.random.default_rng(seed)
    base = cv2.resize(rng.integers(60, 150, (height // 32, width // 32), dtype=np.uint8), (width, height),
                      interpolation=cv2.INTER_CUBIC)
    for _ in range(width * height // 900):
        x, y = int(rng.integers(width)), int(rng.integers(height))
        box = cv2.boxPoints(((x, y), (float(rng.integers(8, 44)), float(rng.integers(8, 44))), float(rng.integers(90))))
        cv2.fillPoly(base, [box.astype(np.int32)], int(rng.integers(20, 235)))
    for _ in range(10):
        a, b = ((int(rng.integers(width)), int(rng.integers(height))) for _ in range(2))
        cv2.line(base, a, b, 175, 12)
    return cv2.GaussianBlur(base, (0, 0), 0.8)


def render(ground, spec, truth, look=Look(), rng=None, size=None):
    """按给定位置和方向从地图裁出一张合成小地图（灰度正方形，圆外为黑）。"""
    rng = rng or np.random.default_rng(0)
    size = size or 2 * int(np.ceil(spec.outer)) + 5
    u, v, angle = truth
    a, s, c = radians(angle or 0.0), spec.scale, (size - 1) / 2
    m = np.array([[s * cos(a), -s * sin(a), 0], [s * sin(a), s * cos(a), 0]], np.float64)
    m[:, 2] = np.array([u - 0.5, v - 0.5]) - m[:, :2] @ np.array([c, c])
    source = cv2.GaussianBlur(ground, (0, 0), 0.3 * s) if s > 1.2 else ground
    out = cv2.warpAffine(source, m, (size, size), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP).astype(np.float32)
    out = out * look.gain + look.bias
    if look.see_through:
        scene = cv2.resize(rng.uniform(0, 255, (9, 9)).astype(np.float32), (size, size), interpolation=cv2.INTER_CUBIC)
        out = out * (1 - look.see_through) + scene * look.see_through
    for _ in range(look.icons):
        r, t = spec.outer * rng.uniform(0.3, 0.95), rng.uniform(0, 2 * np.pi)
        cv2.circle(out, (int(c + r * np.cos(t)), int(c + r * np.sin(t))), max(2, int(spec.outer * 0.06)), 240, -1)
    if spec.inner >= 1:
        cv2.circle(out, (int(c), int(c)), int(spec.inner), 250, -1)
    if look.blur:
        out = cv2.GaussianBlur(out, (0, 0), look.blur)
    out += rng.normal(0, look.noise, out.shape)
    yy, xx = np.mgrid[:size, :size] - c
    out[np.hypot(xx, yy) > spec.outer + 1] = 0
    return np.clip(out, 0, 255).astype(np.uint8)


def _covered(crop, share):
    crop = crop.copy()
    crop[:, :int(crop.shape[1] * share)] = 90
    return crop


def scenario(ground, spec, start, target, seed=1, look=Look(), fps=10, speed=20.0):
    """停留、转向、行走、菜单、遮挡、黑屏后传送、无黑屏突变、楼层不明，各段之后恢复正常。

    start、target 为地图像素，相距应超过 100，周围应有余量。逐帧生成，不保留全部画面。"""
    rng = np.random.default_rng(seed)
    menu = np.random.default_rng(seed + 1000)
    clock, heading = 1.0, 30.0
    u, v = start

    def step(kind, truth=None, crop=None, floor=GROUND):
        nonlocal clock
        clock += 1 / fps
        if crop is None:
            crop = render(ground, spec, (u, v, heading if spec.rotates else 0.0), look, rng)
        return Sample(round(clock, 6), crop, kind, truth, floor)

    def here():
        return u, v, heading if spec.rotates else 0.0

    def normal(kind, n, turn=0.0, move=0.0):
        nonlocal u, v, heading
        for _ in range(n):
            heading = (heading + turn) % 360
            u, v = u + move * cos(radians(35)) / fps, v + move * sin(radians(35)) / fps
            yield step(kind, here())

    yield from normal('停留', 12)
    yield from normal('转向', 12, turn=9.0)
    yield from normal('行走', 20, move=speed)
    size = 2 * int(np.ceil(spec.outer)) + 5
    for _ in range(5):
        page = cv2.resize(menu.integers(0, 255, (12, 12), dtype=np.uint8), (size, size), interpolation=cv2.INTER_NEAREST)
        yield step('菜单', crop=page)
    yield from normal('菜单后恢复', 8)
    for _ in range(5):
        yield step('遮挡', crop=_covered(render(ground, spec, here(), look, rng), 0.45))
    yield from normal('遮挡后恢复', 8)
    for _ in range(5):
        yield step('黑屏', crop=np.zeros((size, size), np.uint8))
    u, v = target
    yield from normal('传送后恢复', 10)
    u, v = start
    yield from normal('突变后恢复', 10)
    for _ in range(4):
        yield step('楼层不明', floor=None)
    yield from normal('楼层恢复', 8)


def evaluate(tracker, samples, tolerance=8.0):
    """逐帧运行并汇总。tolerance 为位置误差上限（地图像素），超过即算误报，不计入有效比例。"""
    kinds, errors, turns, costs, relocks = {}, [], [], [], []
    wrong = wanted = valid = 0
    lost_at, was_expected, was_confirmed = None, False, False
    blind, unmeasured = False, 0  # 失锁的起点或过程落在没有参考点的画面里，恢复用时无法确定
    for sample in samples:
        begin = time.perf_counter()
        fix = tracker.observe(sample.crop, sample.stamp, sample.floor)
        costs.append((time.perf_counter() - begin) * 1000)
        expected = sample.truth is not None if sample.referenced else None
        row = kinds.setdefault(sample.kind, {'frames': 0, 'confirmed': 0, 'reasons': {}})
        row['frames'] += 1
        row['reasons'][fix.reason] = row['reasons'].get(fix.reason, 0) + 1
        wanted += bool(expected)
        error = (hypot(fix.position[0] - sample.truth[0], fix.position[1] - sample.truth[1])
                 if expected and fix.confirmed else None)
        located = error is not None and error <= tolerance
        # 从画面恢复正常（或位置突变）的第一帧开始计时，到第一次正确确认为止；开头的首次定位也算一次。
        # 仍确认着错误位置的时间也算在内：那段时间里位置并不可用。
        # 没有参考点的画面既不算正常也不算异常：跨过它的恢复用时不统计，另计次数。
        if expected is None:
            unmeasured += lost_at is not None
            blind = blind or lost_at is not None
            lost_at = None
        elif not expected:
            lost_at, blind = None, False
        elif was_expected is False:
            lost_at = sample.stamp
        elif not located and lost_at is None and not blind:
            # 上一帧没有参考点时，刚失锁可以从这一帧算起；已确认但位置错误则不知道从何时开始。
            if was_expected or (was_confirmed and not fix.confirmed):
                lost_at = sample.stamp
            else:
                blind = True
                unmeasured += 1
        was_expected, was_confirmed = expected, fix.confirmed
        if not fix.confirmed:
            continue
        row['confirmed'] += 1
        if expected is None:
            continue
        if not expected:
            wrong += 1
            continue
        errors.append(error)
        if not located:
            wrong += 1
            continue
        valid += 1
        if sample.truth[2] is not None and fix.map_rotation is not None:
            turns.append(angle_diff(fix.map_rotation, sample.truth[2]))
        if lost_at is not None:
            relocks.append(sample.stamp - lost_at)
        lost_at, blind = None, False

    def summary(values):
        if not values:
            return None
        return {'count': len(values), 'median': round(float(np.median(values)), 3),
                'p95': round(float(np.percentile(values, 95)), 3), 'max': round(float(max(values)), 3)}
    return {'frames': sum(k['frames'] for k in kinds.values()), 'expected_frames': wanted,
            'valid_ratio': round(valid / wanted, 4) if wanted else None, 'wrong_fixes': wrong,
            'position_error_px': summary(errors), 'rotation_error_deg': summary(turns),
            'relock_seconds': summary(relocks), 'relock_pending': lost_at is not None or blind, 'relock_unmeasured': unmeasured,
            'ms_per_frame': summary(costs), 'kinds': kinds}
