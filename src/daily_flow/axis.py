"""轴：谁上场、依次按什么、打多久。提醒和程序打共用；只有数据，不发送输入。

文字格式：每行一个人，后面是他上场后依次做的事。「?」表示没亮就跳过，「+」表示紧跟上一步按、不等它放完（合轴）。

    名称: 灰姑娘队
    队伍: 灰姑娘, 考狄莱, 馨西亚二世, 库拉蒂
    [启动]
    库拉蒂 技能, 绝技?
    [循环]
    考狄莱 绝技?, 技能
    +灰姑娘 奇袭技, 绝技{等黄圈再按}, 普攻 12秒, 处决?
"""
import re
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path

from src.daily_flow.char_catalog import is_huginn, resolve_character

FOLDER = Path(__file__).resolve().parents[2]/'configs'/'axes'
EMPTY = '空'  # 队伍里还没选人的位置，留着占位，后面的人不会往前挪
SWITCH_APART = .4  # 游戏里两次切人至少隔这么久，按早了没反应（实测隔 0.35 秒 4 次都不认，0.4 秒 4 次都认）
COMBO = ('attack', 'charge', 'hold')  # 相邻的这些格子算一串普攻
DEFENCE = ('rmb', 'shift')


@dataclass(frozen=True)
class Kind:
    name: str
    key: str            # slot 用队伍位置 1～4，空表示不用按
    label: str          # 显示用的键名
    seconds: float = 0  # 默认时长；0 表示按一下
    longest: float = 0
    aliases: tuple = ()
    lit: bool = False   # 亮了才能用，可以选「没亮就跳过」


# v0.0.41 遇到不认识的动作会拒绝整条轴。保存、复制和分享仍用原名。
_FILE_NAMES = {'ambush': '奇袭', 'hold_skill': '长按技能', 'charge': '长按普攻'}
KINDS = {
    'switch': Kind('切人', 'slot', ''),
    'ambush': Kind('奇袭技', 'slot', '', aliases=(_FILE_NAMES['ambush'],)),
    'finish': Kind('处决', 'f', 'F', aliases=('f',), lit=True),
    'skill': Kind('技能', 'e', 'E', aliases=('e', '战技', '点按技能'), lit=True),
    'hold_skill': Kind('技能长按', 'e', 'E', 1., 10., (_FILE_NAMES['hold_skill'], '长按e'), True),
    'ultimate': Kind('绝技', 'q', 'Q', aliases=('q', '大招', '终结技'), lit=True),
    'attack': Kind('普攻', 'lmb', '左键', 1.5, 90., ('a', '平a', '点按普攻')),
    'charge': Kind('蓄力', 'lmb', '左键', 1., 10., (_FILE_NAMES['charge'], '重击', '长按a')),
    'hold': Kind('按住普攻', 'lmb', '左键'),
    'release': Kind('松开普攻', 'lmb', '左键'),
    'gauge': Kind('普攻到充满', 'lmb', '左键', 15., 90., ('充满', '攒满')),
    'dodge': Kind('闪避', 'shift', 'Shift', aliases=('shift',)),
    'wait': Kind('等待', '', '', .5, 30., ('等',)),
}
_NAMES = {alias: kind for kind, info in KINDS.items() for alias in (info.name.casefold(), *info.aliases)}
_SECTIONS = {'启动': 'opening', '开场': 'opening', '起手': 'opening', '循环': 'loop'}
_CELL = re.compile(r'([+＋,，、;；])([^+＋,，、;；{}]*)(?:\{([^{}]*)\})?\s*')
_ITEM = re.compile(r'(?P<name>[^\d?？\s][^?？\s\d]*)\s*(?P<skip>[?？])?\s*'
                   r'(?:(?P<taps>[1-9]\d{0,3})\s*下\s*)?(?:(?P<sec>\d+(?:\.\d+)?)\s*(?:秒|s)?)?\s*'
                   r'(?:第\s*(?P<counts>[1-9]\d{0,3})\s*下起算数)?\s*(?P<late>[?？])?',
                   re.I)


