"""历练页面观察值和位置感知 OCR，不依赖任务执行器。"""
from dataclasses import dataclass, field

from src.daily import words_from_boxes
from src.training import _energy


@dataclass(frozen=True)
class Scene:
    page: str = 'unknown'
    point: tuple | None = None
    energy: int | None = None
    level: int | None = None
    alternate: tuple | None = None
    double_badge: bool = False
    reward_marker: tuple | None = field(default=None, compare=False)
    reward_recovered: bool = field(default=False, compare=False)
    reward_distance: int | None = field(default=None, compare=False)
    retry_point: tuple | None = None
    retry_label_cost: int | None = None
    detail: str = field(default='', compare=False, kw_only=True)  # 只在等不到下一页时说明缺了什么
    # 屏边提示只用于转向，不作为画内标记、距离或交互依据。
    reward_edge: tuple | None = field(default=None, compare=False)
    picture: object = field(default=None, compare=False, repr=False)  # 战后核对转角和走动
    energy_cap: int | None = None


def _read(task, frame, region):
    import cv2
    x,y,r,b = region
    crop = cv2.resize(frame[y:b,x:r,:3], None, fx=3, fy=3)
    boxes = task.ocr(frame=crop, threshold=.80, log=False, screenshot=False)
    # 保留原画面位置，精力用原历练模块的唯一数值与分母检查。
    from src.daily import Word
    return [Word(v.text, (x+v.x*(r-x))/1920, (y+v.y*(b-y))/1080)
            for v in words_from_boxes(boxes, crop.shape[1], crop.shape[0])]


def _balance(task, frame, x):
    return _energy(_read(task, frame, (x,34,x+99,83)), ()) or (None, None)
