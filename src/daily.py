"""只解释当前一帧。公测与旧版布局证据见 docs/launch.md。"""
from dataclasses import dataclass
import re
from unicodedata import normalize

ROAM, TRAIN, ESTATE = '城中漫游', '历练', '城市地产'
TITLES = {'sp_roam': ROAM, 'sp_training': TRAIN, 'sp_estate': ESTATE}
UNKNOWN, TODO, READY, DONE = '未知', '未完成', '待领取', '已领取'
STATES = (READY, TODO, DONE, UNKNOWN)
RATIO = re.compile(r'(\d{1,4})/(\d{1,4})')
COLUMNS = (.326, .486, .646, .806)
TIERS = (20, 40, 60, 80, 100)
CARD_MARKS = {'sp_claim': '领取', 'sp_claimed': DONE, 'sp_go': '前往', 'sp_ongoing': '进行中'}
GIFT_MARKS = {'sp_gift_ready': READY, 'sp_gift_done': DONE, 'sp_gift_locked': TODO}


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


def _ratio(text):
    match = RATIO.fullmatch(text)
    if match:
        n, total = map(int, match.groups())
        if 0 <= n <= total and total:
            return n, total


def _cards(words, marks):
    for col, center in enumerate(COLUMNS, 1):
        column = [w for w in words if abs(w.x - center) < .074 and .115 < w.y < .96]
        starts = [w for w in column if w.text.startswith('进度')]
        for start in starts:
            if not .12 <= start.y <= .71 or sum(abs(w.y - start.y) < .31 for w in starts) != 1:
                continue
            digits = start.text[2:].lstrip(':')
            parts = [w.text for w in column if w.x > start.x and abs(w.y - start.y) < .025
                     and RATIO.fullmatch(w.text)]
            if not digits and len(parts) == 1:
                digits = parts[0]
            ratio = _ratio(digits)
            if not ratio or any(_ratio(p) != ratio for p in parts):
                continue
            body = [w for w in column if abs(w.x - center) < .055]
            foot = [w for w in body if .125 < w.y - start.y < .215]
            foot_icon = any(m.text == 'sp_points' and abs(m.x-center) < .055
                            and .125 < m.y - start.y < .215 for m in marks)
            if not foot_icon and not any(re.fullmatch(r'足迹(\+?\d+)?', w.text) for w in foot):
                continue
            points = {m[1] for w in foot if (m := re.fullmatch(r'(?:足迹\+?|\+)(\d+)', w.text))}
            reward = f'足迹 +{points.pop()}' if len(points) == 1 else '足迹'
            # 名称仅供人工核对，不参与领取推断。支持 OCR 将长文案分成多行。
            names = [w for w in body if .025 < w.y - start.y < .125
                     and not w.text.startswith(('进度', '足迹')) and w.text not in CARD_MARKS.values()]
            name = ''.join(w.text for w in sorted(names, key=lambda w: (round(w.y, 2), w.x)))
            name = name[:48] if re.search(r'[\u4e00-\u9fff]', name) else '名称未知'
            labels = [w.text for w in body if .215 <= w.y - start.y <= .30
                      and w.text in CARD_MARKS.values()]
            icons = {CARD_MARKS[m.text] for m in marks if m.text in CARD_MARKS
                     and abs(m.x - center) < .055 and .215 <= m.y - start.y <= .30}
            evidence = set(labels) | icons
            n, total = ratio
            state = UNKNOWN
            label = '按钮未读到'
            if len(evidence) == 1 and len(labels) <= 1:
                action = evidence.pop()
                label = ('模板·' if icons else '') + action
                if action in {'领取', DONE} and n == total:
                    state = READY if action == '领取' else DONE
                elif action in {'前往', '进行中'} and n < total:
                    state = TODO
            elif evidence:
                label = '按钮冲突'
            yield start.y, col, Item(f'第{col}列 · {name}', f'{n}/{total} · {reward}', label, state)


