"""大世界自定义路线格式、校验、连续性检查与本地存取（#388）。

只保存可复用的静态路线数据（坐标、版本、资源标识、轨迹段与受支持停靠点），与个人运行进度分开，
不记录原始键鼠序列，不内嵌底图图片或本机路径。

坐标系与楼层对齐 #188（geo.py / locate.py / pack.py）：
- 地图像素 (u, v)：原点在有图区域左上角，u 向右、v 向下，连续浮点。
- 方向角 heading：度，地图正上方为 0，顺时针增加，范围 [0, 360)。
- 楼层 floor：首版仅支持地面层 'ground'（与 locate.GROUND 一致）。
- 路线只引用资源标识 resource_id 与坐标版本 coord_version，供 #389 校验和 #190 消费。
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import json
from math import acos, hypot, isfinite
import os
from pathlib import Path
import re
import tempfile

ROUTE_SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = (1,)
COORD_SYSTEM_MAP_PX = 'map_px'
GROUND_FLOOR = 'ground'
DEFAULT_COORD_VERSION = '20261218_222436'  # 与 #188 pack.SUPPORTED_VERSION 保持一致，避免顶层拉入 pack/geo
DEFAULT_CONNECT_TOLERANCE_PX = 12.0
DEFAULT_MAX_STEP_PX = 24.0
DEFAULT_STOP_ATTACH_TOLERANCE_PX = 16.0

MAX_ROUTE_BYTES = 4 * 1024 * 1024
MAX_SEGMENTS = 256
MAX_POINTS_PER_SEGMENT = 20_000
MAX_STOPS = 512

SUPPORTED_STOP_ACTIONS = ('waypoint', 'chest_interact', 'pause', 'observe')
STOP_ACTION_LABELS = {
    'waypoint': '途径点',
    'chest_interact': '开箱交互点',
    'pause': '驻停确认',
    'observe': '观察核对',
}

# 禁止混入路线文件的个人运行进度、账号隐私与原始键鼠序列字段。
FORBIDDEN_PROGRESS_KEYS = frozenset({
    'progress', 'run_progress', 'completed_stops', 'visited_stops',
    'last_run_at', 'resume_index', 'player_uid', 'uid', 'account',
})
FORBIDDEN_RAW_INPUT_KEYS = frozenset({
    'raw_inputs', 'key_events', 'mouse_events', 'macro', 'key_sequence', 'inputs',
})
FORBIDDEN_MAP_ASSET_KEYS = frozenset({
    'tiles', 'image_base64', 'ground_png',
})
_FORBIDDEN_KEYS = FORBIDDEN_PROGRESS_KEYS | FORBIDDEN_RAW_INPUT_KEYS | FORBIDDEN_MAP_ASSET_KEYS

_LOCAL_PATH_PATTERNS = (
    re.compile(r'(?:^|[\s"\'])[A-Za-z]:[\\/]'),
    re.compile(r'\\\\[^\\]+\\'),
    re.compile(r'(?:^|[\s"\'])/(?:Users|home|root|etc|var|tmp)/', re.I),
)
_WINDOWS_RESERVED = frozenset({
    'con', 'prn', 'aux', 'nul',
    *(f'com{i}' for i in range(1, 10)),
    *(f'lpt{i}' for i in range(1, 10)),
})
_SAFE_SLUG = re.compile(r'^[A-Za-z0-9._\-\u4e00-\u9fff]+$')


class RouteError(ValueError):
    """路线读取、校验或保存失败。

    code:
    - missing: 路线文件不存在
    - version: 路线格式版本不兼容
    - invalid: 字段缺失、数值非法、停靠点动作不受支持或混入禁止字段
    - unsafe: 路径越界、非法文件名或包含本机绝对路径
    - unreadable: 文件系统读写失败（不含本机绝对路径）
    """

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _finite_float(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RouteError('invalid', f'{what} 须为有限数值')
    number = float(value)
    if not isfinite(number):
        raise RouteError('invalid', f'{what} 须为有限数值')
    return number


def _non_negative_int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RouteError('invalid', f'{what} 须为非负整数')
    return value


def _normalize_heading(value, what: str = '方向角') -> float | None:
    if value is None:
        return None
    return _finite_float(value, what) % 360.0


def _clean_text(value, what: str, *, required: bool = False, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise RouteError('invalid', f'{what} 须为字符串')
    text = value.strip()
    if required and not text:
        raise RouteError('invalid', f'{what} 不能为空')
    if len(text) > max_len:
        raise RouteError('invalid', f'{what} 超过长度上限（{max_len}）')
    if any(ord(ch) < 32 and ch not in ('\t', '\n', '\r') for ch in text):
        raise RouteError('invalid', f'{what} 包含非法控制字符')
    for pattern in _LOCAL_PATH_PATTERNS:
        if pattern.search(text):
            raise RouteError('unsafe', f'{what} 不得包含本机绝对路径')
    return text


def _clean_identifier(value, what: str, *, max_len: int = 128) -> str:
    text = _clean_text(value, what, required=True, max_len=max_len)
    if '..' in text or '\\' in text or any(ch in text for ch in ('\n', '\r', '\t')):
        raise RouteError('unsafe', f'{what} 包含不允许的路径或控制字符')
    if text.startswith('/') or text.endswith('/'):
        raise RouteError('unsafe', f'{what} 不能以斜杠开头或结尾')
    return text


def _unique_keys(pairs):
    seen = set()
    out = {}
    for key, val in pairs:
        if key in seen:
            raise RouteError('invalid', f'JSON 存在重复键：{key}')
        seen.add(key)
        out[key] = val
    return out


def _check_forbidden_keys(mapping: dict, where: str):
    for key in mapping:
        low = str(key).casefold()
        if low in FORBIDDEN_PROGRESS_KEYS:
            raise RouteError('invalid', f'{where} 不得包含个人运行进度或账号字段：{key}')
        if low in FORBIDDEN_RAW_INPUT_KEYS:
            raise RouteError('invalid', f'{where} 不得包含原始键鼠序列字段：{key}')
        if low in FORBIDDEN_MAP_ASSET_KEYS:
            raise RouteError('invalid', f'{where} 只允许引用地图资源标识，不得内嵌底图数据：{key}')


@dataclass(frozen=True)
class MapResourceRef:
    """路线引用的地图与定位资源标识（对齐 #188 / #389，不含底图与本机路径）。"""
    resource_id: str
    coord_version: str = DEFAULT_COORD_VERSION
    region_id: str = 'default_region'
    floor: str = GROUND_FLOOR
    map_id: str = 'main'
    coord_system: str = COORD_SYSTEM_MAP_PX
    units_per_px: float | None = None

    def __post_init__(self):
        object.__setattr__(self, 'resource_id', _clean_identifier(self.resource_id, '资源标识 resource_id'))
        object.__setattr__(self, 'coord_version', _clean_identifier(self.coord_version, '坐标版本 coord_version'))
        object.__setattr__(self, 'region_id', _clean_identifier(self.region_id, '区域标识 region_id'))
        object.__setattr__(self, 'floor', _clean_identifier(self.floor, '楼层 floor'))
        object.__setattr__(self, 'map_id', _clean_identifier(self.map_id, '地图标识 map_id'))
        object.__setattr__(self, 'coord_system', _clean_identifier(self.coord_system, '坐标系 coord_system'))
        if self.units_per_px is not None:
            units = _finite_float(self.units_per_px, '比例 units_per_px')
            if units <= 0:
                raise RouteError('invalid', '比例 units_per_px 须为正数')
            object.__setattr__(self, 'units_per_px', units)

    def to_dict(self) -> dict:
        out = {
            'resource_id': self.resource_id,
            'coord_version': self.coord_version,
            'coord_system': self.coord_system,
            'map_id': self.map_id,
            'region_id': self.region_id,
            'floor': self.floor,
        }
        if self.units_per_px is not None:
            out['units_per_px'] = self.units_per_px
        return out

    @classmethod
    def from_dict(cls, data: dict) -> 'MapResourceRef':
        if not isinstance(data, dict):
            raise RouteError('invalid', '路线文件缺少地图资源引用 resource')
        _check_forbidden_keys(data, 'resource')
        for required in ('resource_id', 'coord_version', 'region_id'):
            if required not in data:
                raise RouteError('invalid', f'resource 缺少必填字段：{required}')
        return cls(
            resource_id=data['resource_id'],
            coord_version=data['coord_version'],
            region_id=data['region_id'],
            floor=data.get('floor', GROUND_FLOOR),
            map_id=data.get('map_id', 'main'),
            coord_system=data.get('coord_system', COORD_SYSTEM_MAP_PX),
            units_per_px=data.get('units_per_px'),
        )


