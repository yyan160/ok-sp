"""把「破幕记录」一页一页拼成一个卡池的记录。只管对不对，不看画面。

游戏里从新到旧排，一次十连的十条时间相同或分在相邻两秒。整页都存过就不用再翻，更早的上次已经存好。
没能读到头，或者有一次十连条数不对，读到的照样留着，gap 里写明在第几页、为什么、还差几条。
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import groupby

from src.gacha.names import STARS

PAGE, TEN = 5, 10


class Unclear(Exception):
    """这一页对不上，不能收。"""


@dataclass(frozen=True)
class Row:
    name: str
    time: str  # 2026-12-20 10:00:09
    star: int
    up: bool


class Reading:
    """一个卡池读到哪了。saved 是本机存着的这个卡池的记录，从旧到新。"""

    def __init__(self, pool, saved=()):
        self.pool, self.rows = pool, []
        self.gap = None  # 没读全时 {page 第几页, why 为什么, least 和 most 还差几条, cut 更早的没读到}
        self.saved = {time: [pull['name'] for pull in group]
                      for time, group in groupby(reversed(saved), lambda pull: pull['time'])}

    def add(self, rows, last, page=0):
        """收下第 page 页，last 是不是最后一页。返回读完了没有；对不上抛 Unclear，之前收的不受影响。"""
        found = self.rows+list(rows)
        groups = self._check(found)
        fresh = [(time, len(names)) for time, names in groups if time not in self.saved]
        # 补读更早的暂存记录时，存过的组也可能在前面，页尾的十连还没翻完。
        count = _odd(fresh, last or groups and groups[-1][0] in self.saved)
        self.rows = found
        if count and not self.gap:  # 一页都没漏，条数却说不通：不猜，照样留着，记下是哪一页
            why = f'有一次十连只看到 {count} 条' if count < TEN else f'有 {count} 条在同一秒'
            self.gap = dict(page=page, why=why, least=0, most=max(0, TEN-count), cut=False)
        return last or all(row.time in self.saved for row in rows)

    def stop(self, page, total, why):
        """没能读到头，停在第 page 页，一共 total 页。最后一页有几条不知道，所以还差几条是一个范围。"""
        known = sum(row.time not in self.saved for row in self.rows)+sum(map(len, self.saved.values()))
        most = max(0, total*PAGE-known)
        self.gap = dict(page=page, why=why, least=min(most, max(1, most-PAGE+1)), most=most, cut=True)

    def _check(self, rows):
        """时间要从新到旧，和存过的重叠的地方要一样。返回 [(时间, [名字])]，一秒一组。"""
        if any(new.time < old.time for new, old in zip(rows, rows[1:])):
            raise Unclear('时间没有从新到旧')
        groups = [(time, [row.name for row in group]) for time, group in groupby(rows, lambda row: row.time)]
        for number, (time, names) in enumerate(groups, 1):
            saved = self.saved.get(time)
            if saved and number == len(groups):  # 最后一组可能还没翻完；到头时也可能缺几条，游戏只留最近半年
                saved = saved[:len(names)]
            if saved and not (len(names) == len(saved) and all(map(_same, names, saved))):
                raise Unclear('和存过的对不上')
        read = {time for time, _ in groups}
        if rows and any(time > rows[-1].time and time not in read for time in self.saved):
            raise Unclear('少了存过的记录')
        return groups

    def pulls(self):
        """还没存过的，从旧到新，和 records 同一格式。"""
        return [{'pool': self.pool, 'name': row.name, 'time': row.time, 'star': row.star, 'up': row.up}
                for row in reversed(self.rows) if row.time not in self.saved]


def _odd(groups, done):
    """只拼相邻两秒、正好十条的两组。返回第一处说不通的条数，页尾没翻完的等下一页。"""
    at = 0
    while at < len(groups):
        when, count = groups[at]
        at += 1
        if count == TEN:
            continue
        if at < len(groups):
            older, more = groups[at]
            if datetime.fromisoformat(when)-datetime.fromisoformat(older) == timedelta(seconds=1):
                if count+more == TEN:
                    at += 1
                    continue
                if count > 1 and count+more < TEN:
                    count += more
                    at += 1
        if count != 1:
            return 0 if not done and at == len(groups) and count < TEN else count
    return 0


def _same(name, saved):
    """名单里没有的名字，两次认出来的字可能差一点，不拿来核对。"""
    return name == saved or name not in STARS or saved not in STARS