def _list_tasks(words, marks):
    """公测列表。以每条进度行向上找名称、向右找足迹和按钮。"""
    area = [w for w in words if .26 < w.x < .89 and .26 < w.y < .81]
    starts = [w for w in area if w.x < .56 and w.text.startswith('进度')]
    for row in sorted(starts, key=lambda w: w.y):
        if sum(abs(r.y-row.y) < .11 for r in starts) != 1:
            continue
        digits = row.text[2:].lstrip(':')
        split = [w.text for w in area if row.x < w.x < .56 and abs(w.y-row.y) < .023
                 and RATIO.fullmatch(w.text)]
        ratio = _ratio(digits or (split[0] if len(split) == 1 else ''))
        if not ratio or any(_ratio(p) != ratio for p in split):
            continue
        names = sorted((w for w in area if w.x < .63 and .032 < row.y-w.y < .104
                        and re.search(r'[\u4e00-\u9fff]', w.text)), key=lambda w: w.x)
        band = [w for w in area if -.022 < row.y-w.y < .094]
        icons = [m for m in marks if -.022 < row.y-m.y < .094]
        bonus = [m[1] for w in band if .635 < w.x < .746 and
                 (m := re.fullmatch(r'(?:足迹)?(?:-?\+)?(\d{1,3})', w.text))]  # 加号左边的花纹会读成横线
        badge = any(m.text == 'sp_points' and .63 < m.x < .75 for m in icons)
        if not names or (len(bonus) != 1 and not badge):
            continue
        actions = {w.text for w in band if w.x > .75 and w.text in CARD_MARKS.values()}
        buttons = {CARD_MARKS[m.text] for m in icons if .75 < m.x < .89 and m.text in CARD_MARKS}
        actions |= buttons
        n, total = ratio
        state, reason = UNKNOWN, '标记冲突' if actions else '未读到状态'
        if len(actions) == 1:
            action = actions.pop()
            reason = ('模板·' if buttons else '') + action
            if action in {'前往', '进行中'} and n < total:
                state = TODO
            elif action in {'领取', DONE} and n == total:
                state = READY if action == '领取' else DONE
        reward = ' · 足迹 +' + bonus[0] if len(bonus) == 1 else ''
        yield Item(''.join(w.text for w in names)[:48], f'{n}/{total}{reward}', reason, state)


def _tiers(words, marks, current=False):
    # 只接受左侧按高度递增的数字序列，不按五个固定 Y 坐标生成奖励。
    left, right, top, bottom = (.195, .255, .275, .69) if current else (.045, .125, .39, .87)
    rows = sorted((w.y, int(w.text)) for w in words if left < w.x < right and top < w.y < bottom
                  and w.text in {'20', '40', '60', '80', '100'})
    if len(rows) < 3 or [v for _, v in rows] != sorted({v for _, v in rows}, reverse=current):
        return (), ''
    if any(y2 - y1 < .04 for (y1, _), (y2, _) in zip(rows, rows[1:])):
        return (), ''
    left, right, top, bottom = (.14, .254, .69, .81) if current else (.06, .19, .17, .30)
    totals = [int(w.text) for w in words if left < w.x < right and top < w.y < bottom
              and re.fullmatch(r'\d{1,3}', w.text)]
    total = totals[0] if len(totals) == 1 else None
    result = []
    for y, level in rows:
        symbols = {GIFT_MARKS[m.text] for m in marks if m.text in GIFT_MARKS
                   and .125 < m.x < .21 and abs(m.y - y) < .03}
        state, reason = UNKNOWN, '未确认礼盒标记'
        if total is not None and total < level and symbols <= {TODO}:
            state, reason = TODO, '足迹不足'
        elif total is not None and total >= level and symbols in ({READY}, {DONE}):
            state = next(iter(symbols))
            reason = '亮礼盒模板' if state == READY else '勾选模板'
        elif symbols:
            reason = '总数缺失或标记冲突'
        result.append(Item(f'足迹 {level} 档', f'足迹合计 {total if total is not None else "?"}',
                           reason, state, '奖励'))
    missing = [str(n) for n in TIERS if n not in {v for _, v in rows}]
    return tuple(result), '未读到 ' + '、'.join(missing) + ' 档' if missing else ''