@dataclass(frozen=True)
class RoutePoint:
    """轨迹上的单个定位采样点（地图像素坐标）。"""
    u: float
    v: float
    heading: float | None = None
    stamp: float | None = None
    confidence: float = 1.0
    epoch: int = 0
    world_pos: tuple[float, float] | None = None

    def __post_init__(self):
        u = _finite_float(self.u, 'u 坐标')
        v = _finite_float(self.v, 'v 坐标')
        heading = _normalize_heading(self.heading, '方向角 heading')
        stamp = None if self.stamp is None else _finite_float(self.stamp, '时间戳 stamp')
        if stamp is not None and stamp < 0:
            raise RouteError('invalid', '时间戳 stamp 不能为负数')
        conf = _finite_float(self.confidence, '可信度 confidence')
        if not 0.0 <= conf <= 1.0:
            raise RouteError('invalid', '可信度 confidence 须在 0 到 1 之间')
        epoch = _non_negative_int(self.epoch, '定位轮次 epoch')
        world = None
        if self.world_pos is not None:
            if not isinstance(self.world_pos, (tuple, list)) or len(self.world_pos) != 2:
                raise RouteError('invalid', '世界坐标 world_pos 须为二元组 (x, y)')
            world = (_finite_float(self.world_pos[0], '世界 X'), _finite_float(self.world_pos[1], '世界 Y'))
        object.__setattr__(self, 'u', u)
        object.__setattr__(self, 'v', v)
        object.__setattr__(self, 'heading', heading)
        object.__setattr__(self, 'stamp', stamp)
        object.__setattr__(self, 'confidence', conf)
        object.__setattr__(self, 'epoch', epoch)
        object.__setattr__(self, 'world_pos', world)

    @property
    def xy(self) -> tuple[float, float]:
        return (self.u, self.v)


