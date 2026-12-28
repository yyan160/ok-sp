"""单帧观察的公共数据、OCR 文字框归一化和进度值解析。只依赖标准库。"""
from dataclasses import dataclass
import re
from typing import NamedTuple
from unicodedata import normalize

ROAM, TRAIN, ESTATE = '城中漫游', '历练', '城市地产'
UNKNOWN, TODO, READY, DONE = '未知', '未完成', '待领取', '已领取'
STATES = (READY, TODO, DONE, UNKNOWN)
RATIO = re.compile(r'(\d{1,4})/(\d{1,4})')


@dataclass(frozen=True)
class Word:
    text: str
    x: float
    y: float


@dataclass(frozen=True)
class Item:
    name: str
    value: str
    evidence: str
    state: str = UNKNOWN
    group: str = '任务'


@dataclass(frozen=True)
class Observation:
    page: str = UNKNOWN
    items: tuple[Item, ...] = ()
    source: str = ''
    note: str = ''

    def report(self):
        if self.page == UNKNOWN:
            return self.note + '页面未知，证据不足或冲突。请核对截图、语言和布局。'
        counts = '    '.join(f'{s} {sum(i.state == s for i in self.items)}' for s in STATES)
        lines = [f'日常总览 · {self.page} · {self.source}', counts, self.note]
        for item in self.items:
            lines.append(f'[{item.state}] {item.name} · {item.value} · {item.evidence}')
        lines.append('仅统计列出的项目。未显示的项目未检查，已领取只表示界面标记。')
        return '\n'.join(filter(None, lines))


def words_from_boxes(boxes, width, height):
    for b in boxes or ():
        text = ''.join(normalize('NFKC', b.name or '').split())
        if text:
            yield Word(text, (b.x + b.width / 2) / width, (b.y + b.height / 2) / height)


def parse_ratio(text):
    match = RATIO.fullmatch(text)
    if match:
        n, total = map(int, match.groups())
        if 0 <= n <= total and total:
            return n, total


class Balance(NamedTuple):
    amount: int
    cap: int

    def __str__(self):
        return f'{self.amount}/{self.cap}'


def parse_balance(text, digits=3):
    """余额和上限两边都要读全。上限是整十数，使用补给后余额可能超过上限。"""
    match = re.fullmatch(rf'([0-9]{{1,{digits}}})/([1-9][0-9]0)', text.strip())
    if match:
        return Balance(int(match[1]), int(match[2]))