@dataclass(frozen=True)
class Step:
    kind: str
    slot: int = 0        # 切人和奇袭技：队伍里第几个
    seconds: float = 0.
    optional: bool = False
    joined: bool = False  # 合轴：紧跟上一步按，不等它放完
    note: str = ''
    taps: int = 0       # 普攻次数。没写就沿用游戏模式的打法
    counts: int = 0     # 从这一串的第几下起算数。没写就要打完

    @property
    def switches(self):
        return KINDS[self.kind].key == 'slot'

    @property
    def key(self):
        return str(self.slot) if self.switches else KINDS[self.kind].key


@dataclass(frozen=True)
class Axis:
    """n 从 0 数起，是整场里的第几步。启动只打一遍，有循环时一直重复循环段，n 可以超过步骤总数。"""
    name: str = '新的轴'
    team: tuple = ()     # 按队伍 1～4 的顺序
    opening: tuple = ()
    loop: tuple = ()

    @property
    def steps(self):
        return self.opening + self.loop

    def at(self, n):
        """没有循环时，启动打完就没有下一格。"""
        steps = self.steps
        if n < len(steps):
            return steps[n]
        if self.loop:
            return self.loop[(n-len(self.opening)) % len(self.loop)]

    @cached_property
    def _entries(self):
        """回放逐帧查在场角色。启动和第一圈的上场位置只排一次。"""
        entries, last = [], None
        for i, step in enumerate(self.steps):
            if step.switches:
                last = i
            entries.append(last)
        return entries

    def entry(self, n):
        """第 n 步的人是在第几步上场的；没写谁上场时为 None。"""
        if 0 <= n < len(self._entries):
            return self._entries[n]
        if self.loop:
            return next((i for i in range(n, -1, -1) if self.at(i).switches), None)

    def slot(self, n):
        """第 n 步该由谁在场。"""
        entry = self.entry(n)
        return 0 if entry is None else self.at(entry).slot

    def holding(self, n):
        """走到第 n 步之前，左键是不是还该按着。每段结束前必须松开。"""
        for i in range(n-1, max(-1, n-len(self.steps)-1), -1):
            step = self.at(i)
            if not step.switches and step.kind != 'wait':
                return step.kind == 'hold'
        return False

    def group(self, n):
        """和第 n 步连着按的是第几步到第几步；没有合轴时就是它自己。"""
        first = last = n
        while first > 0 and self.at(first).joined and n-first < len(self.steps):
            first -= 1
        while last+1 < len(self.steps) or self.loop:
            if not self.at(last+1).joined or last-n >= len(self.steps):
                break
            last += 1
        return first, last


class AxisError(ValueError):
    def __init__(self, problems):
        super().__init__('；'.join(problems))
        self.problems = list(problems)


def make(kind, slot=0):
    return Step(kind, slot, KINDS[kind].seconds)


def number(value):
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def _action(step, name):
    count = f' {step.taps}下' if step.taps else ''
    counts = f' 第{step.counts}下起算数' if step.counts else ''
    return name + count + (f' {number(step.seconds)}秒' if step.seconds else '') + counts


def describe(step, team=()):
    """一步的短说明，如「切到汀思黎」「普攻 1.5秒」。"""
    if step.switches:
        action = '用奇袭技换上' if step.kind == 'ambush' else '切到'
        return f'{action}{team[step.slot-1] if 0 < step.slot <= len(team) else f" {step.slot} 号位"}'
    return _action(step, KINDS[step.kind].name)