@dataclass(frozen=True)
class RouteStop:
    """停靠点：只记录坐标和受支持的动作，不记录原始键鼠序列。"""
    stop_id: str
    name: str
    action: str
    u: float
    v: float
    segment_id: str | None = None
    point_index: int | None = None
    heading: float | None = None
    note: str = ''

    def __post_init__(self):
        stop_id = _clean_identifier(self.stop_id, '停靠点标识 stop_id')
        name = _clean_text(self.name, '停靠点名称', required=True, max_len=80)
        if self.action not in SUPPORTED_STOP_ACTIONS:
            raise RouteError(
                'invalid',
                f'不支持的停靠点动作：{self.action!r}（仅支持 {", ".join(SUPPORTED_STOP_ACTIONS)}）',
            )
        u = _finite_float(self.u, '停靠点 u 坐标')
        v = _finite_float(self.v, '停靠点 v 坐标')
        seg_id = None if self.segment_id is None else _clean_identifier(self.segment_id, '关联段标识 segment_id')
        p_idx = None if self.point_index is None else _non_negative_int(self.point_index, '关联点序号 point_index')
        heading = _normalize_heading(self.heading, '停靠点方向角')
        note = _clean_text(self.note, '停靠点备注', required=False, max_len=200)
        object.__setattr__(self, 'stop_id', stop_id)
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'u', u)
        object.__setattr__(self, 'v', v)
        object.__setattr__(self, 'segment_id', seg_id)
        object.__setattr__(self, 'point_index', p_idx)
        object.__setattr__(self, 'heading', heading)
        object.__setattr__(self, 'note', note)


@dataclass(frozen=True)
class RouteSegment:
    """按顺序记录的一段轨迹。"""
    segment_id: str
    points: tuple[RoutePoint, ...]
    name: str = ''
    interrupted: bool = False
    interrupt_reason: str = ''
    recorded_from_epoch: int | None = None

    def __post_init__(self):
        seg_id = _clean_identifier(self.segment_id, '轨迹段标识 segment_id')
        pts = tuple(self.points)
        if len(pts) > MAX_POINTS_PER_SEGMENT:
            raise RouteError('invalid', f'轨迹段 {seg_id} 点数超过上限（{MAX_POINTS_PER_SEGMENT}）')
        if not all(isinstance(p, RoutePoint) for p in pts):
            raise RouteError('invalid', f'轨迹段 {seg_id} 包含无效轨迹点')
        name = _clean_text(self.name, '轨迹段名称', required=False, max_len=80)
        if not isinstance(self.interrupted, bool):
            raise RouteError('invalid', 'interrupted 须为布尔值')
        reason = _clean_text(self.interrupt_reason, '中断原因', required=False, max_len=120)
        epoch = None if self.recorded_from_epoch is None else _non_negative_int(
            self.recorded_from_epoch, '起始定位轮次 recorded_from_epoch'
        )
        object.__setattr__(self, 'segment_id', seg_id)
        object.__setattr__(self, 'points', pts)
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'interrupt_reason', reason)
        object.__setattr__(self, 'recorded_from_epoch', epoch)

    @property
    def start_point(self) -> RoutePoint | None:
        return self.points[0] if self.points else None

    @property
    def end_point(self) -> RoutePoint | None:
        return self.points[-1] if self.points else None

    @property
    def length_px(self) -> float:
        return sum(point_distance(a, b) for a, b in zip(self.points, self.points[1:]))


@dataclass(frozen=True)
class RouteLink:
    """起点与首段、相邻段之间，或段内检测到的连接/断口信息。"""
    kind: str  # 'start_to_segment' | 'segment_to_segment' | 'internal_gap'
    from_segment_id: str | None
    to_segment_id: str
    from_point: tuple[float, float]
    to_point: tuple[float, float]
    gap_px: float
    connected: bool
    reason: str
    point_index: int | None = None


@dataclass(frozen=True)
class RouteDiagnostic:
    """路线格式、版本、资源或连续性诊断条目。"""
    code: str
    severity: str  # 'error' | 'warning'
    message: str
    segment_id: str | None = None


