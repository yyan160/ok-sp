"""大世界地图定位资源的清单、校验、加载与本机管理（#389）。

职责边界：
- 本模块只负责地图定位资源的来源标识、版本、坐标参数、完整性校验、安全加载、本机导入/回退/移除，
  以及路线资源引用兼容性核对。
- 定位算法归 #188（locate.py / replay.py），路线录制与编辑归 #388，路线执行归 #190，工坊分发归 #387。
- 旅馆没有小地图，不依赖本模块；未安装地图资源时，其他所有日常与玩法任务照常运行。
- 禁止写死开发机路径；未获许可的游戏底图、解包表、第三方点位和个人路径不得入库或随包分发。
"""
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from math import hypot, isfinite
import os
from pathlib import Path
import re
import shutil
import statistics
import struct
import tempfile
import zlib

from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.exploration import pack as dev_pack
from src.daily_flow.modules.exploration.route import (
    FORBIDDEN_MAP_ASSET_KEYS,
    MapResourceRef,
    Route,
    RouteError,
    diagnose_route,
    route_from_dict,
)

RESOURCE_MANIFEST_VERSION = 1
SUPPORTED_MANIFEST_VERSIONS = (1,)
COORD_SYSTEM_MAP_PX = 'map_px'
GROUND_FLOOR = 'ground'
DEFAULT_COORD_VERSION = dev_pack.SUPPORTED_VERSION
RESOURCE_REF_FIELDS = frozenset({
    'resource_id',
    'coord_version',
    'coord_system',
    'map_id',
    'region_id',
    'floor',
    'units_per_px',
})

MANIFEST_NAME = 'manifest.json'
INDEX_NAME = 'index.json'
PACKS_DIR = 'packs'

MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_TILE_PNG_BYTES = 32 * 1024 * 1024
MAX_MAP_PIXELS = 100_000_000
MAX_TILES = 4096

_SHA256_RE = re.compile(r'^[0-9a-f]{64}$')
_SAFE_SLUG_RE = re.compile(r'^[A-Za-z0-9._-]+$')
_LOCAL_PATH_PATTERNS = (
    re.compile(r'(?:^|[\s"\'])[A-Za-z]:[\\/]'),
    re.compile(r'\\\\[^\\]+\\'),
    re.compile(r'(?:^|[\s"\'])/(?:Users|home|root|etc|var|tmp)/', re.I),
)


class ResourceError(ValueError):
    """地图定位资源检测、校验、导入或加载错误（文字不含本机绝对路径）。

    code:
    - missing: 未安装或找不到地图资源
    - incomplete: 缺少清单或分块图片
    - corrupt: 摘要不匹配、PNG 损坏、尺寸不符或 JSON 异常
    - unsafe: 路径越界、符号链接逃逸、非法文件名或包含本机路径
    - version: 清单版本、坐标版本、坐标系或比例不兼容
    - region: 请求的地图分区不存在或尚未通过核验标为支持
    - floor: 非地面楼层
    - invalid: 字段格式无效
    - unreadable: 文件读写权限或 I/O 失败
    """

    def __init__(self, code: str, message: str, fix_hint: str = ''):
        super().__init__(message)
        self.code = code
        self.fix_hint = fix_hint


@contextmanager
def _io_guard(what: str):
    try:
        yield
    except (OSError, RuntimeError):
        raise ResourceError(
            'unreadable',
            f'{what} 无法访问，请检查文件权限和磁盘是否完好',
            '确认地图资源目录未被占用且当前账号有读写权限，或移除后重新导入。',
        ) from None


def _invalidate_tracker(tracker, reason: str = 'external') -> None:
    """资源失效或切换时立即作废定位器旧位置，绝不沿用失效位置继续移动。"""
    if tracker is not None and hasattr(tracker, 'lose'):
        tracker.lose(reason)


def _finite_number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ResourceError('invalid', f'{what} 须为有限数值')
    num = float(value)
    if not isfinite(num):
        raise ResourceError('invalid', f'{what} 须为有限数值')
    return num


def _positive_int(value, what: str, limit: int = 100_000) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= limit:
        raise ResourceError('invalid', f'{what} 须为不超过 {limit} 的正整数')
    return value


def _non_negative_int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ResourceError('invalid', f'{what} 须为非负整数')
    return value