def _income(words, marks):
    """收益面板与右上方里程碑提示分开。倒计时优先于任何可领取字样。"""
    region = sorted((w for w in words if w.x < .30 and .10 < w.y < .255), key=lambda w: w.x)
    text = ''.join(w.text for w in region)
    timer = re.search(r'(?:\d{1,2}:)?\d{1,2}:[0-5]\d', text)
    waiting = '后可领取' in text or '倒计时' in text
    rate = [w.text for w in region
            if (m := re.fullmatch(r'\+?(\d{1,3}(?:,\d{3})+|\d+)/(?:分钟|分)', w.text))
            and int(m[1].replace(',', '')) > 0]
    values = []
    for w in region:
        # 文字和数值可能合为一个框。单位、计时、千分符异常均不能作金额。
        m = re.fullmatch(r'(?:(?:当前可领取(?:收益)?|累计收益|收益):?)?(\d{1,3}(?:,\d{3})+|\d+)', w.text)
        if m:
            values.append(int(m[1].replace(',', '')))
    number = values[0] if len(values) == 1 else None
    amount = f'{number:,}' if number is not None else '金额未知'
    if len(rate) == 1:
        amount += ' · ' + rate[0]
    if timer or waiting:
        return Item('地产收益', amount, '等待 ' + (timer[0] if timer else '倒计时'), TODO, '地产')
    icon = any(m.text == 'sp_income_ready' and m.x < .30 and .10 < m.y < .255 for m in marks)
    label = '当前可领取' in text and not any(s in text for s in ('不可', '未到', '已领取', '暂无'))
    if number and label and (icon or len(rate) == 1):
        return Item('地产收益', amount, '模板与金额' if icon else '可领文字、金额及速率', READY, '地产')
    return Item('地产收益', amount, '金额为零' if number == 0 else '状态证据不足', group='地产')


def observe(boxes, width, height, matches=(), marks=()):
    if width <= 0 or height <= 0:
        return Observation()
    words = list(words_from_boxes(boxes, width, height))
    if any(w.text in {'获得物品', '已获得'} for w in words):
        return Observation()
    titles = {w.text.removeprefix('待办事项') for w in words if w.x < .24 and w.y < .14}
    anchors = set(matches)
    candidates = anchors | (titles & {*TITLES.values(), '城中记事'})
    from src.rewards import inspect_extra
    widescreen = abs(width / height - 16 / 9) < .045
    extra = inspect_extra(words, marks, allow_signin=widescreen, mail_layout=widescreen,
                          allow_settle=widescreen)
    if not candidates:
        return extra
    if len(candidates) != 1 or extra.page != UNKNOWN:
        return Observation()
    page = candidates.pop()
    if page == TRAIN:
        marks = ()
    elif page == ESTATE:
        marks = tuple(m for m in marks if m.text == 'sp_income_ready')
    else:
        marks = tuple(m for m in marks if m.text != 'sp_income_ready')
    source = '模板 + OCR' if anchors or marks else 'OCR'
    if page == ROAM and abs(width / height - 16 / 9) < .045:
        rows = tuple(_list_tasks(words, marks))
        tiers, note = _tiers(words, marks, current=True)
        if rows or tiers:
            return Observation(page, rows + tiers, source, '公测列表 · ' + (note or (
                '任务与足迹每日 04:00 重置' if tiers else '奖励档位未可靠读出')))
        cards = tuple(item for _, _, item in sorted(_cards(words, marks)))
        tiers, note = _tiers(words, marks)
        if cards or tiers:
            return Observation(page, cards + tiers, source, note or '旧版卡片布局')
    if page == TRAIN and widescreen:
        from src.training import training_items
        rows = training_items(words)
        if rows:
            return Observation(page, rows, source, '精力读数与剩余领奖次数单独显示，不推断实际消耗。')
    if page == ESTATE and any(w.text == '里程碑' or '当前可领取' in w.text or '后可领取收益' in w.text
                              for w in words if w.x < .30 or w.text == '里程碑'):
        return Observation(page, (_income(words, marks),), source)
    return Observation()
