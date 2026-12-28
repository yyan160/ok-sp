"""打轴录制。只记按键和轮盘、图标的读数，不留画面。结束后按同一只表对齐。"""
from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from statistics import median

from src.daily_flow.axis import Axis, AxisError, EMPTY, KINDS, Step, check, official
from src.daily_flow.axis_follow import DARK, REFUSED
from src.daily_flow.axis_play import JOINED, LANDED, SETTLE, TAP, Play, Seen
from src.daily_flow.axis_sender import Replay
from src.daily_flow.char_catalog import zh_name
from src.daily_flow.modules import team_wheel

GAP = .25
TOLERANCE = .4
MAX_COMPARISONS = 60000
NO_LOOP = '没找到重复的一轮，先把整段当作循环。开场只打一遍的，选中后面那格点「从这里循环」。'


@dataclass
class Action:
    kind: str
    slot: int
    at: float
    end: float  # 松手，或轮盘确认切人的时刻
    taps: tuple = ()


def _round(seconds):
    return int(seconds*100+.500001)/100


class Recording:
    def __init__(self, team):
        self.team = team
        self.pictures = []
        self.keys = []
        self.held = set()
        self.end = None
        self.ignored = Counter()
        self.reasons = Counter()
        self.total = self.omitted = 0
        self.simple = False
        self.problem = None
        self.prompted = False   # 录的时候出过化解或闪避提示。核对只看按键，不重放这些
        self.report = self.cut = ''
        self.checked = False
        self.repeats = False    # 有没有找到重复的一轮

    def look(self, now, seen, dodge=False):
        self.pictures.append((now, seen, dodge))

    def read(self, frame, state):
        team = self.team
        size = len(self.team) or 4
        slot = team_wheel.active(frame, 4)
        if slot and size < 4:
            team += (EMPTY,)*(4-size)
            size = 4
        elif not slot and size < 4:
            slot = team_wheel.active(frame, size) if size > 1 else 1
        if slot and not self.checked:
            self.checked = True
            wheel = team_wheel._people().recognize_wheel(frame, min_score=team_wheel.SURE)
            names = list(team or (EMPTY,)*size)
            if wheel:
                for i, member in enumerate(wheel.members[:size]):
                    if member and official(names[i]) != zh_name(member):
                        names[i] = zh_name(member)
            team = tuple(names)
        seen = Seen(slot, skill=state['skill_ready'], skill_dark=state['skill_dim'],
                    ultimate=state['ultimate_ready'], ultimate_dark=state['ultimate_dim'],
                    full=bool(slot and team_wheel.charged(frame)), finish=state.get('finish'))
        return team, seen

    def press(self, key, now):
        self.held.add(key)
        self.keys.append((now, key, True))

    def release(self, key, now):
        if key in self.held:
            self.held.remove(key)
            self.keys.append((now, key, False))

    def words(self, now):
        first = next((at for at, _, down in self.keys if down), now)
        return f'录制中 · {max(0, int(now-first))} 秒'

    def _presses(self):
        held = {}
        presses = []
        for at, key, down in sorted(self.keys, key=lambda event: event[0]):
            if at > self.end:
                if down:
                    self.reasons['战斗已结束'] += 1
                continue
            if down:
                held[key] = len(presses)
                presses.append((key, at, self.end))
            elif key in held:
                i = held.pop(key)
                presses[i] = key, presses[i][1], at
        return presses

    def _switch(self, i, at, slot, target):
        if slot == target:
            return
        for j in range(i+1, len(self.pictures)):
            when, seen, _ = self.pictures[j]
            if when > self.end:
                return
            if seen.slot and seen.slot != slot:
                return when if seen.slot == target else None
            if seen.slot and when-at >= REFUSED:
                return

    def _actions(self):
        self.reasons = self.ignored.copy()
        self.total = self.ignored.total()+sum(down for _, _, down in self.keys)
        actions, last = [], {}
        times = [t for t, _, _ in self.pictures]
        slot = None
        for key, at, up in self._presses():
            i = bisect_right(times, at)-1
            if i < 0:
                self.reasons['还没看到战斗'] += 1
                continue
            _, seen, dodge = self.pictures[i]
            fresh = at-times[i] <= DARK
            if key == 'rmb' or key == 'shift' and fresh and dodge:
                self.reasons['化解' if key == 'rmb' else '提示闪避'] += 1
                continue
            if not slot:
                slot = next((self.pictures[j][1].slot for j in range(i, -1, -1) if self.pictures[j][1].slot), None)
            if key.isdigit():
                accepted = self._switch(i, at, slot, int(key))
                if accepted is None:
                    self.reasons['切人未确认'] += 1
                    continue
                slot = int(key)
                kind = 'ambush' if fresh and seen.full else 'switch'
                actions.append(Action(kind, slot, at, accepted))
                continue
            if not slot:
                self.reasons['看不清轮盘'] += 1
                continue
            if key in ('e', 'q', 'f'):
                kind = {'e': 'skill', 'q': 'ultimate', 'f': 'finish'}[key]
                if not fresh or seen.slot != slot:
                    self.reasons['看不清图标'] += 1
                    continue
                if not getattr(seen, kind):
                    self.reasons[KINDS[kind].name+'没亮'] += 1
                    continue
                # 同一张图亮着时连按，只认第一下。
                previous = last.get((slot, key), -1e9)
                if previous >= times[i] or at-previous < SETTLE-1e-6:
                    self.reasons['重复按'+KINDS[kind].name] += 1
                    continue
                last[slot, key] = at
                if key == 'e' and up-at >= GAP-1e-6:
                    kind = 'hold_skill'
            elif key == 'shift':
                kind = 'dodge'
            else:
                kind = 'lmb'
            actions.append(Action(kind, slot, at, up))
        self.omitted = self.reasons.total()
        return _left(actions)

    def summary(self):
        reasons = '、'.join(f'{name} {count}' for name, count in self.reasons.items() if count)
        return (f'按了 {self.total} 下，入轴 {self.total-self.omitted} 下，略过 {self.omitted} 下'
                + (f'（{reasons}）' if reasons else '')+'。'+self.cut)

    def order(self):
        actions = self._actions()
        self.report = ''
        self.problem = None
        if not actions:
            return None
        cells = _cells(actions)
        found = _split(cells, actions)
        self.repeats = bool(found)
        opening, loop, starts = found or ((), _section(cells), [0])
        order = Axis(datetime.now().strftime('录的 %m-%d %H：%M'), self.team, opening, loop)
        problems = check(order)
        if problems:
            self.report = '暂时不能核对：'+problems[0]+'。'
        else:
            self.verify(order, actions, starts)
        return order

    def verify(self, order, actions, starts):
        """每一圈都用当时的画面重排一次。只核对按下和长按的松手，点按的松手由程序负责。"""
        self.played = 0
        differences, warnings = [], []
        bounds = [0]+starts[1:]+[len(actions)]
        for r, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
            start = actions[a].at
            end = actions[b].at if b < len(actions) else self.end
            first = len(order.opening) if a else 0
            events = self._replay(order, first, start, end)
            self.played += sum(e.down for e in events)
            problem = None
            largest = 0.
            i = 0
            for n, keys in _expected(order, first, actions[a:b]):
                actual = []
                while i < len(events) and events[i].n == n:
                    actual.append(events[i])
                    i += 1
                wrong = len(actual) != len(keys)
                for event, (at, key, down) in zip(actual, keys):
                    if (event.key, event.down) != (key, down):
                        wrong = True
                        continue
                    diff = abs(event.at-at)
                    differences.append(diff)
                    largest = max(largest, diff)
                    wrong |= diff > (.1 if self.repeats else .03)+1e-7
                if wrong and problem is None:
                    problem = n
            if problem is None and i < len(events):
                problem = events[i].n
            if problem is not None:
                opening = len(order.opening)
                part, index = ('启动', problem) if problem < opening else ('循环', problem-opening)
                if self.problem is None:
                    self.problem = problem
                reason = f'没对上，本轮最多差 {largest:.2f} 秒' if largest > .1 else '没对上'
                warnings.append((f'第 {r} 轮' if self.repeats else '')+f'{part}第 {index+1} 格{reason}')
        self.largest = max(differences, default=0.)
        self.middle = median(differences) if differences else 0.
        result = '，'.join(warnings) or '按键一下不差'
        times = f'时间最多差 {self.largest:.2f} 秒，中位差 {self.middle:.2f} 秒' if differences else '没有对应按键'
        self.report = f'核对过：{result}，{times}，回放 {self.played} 下。'
        if self.prompted:
            self.report += '录的时候出过化解或闪避提示，核对没有算进去，程序打到那里会先应对。'

    def _replay(self, order, first, start, end):
        play = Play(order)
        play.track.n = first
        sender = Replay(play)
        times = [t for t, _, _ in self.pictures]
        try:
            for t, seen, _ in self.pictures[bisect_right(times, start)-1:]:
                if t > end:
                    break
                sender.clock.advance(max(t, start))
                if play.track.n >= len(order.steps):
                    break
                sender.fill(replace(seen), self.simple, False)
            sender.clock.advance(end+.005)
            sender.check()
        finally:
            sender.close()
        return [e for e in sender.events if e.n < len(order.steps) and
                (e.down or order.at(e.n).kind in ('release', 'charge', 'hold_skill'))]