def how(step, team=(), *, holding=False):
    """照着做的一句话，先说按什么：「按 3 · 换库拉蒂」「按住 E 1.8 秒 · 技能长按」。"""
    info, time = KINDS[step.kind], f' {number(step.seconds)} 秒' if step.seconds else ''
    if step.kind == 'attack':
        words = f'点左键 {step.taps} 下 · 普攻{time}' if step.taps else f'连点左键{time} · 普攻'
        counts = f'（第 {step.counts} 下起算数）' if step.counts else ''
        return words+counts
    if step.kind == 'wait' and holding:
        return f'继续按住左键{time}'
    if step.kind == 'ambush':
        return f'等满环按 {step.key} · {describe(step, team)}'
    if step.kind == 'switch':
        return f'按 {step.slot} · 换{team[step.slot-1] if 0 < step.slot <= len(team) else "人"}'
    return {'hold_skill': f'按住 E{time} · {info.name}', 'charge': f'按住左键{time} · {info.name}',
            'hold': '按住左键，切人时别松手', 'release': '松开左键 · 重击',
            'gauge': '连点左键 · 打到圆盘变金色', 'wait': f'先停手{time}'}.get(step.kind) or f'按 {info.label} · {info.name}'


def official(name):
    """角色的统一写法；名录里没有的新角色按原样保留。"""
    info = resolve_character(name)
    return info.zh_name if info else name.strip()


def team_name(name):
    """轴里保留海基的名字，让切人提示能显示男侦探。"""
    return '海基' if is_huginn(name) else official(name)


def check(axis):
    """不能开打的地方，逐条用大白话说明；没有问题时为空。"""
    found = []
    people = [official(name) for name in axis.team if name != EMPTY]
    if not people:
        found.append('还没选队伍')
    if len(set(people)) != len(people):
        found.append('队伍里有重复的角色')
    if not axis.steps:
        found.append('启动和循环都没有步骤')
    for title, steps in (('启动', axis.opening), ('循环', axis.loop)):
        holding = False
        counts = taps = 0
        automatic = False
        if steps and not steps[0].switches:
            found.append(f'「{title}」的第一步要先选谁上场')
        for i, step in enumerate(steps, 1):
            info = KINDS[step.kind]
            if step.kind not in COMBO:
                counts = taps = 0
                automatic = False
            if step.kind == 'attack':
                taps += step.taps
                automatic |= not step.taps
            if step.counts:
                if step.kind != 'attack' or not 1 <= step.counts <= 9000 or counts:
                    found.append(f'「{title}」第 {i} 步：每串普攻只能填一次「第几下起算数」，范围是 1 到 9000')
                counts = step.counts
            if counts and (i == len(steps) or steps[i].kind not in COMBO) and not automatic and counts > taps:
                found.append(f'「{title}」第 {i} 步：起算的次数不能超过这一串的普攻次数')
            if step.taps and (step.kind != 'attack' or not 1 <= step.taps <= step.seconds*100+1e-6):
                found.append(f'「{title}」第 {i} 步：只有普攻能写次数，每下至少留 0.01 秒')
            if step.kind == 'release':
                if not holding:
                    found.append(f'「{title}」第 {i} 步：松开普攻前要先按住普攻')
                holding = False
            elif holding and not step.switches and step.kind != 'wait':
                found.append(f'「{title}」第 {i} 步：按住普攻和松开普攻之间只能切人、奇袭技或等待')
            elif step.kind == 'hold':
                holding = True
            if step.switches and not (0 < step.slot <= len(axis.team) and axis.team[step.slot-1] != EMPTY):
                found.append(f'「{title}」第 {i} 步：队伍里没有 {step.slot} 号位')
            elif info.longest and not 0 < step.seconds <= info.longest:
                found.append(f'「{title}」第 {i} 步：{info.name}的时间要在 0 到 {info.longest:g} 秒之间')
        if holding:
            found.append(f'「{title}」结束前要加上「松开普攻」')
    changes = len({s.slot for s in axis.loop if s.switches}) > 1 and any(s.kind == 'hold' for s in axis.loop)
    if axis.loop and not changes and not any(s.seconds or KINDS[s.kind].lit and not s.optional for s in axis.loop):
        found.append('循环里至少要有一步普攻、等待，或必须放出来的技能')
    return found


def _slot(word, team):
    if word in ('1', '2', '3', '4'):
        return int(word)
    name = official(word)
    team = tuple(map(official, team))
    return team.index(name)+1 if name in team else 0


def check_note(note):
    if len(note) > 20 or not note.isprintable() or any(c in note for c in '{}#'):
        raise AxisError(['备注只能写一行，最多 20 个字，不能含有 {、}、# 或控制字符'])


