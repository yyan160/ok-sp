"""Evidence-backed, read-only training and settlement summaries."""
import re

from src.daily_observation import (RATIO, TRAIN, UNKNOWN, Item, Observation, parse_balance, parse_ratio as _ratio,
                                   words_from_boxes)

SETTLE = '历练结算'
CATEGORIES = {'日常筹备', '潜质探索', '行装整顿', '手法积累', '重案回顾'}
PREPARATION = {'实战锻炼', '动机分析', '资金筹集'}
LIMIT = '本日剩余收取奖励次数'
BLOCK = {'CombatApproaches', '战斗方式', '战斗教学', '已获得', '获得物品',
         'ItemsObtained', 'RewardsObtained', 'Obtained'}


def blocked(words):
    if any(w.text in BLOCK for w in words):
        return True
    # OCR may emit separate words. Join only close boxes on the same line;
    # never join across the menu and main panel or across unrelated rows.
    pairs = {('Combat', 'Approaches'), ('Items', 'Obtained'), ('Rewards', 'Obtained'),
             ('Reward', 'Obtained'), ('战斗', '方式'), ('战斗', '教学'),
             ('已', '获得'), ('获得', '物品')}
    return any((a.text, b.text) in pairs and .008 < b.x-a.x < .145 and abs(a.y-b.y) < .026
               for a in words for b in words)


def _near_ratio(anchor, word):
    return (anchor.x < word.x < anchor.x+.22 and abs(word.y-anchor.y) < .025
            and RATIO.fullmatch(word.text.rstrip('+')) is not None)


def _number_after(words, label, parse=_ratio):
    """Return a single explicitly scoped ratio; duplicate labels/values fail."""
    labels = [w for w in words if w.text.startswith(label)]
    if len(labels) != 1:
        return None
    anchor = labels[0]
    rest = anchor.text[len(label):].lstrip(':').rstrip('+')
    nearby = [p.text.rstrip('+') for p in words if _near_ratio(anchor, p)]
    if rest:
        return parse(rest) if not nearby else None
    return parse(nearby[0]) if len(nearby) == 1 else None


def _energy(words, reserved):
    def parse(text):
        return parse_balance(text, digits=4)

    right = [w for w in words if w.x > .74 and w.y < .14 and w not in reserved]
    if any(w.text.startswith('精力') for w in right):
        return _number_after(right, '精力', parse)
    readings = [parse(w.text.removesuffix('+')) for w in right if '/' in w.text]
    return readings[0] if len(readings) == 1 else None


def _row_owner(word, rows):
    options = sorted((abs(word.y-row.y), i) for i, row in enumerate(rows))
    if not options or options[0][0] >= .053:
        return None
    if len(options) > 1 and options[1][0] - options[0][0] < .030:
        return None
    return options[0][1]


def _target_page(words):
    return any(w.text == '培养还需获取资源' and .25 < w.x < .55 and .24 < w.y < .34
               for w in words)


def refine_target_prices(frame, boxes, read):
    # 12 月 16 日录像 80 秒。全屏 OCR 有时把精力图标和 30 一起读成 230。
    if frame.shape[:2] != (1080, 1920) or not any('培养' in (b.name or '') for b in boxes):
        return boxes
    words = list(words_from_boxes(boxes, 1920, 1080))
    if not _target_page(words) or not any(w.text == TRAIN and w.x < .24 and w.y < .14 for w in words):
        return boxes
    import cv2
    revised = list(boxes)
    for i, box in enumerate(boxes):
        x, y = box.center()
        if not (1340 < x < 1410 and 380 < y < 775 and re.fullmatch(r'[1-9]\d{2}', box.name or '')):
            continue
        if not any(w.text == '前往' and .76 < w.x < .83 and abs(1080*w.y-y) < 15 for w in words):
            continue
        crop = cv2.resize(frame[y-18:y+18, 1367:1410], None, fx=3, fy=3)
        digits = [b.name or '' for b in read(crop) or ()]
        if len(digits) == 1 and re.fullmatch(r'[1-9]\d', digits[0]) and box.name.endswith(digits[0]):
            revised[i] = box.copy(name=digits[0])
    return revised