def _clean_text(value, what: str, *, required: bool = False, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise ResourceError('invalid', f'{what} 须为字符串')
    text = value.strip()
    if required and not text:
        raise ResourceError('invalid', f'{what} 不能为空')
    if len(text) > max_len:
        raise ResourceError('invalid', f'{what} 超过长度上限（{max_len}）')
    if any(ord(ch) < 32 and ch not in ('\t', '\n', '\r') for ch in text):
        raise ResourceError('invalid', f'{what} 包含非法控制字符')
    for pat in _LOCAL_PATH_PATTERNS:
        if pat.search(text):
            raise ResourceError('unsafe', f'{what} 不得包含本机绝对路径')
    return text


def _clean_identifier(value, what: str, *, max_len: int = 128) -> str:
    text = _clean_text(value, what, required=True, max_len=max_len)
    if '..' in text or '\\' in text or any(ch in text for ch in ('\n', '\r', '\t')):
        raise ResourceError('unsafe', f'{what} 包含不允许的路径或控制字符')
    if text.startswith('/') or text.endswith('/'):
        raise ResourceError('unsafe', f'{what} 不能以斜杠开头或结尾')
    return text


def _clean_rel_file(value, what: str) -> str:
    text = _clean_text(value, what, required=True, max_len=180)
    if '\\' in text or text.startswith('/') or ':' in text:
        raise ResourceError('unsafe', f'{what} 须为资源包内的相对路径')
    parts = text.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise ResourceError('unsafe', f'{what} 包含路径越界片段，已拒绝')
    if not text.lower().endswith('.png'):
        raise ResourceError('invalid', f'{what} 仅支持 PNG 图片文件')
    return '/'.join(parts)


def _unique_keys(pairs):
    seen = set()
    out = {}
    for key, val in pairs:
        if key in seen:
            raise ResourceError('corrupt', f'清单存在重复键：{key}', '请重新生成或重新导入完整的地图资源包。')
        seen.add(key)
        out[key] = val
    return out


def _png_size(head: bytes, what: str) -> tuple[int, int]:
    if len(head) < 24 or head[:8] != b'\x89PNG\r\n\x1a\n' or head[12:16] != b'IHDR':
        raise ResourceError('corrupt', f'{what} 不是有效的 PNG 图片', '请检查图片文件是否损坏并重新导入资源包。')
    return struct.unpack('>II', head[16:24])


def _read_regular_bytes(root: Path, path: Path, what: str, limit: int) -> bytes:
    with _io_guard(what):
        if path.is_symlink():
            raise ResourceError('unsafe', f'{what} 为符号链接，已拒绝读取', '请移除异常链接并使用常规文件导入。')
        resolved = path.resolve()
        if not resolved.is_relative_to(root):
            raise ResourceError('unsafe', f'{what} 指向资源目录之外，已拒绝读取', '请检查资源清单中的文件路径。')
        if not path.exists():
            raise ResourceError('incomplete', f'缺少地图资源文件：{what}', '请补齐缺失文件或重新导入完整地图资源包。')
        if not path.is_file():
            raise ResourceError('unsafe', f'{what} 不是普通文件，已拒绝读取')
        with path.open('rb') as stream:
            data = stream.read(limit + 1)
    if len(data) > limit:
        raise ResourceError('corrupt', f'{what} 超过大小上限，已拒绝')
    return data


def _safe_dir_slug(resource_id: str) -> str:
    slug = re.sub(r'[^A-Za-z0-9._-]+', '_', resource_id).strip('._-')
    digest = hashlib.sha256(resource_id.encode('utf-8')).hexdigest()[:8]
    base = (slug[:48] or 'pack')
    return f'{base}_{digest}'


@dataclass(frozen=True)
class ResourceReference:
    """路线文件或工坊纯数据作品引用的轻量地图资源标识（不含底图和本机路径）。"""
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
            val = _finite_number(self.units_per_px, '比例 units_per_px')
            if val <= 0:
                raise ResourceError('invalid', '比例 units_per_px 须为正数')
            object.__setattr__(self, 'units_per_px', val)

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
    def from_route_ref(cls, ref: MapResourceRef) -> 'ResourceReference':
        if not isinstance(ref, MapResourceRef):
            raise ResourceError('invalid', '路线资源引用须为 MapResourceRef 对象')
        return cls(
            resource_id=ref.resource_id,
            coord_version=ref.coord_version,
            region_id=ref.region_id,
            floor=ref.floor,
            map_id=ref.map_id,
            coord_system=ref.coord_system,
            units_per_px=ref.units_per_px,
        )

    @classmethod
    def from_dict(cls, data: dict) -> 'ResourceReference':
        if not isinstance(data, dict):
            raise ResourceError('invalid', '路线资源引用须为对象')
        if any(str(k).casefold() in FORBIDDEN_MAP_ASSET_KEYS for k in data):
            raise ResourceError('invalid', '路线只允许引用地图资源标识，不得内嵌底图数据')
        # 兼容直接传入路线顶层字典（含 resource 字段）或直接传入 resource 对象
        if 'resource' in data:
            raw = data['resource']
            if isinstance(raw, cls):
                return raw
            if isinstance(raw, MapResourceRef):
                return cls.from_route_ref(raw)
            if not isinstance(raw, dict):
                raise ResourceError('invalid', '路线文件缺少有效的地图资源引用 resource')
        else:
            raw = data
        if any(str(k).casefold() in FORBIDDEN_MAP_ASSET_KEYS for k in raw):
            raise ResourceError('invalid', '路线只允许引用地图资源标识，不得内嵌底图数据')
        for req in ('resource_id', 'coord_version', 'region_id'):
            if req not in raw:
                raise ResourceError('invalid', f'路线资源引用缺少必填字段：{req}')
        return cls(
            resource_id=raw['resource_id'],
            coord_version=raw['coord_version'],
            region_id=raw['region_id'],
            floor=raw.get('floor', GROUND_FLOOR),
            map_id=raw.get('map_id', 'main'),
            coord_system=raw.get('coord_system', COORD_SYSTEM_MAP_PX),
            units_per_px=raw.get('units_per_px'),
        )

    @classmethod
    def from_any(cls, value: 'ResourceReference | MapResourceRef | Route | dict') -> 'ResourceReference':
        if isinstance(value, cls):
            return value
        if isinstance(value, MapResourceRef):
            return cls.from_route_ref(value)
        if isinstance(value, Route):
            return cls.from_route_ref(value.resource)
        return cls.from_dict(value)


@dataclass(frozen=True)
class TileEntry:
    row: int
    col: int
    tile_id: int
    file: str
    sha256: str
    width: int
    height: int

    def __post_init__(self):
        object.__setattr__(self, 'row', _non_negative_int(self.row, '分块行 row'))
        object.__setattr__(self, 'col', _non_negative_int(self.col, '分块列 col'))
        object.__setattr__(self, 'tile_id', _non_negative_int(self.tile_id, '分块编号 tile_id'))
        object.__setattr__(self, 'file', _clean_rel_file(self.file, '分块文件路径 file'))
        digest = _clean_text(self.sha256, '分块摘要 sha256', required=True, max_len=64).lower()
        if not _SHA256_RE.fullmatch(digest):
            raise ResourceError('invalid', f'分块 {self.tile_id} 的 sha256 摘要格式无效')
        object.__setattr__(self, 'sha256', digest)
        object.__setattr__(self, 'width', _positive_int(self.width, '分块宽度 width'))
        object.__setattr__(self, 'height', _positive_int(self.height, '分块高度 height'))


@dataclass(frozen=True)
class RegionSpec:
    """单个地图分区的元数据。未实测核对的区域必须保持 supported=False。"""
    region_id: str
    name: str
    tile_ids: tuple[int, ...]
    supported: bool = False
    verified_note: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'region_id', _clean_identifier(self.region_id, '区域标识 region_id'))
        object.__setattr__(self, 'name', _clean_text(self.name, '区域名称', required=True, max_len=80))
        if not isinstance(self.supported, bool):
            raise ResourceError('invalid', '区域 supported 标记须为布尔值')
        ids = tuple(_non_negative_int(tid, '区域分块编号') for tid in self.tile_ids)
        if not ids:
            raise ResourceError('invalid', f'区域 {self.region_id} 至少须包含一个分块编号')
        object.__setattr__(self, 'tile_ids', ids)
        object.__setattr__(self, 'verified_note', _clean_text(self.verified_note, '验证说明', required=False, max_len=200))