def parse(text, *, draft=False):
    """读文字格式的轴。有任何看不懂的地方就抛 AxisError，列出全部行号和原因。draft：还没编完的也能读。"""
    name, team, parts, section, problems = '', (), {'opening': [], 'loop': []}, 'loop', []
    for n, raw in enumerate(text.replace('\ufeff', '').splitlines(), 1):
        line = raw.split('#')[0].strip()
        if not line:
            continue
        title = re.fullmatch(r'[\[【]\s*(.+?)\s*[\]】]', line)
        if title:
            section = _SECTIONS.get(title[1])
            if section is None:
                problems.append(f'第 {n} 行：不认识的段落「{title[1]}」，只有「启动」和「循环」')
                section = 'loop'
            continue
        head = re.fullmatch(r'(名称|队伍)\s*[:：]\s*(.*)', line)
        if head and head[1] == '名称':
            name = head[2].strip()
            continue
        if head:
            team = tuple(team_name(v) for v in re.split(r'[,，、/]', head[2]) if v.strip())
            if len(team) > 4:
                problems.append(f'第 {n} 行：队伍最多 4 个人')
            continue
        person = re.fullmatch(r'([+＋]?)\s*([^\s:：+＋]+)[\s:：]*(.*)', line)
        if not person:
            problems.append(f'第 {n} 行：看不懂「{line}」')
            continue
        steps, who = parts[section], person[2]
        if who != EMPTY:  # 还没选谁上场的步骤写在「空」后面，check 会提醒
            slot = _slot(who, team)
            if not slot:
                problems.append(f'第 {n} 行：队伍里没有「{who}」' if team else f'第 {n} 行：要先写「队伍: …」')
                continue
            steps.append(Step('switch', slot, joined=bool(person[1])))
        # 先读完整的一格，备注里的加号和逗号不分步。人名后紧接的切人或奇袭技就是上场那格。
        actions, pos = ','+person[3], 0
        while pos < len(actions):
            cell = _CELL.match(actions, pos)
            if not cell:
                problems.append(f'第 {n} 行：备注要用一对 {{ }} 括起来，不能含有 {{、}} 或 #')
                break
            mark, item, note = cell.groups('')
            first, pos = pos == 0, cell.end()
            try:
                check_note(note)
            except AxisError as error:
                problems.append(f'第 {n} 行：{error}')
                continue
            item = item.strip()
            if first and who != EMPTY and _NAMES.get(item) in ('switch', 'ambush'):
                steps[-1] = replace(steps[-1], kind=_NAMES[item], note=note)
                continue
            if not item and cell[3] is None:
                continue
            found = _ITEM.fullmatch(item)
            kind = found and _NAMES.get(found['name'].casefold())
            if not kind or KINDS[kind].key == 'slot':
                problems.append(f'第 {n} 行：不认识的动作「{item}」')
                continue
            info = KINDS[kind]
            taps = int(found['taps'] or 0)
            if taps and (kind != 'attack' or not found['sec']):
                problems.append(f'第 {n} 行：只有普攻能写次数，还要写秒数')
            seconds = float(found['sec']) if found['sec'] and info.seconds else info.seconds
            if seconds != round(seconds, 2):
                problems.append(f'第 {n} 行：秒数最多写两位小数')
            steps.append(Step(kind, 0, seconds, info.lit and bool(found['skip'] or found['late']),
                              mark in '+＋', note, taps, int(found['counts'] or 0)))
    axis = Axis(name or '新的轴', team, tuple(parts['opening']), tuple(parts['loop']))
    problems = problems or ([] if draft else check(axis))
    if problems:
        raise AxisError(problems)
    return axis


