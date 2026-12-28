"""侦探行令入口和各阶段的停止说明。"""
from src.daily_flow.modules.detective_reader import (
    NEEDS, marker, read_pass, weekly_refused, verified,
)
from src.daily_flow.modules.reward_types import (
    Snapshot, Target, HOME, MENU, OVERLAY, ESC, TRACK, TASKS, FlowError, PRESEND_REJECTED,
)
from src.daily_flow.journal import PendingOperationError
from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT
from src.daily_flow.modules.free_rewards import FreeReward
from src.daily_flow.modules.pass_xp import WEEKLY_LIMIT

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
    if isinstance(error, RuntimeError) and str(error) in STALE_FRAME:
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


class DetectiveModule(FreeReward):
    module_id, title, config_key, order = 'detective', '侦探行令', '侦探行令', 50
    mode, page = 'detective', TRACK
    staged, jitter_retries = True, 2
    # 窗口恢复后从已确认的行令页面接手（run_pc 先切到纪事页并重读状态，已领不会再点）。
    resume_pages = frozenset({TRACK, TASKS})
    stage_of = staticmethod(stage_of)
    stage_note = staticmethod(stage_note)
    review_key = 'pass_track_claim'
    review_moves = {'pass_track_tab', 'pass_tasks_tab'}

    def before_claim(self, before):
        if len(before.payload) != 7 or before.payload[0] != 'ready' or before.payload[-1] != 'active_bulk':
            return
        level, xp, weekly = before.payload[1:4]
        # read_pass 只在「当日纪事」模板匹配时交付纪事页和一键收取目标。
        if before.page == TASKS and weekly != WEEKLY_LIMIT:
            return f'当日纪事，一键收取可用，本周经验 {weekly if weekly is not None else "未读清"}'
        if before.page == TRACK and before.payload[4] and None not in (level, xp, weekly):
            return f'行录 {level} 级，经验 {xp}，本周 {weekly}'

    def valid_before(self, match):
        if match['tab'] == '当日纪事':
            return match['weekly'] == '未读清' or int(match['weekly']) < WEEKLY_LIMIT
        return int(match['weekly']) <= WEEKLY_LIMIT

    def open_review(self, current, goto, match):
        if current.target('pass_entry'):
            current = goto(current, 'pass_entry', self.resume_pages)
            wanted = TASKS if match['tab'] == '当日纪事' else TRACK
            if current.page != wanted:
                current = goto(current, wanted + '_tab', {wanted})
        return current

    def review_reason(self, view, match):
        if match['tab'] == '当日纪事':
            if view.page != TASKS or len(view.payload) != 7:
                return
            state, _, _, weekly, _, _, proof = view.payload
            # 周经验倒退或已到上限时，不能只看按钮。
            if weekly == WEEKLY_LIMIT:
                return
            if weekly is not None and match['weekly'] != '未读清' and weekly < int(match['weekly']):
                return
            if state == 'ready' and proof == 'active_bulk' and view.target('pass_tasks_claim'):
                return '当日纪事仍可领取，按上次没有领到处理'
            if (state == 'done' and proof == 'inactive_bulk'
                    and not any(t.key == 'pass_tasks_claim' for t in view.targets)):
                return '当日纪事已领取，一键收取已不可用'
            return
        # 行录只认同一等级、经验没有变化的页面。
        if view.page != TRACK or view.payload[1:4] != tuple(int(match[k]) for k in ('level', 'xp', 'weekly')):
            return
        if (view.payload[0] == 'done' and view.payload[4] is False and view.payload[-1] == 'inactive_bulk'
                and not view.target(self.review_key)):
            return '行录红点已消失，一键收取已变灰，按已领取处理'
