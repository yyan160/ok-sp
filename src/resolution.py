"""将受支持的客户区帧统一到模板尺寸，输入前再映射回客户区。"""

from dataclasses import dataclass

BASE = (1920, 1080)
MIN_SIZE = (1280, 720)
MAX_SIZE = (3840, 2160)
# 宽高比与 16:9 的相对偏差上限（含端点）为 1/ASPECT_TOLERANCE_DENOMINATOR，即 0.5%。
# 1366×768 约差 0.05%，1920×1079 约差 0.09%。用整数比较，避免浮点在端点误拒。
ASPECT_TOLERANCE_DENOMINATOR = 200
# 尺寸不对时自动改成的客户区，取游戏所在屏幕放得下的第一个。前三档是常用的 4K、2K、1080p，其余留给小屏幕。
RESIZE_TO = ((3840, 2160), (2560, 1440), (1920, 1080), (1600, 900), (1366, 768), (1280, 720))
# OK 原生画面检查的配置。原生容差为 1%，本项目为 0.5%，所以它只作补充，不能代替 unsupported_reason。
# 不写 resize_to：原生检查会在尚未核对新帧时自行调窗，调窗只由启动流程在核实窗口后执行。
NATIVE_SUPPORTED_RESOLUTION = {'ratio': '16:9', 'min_size': MIN_SIZE, 'force_ratio': True}


def unsupported_reason(size):
    """返回不支持的原因；支持时返回 None。不修改窗口或分辨率。"""
    if not (isinstance(size, (tuple, list)) and len(size) == 2
            and all(type(n) is int for n in size)):
        return '客户区尺寸无效'
    w, h = size
    if w <= 0 or h <= 0:
        return f'客户区 {w}×{h} 无效'
    # |w/h - 16/9| / (16/9) > 1/200  ⇔  200·|9w - 16h| > 16h
    if ASPECT_TOLERANCE_DENOMINATOR * abs(BASE[1] * w - BASE[0] * h) > BASE[0] * h:
        return f'客户区 {w}×{h} 不是 16:9，请调整为无黑边的 16:9 窗口'
    if w < MIN_SIZE[0] or h < MIN_SIZE[1]:
        return f'客户区 {w}×{h} 过小，至少需要 {MIN_SIZE[0]}×{MIN_SIZE[1]}'
    if w > MAX_SIZE[0] or h > MAX_SIZE[1]:
        return f'客户区 {w}×{h} 过大，最大支持 {MAX_SIZE[0]}×{MAX_SIZE[1]}'
    return None


def supported_size(size):
    return unsupported_reason(size) is None


def size_problem(size):
    """不支持的客户区尺寸哪里不对，给玩家看的一句话。日志仍用 unsupported_reason。"""
    now = f'现在是 {size[0]}×{size[1]}'
    if not _aspect_16_9(*size):
        return f'分辨率不对：{now}，只认 16:9'
    if size[0] < MIN_SIZE[0] or size[1] < MIN_SIZE[1]:
        return f'窗口太小：{now}，至少要 {MIN_SIZE[0]}×{MIN_SIZE[1]}'
    return f'分辨率太高：{now}，最高 {MAX_SIZE[0]}×{MAX_SIZE[1]}'


# 最近一次 normalize_frame 的原始客户区尺寸。非 1920×1080 时，游戏界面并非按比例整体缩放：
# 实测 3840×2160 缩回 1920×1080 后，各控件尺寸与模板相差约 ±1–3%，且方向不一。
_LAST_SOURCE = [BASE]
SOFTEN = .5  # 4K 缩回 1080p 后的柔化半径；实测领奖弹窗五个模板各升 0.01～0.03 分


def source_size():
    """最近一帧的原始客户区尺寸。"""
    return _LAST_SOURCE[0]


def scaled_from_other_size():
    """最近一帧是否由非 1920×1080 客户区缩放而来。"""
    return _LAST_SOURCE[0] != BASE


def normalize_frame(frame):
    """只缩放识别用的帧，不修改 OK 的截图缓存和窗口信息。"""
    if not hasattr(frame, '__array_interface__'):
        return frame
    import numpy as np
    if not isinstance(frame, np.ndarray):
        return frame
    size = tuple(int(n) for n in frame.shape[:2][::-1])
    reason = unsupported_reason(size) if frame.ndim >= 2 else '截图尺寸无效'
    if reason:
        raise RuntimeError(f'不支持的截图尺寸：{reason}')
    _LAST_SOURCE[0] = size
    if size == BASE:
        return frame
    import cv2
    interpolation = cv2.INTER_AREA if size[0] > BASE[0] else cv2.INTER_CUBIC
    out = cv2.resize(frame, BASE, interpolation=interpolation)
    if size[0] > BASE[0]:
        # 高分辨率缩回来的字边比 1080p 原生画面锐利，模板对不齐；柔化到同样的清晰度再比对。
        out = cv2.GaussianBlur(out, (0, 0), SOFTEN * min(1., size[0]/BASE[0]-1))
    return out