def dump(axis):
    """写成 parse 能读回来的文字。"""
    lines = [f'名称: {axis.name}', f'队伍: {", ".join(axis.team)}']
    for title, steps in (('启动', axis.opening), ('循环', axis.loop)):
        if not steps:
            continue
        lines.append(f'[{title}]')
        first = None
        for step in steps:
            check_note(step.note)
            note = '{'+step.note+'}' if step.note else ''
            action = _FILE_NAMES.get(step.kind, KINDS[step.kind].name)
            if step.switches:
                name = axis.team[step.slot-1] if 0 < step.slot <= len(axis.team) else EMPTY
                lines.append('+'*step.joined
                             + (str(step.slot) if name == EMPTY or re.search(r'[\s:：+＋]', name) else name))
                first = step.kind == 'switch' and not note
                if not first:
                    lines[-1] += ' ' + action + note
                continue
            if first is None:
                lines.append(EMPTY)
                first = True
            mark = (' ' if first else '')+'+' if step.joined else ' ' if first else ', '
            lines[-1] += mark + _action(step, action) + '?'*step.optional + note
            first = False
    return '\n'.join(lines) + '\n'


class Track:
    """打到第几步。提醒和程序打共用同一个，中途换手时接着走。"""

    def __init__(self, axis):
        self.axis, self.n = axis, 0
        self.before = 0  # 这一串前面几格已经打完的普攻次数

    step = property(lambda self: self.axis.at(self.n))

    def ahead(self):
        """从下一步起往后的一整圈。"""
        return range(self.n+1, max(self.n, len(self.axis.opening)-1)+len(self.axis.loop)+1)

    def _combo(self, n):
        """第 n 格是不是普攻。只写了启动的轴，打完以后没有下一格。"""
        step = self.axis.at(n)
        return step is not None and step.kind in COMBO

    def go(self, to, hits):
        if to == self.n+1 and self._combo(self.n) and self._combo(to):
            self.before += hits
        elif to != self.n:  # 同一格重新蓄力，保留前面打完的次数
            self.before = 0
        self.n = to

    def restart(self, hits):
        """防御后从哪格重打。返回 None 时接着原进度打。"""
        if not self._combo(self.n):
            return
        first = last = self.n
        while first and self._combo(first-1):
            first -= 1
        while self._combo(last+1):
            last += 1
        if self.n == last and self.step.taps and hits >= self.step.taps:
            return
        counts = max(self.axis.at(i).counts for i in range(first, last+1))
        if not counts or self.before+hits < counts:
            return first
        if self.step.kind == 'charge':
            return self.n


class Store:
    """configs/axes 里的轴，一条一个文本文件；另记正在用哪一条。"""
    USING = '正在使用.txt'
    LONGEST = 40  # 文件名只取名字的前这么多字

    def __init__(self, folder=FOLDER):
        self.folder = Path(folder)

    def _file(self, name):
        return self.folder/(re.sub(r'[\\/:*?"<>|\r\n\t]', '_', name).strip(' .')[:self.LONGEST] + '.axis')

    def names(self):
        return sorted(p.stem for p in self.folder.glob('*.axis')) if self.folder.is_dir() else []

    def load(self, name, *, draft=False):
        """读不出来时抛 AxisError 或 OSError。"""
        return replace(parse(self._file(name).read_text('utf-8'), draft=draft), name=name)

    def free(self, name):
        """不和已有的重名，按实际存成的文件名比较。

        文件名只取前 LONGEST 个字：名字太长时先截短，给序号留出位置，序号才不会被截掉。
        否则一直撞上同一个文件，永远找不到空名字（#431）。"""
        names, n, found = {v.casefold() for v in self.names()}, 2, name
        while self._file(found).stem.casefold() in names:
            mark = f' {n}'
            found, n = name[:self.LONGEST-len(mark)] + mark, n+1
        return found

    def save(self, axis):
        path = self._file(axis.name)
        self.folder.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(axis), 'utf-8')
        return path.stem

    def delete(self, name):
        self._file(name).unlink(missing_ok=True)

    def using(self):
        path = self.folder/self.USING
        name = path.read_text('utf-8').strip() if path.is_file() else ''
        if not name and path.is_file():  # 只录过轴，还没选用
            return ''
        names = self.names()
        return name if name in names else names[0] if names else ''

    def use(self, name):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder/self.USING).write_text(name, 'utf-8')
