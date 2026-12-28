"""识别开幕签到和复核活动页。"""
from dataclasses import replace
from src.signin import OPENING_CELLS, REWARD_OVERLAY
from src.daily_flow.modules.reward_types import SIGN, Snapshot, Target, READY, DONE, WAIT


def parse_sign(words, base, icons=None):
    def scoped(label, x0, x1, y0, y1):
        return [w for w in words if w.text == label and x0 < w.x < x1 and y0 < w.y < y1]
    if (any(w.text in REWARD_OVERLAY for w in words) or
            len(scoped('城中大事', 0, .24, 0, .14)) != 1 or
            len(scoped('开幕签到', .88, .96, .15, .20)) != 1):
        return Snapshot()
    digits = [w for w in words if w.text in tuple(f'{i:02}' for i in range(1, 8))
              and .50 < w.y < .63 and .26 < w.x < .98]
    foot = [w for w in words if w.text in (READY, DONE, WAIT, '明日可领')
            and .82 < w.y < .93 and .26 < w.x < .98]
    if len(digits) != 7 or len(foot) != 7:
        return Snapshot()
    digits.sort(key=lambda w: w.x)
    states = []
    for i, (d, x) in enumerate(zip(digits, OPENING_CELLS), 1):
        if d.text != f'{i:02}' or abs(d.x-x) > .035:
            return Snapshot()
        labels = [w.text for w in foot if abs(w.x-x) <= .038]
        if len(labels) != 1 or labels[0] not in (READY, DONE, WAIT):
            return Snapshot()
        # 明日可领是单独的提示，不能领取。
        tomorrow = [w for w in words if w.text == '明日可领' and abs(w.x-x) <= .038]
        if tomorrow and labels[0] != WAIT:
            return Snapshot()
        states.append(labels[0])
    if states.count(READY) > 1:
        return Snapshot()
    # 按天核对状态，不允许跳天领取。
    phase = 0
    for state in states:
        next_phase = {DONE: 0, READY: 1, WAIT: 2}[state]
        if next_phase < phase:
            return Snapshot()
        phase = next_phase
    targets = list(base.targets)
    if READY in states:
        day = states.index(READY)+1
        # 唯一匹配的图标必须在当天卡片内。
        point = (icons or {}).get(day)
        if point and abs(point[0]/1920 - OPENING_CELLS[day-1]) <= .038 and .63 < point[1]/1080 < .80:
            targets.append(Target('signin_claim', point))
    return replace(base, page=SIGN, payload=tuple(states), targets=tuple(targets))


# #93：活动页卡片未读全或下一入口未出现时的只读复核。每个活动页合计最多 3 次，
# 只等待并重新取得两帧一致的同页画面，不发送任何输入，也不补发领取。
RECHECKS = 3
RECHECK_GAP = 1.0  # 两次复核之间的等待秒数，设计取值，未经实机标定。
# 卡片未读全时，本页第一次复核最多再读这么多帧等卡片读全，不少于主线进入活动页的等待（52 帧）。
# 7 格读全即结束这段等待，不因入口未出现而继续等。
PATIENCE = 52
# 入口目标对应的模板。可选模板未加载时入口不可能出现，不复核。
ENTRY_TEMPLATE = {'calendar_entry': 'sp_auto_calendar_menu', 'sign_entry': 'sp_auto_sign_entry'}


def readable(view):
    """开幕签到 7 格或十四日推演第一页 7 格已全部读出。未读全与卡片状态冲突在读取层无法区分。"""
    return len(view.payload) == 7


def template_loaded(task, key):
    """无法查询模板集（离线替身）时按已加载处理。"""
    features = getattr(getattr(task, 'executor', None), 'feature_set', None)
    return features is None or bool(features.feature_exists(ENTRY_TEMPLATE[key]))


def recheck(view, done, stable, sleep, used=0):
    """返回 (最后确认的同页画面, 本页累计复核次数, 每次复核前后的画面)。
    页面换成别页或消失时由 stable 照常停止。"""
    name = view.page
    seen = [view]
    while not done(view) and used < RECHECKS:
        sleep(RECHECK_GAP)
        wait = PATIENCE if used == 0 and not readable(view) else 0
        calls = 0

        def wanted(v):
            nonlocal calls
            calls += 1
            # 长等待只等卡片读全；读全即结束，入口等其余条件交给普通复核。
            return v.page == name and (done(v) or readable(v) or calls > wait)
        view = stable(wanted, budget=wait + 18)
        seen.append(view)
        used += 1
    return view, used, seen


def unread_note(title, used):
    return f'{title}卡片{used}次复核仍未读全或状态冲突，未领取'