def _expected(order, first, actions):
    """对齐原始按键和格子。补上的上场角色、等待、这一轮没放的可选技能都没有按键。"""
    i = 0
    for n in range(first, len(order.steps)):
        step = order.at(n)
        act = actions[i] if i < len(actions) else None
        keys = []
        if act and (act.kind == step.kind or step.switches and act.kind in ('switch', 'ambush')):
            key = str(act.slot) if step.switches else KINDS[act.kind].key
            key = 'left' if key == 'lmb' else key
            keys = [(at, key, act.kind != 'release') for at in act.taps or (act.at,)]
            if act.kind in ('charge', 'hold_skill'):
                keys.append((act.end, key, False))
            i += 1
        yield n, keys


def _left(actions):
    """等切人确认后再拆左键。松手时可能已经换了好几个人。"""
    result = []
    for i, act in enumerate(actions):
        if act.kind == 'lmb':
            switched = None
            for j in range(i+1, len(actions)):
                other = actions[j]
                if other.at >= act.end:
                    break
                if other.kind in ('switch', 'ambush'):
                    switched = other.slot
            if switched:
                result.append(replace(act, kind='hold', end=act.at))
                result.append(Action('release', switched, act.end, act.end))
                continue
            if act.end-act.at >= GAP-1e-6:
                act.kind = 'charge'
            else:
                act.kind = 'attack'
        result.append(act)
    return _group(sorted(result, key=lambda a: a.at))