def scale_point(point, size):
    """1920×1080 识别坐标 → 客户区坐标，只作四舍五入换算。越界和尺寸由调用方检查。"""
    return round(point[0] * size[0] / BASE[0]), round(point[1] * size[1] / BASE[1])


def client_point(point, size):
    """沿用原有点击坐标的四舍五入规则，越界时禁止输入。"""
    reason = unsupported_reason(size)
    if reason:
        raise RuntimeError(f'不支持的游戏客户区：{reason}')
    if (not isinstance(point, (tuple, list)) or len(point) != 2
            or not all(type(n) is int for n in point)
            or not (0 <= point[0] < BASE[0] and 0 <= point[1] < BASE[1])):
        raise RuntimeError('目标超出识别区域或坐标无效')
    return scale_point(point, size)


# ---- 多比例映射（#44）：客户区 ⇄ 有效画面 ⇄ 1920×1080 识别坐标 ----
# 只提供几何换算和拒绝规则。只有 VERIFIED_LAYOUTS 中的布局允许发送输入；
# 16:10、21:9 和黑边布局在取得实机证据（#46、#47、#48）前保持停用。

LAYOUT_16_9 = '16:9'
VERIFIED_LAYOUTS = frozenset({LAYOUT_16_9})
# 识别区域在有效画面中的停靠方式：(水平, 垂直)。16:9 有效画面下各停靠结果相同。
ANCHORS = {
    'center': ('center', 'center'), 'left': ('left', 'center'), 'right': ('right', 'center'),
    'top': ('center', 'top'), 'bottom': ('center', 'bottom'),
    'top-left': ('left', 'top'), 'top-right': ('right', 'top'),
    'bottom-left': ('left', 'bottom'), 'bottom-right': ('right', 'bottom'),
}


def _ints(value, n):
    return (isinstance(value, (tuple, list)) and len(value) == n
            and all(type(v) is int for v in value))


def _aspect_16_9(w, h):
    return ASPECT_TOLERANCE_DENOMINATOR * abs(BASE[1] * w - BASE[0] * h) <= BASE[0] * h


def viewport_reason(client, area):
    """返回客户区或有效区域无效的原因；有效时返回 None。"""
    if not _ints(client, 2) or client[0] <= 0 or client[1] <= 0:
        return '客户区尺寸无效'
    if not _ints(area, 4):
        return '有效区域无效'
    x, y, w, h = area
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > client[0] or y + h > client[1]:
        return f'有效区域 {tuple(area)} 超出客户区 {tuple(client)}'
    if _aspect_16_9(w, h):
        rect = w, h
    else:
        s = min(w / BASE[0], h / BASE[1])
        rect = min(w, round(BASE[0] * s)), min(h, round(BASE[1] * s))
    reason = unsupported_reason(rect)
    return f'有效区域内的识别范围 {rect[0]}×{rect[1]} 无效：{reason}' if reason else None