@dataclass(frozen=True)
class Route:
    """单区域、同一地面楼层的自定义路线。"""
    name: str
    resource: MapResourceRef
    start: RoutePoint
    segments: tuple[RouteSegment, ...] = ()
    stops: tuple[RouteStop, ...] = ()
    route_id: str = 'route_1'
    schema_version: int = ROUTE_SCHEMA_VERSION
    connect_tolerance_px: float = DEFAULT_CONNECT_TOLERANCE_PX
    max_step_px: float = DEFAULT_MAX_STEP_PX
    note: str = ''

    def __post_init__(self):
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version <= 0:
            raise RouteError('invalid', 'schema_version 须为正整数')
        route_id = _clean_identifier(self.route_id, '路线标识 route_id')
        name = _clean_text(self.name, '路线名称', required=True, max_len=100)
        if not isinstance(self.resource, MapResourceRef):
            raise RouteError('invalid', '缺少有效的地图资源引用 resource')
        if not isinstance(self.start, RoutePoint):
            raise RouteError('invalid', '缺少有效的起点 start')
        segments = tuple(self.segments)
        if len(segments) > MAX_SEGMENTS:
            raise RouteError('invalid', f'轨迹段数超过上限（{MAX_SEGMENTS}）')
        if not all(isinstance(s, RouteSegment) for s in segments):
            raise RouteError('invalid', 'segments 包含无效轨迹段')
        seg_ids = [s.segment_id for s in segments]
        if len(set(seg_ids)) != len(seg_ids):
            raise RouteError('invalid', '存在重复的轨迹段标识 segment_id')
        stops = tuple(self.stops)
        if len(stops) > MAX_STOPS:
            raise RouteError('invalid', f'停靠点数超过上限（{MAX_STOPS}）')
        if not all(isinstance(st, RouteStop) for st in stops):
            raise RouteError('invalid', 'stops 包含无效停靠点')
        stop_ids = [st.stop_id for st in stops]
        if len(set(stop_ids)) != len(stop_ids):
            raise RouteError('invalid', '存在重复的停靠点标识 stop_id')
        tol = _finite_float(self.connect_tolerance_px, '连接容差 connect_tolerance_px')
        max_step = _finite_float(self.max_step_px, '最大步长 max_step_px')
        if tol <= 0 or max_step <= 0:
            raise RouteError('invalid', '连接容差和最大步长须为正数')
        note = _clean_text(self.note, '路线备注', required=False, max_len=300)
        object.__setattr__(self, 'route_id', route_id)
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'segments', segments)
        object.__setattr__(self, 'stops', stops)
        object.__setattr__(self, 'connect_tolerance_px', tol)
        object.__setattr__(self, 'max_step_px', max_step)
        object.__setattr__(self, 'note', note)

    @property
    def end_point(self) -> RoutePoint:
        for seg in reversed(self.segments):
            if seg.points:
                return seg.points[-1]
        return self.start

    @property
    def total_points(self) -> int:
        return sum(len(s.points) for s in self.segments)

    @property
    def total_length_px(self) -> float:
        return sum(s.length_px for s in self.segments)

    def segment_index(self, segment_id: str) -> int:
        for idx, seg in enumerate(self.segments):
            if seg.segment_id == segment_id:
                return idx
        raise RouteError('invalid', f'找不到轨迹段：{segment_id}')


def point_distance(a: RoutePoint | tuple[float, float], b: RoutePoint | tuple[float, float]) -> float:
    ax, ay = (a.u, a.v) if isinstance(a, RoutePoint) else a
    bx, by = (b.u, b.v) if isinstance(b, RoutePoint) else b
    return hypot(bx - ax, by - ay)


def segment_has_backtrack(segment: RouteSegment, *, min_leg_px: float = 4.0, angle_threshold_deg: float = 135.0) -> bool:
    """检查轨迹段内是否包含明显折返（相邻有效移动方向夹角超过阈值）。"""
    vectors = []
    for a, b in zip(segment.points, segment.points[1:]):
        dx, dy = b.u - a.u, b.v - a.v
        length = hypot(dx, dy)
        if length >= min_leg_px:
            vectors.append((dx / length, dy / length))
    for (x1, y1), (x2, y2) in zip(vectors, vectors[1:]):
        dot = max(-1.0, min(1.0, x1 * x2 + y1 * y2))
        deg = acos(dot) * 180.0 / 3.141592653589793
        if deg >= angle_threshold_deg:
            return True
    return False


def route_has_backtrack(route: Route, *, min_leg_px: float = 4.0, angle_threshold_deg: float = 135.0) -> bool:
    """检查整条路线（段内或跨段）是否包含折返。"""
    if any(segment_has_backtrack(seg, min_leg_px=min_leg_px, angle_threshold_deg=angle_threshold_deg)
           for seg in route.segments):
        return True
    merged = [pt for seg in route.segments for pt in seg.points]
    if len(merged) < 3:
        return False
    return segment_has_backtrack(RouteSegment('merged_check', tuple(merged)),
                                 min_leg_px=min_leg_px, angle_threshold_deg=angle_threshold_deg)


def check_continuity(route: Route) -> tuple[RouteLink, ...]:
    """核对起点到首段、每段内部步长/轮次以及相邻段之间的连接。

    绝不把超过容差或定位中断产生的缺口视为可走连接。
    """
    links: list[RouteLink] = []
    if not route.segments:
        return ()

    first = route.segments[0]
    if first.points:
        gap = point_distance(route.start, first.points[0])
        ok = gap <= route.connect_tolerance_px
        links.append(RouteLink(
            kind='start_to_segment',
            from_segment_id=None,
            to_segment_id=first.segment_id,
            from_point=route.start.xy,
            to_point=first.points[0].xy,
            gap_px=round(gap, 3),
            connected=ok,
            reason='ok' if ok else 'start_disconnected',
        ))

    for seg in route.segments:
        for idx, (a, b) in enumerate(zip(seg.points, seg.points[1:])):
            step = point_distance(a, b)
            if step > route.max_step_px:
                links.append(RouteLink(
                    kind='internal_gap',
                    from_segment_id=seg.segment_id,
                    to_segment_id=seg.segment_id,
                    from_point=a.xy,
                    to_point=b.xy,
                    gap_px=round(step, 3),
                    connected=False,
                    reason='internal_gap',
                    point_index=idx,
                ))
            elif a.epoch != b.epoch and step > route.connect_tolerance_px:
                links.append(RouteLink(
                    kind='internal_gap',
                    from_segment_id=seg.segment_id,
                    to_segment_id=seg.segment_id,
                    from_point=a.xy,
                    to_point=b.xy,
                    gap_px=round(step, 3),
                    connected=False,
                    reason='epoch_changed_across_gap',
                    point_index=idx,
                ))

    for prev_seg, next_seg in zip(route.segments, route.segments[1:]):
        if not prev_seg.points or not next_seg.points:
            continue
        gap = point_distance(prev_seg.points[-1], next_seg.points[0])
        if gap > route.connect_tolerance_px:
            links.append(RouteLink(
                kind='segment_to_segment',
                from_segment_id=prev_seg.segment_id,
                to_segment_id=next_seg.segment_id,
                from_point=prev_seg.points[-1].xy,
                to_point=next_seg.points[0].xy,
                gap_px=round(gap, 3),
                connected=False,
                reason='segment_disconnected',
            ))
        elif prev_seg.interrupted:
            links.append(RouteLink(
                kind='segment_to_segment',
                from_segment_id=prev_seg.segment_id,
                to_segment_id=next_seg.segment_id,
                from_point=prev_seg.points[-1].xy,
                to_point=next_seg.points[0].xy,
                gap_px=round(gap, 3),
                connected=False,
                reason='segment_interrupted',
            ))
        else:
            links.append(RouteLink(
                kind='segment_to_segment',
                from_segment_id=prev_seg.segment_id,
                to_segment_id=next_seg.segment_id,
                from_point=prev_seg.points[-1].xy,
                to_point=next_seg.points[0].xy,
                gap_px=round(gap, 3),
                connected=True,
                reason='ok',
            ))

    return tuple(links)


