"""只保存自己走过的采集路线。面向巡逻点，以传送落点为原点，单位米。"""
from datetime import datetime
import json
from math import dist, isfinite
import re

from src.daily_flow.modules.street_ui import SPOTS

FILE = 'gather-routes.json'
SPOT = {str(spot): spot for spot in SPOTS}
BUILTIN = {}  # 只收自己在游戏里走过、录下并核对的路线。
DATE = '%Y-%m-%d %H:%M:%S'
ITEM = r'[\u3400-\u9fff·]+'


def now():
    return datetime.now().strftime(DATE)


def clean(points):
    """走回一米内就剪掉中间那一圈。拾取和空格前后的路分开剪，保留两端。"""
    kept, start = [], 0
    for point in points:
        for i in range(start, len(kept)-1):
            if dist(kept[i]['位置'], point['位置']) <= 1:
                del kept[i+1:]
                break
        if point.get('拾取') or '空格' in point:
            start = len(kept)
        kept.append(point)
    return kept


def position(xy):
    return isinstance(xy, list) and len(xy) == 2 and all(type(v) in (float, int) and -1000 < v < 1000 for v in xy)


def valid_track(points):
    if not isinstance(points, list) or len(points) < 2:
        return False
    for i, point in enumerate(points):
        xy = point['位置']
        if not position(xy):
            return False
        if (i == 0 and xy != [0, 0]) or (i and dist(xy, points[i-1]['位置']) > 5):
            return False
        if not isinstance(point.get('拾取', []), list):
            return False
        for name, count in point.get('拾取', []):
            if not re.fullmatch(ITEM, name) or type(count) is not int or count <= 0:
                return False
        if '空格' in point:
            mark = point['空格']
            if (not position(mark['位置']) or dist(xy, mark['位置']) > 1
                    or type(mark['朝向']) not in (int, float) or not -180 <= mark['朝向'] <= 180
                    or type(mark.get('翻越', False)) is not bool):
                return False
    return True


def valid(road):
    if road['巡逻点'] not in SPOT:
        return False
    datetime.strptime(road['日期'], DATE)
    seconds = road.get('录制秒数', 0)
    return (type(seconds) in (int, float) and 0 <= seconds and isfinite(seconds)
            and valid_track(road['轨迹']) and ('原始轨迹' not in road or valid_track(road['原始轨迹'])))


class Routes:
    def __init__(self, path):
        self.path = path
        try:
            self.raw = path.read_bytes()
        except FileNotFoundError:
            self.raw = None
            self.saved, self.last = {}, {}
            return
        except OSError as error:
            raise RuntimeError('无法读取采集路线，已保留原文件') from error
        try:
            data = json.loads(self.raw.decode('utf-8'))
            self.saved, self.last = data['路线'], data['上次走完']
            if (type(data['版本']) is not int or data['版本'] != 1 or not isinstance(self.saved, dict)
                    or not isinstance(self.last, dict)):
                raise ValueError
            for name, road in self.saved.items():
                if not name.strip() or re.search(r'[<>\r\n]', name) or name in BUILTIN or not valid(road):
                    raise ValueError
            for stamp in self.last.values():
                datetime.strptime(stamp, DATE)
        except (KeyError, ValueError, TypeError, OverflowError, RecursionError) as error:
            raise RuntimeError('采集路线文件损坏，已保留原文件') from error

    @property
    def all(self):
        return {**BUILTIN, **self.saved}

    def description(self, name):
        return f'{name}，上次走完时间为{self.last[name]}' if name in self.last else f'{name}，还没走过'

    def save(self):
        data = dict(版本=1, 位置说明='从落点面向巡逻点，依次为向右、向前的米数', 路线=self.saved, 上次走完=self.last)
        tmp = self.path.with_suffix('.tmp')
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if (self.path.read_bytes() if self.path.exists() else None) != self.raw:
                raise RuntimeError('采集路线文件已变动，已保留原文件')
            raw = json.dumps(data, ensure_ascii=False, indent=2).encode('utf-8')
            tmp.write_bytes(raw)
            tmp.replace(self.path)
            self.raw = raw
        except OSError as error:
            raise RuntimeError('无法保存采集路线，已保留原文件') from error