@dataclass(frozen=True)
class MapResourceManifest:
    """标准地图定位资源清单（manifest.json）。"""
    resource_id: str
    name: str
    source: str
    license: str
    redistributable: bool
    coord_version: str
    tile_size: tuple[int, int]
    grid_rows: int
    grid_cols: int
    center_world: tuple[float, float]
    units_per_px: float
    tiles: tuple[TileEntry, ...]
    regions: dict[str, RegionSpec]
    manifest_version: int = RESOURCE_MANIFEST_VERSION
    coord_system: str = COORD_SYSTEM_MAP_PX
    map_id: str = 'main'
    floor: str = GROUND_FLOOR

    def __post_init__(self):
        if isinstance(self.manifest_version, bool) or not isinstance(self.manifest_version, int):
            raise ResourceError('version', '资源清单缺少有效的 manifest_version')
        if self.manifest_version not in SUPPORTED_MANIFEST_VERSIONS:
            raise ResourceError(
                'version',
                f'资源清单版本为 v{self.manifest_version}，当前仅支持 v{RESOURCE_MANIFEST_VERSION}',
                '请更新助手或重新导入适配当前版本的地图资源包。',
            )
        object.__setattr__(self, 'resource_id', _clean_identifier(self.resource_id, '资源标识 resource_id'))
        object.__setattr__(self, 'name', _clean_text(self.name, '资源名称', required=True, max_len=100))
        object.__setattr__(self, 'source', _clean_text(self.source, '资源来源 source', required=True, max_len=120))
        object.__setattr__(self, 'license', _clean_text(self.license, '许可说明 license', required=True, max_len=120))
        if not isinstance(self.redistributable, bool):
            raise ResourceError('invalid', 'redistributable 须为布尔值')
        object.__setattr__(self, 'coord_version', _clean_identifier(self.coord_version, '坐标版本 coord_version'))
        object.__setattr__(self, 'coord_system', _clean_identifier(self.coord_system, '坐标系 coord_system'))
        object.__setattr__(self, 'map_id', _clean_identifier(self.map_id, '地图标识 map_id'))
        object.__setattr__(self, 'floor', _clean_identifier(self.floor, '楼层 floor'))

        if not isinstance(self.tile_size, (tuple, list)) or len(self.tile_size) != 2:
            raise ResourceError('invalid', 'tile_size 须为 [宽, 高]')
        tw = _positive_int(self.tile_size[0], 'tile_size 宽')
        th = _positive_int(self.tile_size[1], 'tile_size 高')
        object.__setattr__(self, 'tile_size', (tw, th))
        object.__setattr__(self, 'grid_rows', _positive_int(self.grid_rows, 'grid_rows'))
        object.__setattr__(self, 'grid_cols', _positive_int(self.grid_cols, 'grid_cols'))

        if not isinstance(self.center_world, (tuple, list)) or len(self.center_world) != 2:
            raise ResourceError('invalid', 'center_world 须为 [cx, cy]')
        cx = _finite_number(self.center_world[0], 'center_world.x')
        cy = _finite_number(self.center_world[1], 'center_world.y')
        object.__setattr__(self, 'center_world', (cx, cy))

        units = _finite_number(self.units_per_px, 'units_per_px')
        if units <= 0:
            raise ResourceError('invalid', 'units_per_px 须为正数')
        object.__setattr__(self, 'units_per_px', units)

        tiles = tuple(self.tiles)
        if not tiles or len(tiles) > MAX_TILES:
            raise ResourceError('invalid', '分块列表为空或超出上限')
        cells = set()
        tile_ids = set()
        for t in tiles:
            if not isinstance(t, TileEntry):
                raise ResourceError('invalid', 'tiles 包含无效分块项')
            if (t.width, t.height) != (tw, th):
                raise ResourceError('version', f'分块 {t.tile_id} 尺寸与 tile_size 不符')
            cell = (t.row, t.col)
            if cell in cells:
                raise ResourceError('invalid', f'分块格子 {cell} 重复')
            if t.tile_id in tile_ids:
                raise ResourceError('invalid', f'分块编号 {t.tile_id} 重复')
            cells.add(cell)
            tile_ids.add(t.tile_id)
        object.__setattr__(self, 'tiles', tiles)

        if not isinstance(self.regions, dict) or not self.regions:
            raise ResourceError('invalid', '资源清单至少须定义一个地图分区')
        clean_regions: dict[str, RegionSpec] = {}
        for key, spec in self.regions.items():
            if not isinstance(spec, RegionSpec) or spec.region_id != key:
                raise ResourceError('invalid', f'分区配置键 {key} 与 region_id 不一致')
            missing_tids = [tid for tid in spec.tile_ids if tid not in tile_ids]
            if missing_tids:
                raise ResourceError('incomplete', f'分区 {spec.region_id} 引用了清单中不存在的分块：{missing_tids}')
            clean_regions[key] = spec
        object.__setattr__(self, 'regions', clean_regions)

        # 用 MapGrid 校验分块矩形铺满与网格边界
        grid = self.to_grid()
        if grid.size[0] * grid.size[1] > MAX_MAP_PIXELS:
            raise ResourceError('invalid', '地图总像素超过上限，已拒绝')

    def to_grid(self) -> MapGrid:
        tile_map = {(t.row, t.col): t.tile_id for t in self.tiles}
        try:
            return MapGrid(
                tile_size=self.tile_size,
                grid_rows=self.grid_rows,
                grid_cols=self.grid_cols,
                center_world=self.center_world,
                units_per_px=self.units_per_px,
                tiles=tile_map,
            )
        except ValueError as error:
            raise ResourceError('invalid', f'地图网格参数无效：{error}') from None

    @property
    def supported_regions(self) -> tuple[str, ...]:
        return tuple(sorted(rid for rid, spec in self.regions.items() if spec.supported))

    def to_dict(self) -> dict:
        return {
            'manifest_version': self.manifest_version,
            'resource_id': self.resource_id,
            'name': self.name,
            'source': self.source,
            'license': self.license,
            'redistributable': self.redistributable,
            'coord_version': self.coord_version,
            'coord_system': self.coord_system,
            'map_id': self.map_id,
            'floor': self.floor,
            'grid': {
                'tile_size': [self.tile_size[0], self.tile_size[1]],
                'grid_rows': self.grid_rows,
                'grid_cols': self.grid_cols,
                'center_world': [self.center_world[0], self.center_world[1]],
                'units_per_px': self.units_per_px,
            },
            'tiles': [
                {
                    'row': t.row,
                    'col': t.col,
                    'tile_id': t.tile_id,
                    'file': t.file,
                    'sha256': t.sha256,
                    'width': t.width,
                    'height': t.height,
                }
                for t in self.tiles
            ],
            'regions': {
                rid: {
                    'name': spec.name,
                    'tile_ids': list(spec.tile_ids),
                    'supported': spec.supported,
                    'verified_note': spec.verified_note,
                }
                for rid, spec in sorted(self.regions.items())
            },
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'MapResourceManifest':
        if not isinstance(data, dict):
            raise ResourceError('corrupt', '资源清单顶层须为 JSON 对象')
        grid = data.get('grid')
        if not isinstance(grid, dict):
            raise ResourceError('invalid', '资源清单缺少 grid 参数')
        raw_tiles = data.get('tiles')
        if not isinstance(raw_tiles, list):
            raise ResourceError('invalid', '资源清单缺少 tiles 列表')
        tiles = []
        for idx, item in enumerate(raw_tiles):
            if not isinstance(item, dict):
                raise ResourceError('invalid', f'tiles[{idx}] 须为对象')
            for req in ('row', 'col', 'tile_id', 'file', 'sha256', 'width', 'height'):
                if req not in item:
                    raise ResourceError('invalid', f'tiles[{idx}] 缺少必填字段：{req}')
            tiles.append(TileEntry(
                row=item['row'],
                col=item['col'],
                tile_id=item['tile_id'],
                file=item['file'],
                sha256=item['sha256'],
                width=item['width'],
                height=item['height'],
            ))
        raw_regions = data.get('regions')
        if not isinstance(raw_regions, dict):
            raise ResourceError('invalid', '资源清单缺少 regions 定义')
        regions = {}
        for rid, rdata in raw_regions.items():
            if not isinstance(rdata, dict):
                raise ResourceError('invalid', f'分区 {rid} 配置须为对象')
            if 'name' not in rdata or 'tile_ids' not in rdata or not isinstance(rdata['tile_ids'], list):
                raise ResourceError('invalid', f'分区 {rid} 缺少 name 或 tile_ids')
            regions[rid] = RegionSpec(
                region_id=rid,
                name=rdata['name'],
                tile_ids=tuple(rdata['tile_ids']),
                supported=rdata.get('supported', False),
                verified_note=rdata.get('verified_note', ''),
            )
        return cls(
            manifest_version=data.get('manifest_version'),
            resource_id=data.get('resource_id'),
            name=data.get('name'),
            source=data.get('source'),
            license=data.get('license'),
            redistributable=data.get('redistributable', False),
            coord_version=data.get('coord_version'),
            coord_system=data.get('coord_system', COORD_SYSTEM_MAP_PX),
            map_id=data.get('map_id', 'main'),
            floor=data.get('floor', GROUND_FLOOR),
            tile_size=tuple(grid.get('tile_size', ())),
            grid_rows=grid.get('grid_rows'),
            grid_cols=grid.get('grid_cols'),
            center_world=tuple(grid.get('center_world', ())),
            units_per_px=grid.get('units_per_px'),
            tiles=tuple(tiles),
            regions=regions,
        )


@dataclass(frozen=True)
class LoadedMapResource:
    """校验通过后的已加载地图定位资源句柄。"""
    root: Path
    manifest: MapResourceManifest
    grid: MapGrid
    tile_paths: dict[tuple[int, int], Path]
    tile_digests: dict[tuple[int, int], str]


@dataclass(frozen=True)
class CompatibilityReport:
    """路线与当前已加载地图资源的兼容性及移动门禁判定结果。

    各判定维度相互独立：
    - compatible / resource_compatible: 资源引用与当前已加载地图资源是否兼容
    - can_view_route: 是否具备可解析并预览的路线本体
    - route_valid: 路线是否结构完整、连续无断口且坐标落在目标分区范围内
    - region_verified: 目标分区在当前地图资源中是否已实测核验标为支持
    - can_move: 是否允许移动（必须同时满足 resource_compatible、region_verified 与 route_valid）
    """
    compatible: bool
    can_move: bool
    can_view_route: bool
    code: str
    message: str
    fix_hint: str
    active_resource_id: str | None = None
    active_coord_version: str | None = None
    resource_compatible: bool = False
    route_valid: bool = False
    region_verified: bool = False


@dataclass(frozen=True)
class ResourceStatus:
    """本机地图定位资源库当前状态摘要（面向玩家与界面提示）。"""
    ready: bool
    code: str
    message: str
    fix_hint: str
    active_resource_id: str | None = None
    coord_version: str | None = None
    supported_regions: tuple[str, ...] = ()
    installed_ids: tuple[str, ...] = ()


def load_manifest(root: Path | str) -> MapResourceManifest:
    """仅读取并校验资源目录中的 manifest.json（不校验图片字节）。"""
    try:
        base = Path(root).expanduser()
        exists = base.is_dir()
    except (TypeError, ValueError, OSError, RuntimeError):
        exists = False
    if not exists:
        raise ResourceError(
            'missing',
            '找不到地图资源目录',
            '请先准备有效的地图定位资源目录并通过「导入」加载；不装地图不影响旅馆和其他日常任务。',
        )
    with _io_guard('地图资源目录'):
        resolved = base.resolve()
    raw = _read_regular_bytes(resolved, resolved / MANIFEST_NAME, MANIFEST_NAME, MAX_MANIFEST_BYTES)
    try:
        parsed = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
    except ResourceError:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise ResourceError('corrupt', 'manifest.json 不是有效的 UTF-8 JSON', '请重新导入完整的地图资源包。') from None
    return MapResourceManifest.from_dict(parsed)


def verify_resource_dir(
    root: Path | str,
    *,
    expected_coord_version: str | None = None,
    tracker=None,
) -> LoadedMapResource:
    """完整校验地图资源目录：清单、路径安全、PNG 尺寸、SHA-256 摘要与网格结构。"""
    try:
        manifest = load_manifest(root)
        if manifest.coord_system != COORD_SYSTEM_MAP_PX:
            raise ResourceError(
                'version',
                f'不支持的坐标系：{manifest.coord_system}（当前仅支持 {COORD_SYSTEM_MAP_PX}）',
                '请使用 map_px 坐标系的标准地图资源包。',
            )
        if manifest.floor != GROUND_FLOOR:
            raise ResourceError(
                'floor',
                f'首版大世界定位仅支持地面层（{GROUND_FLOOR}），当前资源为 {manifest.floor}',
                '请切换地面层地图资源。',
            )
        if expected_coord_version is not None and manifest.coord_version != expected_coord_version:
            raise ResourceError(
                'version',
                f'地图资源坐标版本为 {manifest.coord_version}，当前需要 {expected_coord_version}',
                '请导入与当前坐标版本一致的地图资源包。',
            )
        with _io_guard('地图资源目录'):
            resolved = Path(root).expanduser().resolve()
        grid = manifest.to_grid()
        tile_paths: dict[tuple[int, int], Path] = {}
        tile_digests: dict[tuple[int, int], str] = {}
        for entry in manifest.tiles:
            tile_path = resolved.joinpath(*entry.file.split('/'))
            data = _read_regular_bytes(resolved, tile_path, entry.file, MAX_TILE_PNG_BYTES)
            if _png_size(data[:24], entry.file) != (entry.width, entry.height):
                raise ResourceError(
                    'corrupt',
                    f'分块图片 {entry.file} 尺寸与清单不符',
                    '资源包可能已损坏或混入其他版本，请移除后重新导入。',
                )
            actual = hashlib.sha256(data).hexdigest()
            if actual != entry.sha256:
                raise ResourceError(
                    'corrupt',
                    f'分块图片 {entry.file} 摘要校验失败（文件已损坏或被改动）',
                    '请移除损坏的地图资源并重新导入完整资源包。',
                )
            tile_paths[(entry.row, entry.col)] = tile_path
            tile_digests[(entry.row, entry.col)] = actual
        return LoadedMapResource(resolved, manifest, grid, tile_paths, tile_digests)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise


def load_resource_ground(resource: LoadedMapResource, *, tracker=None):
    """复核摘要与尺寸后解码拼装灰度大地图，直接供 #188 locate.Matcher 消费。"""
    import cv2
    import numpy as np

    width, height = resource.grid.size
    tw, th = resource.grid.tile_size
    ground = np.empty((height, width), dtype=np.uint8)
    try:
        for entry in resource.manifest.tiles:
            path = resource.tile_paths[(entry.row, entry.col)]
            data = _read_regular_bytes(resource.root, path, entry.file, MAX_TILE_PNG_BYTES)
            if hashlib.sha256(data).hexdigest() != resource.tile_digests[(entry.row, entry.col)]:
                raise ResourceError(
                    'corrupt',
                    f'分块 {entry.file} 在加载后发生改动，已停止使用',
                    '请移除并重新导入地图资源包。',
                )
            if _png_size(data[:24], entry.file) != (tw, th):
                raise ResourceError('corrupt', f'分块 {entry.file} 尺寸异常，已停止使用')
            tile = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
            if tile is None or tile.shape != (th, tw):
                raise ResourceError('corrupt', f'分块 {entry.file} 无法解码为有效灰度图')
            u, v = resource.grid.tile_to_map(entry.row, entry.col)
            ground[int(v):int(v) + th, int(u):int(u) + tw] = tile
        return ground
    except ResourceError:
        _invalidate_tracker(tracker)
        raise


def _route_diag_hint(code: str) -> str:
    hints = {
        'empty_route': '请先在路线编辑器中录制至少一段连续有效的轨迹段后再核对。',
        'segment_too_short': '请重录点数不足的轨迹段，确保每段至少包含 2 个有效采样点。',
        'segment_interrupted': '请在路线编辑器中重录发生定位中断的轨迹段，消除断口。',
        'start_disconnected': '请调整起点或重录首段轨迹，使起点与首段连续衔接。',
        'internal_gap': '轨迹段内部存在超步长或跨轮次跳变缺口，请重录该段轨迹。',
        'segment_disconnected': '相邻轨迹段之间存在缺口，请在路线编辑器中重录以补齐衔接。',
        'schema_version': '请使用当前支持的路线格式版本重新保存或转换路线文件。',
        'floor_unsupported': '首版仅支持地面层路线，请确认路线楼层为 ground。',
        'coord_system': '请使用统一 map_px 坐标系的路线文件。',
    }
    return hints.get(code, '请在路线编辑器中修复路线诊断错误后再试。')


def _evaluate_route_structure(route: Route) -> tuple[bool, tuple[str, str, str] | None]:
    """复核路线自身格式、轨迹段与连续性（复用 #388 route.diagnose_route）。"""
    errors = [diag for diag in diagnose_route(route) if diag.severity == 'error']
    if not errors:
        return True, None
    first = errors[0]
    return False, (first.code, first.message, _route_diag_hint(first.code))


def _check_route_points_in_region(
    route: Route,
    loaded: LoadedMapResource,
    region: RegionSpec,
) -> tuple[str, str, str] | None:
    """确认路线起点与所有轨迹点均落在当前地图资源网格和目标分区覆盖范围内。"""
    region_tiles = set(region.tile_ids)
    coords = [('起点', route.start.u, route.start.v)]
    for seg in route.segments:
        label = seg.name or seg.segment_id
        for pt in seg.points:
            coords.append((f'轨迹段 {label}', pt.u, pt.v))
    for where, u, v in coords:
        hit = loaded.grid.map_to_tile(u, v)
        if hit is None:
            return (
                'route_out_of_region',
                f'{where} 坐标 ({u:.1f}, {v:.1f}) 超出当前地图资源边界，禁止自动移动',
                '请核对路线引用的地图资源版本与区域，避免跨图或错版本移动。',
            )
        tile_id = loaded.grid.tiles[hit[:2]]
        if tile_id not in region_tiles:
            return (
                'route_out_of_region',
                f'{where} 坐标 ({u:.1f}, {v:.1f}) 不在分区 {region.name}（{region.region_id}）覆盖范围内，禁止自动移动',
                '请确认路线所属分区与当前地图资源分区配置一致。',
            )
    return None


def _inspect_route_payload(
    reference: ResourceReference | MapResourceRef | Route | dict,
) -> tuple[Route | None, bool, bool, tuple[str, str, str] | None]:
    """分离解析路线本体，返回 (parsed_route, can_view_route, route_valid, route_issue)。"""
    missing_issue = (
        'missing_route',
        '仅提供地图资源引用，缺少有效路线段，禁止自动移动',
        '请提供包含完整起点与连续有效轨迹段的路线文件后再核对是否允许移动。',
    )
    if isinstance(reference, (ResourceReference, MapResourceRef)):
        return None, False, False, missing_issue
    if isinstance(reference, Route):
        route_valid, route_issue = _evaluate_route_structure(reference)
        return reference, True, route_valid, route_issue
    if not isinstance(reference, dict):
        return None, False, False, missing_issue

    keys = set(reference.keys())
    if keys <= RESOURCE_REF_FIELDS:
        return None, False, False, missing_issue

    # 仅带 schema_version / resource 等引用包装、完全缺少路线主体字段（start / segments）
    has_body_fields = bool(keys & {'segments', 'start', 'stops', 'route_id', 'name'})
    if not has_body_fields:
        if 'schema_version' in reference:
            ver = reference.get('schema_version')
            if isinstance(ver, bool) or not isinstance(ver, int) or ver != 1:
                return None, False, False, (
                    'route_version',
                    f'路线格式版本不受支持：{ver}',
                    '请更新软件或将路线转换为当前受支持的格式版本。',
                )
        # 仍走禁键校验，确保夹带进度或原始键鼠字段时明确按 route_invalid 拒绝
        try:
            route_from_dict(reference)
        except RouteError as err:
            if '进度' in str(err) or '键鼠' in str(err) or '底图' in str(err):
                return None, False, False, ('route_invalid', f'路线结构无效：{err}', '请移除禁止字段后重新导出路线。')
        return None, False, False, missing_issue

    try:
        parsed = route_from_dict(reference)
    except RouteError as err:
        code_map = {'version': 'route_version', 'unsafe': 'unsafe'}
        code = code_map.get(err.code, 'route_invalid')
        return None, False, False, (
            code,
            f'路线结构无效：{err}',
            '路线文件损坏或缺少必要字段，无法预览或移动，请检查并在路线编辑器中重新保存。',
        )
    route_valid, route_issue = _evaluate_route_structure(parsed)
    return parsed, True, route_valid, route_issue


def _check_reference_against_loaded(
    ref: ResourceReference,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
) -> tuple[bool, bool, str, str, str, str | None, str | None]:
    """统一验证顺序核对资源引用与本机资源，返回 (resource_ok, region_verified, code, msg, hint, active_id, active_ver)。"""
    if loaded is None:
        if error is not None:
            return (
                False,
                False,
                error.code,
                str(error),
                error.fix_hint or '请检查并重新导入有效的地图定位资源。',
                None,
                None,
            )
        return (
            False,
            False,
            'missing',
            '本机尚未安装地图定位资源，无法执行大世界定位或移动',
            '路线基础信息仍可查看；如需定位，请按 docs/map-resources.md 准备并导入地图资源包。',
            None,
            None,
        )

    m = loaded.manifest
    if ref.floor != GROUND_FLOOR or m.floor != GROUND_FLOOR:
        return (
            False,
            False,
            'floor',
            f'楼层不兼容：路线要求 {ref.floor}，当前地图资源为 {m.floor}（首版仅支持 {GROUND_FLOOR}）',
            '请确认路线和地图资源均属于地面层。',
            m.resource_id,
            m.coord_version,
        )
    if ref.coord_system != COORD_SYSTEM_MAP_PX or m.coord_system != COORD_SYSTEM_MAP_PX:
        return (
            False,
            False,
            'version',
            f'坐标系不兼容：路线为 {ref.coord_system}，地图资源为 {m.coord_system}',
            '请更新至统一 map_px 坐标系的路线和地图资源。',
            m.resource_id,
            m.coord_version,
        )
    if ref.resource_id != m.resource_id:
        return (
            False,
            False,
            'resource_mismatch',
            f'地图资源标识不匹配：路线引用 {ref.resource_id}，当前激活的是 {m.resource_id}',
            f'请导入并切换到资源 {ref.resource_id}，或改用适配 {m.resource_id} 的路线。',
            m.resource_id,
            m.coord_version,
        )
    if ref.coord_version != m.coord_version:
        return (
            False,
            False,
            'version',
            f'坐标版本不匹配：路线为 {ref.coord_version}，当前地图资源为 {m.coord_version}',
            '请导入匹配该坐标版本的地图资源，或等待路线作者更新到新版本。',
            m.resource_id,
            m.coord_version,
        )
    if ref.map_id != m.map_id:
        return (
            False,
            False,
            'version',
            f'地图标识不匹配：路线属于 {ref.map_id}，当前地图资源为 {m.map_id}',
            '请切换到对应主地图的定位资源包。',
            m.resource_id,
            m.coord_version,
        )
    if ref.units_per_px is not None and abs(ref.units_per_px - m.units_per_px) / m.units_per_px > 1e-4:
        return (
            False,
            False,
            'scale_mismatch',
            f'地图比例不匹配：路线为 {ref.units_per_px}，当前地图资源为 {m.units_per_px}',
            '坐标比例不一致会导致位置偏移，请核对地图资源版本并重新导入。',
            m.resource_id,
            m.coord_version,
        )
    region = m.regions.get(ref.region_id)
    if region is None:
        return (
            False,
            False,
            'region',
            f'当前地图资源不包含分区 {ref.region_id}',
            '请导入覆盖该分区的地图资源包。',
            m.resource_id,
            m.coord_version,
        )
    if require_supported_region and not region.supported:
        return (
            False,
            False,
            'unverified_region',
            f'分区 {region.name}（{ref.region_id}）尚未完成实测核对，未标为支持，已阻止自动移动',
            '当前仅允许查看路线基础信息；待该分区完成参考点与回放实测后方可启用移动。',
            m.resource_id,
            m.coord_version,
        )
    return (
        True,
        bool(region.supported),
        'ok',
        f'地图资源兼容（{m.resource_id} / {region.name} / {m.coord_version}）',
        '',
        m.resource_id,
        m.coord_version,
    )


def check_resource_compatibility(
    reference: ResourceReference | MapResourceRef | Route | dict,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
    tracker=None,
) -> CompatibilityReport:
    """仅核对地图资源引用与当前已加载资源的兼容性，不授予移动许可。

    坏引用解析失败、资源不兼容、未核验区域或仅查询资源（无路线段）均会设置 can_move=False，
    并在传入 tracker 时作废旧定位。
    """
    try:
        ref = ResourceReference.from_any(reference)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise

    res_ok, region_verified, code, msg, hint, active_id, active_ver = _check_reference_against_loaded(
        ref,
        loaded,
        error=error,
        require_supported_region=require_supported_region,
    )
    _invalidate_tracker(tracker)
    if not res_ok:
        return CompatibilityReport(
            compatible=False,
            can_move=False,
            can_view_route=False,
            code=code,
            message=msg,
            fix_hint=hint,
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=False,
            route_valid=False,
            region_verified=False,
        )
    if not region_verified:
        region = loaded.manifest.regions[ref.region_id]
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=False,
            code='unverified_region',
            message=f'诊断模式确认地图资源兼容，但分区 {region.name}（{ref.region_id}）尚未实测核对且未提供路线段，禁止自动移动',
            fix_hint='放宽区域限制仅用于离线坐标与分块诊断，不代表试走或移动授权。',
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=True,
            route_valid=False,
            region_verified=False,
        )
    return CompatibilityReport(
        compatible=True,
        can_move=False,
        can_view_route=False,
        code='missing_route',
        message=f'{msg}；但仅提供了资源引用、缺少有效路线段，禁止自动移动',
        fix_hint='请提供包含完整起点与连续有效轨迹段的路线文件后再核对是否允许移动。',
        active_resource_id=active_id,
        active_coord_version=active_ver,
        resource_compatible=True,
        route_valid=False,
        region_verified=True,
    )