@dataclass(frozen=True)
class Viewport:
    """client 为客户区 (宽, 高)；area 为其中的有效画面 (x, y, 宽, 高)，单位为客户区像素。

    有效画面为 16:9（0.5% 内）时整块对应 1920×1080，与 normalize_frame/client_point 相同。
    否则按较短边等比缩放，得到一块 16:9 识别范围，按停靠方式贴在有效画面的中间或边缘。
    """
    client: tuple
    area: tuple

    def __post_init__(self):
        reason = viewport_reason(self.client, self.area)
        if reason:
            raise RuntimeError(f'{reason}，停止输入。')
        object.__setattr__(self, 'client', tuple(self.client))
        object.__setattr__(self, 'area', tuple(self.area))

    @classmethod
    def full(cls, client):
        """无黑边：有效画面就是整个客户区。"""
        if not _ints(client, 2):
            raise RuntimeError('客户区尺寸无效，停止输入。')
        return cls(client, (0, 0) + tuple(client))

    @property
    def layout(self):
        x, y, w, h = self.area
        if _aspect_16_9(w, h):
            name = LAYOUT_16_9
        else:
            name = '宽屏' if BASE[1] * w > BASE[0] * h else '高屏'
        return name if self.area == (0, 0) + self.client else name + '+黑边'

    def input_reason(self):
        """布局未验证时返回原因；None 表示允许输入。"""
        if self.layout not in VERIFIED_LAYOUTS:
            return f'布局 {self.layout}（客户区 {self.client[0]}×{self.client[1]}）尚未验证，不发送输入'
        return None

    def reference_rect(self, anchor='center'):
        """1920×1080 识别范围在客户区中的整数矩形 (x, y, 宽, 高)。"""
        if anchor not in ANCHORS:
            raise RuntimeError(f'未知的停靠方式 {anchor!r}，停止输入。')
        ax, ay, aw, ah = self.area
        if _aspect_16_9(aw, ah):
            return self.area
        s = min(aw / BASE[0], ah / BASE[1])
        rw, rh = min(aw, round(BASE[0] * s)), min(ah, round(BASE[1] * s))
        horizontal, vertical = ANCHORS[anchor]
        dx = {'left': 0, 'center': (aw - rw) // 2, 'right': aw - rw}[horizontal]
        dy = {'top': 0, 'center': (ah - rh) // 2, 'bottom': ah - rh}[vertical]
        return ax + dx, ay + dy, rw, rh

    def to_client(self, point, anchor='center'):
        """识别坐标（整数，0 ≤ x < 1920，0 ≤ y < 1080）→ 客户区整数坐标。越界拒绝，不夹取。"""
        if not _ints(point, 2) or not (0 <= point[0] < BASE[0] and 0 <= point[1] < BASE[1]):
            raise RuntimeError('目标超出识别区域或坐标无效')
        rx, ry, rw, rh = self.reference_rect(anchor)
        x, y = point
        # 与 client_point 相同的运算顺序和四舍五入，16:9 时结果逐一相同。
        cx, cy = rx + round(x * rw / BASE[0]), ry + round(y * rh / BASE[1])
        if not (rx <= cx < rx + rw and ry <= cy < ry + rh):
            raise RuntimeError('目标超出有效画面')
        return cx, cy

    def to_reference(self, point, anchor='center'):
        """客户区整数坐标 → 识别坐标（浮点）。落在识别范围外（如黑边、两侧余量）时拒绝。"""
        if not _ints(point, 2):
            raise RuntimeError('客户区坐标无效')
        rx, ry, rw, rh = self.reference_rect(anchor)
        x, y = point
        if not (rx <= x < rx + rw and ry <= y < ry + rh):
            raise RuntimeError('客户区坐标不在识别范围内')
        return (x - rx) * BASE[0] / rw, (y - ry) * BASE[1] / rh

    def client_box(self, box, anchor='center'):
        """识别坐标中的区域 (l, t, r, b)（右、下不含）→ 完整覆盖它的客户区整数区域。"""
        if (not _ints(box, 4) or not (0 <= box[0] < box[2] <= BASE[0])
                or not (0 <= box[1] < box[3] <= BASE[1])):
            raise RuntimeError('识别区域无效或越界')
        import math
        rx, ry, rw, rh = self.reference_rect(anchor)
        l, t, r, b = box
        eps = 1e-9
        out = (rx + math.floor(l * rw / BASE[0] + eps), ry + math.floor(t * rh / BASE[1] + eps),
               rx + math.ceil(r * rw / BASE[0] - eps), ry + math.ceil(b * rh / BASE[1] - eps))
        return (out[0], out[1], min(out[2], rx + rw), min(out[3], ry + rh))

    def _check_frame(self, frame):
        size = tuple(int(n) for n in getattr(frame, 'shape', ())[:2][::-1])
        if size != self.client:
            raise RuntimeError(f'截图尺寸 {size} 与客户区 {self.client} 不一致，停止输入。')

    def crop(self, frame, box, anchor='center'):
        """按识别坐标区域裁出客户区原始像素（不缩放）。"""
        self._check_frame(frame)
        l, t, r, b = self.client_box(box, anchor)
        return frame[t:b, l:r]

    def normalize(self, frame, anchor='center'):
        """裁出识别范围并缩放到 1920×1080；整块 16:9 客户区时与 normalize_frame 相同。"""
        self._check_frame(frame)
        rx, ry, rw, rh = self.reference_rect(anchor)
        if (rx, ry, rw, rh) == (0, 0) + self.client:
            return normalize_frame(frame)
        return normalize_frame(frame[ry:ry + rh, rx:rx + rw])

    def input_point(self, point, anchor='center'):
        """供发送输入前使用：布局未验证时拒绝，否则同 to_client。"""
        reason = self.input_reason()
        if reason:
            raise RuntimeError(f'不支持的游戏客户区：{reason}')
        return self.to_client(point, anchor)


# ---- 黑边检测（#48）：从单帧找出有效画面，只给出候选，不决定是否输入 ----
# 黑边须同时满足：贴住客户区边缘的整行/整列；每个像素各通道都不超过 BAR_LEVEL；
# 至少 BAR_MIN_PX 宽；同一方向两侧宽度相差不超过 BAR_SYMMETRY_PX（游戏居中留边，
# 单侧暗带多半是暗场内容）；有效画面为 16:9（过场的电影黑边会让画面变宽，按内容处理）；
# 紧贴黑边的内容带须有足够亮像素；整块有效画面不能过暗。任何一条不满足都返回原因，
# 由调用方停止输入。单帧结果只是候选，须经 frame_gate.ContentAreaTracker 连续确认。

BAR_LEVEL = 24            # 黑边像素各通道上限，容纳采集或压缩带来的轻微噪声
BAR_MIN_PX = 4            # 短于此的暗边视为内容边缘，不算黑边
BAR_SYMMETRY_PX = 2       # 同一方向两侧黑边宽度允许的差（奇数余量、边缘抗锯齿）
EDGE_BAND_PX = 4          # 检查紧贴黑边的内容带深度
EDGE_MIN_BRIGHT = 0.05    # 内容带中亮于 BAR_LEVEL 的像素占比下限
CONTENT_MIN_BRIGHT = 0.05  # 整块有效画面中亮于 BAR_LEVEL 的像素占比下限


def _edge_run(rgb, axis, from_end):
    """从客户区一侧边缘起，连续整行（axis=0）或整列（axis=1）都不超过 BAR_LEVEL 的条数。

    分块向内扫描，遇到第一条非暗线即停，无黑边时只读边缘附近几条线。"""
    import numpy as np
    n, i, step = rgb.shape[axis], 0, 8
    while i < n:
        j = min(n, i + step)
        part = slice(n - j, n - i) if from_end else slice(i, j)
        block = rgb[part] if axis == 0 else rgb[:, part]
        if axis == 0:
            line = block.max(axis=(1, 2) if block.ndim == 3 else 1)
        else:  # 列：先沿高度归约再合并通道，跨步的通道切片上快数倍
            line = block.max(axis=0)
            line = line.max(axis=1) if line.ndim == 2 else line
        flags = line <= BAR_LEVEL
        hits = np.flatnonzero(~(flags[::-1] if from_end else flags))
        if hits.size:
            return i + int(hits[0])
        i, step = j, step * 2
    return n


def detect_content_area(frame):
    """返回 (有效画面 (x, y, 宽, 高), None) 或 (None, 原因)。纯 numpy，不缩放、不改写 frame。

    无黑边时返回整个客户区 (0, 0, 宽, 高)，由此构造的 Viewport 等于 Viewport.full。
    """
    import numpy as np
    if not isinstance(frame, np.ndarray) or frame.ndim not in (2, 3) or frame.dtype != np.uint8:
        return None, '画面不是 8 位图像，无法判断有效画面'
    h, w = frame.shape[:2]
    if h == 0 or w == 0:
        return None, '画面为空，无法判断有效画面'
    rgb = frame if frame.ndim == 2 else frame[..., :3]
    top = _edge_run(rgb, 0, False)
    if top == h:
        return None, '整帧接近全黑，无法判断有效画面'

    def bright(part, step=1):
        """亮于 BAR_LEVEL 的像素占比；整块画面按 4 像素间隔抽样，只作统计。"""
        part = part[::step, ::step]
        lit = part > BAR_LEVEL
        return float((lit.any(axis=2) if lit.ndim == 3 else lit).mean()) if part.size else 0.0

    runs = {'上': top, '下': _edge_run(rgb, 0, True),
            '左': _edge_run(rgb, 1, False), '右': _edge_run(rgb, 1, True)}
    runs = {k: (v if v >= BAR_MIN_PX else 0) for k, v in runs.items()}
    for a, b in (('上', '下'), ('左', '右')):
        if abs(runs[a] - runs[b]) > BAR_SYMMETRY_PX:
            return None, f'{a}侧暗带 {runs[a]} 与{b}侧 {runs[b]} 不对称，可能是暗场内容，无法判断有效画面'
    x, y = runs['左'], runs['上']
    aw, ah = w - runs['左'] - runs['右'], h - runs['上'] - runs['下']
    if aw <= 0 or ah <= 0:
        return None, '暗带占满画面，无法判断有效画面'
    area = (x, y, aw, ah)
    if area == (0, 0, w, h):
        if bright(rgb, 4) < CONTENT_MIN_BRIGHT:
            return None, '画面过暗，无法判断有效画面'
        return area, None
    if not _aspect_16_9(aw, ah):
        return None, f'去掉暗带后为 {aw}×{ah}，不是 16:9，可能是过场黑边或暗场，无法判断有效画面'
    inner = rgb[y:y + ah, x:x + aw]
    if bright(inner, 4) < CONTENT_MIN_BRIGHT:
        return None, '有效画面过暗，无法判断有效画面'
    band = EDGE_BAND_PX
    edges = []
    if y:
        edges += [inner[:band], inner[-band:]]
    if x:
        edges += [inner[:, :band], inner[:, -band:]]
    for edge in edges:
        if bright(edge) < EDGE_MIN_BRIGHT:
            return None, '暗带内侧的画面过暗，边界不可靠，无法判断有效画面'
    return area, None