def diagnose_route(
    route: Route,
    *,
    expected_coord_version: str | None = None,
    expected_resource_id: str | None = None,
    expected_region_id: str | None = None,
    expected_units_per_px: float | None = None,
    expected_map_id: str | None = None,
) -> tuple[RouteDiagnostic, ...]:
    """返回路线的全部格式、兼容性和连续性诊断。"""
    diags: list[RouteDiagnostic] = []

    if route.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        diags.append(RouteDiagnostic(
            'schema_version', 'error',
            f'路线格式版本为 v{route.schema_version}，当前仅支持 v{ROUTE_SCHEMA_VERSION}',
        ))

    if route.resource.floor != GROUND_FLOOR:
        diags.append(RouteDiagnostic(
            'floor_unsupported', 'error',
            f'首版仅支持地面楼层（{GROUND_FLOOR}），当前路线楼层为 {route.resource.floor}',
        ))

    if route.resource.coord_system != COORD_SYSTEM_MAP_PX:
        diags.append(RouteDiagnostic(
            'coord_system', 'error',
            f'不支持的坐标系：{route.resource.coord_system}（当前仅支持 {COORD_SYSTEM_MAP_PX}）',
        ))

    if expected_resource_id is not None and route.resource.resource_id != expected_resource_id:
        diags.append(RouteDiagnostic(
            'resource_mismatch', 'error',
            f'定位资源标识不匹配：路线引用 {route.resource.resource_id}，当前加载的是 {expected_resource_id}',
        ))

    if expected_coord_version is not None and route.resource.coord_version != expected_coord_version:
        diags.append(RouteDiagnostic(
            'coord_version', 'error',
            f'坐标版本不匹配：路线为 {route.resource.coord_version}，当前环境为 {expected_coord_version}',
        ))

    if expected_map_id is not None and route.resource.map_id != expected_map_id:
        diags.append(RouteDiagnostic(
            'map_mismatch', 'error',
            f'地图标识不匹配：路线属于 {route.resource.map_id}，当前地图为 {expected_map_id}',
        ))

    if (expected_units_per_px is not None and route.resource.units_per_px is not None
            and abs(route.resource.units_per_px - expected_units_per_px) / expected_units_per_px > 1e-4):
        diags.append(RouteDiagnostic(
            'scale_mismatch', 'error',
            f'坐标比例不匹配：路线为 {route.resource.units_per_px}，当前资源为 {expected_units_per_px}',
        ))

    if expected_region_id is not None and route.resource.region_id != expected_region_id:
        diags.append(RouteDiagnostic(
            'region_mismatch', 'error',
            f'区域不匹配：路线属于 {route.resource.region_id}，当前区域为 {expected_region_id}',
        ))

    if not route.segments:
        diags.append(RouteDiagnostic('empty_route', 'error', '路线还没有任何轨迹段'))
        return tuple(diags)

    seg_map = {seg.segment_id: seg for seg in route.segments}
    for seg in route.segments:
        if len(seg.points) < 2:
            diags.append(RouteDiagnostic(
                'segment_too_short', 'error',
                f'轨迹段 {seg.name or seg.segment_id} 点数不足 2 个，无法构成可走轨迹',
                seg.segment_id,
            ))
        if seg.interrupted:
            reason = f'（{seg.interrupt_reason}）' if seg.interrupt_reason else ''
            diags.append(RouteDiagnostic(
                'segment_interrupted', 'error',
                f'轨迹段 {seg.name or seg.segment_id} 因定位中断未完成{reason}，需重录后方可使用',
                seg.segment_id,
            ))

    for link in check_continuity(route):
        if link.connected:
            continue
        if link.kind == 'start_to_segment':
            diags.append(RouteDiagnostic(
                'start_disconnected', 'error',
                f'起点与首段 {link.to_segment_id} 断开 {link.gap_px:.1f} px（容差 {route.connect_tolerance_px:.1f} px）',
                link.to_segment_id,
            ))
        elif link.kind == 'internal_gap':
            kind_desc = '定位轮次切换且存在跳变' if link.reason == 'epoch_changed_across_gap' else '单步距离超限'
            diags.append(RouteDiagnostic(
                'internal_gap', 'error',
                f'轨迹段 {link.to_segment_id} 第 {link.point_index} 步存在缺口（{kind_desc}，{link.gap_px:.1f} px），不可直线跨越',
                link.to_segment_id,
            ))
        elif link.reason == 'segment_interrupted':
            diags.append(RouteDiagnostic(
                'segment_disconnected', 'error',
                f'轨迹段 {link.from_segment_id} 曾定位中断，与后段 {link.to_segment_id} 之间不可视为连续可走路线',
                link.from_segment_id,
            ))
        else:
            diags.append(RouteDiagnostic(
                'segment_disconnected', 'error',
                f'轨迹段 {link.from_segment_id} 与 {link.to_segment_id} 之间断开 {link.gap_px:.1f} px，不可直线连接',
                link.to_segment_id,
            ))

    for stop in route.stops:
        if stop.segment_id is not None:
            seg = seg_map.get(stop.segment_id)
            if seg is None or not seg.points:
                diags.append(RouteDiagnostic(
                    'stop_detached', 'warning',
                    f'停靠点「{stop.name}」引用的轨迹段 {stop.segment_id} 不存在或为空',
                    stop.segment_id,
                ))
            else:
                nearest = min(point_distance((stop.u, stop.v), p) for p in seg.points)
                if nearest > max(route.connect_tolerance_px, DEFAULT_STOP_ATTACH_TOLERANCE_PX):
                    diags.append(RouteDiagnostic(
                        'stop_detached', 'warning',
                        f'停靠点「{stop.name}」偏离关联段 {seg.name or seg.segment_id}（{nearest:.1f} px），请核对位置',
                        seg.segment_id,
                    ))

    return tuple(diags)