def check_route_compatibility(
    reference: ResourceReference | MapResourceRef | Route | dict,
    loaded: LoadedMapResource | None,
    *,
    error: ResourceError | None = None,
    require_supported_region: bool = True,
    tracker=None,
) -> CompatibilityReport:
    """分开判定资源兼容、路线可预览、路线结构有效、分区已核验与允许移动。

    统一验证顺序：
    1. 解析并校验资源引用（坏引用立即作废 tracker 旧定位并抛 ResourceError）。
    2. 解析路线本体并检查路线结构与连续性（复用 #388 route.py，得出 can_view_route 与 route_valid）。
    3. 按楼层 → 坐标系 → 资源标识 → 坐标版本 → 地图标识 → 比例 → 分区 → 分区核验顺序检查资源兼容性。
    4. 仅当资源兼容、分区已实测核验支持（region.supported=True）且路线完整连续无越界时，
       才返回 can_move=True；否则一律 can_move=False 并作废 tracker 旧定位。
       诊断模式（require_supported_region=False）放宽区域核验仅影响离线兼容诊断，绝不放行移动。
    """
    try:
        ref = ResourceReference.from_any(reference)
    except ResourceError:
        _invalidate_tracker(tracker)
        raise

    parsed_route, can_view_route, route_valid, route_issue = _inspect_route_payload(reference)
    res_ok, region_verified, res_code, res_msg, res_hint, active_id, active_ver = _check_reference_against_loaded(
        ref,
        loaded,
        error=error,
        require_supported_region=require_supported_region,
    )
    if not res_ok:
        _invalidate_tracker(tracker)
        return CompatibilityReport(
            compatible=False,
            can_move=False,
            can_view_route=can_view_route,
            code=res_code,
            message=res_msg,
            fix_hint=res_hint,
            active_resource_id=active_id,
            active_coord_version=active_ver,
            resource_compatible=False,
            route_valid=route_valid,
            region_verified=False,
        )

    m = loaded.manifest
    region = m.regions[ref.region_id]
    if parsed_route is not None and route_valid:
        bounds_issue = _check_route_points_in_region(parsed_route, loaded, region)
        if bounds_issue is not None:
            route_valid = False
            route_issue = bounds_issue

    if not route_valid:
        _invalidate_tracker(tracker)
        r_code, r_msg, r_hint = route_issue or (
            'route_invalid',
            '路线结构无效，禁止自动移动',
            '请检查路线并在路线编辑器中修复后再试。',
        )
        if not region_verified:
            r_msg = f'{r_msg}；同时分区 {region.name}（{ref.region_id}）尚未实测核对，诊断模式不会放行移动'
            r_hint = f'{r_hint} 放宽区域限制仅用于离线诊断，不等于移动授权。'
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=can_view_route,
            code=r_code,
            message=r_msg,
            fix_hint=r_hint,
            active_resource_id=m.resource_id,
            active_coord_version=m.coord_version,
            resource_compatible=True,
            route_valid=False,
            region_verified=region_verified,
        )

    if not region_verified:
        _invalidate_tracker(tracker)
        return CompatibilityReport(
            compatible=True,
            can_move=False,
            can_view_route=can_view_route,
            code='unverified_region',
            message=f'诊断模式确认地图资源与路线结构兼容，但分区 {region.name}（{ref.region_id}）尚未完成实测核对，严禁自动移动',
            fix_hint='诊断模式放宽区域限制不等于试走或移动授权；待该分区完成实测核对并标为支持后方可启用移动。',
            active_resource_id=m.resource_id,
            active_coord_version=m.coord_version,
            resource_compatible=True,
            route_valid=True,
            region_verified=False,
        )

    return CompatibilityReport(
        compatible=True,
        can_move=True,
        can_view_route=True,
        code='ok',
        message=f'地图资源与完整路线兼容且分区已核验（{m.resource_id} / {region.name} / {m.coord_version}）',
        fix_hint='',
        active_resource_id=m.resource_id,
        active_coord_version=m.coord_version,
        resource_compatible=True,
        route_valid=True,
        region_verified=True,
    )


