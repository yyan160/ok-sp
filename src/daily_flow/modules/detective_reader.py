"""识别侦探行令页签、领取按钮和领取结果。"""
from src.daily_flow.modules.reward_types import OVERLAY, PASS_CONFIRM, Snapshot, Target, TRACK, TASKS
from src.daily_flow.modules.pc_page import _red, page
from src.daily_flow.modules.pass_xp import WEEKLY_LIMIT, read_pass_xp

WEEKLY_TIP = 640, 142, 1290, 176  # 点了领不到时顶部弹出的那句提示，约 3.5 秒
# 未解锁付费行令时领取后的弹窗。左侧按钮通往购买，绝不输出它的坐标。
GOT_TITLE, GOT_BUTTONS = (874, 205, 1046, 256), (480, 930, 1390, 1025)
UNLOCK, CONFIRM = (784, 976), (1127, 977)
GOLD, GOLD_SHOWN = (slice(666, 686), slice(892, 912)), 190  # 左按钮文字两侧的金底，完全显示时平均 234
NEEDS = ('pass_title', 'pass_track_title', 'pass_tasks_title', 'pass_track_on', 'pass_tasks_on',
         'pass_track_tab', 'pass_tasks_tab', 'pass_lane', 'pass_free_check', 'pass_lock',
         'pass_daily', 'pass_done', 'pass_tick', 'pass_collect', 'pass_guard')


def marker(hit):
    return hit('pass_title', 92, 26, 204, 74, threshold=.75) is not None


def read_pass(frame, task, hit):
    from src.daily_flow.ocr import read_region_words
    if frame.shape[:2] != (1080, 1920) or not marker(hit):
        return Snapshot()
    track = hit('pass_track_title', 94, 56, 184, 114, threshold=.80)
    tasks = hit('pass_tasks_title', 94, 56, 184, 114, threshold=.78)
    # 动机预览、转场、仅有页签的画面均不给出动作。
    if bool(track) == bool(tasks):
        return Snapshot()
    if not hit('pass_guard', 1574, 950, 1858, 1020, threshold=.58):
        return Snapshot()  # 只检查右侧解锁按钮作布局参照，绝不输出该坐标。
    track_dot = _red(frame, 833, 28)
    tasks_dot = _red(frame, 923, 28)
    if track:
        if not (hit('pass_track_on', 743, 14, 847, 114, threshold=.84)
                and hit('pass_lane', 78, 366, 164, 460, threshold=.90)):
            return Snapshot()
        tab = hit('pass_tasks_tab', 850, 27, 931, 103, threshold=.86)
        active, other = TRACK, TASKS
    else:
        if not (hit('pass_tasks_on', 831, 14, 935, 114, threshold=.84)
                and hit('pass_daily', 62, 414, 270, 489)):
            return Snapshot()
        tab = hit('pass_track_tab', 760, 25, 836, 102, threshold=.86)
        active, other = TASKS, TRACK
    if not tab:
        return Snapshot()
    xp = read_pass_xp(frame, task, bool(track)) or (None, None, None)
    button = hit('pass_collect', 1314, 950, 1498, 1025, threshold=.91)
    left = frame[973:1006, 1290:1335, :3].mean()
    right = frame[972:1005, 1475:1515, :3].mean()
    targets = [Target(other + '_tab', tab)]
    state = proof = 'unknown'
    # 纪事到上限后按钮仍可能亮着，鼠标停在上面时颜色也会变。行录照常看按钮。
    tip = read_region_words(frame, task, *WEEKLY_TIP) if tasks and callable(getattr(task, 'ocr', None)) else ()
    if ''.join(tip) in ('已达本周经验上限', '本周经验已达上限', '本周经验达到上限', '周经验到达上限'):
        state, proof = 'blocked', 'weekly_tip'
    elif not button and min(left, right) > 175:
        state, proof = 'done', 'inactive_bulk'
    elif tasks and xp[2] == WEEKLY_LIMIT:
        state, proof = 'full', 'weekly_line'
    elif button and max(left, right) < 50:
        targets.append(Target(active + '_claim', button))
        state, proof = 'ready', 'active_bulk'
    return page(active, targets, (state, *xp, track_dot, tasks_dot, proof))


def weekly_full(view):
    """纪事的封顶提示和周进度各自有效，行录奖励不受影响。"""
    return (view.page == TASKS and len(view.payload) >= 4
            and (view.payload[3] == WEEKLY_LIMIT or view.payload[-1] == 'weekly_tip'))


def reward_popup(frame, task):
    """标题、左「解锁…」、右「确认」都在原位，且这一排没有别的字时，只给出「确认」。

    淡入途中或被别的面板压暗时文字也读得出来，这时点可能无效，所以先等金底够亮。压暗后亮度一样稳定，不能只比前后两张。"""
    from src.daily_flow.ocr import read, region_is
    if sum(frame[960:995, side, :3].max(axis=2).mean() for side in GOLD) / 2 < GOLD_SHOWN:
        return None
    if not region_is(frame, task, GOT_TITLE, '获得道具'):
        return None
    buttons = sorted(read(frame, task, GOT_BUTTONS), key=lambda found: found[1])
    if len(buttons) != 2 or not buttons[0][0].startswith('解锁') or buttons[1][0] != '确认':
        return None
    if any(abs(a-b) > 12 for (_, point), spot in zip(buttons, (UNLOCK, CONFIRM)) for a, b in zip(point, spot)):
        return None
    return Snapshot(OVERLAY, (Target(PASS_CONFIRM, CONFIRM),))


def weekly_refused(before, after):
    """提交后只认明确封顶提示与完整、未变化的经验；封顶读数本身不能否定到账。"""
    return (before.page == after.page == TASKS
            and len(before.payload) == len(after.payload) == 7
            and before.payload[0] == 'ready' and before.payload[6] == 'active_bulk'
            and before.target(TASKS + '_claim') is not None
            and after.payload[0] == 'blocked' and after.payload[6] == 'weekly_tip'
            and None not in before.payload[1:4]
            and before.payload[1:4] == after.payload[1:4])


def _xp_increased(before, after):
    """跨级时也要核对等级经验和本周经验的增量。"""
    level, xp, weekly = before.payload[1:4]
    new_level, new_xp, new_weekly = after.payload[1:4]
    if None in (level, xp, weekly, new_level, new_xp, new_weekly):
        return False
    return (new_level-level)*1000 + new_xp-xp == new_weekly-weekly > 0


def verified(before, after):
    if (before.page not in (TASKS, TRACK) or before.page != after.page
            or len(before.payload) not in (6, 7) or len(after.payload) != len(before.payload)
            or before.payload[0] != 'ready' or not before.target(before.page + '_claim')):
        return False
    if len(before.payload) == 7 and before.payload[6] != 'active_bulk':
        return False
    if before.page == TASKS and after.payload[3] == WEEKLY_LIMIT and before.payload[3] != WEEKLY_LIMIT:
        # 领到上限时，剩下的任务可能让按钮一直亮着。
        return after.payload[0] in ('ready', 'done', 'full', 'blocked') and _xp_increased(before, after)
    if after.payload[0] != 'done' or after.target(after.page + '_claim'):
        return False
    if len(before.payload) == 7:
        return after.payload[6] == 'inactive_bulk'
    track_dot, tasks_dot = before.payload[4:6]
    new_track, new_tasks = after.payload[4:6]
    if before.page == TRACK:
        return track_dot and not new_track and before.payload[1:4] == after.payload[1:4]
    return tasks_dot and not new_tasks and _xp_increased(before, after)