def is_traversable(
    route: Route,
    *,
    expected_coord_version: str | None = None,
    expected_resource_id: str | None = None,
    expected_region_id: str | None = None,
    expected_units_per_px: float | None = None,
    expected_map_id: str | None = None,
) -> bool:
    """路线是否完整、连续且与当前地图资源版本兼容（不代表授权移动，仅作离线可走性门禁）。"""
    diags = diagnose_route(
        route,
        expected_coord_version=expected_coord_version,
        expected_resource_id=expected_resource_id,
        expected_region_id=expected_region_id,
        expected_units_per_px=expected_units_per_px,
        expected_map_id=expected_map_id,
    )
    return not any(d.severity == 'error' for d in diags)


def append_segment(
    route: Route,
    segment: RouteSegment,
) -> tuple[Route, tuple[RouteLink, ...], tuple[RouteDiagnostic, ...]]:
    """追加下一段轨迹，并返回最新的连接状态与诊断。"""
    updated = replace(route, segments=(*route.segments, segment))
    return updated, check_continuity(updated), diagnose_route(updated)


def replace_segment(
    route: Route,
    index: int,
    new_segment: RouteSegment,
) -> tuple[Route, tuple[RouteLink, ...], tuple[RouteDiagnostic, ...]]:
    """单段重录替换指定序号的轨迹段，并复核前后连接及关联停靠点。"""
    if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(route.segments):
        raise RouteError('invalid', f'轨迹段序号越界：{index}')
    segments = list(route.segments)
    old_id = segments[index].segment_id
    segments[index] = new_segment
    updated_stops = []
    for stop in route.stops:
        if stop.segment_id == old_id:
            if new_segment.points:
                nearest_idx = min(
                    range(len(new_segment.points)),
                    key=lambda i: point_distance((stop.u, stop.v), new_segment.points[i]),
                )
                updated_stops.append(replace(stop, segment_id=new_segment.segment_id, point_index=nearest_idx))
            else:
                updated_stops.append(replace(stop, segment_id=new_segment.segment_id, point_index=None))
        else:
            updated_stops.append(stop)
    updated = replace(route, segments=tuple(segments), stops=tuple(updated_stops))
    return updated, check_continuity(updated), diagnose_route(updated)


def upsert_stop(route: Route, stop: RouteStop) -> Route:
    """新增或按 stop_id 更新停靠点。"""
    stops = list(route.stops)
    for idx, existing in enumerate(stops):
        if existing.stop_id == stop.stop_id:
            stops[idx] = stop
            return replace(route, stops=tuple(stops))
    stops.append(stop)
    return replace(route, stops=tuple(stops))


def remove_stop(route: Route, stop_id: str) -> Route:
    """按 stop_id 删除停靠点。"""
    kept = tuple(s for s in route.stops if s.stop_id != stop_id)
    if len(kept) == len(route.stops):
        raise RouteError('invalid', f'找不到停靠点：{stop_id}')
    return replace(route, stops=kept)


def _point_to_dict(point: RoutePoint) -> dict:
    data = {'u': round(point.u, 4), 'v': round(point.v, 4)}
    if point.heading is not None:
        data['heading'] = round(point.heading, 3)
    if point.stamp is not None:
        data['stamp'] = round(point.stamp, 6)
    if point.confidence != 1.0:
        data['confidence'] = round(point.confidence, 4)
    if point.epoch:
        data['epoch'] = point.epoch
    if point.world_pos is not None:
        data['world_pos'] = [round(point.world_pos[0], 4), round(point.world_pos[1], 4)]
    return data