def _preparation(words, rows):
    target = _target_page(words)
    group = '培养目标' if target else '日常筹备'

    for i, row in enumerate(rows):
        actions = [w for w in words if w.text == '前往' and .75 < w.x < .98
                   and _row_owner(w, rows) == i]
        numbers = [w for w in words if re.fullmatch(r'[1-9]\d{0,2}', w.text)
                   and _row_owner(w, rows) == i and .68 < w.x < .94]
        count = [n.text for n in numbers if len(actions) == 1 and (
            .012 < actions[0].x-n.x < .23 and abs(actions[0].y-n.y) < .027
            or abs(actions[0].x-n.x) < .022 and .02 < actions[0].y-n.y < .052
        )]
        if target and any(len(v) > 2 for v in count):
            count = []
        yield Item(group+' · '+row.text, '显示消耗 '+count[0] if len(count) == 1 else '消耗未知',
                   '前往' if len(actions) == 1 else '待核对前往按钮',
                   group=TRAIN)


def _detail_price(words):
    # Only an explicit cost label and an entry control on the same detail panel.
    panel = [w for w in words if .30 < w.x < .96 and .56 < w.y < .96]
    controls = [w for w in panel if w.text == '进入历练']
    prices = [w for w in panel if w.text.startswith('消耗') and w.text != '消耗']
    if len(controls) != 1 or len(prices) != 1:
        return None
    p, c = prices[0], controls[0]
    amount = re.fullmatch(r'消耗:?([1-9]\d{0,2})', p.text)
    if amount and .04 < c.x-p.x < .38 and abs(c.y-p.y) < .10:
        return Item('历练详情', '显示消耗 '+amount[1], '详情标价，不是实际扣除', group=TRAIN)


def training_items(words):
    menu = {w.text for w in words if w.x < .25 and .14 < w.y < .94} & CATEGORIES
    if blocked(words) or len(menu) < 2:
        return ()
    header = [w for w in words if .2 < w.x < .8 and .08 < w.y < .23]
    rows = sorted((w for w in words if .25 < w.x < .65 and .15 < w.y < .88
                   and w.text in PREPARATION), key=lambda w: w.y)
    limit_labels = [w for w in header if w.text.startswith(LIMIT)]
    energy_labels = [w for w in words if w.x > .74 and w.y < .14 and w.text == '精力']
    reserved = tuple(w for w in words if any(_near_ratio(label, w) for label in limit_labels))
    contested = any(_near_ratio(label, w) for label in energy_labels for w in reserved)
    limit = None if contested else _number_after(header, LIMIT)
    energy = _energy(words, reserved)
    items = []
    if energy:
        current, maximum = energy
        items.append(Item('精力', f'{current}/{maximum}', '达到上限' if current == maximum else '当前读数',
                          group='资源'))
    if limit:
        n, total = limit
        items.append(Item(LIMIT, f'{n}/{total}', '仅为剩余领奖次数，不是已打次数', group=TRAIN))
    elif ('日常筹备' in menu and 2 <= len(rows) <= 3 and len(rows) == len({r.text for r in rows})
          and all(b.y-a.y > .065 for a,b in zip(rows, rows[1:])) and
          not any(w.text.startswith(LIMIT) for w in header)):
        items.extend(_preparation(words, rows))
    detail = _detail_price(words)
    if detail:
        items.append(detail)
    if not items:
        items.append(Item(TRAIN, '次数未知', '未确认子页', group=TRAIN))
    return tuple(items)


def inspect_settlement(words, marks):
    if blocked(words):
        return Observation()
    titles = [m for m in marks if m.text == 'sp_result']
    rewards = [m for m in marks if m.text == 'sp_result_reward']
    if (len(titles) != 1 or len(rewards) != 1 or not .03 < titles[0].y < .30
            or not .28 < rewards[0].y < .96 or rewards[0].y-titles[0].y < .18):
        return Observation()
    return Observation(SETTLE, (Item('结算奖励', '可见', '未确认实际扣除或到账'),
                                Item('再次挑战', '未知', '未核实公测按钮或入口')), '双模板',
                       '只读提示，不选择关卡、消耗精力或再次挑战。')


def confirm_training(previous, current):
    if current.page not in (TRAIN, SETTLE) or previous != current:
        return Observation(note='两次未确认同一历练读数，请手动停留在目标页。')
    return current