def _group(actions):
    """每格从第一下开始均分。末尾没有下一键时，按这一串的间隔补足最后一下。"""
    result = []
    i = 0
    start = actions[0].at if actions else 0.
    while i < len(actions):
        act = actions[i]
        if act.kind != 'attack':
            result.append(act)
            i += 1
            continue
        j = i+1
        first = _round(act.at-start)
        low, high = 0., KINDS['attack'].longest
        while (j < len(actions) and actions[j].kind == 'attack'
               and actions[j].at-actions[j-1].end < GAP-1e-6 and actions[j].at-act.at < KINDS['attack'].longest):
            # 所有点都要落在同一节拍的前后 0.03 秒内。没有交集就不用再试更长的串。
            dt = actions[j].at-start-first
            low = max(low, (dt-.03)/(j-i))
            high = min(high, (dt+.03)/(j-i))
            if low >= high:
                break
            j += 1
        while True:
            last = actions[j-1]
            count = j-i
            end = max(last.end, last.at+TAP) if count == 1 else last.at+(last.at-act.at)/(count-1)
            if j < len(actions):
                after = actions[j].at
                if after-last.end < GAP-1e-6 or after < end:
                    end = after
            taps = tuple(a.at for a in actions[i:j])
            length = _round(end-start)-first
            if count == 1 or (length <= KINDS['attack'].longest and
                              all(abs(first+n*length/count-(at-start)) < .03-1e-7 for n, at in enumerate(taps))):
                break
            j -= 1
        result.append(replace(act, end=end, taps=taps))
        i = j
    return result