def verify_reference_points(
    resource: LoadedMapResource,
    points,
    *,
    tolerance_px: float = 1.0,
) -> dict:
    """用已知参考点核对世界坐标 → 地图像素 → 区域分块一致性。

    每条参考点支持 dict（world_x, world_y, expected_u, expected_v, region_id）或五元组。
    """
    errors: list[float] = []
    in_region = 0
    within_tol = 0
    total = 0
    grid = resource.grid
    for item in points:
        total += 1
        if isinstance(item, dict):
            wx, wy = float(item['world_x']), float(item['world_y'])
            eu, ev = float(item['expected_u']), float(item['expected_v'])
            rid = item.get('region_id')
        else:
            wx, wy, eu, ev, rid = item
        u, v = grid.world_to_map(wx, wy)
        err = hypot(u - eu, v - ev)
        errors.append(err)
        if err <= tolerance_px:
            within_tol += 1
        tile = grid.map_to_tile(u, v)
        if tile is not None:
            tile_id = grid.tiles[tile[:2]]
            if rid is None or (rid in resource.manifest.regions and tile_id in resource.manifest.regions[rid].tile_ids):
                in_region += 1
    return {
        'total': total,
        'in_region': in_region,
        'within_tolerance': within_tol,
        'max_error_px': round(max(errors), 4) if errors else 0.0,
        'median_error_px': round(float(statistics.median(errors)), 4) if errors else 0.0,
        'passed': total > 0 and in_region == total and within_tol == total,
    }


