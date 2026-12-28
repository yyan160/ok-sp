"""重案回顾（周本）的只读观察与每周已用尽记录。

本模块只做页面识别与本地记录，不发送输入。战斗接入见 weekly_review_runner。
"""
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile

from src.daily_flow.modules.training_vision import _read

GROUP = '重案回顾'
# v0.34 的历练目录只保留「永恒与瞬息」，但实测周本页仍有两张副本卡；周本独立维护。
DUNGEONS = ('永恒与瞬息', '告别与焚毁')
COUNT_PATTERN = re.compile(r'本周可收取奖励次数[:：]?(\d+)[/／](\d+)')
LEDGER_UI_KEY = '重案回顾耗尽记录'
LEGACY_LEDGER_UI_KEY = '周本耗尽记录'


@dataclass(frozen=True)
class WeeklyView:
    title: str
    remaining: int
    limit: int


def read_weekly_view(task, frame):
    """读取周本详情页左上角的本周可收取次数；标题、标签或数值不完整时返回 None。

    标题和次数谁先出现在 OCR 结果里取决于识别框顺序，两种顺序都要接受；
    只有整段文字里恰好出现一个已知副本名，且次数标签完整、数值合理时才确认。
    """
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    text = ''.join(word.text.strip().replace(' ', '')
                   for word in _read(task, frame, (16, 30, 700, 165)))
    match = COUNT_PATTERN.search(text)
    if not match:
        return None
    remaining, limit = int(match.group(1)), int(match.group(2))
    if limit <= 0 or remaining < 0 or remaining > limit:
        return None
    # 把次数片段排除后再找标题：标题在次数前或后都能确认，缺标题则不算读到。
    without_count = text[:match.start()] + text[match.end():]
    titles = [name for name in DUNGEONS if name in without_count]
    if len(titles) != 1:
        return None
    return WeeklyView(titles[0], remaining, limit)


def week_key(now=None):
    value = now or datetime.now().astimezone()
    year, week, _ = value.isocalendar()
    return f'{year}-W{week:02d}'


class WeeklyLedger:
    """按 ISO 周记录已确认用尽的重案回顾次数；跨周后自动失效。

    注意：游戏实际的周重置时刻尚未核实，这里只按本地 ISO 周（周一 0 点）切分。
    账本只能作为“同一 ISO 周内已确认耗尽”的缓存；文件损坏或结构异常时，
    调用方必须先检查 problem() 并停止输入，不能把 False 当作“还有次数”。
    """

    def __init__(self, path='configs/weekly-review.json'):
        self.path = Path(path)

    def _read(self):
        """返回 (data, problem)：文件缺失/正常时 problem 为 None，损坏或形状异常时给出说明。"""
        try:
            raw = self.path.read_text(encoding='utf-8')
        except FileNotFoundError:
            return {}, None
        except OSError as error:
            return {}, f'账本无法读取（{type(error).__name__}）'
        try:
            data = json.loads(raw)
        except ValueError:
            return {}, '账本不是有效 JSON'
        if not isinstance(data, dict):
            return {}, '账本顶层不是对象'
        exhausted = data.get('exhausted', {})
        if not isinstance(exhausted, dict):
            return {}, '账本的 exhausted 不是对象'
        if any(not isinstance(entry, dict) for entry in exhausted.values()):
            return {}, '账本中存在未知形状的记录'
        return data, None

    def problem(self):
        """返回账本问题说明；账本可读（含文件不存在）时返回 None。"""
        return self._read()[1]

    def _load(self):
        return self._read()[0]

    def exhausted(self, dungeon, stage, *, now=None):
        data, problem = self._read()
        if problem is not None:
            return False
        entry = data.get('exhausted', {}).get(dungeon)
        if not isinstance(entry, dict) or entry.get('week') != week_key(now):
            return False
        if entry.get('stage') != stage:
            return False
        return entry.get('remaining') == 0 and isinstance(entry.get('limit'), int) and entry['limit'] > 0

    def record_exhausted(self, dungeon, stage, view, *, now=None, observed_at=None):
        """记录一次「本周可收取次数为 0」的观测。

        只接受同副本的 WeeklyView，且 remaining 必须为 0。周次取自观测时刻
        observed_at（缺省为 now 或当前时间）；如果同时给出 now（写入时刻）且两者
        跨了 ISO 周，拒绝写入，避免把上一周的耗尽记到新一周。
        """
        if not isinstance(view, WeeklyView) or view.title != dungeon or dungeon not in DUNGEONS:
            raise ValueError('无效的重案回顾记录')
        if view.remaining != 0:
            raise ValueError('只有本周可收取次数为 0 才能记录为已用尽')
        if view.limit <= 0:
            raise ValueError('无效的重案回顾记录')
        if now is not None and observed_at is not None and week_key(now) != week_key(observed_at):
            raise ValueError('观测与写入跨周，拒绝写入')
        stamp = observed_at or now or datetime.now().astimezone()
        data, problem = self._read()
        if problem is not None:
            raise ValueError(problem)
        exhausted = data.get('exhausted', {})
        exhausted[dungeon] = {
            'week': week_key(stamp),
            'stage': stage,
            'remaining': 0,
            'limit': int(view.limit),
            'recorded_at': stamp.isoformat(timespec='seconds'),
        }
        data['exhausted'] = exhausted
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.path.parent, delete=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            temp = Path(handle.name)
        temp.replace(self.path)

    def describe(self, *, now=None):
        """给设置页的账本按钮显示当前 ISO 周的耗尽记录。"""
        data, problem = self._read()
        if problem is not None:
            return f'账本异常：{problem}。请勿直接清除未知格式的文件。'
        current_week = week_key(now)
        rows = []
        for dungeon in DUNGEONS:
            entry = data.get('exhausted', {}).get(dungeon)
            if not isinstance(entry, dict) or entry.get('week') != current_week:
                continue
            rows.append(f"{dungeon} · {entry.get('stage', '未知阶段')}：已记录用尽"
                        f"（0/{entry.get('limit', '?')}）")
        if not rows:
            return f'{current_week} 暂无本周重案回顾耗尽缓存。'
        return f'{current_week} 本周已记录用尽：\n' + '\n'.join(rows) + '\n\n仅代表本机记录，不是游戏实际次数。'

    def clear_current_week(self, *, now=None):
        """清除当前 ISO 周的耗尽缓存，返回移除的条目数；其它周数据不动。"""
        data, problem = self._read()
        if problem is not None:
            raise ValueError(problem)
        current_week = week_key(now)
        exhausted = data.get('exhausted', {})
        kept = {dungeon: entry for dungeon, entry in exhausted.items()
                if not (isinstance(entry, dict) and entry.get('week') == current_week)}
        removed = len(exhausted) - len(kept)
        if removed == 0:
            return 0
        data['exhausted'] = kept
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(data, ensure_ascii=False, indent=2) + '\n'
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=self.path.parent, delete=False) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            temp = Path(handle.name)
        temp.replace(self.path)
        return removed