@dataclass
class Cell:
    slot: int
    step: Step
    wait: float = 0.  # 到下一次按键还要等多久。末尾没有下一次，不能据此判断要等多久。


def _cells(actions):
    """每格保留在场位置供找循环。按离起点的时刻取整，避免每格的误差累加。"""
    cells = []
    start = actions[0].at
    counted = any(a.taps for a in actions)
    cursor = 0.
    for i, act in enumerate(actions):
        at = _round(act.at-start)
        gap = round(at-cursor, 2)
        if gap > 0:
            cells[-1].wait = gap
            cursor = at
        switch = act.kind in ('switch', 'ambush')
        joined = bool(i and switch and act.at-actions[i-1].at <= JOINED+1e-6)
        seconds = 0.
        if KINDS[act.kind].seconds:
            end = _round(act.end-start)
            if act.kind == 'attack' and i+1 < len(actions):
                end = min(_round(actions[i+1].at-start), end)
            seconds = max(.01, round(end-at, 2))
            cursor += seconds
        elif switch:
            # 写了次数的轴统一预留切人时间，不能把录制时碰巧等了几帧写进节奏。
            cursor = max(cursor, at+LANDED if counted else _round(act.end-start))
        elif act.kind not in ('hold', 'release'):
            quick = i+1 < len(actions) and actions[i+1].at-act.at <= JOINED+1e-6
            cursor += JOINED if quick and actions[i+1].kind in ('switch', 'ambush') else SETTLE
        step = Step(act.kind, act.slot if switch else 0, seconds, joined=joined, taps=len(act.taps))
        cells.append(Cell(act.slot, step))
    return cells


def _section(cells):
    if not cells:
        return ()
    steps = [] if cells[0].step.switches else [Step('switch', cells[0].slot)]
    for cell in cells:
        steps.append(cell.step)
        if cell.wait:
            steps.append(Step('wait', seconds=cell.wait))
    return tuple(steps)


def mark_loop(order, index):
    """整段当作循环时，从第 index 格起才重复，前面的只在开场打一遍。"""
    if order.holding(index):
        raise AxisError(['这里还没松开普攻，请选「按住普攻」这一格或松开后的格子。'])
    steps = order.loop[index:]
    if not steps[0].switches:
        steps = (Step('switch', order.slot(index)), *steps)
    candidate = replace(order, opening=order.loop[:index], loop=steps)
    problems = check(candidate)
    if problems:
        raise AxisError(problems)
    return candidate


def _same(a, b):
    """圆盘满没满每圈不一定一样，奇袭技和切人按的是同一个键，算同一步。"""
    return (a.slot == b.slot and a.step.taps == b.step.taps and
            (a.step.kind == b.step.kind or a.step.switches and b.step.switches))