def _point_from_dict(data, what: str) -> RoutePoint:
    if not isinstance(data, dict):
        raise RouteError('invalid', f'{what} 须为对象')
    _check_forbidden_keys(data, what)
    if 'u' not in data or 'v' not in data:
        raise RouteError('invalid', f'{what} 缺少 u 或 v 坐标')
    world_pos = data.get('world_pos')
    if world_pos is not None:
        if not isinstance(world_pos, list) or len(world_pos) != 2:
            raise RouteError('invalid', f'{what}.world_pos 格式错误')
        world_pos = (world_pos[0], world_pos[1])
    return RoutePoint(
        u=data['u'],
        v=data['v'],
        heading=data.get('heading'),
        stamp=data.get('stamp'),
        confidence=data.get('confidence', 1.0),
        epoch=data.get('epoch', 0),
        world_pos=world_pos,
    )


def route_to_dict(route: Route) -> dict:
    """序列化为带版本与资源引用的纯数据字典（不含个人进度和本机路径）。"""
    resource = route.resource.to_dict()
    return {
        'schema_version': route.schema_version,
        'route_id': route.route_id,
        'name': route.name,
        'resource': resource,
        'start': _point_to_dict(route.start),
        'connect_tolerance_px': route.connect_tolerance_px,
        'max_step_px': route.max_step_px,
        'note': route.note,
        'segments': [
            {
                'segment_id': seg.segment_id,
                'name': seg.name,
                'interrupted': seg.interrupted,
                'interrupt_reason': seg.interrupt_reason,
                **({'recorded_from_epoch': seg.recorded_from_epoch} if seg.recorded_from_epoch is not None else {}),
                'points': [_point_to_dict(p) for p in seg.points],
            }
            for seg in route.segments
        ],
        'stops': [
            {
                'stop_id': st.stop_id,
                'name': st.name,
                'action': st.action,
                'u': round(st.u, 4),
                'v': round(st.v, 4),
                **({'segment_id': st.segment_id} if st.segment_id is not None else {}),
                **({'point_index': st.point_index} if st.point_index is not None else {}),
                **({'heading': round(st.heading, 3)} if st.heading is not None else {}),
                **({'note': st.note} if st.note else {}),
            }
            for st in route.stops
        ],
    }


def route_from_dict(data: dict) -> Route:
    """从字典解析并校验路线对象。格式版本不兼容时抛 RouteError('version', ...)。"""
    if not isinstance(data, dict):
        raise RouteError('invalid', '路线文件顶层须为 JSON 对象')
    _check_forbidden_keys(data, '路线文件')

    schema_version = data.get('schema_version')
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise RouteError('version', '路线文件缺少有效的格式版本号 schema_version')
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise RouteError(
            'version',
            f'路线格式版本为 v{schema_version}，当前仅支持 v{ROUTE_SCHEMA_VERSION}，请更新软件或转换格式',
        )

    resource = MapResourceRef.from_dict(data.get('resource'))

    start = _point_from_dict(data.get('start'), 'start')

    raw_segments = data.get('segments')
    if not isinstance(raw_segments, list):
        raise RouteError('invalid', 'segments 须为列表')
    segments = []
    for idx, seg_raw in enumerate(raw_segments):
        if not isinstance(seg_raw, dict):
            raise RouteError('invalid', f'segments[{idx}] 须为对象')
        _check_forbidden_keys(seg_raw, f'segments[{idx}]')
        pts_raw = seg_raw.get('points')
        if not isinstance(pts_raw, list):
            raise RouteError('invalid', f'segments[{idx}].points 须为列表')
        points = tuple(_point_from_dict(p, f'segments[{idx}].points[{pi}]') for pi, p in enumerate(pts_raw))
        segments.append(RouteSegment(
            segment_id=seg_raw.get('segment_id'),
            points=points,
            name=seg_raw.get('name', ''),
            interrupted=seg_raw.get('interrupted', False),
            interrupt_reason=seg_raw.get('interrupt_reason', ''),
            recorded_from_epoch=seg_raw.get('recorded_from_epoch'),
        ))

    raw_stops = data.get('stops', [])
    if not isinstance(raw_stops, list):
        raise RouteError('invalid', 'stops 须为列表')
    stops = []
    for idx, st_raw in enumerate(raw_stops):
        if not isinstance(st_raw, dict):
            raise RouteError('invalid', f'stops[{idx}] 须为对象')
        _check_forbidden_keys(st_raw, f'stops[{idx}]')
        for required in ('stop_id', 'name', 'action', 'u', 'v'):
            if required not in st_raw:
                raise RouteError('invalid', f'stops[{idx}] 缺少必填字段：{required}')
        stops.append(RouteStop(
            stop_id=st_raw['stop_id'],
            name=st_raw['name'],
            action=st_raw['action'],
            u=st_raw['u'],
            v=st_raw['v'],
            segment_id=st_raw.get('segment_id'),
            point_index=st_raw.get('point_index'),
            heading=st_raw.get('heading'),
            note=st_raw.get('note', ''),
        ))

    return Route(
        schema_version=schema_version,
        route_id=data.get('route_id'),
        name=data.get('name'),
        resource=resource,
        start=start,
        segments=tuple(segments),
        stops=tuple(stops),
        connect_tolerance_px=data.get('connect_tolerance_px', DEFAULT_CONNECT_TOLERANCE_PX),
        max_step_px=data.get('max_step_px', DEFAULT_MAX_STEP_PX),
        note=data.get('note', ''),
    )


