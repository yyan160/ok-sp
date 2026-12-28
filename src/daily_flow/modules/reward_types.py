"""领奖画面、目标和流程错误。只保存定义，不取帧或发送输入。"""
from dataclasses import dataclass

HOME, MENU, EVENTS, SIGN, MAIL, OVERLAY, UNKNOWN = (
    'reward_home', 'reward_menu', 'reward_events', 'reward_sign',
    'reward_mail', 'reward_overlay', 'reward_unknown')
ESC = 'reward_esc'
CLOSE = 'reward_close_overlay'
PASS_CONFIRM = 'pass_reward_confirm'  # 行令领取后「获得道具」弹窗右侧的「确认」，左侧是购买入口
LOCKED = 'locked'
OBSERVE_SIGNIN = 'signin_observe'
SINGLE_CLAIM_MANUAL_DISMISS = 'signin_single_claim_manual_dismiss'
FULL = 'full'
PC = 'cn_pc_16'
ROAM = 'reward_roam'
UNREAD = 'reward_unread'  # 只认出了标题，不交付任何目标。

ENTRY = {'signin': 'events_entry', 'mail': 'mail_entry', 'roam': 'roam_entry', 'detective': 'pass_entry',
         'reputation': 'rep_entry', 'achievement': 'menu_arrow'}
TODO_TRAINING = 'todo_training'
TRACK, TASKS = 'pass_track', 'pass_tasks'
READY, DONE, WAIT = '待领取', '已领取', '待签到'

# ActionGateway 在记账和发送前、因复读页面或目标不符而拒绝时的原文。只按原文精确识别，
# 原文变化时不再重试（偏向停止）。
PRESEND_REJECTED = '动作前页面或目标变化，本次未发送。'


class FlowError(RuntimeError):
    pass


class UnstableEvidence(FlowError):
    """stable() 用完复核次数仍未取得连续两帧一致的预期页面。文字与 FlowError 相同，
    只供调用方按类型识别（#89），不改变任何模块的说明。"""


@dataclass(frozen=True)
class Target:
    key: str
    point: tuple[int, int] | None  # 归一到 1920×1080，只有 Esc 没有坐标


@dataclass(frozen=True)
class Snapshot:
    page: str = UNKNOWN
    targets: tuple[Target, ...] = ()
    payload: tuple = ()

    def target(self, key):
        hits = [t for t in self.targets if t.key == key]
        return hits[0] if len(hits) == 1 else None


def same_snapshot(a, b):
    """页面、状态和目标都要一致。归一到 1080p 后，按钮中心横纵各允许偏 2 像素。"""
    if a.page != b.page or a.payload != b.payload or len(a.targets) != len(b.targets):
        return False
    for x, y in zip(a.targets, b.targets):
        if x.key != y.key or (x.point is None) != (y.point is None):
            return False
        if x.point and max(abs(i-j) for i, j in zip(x.point, y.point)) > 2:
            return False
    return True