def _match(columns, cells, pos):
    """对齐下一圈。只有后面的动作也对得上，才认定有一圈少放了技能。"""
    matched = []
    for i, (cell, lengths, waits) in enumerate(columns):
        if pos == len(cells):
            return
        if not _same(cell, cells[pos]):
            if KINDS[cell.step.kind].lit and i+1 < len(columns) and _same(columns[i+1][0], cells[pos]):
                matched.append((replace(cell, step=replace(cell.step, optional=True)), lengths, waits))
                continue
            extra = cells[pos]
            if not (KINDS[extra.step.kind].lit and pos+1 < len(cells) and _same(cell, cells[pos+1])):
                return
            matched.append((replace(extra, step=replace(extra.step, optional=True)), [extra.step.seconds], [extra.wait]))
            pos += 1
        if cell.step.kind != cells[pos].step.kind:
            cell = replace(cell, step=replace(cell.step, kind='switch'))
        lengths = lengths+[cells[pos].step.seconds]
        if pos+1 < len(cells):
            waits = waits+[cells[pos].wait]
        if any(max(v)-min(v) > TOLERANCE+1e-6 for v in (lengths, waits)):
            return
        matched.append((cell, lengths, waits))
        pos += 1
    return pos, matched


def _split(cells, actions):
    """取连续重复覆盖最多动作的一段。同样长时取最短的一圈。"""
    # 只有亮了才能用的技能可以增减。其余动作每圈一样多，必须能整分到末尾。
    required = [0]
    for cell in cells:
        required.append(required[-1] + (not KINDS[cell.step.kind].lit))
    left = MAX_COMPARISONS
    holding = False
    for start, cell in enumerate(cells):
        if cell.step.kind == 'release':
            holding = False
            continue
        if holding:
            continue
        holding = cell.step.kind == 'hold'
        total = required[-1]-required[start]
        for second in range(start+2, len(cells)-1):
            left -= 1
            if left < 0:
                return
            count = required[second]-required[start]
            if count*2 > total:
                break
            if total and (not count or total%count):
                continue
            if not _same(cell, cells[second]):
                continue
            # 每格至多比较三次（本格、少一个技能、多一个技能）。建表前先扣第一圈。
            left -= 3*(second-start)
            if left < 0:
                return
            columns = [(item, [item.step.seconds], [item.wait]) for item in cells[start:second]]
            pos = second
            starts = [start]
            while (match := _match(columns, cells, pos)):
                starts.append(pos)
                pos, columns = match
                if pos == len(cells):
                    break
                # 核对时长还要回看前几圈。长串同键也不能一直往下试。
                left -= 3*len(columns) + pos-start
                if left < 0:
                    return
            # 末尾哪怕只多一键，也不能在折叠循环时丢掉。
            if pos == second or pos != len(cells):
                continue
            merged = [Cell(c.slot, replace(c.step, seconds=_round(median(lengths))), _round(median(waits)))
                      for c, lengths, waits in columns]
            if any(c.step.taps for c in merged) and not any(c.step.optional for c in merged):
                left -= sum(c.step.taps for c in merged)*len(starts)
                if left < 0:
                    return
                merged = _rhythm(merged, actions, starts)
                if not merged:
                    continue
            return _section(cells[:start]), _section(merged), starts


def _rhythm(merged, actions, starts):
    """按整圈的时刻取中位数，避免各格取整的误差越积越多。连点居中，让最早和最晚的两圈都跟得上。"""
    sample = []
    for i, cell in enumerate(merged):
        group = [actions[j+i] for j in starts]
        times = [act.at-actions[j].at for act, j in zip(group, starts)]
        step = cell.step
        at = median(times)
        if step.taps:
            at = (min(times)+max(times))/2
            for act in group:
                if any(abs(t-act.at-n*step.seconds/step.taps) >= .03-1e-7 for n, t in enumerate(act.taps)):
                    return
        sample.append(Action(step.kind, cell.slot, at, at+step.seconds, group[0].taps))
    # 把下一圈的起点也算进去，最后一个等待才不会移走下一圈的首键。
    period = median(actions[b].at-actions[a].at for a, b in zip(starts, starts[1:]))
    return _cells(sample+[replace(sample[0], at=period)])[:-1]