def dumps_route(route: Route) -> str:
    return json.dumps(route_to_dict(route), ensure_ascii=False, indent=2) + '\n'


def loads_route(text: str) -> Route:
    if not isinstance(text, str):
        raise RouteError('invalid', '路线文本须为字符串')
    if len(text.encode('utf-8', errors='replace')) > MAX_ROUTE_BYTES:
        raise RouteError('invalid', '路线文件超过大小上限，已拒绝')
    try:
        data = json.loads(text, object_pairs_hook=_unique_keys)
    except RouteError:
        raise
    except (ValueError, RecursionError):
        raise RouteError('invalid', '路线文件不是有效的 JSON 格式') from None
    return route_from_dict(data)


@contextmanager
def _io_guard(what: str):
    try:
        yield
    except (OSError, RuntimeError):
        raise RouteError('unreadable', f'{what} 读写失败，请检查权限与磁盘状态') from None


def _safe_filename(name: str) -> str:
    if not isinstance(name, str):
        raise RouteError('unsafe', '文件名须为字符串')
    stem = name.strip()
    if stem.lower().endswith('.json'):
        stem = stem[:-5]
    if not stem or len(stem) > 80:
        raise RouteError('unsafe', '路线文件名不能为空且不得超过 80 个字符')
    if '/' in stem or '\\' in stem or '..' in stem or ':' in stem or not _SAFE_SLUG.fullmatch(stem):
        raise RouteError('unsafe', '路线文件名包含非法字符，仅允许中英文、数字、点、下划线和连字符')
    if stem.casefold() in _WINDOWS_RESERVED or stem in ('.', '..'):
        raise RouteError('unsafe', '路线文件名使用了系统保留名称')
    return f'{stem}.json'


class RouteStore:
    """路线文件的本地目录存取，仅保存静态路线 JSON，与个人运行进度完全隔离。"""

    def __init__(self, root: Path | str | None = None):
        default = Path(__file__).resolve().parents[4] / 'configs' / 'routes'
        self.root = Path(default if root is None else root)

    def _ensure_root(self) -> Path:
        with _io_guard('路线目录'):
            self.root.mkdir(parents=True, exist_ok=True)
            return self.root.resolve()

    def _resolve_file(self, filename: str, *, create_root: bool = False) -> Path:
        safe = _safe_filename(filename)
        root = self._ensure_root() if create_root else self.root.resolve()
        target = root / safe
        with _io_guard(f'路线文件 {safe}'):
            inside = target.resolve().is_relative_to(root)
        if not inside:
            raise RouteError('unsafe', f'路线文件 {safe} 指向目录之外，已拒绝')
        return target

    def list_files(self) -> tuple[str, ...]:
        if not self.root.exists():
            return ()
        with _io_guard('路线目录'):
            root = self.root.resolve()
            names = sorted(
                entry.name
                for entry in os.scandir(root)
                if entry.is_file(follow_symlinks=False) and entry.name.lower().endswith('.json')
            )
        return tuple(names)

    def save(self, route: Route, filename: str | None = None, *, overwrite: bool = True) -> str:
        name = filename or route.route_id
        target = self._resolve_file(name, create_root=True)
        if not overwrite and target.exists():
            raise RouteError('invalid', f'路线文件 {target.name} 已存在，请换一个名称另存')
        payload = dumps_route(route).encode('utf-8')
        if len(payload) > MAX_ROUTE_BYTES:
            raise RouteError('invalid', '路线文件超过大小上限，已拒绝保存')
        with _io_guard(f'路线文件 {target.name}'):
            fd, tmp_name = tempfile.mkstemp(prefix='.route_', suffix='.tmp', dir=str(target.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                os.replace(tmp_path, target)
            except BaseException:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        return target.name

    def save_as(self, route: Route, filename: str) -> str:
        return self.save(route, filename, overwrite=False)

    def load(self, filename: str) -> Route:
        if not self.root.exists():
            raise RouteError('missing', '找不到指定的路线文件')
        target = self._resolve_file(filename, create_root=False)
        with _io_guard(f'路线文件 {target.name}'):
            if not target.exists():
                raise RouteError('missing', f'找不到路线文件 {target.name}')
            if target.is_symlink() or not target.is_file():
                raise RouteError('unsafe', f'路线文件 {target.name} 不是普通文件，已拒绝')
            with target.open('rb') as stream:
                raw = stream.read(MAX_ROUTE_BYTES + 1)
        if len(raw) > MAX_ROUTE_BYTES:
            raise RouteError('invalid', f'路线文件 {target.name} 超过大小上限，已拒绝')
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise RouteError('invalid', f'路线文件 {target.name} 不是有效的 UTF-8 文本') from None
        return loads_route(text)

    def delete(self, filename: str) -> None:
        if not self.root.exists():
            raise RouteError('missing', '找不到指定的路线文件')
        target = self._resolve_file(filename, create_root=False)
        with _io_guard(f'路线文件 {target.name}'):
            if not target.exists():
                raise RouteError('missing', f'找不到路线文件 {target.name}')
            target.unlink()
