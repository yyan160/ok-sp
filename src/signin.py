"""Conservative visual status for a manually opened sign-in calendar."""
import re

from src.daily_observation import DONE, READY, UNKNOWN, Item, Observation

SIGNS = ('开幕签到', '十四日推演')
MAX_DAY = {'开幕签到': 7, '十四日推演': 14}
DAY = re.compile(r'第([1-9]|1[0-4])天')
TEMPLATE_STATE = {'sp_reward_ready': READY, 'sp_reward_done': DONE}
REWARD_OVERLAY = {'已获得', '获得物品', 'ItemsObtained', 'Obtained'}
OPENING = '开幕签到'
OPENING_EN = 'OpeningSignIn'
EN_DAY = re.compile(r'Day0?([1-7])', re.I)
OPENING_CELLS = (.325, .424, .526, .627, .728, .829, .930)


def _opening_english(words):
    # Public English screenshot, not a claimed Chinese or generic layout.
    if sum(w.text == OPENING_EN and .73 < w.x < .99 and .10 < w.y < .25
           for w in words) != 1 or not any(w.text == 'CityEvents' and 0 < w.x < .24 and 0 < w.y < .14
                                            for w in words):
        return Observation()
    days = [w for w in words if EN_DAY.fullmatch(w.text) and .50 < w.y < .63 and .26 < w.x < .98]
    if len(days) != 7:
        return Observation()
    days.sort(key=lambda w: w.x)
    if any(abs(w.x - x) > .035 or int(EN_DAY.fullmatch(w.text)[1]) != i
           for i, (w, x) in enumerate(zip(days, OPENING_CELLS), 1)):
        return Observation()
    footers = [w for w in words if w.text in {'Claim', 'SignIn'} and .82 < w.y < .93 and .26 < w.x < .98]
    by_day = [[w.text for w in footers if abs(w.x - day.x) <= .038] for day in days]
    # Require one explicit button per card and no unassigned or duplicated CTA.
    if len(footers) == 7 and all(len(labels) == 1 for labels in by_day):
        claims = [i for i, labels in enumerate(by_day, 1) if labels == ['Claim']]
        if len(claims) == 1:
            return Observation(OPENING, (Item('可领取的签到格', f'第{claims[0]}天',
                                               '同列明确 Claim；不推断日期或到账', READY, OPENING),),
                               '公测英文布局 OCR')
    return Observation(OPENING, (Item('签到奖励', '日期未确认', '没有唯一可领取格；不推断已领取',
                                      group=OPENING),), '公测英文布局 OCR')


def _distance(a, b):
    # Same evidence envelope as the existing generic reward parser.
    return ((a.x - b.x) / .11)**2 + ((a.y - b.y) / .14)**2


def _owner(point, days):
    near = sorted(((_distance(point, w), i) for i, w in enumerate(days)))
    # Do not cross-assign when OCR boxes are close to a card boundary.
    if not near or near[0][0] >= 1 or (len(near) > 1 and near[1][0] - near[0][0] < .20):
        return None
    return near[0][1]


def inspect_signin(words, marks):
    """Only a uniquely identified current-day cell may receive a status."""
    if any(w.text in REWARD_OVERLAY for w in words):
        return Observation()
    english = _opening_english(words)
    titles = [w.text for w in words if w.text in SIGNS and .68 < w.x < .99 and .09 < w.y < .27]
    if english.page != UNKNOWN:
        return english if not titles else Observation()
    if len(titles) != 1:
        return Observation()
    page = titles[0]
    days = [w for w in words if (m := DAY.fullmatch(w.text)) and int(m[1]) <= MAX_DAY[page]
            and w.x > .24 and w.y > .38]
    if len({w.text for w in days}) < 2:
        return Observation()
    today = [m for m in marks if m.text == 'sp_sign_today']
    source = '模板 + OCR' if today else 'OCR'
    index = _owner(today[0], days) if len(today) == 1 else None
    state, reason = UNKNOWN, '当天格未能唯一确认'
    value = '日期未确认'
    if index is not None:
        day = days[index]
        if sum(w.text == day.text for w in days) == 1:
            value = day.text
            candidates = [m for m in marks if m.text in TEMPLATE_STATE
                          and _distance(m, today[0]) < 1]
            owned = [m.text for m in candidates if _owner(m, days) == index]
            ambiguous = any(_owner(m, days) is None for m in candidates)
            if not ambiguous and len(owned) == 1:
                state, reason = TEMPLATE_STATE[owned[0]], '当天格与同卡状态模板一致'
            else:
                reason = '当天格状态模板缺失或冲突'
    return Observation(page, (Item('今日签到', value, reason, state, page),), source)


class SignInCheck:
    """只确认紧邻的两个相同签名；切页/弹层/中断不会保留旧状态。"""

    def __init__(self):
        self.previous = None

    def add(self, observation):
        if observation.page not in SIGNS or len(observation.items) != 1:
            self.previous = None
            return Observation(note='请手动打开签到页。')
        item = observation.items[0]
        key = ((observation.page, observation.source, item.name, item.value, item.state)
               if item.state in (READY, DONE) else None)
        if key is not None and key == self.previous:
            return Observation(observation.page, observation.items, observation.source,
                               '相邻两次观察结果一致。仅显示界面状态，不表示奖励到账。')
        self.previous = key
        if key is None:
            return observation
        return Observation(observation.page, (Item(item.name, item.value, '未获得连续一致的观察',
                                                    group=item.group),), observation.source)
