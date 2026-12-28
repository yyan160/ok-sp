"""世界坐标、地图像素、分块和小地图像素之间的换算。只做几何，不含任何游戏数据。

坐标系（均为连续坐标，浮点）：
- 世界：配置表中的 X、Y，单位沿用表内数值（称「世界单位」，与米的关系未核实）。高度 Z 不参与换算。
- 地图像素：原点在有图区域左上角，u 向右、v 向下。第 i 个像素覆盖 [i, i+1)，中心在 i+0.5。
  X 增大时 u 增大，Y 增大时 v 增大。
- 分块：row 向下、col 向右，编号沿用分块表；块内坐标 px、py 从该块左上角算起。
  接缝上的点属于右侧或下方的块，地图右边缘和下边缘不属于任何块。
- 小地图：dx 向右、dy 向下，相对小地图中心，单位为小地图像素。
- 方向角：度，以地图正上方为 0，顺时针增加，范围 [0, 360)。
"""
from dataclasses import dataclass
from math import cos, floor, isfinite, radians, sin


def _finite(*values):
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
            raise ValueError('坐标须为有限数值')


@dataclass(frozen=True)
class MapGrid:
    """tiles 为 {(row, col): 分块编号}，须铺满一个矩形。

    center_world 对应整张网格（grid_rows × grid_cols）的正中，而不是有图区域的正中。
    """
    tile_size: tuple
    grid_rows: int
    grid_cols: int
    center_world: tuple
    units_per_px: float
    tiles: dict

    def __post_init__(self):
        _finite(*self.tile_size, *self.center_world, self.units_per_px)
        if self.units_per_px <= 0 or min(self.tile_size) <= 0:
            raise ValueError('比例和分块尺寸须为正数')
        if not self.tiles:
            raise ValueError('没有任何分块')
        rows, cols = {r for r, _ in self.tiles}, {c for _, c in self.tiles}
        if min(rows) < 0 or min(cols) < 0 or max(rows) >= self.grid_rows or max(cols) >= self.grid_cols:
            raise ValueError('分块超出网格范围')
        if len(self.tiles) != (max(rows) - min(rows) + 1) * (max(cols) - min(cols) + 1):
            raise ValueError('分块没有铺满矩形区域')

    @property
    def first(self):
        """有图区域左上角分块的 (row, col)。"""
        return min(self.tiles)

    @property
    def size(self):
        """有图区域的 (宽, 高)，单位地图像素。"""
        (r0, c0), (r1, c1) = min(self.tiles), max(self.tiles)
        return (c1 - c0 + 1) * self.tile_size[0], (r1 - r0 + 1) * self.tile_size[1]

    @property
    def center_px(self):
        """center_world 对应的地图像素。"""
        row, col = self.first
        return ((self.grid_cols / 2 - col) * self.tile_size[0],
                (self.grid_rows / 2 - row) * self.tile_size[1])

    def world_to_map(self, x, y):
        _finite(x, y)
        cu, cv = self.center_px
        return (cu + (x - self.center_world[0]) / self.units_per_px,
                cv + (y - self.center_world[1]) / self.units_per_px)

    def map_to_world(self, u, v):
        _finite(u, v)
        cu, cv = self.center_px
        return (self.center_world[0] + (u - cu) * self.units_per_px,
                self.center_world[1] + (v - cv) * self.units_per_px)

    def contains(self, u, v):
        _finite(u, v)
        return 0 <= u < self.size[0] and 0 <= v < self.size[1]

    def map_to_tile(self, u, v):
        """返回 (row, col, px, py)；地图外返回 None，不夹取到边缘。"""
        if not self.contains(u, v):
            return None
        tw, th = self.tile_size
        c, r = floor(u / tw), floor(v / th)
        return self.first[0] + r, self.first[1] + c, u - c * tw, v - r * th

    def tile_to_map(self, row, col, px=0.0, py=0.0):
        if (row, col) not in self.tiles:
            raise ValueError('没有这个分块')
        _finite(px, py)
        return ((col - self.first[1]) * self.tile_size[0] + px,
                (row - self.first[0]) * self.tile_size[1] + py)


def minimap_to_map(dx, dy, center, scale, rotation=0.0):
    """小地图偏移 → 地图像素。scale 为每个小地图像素对应的地图像素数；
    rotation 为小地图正上方在地图上的方向角。"""
    _finite(dx, dy, *center, scale, rotation)
    if scale <= 0:
        raise ValueError('比例须为正数')
    a = radians(rotation)
    return (center[0] + scale * (cos(a) * dx - sin(a) * dy),
            center[1] + scale * (sin(a) * dx + cos(a) * dy))


def map_to_minimap(u, v, center, scale, rotation=0.0):
    """minimap_to_map 的逆换算。"""
    _finite(u, v, *center, scale, rotation)
    if scale <= 0:
        raise ValueError('比例须为正数')
    a = radians(rotation)
    x, y = (u - center[0]) / scale, (v - center[1]) / scale
    return cos(a) * x + sin(a) * y, -sin(a) * x + cos(a) * y


def angle_diff(a, b):
    """两个方向角之差的绝对值，0～180 度。"""
    return abs((a - b + 180) % 360 - 180)
