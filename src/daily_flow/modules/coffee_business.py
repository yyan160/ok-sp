"""咖啡工坊营业页与结算前的有限操作。输入由活动执行层派发。"""
# Adapted from silverpalace-auto/coffee/coffee.py, levels and run.
# Revision cb9afc49b2a3a82a46810cbf821d21b014a68244.
# Copyright (c) 2026 Gloaming02 MIT — licenses/silverpalace-auto-MIT.txt
from src.daily_flow.ocr import read_region_words as _read

MODE = '营业模式'
DAILY, NEW, PEAK, FAST = MODES = ('日常营业·理论与实践', '日常营业·未通关', '峰值营业', '五杯速刷')
END = '允许五杯后提前结束经营'
REPLAY = '允许不领奖重新挑战'
STAGES = ('入门指南', '小杯、中杯、大杯?', '奶与咖的交织', '苦中亦有甜',
          '大胆的新尝试', '一点小小的挑战', '理论与实践')
LAST = len(STAGES)-1


def options(config):
    return (config.get(MODE, DAILY), config.get(END) is True, config.get(REPLAY) is True,
            config.get('通关后进入下一关') is True, config.get('当前关为末关') is True,
            config.get('末关额外次数', 0))


def levels(frame, *, require_selected=True):
    """读连续亮卡和明确星数；仅需要时才要求左栏选中亮边。"""
    stars, selected = [], []
    for i in range(len(STAGES)):
        y = round(270 + 106.67*i)
        if frame[y-38:y+6, 280:337, :3].mean() < 155:
            break
        counts = [(frame[y-12:y+12, x-13:x+13, 1] < 100).sum() for x in (97, 132, 168)]
        if any(60 <= n <= 120 or n > 450 for n in counts):
            return None
        stars.append(sum(int(n > 90) for n in counts))
        if (frame[y-42:y-2, 50:58, 1] > 230).sum() >= 40:
            selected.append(i)
    if len(selected) == 1 or not require_selected:
        return stars, selected[0] if len(selected) == 1 else None


def business(frame, task, find, mode, cleared=None):
    daily = find('active', 64, 74, 296, 169)
    peak = find('peak_tab', 311, 79, 518, 164, .87)
    title = find('peak_title', 1232, 185, 1532, 305)
    theory = find('stage', 526, 192, 841, 314)
    if peak and title and not (daily or theory):
        tab = find('daily_tab', 95, 84, 274, 159)
        if (tab and frame[105:138, 368:468, :3].mean() > 165
                and frame[101:142, 113:234, :3].mean() < 70):
            if mode != PEAK:
                return {'page': 'stage', 'click': tab, 'label': '切换至日常营业'}
            # “2”仅校验开局版式，不能用作领奖价格，领奖始终重读消耗。
            if (frame[921:957, 1490:1550, :3].mean() > 165
                    and _read(frame, task, 1720, 284, 1845, 340) == ('2',)
                    and _read(frame, task, 1550, 895, 1750, 982) == ('开始制作',)):
                return {'page': 'list', 'click': (1645, 940), 'label': '峰值营业 · 开始制作'}
    if not daily or peak or title or frame[101:142, 113:234, :3].mean() <= 165:
        return {'page': 'unknown'}
    if mode == PEAK:
        if (frame[105:138, 368:468, :3].mean() < 70
                and _read(frame, task, 302, 86, 523, 158) == ('峰值营业',)):
            return {'page': 'peak_tab', 'click': (422, 124), 'label': '切换至峰值营业'}
        return {'page': 'transition'}
    target = LAST
    listing = levels(frame)
    if mode != DAILY or not theory or (listing and listing[1] != LAST):
        if not listing:
            return {'page': 'unknown'}
        stars, current = listing
        if mode == NEW:
            if cleared is not None and (len(stars) <= cleared or not stars[cleared]):
                return {'page': 'transition'}
            if 0 not in stars:
                return {'page': 'stuck', 'label': '未发现已解锁且未通关的关卡，停止营业'}
            target = stars.index(0)
            if cleared is not None and target <= cleared:
                return {'page': 'transition'}
        if target >= len(stars):
            return {'page': 'stuck', 'label': '未确认「理论与实践」已解锁'}
        y = round(248 + target*106.67)
        if _read(frame, task, 73, y-42, 365, y+9) != (STAGES[target],):
            return {'page': 'transition'}
        if current != target:
            return {'page': 'select', 'click': (230, y), 'label': '选择' + STAGES[target]}
        if target == LAST:
            if not theory:
                return {'page': 'transition'}
        elif theory or _read(frame, task, 530, 207, 1100, 287) not in (
                (STAGES[target],), (STAGES[target], '20')):
            return {'page': 'transition'}
    start = find('start', 1523, 881, 1810, 980, .85)
    if start and (frame[912:952, 1613:1725, :3].min(axis=2) > 175).sum() >= 125:
        return {'page': 'list', 'click': start, 'label': STAGES[target]+' · 开始制作', 'level': target}
    return {'page': 'unknown'}


def end_step(frame, task, phase):
    """按发送 Esc 前的页面区分暂停、结束关卡和退出工坊。绝不点击重置、放弃、补充或通用确认。"""
    if phase == 'pause':
        if _read(frame, task, 102, 948, 280, 1022) == ('退出经营',):
            return {'page': 'leave', 'click': (191, 985), 'label': '退出经营'}
    elif phase == 'workshop':
        # 同名的「结束经营」关卡弹窗是取消/确认，不能在此复用。
        if ('结束经营' in _read(frame, task, 810, 368, 1110, 458)
                and _read(frame, task, 700, 482, 1220, 582) in (('是否退出咖啡工坊?',), ('是否退出咖啡工坊',))
                and _read(frame, task, 697, 604, 879, 676) == ('返回',)
                and _read(frame, task, 1040, 604, 1222, 676) == ('退出',)):
            return {'page': 'workshop_exit', 'click': (1131, 640), 'label': '退出咖啡工坊'}
    elif phase == 'leave':
        text = _read(frame, task, 550, 300, 1370, 595)
        joined = ''.join(text)
        # 实机截图的标题区还带有一行装饰花纹，OCR 会把它当成首个杂字；不能要求标题恰好是第 0 项。
        if ('结束经营' in text and '是否结束当前的日常营业关卡' in joined
                and not any(t in joined for t in ('放弃', '消耗', '购买', '补充', '重置', '失去'))
                and _read(frame, task, 697, 604, 879, 676) == ('取消',)
                and _read(frame, task, 1040, 604, 1222, 676) in (('确认',), ('确定',))):
            return {'page': 'end', 'click': (1131, 640), 'label': '确认结束经营'}
    return {'page': 'transition'}
