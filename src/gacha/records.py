"""抽卡记录存在本机 configs/gacha，每个 UID 一个 json；升级 ok-sp 不动这个目录。

一条记录是 {pool, name, time, star, up}，从旧到新，和小程序的备份文件同一格式。
游戏里的记录没有编号，只能按「同一秒、同一卡池」成组合并：没见过的组加进来，已有的不删也不改。
没读全的卡池另放在 partial 里，接不上的分段留着。读全后只清掉核对过的组。
"""
import json
import os
import re
import time
from functools import wraps
from pathlib import Path

from src.gacha import GachaError

FOLDER = Path(__file__).resolve().parents[2]/'configs'/'gacha'
FIELDS, GAP = {'pool', 'name', 'time', 'star', 'up'}, {'page', 'why', 'least', 'most', 'cut'}


def unnamed(kind):
    """文件名就是 UID，系统的报错里带着整条路径。换成自己的话再抛，日志和提示里就不会有 UID。"""
    def wrap(work):
        @wraps(work)
        def run(*args):
            try:
                return work(*args)
            except OSError:
                pass
            raise GachaError(kind)  # 写在 except 外面，原来的报错不会跟着
        return run
    return wrap


class Store:
    def __init__(self, folder=FOLDER):
        self.folder = Path(folder)

    @unnamed('damaged')
    def accounts(self):
        """存过的 UID，最近导入的在前。"""
        files = [path for path in self.folder.glob('*.json') if re.fullmatch(r'\d{1,24}', path.stem)]
        return [path.stem for path in sorted(files, key=lambda path: path.stat().st_mtime_ns, reverse=True)]

    @unnamed('damaged')
    def load(self, uid):
        """返回 (记录, 上次导入的时间戳)；还没有存过时是 ([], 0)。读不出来就报 damaged，不当成没有。"""
        return self._read(uid)[:2]

    @unnamed('damaged')
    def partial(self, uid):
        """没读全的卡池：每池一段 {pulls 从旧到新, gap 差在哪}，有接不上的旧段才多一个 others 列表。"""
        return self._read(uid)[2]

    def _read(self, uid):
        path = self._path(uid)
        if not path.exists():
            return [], 0, {}
        try:
            data = json.loads(path.read_text('utf-8'))
            pulls, saved, partial = data['pulls'], data['savedAt']/1000, data.get('partial', {})
            parts = [piece for part in partial.values() for piece in fragments(part)]
            every = pulls+[pull for piece in parts for pull in piece['pulls']]
            sound = (data['uid'] == uid and all(FIELDS <= pull.keys() for pull in every)
                     and all(GAP <= piece['gap'].keys() for piece in parts))
        except (ValueError, LookupError, TypeError, AttributeError):
            sound = False
        if not sound:
            raise GachaError('damaged')
        return pulls, saved, partial

    @unnamed('disk')
    def add(self, uid, fresh, pool=''):
        """并入新取到的记录，返回多了几条。读全的卡池只清掉正式记录里已有的组。"""
        before, partial = self.load(uid)[0], self.partial(uid)
        pulls = merge(before, fresh)
        if pool in partial:
            left = _remaining(partial.pop(pool), _groups(pulls))
            if left:
                partial[pool] = _pack(left)
        self._write(uid, pulls, partial)
        return len(pulls)-len(before)

    @unnamed('disk')
    def keep(self, uid, pool, pulls, gap):
        """逐段核对，新读到的也可能正好连起两段。没有多读到一条就沿用上次的提示。"""
        partial = self.partial(uid)
        pieces = fragments(partial[pool]) if pool in partial else ()
        current, separate = dict(pulls=pulls, gap=gap), []
        for piece in pieces:
            if not piece['pulls']:
                continue
            if not pulls:
                return False
            joined = _join(current, piece)
            if joined is None:
                separate.append(piece)
            elif joined == piece['pulls'] and joined != current['pulls']:
                return False
            else:
                current['pulls'] = joined
                if piece['gap'].get('inside') and joined[0] == piece['pulls'][0]:
                    current['gap'] = dict(gap, inside=True)
        extra = len(current['pulls'])-len(pulls)
        if extra and gap['cut']:
            current['gap'] = dict(current['gap'], least=max(0, gap['least']-extra), most=max(0, gap['most']-extra))
        partial[pool] = _pack([current, *separate])
        self._write(uid, self.load(uid)[0], partial)
        return True

    def _write(self, uid, pulls, partial):
        """先写临时文件再换名，写到一半断电也不会损坏原来的。"""
        path = self._path(uid)
        temporary = path.with_suffix('.saving')
        data = {'uid': uid, 'savedAt': int(time.time()*1000), 'pulls': pulls}
        text = json.dumps(data | {'partial': partial} if partial else data, ensure_ascii=False, separators=(',', ':'))
        self.folder.mkdir(parents=True, exist_ok=True)
        with open(temporary, 'w', encoding='utf-8') as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)

    @unnamed('kept')
    def delete(self, uid):
        self._path(uid).unlink(missing_ok=True)

    def _path(self, uid):
        return self.folder/f'{uid}.json'


def merge(before, fresh):
    """同一秒的一组只在新的更长时替换：游戏里只能查到最近半年，最早那次十连可能只剩一半。"""
    groups = _groups(before)
    for key, group in _groups(fresh).items():
        if len(group) > len(groups.get(key, ())):
            groups[key] = group
    return [pull for key in sorted(groups) for pull in groups[key]]


def _groups(pulls):
    groups = {}
    for pull in pulls:
        groups.setdefault((pull['time'], pull['pool']), []).append(pull)
    return groups


def fragments(part):
    return [dict(pulls=part['pulls'], gap=part['gap']), *part.get('others', [])]


def _pack(parts):
    return dict(parts[0], others=parts[1:]) if len(parts) > 1 else parts[0]


def covers(whole, group, piece):
    """游戏从新往旧翻，存盘时倒过来。只有最早一组可能只读到了后半截。"""
    first = piece['pulls'][0]['time'] == group[0]['time'] and not piece['gap'].get('inside')
    return whole == group or first and whole[-len(group):] == group


def _join(new, old):
    """重叠时间内不能跳组，同一秒的每一抽也要按顺序对得上。"""
    for rows in (new['pulls'], old['pulls']):
        if any(one['time'] > other['time'] for one, other in zip(rows, rows[1:])):
            return None
    a, b = _groups(new['pulls']), _groups(old['pulls'])
    left, right = list(a), list(b)
    start, end = max(left[0], right[0]), min(left[-1], right[-1])
    overlap = [key for key in a if start <= key <= end]
    if not overlap or overlap != [key for key in b if start <= key <= end]:
        return None
    for key in overlap:
        if not (covers(a[key], b[key], old) or covers(b[key], a[key], new)):
            return None
    return merge(old['pulls'], new['pulls'])


def _remaining(part, saved):
    """中间一组已核对时，两边要分开留，不能把它们当成连着的两抽。"""
    left = []
    for piece in fragments(part):
        rows = []
        for i, (key, group) in enumerate(_groups(piece['pulls']).items()):
            if covers(saved.get(key, []), group, piece):
                rows = []
            else:
                if not rows:
                    # 删掉前面的组后，原来在中间的组仍要逐条相同，不能当成翻页截断。
                    gap = dict(piece['gap'], inside=True) if i else piece['gap']
                    left.append(dict(pulls=rows, gap=gap))
                rows.extend(group)
    return left