def _encode_gray_png_pure(width: int, height: int, pixels: bytes) -> bytes:
    """无 OpenCV 时使用的纯 Python 8 位灰度 PNG 编码器，仅用于合成离线测试资源。"""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        body = tag + payload
        return struct.pack('>I', len(payload)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    ihdr = struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0)
    rows = bytearray()
    for y in range(height):
        rows.append(0)
        rows.extend(pixels[y * width:(y + 1) * width])
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', ihdr) + chunk(b'IDAT', zlib.compress(bytes(rows), 6)) + chunk(b'IEND', b'')


def write_synthetic_resource_pack(
    target_dir: Path | str,
    *,
    resource_id: str = 'synth:linhe_ground_v1',
    name: str = '合成离线测试底图',
    coord_version: str = DEFAULT_COORD_VERSION,
    region_id: str = 'linhe',
    region_name: str = '合成临河区',
    supported: bool = True,
    seed: int = 1,
    tile_size: tuple[int, int] = (128, 128),
    rows: int = 2,
    cols: int = 2,
    units_per_px: float = 39.0625,
    center_world: tuple[float, float] = (1000.0, 2000.0),
) -> Path:
    """生成 100% 代码合成、无任何游戏素材的标准测试地图资源包。"""
    out = Path(target_dir)
    tiles_dir = out / 'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    tw, th = tile_size
    full_w, full_h = tw * cols, th * rows

    try:
        import cv2
        from src.daily_flow.modules.exploration.replay import synthetic_map

        ground = synthetic_map(seed=seed, width=full_w, height=full_h)
        use_cv2 = True
    except Exception:
        ground = None
        use_cv2 = False

    entries: list[TileEntry] = []
    tile_ids: list[int] = []
    for r in range(rows):
        for c in range(cols):
            tid = 1000 + r * 10 + c
            tile_ids.append(tid)
            rel = f'tiles/tile_{tid}.png'
            if use_cv2:
                patch = ground[r * th:(r + 1) * th, c * tw:(c + 1) * tw]
                ok, buf = cv2.imencode('.png', patch)
                if not ok:
                    raise ResourceError('invalid', '合成 PNG 编码失败')
                png_bytes = buf.tobytes()
            else:
                raw = bytes(((x * 7 + y * 13 + tid * 31 + seed * 17) & 0xFF) for y in range(th) for x in range(tw))
                png_bytes = _encode_gray_png_pure(tw, th, raw)
            (out / rel).write_bytes(png_bytes)
            entries.append(TileEntry(
                row=r,
                col=c,
                tile_id=tid,
                file=rel,
                sha256=hashlib.sha256(png_bytes).hexdigest(),
                width=tw,
                height=th,
            ))

    manifest = MapResourceManifest(
        resource_id=resource_id,
        name=name,
        source='synthetic_test',
        license='synthetic_test_only',
        redistributable=True,
        coord_version=coord_version,
        tile_size=tile_size,
        grid_rows=rows,
        grid_cols=cols,
        center_world=center_world,
        units_per_px=units_per_px,
        tiles=tuple(entries),
        regions={
            region_id: RegionSpec(
                region_id=region_id,
                name=region_name,
                tile_ids=tuple(tile_ids),
                supported=supported,
                verified_note='纯合成离线测试样例，不代表游戏实机精度',
            ),
        },
    )
    (out / MANIFEST_NAME).write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return out


