"""国服 PC 侦探行令。仅输出已识别页签与黑色一键收取按钮。"""
from src.daily_flow.modules.reward_ui import Snapshot, Target, HOME, MENU, OVERLAY, ESC
from src.daily_flow.journal import PendingOperationError
from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT
from src.daily_flow.modules.reward_cycle import RewardModule, FlowError, PRESEND_REJECTED
from src.daily_flow.modules.pass_xp import WEEKLY_LIMIT, read_pass_xp

TRACK, TASKS = 'pass_track', 'pass_tasks'
WEEKLY_TIP = 640, 142, 1290, 176  # 点了领不到时顶部弹出的那句提示，约 3.5 秒
NEEDS = ('pass_title', 'pass_track_title', 'pass_tasks_title', 'pass_track_on', 'pass_tasks_on',
         'pass_track_tab', 'pass_tasks_tab', 'pass_lane', 'pass_free_check', 'pass_lock',
         'pass_daily', 'pass_done', 'pass_tick', 'pass_collect', 'pass_guard')


def marker(hit):
    return hit('pass_title', 92, 26, 204, 74, threshold=.75) is not None


def read_pass(frame, task, hit):
    from src.daily_flow.modules.pc_ui import _red, page
    from src.daily_flow.ocr import region_is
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
    if tasks and region_is(frame, task, WEEKLY_TIP, '已达本周经验上限'):
        state, proof = 'blocked', 'weekly_tip'
    elif not button and min(left, right) > 175:
        state, proof = 'done', 'inactive_bulk'
    elif tasks and xp[2] == WEEKLY_LIMIT:
        state, proof = 'full', 'weekly_line'
    elif button and max(left, right) < 50:
        targets.append(Target(active + '_claim', button))
        state, proof = 'ready', 'active_bulk'
    return page(active, targets, (state, *xp, track_dot, tasks_dot, proof))


def weekly_refused(before, after):
    """只认本次点击后纪事页的完整提示，等级和两处经验都要读全且没变。"""
    return (before.page == after.page == TASKS and after.payload[-1:] == ('weekly_tip',)
            and None not in before.payload[1:4] and before.payload[1:4] == after.payload[1:4])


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


PAGE_LABELS = {HOME: '主界面', MENU: '主菜单', TRACK: '行录页', TASKS: '纪事页', OVERLAY: '奖励弹层'}
TABS = {'pass_tasks_tab': TASKS, 'pass_track_tab': TRACK}


# FrameGate 与 NativeReader 拒绝重复或过期画面时的原文（#69）。
STALE_FRAME = frozenset({'重复画面对象，停止读取。', '重复或过期画面，停止读取。', '无独立新帧证据'})
DEFECTS = (TypeError, AttributeError, KeyError, IndexError, NameError, AssertionError, ZeroDivisionError)


def stage_of(before_page, key, *, claim=False, close=False, entered=False, sent=False):
    """按动作划分阶段：入口、切页、领取（提交前）、领取后复核、返回。返回 (阶段, 等待的步骤)。"""
    if claim and not sent:
        return '领取', '提交前确认可领取按钮'
    if claim:
        return '领取后复核', '领取后等待奖励弹层或按钮变灰'
    if close:
        return '领取后复核', '关闭奖励弹层后等待按钮变灰'
    if key in TABS:
        return '切页', '等待切换到' + PAGE_LABELS[TABS[key]]
    if key == 'pass_entry':
        return '入口', '等待进入侦探行令'
    if key == ESC and (entered or before_page in (TRACK, TASKS)):
        return '返回', '等待回到主界面或主菜单'
    if key == ESC:
        return '入口', '等待打开主菜单'
    return '入口', '等待动作后的页面'


def stop_reason(error):
    """停止原因分类。只用异常类型和已知固定原文，不输出原始异常文字。"""
    name = type(error).__name__
    if isinstance(error, FlowError):
        return str(error)
    if INTERRUPTIONS.hard_stop is not None:
        return UNCLEAR_INPUT if INTERRUPTIONS.hard_stop == UNCLEAR_INPUT else '用户接管或手动停止'
    if INTERRUPTIONS.blocked is not None:
        return '窗口失焦或被遮挡'
    if isinstance(error, PendingOperationError):
        return '存在待核验记录，禁止新的输入'
    if type(error) is RuntimeError and str(error) == PRESEND_REJECTED:
        return '提交前复读与已确认页面不一致，未发送'
    if type(error) is RuntimeError and str(error) in STALE_FRAME:
        return '未取得独立新帧（重复或过期画面）'
    if isinstance(error, OSError):
        return f'输入或存储异常（{name}）'
    if isinstance(error, DEFECTS):
        return f'程序内部错误（{name}）'
    return f'取帧、窗口或输入检查中断（{name}）'


def stage_note(progress, error, pending, verified):
    """停止摘要：阶段、原因、最后确认页、等待的步骤、新帧复核次数、领取是否已发出。"""
    label = PAGE_LABELS.get(progress.page, '尚未确认') if progress.page else '尚未确认'
    record = progress.claim_record if pending else None
    own = pending and (record is not None or progress.claims > verified)
    earlier = f'已核验领取 {verified} 次；' if verified else ''
    claim = (earlier + '领取是否发出未确认，保留待核验记录' if record == 'unclear' else
             earlier + '未发送领取，保留待核验记录' if record == 'unsent' else
             '已发出领取，结果未核验，保留待核验记录' if own else
             f'已发出领取 {progress.claims} 次，已核验 {verified} 次' if progress.claims else '未发出领取')
    if pending and not own:
        claim += '；存在非本次写入的待核验记录'
    if progress.carried:
        claim = f'被打断前已核验领取 {progress.carried} 次；' + claim
    checks = (f'独立新帧复核 {progress.rechecks}/{progress.budget} 次' if progress.budget
              else '独立新帧复核：提交时停止，未在等待中')
    return (f'{progress.stage}阶段停止：{stop_reason(error)}；最后确认页：{label}；预期：{progress.step}；'
            f'{checks}；{claim}')


class DetectiveModule(RewardModule):
    module_id, title, config_key, order = 'detective', '侦探行令', '侦探行令', 50
    mode, page = 'detective', TRACK
    staged, jitter_retries = True, 2
    # 窗口恢复后从已确认的行令页面接手（run_pc 先切到纪事页并重读状态，已领不会再点）。
    resume_pages = frozenset({TRACK, TASKS})
    stage_of = staticmethod(stage_of)
    stage_note = staticmethod(stage_note)