def export_pack_from_dev_pack(
    dev_pack_root: Path | str,
    output_dir: Path | str,
    *,
    resource_id: str | None = None,
    name: str = '本机转换大世界灰度底图',
    region_ids: tuple[str, ...] | None = None,
    supported_regions: tuple[str, ...] = (),
    expected_version: str | None = DEFAULT_COORD_VERSION,
) -> Path:
    """只读读取用户本机资料包并导出为紧凑的标准灰度定位资源包（不修改原资料包，不记录本机路径）。

    默认所有区域 supported=False，只有调用方明确传入经实测核对的 supported_regions 才标为支持。
    """
    import cv2
    import numpy as np

    try:
        loaded = dev_pack.load_pack(dev_pack_root, expected_version=expected_version)
    except dev_pack.PackError as error:
        code_map = {'missing': 'missing', 'incomplete': 'incomplete', 'version': 'version',
                    'unsafe': 'unsafe', 'unreadable': 'unreadable'}
        raise ResourceError(code_map.get(error.code, 'invalid'), str(error)) from None

    tables_dir = dev_pack._folder(loaded.root, dev_pack.TABLES)
    raw_regions = dev_pack._rows(loaded.root, tables_dir, 'c_mapregioninfo_sp')
    all_regions: dict[str, tuple[int, ...]] = {}
    for key, row in raw_regions.items():
        ids = row.get('TileIDList')
        if isinstance(ids, list):
            tids = tuple(i for i in ids if type(i) is int)
            if tids:
                all_regions[str(key)] = tids

    selected_rids = tuple(all_regions.keys()) if region_ids is None else tuple(str(r) for r in region_ids)
    if not selected_rids:
        raise ResourceError('invalid', '未指定任何可导出的地图分区')
    for rid in selected_rids:
        if rid not in all_regions:
            raise ResourceError('region', f'资料包中不存在分区：{rid}')

    needed_tids = {tid for rid in selected_rids for tid in all_regions[rid]}
    id_to_cell = {tid: cell for cell, tid in loaded.grid.tiles.items()}
    missing_cells = [tid for tid in needed_tids if tid not in id_to_cell]
    if missing_cells:
        raise ResourceError('incomplete', f'资料包分块表缺少分区引用的分块：{missing_cells}')

    # 计算覆盖所选分区的最小矩形（满足 MapGrid 矩形铺满约定）
    picked_cells = [id_to_cell[tid] for tid in needed_tids]
    r0, r1 = min(r for r, _ in picked_cells), max(r for r, _ in picked_cells)
    c0, c1 = min(c for _, c in picked_cells), max(c for _, c in picked_cells)
    rect_cells = [(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)]
    for cell in rect_cells:
        if cell not in loaded.grid.tiles:
            raise ResourceError('incomplete', f'所选分区的最小外接矩形在格子 {cell} 处缺少底图分块')

    out = Path(output_dir)
    tiles_dir = out / 'tiles'
    tiles_dir.mkdir(parents=True, exist_ok=True)
    tw, th = loaded.grid.tile_size

    tile_entries: list[TileEntry] = []
    for cell in rect_cells:
        tid = loaded.grid.tiles[cell]
        src_path = loaded.images[cell]
        raw_bytes = dev_pack._bytes(loaded.root, src_path, f'tile_{tid}', dev_pack.MAX_PNG_BYTES)
        gray = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None or gray.shape != (th, tw):
            raise ResourceError('corrupt', f'分块 {tid} 无法解码为有效灰度图')
        ok, encoded = cv2.imencode('.png', gray, [int(cv2.IMWRITE_PNG_COMPRESSION), 9])
        if not ok:
            raise ResourceError('invalid', f'分块 {tid} 编码失败')
        png_bytes = encoded.tobytes()
        rel = f'tiles/tile_{tid}.png'
        (out / rel).write_bytes(png_bytes)
        tile_entries.append(TileEntry(
            row=cell[0],
            col=cell[1],
            tile_id=tid,
            file=rel,
            sha256=hashlib.sha256(png_bytes).hexdigest(),
            width=tw,
            height=th,
        ))

    supported_set = set(supported_regions)
    regions = {
        rid: RegionSpec(
            region_id=rid,
            name=f'分区 {rid}',
            tile_ids=all_regions[rid],
            supported=rid in supported_set,
            verified_note='已完成本机参考点与回放核对' if rid in supported_set else '仅完成静态转换，未实测前不可标为支持',
        )
        for rid in selected_rids
    }
    version = loaded.version or 'unknown'
    rid_final = resource_id or f'local:silverpalace_ground_{version}'
    manifest = MapResourceManifest(
        resource_id=rid_final,
        name=name,
        source='local_dev_pack_export',
        license='local_personal_use_only',
        redistributable=False,
        coord_version=version,
        tile_size=(tw, th),
        grid_rows=loaded.grid.grid_rows,
        grid_cols=loaded.grid.grid_cols,
        center_world=loaded.grid.center_world,
        units_per_px=loaded.grid.units_per_px,
        tiles=tuple(tile_entries),
        regions=regions,
    )
    (out / MANIFEST_NAME).write_text(json.dumps(manifest.to_dict(), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return out


class MapResourceManager:
    """面向普通玩家便携版的地图定位资源本地库管理（支持干净目录导入、重启复用、失败回退与移除）。"""

    def __init__(self, store_root: Path | str | None = None):
        default = Path(__file__).resolve().parents[4] / 'configs' / 'map_resources'
        self.root = Path(default if store_root is None else store_root)

    def _index_path(self) -> Path:
        return self.root / INDEX_NAME

    def _packs_dir(self) -> Path:
        return self.root / PACKS_DIR

    def _read_index(self) -> dict:
        idx_path = self._index_path()
        if not idx_path.exists():
            return {'index_version': 1, 'active': None, 'packs': {}}
        with _io_guard('资源索引'):
            root = self.root.resolve()
        raw = _read_regular_bytes(root, idx_path, INDEX_NAME, MAX_MANIFEST_BYTES)
        try:
            data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
        except ResourceError:
            raise
        except (ValueError, UnicodeDecodeError):
            raise ResourceError('corrupt', 'index.json 损坏，请移除异常索引后重新导入地图资源') from None
        if not isinstance(data, dict) or not isinstance(data.get('packs'), dict):
            raise ResourceError('corrupt', 'index.json 结构损坏，请重新导入地图资源')
        return {'index_version': 1, 'active': data.get('active'), 'packs': dict(data['packs'])}

    def _write_index(self, data: dict) -> None:
        with _io_guard('资源索引'):
            self.root.mkdir(parents=True, exist_ok=True)
            payload = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
            fd, tmp_name = tempfile.mkstemp(prefix='.idx_', suffix='.tmp', dir=str(self.root))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                os.replace(tmp_path, self._index_path())
            except BaseException:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise

    def _pack_path(self, slug: str) -> Path:
        if not isinstance(slug, str) or not _SAFE_SLUG_RE.fullmatch(slug):
            raise ResourceError('unsafe', '资源目录名异常，已拒绝访问')
        packs_root = self._packs_dir().resolve()
        target = (packs_root / slug).resolve()
        if not target.is_relative_to(packs_root):
            raise ResourceError('unsafe', '资源目录路径越界，已拒绝访问')
        return target

    def list_installed(self) -> tuple[str, ...]:
        if not self.root.exists():
            return ()
        try:
            data = self._read_index()
        except ResourceError:
            return ()
        return tuple(sorted(data['packs'].keys()))

    def active_id(self) -> str | None:
        if not self.root.exists():
            return None
        try:
            return self._read_index().get('active')
        except ResourceError:
            return None

    def status(self, *, expected_coord_version: str | None = None) -> ResourceStatus:
        """自动检测当前地图定位资源是否存在、完整且有效。"""
        if not self.root.exists() or not self._index_path().exists():
            return ResourceStatus(
                ready=False,
                code='missing',
                message='未安装大世界地图定位资源（旅馆和其他日常任务不受影响）',
                fix_hint='如需使用大世界定位或路线，请按 docs/map-resources.md 准备并导入地图资源包。',
            )
        try:
            data = self._read_index()
        except ResourceError as error:
            return ResourceStatus(False, error.code, str(error), error.fix_hint)
        installed = tuple(sorted(data['packs'].keys()))
        active = data.get('active')
        if not active or active not in data['packs']:
            return ResourceStatus(
                ready=False,
                code='missing',
                message='当前未激活任何地图定位资源',
                fix_hint='请导入地图资源包或选择已安装的资源激活。',
                installed_ids=installed,
            )
        try:
            loaded = self.load_active(expected_coord_version=expected_coord_version)
        except ResourceError as error:
            return ResourceStatus(
                ready=False,
                code=error.code,
                message=str(error),
                fix_hint=error.fix_hint or '请移除损坏或不兼容的资源并重新导入。',
                active_resource_id=active,
                installed_ids=installed,
            )
        return ResourceStatus(
            ready=True,
            code='ok',
            message=f'地图定位资源已就绪：{loaded.manifest.name}（{loaded.manifest.resource_id}）',
            fix_hint='',
            active_resource_id=loaded.manifest.resource_id,
            coord_version=loaded.manifest.coord_version,
            supported_regions=loaded.manifest.supported_regions,
            installed_ids=installed,
        )

    def import_pack(
        self,
        source_dir: Path | str,
        *,
        activate: bool = True,
        expected_coord_version: str | None = None,
        tracker=None,
    ) -> LoadedMapResource:
        """从外部目录校验并导入地图资源包；任何校验失败自动回滚，保留原有正常资源。"""
        verified = verify_resource_dir(source_dir, expected_coord_version=expected_coord_version)
        rid = verified.manifest.resource_id
        slug = _safe_dir_slug(rid)

        with _io_guard('地图资源库'):
            self.root.mkdir(parents=True, exist_ok=True)
            packs_root = self._packs_dir()
            packs_root.mkdir(parents=True, exist_ok=True)

        stage_dir = Path(tempfile.mkdtemp(prefix='.stage_', dir=str(packs_root)))
        backup_dir = None
        final_dir = packs_root / slug
        replaced_final = False
        idx_path = self._index_path()
        old_index_bytes = None
        index_captured = False
        try:
            # 只复制清单与清单声明的常规分块文件，拒绝携带多余文件或脚本
            (stage_dir / MANIFEST_NAME).write_bytes((verified.root / MANIFEST_NAME).read_bytes())
            for entry in verified.manifest.tiles:
                src_tile = verified.tile_paths[(entry.row, entry.col)]
                dst_tile = stage_dir.joinpath(*entry.file.split('/'))
                dst_tile.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_tile, dst_tile)

            # 在落盘前对暂存目录再做一次全量摘要与路径校验
            staged_verified = verify_resource_dir(stage_dir, expected_coord_version=expected_coord_version)

            index = self._read_index()
            old_index_bytes = idx_path.read_bytes() if idx_path.exists() else None
            index_captured = True

            if final_dir.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix='.backup_', dir=str(packs_root)))
                backup_dir.rmdir()
                os.replace(final_dir, backup_dir)
            os.replace(stage_dir, final_dir)
            stage_dir = None
            replaced_final = True

            index['packs'][rid] = {
                'slug': slug,
                'name': staged_verified.manifest.name,
                'coord_version': staged_verified.manifest.coord_version,
            }
            if activate or not index.get('active'):
                index['active'] = rid
            self._write_index(index)
            result = verify_resource_dir(final_dir, expected_coord_version=expected_coord_version)
            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)
            _invalidate_tracker(tracker)
            return result
        except BaseException:
            if stage_dir is not None and stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            if replaced_final:
                failed_dir = None
                if final_dir.exists():
                    try:
                        failed_dir = Path(tempfile.mkdtemp(prefix='.failed_', dir=str(packs_root)))
                        failed_dir.rmdir()
                        os.replace(final_dir, failed_dir)
                    except OSError:
                        failed_dir = None
                        shutil.rmtree(final_dir, ignore_errors=True)
                if backup_dir is not None and backup_dir.exists() and not final_dir.exists():
                    try:
                        os.replace(backup_dir, final_dir)
                    except OSError:
                        pass
                if failed_dir is not None and failed_dir.exists():
                    shutil.rmtree(failed_dir, ignore_errors=True)
            elif backup_dir is not None and backup_dir.exists() and not final_dir.exists():
                try:
                    os.replace(backup_dir, final_dir)
                except OSError:
                    pass
            if index_captured:
                try:
                    if old_index_bytes is not None:
                        if not idx_path.exists() or idx_path.read_bytes() != old_index_bytes:
                            fd, tmp_name = tempfile.mkstemp(prefix='.idx_rb_', suffix='.tmp', dir=str(self.root))
                            tmp_path = Path(tmp_name)
                            try:
                                with os.fdopen(fd, 'wb') as stream:
                                    stream.write(old_index_bytes)
                                os.replace(tmp_path, idx_path)
                            except BaseException:
                                tmp_path.unlink(missing_ok=True)
                                raise
                    elif idx_path.exists():
                        idx_path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

    def import_from_dev_pack(
        self,
        dev_pack_root: Path | str,
        *,
        resource_id: str | None = None,
        name: str = '本机转换大世界灰度底图',
        region_ids: tuple[str, ...] | None = None,
        supported_regions: tuple[str, ...] = (),
        expected_version: str | None = DEFAULT_COORD_VERSION,
        activate: bool = True,
        tracker=None,
    ) -> LoadedMapResource:
        """离线把用户本机资料包转换为标准紧凑资源包并导入。"""
        with tempfile.TemporaryDirectory() as tmp:
            exported = export_pack_from_dev_pack(
                dev_pack_root,
                Path(tmp) / 'export',
                resource_id=resource_id,
                name=name,
                region_ids=region_ids,
                supported_regions=supported_regions,
                expected_version=expected_version,
            )
            return self.import_pack(exported, activate=activate, expected_coord_version=expected_version, tracker=tracker)

    def set_active(self, resource_id: str, *, tracker=None) -> LoadedMapResource:
        index = self._read_index()
        if resource_id not in index['packs']:
            raise ResourceError('missing', f'未找到已安装的地图资源：{resource_id}', '请先导入该资源包。')
        slug = index['packs'][resource_id]['slug']
        loaded = verify_resource_dir(self._pack_path(slug), tracker=tracker)
        index['active'] = resource_id
        self._write_index(index)
        _invalidate_tracker(tracker)
        return loaded

    def load_active(
        self,
        *,
        region_id: str | None = None,
        expected_coord_version: str | None = None,
        require_supported_region: bool = False,
        tracker=None,
    ) -> LoadedMapResource:
        """加载并实时校验当前激活的地图定位资源；异常时作废 tracker 旧位置。"""
        try:
            index = self._read_index()
            active = index.get('active')
            if not active or active not in index['packs']:
                raise ResourceError(
                    'missing',
                    '尚未安装或激活大世界地图定位资源',
                    '请按 docs/map-resources.md 导入地图资源包；未安装地图不影响其他任务。',
                )
            slug = index['packs'][active]['slug']
            loaded = verify_resource_dir(
                self._pack_path(slug),
                expected_coord_version=expected_coord_version,
                tracker=tracker,
            )
            if loaded.manifest.resource_id != active:
                raise ResourceError('corrupt', '索引记录的资源标识与清单内容不一致', '请移除后重新导入该资源包。')
            if region_id is not None:
                region = loaded.manifest.regions.get(region_id)
                if region is None:
                    raise ResourceError('region', f'当前地图资源不包含分区 {region_id}', '请导入覆盖该分区的地图资源。')
                if require_supported_region and not region.supported:
                    raise ResourceError(
                        'region',
                        f'分区 {region.name}（{region_id}）尚未完成实测核对，暂不支持自动定位移动',
                        '当前仅可查看路线信息，待该分区实测通过后再启用。',
                    )
            return loaded
        except ResourceError:
            _invalidate_tracker(tracker)
            raise

    def check_resource(
        self,
        reference: ResourceReference | MapResourceRef | Route | dict,
        *,
        require_supported_region: bool = True,
        tracker=None,
    ) -> CompatibilityReport:
        """仅检查地图资源引用与本机当前激活资源的兼容性（不授权移动）。"""
        try:
            ResourceReference.from_any(reference)
        except ResourceError:
            _invalidate_tracker(tracker)
            raise
        try:
            loaded = self.load_active()
            err = None
        except ResourceError as error:
            loaded = None
            err = error
        except BaseException:
            _invalidate_tracker(tracker)
            raise
        return check_resource_compatibility(
            reference,
            loaded,
            error=err,
            require_supported_region=require_supported_region,
            tracker=tracker,
        )

    def check_route(
        self,
        reference: ResourceReference | MapResourceRef | Route | dict,
        *,
        require_supported_region: bool = True,
        tracker=None,
    ) -> CompatibilityReport:
        """检查一条路线（或资源引用）与本机当前激活资源的兼容性及移动门禁。"""
        try:
            ResourceReference.from_any(reference)
        except ResourceError:
            _invalidate_tracker(tracker)
            raise
        try:
            loaded = self.load_active()
            err = None
        except ResourceError as error:
            loaded = None
            err = error
        except BaseException:
            _invalidate_tracker(tracker)
            raise
        return check_route_compatibility(
            reference,
            loaded,
            error=err,
            require_supported_region=require_supported_region,
            tracker=tracker,
        )

    def remove(self, resource_id: str, *, tracker=None) -> bool:
        """移除已安装的地图资源；若为当前激活资源，同步清除激活并作废旧定位。"""
        if not self._index_path().exists():
            return False
        index = self._read_index()
        entry = index['packs'].pop(resource_id, None)
        if entry is None:
            return False
        pack_dir = self._pack_path(entry['slug'])
        if index.get('active') == resource_id:
            index['active'] = None
            _invalidate_tracker(tracker)
        self._write_index(index)
        if pack_dir.exists():
            with _io_guard('移除地图资源'):
                shutil.rmtree(pack_dir)
        return True
