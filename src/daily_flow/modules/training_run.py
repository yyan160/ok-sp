"""国服历练。独立入口按场数与总预算连续挑战，默认单场；一键日常不设场数，按预算、余额和预留逐场续战。"""
from dataclasses import dataclass, field, replace
from inspect import signature
from contextlib import nullcontext
from itertools import count
import re
from types import SimpleNamespace
from unicodedata import normalize
from src.daily_flow.reward_result import ClaimClick
from src.daily_flow.reconnect import monotonic, recoveries, release_on_reconnect
from src.daily_flow.window_retry import hard_stop
from src.resolution import source_size, supported_size

from src.daily_flow import reward_budget, turn_rate
from src.daily_flow.reward_budget import available_energy
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.modules import combat, energy_refill, marker_walk, training_combat_nav, training_targets, training_options
from src.daily_flow.modules.marker_walk import LAND, SLANT, SPEED, jump_forward
from src.daily_flow.modules.street_vision import watching
from src.daily_flow.modules.training_reward_walk import RewardSpots, walk_reward
from src.daily_flow.modules.training_targets import EXERCISE, OFF, TARGET, TARGETS
from src.daily_flow.modules.training_vision import Scene, _balance, _read
from src.daily_flow.modules.training_reward_vision import (
    GLOW_SHAPES, glow_marker, hud_key, mark_shape, observe_reward_marker, prompt_key, take_label)
from src.daily_flow.modules.training_reward_search import (
    REREAD_SECONDS, SECONDS_CAP, STILL_CAP, TURN_CAP, SearchBudget, conflicting, steady)
from src.daily_flow.ocr import read_region_words
from src.daily_flow.template_match import Feature, unique_hit
from src.daily_flow.modules.training_entry import ALLOW, RATE, SINGLE, DOUBLE, TrainingSkip, authorized, cost


RUNS = '连续挑战上限（场）'
BUDGET = '本轮精力预算（0仅单场）'  # 已保存配置的键名，不改
RESERVE = '预留精力（0不预留）'
RESERVE_MAX = 240  # 预留设置的取值范围
NEEDS = tuple('training_'+key for key in (
    'heading', 'prep', 'book', 'go', 'target', 'exercise', 'route', 'map', 'travel',
    'clear1', 'reward_f', 'portal1', 'portal2',
    'travel_cost', 'gate', 'gate_med', 'gate_mid', 'gate_walk', 'gate_near', 'interact',
    'start', 'fee', 'enter', 'mark', 'mark_close', 'take', 'payout',
    'confirm_text', 'confirm', 'x1', 'x2', 'selected', 'clear', 'done', 'got', 'double', 'exit',
    'reward_side', 'reward_right', 'reward_arrow',
))
TURNS = {'reward_'+direction: direction for direction in ('left', 'right', 'left_small', 'right_small', 'left_edge', 'right_edge', 'left_far', 'right_far')}


# 近点对齐的合成测试取值，待实机校准（见任务交接）。
NEAR_SECONDS = 60.          # 每个阶段（开始对齐、近点补位）在近点流程内的累计用时；4K 每步要 1～2 秒，28 秒走不完 11 米
NEAR_LOST = 5.              # 单次丢标原地复核时长
NEAR_WIDE_PX = 130          # 横移跨过目标后，正前方容差放宽到此值
NEAR_GROW_PX = 20           # 横移后同侧偏差增大超过此值，不再重复该方向
PANEL_FRAMES = 24           # 冲刺松键后最多看几帧。实测每帧约 0.33 秒，8 秒内看得完；12 帧只有 4 秒，窗口来得慢会错过
PANEL_REREADS = 3           # 要选双倍而那一行还没认出时，领奖窗口最多再看几次
ENTRANCE_WAIT = 5           # 续战退出后等入口提示的秒数；4K 录像里比大世界画面晚约 1 秒
NEAR_STALL_PX = 4           # 动作后标记位移不超过此值且距离不变，记一次无进展
NEAR_STALL_CAP = 3          # 同一键连续无进展次数
NEAR_AIM_CAP = 6            # 横移跨过目标后改用小幅对准转向（驱动只接受 0.12 秒 A/D），同一场上限
NEAR_AIM_RENEW = 2          # 对准后又前进这么多次，说明在接近目标，对准次数重新计；总转动仍受 TURN_CAP 限制
ENERGY_REGEN_MAX = 2        # 两次读数之间允许的精力自然恢复；只容许增加，减少仍停止
NEAR_AIM_DIVISOR = 2        # 对准转向的起始除数（small 转幅的一半）；换边后再减半，最小 1/16
NEAR_JUMP_M = 3             # 相邻确认之间距离变化超过此值，视为读数跳变
NEAR_REACQUIRE = (180, 140) # 同一目标须在上次确认位置附近（横、纵像素）
NEAR_HANDOFF_CAP = 4        # 同一场近点交回转向的次数
SPRINTS = 3                 # 同一场最多冲刺几次。途中漏看星芒会提前松键，停在离奖励几米处
STILL_WALKING = 10          # 松键后连着这么多帧都能走动，才说明刚才的 F 没有打开领奖窗口
APPROACH_SECONDS = 60.      # 从第一次对中算起的绝对截止点。补走时的转向、冲刺和按 F 都不能超过它
OUT_OF_REACH = 4            # 离奖励至少这么多米才补走。#1013 实测 4 米处按 F 没有反应，更近时说不准
UNCLEAR_STOPS = 3           # 转动找星芒时，最多几次因画面认不出而停转再看
UNCLEAR_LOOKS = 8           # 停转后最多看几张，要连续两张看清才继续
AIM_FINE_DISTANCE = 260.0  # 星芒离中线这么近时改走末段慢速，避免一次识别延迟冲过中线
# 实测 60 单位/秒时每次只发 1 单位，游戏几乎不响应（12 秒仅移动约 6px）；
# 末段最低使用已能稳定驱动视角的 120/秒，仍只有粗转的约四分之一速度。
# 末段近距离收尾：实机 240/秒会让星芒在连续转动中丢检并冲过头，
# 回到 180/秒；靠「速度 × 刹停滑行时间」提前停止来减少微调次数。
AIM_FINE_SPEED = 180.0
AIM_COAST_SECONDS = 0.15  # 实测松开后镜头仍沿同方向滑行约 0.15 秒的鼠标当量
AIM_MID_DISTANCE = 90.0
AIM_MID_SPEED = 180.0
AIM_COARSE_SPEED = 500.0
AIM_FINE_SECONDS = 12.0
AIM_STOP_TOL = 10.0
GATE_BACK_STEPS = 6         # 入口滑过头时短步回退上限，每步停稳后复核
GATE_BACK_SECONDS = .15     # 入口单步回退按键时长
GATE_BACK_SETTLE_TICKS = 5  # 入口每步松键后停稳等待（5 * 0.08 = 0.40 秒）
GATE_FORWARD_STEPS = 10     # 入口停在远处时短步前进上限，每步停稳后复核
GATE_FORWARD_SECONDS = .25  # 入口单步前进按键时长
GATE_ADJUST_STEPS = 12      # 入口停稳后微调总步数上限（含前进与回退）
GATE_ADJUST_SECONDS = 20.   # 入口停稳后微调总时限
GATE_REVERSAL_CAP = 5       # 入口停稳后前后换向次数上限，避免来回反复。每换一次向，步子减半
GATE_STEP_MIN = .06         # 步子减半后最短按多久
GATE_PROMPT_LOOKS = 6       # 看到开启提示后最多再看几张，连着两张才算站稳
GATE_TAPS = 2               # 走动中看到开启提示就按 F，最多按几次。停稳后还会再按一次、补一次，合计不超过 4 次
GATE_TAP_SECONDS = 3.       # 按 F 后等详情页多久
SIDESTEP_REREADS = 3        # 左移后未见星芒时原地复读上限
STAR_SECONDS = 120.0        # 战后搜索星芒和对中共用的总时限


def _aim_stop_reached(after, sign, speed, tolerance):
    """星芒对中时，预计松键滑行后已进入容差或越过中线就停止。

    after = 星芒 x - 960；sign = 转动方向（+1 向右，星芒 x 变小）。
    松键后镜头仍会在原方向滑行 speed * AIM_COAST_SECONDS 的鼠标当量，
    所以要在到达中线前提前松开，避免每次都冲过头反复微调。
    """
    coast = max(0.0, float(speed)) * AIM_COAST_SECONDS
    predicted = after - sign * coast
    return abs(predicted) <= tolerance or predicted * sign < 0


def _can_aim_sweep(native):
    """是否可用平滑连续对中；有同名方法不代表当前模式可用（如后台 LiveInput）。

    驱动可用显式 `training_aim_sweep_available()` 声明当前能力；旧驱动/测试替身
    没有这个查询时仍按是否提供 `training_aim_sweep` 判断。不可用时走既有
    `training_turn` 逐步退化，不能把后台模式误当可用后在中途抛错。
    """
    if not callable(getattr(native, 'training_aim_sweep', None)):
        return False
    available = getattr(native, 'training_aim_sweep_available', None)
    return bool(available()) if callable(available) else True


def _require_foreground_training(native):
    """后台 PostMessage 驱动的普通点按不走前台物理保护；星芒接近只允许前台驱动。"""
    if getattr(native, 'is_background', False) is True:
        raise RuntimeError('后台输入模式不支持自动历练，未发送输入')


def _plain_key(frame, features):
    key = features.get_feature_by_name(frame, 'sp_auto_training_reward_f')
    return key is not None and prompt_key(frame, key.mat)


def _soft_take_label(frame, features):
    label = features.get_feature_by_name(frame, 'sp_auto_training_take')
    return take_label(frame, label.mat) if label is not None else None


def _walk_reward_ui(frame, features):
    """冲刺途中只看领奖提示或单倍/双倍面板的模板特征，不做 OCR、不读精力、不决定领取。

    返回 'reward_prompt'、'reward_panel' 或 None。只用于提前松手；松手后的完整
    sample(True) 仍要按原流程识别页面、读数并核验奖励，不能拿这里的粗判去提交。
    """
    def mark(name, x, y, r, b, threshold=.90):
        return unique_hit(frame, features, Feature.auto('training_' + name, x, y, r, b), threshold)

    # 与 recognize 的 reward_prompt 分支同源，优先用便宜的键帽内芯判断；模板命中也算。
    plain = _plain_key(frame, features)
    if plain:
        key = True
    else:
        key = bool(mark('interact', 896, 504, 986, 628, .81)
                   or mark('reward_f', 896, 504, 986, 628, .85))
    if key:
        take = mark('take', 1021, 505, 1223, 630, .84)
        if not take and plain:
            take = _soft_take_label(frame, features)
        if take:
            return 'reward_prompt'
    # 领奖面板的 payout 标题区域独立于大世界；命中即先停，具体单/双倍由停稳后的完整识别决定。
    if mark('payout', 438, 246, 701, 351):
        return 'reward_panel'
    return None


def _walk_world_hud(frame, features):
    """冲刺途中看见完整的大世界 HUD 时，星芒候选才可信。

    提示或面板可以先于大世界 HUD 消失，因此 ``walk_probe`` 必须先确认
    领奖 UI；这里只约束星芒候选。HUD 不明时按无星芒处理，交给
    ``should_release`` 提前松键，再由现有的有限新帧完整识别去确认。
    """
    def hit(name, x, y, r, b, threshold):
        return unique_hit(frame, features, Feature.auto(name, x, y, r, b), threshold)

    corner = hit('hud_alt', 1780, 77, 1895, 135, .81) or hit('hud_esc', 1780, 77, 1895, 135, .81)
    on_foot = hit('hud_h', 310, 25, 365, 88, .84) or hud_key(frame, features)
    return bool(corner and on_foot)


def _walk_probe_result(frame, features):
    """单帧冲刺观察的结果：先看明确的领奖 UI，再只接受 HUD 确认过的星芒候选。"""
    ui = _walk_reward_ui(frame, features)
    if ui is not None:
        return ui, None
    if not _walk_world_hud(frame, features):
        return None, None
    from src.daily_flow.modules.training_reward_star import daily_star_point
    return None, daily_star_point(frame)


def regenerated(before, now):
    """两次精力读数相同，或只多出自然恢复的几点。"""
    return before is not None and now is not None and 0 <= now-before <= ENERGY_REGEN_MAX


def _opening_energy(task, sample, seconds=5.):
    """开局读一次精力。漏读或刚断线时原地重看，连续两次读数相同才用；一直读不到返回 None。"""
    seen = recoveries()
    energy = getattr(sample(), 'energy', None)
    if energy is not None and seen == recoveries():
        return energy
    until, last = monotonic()+seconds, None
    for _ in range(RECHECK_FRAMES*2):
        if monotonic() >= until:
            break
        task.sleep(.1)
        seen = recoveries()
        energy = getattr(sample(), 'energy', None)
        if seen != recoveries():        # 断线前后的读数不算连续
            last = None
            continue
        current = energy, seen
        if energy is not None and current == last:  # 两次读数还须来自同一个恢复代次
            return energy if monotonic() < until else None
        last = current
    return None


@dataclass
class NearBudget:
    """同一场近点对齐的累计计数。交回转向后再进入不重置，下一场 execute 重新创建。"""
    stage: str = '开始对齐'
    steps: dict = field(default_factory=lambda: {'a': 0, 'd': 0})
    advances: int = 0
    jumps: int = 0
    jump_at: int | None = None
    spent: float = 0.
    crossings: int = 0
    aims: int = 0
    aim_walks: int = 0      # 上次对准之后的前进次数
    aim_divisor: int = NEAR_AIM_DIVISOR
    entries: int = 0
    handoffs: int = 0


class TargetUnavailable(TrainingSkip):
    """入场前确认所选副本不能直达：在本场列表核对并点击所选副本后，读到前往、追踪或最近图钉提示。

    recognize 读到这类提示即抛出；execute 只在本场列表点击之后、确认快速移动之前保留此类，
    其余时刻（来源不明的地图）改抛 TrainingSkip，文字不变。是 TrainingSkip 的子类，原调用方行为不变；
    独立队列只对这一类跳过并继续下一项。"""


class LimitReached(TrainingSkip):
    """已核实余额后，因扣费后会低于预留而不入场或不继续导航。属于正常到达上限，不是读数异常；
    一键日常在已核验的场次之后遇到它，与预计值停止一样记为完成。读数冲突、授权变化等仍用 TrainingSkip。"""


class NotFromList(TrainingSkip):
    """要求从历练列表出发，但起点是详情、入口或战斗等页面。原调用方行为不变。"""


@dataclass
class TrainingReceipt:
    entered: bool = False
    submitted: bool = False
    verified: bool = False
    exited: bool = False  # 已退出该场结算页；可回到大世界或进入已验证的新一场。
    restarted: bool = False
    energy_before: int | None = None
    # 新消耗计划（次数消耗/全部消耗）：领奖页实读余额决定的本次实扣（60 双倍 / 30 单倍），未领奖为 None。
    charged: int | None = field(default=None, compare=False)
    # 次数消耗：为下一场计划预扣的费用（独立官方路径的「再来一次」不使用此字段）。
    retry_cost: int | None = field(default=None, compare=False)
    planned_runs: int | None = 1  # 独立入口在读出策略前为 None
    later_rounds: list['TrainingReceipt'] = field(default_factory=list)
    # 已核验的场次后，因预算、预计余额或预留不足而正常停止（不是异常）。只记在首场回执上。
    limit_reached: bool = field(default=False, compare=False)
    shared_stop: str = field(default='', compare=False)
    energy_cap: int | None = None
    # 进程内唯一序号，供一键日常按回执身份去重（#105）。不随对象地址变化，不参与相等比较和 repr；
    # 不能由调用方指定，replace 出的新回执另取序号。
    serial: int = field(default_factory=count(1).__next__, init=False, repr=False, compare=False)

    # 这一场打完后认出了战后画面。entered 在点「进入历练」前就置真，领以前留下的奖励时也会置真，都不能说明打完了。
    fought: bool = field(default=False, compare=False)
    energy_after: int | None = field(default=None, compare=False)  # 末组结束后从列表复读，不使用估算值

    @property
    def rounds(self):
        return (self, *self.later_rounds)


ESTIMATE = '历练预计消耗'
EFFECTIVE = '历练有效场数'
TAKEOVER_HINT = f'若只想接手当前战斗，请关闭「{ALLOW}」'
VERIFIED = '本轮核对场数'
STOP = '历练停止原因'
AUTO_DAILY_RUNS = 999  # 一键日常不设固定场数：逐场结算后按实际余额决定是否还够下一场


def configure(task, *, daily=False):
    # 只改新配置的默认值。OK 读取已保存的 json 时保留类型和校验均通过的旧值；一键日常的旧场数由任务入口迁移。
    training_options.configure(task, daily=daily)
    task.default_config.update({ALLOW: False, RATE: SINGLE})
    task.config_type[RATE] = {'type': 'drop_down', 'options': [SINGLE, DOUBLE]}
    if daily:
        # 一键日常不设场数：按预算、实际余额、倍率和预留逐场决定是否续战。
        task.default_config[BUDGET] = 180
    else:
        # 独立入口此前没有这两个键，旧配置由 OK 补入默认值，仍为单场。
        task.default_config.update({RUNS: 1, BUDGET: 0})
        task.config_type[RUNS] = {'min': 1, 'max': 8}
    task.config_type[BUDGET] = {'min': 0, 'max': 480}
    # 旧配置没有此键，OK 补入 0，与原行为相同。
    task.default_config[RESERVE] = 0
    task.config_type[RESERVE] = {'min': 0, 'max': RESERVE_MAX}
    task.default_config[energy_refill.LIMIT] = 0
    task.config_type[energy_refill.LIMIT] = {'min': 0, 'max': energy_refill.LIMIT_MAX}
    if daily:
        task.default_config.update({training_options.AUTO: False, training_options.GOAL: True, training_options.ONLY: True})
        task.config_type[training_options.AUTO] = {'sub_configs': {True: [training_options.GOAL, TARGET, ALLOW]}}
        task.config_type[training_options.GOAL] = {'sub_configs': {True: [training_options.ONLY]}}
    descriptions = {
        RATE: '单倍 30 精力/场，双倍 60 精力/场。',
        RESERVE: '领奖后至少保留的精力，0 不预留。',
        energy_refill.LIMIT: '精力不够打完计划场数时用稳定剂补，一瓶 60 精力。',
    }
    tips = {
        RATE: '新配置默认单倍，双倍需手动选择。已保存的选择保持不变。',
        RESERVE: '入场前按已核实余额再限场数，扣费后余额不低于预留。',
        energy_refill.LIMIT: '每次运行分别计数，只用稳定剂，不用其他货币。用不出多一场时不用。队列暂不使用。',
    }
    if daily:
        descriptions.update({
            training_options.AUTO: '开启后选择副本；消耗精力需另行授权。',
            training_options.GOAL: '整轮打培养目标里第一个能直达的副本。关闭或没有可打目标时用手选副本。',
            training_options.ONLY: '只看当前危情等级所需材料，关闭看全部。同步修改游戏内设置，结束后不改回。',
            ALLOW: '关闭时不消耗精力。',
            BUDGET: '本轮最多消耗的精力，含首场。',
        })
        tips.update({
            ALLOW: '开启后才消耗精力：按领取倍率、本轮精力预算和预留精力逐场核对，上一场结算核验后才继续。'
                   '余额无法核实、上次领取结果不明或预算不足时停止，不再扣费。',
            BUDGET: '不设固定场数，按实际余额、领取倍率、剩余预算和预留精力续战；填 0 只打一场。'
                    '旧版的场数会在升级时折算进预算，不扩大原有上限。',
        })
    else:
        descriptions.update({
            ALLOW: '关闭时不消耗精力，只接手战斗。',
            RUNS: '默认 1 场，多场需填写预算。',
            BUDGET: '含首场；单场可填 0，多场必填。',
        })
        tips.update({
            ALLOW: '授权后才消耗精力，按场数、倍率和预算上限执行，默认单场。战斗中接手不领奖，也不续战。',
            RUNS: '上一场结算核验后才继续，达到场数或预算上限即停。',
            BUDGET: '达到场数或预算上限即停。',
        })
    if hasattr(task, 'config_description'):
        task.config_description.update(descriptions)
    task.config_tooltip = {**getattr(task, 'config_tooltip', {}), **tips}


def migrate_daily(raw, config):
    """#142 前的一键日常按「连续挑战上限」和预算取较小值；新版只留预算。迁移只会收紧，不会打开历练或消费。

    - 有「自动历练」键：新格式，不迁移。
    - 没有「自动历练」也没有场数键：不当旧版折算（可能是手工删了开关的新文件，或更早的版本），
      「自动历练」与「允许消耗精力领奖」都关闭，等用户重新选择和授权。
    - 有场数键（#142 前的文件）：「不刷」→ 开关关闭，同时关闭授权，避免以后打开开关时沿用旧授权直接扣费；
      选了分类 → 开关打开，原授权保留。按旧版 RunPolicy 复算上限（类型不符时按 OK 补入的旧默认 3 场、预算 180）：
      - 旧设置有效：新预算 = min(预算, 场数 × 当时倍率的单场费用)；旧预算 0 仍是只打一场，不解释为不限量。
      - 旧预算低于单场：保留原值，仍不入场。
      - 旧设置无效（场数或预算越界、多场却预算 0）：旧版不入场；关闭授权，等用户重新确认。
      - 倍率无效：旧版不扣费；按单倍折算预算，倍率保持无效，仍不扣费。
    迁移结果由任务入口在 OK 加载前整份写回，写入「自动历练」键后不再重做。
    """
    AUTO = training_options.AUTO
    if AUTO in raw:
        return []
    notes = []

    def disallow(reason):
        if config.get(ALLOW) is not False:
            dict.__setitem__(config, ALLOW, False)
        notes.append(f'{reason}，已关闭「{ALLOW}」，请重新确认')

    if RUNS not in raw:
        dict.__setitem__(config, AUTO, False)
        if config.get(TARGET) not in training_options.GROUPS:
            dict.__setitem__(config, TARGET, training_options.DEFAULT_GROUP)
        disallow(f'缺少「{AUTO}」开关，不按旧版折算，已关闭历练')
        return notes
    notes += training_options.migrate_daily(raw, config)
    if config.get(AUTO) is not True:
        disallow('旧版历练为不刷')
    runs = raw[RUNS] if isinstance(raw[RUNS], int) else 3  # OK 对类型不符的值补旧默认
    budget = raw.get(BUDGET, 180)
    budget = budget if isinstance(budget, int) else 180
    rate = raw.get(RATE)
    fee = 30 if rate == SINGLE else 60 if rate == DOUBLE else None

    def revoke(reason):
        disallow(f'旧版历练场数 {runs!r}、预算 {budget!r} {reason}')

    if type(runs) is not int or not 1 <= runs <= 8 or type(budget) is not int or not 0 <= budget <= 480:
        revoke('设置无效，旧版不会入场')
        return notes
    if not budget:
        if runs != 1:
            revoke('为多场却未填预算，旧版不会入场')
        else:
            dict.__setitem__(config, BUDGET, 0)
            notes.append('旧版单场、预算 0，新版仍只打一场')
        return notes
    rounds = min(runs, budget // (fee or 30))
    if not rounds:
        dict.__setitem__(config, BUDGET, budget)
        notes.append(f'旧版预算 {budget} 低于单场费用，保持不入场')
        return notes
    new = rounds * (fee or 30)
    dict.__setitem__(config, BUDGET, new)
    notes.append(f'旧版最多 {runs} 场、预算 {budget}，按{"单倍" if (fee or 30) == 30 else "双倍"}折算为新预算 {new}')
    return notes


def new_plan_active(config):
    """新消耗计划（次数消耗 / 全部消耗）只在「自动历练」已开启时生效。

    「未选择」「旧版预算」都不是新计划：分别沿用原提示与官方旧的单目标预算策略
    （旧配置迁移后为「旧版预算」，旧预算/倍率/预留/授权原样生效）。
    兼容旧式普通设置（尚未迁移的内存配置或旧版本保存的配置）：自动历练开启、
    仍选了具体的旧目标、而两种新清单都还是空的，就继续按旧倍率/预算/预留/授权执行。"""
    from src.daily_flow import consumption_plan as consumption
    return consumption.new_plan_active(config)


@dataclass(frozen=True)
class RunPolicy:
    cost: int | None
    runs: int
    budget: int | None
    reserve: int = 0  # 每场扣费后须保留的精力；0 与原行为相同
    # 结算页读不到余额。一键日常只按实际余额续战，因此不在结算页原地续战，每场退回入口核实。
    verify_each: bool = field(default=False, compare=False)

    @classmethod
    def read(cls, task, *, daily=False):
        from src.daily_flow import consumption_plan as consumption
        if daily and new_plan_active(task.config):
            # 新的消耗计划：实际场次与扣费序列由 run_training / 逐场余额决定；
            # 这里只给出不触发官方旧「预算/倍率」校验的宽松策略（预留仍按真实设置校验）。
            fee = cost(task)
            reserve = cls._reserve(task)
            mode = task.config.get(consumption.TRAIN_MODE_KEY)
            if mode == consumption.MODE_COUNT:
                entries = consumption.training_count_entries_from_config(task.config) or ()
                planned = sum(energy for _target, energy in entries)
                return cls(fee, AUTO_DAILY_RUNS, planned, reserve, True)
            if mode == consumption.MODE_ALL:
                return cls(30, AUTO_DAILY_RUNS, 30 * AUTO_DAILY_RUNS, reserve, True)
            return cls(fee, 1, fee, reserve, True)
        fee = cost(task)
        if not daily and not authorized(task):
            return cls(fee, 1, fee)  # 未授权不消费；场数设置不影响原有的战斗接手。
        if daily:
            # 一键日常不设场数：预算 0 只打一场，否则按预算能付的场数为上限，再由实际余额和预留逐场限制。
            budget = task.config.get(BUDGET, 180)
            if type(budget) is not int or not 0 <= budget <= 480:
                raise TrainingSkip('本轮精力预算设置无效')
            reserve = cls._reserve(task)
            if not budget:
                return cls(fee, 1, fee, reserve, True)
            return cls(fee, max(1, budget // fee) if fee else 1, budget, reserve, True)
        runs = task.config.get(RUNS, 1)
        budget = task.config.get(BUDGET, 0)
        if type(runs) is not int or not 1 <= runs <= 8 or type(budget) is not int or not 0 <= budget <= 480:
            raise TrainingSkip('连续挑战场数或精力预算设置无效')
        reserve = cls._reserve(task)
        if not budget:
            if runs != 1:
                raise TrainingSkip('连续挑战须填写本轮总精力预算')
            budget = fee
        return cls(fee, runs, budget, reserve)

    @staticmethod
    def _reserve(task):
        reserve = task.config.get(RESERVE, 0)
        if type(reserve) is not int or not 0 <= reserve <= RESERVE_MAX:
            raise TrainingSkip(f'预留精力设置无效（应为 0～{RESERVE_MAX}）')
        return reserve

    def allows(self, paid_rounds):
        return self.cost is not None and self.budget is not None and (paid_rounds+1)*self.cost <= self.budget

    def keeps_reserve(self, balance):
        """余额 balance 付本场费用后仍不低于预留。balance 须是已核实读数；预计值只能用来停止。"""
        return self.cost is not None and balance is not None and balance-self.cost >= self.reserve

    def remaining(self, paid_rounds, balance):
        """已付 paid_rounds 场、当前余额 balance 时，本轮从当前一场起最多还能付费的场数（场数、预算、预留取最严）。

        balance 为 None（未读到）时：预留为 0 只按场数和预算计；预留大于 0 时无法判断，返回 0。"""
        count = 0
        while paid_rounds+count < self.runs and self.allows(paid_rounds+count):
            if balance is None:
                if self.reserve:
                    break
            elif not self.keeps_reserve(balance-count*self.cost):
                break
            count += 1
        return count


@dataclass(frozen=True)
class CostEstimate:
    """运行前展示的消耗上限，不代表实际扣除。reason 非空时不作任何消费承诺。"""
    rate: str | None = None
    cost: int | None = None
    runs: int | None = None
    budget: int | None = None
    max_runs: int = 0
    max_energy: int = 0
    reason: str | None = None
    reserve: int = 0
    daily: bool = False  # 一键日常不设场数，只按预算显示
    summary: str | None = None

    def text(self):
        if self.summary:
            return self.summary
        if self.reason:
            return f'不消耗精力：{self.reason}'
        rate = '单倍' if self.rate == SINGLE else '双倍'
        if self.runs == 1 and self.budget == self.cost:
            plan = '单场'
        else:
            plan = f'预算 {self.budget}' if self.daily else f'计划 {self.runs} 场 · 预算 {self.budget}'
        tail = ('按实际余额、预算和预留逐场核对，每场结算核验后才继续' if self.daily
                else '实际以每场结算核对为准')
        text = (f'{rate} {self.cost} 精力/场 · {plan} · 本轮预计最多 {self.max_runs} 场、{self.max_energy} 精力'
                f'（上限，不是实际扣除；{tail}）')
        if self.reserve:
            text += f' · 预留 {self.reserve} 精力：入场前按已核实余额再限场数，扣费后余额不低于预留'
        return text


def estimate(config, *, daily=False):
    """按与实际执行相同的 RunPolicy 计算本轮最多付费场数和精力；只读配置，不触碰游戏。"""
    if daily:
        from src.daily_flow import consumption_plan as consumption
        if new_plan_active(config):
            mode = config.get(consumption.TRAIN_MODE_KEY)
            if mode == consumption.MODE_NONE:
                return CostEstimate(reason='未选择精力消耗方式；未选择不会自动历练。')
            if mode not in (consumption.MODE_COUNT, consumption.MODE_ALL):
                return CostEstimate(reason='历练精力消耗方式无效；请重新选择。')
            plan = consumption.training_plan(config)
            if not plan.ok:
                return CostEstimate(reason=plan.error or plan.text)
            if config.get(ALLOW) is not True:
                return CostEstimate(reason='未授权消耗精力（「允许消耗精力领奖」未开启）')
            reserve = config.get(RESERVE, 0)
            if mode == consumption.MODE_COUNT:
                rate = config.get(consumption.RATE_KEY, consumption.RATE_AUTO)
                unit = 60 if rate == consumption.DOUBLE else consumption.DAILY_UNIT
                entries = consumption.training_count_entries_from_config(config) or ()
                planned = sum(budget for _, budget in entries)
                runs = sum(count for _, count in plan.allocations)
                return CostEstimate(rate, unit, runs, planned, runs, planned,
                                    reason=plan.text, reserve=reserve, daily=True, summary=plan.text)
            return CostEstimate(consumption.RATE_AUTO, consumption.DAILY_UNIT, None, None,
                                max_energy=consumption.MAX_DAILY_BUDGET,
                                reason=plan.text, reserve=reserve, daily=True, summary=plan.text)
    target = training_options.selected(config, daily=daily)
    if daily and target == OFF:
        return CostEstimate(reason='历练未启用')
    goal = daily and config.get(training_options.GOAL) is True and config.get(training_options.AUTO) is True
    if target not in TARGETS and not (goal and target is None):
        return CostEstimate(reason='重案回顾目前不自动进入编队' if target == '永恒与瞬息' else '未选择可执行的分类和副本')
    if config.get(ALLOW) is not True:
        return CostEstimate(reason='未授权消耗精力（「允许消耗精力领奖」未开启）')
    holder = SimpleNamespace(config=config)
    if cost(holder) is None:
        return CostEstimate(reason='领取倍率无效，请重新选择')
    try:
        policy = RunPolicy.read(holder, daily=daily)
    except TrainingSkip as error:
        return CostEstimate(config.get(RATE), cost(holder), reason=str(error))
    rounds = 0
    while rounds < policy.runs and policy.allows(rounds):
        rounds += 1
    if not rounds:
        return CostEstimate(config.get(RATE), policy.cost, policy.runs, policy.budget,
                            reason='本轮精力预算低于单场费用，不入场' + ('' if daily else '；'+TAKEOVER_HINT))
    estimate = CostEstimate(config.get(RATE), policy.cost, policy.runs, policy.budget, rounds, rounds*policy.cost,
                            reserve=policy.reserve, daily=daily)
    return replace(estimate, summary='按培养目标 · ' + estimate.text()) if goal else estimate


def locked_detail(frame, hit):
    # 锁定原因会随危情等级和关卡条件变化，只核对详情版式与底部红色提示。
    if not (hit('training_return_enemy', 1415,306,1614,405,.86)
            and hit('training_return_preview', 1415,779,1607,860,.86)):
        return False
    b, g, r = frame[947:1025,1439:1884,:3].astype('int16').transpose(2,0,1)
    return ((r > 148) & (r-g > 78) & (r-b > 75)).sum() >= 120


_DIFFICULTY_SEP = re.compile(r'[·・•∙.。．\s]+')
_PAYOUT_SPECK = r'[^\dA-Za-z\u4e00-\u9fff+*/×✕✖−-]'
_PAYOUT_PATTERNS = {
    30: re.compile(rf'^(?:消耗|耗)?{_PAYOUT_SPECK}{{0,2}}[x×✕✖]30{_PAYOUT_SPECK}{{0,1}}获取奖励{_PAYOUT_SPECK}{{0,1}}$'),
    60: re.compile(rf'^(?:消耗|耗)?{_PAYOUT_SPECK}{{0,2}}[x×✕✖]60{_PAYOUT_SPECK}{{0,1}}获取2倍奖励{_PAYOUT_SPECK}{{0,1}}$'),
}


def _ordered_text(words):
    items = sorted(words or (), key=lambda w: getattr(w, 'x', 0))
    return normalize('NFKC', ''.join(w.text for w in items if w.text))


def _payout_line(words, fee):
    pattern = _PAYOUT_PATTERNS.get(fee)
    return bool(pattern and pattern.fullmatch(re.sub(r'\s+', '', _ordered_text(words)).lower()))


def _payout_reading(frame, task, row):
    """费用行认不出时写进日志：这两小块读到了什么、各有多大把握。只用来查原因，不参与判断。"""
    import cv2
    top, bottom, right = (451, 508, 941) if row == 30 else (585, 640, 1013)
    parts = []
    for name, left, end in (('「消耗」处', 689, 748), ('费用处', 761, right)):
        crop = cv2.resize(frame[top:bottom, left:end, :3], None, fx=3, fy=3)
        words = task.ocr(frame=crop, threshold=.1, log=False, screenshot=False) or ()
        parts.append(name + '读到 ' + ('、'.join(f'{w.name} {w.confidence:.2f}' for w in words) or '没读到字')
                     + f'（平均亮度 {frame[top:bottom, left:end, :3].mean():.0f}）')
    return '；'.join(parts)


def _difficulty(frame, task, hit, target, enter):
    from src.daily_flow.modules.training_level import read_levels, level_point
    def norm(value):
        return _DIFFICULTY_SEP.sub('', normalize('NFKC', value))
    def text(box):
        return _DIFFICULTY_SEP.sub('', _ordered_text(_read(task, frame, box)))
    def title(level):
        return norm(target + '·' + '一二三四五六'[level-1] + '阶')
    def named(level):
        y = level_point(level)[1]
        return text((97, y-24, 292, y+24)) == title(level)
    levels = read_levels(frame, hit, named)
    if not levels:
        return Scene()
    selected, highest = levels
    if not (1 <= selected <= 6 and 1 <= highest <= 6):
        return Scene()
    if (selected > highest) != (enter is None):
        return Scene()
    if text((97,37,292,98)) != norm(target) or text((1432,88,1720,157)) != title(selected):
        return Scene()
    energy, cap = _balance(task,frame,1623)
    if selected != highest:
        return Scene('difficulty',level_point(highest),energy,highest,energy_cap=cap)
    return Scene('enter',enter,energy,highest,energy_cap=cap)


def _entry_fee_ocr(frame, task):
    # 只在入场按钮已认准且原标价模板漏读时，用实际标价行补读。
    try:
        words = read_region_words(frame, task, 1587, 906, 1777, 956)
    except (RuntimeError, AttributeError):
        return False
    return re.fullmatch(r'消耗[:：]?[-−×x]?30', ''.join(words)) is not None


def _marker_readout(evidence):
    return ', '.join(f'{source}=({x},{y}),dx={x-960:+d}' for source, (x,y) in sorted(evidence.items())) or '无'


def _turn_tiles(frame):
    # Only scene background; no minimap, UID, chat or default character position.
    import cv2
    return tuple(cv2.resize(cv2.cvtColor(frame[y:b, x:r, :3], cv2.COLOR_BGR2GRAY),
                            ((r-x)//4, (b-y)//4), interpolation=cv2.INTER_AREA)
                 for x,y,r,b in ((390,155,770,395),(775,155,1155,395),(1160,155,1540,395)))


def _turn_witness(before, after):
    # Diagnostic only. Independent patches must agree before calling it movement.
    import cv2
    import numpy as np
    offsets = []
    if before is None or after is None:
        return '缺少可比较画面'
    for a,b in zip(before,after):
        if min(a.std(),b.std()) < 6:
            continue
        window = cv2.createHanningWindow((a.shape[1], a.shape[0]), cv2.CV_32F)
        (x,y), confidence = cv2.phaseCorrelate(a.astype('float32'), b.astype('float32'), window)
        if confidence >= .38 and abs(y) <= 3:
            offsets.append(4*x)
    if len(offsets) < 2:
        return '画面位移不确定（背景纹理或匹配不足）'
    center = float(np.median(offsets))
    agreeing = sum(abs(x-center) <= 8 for x in offsets)
    if agreeing < 2:
        return '画面位移不确定（各区域不一致）'
    if agreeing == len(offsets) and max(abs(x) for x in offsets) <= 4:
        return f'未见明显横移（估计 {center:+.0f}px，{agreeing} 区一致）'
    return f'画面横移估计 {center:+.0f}px（{agreeing} 区一致，不等同相机角度）'


def _same_view(before, after):
    # 只有无消费的导航按钮可容许少量位移，第三帧使用最新坐标。
    # 奖励标记坐标不参与 Scene 比较；同名指引的标记跳到别处时不算同一画面（#91）。
    if before is not None and after is not None and before.page == after.page and not steady(before, after):
        return False
    return before == after or bool(
        before and before.page in ('prep','list','travel') and before.point and after.point
        and replace(before, point=after.point) == after
        and max(abs(a-b) for a,b in zip(before.point,after.point)) <= 4)


RECHECK_SECONDS = 2.5   # 发送前那一眼对不上时，最多原地重看这么久
RECHECK_FRAMES = 30


def _resettled(before, after):
    """发送前重看时算不算同一画面：只容许按钮挪动几像素、精力自然恢复，标价和选项须完全一致。"""
    def near(a, b):
        return a == b or bool(a and b and max(abs(x-y) for x, y in zip(a, b)) <= 4)
    return bool(before and after and before.page == after.page and steady(before, after)
                and (before.energy == after.energy or regenerated(before.energy, after.energy))
                and near(before.point, after.point) and near(before.alternate, after.alternate)
                and replace(before, point=after.point, alternate=after.alternate, energy=after.energy) == after)


def _badge_mask(image):
    import cv2
    if image.dtype == 'uint8' and image.shape[2] == 3:
        return cv2.inRange(image, (0, 56, 166), (84, 174, 255))
    b, g, r = (image[:, :, i].astype(int) for i in range(3))
    return ((r > 165) & (g > 55) & (g < 175) & (b < 85)).astype('uint8')


def _double_badge_visible(frame, task, features=None) -> bool:
    if frame is None or getattr(frame, 'ndim', 0) != 3 or frame.shape[:2] != (1080, 1920):
        return False
    import cv2
    # 覆盖双排 (y=410..492)、单排 (y=494..576) 及少掉落居中排布 (x=360..1560)。
    band = frame[380:590, 360:1560, :3]
    # 模板的 43×21 区域要求至少 22% 橙色（199 点），OCR 至少要 150 点。
    # 先排除两条路径均不可能命中的画面，匹配大图时不同时保留颜色掩膜。
    orange = _badge_mask(band)
    if cv2.countNonZero(orange) < 150:
        return False
    fs = features or getattr(getattr(task, 'executor', None), 'feature_set', None)
    feature = fs.get_feature_by_name(frame, 'sp_auto_training_double') if fs is not None else None
    if feature is not None:
        tmpl = feature.mat
        if tmpl is not None and tmpl.shape[0] >= 28 and tmpl.shape[1] >= 48:
            # 模板底部 y>=28 混入了实战锻炼某道具的金角；只裁纯橙色「双倍」角标区在整行居中搜索。
            badge = tmpl[7:28, 5:48, :3]
            del orange
            scores = cv2.matchTemplate(band, badge, cv2.TM_CCOEFF_NORMED)
            _, top, _, at = cv2.minMaxLoc(scores)
            del scores
            if top >= .78:
                patch = band[at[1]:at[1]+badge.shape[0], at[0]:at[0]+badge.shape[1]]
                mask = _badge_mask(patch)
                if cv2.countNonZero(mask) / mask.size >= .22:
                    return True
            if not callable(getattr(task, 'ocr', None)):
                return False
            orange = _badge_mask(band)
    if callable(getattr(task, 'ocr', None)):
        import numpy as np
        _, _, stats, _ = cv2.connectedComponentsWithStats(orange, connectivity=8)
        candidates = sorted(
            (
                (int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]),
                 int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT]),
                 int(stats[i, cv2.CC_STAT_AREA]))
                for i in 1 + np.flatnonzero(stats[1:, cv2.CC_STAT_AREA] >= 120)
                if stats[i, cv2.CC_STAT_WIDTH] >= 20 and stats[i, cv2.CC_STAT_HEIGHT] >= 10
            ),
            key=lambda item: item[0],
        )[:3]
        for x, y, w, h, _area in candidates:
            try:
                words = read_region_words(
                    frame, task,
                    max(360, 360 + x - 8), max(380, 380 + y - 6),
                    min(1560, 360 + x + w + 8), min(590, 380 + y + h + 6),
                )
            except (RuntimeError, AttributeError):
                continue
            if '双倍' in ''.join(words):
                return True
    return False


def _retry_cta(frame, task):
    # 已由调用方确认「历练成功／获得／退出历练」；OCR只扫右侧按钮和其费用行。
    if frame[978:1005, 1092:1133, :3].mean() < 140:
        return None, None
    try:
        text = ''.join(read_region_words(frame, task, 1142,969,1288,1010))
        fee = ''.join(read_region_words(frame, task, 1138,918,1291,954))
    except (RuntimeError, AttributeError):
        return None, None
    if text == '再来一次' and re.fullmatch(r'消耗:?[-−]?30', fee):
        return (1214, 989), 30
    return None, None


CUT_OFF = '核对副本后断过线，不能确认旁边的奖励属于所选副本，未领取'
HALF_PROMPT = '看到了开启历练，没认出交互键', '看到了交互键，没认出开启历练'     # 已经走到门口，只是有一样没认准


def recognize(frame, task, hit, in_run=False, target=EXERCISE, *, edge_hit=None, marker_evidence=None, near_hint=None, glow=None, bright_key=None, plain_key=None,
              shape=None, landing=False, prefer_result=False, features=None, walking=False):
    def pressable():
        return (hit('training_interact', 896,504,986,628,.81) or hit('training_reward_f',896,504,986,628,.85)
                or plain_key is not None and plain_key())

    if walking:
        # 按住键走的时候只等「开启历练」或「领取」。提示走过去只露面约 0.7 秒，而非 1080p 的窗口里，画面上没有的图标
        # 要换几种大小各找一遍，像平时那样全找一眼要零点三秒，会错过或停得太晚。入口的名字在起步前已经认过。
        # 左上角按键不在了，就是换了画面。
        on_foot = lambda: hit('hud_h',310,25,365,88,.84) or bright_key is not None and bright_key()
        if in_run:
            if pressable() and hit('training_take', 1021,505,1223,630,.84):
                return Scene('reward_prompt')
            corner = hit('hud_alt',1780,77,1895,135,.81) or hit('hud_esc',1780,77,1895,135,.81)
            return Scene('reward_world') if corner and on_foot() else Scene()
        if hit('training_start', 1021,505,1223,630,.86):
            return Scene('open_prompt') if pressable() else Scene(detail=HALF_PROMPT[0])
        if hit('training_take', 1021,505,1223,630,.84) and pressable():  # 重启前打完没领的奖励（#1013）
            return Scene('reward_prompt')
        return Scene('gate_walk') if on_foot() else Scene()
    if training_targets.indirect(hit):
        raise TargetUnavailable('没有副本直达按钮，未前往或追踪')
    if not in_run and (percent := loading_percent(frame, task)):
        return Scene('loading', detail=percent)

    def mark(name, x, y, r, b, threshold=.90):
        return hit('training_'+name, x, y, r, b, threshold)

    def result_text(text, box):
        if frame is None or not callable(getattr(task, 'ocr', None)):
            return None
        items = [(w, re.sub(r'\s+', '', normalize('NFKC', w.text or ''))) for w in _read(task, frame, box) or ()]
        items = [(w, part) for w, part in items if part]
        if not items:
            return None
        items.sort(key=lambda pair: getattr(pair[0], 'x', 0))
        if len(items) > 1:
            ys = [w.y * 1080 for w, _ in items if hasattr(w, 'y')]
            if len(ys) > 1 and max(ys) - min(ys) > 20:
                return None
        if ''.join(part for _, part in items) != text:
            return None
        if not all(hasattr(w, 'x') and hasattr(w, 'y') for w, _ in items):
            return None
        xs = [w.x * 1920 for w, _ in items]
        ys = [w.y * 1080 for w, _ in items]
        point = round((min(xs) + max(xs)) / 2), round(sum(ys) / len(ys))
        x, y, r, b = box
        return point if x <= point[0] <= r and y <= point[1] <= b else None

    unknown = Scene()
    if target not in TARGETS:
        return unknown

    def result_scene(done_mark=None, leave_mark=None, got_mark=None):
        # 任意分辨率缩放后字形都可能掉分。标题只读到「获得」上方，退出位置取 1920×1080 基准坐标中心。
        if not (done_mark or result_text('历练成功', (850,206,1070,268))):
            return None
        leave = leave_mark or mark('exit', 601,936,809,1037,.83) or result_text('退出历练', (601,936,809,1037))
        if leave and (got_mark or mark('got', 895,253,1033,333) or result_text('获得', (895,253,1033,333))):
            # 只找首件物品的角标。两种排布同时命中时不能确认倍率。
            two_rows = mark('double', 575,410,687,492,.84)
            one_row = mark('double', 575,494,687,576,.84)
            if two_rows and one_row:
                return unknown
            double_badge = bool(two_rows or one_row) or _double_badge_visible(frame, task, features)
            retry_point, label_cost = _retry_cta(frame, task) if in_run and frame is not None else (None, None)
            return Scene('result', leave, double_badge=double_badge,
                         retry_point=retry_point, retry_label_cost=label_cost)
        return unknown

    if done_mark := mark('done', 838,185,1090,296,.84):
        return result_scene(done_mark)
    result_checked = False
    if prefer_result or source_size() == (1280, 720):
        result_checked = True
        if (scene := result_scene()) is not None:
            return scene
    elif (leave_mark := mark('exit', 601,936,809,1037,.83)) or (got_mark := mark('got', 895,253,1033,333)):
        result_checked = True
        if (scene := result_scene(leave_mark=leave_mark, got_mark=None if leave_mark else got_mark)) is not None:
            return scene
    if mark('payout', 438,246,701,351):
        confirm = mark('confirm', 1040,711,1223,813,.83) or result_text('领取奖励', (1040,711,1223,813))
        if not confirm or frame[746:780, 1028:1070, :3].mean() < 165:
            return Scene(detail='未确认可用的领取奖励按钮')
        if not (mark('confirm_text', 513,337,1039,415)
                or result_text('可消耗精力领取对应奖励,请确认是否领取', (513,337,1039,415))):
            return Scene(detail='未确认消耗精力的领奖说明')

        def price(fee):
            # 字形变化时分开核对图标两侧，避免精力图标被读成正文。仍须逐行核对费用。
            if fee == 30:
                row = mark('x1', 673,439,963,521,.85)
                box = (761,451,941,508)
            else:
                row = mark('x2', 669,567,1004,669,.85)
                box = (763,585,1013,640)
            if not row and not result_text('消耗', (689,box[1],748,box[3])):
                return False
            return _payout_line(_read(task, frame, box), fee)

        if not price(30):
            return Scene(detail='未确认单倍消耗30精力')
        energy, cap = _balance(task, frame, 1742)
        if energy is None:
            return Scene(detail='未读清领奖页右上角精力')
        def radio(key, y):
            return mark(key, 1284,y-26,1345,y+26,.91)
        one, two = radio('selected',477), radio('selected',611)
        # 亮暗空圈取决于悬停位置，不由行号决定。每行仍要求模板与圆心状态一致。
        empty1 = radio('clear1',477) or radio('clear',477)
        empty2 = radio('clear',611) or radio('clear1',611)
        # 模板之外核对圆心亮点。切换动画中两行同时亮或都暗时不给出确认目标。
        def dots(y):
            return (frame[y-5:y+6, 1309:1320, :3].min(axis=2) > 93).sum()
        # 1 倍领奖仅要求核实 x30 行与单倍选中态；双倍行未核实时不提供 alternate，禁止切到双倍。
        if one and not two and not empty1 and dots(477) >= 45 and dots(611) < 10:
            alternate = empty2 if empty2 and price(60) else None
            return Scene('single', confirm, energy, alternate=alternate, energy_cap=cap,
                         detail='未确认双倍消耗60精力' if empty2 and not alternate else '')
        if two and not one and empty1 and not empty2 and dots(611) >= 45 and dots(477) < 10:
            if price(60):
                return Scene('double', confirm, energy, alternate=empty1, energy_cap=cap)
            return Scene(detail='未确认双倍消耗60精力')
        return Scene(detail='未确认领奖倍率选中状态')

    if hit('combat_clock',870,140,999,214,.74):
        # 计时器仍在而目标或右侧 HUD 暂时漏检，不接管交互。
        return Scene('battle') if combat.training_visible(frame, hit) else unknown
    key = pressable()
    if key and mark('take', 1021,505,1223,630,.84):
        return Scene('reward_prompt')
    if in_run:
        if key:
            return unknown
        view = observe_reward_marker(frame, hit, edge_hit, marker_evidence, near_hint=near_hint, glow=glow,
                                     bright_key=bright_key, shape=shape)
        if (view.page == 'reward_world' and target == '滚石的炮火' and near_hint is None
                and frame is not None):
            from src.daily_flow.modules.training_reward_vision import distant_loops, marker_direction
            loops = distant_loops(frame)
            if loops:
                if marker_evidence is not None:
                    marker_evidence['distant_loops'] = loops
                return replace(marker_direction(loops), reward_loops=True)
        if view.reward_marker is not None:
            x, y = view.reward_marker
            try:
                words = read_region_words(frame, task, x-40, y+14, x+40, y+54)
                distance = re.fullmatch(r'([0-9]{1,3})m', ''.join(words), re.IGNORECASE)
                if distance:
                    if int(distance[1]) >= 100:  # 同屏的远处任务也标着米数
                        return Scene()
                    view = replace(view, reward_distance=int(distance[1]))
            except (RuntimeError, AttributeError):
                pass  # 无距离读数时仍复核标记，不将未知判定为近点。
        if view.reward_distance is not None and view.reward_distance > 5 and watching(frame):
            return unknown
        if view.page == 'unknown' and not result_checked:
            return result_scene() or unknown
        return view
    if mark('start', 1021,505,1223,630,.86):
        return Scene('open_prompt') if key else Scene(detail=HALF_PROMPT[0])
    fee = mark('fee',1553,877,1808,964)
    enter = mark('enter',1525,950,1817,1035,.83)
    if fee or (enter and _entry_fee_ocr(frame, task)):
        return _difficulty(frame,task,hit,target,enter) if enter else unknown
    if locked_detail(frame, hit):
        return _difficulty(frame,task,hit,target,None)
    if key:
        return Scene(detail=HALF_PROMPT[1])
    view = training_targets.recognize(frame, task, hit, target, bright_key=bright_key, landing=landing)
    if view.page == 'unknown' and not result_checked:
        scene = result_scene()
        if scene is not None:
            return scene
    return view


def wait_for_clock(hit):
    """演出中也要看倒计时，避免提前去找奖励。"""
    if hit('combat_clock', 870, 140, 999, 214, .74):
        return '计时仍在，已松键等候战斗提示恢复'


def _confirm_reward(journal, receipt, plan, label, *, check_budget, submit, wait, hold=None, charge=None,
                    click=None, shared=None):
    """Submit one already validated choice; an unknown result keeps the pending record.

    hold 在提交前按记录标识占用共享额度，charge 在核验到账后入账（#374）；都只在有共享预算时起作用。"""
    token = journal.begin(plan)
    if not token:
        raise RuntimeError('未取得领取记录')
    attempt = click or ClaimClick()
    try:
        check_budget()
        if hold is not None:
            hold(token)
        receipt.submitted = True
        if click is None:
            attempt.possible = True  # 未接入按下边界的提交函数，进入后不猜测是否已发送。
        submit()
        result = wait({'result'}, 14)
        if charge is not None:
            charge(token)
        journal.confirm(token, f'{label}提交后连续两帧历练成功、获得和退出按钮，未核对库存或剩余精力')
        receipt.verified = True
    except Exception:
        if attempt.withdraw(journal, token, shared):
            token = None  # 结果说明会从异常现场读取本次是否仍有未核验提交。
            receipt.submitted = False
            receipt.charged = None
            raise
        journal.mark_uncertain(token, f'{label}领取结果未明，不重试')
        raise
    return result


def execute(task, native, lease, journal, sample, guard, *, target=EXERCISE, receipt=None,
            direct_only=False, prepare=None, turn_probe=None, measure_turn=None, walk_probe=None, expected_energy=None, from_restart=False,
            retry_next=False, reserve=0, on_entry=None, remaining_authorization=None, auto_rate=False, single_only=False,
            charge_limit=None, reentered=False):
    if target not in TARGETS:
        raise RuntimeError('未选择可执行的历练目标')
    if auto_rate:
        _require_foreground_training(native)
    if receipt is None:
        receipt = TrainingReceipt()
    if receipt.submitted:
        raise RuntimeError('本轮已有历练领奖提交，不再重复')
    picked = [False]
    raw_sample = sample
    landing = False
    try:
        supported = set(signature(raw_sample).parameters)
    except (TypeError, ValueError):
        supported = set()

    def sample(reward=False, *, prefer_result=False, walking=False):
        try:
            kwargs = {}
            if landing:
                kwargs['landing'] = True
            if prefer_result and 'prefer_result' in supported:
                kwargs['prefer_result'] = True
            if walking and 'walking' in supported:
                kwargs['walking'] = True
            return raw_sample(reward, **kwargs) if kwargs else raw_sample(reward)
        except TargetUnavailable as error:
            if picked[0]:
                raise
            raise TrainingSkip(str(error)) from error  # 未在本项列表点击后出现：来源不明，不算本项不可用
    # 入场只要求能付最低倍率。次数消耗另有每场上限，战后仍需核对入场时的余额。
    limit = 30 if auto_rate else cost(task)
    if charge_limit is not None and not auto_rate:
        limit = charge_limit
    all_energy = auto_rate and charge_limit is None
    allowed = authorized(task)
    shared = reward_budget.shared_resource(task, 'energy') if direct_only else None
    if remaining_authorization is None:
        remaining_authorization = 60 if auto_rate and not single_only else limit

    reward = False
    search_pages = {'reward_world', 'reward_search_world'}
    search = SearchBudget()  # 本场战后补找共用；下一场重新调用 execute 时重算
    near = NearBudget()  # 本场近点对齐共用；重入近点不重置，下一场重算

    def wait(accepted, timeout=10, *, choose_route=False, allow_final_step=False, search_fallback=False, search_edge=None, allow_unread_search=False,
             retry_prompt=False, reason='未确认历练下一步，停止操作'):
        loader = Loading(task, monotonic)
        until = monotonic()+timeout
        last, seen = None, recoveries()
        waited_for_star = False
        stable_world = stable_prompt = False
        while loader.now() < until:
            guard()
            view = sample(reward, prefer_result=accepted == {'result'})
            if loader.wait(view.detail if view.page == 'loading' else None):
                last = None
                retry_prompt = False
                continue
            if seen != recoveries():     # 断线前后的画面不算连续两帧
                last, seen = None, recoveries()
                retry_prompt = False
            if retry_prompt and view.page != 'open_prompt':
                # 单独一张没认出提示不算。看到详情，或连着两张没有提示，说明 F 有了反应，不补按。
                retry_prompt = view.page not in accepted and (last is None or last.page == 'open_prompt')
            stable_prompt = retry_prompt and view.page == 'open_prompt' and view == last
            if view.page == 'result' and 'result' in accepted:
                # 成功过场中角标可能稍晚出现。缺少角标本身不能证明单倍到账。
                if limit == 30 and view.double_badge:
                    raise RuntimeError('单倍提交后出现双倍标记，需人工核对')
                if limit == 60 and not view.double_badge:
                    view = Scene()
            if view.page in accepted and _same_view(last, view):
                if choose_route and view.page != 'reward_prompt' and view.reward_star_checked:
                    # 星芒坐标不参与页面判等。只有连续两帧的同一位置才交给星芒对中。
                    first, second = last.reward_star, view.reward_star
                    if not first or not second or max(abs(a-b) for a,b in zip(first, second)) > 24:
                        if not waited_for_star:
                            # 战后 HUD 可能先于领奖特效出现。只等一次，随后从新帧重新确认。
                            waited_for_star = True
                            task.info_set('历练选路', '原地等待星芒加载 0.35 秒')
                            task.sleep(.35)
                            last = None
                            continue
                        task.info_set('历练选路', f'星芒两帧未确认，前帧={first}，当前={second}')
                        view = replace(view, reward_star=None)
                if view.energy is not None:
                    if receipt.energy_cap is not None and receipt.energy_cap != view.energy_cap:
                        raise TrainingSkip('精力上限前后不一致，已停止历练')
                    receipt.energy_cap = view.energy_cap
                return view
            stable_world = ((view.page in (search_pages if search_fallback else {'reward_world'})
                             or (search_fallback and view.page == search_edge))
                            and _same_view(last, view))
            last = view
            task.sleep(.08)
        if stable_prompt or ((allow_final_step or search_fallback) and stable_world):
            return last
        if allow_unread_search and last is not None and (last.page in search_pages | {'unknown', search_edge}
                                                         or last.page in accepted):
            # 未读清，或指引只出现一帧（如转向后由屏边变为画内）：仅交给原地重读，不授权输入。
            return Scene()
        if last and last.page == 'unknown' and last.detail and accepted <= {'single', 'double'}:
            reason += f'（{last.detail}）'
            row = {'未确认单倍消耗30精力': 30, '未确认双倍消耗60精力': 60}.get(last.detail)
            if row and 'with_frame' in supported:
                fresh, frame = raw_sample(True, with_frame=True)    # 急停、失焦照常抛出
                try:
                    # 补取的这一张要确认还是同一个领奖窗口、同一行没读出来。换了页或断过线就不读，别处的字不进日志。
                    if seen != recoveries():
                        pass
                    elif fresh.page in accepted:
                        task.info_set('领奖窗口读数', '停下后补取一张，已经能读对')
                    elif fresh.page == 'unknown' and fresh.detail == last.detail:
                        task.info_set('领奖窗口读数', '停下后补取一张：' + _payout_reading(frame, task, row))
                except Exception:
                    pass    # 只少一行日志，原来的停止原因照常给出
        if not receipt.entered and last and accepted.intersection({'travel', 'list', 'gate_walk', 'open_prompt'}):
            detail = last.detail
            if last.page in accepted:
                detail = '画面没能连续确认'
            elif not detail and picked[0]:
                detail = '没认出标价和快速移动按钮'
            elif not detail and 'open_prompt' in accepted and 'travel' not in accepted:
                detail = '没认出左上角按键和开启提示'
            if detail:
                reason += f'（{detail}）'
                task.info_set('历练导航', reason)
        if direct_only and not receipt.entered:
            raise TrainingSkip(reason, page_timeout=True)
        raise RuntimeError(reason)

    def can_pay():
        # 次数消耗的 60 场和自动倍率下一场的 60/30 都按实读余额改 limit；不拿旧配置费率再比一次。
        return allowed and authorized(task) and (auto_rate or charge_limit is not None or cost(task) == limit)

    def unpaid(energy, action, before=None):
        """付不了这一场时，写明是哪一样不行；都行就返回 None。before 是上一页读到的精力。"""
        if not can_pay():
            return ('没有打开「允许消耗精力领奖」' if task.config.get(ALLOW) is not True else '还没选领取倍率' if cost(task) is None
                    else '历练的精力设置没填好，或开始以后改过') + f'，{action}'
        if energy is None:
            return f'没读到当前精力，{action}'
        if energy < limit:
            return f'当前精力 {energy}，不够这一场的 {limit}，{action}'
        if before is not None and (energy < before if all_energy else not regenerated(before, energy)):
            return f'精力读数对不上，上一页 {before}，现在 {energy}，{action}'

    claim_trip = None   # 直接领取旁边的奖励时，记下核对副本那一刻的断线次数

    def same_trip():
        """提示和领奖窗口都不写副本名，只有从列表核对到领取一直没断过线，才算所选副本的奖励。"""
        if claim_trip is not None and claim_trip != recoveries():
            raise RuntimeError(CUT_OFF)

    player = None

    def check_player():
        if player is not None and (player.movement_pressed or player.touched):
            message = ('领奖接近中检测到玩家手动方向键，已停止整轮' if player.movement_pressed
                       else '检测到手动操作键盘或鼠标')
            task.info_set('历练星芒', message)
            raise hard_stop(message)

    def missed(message):
        """没走到奖励或一直认不清画面：只放弃这一场，由日常确认回到大世界后接着做别的。玩家动过键鼠仍停整轮。"""
        check_player()
        return RuntimeError(message)

    def check_budget():
        check_player()
        guard()
        if not can_pay():
            raise RuntimeError('未授权消耗精力或领取倍率变化，已停止')
        same_trip()

    def check_shared(balance):
        if shared is None or not can_pay():
            return
        if reward_budget.shared_resource(task, 'energy') is not shared:
            raise RuntimeError('共享精力预算已变化，已停止历练')
        if shared.available(balance=balance, authorized=remaining_authorization) < limit:
            reason = shared.blocked(limit, balance=balance, authorized=remaining_authorization)
            if receipt.entered:
                raise RuntimeError(reason)
            raise LimitReached(reason)

    def skip(reason, kind=TrainingSkip):
        if direct_only:
            raise kind(reason)
        return reason

    def below_reserve(energy):
        # 只在余额够付单场、扣费后低于预留时成立；预留 0 时恒为否，原有判断不变。
        return bool(reserve) and energy is not None and limit <= energy < limit+reserve

    def reserve_reason(energy, action, kind='读到余额'):
        return f'{kind} {energy}，扣除本场 {limit} 后低于预留 {reserve}，{action}'

    def unchanged(view, read):
        """领奖和续战按下前的最后一眼。对不上或刚断线时还没点，限时重看，须连续两帧和确认过的画面完全一致。"""
        seen = recoveries()
        if read() == view and seen == recoveries():
            return True
        until, seen, same = monotonic()+RECHECK_SECONDS, recoveries(), 0
        for _ in range(RECHECK_FRAMES):
            if monotonic() >= until:
                break
            task.sleep(.08)
            check_budget()
            journal.assert_clear()
            same = same+1 if read() == view else 0
            if seen != recoveries():
                same, seen = 0, recoveries()
            if same == 2:
                return monotonic() < until      # 取帧太慢就不算刚看过
        return False

    def reward_panel():
        """领奖窗口。淡入时双倍那行可能还认不出，连续两帧一样也未必显示全，要选双倍时多看几次。只读，不点。"""
        view = wait({'single', 'double'})
        for _ in range(PANEL_REREADS):
            if (view.page != 'single' or view.alternate or single_only or charge_limit == 30
                    or (limit == 30 and not auto_rate)):
                break
            task.sleep(.15)
            view = wait({'single', 'double'})
        return view

    def send(view, paid=False):
        check = check_budget if paid else guard
        check()
        journal.assert_clear()
        seen = recoveries()

        def look():
            fresh = sample(reward, prefer_result=view.page == 'result')
            if view.page == fresh.page == 'result':
                fresh = replace(fresh, retry_point=None, retry_label_cost=None)
            return fresh

        def reconfirm():
            """还没发送，限时重看。连续两帧仍是原来的画面才继续；要按 F 的提示断线后不再沿用。"""
            nonlocal seen
            if view.page not in ('open_prompt', 'reward_prompt'):
                seen = recoveries()
            until, last = monotonic()+RECHECK_SECONDS, None
            for _ in range(RECHECK_FRAMES):
                if monotonic() >= until or (view.page in ('open_prompt', 'reward_prompt') and seen != recoveries()):
                    return None
                task.sleep(.08)
                check()
                fresh = look()
                if seen != recoveries():
                    last, seen = None, seen if view.page in ('open_prompt', 'reward_prompt') else recoveries()
                    continue
                if not _resettled(view, fresh):
                    last = None
                elif last is not None and _resettled(last, fresh):
                    return fresh if monotonic() < until else None   # 取帧太慢就不算刚看过
                else:
                    last = fresh
            return None

        fresh = look()
        if not _same_view(view, fresh) or seen != recoveries():
            fresh = reconfirm()
            if fresh is None:
                if view.page == 'enter':
                    receipt.entered = False     # 「进入历练」没有点下去
                if direct_only and not receipt.entered:
                    raise TrainingSkip('历练画面在操作前变了，没有操作', page_timeout=True)
                raise RuntimeError('历练画面在操作前变了，没有操作')
            check()
            journal.assert_clear()
        view = fresh
        if view.page == 'scroll':
            if target != '腐化实验':
                raise TrainingSkip('列表与所选目标不符')
            native.training_scroll(view.point, check)
            task.sleep(.40)
        elif view.page in ('single', 'double'):
            y = 477 if limit == 30 else 611
            if not view.alternate and view.detail:
                raise RuntimeError(f'未确认历练下一步，停止操作（{view.detail}）')
            if not view.alternate or not (1284 <= view.alternate[0] <= 1345 and abs(view.alternate[1]-y) <= 12):
                raise RuntimeError('未确认目标倍率的未选中圆点')
            native.click_client('training_'+view.page, view.alternate, check)
        elif view.point:
            native.click_client('training_'+view.page, view.point, check)
        elif view.page in ('open_prompt','reward_prompt'):
            native.activity_keys(('f',), .06, check)
        else:
            raise RuntimeError('没有可执行的历练动作')
        task.sleep(.06)

    calibrated = turn_rate.TURN.known if measure_turn is None else None

    def check_turn(check):
        """本场头一次要转视角前，站着核对转角。刚核对过返回 True：过了几秒，手上的画面旧了，要重新看过再决定转不转。"""
        nonlocal calibrated
        if calibrated is not None:
            return False
        calibrated = bool(measure_turn(check))
        return True

    def search_limit(last, why=None):
        why = why or search.exhausted() or f'累计补找达到 {SECONDS_CAP:.0f} 秒'
        summary = search.summary(last.page)
        task.info_set('历练补找', f'{why}；{summary}')
        return RuntimeError(f'原地补找达到上限（{why}），未找到奖励；{summary}，未移动或领奖')

    def search_reward(view, routes, direction, *, initial=False, turn_cap=None):
        # Same-direction, stationary bounded search. Relative mouse units are
        # not a heading; reaching the limit does not prove a full revolution.
        # 同一场的首次搜索和退回搜索共用 search 的转向、回中、轮次和累计用时上限。
        side = 'left' if direction.startswith('left') else 'right'
        fallback_edge = 'reward_' + side + '_edge'
        candidates = routes if initial else routes - {fallback_edge}
        fallback = search_pages if initial else search_pages | {fallback_edge}
        sweep_direction = side + ('_small' if direction.endswith('_small') else '_far')
        divisor = 1
        if turn_cap:
            suffix, divisor = turn_cap
            sweep_direction = side + suffix
        start = monotonic()
        until = start + max(0., SECONDS_CAP - search.spent)
        previous = view
        rereading = False
        last = view
        try:
            while not search.exhausted() and monotonic() < until:
                check_budget()
                journal.assert_clear()
                fresh = sample(reward)
                last = fresh
                search.saw(fresh.page)
                if monotonic() >= until:
                    break
                if fresh.page in candidates and _same_view(previous, fresh):
                    search.reason = f'连续两帧确认 {fresh.page}，交给接近流程'
                    task.info_set('历练导航', f'累计补找 {search.turns} 次后看到宝箱')
                    return fresh
                if fresh.page not in candidates | fallback | {'unknown'}:
                    search.reason = f'离开战后画面：{fresh.page}'
                    task.info_set('历练补找', search.summary(fresh.page))
                    raise RuntimeError(f'补找期间离开战后画面：{fresh.page}，未继续转动')
                # 未知画面不发输入，等待重新确认；两种已识别大世界属于同一状态，
                # 不因边缘提示闪现就在补找前中断。
                if fresh.page not in fallback or previous.page not in fallback:
                    if conflicting(previous, fresh):
                        search.reason = '相邻两帧奖励方向相反，原地补读'
                    elif fresh.page in candidates:
                        search.reason = f'{fresh.page} 仅一帧，等待复现'
                    elif fresh.page == 'unknown':
                        search.reason = '画面未读清，原地补读'
                    if fresh.page == 'unknown' and not rereading:
                        task.info_set('历练导航', '转动后暂未读清，原地补读，不退出搜寻')
                        rereading = True
                    previous = fresh
                    task.sleep(.08)
                    continue
                if rereading:
                    task.info_set('历练导航', '已重新确认战后画面，沿原方向继续搜寻')
                    rereading = False
                began = monotonic()
                if check_turn(check_budget):
                    took = monotonic()-began        # 核对的几秒不算补找用时
                    start, until, previous = start+took, until+took, Scene()
                    continue
                search.before_turn(fresh, divisor)
                if search.exhausted():
                    break
                search.reason = f'{fresh.page}，沿 {sweep_direction} 原地补找'
                outcome = (native.training_turn(sweep_direction, check_budget, divisor=divisor)
                           if divisor > 1 else native.training_turn(sweep_direction, check_budget))
                search.after_turn(outcome)
                if initial and outcome == 'turned':
                    task.info_set('历练导航', f"未见奖励标记，原地向右搜索 {search.turns}/{TURN_CAP}")
                if turn_probe is not None:
                    turn_probe(f"第 {search.rounds} 轮补找 · 累计 {search.turns}/{TURN_CAP} {sweep_direction} {outcome}")
                previous = Scene()
                task.sleep(.16 if outcome == 'turned' else .06)
        finally:
            search.spent += monotonic() - start
        raise search_limit(last)

    def nearby_reward(view):
        # 只跟踪当前帧可见的同一个领奖标记。A、D 分别计数，近点独立计数。
        # 同一场重入沿用 near 的次数与用时；锚点、阻断与丢标计时只属于本次进入。
        near.entries += 1

        def movement(v):
            if v.page not in ('reward_walk','reward_adjacent') or v.reward_marker is None:
                return None
            dx = v.reward_marker[0]-960
            if abs(dx) < (NEAR_WIDE_PX if near.crossings else 65):
                return 'w'
            if abs(dx) <= 295:
                return 'd' if dx > 0 else 'a'
            return None

        def close(a, b, limit):
            return max(abs(p-q) for p,q in zip(a,b)) <= limit

        def continuous(v):
            # 与本次进入最近一次连续确认的位置比对；跳到别处的标记不授权移动或转向。
            # 只有刚做过横移或对准转向、其后每帧都看得到标记时，才容许横坐标大幅变化；
            # 前进之后或中间丢过标记都要核对横纵两向。无标记的屏边提示无法比对。
            if anchor is None or v.reward_marker is None:
                return True
            dx, dy = (abs(a-b) for a,b in zip(v.reward_marker, anchor))
            return dy <= NEAR_REACQUIRE[1] and (lateral_shift or dx <= NEAR_REACQUIRE[0])

        def same_target(v):
            return movement(v) if continuous(v) else None

        def jump():
            """按住 W 跳，途中丢标、偏离或靠近就松键。交互仍由外层重新确认。"""
            first = True

            def release():
                nonlocal first
                journal.assert_clear()
                if first:
                    first = False
                    jump_forward(native, check_budget, task.log_info, SLANT if near.jumps else 0)
                    near.jump_at = distance
                    near.jumps += 1
                    return False
                seen = sample(True)
                return (same_target(seen) != 'w' or seen.reward_recovered or seen.reward_distance is None
                        or not 5 < seen.reward_distance <= distance)
            with release_on_reconnect():
                native.activity_keys(('w',), min(LAND, (distance-3)/SPEED), check_budget, release_when=release)

        active_pages = {'reward_walk','reward_adjacent','reward_prompt','reward_world',
                        'reward_search_world','unknown',*TURNS}
        start = monotonic()
        next_step = start
        previous = view
        last = view
        lost_since = None
        anchor = view.reward_marker if movement(view) else None
        anchor_distance = view.reward_distance if anchor else None
        anchor_loops = view.reward_loops if anchor else None
        handoff = None
        nearest = None
        pending = None      # 上一个移动：(键, 移动前标记, 移动前距离)，待新帧核验
        lateral_shift = False   # 刚横移或对准转向且其后未丢标：容许横坐标跳动
        blocked = {}        # 本次进入内不再重复的键及原因
        stalls = {'a': 0, 'd': 0, 'w': 0, 'turn': 0}
        exit_reason = '达到阶段时限'
        epoch = recoveries()
        try:
            while near.spent + monotonic() - start < NEAR_SECONDS:
                check_budget()
                journal.assert_clear()
                fresh = sample(True)
                if epoch != recoveries():
                    # 断线重连前后的画面不能拼成连续两帧；清空旧候选，重新确认领奖标记。
                    epoch = recoveries()
                    previous = Scene()
                    pending = None
                    lateral_shift = False
                    lost_since = None
                    if handoff is not None:
                        handoff.forget()
                if fresh.reward_loops and anchor_loops is False:
                    fresh = Scene()  # 已看到宝箱，双环不能替代丢失的图标。
                last = fresh
                point = fresh.reward_marker or fresh.reward_edge
                if handoff is not None and not point:
                    handoff.forget()
                if fresh.reward_marker is None:
                    lateral_shift = False  # 中间丢标：重现的标记须回到原位附近
                if fresh.page == 'reward_prompt':
                    if previous.page == 'reward_prompt':
                        return fresh  # 交给已有交互流程，发送 F 前还会再核对一帧
                    # 单帧提示只中断移动，不按 F，也不据此继续走。
                    task.info_set('历练导航', f'{near.stage}：交互提示仅一帧，暂停移动复核')
                    lost_since = None
                    previous = fresh
                    task.sleep(.10)
                    continue
                if fresh.page not in active_pages:
                    exit_reason = '战后页面已变化'
                    break
                # 短步和转向后 previous 会清空。切换来源时独立复核四帧，
                # 旧坐标和上一步的位移均不能作为新图标的接近证据。
                if point and anchor_loops is None:
                    anchor_loops = fresh.reward_loops
                if point and anchor_loops and not fresh.reward_loops:
                    anchor_loops = False
                    anchor = anchor_distance = pending = nearest = None
                    lateral_shift = False
                    handoff = RewardSpots()
                if handoff is not None and point:
                    if handoff.add(point):
                        exit_reason = '旁边多了一个领奖标记，分不清是哪一个，未按交互'
                        break
                    if not handoff.steady:
                        previous = fresh
                        task.sleep(.10)
                        continue
                    handoff = None
                if (fresh.page in TURNS and previous.page == fresh.page
                        and previous.reward_loops == fresh.reward_loops
                        and continuous(fresh) and continuous(previous)
                        and (fresh.reward_marker is None) == (previous.reward_marker is None)
                        and (fresh.reward_marker is None or close(fresh.reward_marker, previous.reward_marker, 42))):
                    # 连续两帧同一方向提示：目标已离开近点范围，交回对准转向与有界补找。
                    if near.handoffs >= NEAR_HANDOFF_CAP:
                        exit_reason = f'已交回转向 {near.handoffs} 次，目标仍反复离开近点'
                        break
                    near.handoffs += 1
                    task.info_set('历练导航', f'{near.stage}：宝箱已离开近处，重新对准')
                    return fresh
                direction = same_target(fresh) if movement(fresh) else None
                if direction:
                    lost_since = None
                elif lost_since is None:
                    lost_since = monotonic()
                    task.info_set('历练导航', f'{near.stage}：暂未确认同一领奖标记，原地补读')
                elif monotonic()-lost_since >= NEAR_LOST:
                    exit_reason = f'连续 {NEAR_LOST:.0f} 秒未重获同一领奖标记'
                    break
                if not (direction and direction == movement(previous) and previous.reward_loops == fresh.reward_loops
                        and close(fresh.reward_marker, previous.reward_marker, 42)):
                    previous = fresh  # 丢标、歧义、换位或 F 仅出现一帧时只补读，不走。
                    task.sleep(.10)
                    continue
                marker, distance = fresh.reward_marker, fresh.reward_distance
                pair_jump = (distance is not None and previous.reward_distance is not None
                             and abs(distance-previous.reward_distance) > NEAR_JUMP_M)
                anchor_jump = (distance is not None and anchor_distance is not None
                               and abs(distance-anchor_distance) > NEAR_JUMP_M)
                if pair_jump or anchor_jump:
                    # 读数跳变不作近点或越过的证据，本对帧不移动，以新读数重新起算。
                    task.info_set('历练导航', f'{near.stage}：距离读数跳变 {anchor_distance}→{distance} 米，暂停复核')
                    anchor_distance = None if pair_jump else distance
                    nearest = None
                    previous = fresh
                    task.sleep(.10)
                    continue
                if pending is not None:
                    key, before, before_distance = pending
                    pending = None
                    dx0, dx1 = before[0]-960, marker[0]-960
                    flipped = direction in ('a','d') and dx0*dx1 < 0
                    if key in ('a','d') and flipped:
                        near.crossings += 1
                        task.info_set('历练导航', f'{near.stage}：横移跨过目标，改为放宽正前方容差并小幅对准转向')
                    elif key == 'turn' and flipped:
                        near.aim_divisor = min(16, near.aim_divisor*2)
                    elif key in ('a','d','turn') and abs(dx1) > abs(dx0)+NEAR_GROW_PX:
                        blocked[key] = f'{key} 后偏差由 {dx0:+d} 增至 {dx1:+d}'
                    elif key == 'w' and None not in (distance, nearest) and distance > nearest:
                        blocked[key] = f'前进后距离由 {nearest} 增至 {distance} 米，疑似越过目标'
                    # 前进时标记本就可能原位不动，只有两次都读到且相同的距离才算无进展；
                    # 横移以标记横坐标为证据，距离缺失不额外作证。
                    same_distance = (distance == before_distance if key in ('a','d','turn')
                                     else None not in (distance, before_distance) and distance == before_distance)
                    if close(marker, before, NEAR_STALL_PX) and same_distance:
                        stalls[key] += 1
                        if stalls[key] >= NEAR_STALL_CAP:
                            blocked[key] = f'{key} 连续 {stalls[key]} 次无进展'
                    else:
                        stalls[key] = 0
                if distance is not None:
                    nearest = distance if nearest is None else min(nearest, distance)
                    if near.jump_at is not None and distance == previous.reward_distance and distance <= near.jump_at-5:
                        near.jumps, near.jump_at = 0, None
                anchor, anchor_distance = marker, distance
                lateral_shift = False
                if (near.stage == '开始对齐' and distance is not None
                        and previous.reward_distance is not None
                        and max(distance, previous.reward_distance) <= 5):
                    near.stage = '近点补位'
                    near.steps = {'a': 0, 'd': 0}
                    near.crossings = 0
                    near.spent, start = 0., monotonic()
                    task.info_set('历练导航', '已确认距奖励点不超过 5 米，左右次数独立重新计数')
                    direction = movement(fresh)
                # 跨过目标后不再同幅度来回横移，改用已有的小幅视角转向把标记拉回正前方。
                action = 'turn' if direction in ('a','d') and near.crossings else direction
                jumping = (action == 'w' and action in blocked and stalls['w'] >= NEAR_STALL_CAP and near.jumps < 2
                           and near.stage == '开始对齐' and not fresh.reward_recovered and not previous.reward_recovered
                           and distance is not None and distance == previous.reward_distance == nearest and distance > 5)
                if action in blocked and not jumping:
                    exit_reason = f'{blocked[action]}，停止重复原方向'
                    break
                if (action == 'w' and near.advances >= 36 or action in near.steps and near.steps[action] >= 5
                        or action == 'turn' and near.aims >= NEAR_AIM_CAP):
                    exit_reason = f'{action} 已达本场上限'
                    break
                if monotonic() >= next_step:
                    if action == 'turn' and check_turn(check_budget):
                        previous = Scene()
                        continue
                    pending = (action, marker, distance)
                    lateral_shift = action != 'w'
                    if action == 'turn':
                        side = 'right' if marker[0] > 960 else 'left'
                        divisor = near.aim_divisor
                        search.before_turn(fresh, divisor)
                        outcome = native.training_turn(side+'_small', check_budget, divisor=divisor)
                        search.after_turn(outcome, aimed=True)
                        if outcome == 'turned':
                            near.aims += 1
                            near.aim_walks = 0
                            task.info_set('历练导航', f'{near.stage}：小幅对准转向 {near.aims}/{NEAR_AIM_CAP}'
                                                      f'（1/{divisor}）')
                        else:
                            pending, lateral_shift = None, False  # 只移动了鼠标，画面比较基准不变
                        if search.exhausted():
                            exit_reason = f'补找预算已用尽：{search.exhausted()}'
                            break
                        next_step = monotonic()+.24
                    elif action == 'w':
                        if jumping:
                            jump()
                            del blocked['w']
                        else:
                            native.activity_keys(('w',), .12, check_budget)
                        near.advances += 1
                        near.aim_walks += 1
                        if near.aim_walks >= NEAR_AIM_RENEW:
                            near.aims = 0
                        next_step = monotonic()+.24
                        if near.advances == 1 or near.advances % 5 == 0:
                            task.info_set('历练导航', f'{near.stage}：对齐后向前 {near.advances}/36；距离 {distance} 米')
                    else:
                        native.activity_keys((direction,), .12, check_budget)  # 驱动只接受 0.12 秒单键 A/D
                        near.steps[direction] += 1
                        task.info_set('历练导航', f'{near.stage}：{"右" if direction == "d" else "左"}移 '
                                                  f'{near.steps[direction]}/5；等待 F 领取')
                        next_step = monotonic()+2
                    previous = Scene()
                    task.sleep(.10)
                    continue
                previous = fresh
                task.sleep(.10)
        finally:
            near.spent += monotonic() - start
        raise RuntimeError(f'近点横移或前进未确认领奖：{near.stage}，末帧={last.page}，'
                           f'原因={exit_reason}，标记={last.reward_marker}，距离={last.reward_distance}，'
                           f'左={near.steps["a"]}/5，右={near.steps["d"]}/5，向前={near.advances}/36，'
                           f'跨过={near.crossings}，对准转向={near.aims}/{NEAR_AIM_CAP}，进入近点={near.entries} 次，交回转向={near.handoffs} 次；未领奖')

    def settled(page, check, reason):
        """松键后人还会往前滑将近一秒，停稳再看。入口停在远处时继续短步往前，走过头才短步退回。

        只有还看得出站在入口前或战后的大世界里才动。加载、战斗、菜单和认不出的画面都不按键，动到一半变了就马上松手。"""
        def still_here(view):
            return (view.page.startswith('reward_') if reward
                    else view.page in ('gate_walk', 'world') or view.detail in (training_targets.NO_NAME, *HALF_PROMPT))

        def back():
            fresh = sample(reward, walking=True)
            return fresh.page == page or not still_here(fresh)

        taps = 0

        def tap():
            """提示只在很窄的一段里出现，松键后人还会滑过去，停稳再看就没了。看到就马上按。

            这里的 F 只打开副本详情，不花精力。打开了返回详情页，没打开返回 None，接着微调。"""
            nonlocal taps
            if taps >= GATE_TAPS:
                return None
            taps += 1
            check()
            native.activity_keys(('f',), .06, check)
            task.info_set('历练导航', f'走动中看到开启历练，立即按 F（{taps}/{GATE_TAPS}）')
            until, last = monotonic() + GATE_TAP_SECONDS, None
            while monotonic() < until:
                task.sleep(.1)
                check()
                fresh = sample(False)
                if fresh.page in ('difficulty', 'enter') and _same_view(last, fresh):
                    return fresh
                last = fresh
            return None

        deadline = monotonic() + GATE_ADJUST_SECONDS
        for _ in range(10):     # 等的时候没按着键，F10、遮挡和接管照样马上停
            check()
            task.sleep(.08)
        view = sample(reward)
        if reward:
            if view.page != page and still_here(view):
                task.info_set('历练导航', '走过了一点，往回退到能按 F 的地方')
                native.activity_keys(('s',), 1.2, check, release_when=back)
            return wait({page}, 3, reason=reason)

        # 入口场景：停稳后还认得出沙漏/入口（gate_walk）说明在前方，短步往前走；
        # 只有认不出入口但仍在入口附近大世界（world / NO_NAME / HALF_PROMPT）才短步回退。
        # 总步数、分方向步数、总时限、换向次数均有上限，其他画面不按键。
        if view.page != page and not still_here(view):
            task.info_set('历练导航', f'入口停稳复核，当前页面 {view.page}，未移动')
        forward_steps = back_steps = reversals = 0
        last_key = None

        def standing():
            """提示连着两张都在才算站稳。滑出了提示范围就返回最后一张，接着微调。"""
            last = view
            for _ in range(GATE_PROMPT_LOOKS):
                check()
                task.sleep(.12)
                fresh = sample(False)
                if fresh.page == page and _same_view(last, fresh):
                    return fresh, True
                last = fresh
            return last, False

        for _step in range(1, GATE_ADJUST_STEPS + 1):
            if taps and view.page in ('difficulty', 'enter'):   # 刚才那下 F 打开得慢
                return wait({'difficulty', 'enter'}, 3, reason=reason)
            if view.page == page:
                view, ready = standing()
                if ready:
                    return view
                task.info_set('历练导航', f'开启提示又不见了，当前页面 {view.page}，继续短步微调')
            if not still_here(view):
                break
            if monotonic() >= deadline:
                task.info_set('历练导航', f'入口短步微调达到 {GATE_ADJUST_SECONDS:.0f} 秒上限，停止移动')
                break
            if view.page == 'gate_walk':
                key, duration, dir_name = 'w', GATE_FORWARD_SECONDS, '前进'
                if forward_steps >= GATE_FORWARD_STEPS:
                    task.info_set('历练导航', f'入口短步前进达到 {GATE_FORWARD_STEPS} 步上限，停止移动')
                    break
            else:
                key, duration, dir_name = 's', GATE_BACK_SECONDS, '回退'
                if back_steps >= GATE_BACK_STEPS:
                    task.info_set('历练导航', f'入口短步回退达到 {GATE_BACK_STEPS} 步上限，停止移动')
                    break
            if last_key is not None and key != last_key:
                reversals += 1
                if reversals >= GATE_REVERSAL_CAP:
                    task.info_set('历练导航', f'入口短步微调方向来回反复 {reversals} 次，停止移动')
                    break
            if key == 'w':
                forward_steps += 1
                dir_progress = f'{forward_steps}/{GATE_FORWARD_STEPS}'
            else:
                back_steps += 1
                dir_progress = f'{back_steps}/{GATE_BACK_STEPS}'
            last_key = key
            duration = max(GATE_STEP_MIN, duration * .5**reversals)     # 来回走过头时步子越来越小
            task.info_set('历练导航', f'入口短步{dir_name} {dir_progress}，当前页面 {view.page}')
            aborted, passed = None, False

            def gate_step():
                nonlocal aborted, passed
                fresh = sample(False, walking=True)
                if fresh.page == page or fresh.detail in HALF_PROMPT:
                    passed = fresh.page == page
                    return True
                if not still_here(fresh):
                    aborted = fresh.page
                    return True
                return False

            native.activity_keys((key,), duration, check, release_when=gate_step)
            if aborted is not None:
                task.info_set('历练导航', f'入口短步{dir_name} {dir_progress} 中断，当前页面 {aborted}')
                break
            if passed and (opened := tap()) is not None:
                return opened
            for _ in range(GATE_BACK_SETTLE_TICKS):
                check()
                task.sleep(.08)
            view = sample(False)
            task.info_set('历练导航', f'入口短步{dir_name} {dir_progress} 复核，当前页面 {view.page}')
        try:
            return wait({page}, 3, reason=reason)
        except (RuntimeError, TrainingSkip) as error:
            if str(error).startswith(reason):
                save = getattr(task, 'screenshot', None)
                if callable(save):
                    check()
                    # ok-script 保存时经 screenshot_processor 遮挡一次；优先交最新原始帧。
                    frame = getattr(getattr(task, 'executor', None), '_frame', None)
                    if frame is not None:
                        save(name='历练入口未确认', frame=frame)
                    else:
                        save(name='历练入口未确认')
            raise

    def approach_gate(view, arrivals):
        """与战后宝箱共用持键和松键流程。看到开启提示就松键，入场前再复核。

        arrivals 里有 reward_prompt 时，走到可领取的奖励旁也算到达。"""
        if view.page != 'gate_walk':
            return view
        remaining = 18 * .12  # 沿用原有累计前进上限，丢标后重新确认不重置。

        def slid_to_claim():
            """前进时限用完、刚松键时人还在往前滑，原地再看一会儿有没有露出「领取」。"""
            for _ in range(8 if 'reward_prompt' in arrivals else 0):
                guard()
                task.sleep(.12)
                if sample(False).page == 'reward_prompt':
                    return True
            return False

        def at_leftover():
            nonlocal reward, claim_trip
            claim_trip = trip
            check_budget()
            reward = True   # 之后按战后的画面认，走过头时往回退
            return settled('reward_prompt', check_budget, '走到可领取的奖励旁，没停在能领取的地方')

        reason = '已落地，没看到开启历练，停止移动' if landing else '看到了入口，没看到开启历练，停止移动'
        for _ in range(3):
            started = None
            last = view

            def look(walking=False):
                nonlocal started, last
                if not walking and started is not None:
                    return marker_walk.stop('到达前进时限')
                guard()
                journal.assert_clear()
                last = sample(False, walking=walking)
                if last.page == 'open_prompt':
                    return marker_walk.Intent(marker_walk.ARRIVED, '已看到开启历练提示')
                if last.page in arrivals:
                    return marker_walk.Intent(marker_walk.ARRIVED, '已看到领取提示')
                if last.page != 'gate_walk' or (not walking and not _same_view(view, last)):
                    return marker_walk.stop('松键后原地复核入口')
                if not walking:
                    task.info_set('历练导航', '持续走向历练入口')
                    started = monotonic()
                return marker_walk.Intent(marker_walk.WALK, '走向历练入口', seconds=remaining)

            end = marker_walk.follow(native, look, guard, turn=None, steer=None)
            if last.page == 'reward_prompt' and last.page in arrivals:
                return at_leftover()
            if end.action == marker_walk.ARRIVED or last.detail in HALF_PROMPT:
                task.info_set('历练导航', f'走向入口松键（{last.detail or end.reason}，页面 {last.page}），停稳复核')
                return settled('open_prompt', guard, reason)
            if last.page not in ('gate_walk', 'world', 'unknown'):
                raise RuntimeError('接近目标时页面变化，停止移动')
            if started is not None:
                remaining -= monotonic() - started
            if remaining <= 0:
                if slid_to_claim():
                    return at_leftover()
                task.info_set('历练导航', '走向入口达到前进时限，停稳复核')
                return settled('open_prompt', guard, reason)
            view = wait({'gate_walk', *arrivals}, 3, reason=reason)
            if view.page != 'gate_walk':
                return view
        raise RuntimeError('入口反复丢失，停止移动')

    def approach(view, walk, prompt):
        routes = {walk,prompt}
        if reward:
            routes.update(TURNS)
            routes.add('reward_adjacent')
        if view.page not in routes:
            return view
        moves = turns = recentered = 0
        last_walk = None
        turned_after_walk = False
        # 战后第一次接近前还没有转过：下一帧丢标时，也按指引所在一侧原地重读、继续补找。
        recent_turn = (TURNS.get(view.page, 'right_far'), monotonic()) if reward else None
        last_motion = None
        turn_cap = None
        overshoots = 0
        last_edge, edge_streak = None, 0
        settling = reward  # 当前 view 是战后首读、补找、转向后窗口或重读确认的，确认后尚未发输入

        def reread(seed=None):
            # 转向后的短窗口内没有连续两帧同一指引（短暂丢标、屏边转入画面、方向切换只得一帧），
            # 或确认后的下一帧又变了（seed 为该新帧，计作第一帧）。
            # 只原地取新帧，不发输入；连续两帧同一指引且标记位置相近才交回接近流程。
            # 不开新轮、不沿旧方向转动，用时计入同一场补找累计用时；指引反复变化时重读到该时限为止。
            # 自第一帧丢标起持续 REREAD_SECONDS 以上，才交给同一场有界补找。
            search.rereads += 1
            search.reason = '转向后指引未连续确认，原地重读'
            task.info_set('历练导航', '转向后指引未连续确认，原地重读，不转动')
            start = monotonic()
            until = start + max(0., SECONDS_CAP - search.spent)
            previous = fresh = Scene()
            lost, lost_since = 0, None
            if seed is not None:
                previous = fresh = seed
                if seed.page in search_pages | {'unknown'}:
                    lost, lost_since = 1, start
            try:
                while not search.exhausted() and monotonic() < until:
                    check_budget()
                    journal.assert_clear()
                    fresh = sample(reward)
                    search.saw(fresh.page)
                    if monotonic() >= until:
                        # 取帧在时限前开始、时限后才返回：该帧不再算确认，按同场时限停手（PR #96 审查）。
                        search.reason = '同场补找时限内未连续确认指引'
                        break
                    if fresh.page in routes and _same_view(previous, fresh):
                        search.reason = f'转向后原地重读，连续两帧确认 {fresh.page}'
                        task.info_set('历练导航', '转向后重新看到宝箱')
                        return fresh
                    if fresh.page not in routes | search_pages | {'unknown'}:
                        search.reason = f'重读时离开战后画面：{fresh.page}'
                        task.info_set('历练补找', search.summary(fresh.page))
                        raise RuntimeError(f'转向后重读时离开战后画面：{fresh.page}，未继续移动')
                    if fresh.page in search_pages | {'unknown'}:
                        lost += 1
                        if lost == 1:
                            lost_since = monotonic()
                    else:
                        lost = 0
                    if lost >= 2 and monotonic() - lost_since >= REREAD_SECONDS:
                        search.reason = '转向后持续丢标，交给原地补找'
                        return Scene()
                    if fresh.page in routes:
                        search.reason = (f'{previous.page}→{fresh.page}，相邻两帧方向相反，原地重读'
                                         if conflicting(previous, fresh) else
                                         f'{fresh.page} 未连续确认，原地重读')
                    previous = fresh
                    task.sleep(.08)
            finally:
                search.spent += monotonic() - start
            raise search_limit(fresh)

        for _ in range(42):
            turned_direction = None
            if reward and (view.page in ('reward_world','reward_adjacent')
                           or (view.page == walk and view.reward_marker is not None)):
                view = nearby_reward(view)
                if view.page == prompt:
                    return view
                # 近点交回稳定的方向提示。画内目标沿用过冲记录，换边时按已有规则减半回转；
                # 只剩屏边提示说明已走过或偏离较多，旧转幅不再适用。
                # 记下交回方向：下一帧短暂丢标时走原地补读与有界补找，而不是判为页面变化。
                last_walk, turned_after_walk = None, False
                settling = False
                recent_turn = (TURNS[view.page], monotonic())
                if view.page.endswith('_edge'):
                    last_motion = turn_cap = None
                last_edge, edge_streak = None, 0
                continue
            if view.page == prompt:
                return view
            check = check_budget if reward else guard
            check()
            journal.assert_clear()
            fresh = sample(reward)
            if not _same_view(view, fresh):
                # 接近过程中 F 提示可能恰好出现，取消原移动，先确认新状态。
                if (reward and settling and recent_turn and fresh.page != prompt
                        and fresh.page in routes | search_pages | {'unknown'}):
                    # 转向后刚确认的指引在下一帧又变了（丢标、屏边与画内来回、标记跳位）：回到原地重读。
                    # 已由新帧确认的方向取代转向前的旧方向，持续丢标后的补找也朝确认的一侧。
                    if view.page in TURNS:
                        recent_turn = (TURNS[view.page], recent_turn[1])
                    view = reread(fresh)
                    if view.page in search_pages | {'unknown'}:
                        search.open_round('确认指引后持续丢标')
                        task.info_set('历练导航', f'确认指引后持续丢标，第 {search.rounds} 轮原地补找')
                        view = search_reward(view, routes, recent_turn[0], turn_cap=turn_cap)
                        last_motion = None
                        last_edge, edge_streak = None, 0
                    continue
                if reward and fresh.page in search_pages | {'unknown'} and recent_turn:
                    search.open_round('接近前短暂丢标')
                    task.info_set('历练导航', '接近前短暂丢标，继续原地补找')
                    view = search_reward(fresh, routes, recent_turn[0], turn_cap=turn_cap)
                    last_motion = None
                    last_edge, edge_streak = None, 0
                    continue
                if fresh.page not in routes and fresh.page not in ('unknown','world'):
                    raise RuntimeError('接近目标时页面变化，停止移动')
                view = wait({prompt} if fresh.page == prompt else routes, 3)
                continue
            if reward and search.spent >= SECONDS_CAP:
                # 补找与重读的用时已达同场上限：不再按此前确认的指引前进或转向。
                search.reason = '同场补找时限已到，未继续移动'
                raise search_limit(fresh)
            if view.page == walk and moves < 18:
                native.activity_keys(('w',), .12, check)
                if moves == 0:
                    task.info_set('历练导航', '走向奖励')
                moves += 1
                last_edge, edge_streak = None, 0
                last_walk = monotonic()
                turned_after_walk = False
            elif reward and view.page in TURNS and turns < 12:
                if check_turn(check):
                    continue
                requested = TURNS[view.page]
                side = requested.split('_', 1)[0]
                marker = fresh.reward_marker
                confirmed = (view.reward_marker is not None and marker is not None
                             and max(abs(a-b) for a,b in zip(view.reward_marker,marker)) <= 64)
                if last_motion is not None and last_motion[0] != side:
                    if not confirmed:
                        # 一帧换边或仅屏边提示不能证明真实目标越过中心。
                        if marker is not None:
                            view = fresh
                        task.sleep(.08)
                        continue
                    if overshoots >= 4:
                        raise RuntimeError('已完成 4 次过冲回转，目标仍不稳定，未领奖')
                    overshoots += 1
                    turn_cap = (last_motion[1], last_motion[2]*2)
                    last_motion = None  # 回中或边缘重试不重复累计同一次过冲。
                    task.info_set('历练导航', f'奖励标记确认换边，过冲 {overshoots}/4，按上一转幅度的一半回转')
                divisor = 1
                actual = requested
                if turn_cap is not None:
                    suffix, divisor = turn_cap
                    actual = side + suffix
                search.before_turn(fresh, divisor)
                if search.stills >= STILL_CAP:
                    search.reason = f'{view.page} 持续不变'
                    raise search_limit(fresh)
                outcome = (native.training_turn(actual, check, divisor=divisor)
                           if divisor > 1 else native.training_turn(actual, check))
                if outcome in ('turned', 'recentered', 'edge_retry'):
                    search.after_turn(outcome, aimed=True)
                if outcome == 'turned':
                    turns += 1
                    turned_direction = actual
                    if confirmed:
                        last_motion = (side, actual[len(side):], divisor)
                    elif last_motion is not None and last_motion[0] == side:
                        last_motion = (side, actual[len(side):], divisor)
                    recent_turn = (turned_direction, monotonic())
                    if view.page.endswith('_edge'):
                        edge_streak = edge_streak + 1 if last_edge == view.page else 1
                        last_edge = view.page
                    else:
                        last_edge, edge_streak = None, 0
                    if turn_probe is not None:
                        turn_probe(f'{turns}/12 {actual} turned · 步幅 1/{divisor}')
                elif outcome == 'recentered':
                    recentered += 1
                    if turn_probe is not None:
                        turn_probe(f'回中 {recentered} 次 · 转向 {turns}/12 {actual} recentered · 步幅 1/{divisor}')
                if outcome == 'turned':
                    if turned_after_walk:
                        last_walk = None
                    turned_after_walk = True
                else:
                    last_walk = None
                if outcome == 'edge_retry':
                    task.info_set('历练导航', f'鼠标已到边缘，重新识别奖励方向 {turns}/12')
                elif outcome == 'recentered':
                    task.info_set('历练导航', f'鼠标回中 {recentered} 次，独立计数；已转向 {turns}/12')
                else:
                    direction = '右' if 'right' in TURNS[view.page] else '左'
                    mode = ('屏边大转向' if view.page.endswith('_edge') else
                            '远端大转向' if view.page.endswith('_far') else '对准微调')
                    task.info_set('历练导航', f'奖励在{direction}侧，{mode} {turns}/12')
            else:
                break
            task.sleep(.06)
            can_step = (reward and last_walk is not None and monotonic()-last_walk <= 2)
            direction = turned_direction
            if direction is None and recent_turn and monotonic() - recent_turn[1] <= 2:
                direction = recent_turn[0]
            # Keep the short final approach from a just-confirmed centered box.
            # An off-center target lost after a turn uses in-place reacquisition.
            can_search = reward and direction is not None and (turned_direction is not None or not can_step)
            view = wait(routes, .64 if can_search else 3, allow_final_step=can_step,
                        search_fallback=can_search, allow_unread_search=can_search,
                        reason='未确认目标指引或交互提示，停止移动')
            if can_search and view.page in search_pages | {'unknown'}:
                view = reread()
            settling = can_search
            same_edge_stalled = edge_streak >= 4 and view.page == last_edge
            if can_search and (view.page in search_pages | {'unknown'} or same_edge_stalled):
                last_walk = None
                reason = '同侧屏边提示持续，未找到画内奖励' if same_edge_stalled else '转向后丢失奖励指引'
                search.open_round(reason)
                task.info_set('历练导航', f"{reason}，第 {search.rounds} 轮原地补找")
                view = search_reward(view, routes, direction, turn_cap=turn_cap)
                last_motion = None
                last_edge, edge_streak = None, 0
        raise RuntimeError('接近目标未完成，未继续移动')

    journal.assert_clear()
    starts = {'prep','scroll','list','travel','gate_walk','open_prompt','difficulty','enter','battle'}
    if expected_energy is not None:
        starts.add('world')
    view = wait({'battle'} if from_restart else starts, 6)
    until = monotonic()+ENTRANCE_WAIT
    while view.page == 'world' and monotonic() < until:  # 只有续战接受大世界：退出后先看到它，入口提示随后才出现
        view = wait(starts, 6)
    if direct_only and expected_energy is None and view.page not in ('prep', 'scroll', 'list'):
        raise NotFromList('一键日常需从历练列表核对直达传送，未接管现场')
    baseline = expected_energy if from_restart else view.energy
    start_page = view.page  # 直接从入场页起步时，入场读数与基线是同一帧
    if from_restart:
        # 防御：run_rounds 在预留大于 0 时不原地续战，此处不可达；保留给直接调用 execute 的代码（如 #63）。
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '未领奖', '预计余额（未核实）'))
        if reason := unpaid(baseline, '已续战，未领奖'):
            return skip(reason)
        receipt.energy_before = baseline
    if expected_energy is not None and not from_restart and view.page not in ('gate_walk', 'open_prompt', 'difficulty', 'enter'):
        # reentered：本场已经由 run_rounds 用 prepare 正常导航重新入场，起点可能是历练列表/分类/滚动页；
        # 既有的 prep/list→travel→entry 分支会继续核对目标、余额与授权。未经导航的入口接续仍按旧白名单拒绝。
        if not (reentered and view.page in ('prep', 'scroll', 'list')):
            return skip('连续挑战未回到本副本入口，不重新传送或接管战斗')
    if view.page in ('prep', 'scroll', 'list'):
        check_shared(view.energy)

    def travel_to_target(*, returning=False):
        """进场和战后共用同一副本的分类、翻页、卡片和快速移动。落地后由调用处决定下一步。"""
        nonlocal view, baseline
        # 回传沿用同一场的入场基线，路线上的每一页都用刚刚核实的读数。
        route_energy = view.energy if returning else baseline
        if returning:
            check_shared(route_energy)

        def blocked(action):
            if reason := unpaid(route_energy, action):
                return skip(reason)
            if below_reserve(route_energy):
                return skip(reserve_reason(route_energy, action), LimitReached)

        def reread():
            nonlocal route_energy, baseline
            now = view.energy
            if now is None or (now < route_energy if all_energy else not regenerated(route_energy, now)):
                return False
            if returning and not all_energy and not regenerated(baseline, now):
                return False  # 固定倍率也不能借连续多次自然恢复放宽原场基线。
            route_energy = now
            if not returning:
                baseline = now
            return True

        if view.page == 'prep':
            if reason := blocked('未切换历练分类'):
                return reason
            send(view, True)
            view = wait({'list','scroll'})
            if not reread():
                return skip('切换历练分类时精力读数变化，未前往')
        if view.page == 'scroll':
            if reason := blocked('未翻动列表'):
                return reason
            send(view, True)
            view = wait({'list'}, 4, reason='下翻一次后未确认副本按钮')
            if not reread():
                return skip('翻页时精力读数变化，未前往')
        if view.page == 'list':
            if reason := blocked('未从历练列表出发'):
                return reason
            send(view, True)
            picked[0] = not returning  # 战后无法直达也不能当成未入场的副本跳过
            if direct_only or returning:
                view = wait({'travel'}, reason='未确认所选历练支持直接快速移动，未执行跑图或追踪')
            else:
                view = wait({'travel','open_prompt','difficulty','enter'})
            picked[0] = False
        if view.page == 'travel':
            if not can_pay():
                return '未授权精力，未确认快速移动'
            send(view, True)

    trip = recoveries()
    if reason := travel_to_target():
        return reason
    travelled = view.page == 'travel'
    # 刚从列表核对过副本并传送过来，才接受旁边的「领取」，常见于重启前没领。连续挑战的下一场不接受。
    checked = travelled and start_page in ('prep', 'scroll', 'list') and expected_energy is None
    arrivals = {'open_prompt', 'reward_prompt'} if checked else {'open_prompt'}
    if travelled:
        # travel_to_target 已核实并发送本次直达；仅进场时采用行装落地引导。
        landing = training_targets.category(target) == '行装整顿'
        task.info_set('历练导航', f'等待传送，查找「{target}」入口')
        view = wait({'gate_walk','difficulty','enter','battle',*arrivals}, 32,
                    reason=f'传送后未找到「{target}」的入口或开启提示')
        if view.page == 'battle':
            raise RuntimeError('传送后已在战斗中，未确认副本，未接管')
    view = approach_gate(view, arrivals)
    landing = False
    leftover = view.page == 'reward_prompt'
    if leftover:
        if not checked or trip != recoveries():
            return skip(CUT_OFF)
        claim_trip = trip
        if reason := unpaid(baseline, '旁边有可领取的奖励，未领取'):
            return skip(reason)
        if below_reserve(baseline):
            return skip(reserve_reason(baseline, '旁边有可领取的奖励，未领取'), LimitReached)
        check_shared(baseline)
        task.info_set('历练导航', '目标旁有可领取的奖励，直接领取，不开新的一场')
        receipt.energy_before = baseline
        if on_entry is not None:
            on_entry(baseline, True)
        receipt.entered = True
    if view.page == 'open_prompt':
        before = recoveries()
        send(view)
        view = wait({'difficulty','enter'}, 5, retry_prompt=travelled and before == recoveries(),
                    reason='未确认最高已解锁难度或标价')
        if view.page == 'open_prompt':
            task.info_set('历练导航', '开启提示仍在，补按一次 F')
            send(view, True)
            view = wait({'difficulty','enter'}, 5, reason='未确认最高已解锁难度或标价')
    if expected_energy is not None and view.page in ('difficulty', 'enter'):
        if auto_rate or charge_limit is not None:
            # 自动倍率/固定倍率的次数消耗都按领奖页实读余额记基线；局间自然恢复只允许少量增加（保守上界
            # ENERGY_REGEN_MAX），少读则说明上场扣减不符。固定倍率下本场仍按 charge_limit 扣费，
            # 回复量不会放宽可支付判断（run_rounds 仍按未回血的预计值停止）。
            if view.energy is None or view.energy < expected_energy:
                return skip(f'精力读数低于上场扣减后的预计余额（应至少剩 {expected_energy}），不继续挑战')
            if view.energy > expected_energy + ENERGY_REGEN_MAX:
                return skip(f'上场扣减不符：预计至少剩 {expected_energy}，实读 {view.energy}，不继续挑战')
        elif view.energy != expected_energy:
            return skip(f'精力读数和上场扣减不符（应剩 {expected_energy}），不继续挑战')
    if view.page == 'difficulty':
        if reason := unpaid(view.energy, '未切换难度', baseline):
            return skip(reason)
        if below_reserve(view.energy):  # 读数冲突已在上面按原因停止
            return skip(reserve_reason(view.energy, '未切换难度'), LimitReached)
        check_shared(view.energy)
        wanted, baseline = view.level, view.energy
        send(view, True)
        view = wait({'enter'}, 5, reason='最高档选择后未确认难度')
        if view.level != wanted:
            return skip('选中难度与最高已解锁档不符')
    if view.page == 'enter':
        if reason := unpaid(view.energy, '未进入', baseline):
            return skip(reason)
        # 与先前读数（列表、难度页或上场扣减后的预计值）一致，或只比列表、难度页多出自然恢复，才称核实；直接从入场页起步只是单次读数。
        confirmed = baseline is not None and (start_page != 'enter' or expected_energy is not None)
        if below_reserve(view.energy):
            return skip(reserve_reason(view.energy, '未进入', '入场前核实余额' if confirmed else '入场页读到余额'), LimitReached)
        check_shared(view.energy)
        baseline = view.energy
        task.info_set('最高已解锁难度', f'第 {view.level} 阶')
        receipt.energy_before = baseline
        if on_entry is not None:
            on_entry(baseline, confirmed)
        receipt.entered = True
        send(view, True)
        view = wait({'battle'}, 32, reason='点击「进入历练」后未确认限时战斗，未重复点击')
    if not leftover:
        if view.page != 'battle':
            raise RuntimeError('未确认限时战斗')
        receipt.entered = True
        task.info_set('历练', combat.run_combat(task, native, lease, journal, wait_reason=wait_for_clock,
                                              resume_wait=12, watch=training_combat_nav.recorder(task)))
    if not can_pay() or baseline is None:
        return '无入场前精力基线或未授权，战斗已停止，未领取或放弃奖励'
    reward = True
    reward_routes = {'reward_walk','reward_adjacent','reward_prompt',*TURNS}
    search_missed = False
    short_sprints = 0
    approach_started = None

    def star_reward(initial):
        """一键日常战后：认领奖点、只用既有 training_turn 对中、一次长按冲刺。

        冲刺途中跟丢星芒而提前松键，松键后一直能走动、星芒又看得见时，再对中冲刺，次数和总时长有限。

        只允许用实际认出的蓝白领奖点对中。宝箱图标只用于白光未入画时的单向引路，
        绝不能替代领奖点作为对中坐标，也不能触发冲刺或按 F。
        不发送右键拖动，不改独立历练入口。所有实际领奖仍由外层原有精力
        读数、ActionPlan、回执与结果核验完成。
        """
        nonlocal search_missed, short_sprints, approach_started
        from time import monotonic as clock
        approach_started = clock() if approach_started is None else approach_started
        center_tol = 24        # 1920宽客户区中线±24px（约1.25%）；不在容差内绝不接近或连点F
        turn_cap = 20          # 每次转向后都重新观察领奖点；不对同一帧重复发键
        walk_seconds = 6.0     # 驱动单次物理长按上限；中途弹窗压暗只提前松开，不拆段
        f_period = .10         # 最小点按间隔；每次按键前后都核对新画面
        walk_tol = center_tol * 2  # 冲刺时星芒可轻微晃动；明显偏离说明已不再对准
        current = initial
        saw_star = initial.reward_star is not None
        turns = 0
        attempts = 0
        guide_turns = 0
        guide_attempts = 0
        guide_sweeps = 0
        # 搜索与对中共用同一个总截止时间，不因找到/丢失星芒重新续期。
        guide_deadline = clock() + STAR_SECONDS
        if short_sprints:
            guide_deadline = min(guide_deadline, approach_started + APPROACH_SECONDS)
        guide_direction = None
        crossings = 0
        unclear = 0
        sidestepped = False
        advance_tol = center_tol
        field_pages = {'reward_world', 'reward_walk', 'reward_adjacent'}
        interaction = {'reward_prompt', 'single', 'double', 'result'}

        def readable(view):
            return view.page in interaction or (view.page in reward_routes | search_pages and view.reward_star_checked)

        def unclear_view(view):
            """画面没认出或未跑星芒检测，值得停稳再看；battle 等已认出的其他场景不算认不清。"""
            return view.page == 'unknown' or (view.page in reward_routes | search_pages and not view.reward_star_checked)

        def look_again(view=None, *, aiming=False, stop_message='星芒搜索时画面不明，未回传或领取'):
            """画面认不出时原地看清再继续，一直看不清或到达总时限就停下。

            battle 等别的场景可能只是误认一帧，连续两次都是才停。"""
            nonlocal unclear
            elsewhere = int(view is not None and not unclear_view(view))
            unclear += 1
            epoch, clear = recoveries(), 0
            timeout = (f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向' if aiming
                       else f'已连续寻找 {STAR_SECONDS:.0f} 秒仍未观察到蓝白星芒；未前进、未按 F')
            if clock() >= guide_deadline:
                raise RuntimeError(timeout)
            task.sleep(.50)     # 停转后镜头还会滑一小段，等停稳再看位置
            for _ in range(UNCLEAR_LOOKS if unclear <= UNCLEAR_STOPS else 0):
                if clock() >= guide_deadline:
                    raise RuntimeError(timeout)
                task.sleep(.15)
                check_budget()
                if clock() >= guide_deadline:
                    raise RuntimeError(timeout)
                seen = sample(True)
                if epoch != recoveries():
                    raise missed(stop_message)
                elsewhere = 0 if readable(seen) or unclear_view(seen) else elsewhere + 1
                if elsewhere == 2:
                    raise missed(stop_message)
                clear = clear + 1 if readable(seen) else 0
                if clear == 2:
                    task.info_set('历练星芒', f'转动时画面没认出，停转后已看清，继续寻找（第 {unclear} 次）')
                    return seen
            if clock() >= guide_deadline:
                raise RuntimeError(timeout)
            raise missed(stop_message)

        def clear_view(view, *, allow_sidestep=True):
            """两次近中线过冲后先停稳连续三帧确认：±48px 内直接前进，否则最多左移一次。"""
            nonlocal sidestepped
            epoch = recoveries()
            original = view.reward_star
            near_center = abs(original[0] - 960) <= walk_tol
            star = original
            for _ in range(2):
                task.sleep(.12)
                check_budget()
                view = sample(True)
                if epoch != recoveries():
                    raise missed('对中复核期间发生重连，未向领奖点前进')
                if view.page in interaction:
                    return view, False
                if not readable(view):
                    return look_again(view, aiming=True, stop_message='对中复核未确认领奖场景，未前进或按 F'), False
                star = view.reward_star
                if (view.page not in field_pages or not star
                        or view.reward_edge is not None or view.reward_recovered
                        or max(abs(a-b) for a, b in zip(original, star)) > center_tol):
                    task.info_set('历练星芒', '停稳复核时领奖点还在晃动，继续对准')
                    return view, False
                near_center &= abs(star[0] - 960) <= walk_tol
            if clock() >= guide_deadline:
                raise RuntimeError(f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向')
            if near_center:
                if abs(star[0] - 960) > center_tol:
                    task.info_set(
                        '历练星芒',
                        f'连续越过中线 {crossings} 次，停稳连续 3 帧确认 x={star[0]:.0f}（±{walk_tol}px 内），直接前进，不再左移')
                return view, True
            if not allow_sidestep:
                return view, False
            journal.assert_clear()
            check_budget()
            task.info_set('历练星芒', f'连续越过中线 {crossings} 次，停稳 x={star[0]:.0f}，自动左移 A 0.12 秒')
            native.activity_keys(('a',), .12, check_budget)
            sidestepped = True
            task.sleep(.25)
            fresh = None
            rereads_done = 0
            timed_out = False
            for reread_index in range(SIDESTEP_REREADS + 1):
                if reread_index:
                    if clock() >= guide_deadline:
                        timed_out = True
                        break
                    task.sleep(.12)
                    rereads_done = reread_index
                check_budget()
                fresh = sample(True)
                if epoch != recoveries():
                    raise missed('对中复核期间发生重连，未向领奖点前进')
                if fresh.page in interaction:
                    task.info_set('历练星芒', f'左移后复核 {fresh.page}，星芒可见 {fresh.reward_star is not None}')
                    return fresh, False
                if not readable(fresh):
                    return look_again(fresh, aiming=True, stop_message='对中复核未确认领奖场景，未前进或按 F'), False
                visible = (fresh.reward_star is not None and fresh.reward_edge is None
                           and not fresh.reward_recovered)
                if reread_index == 0:
                    task.info_set('历练星芒', f'左移后复核 {fresh.page}，星芒可见 {visible}')
                else:
                    task.info_set('历练星芒', f'左移后复读 {reread_index}/{SIDESTEP_REREADS} {fresh.page}，星芒可见 {visible}')
                if visible:
                    return fresh, False
            tail = '已达总时限，停止寻找' if timed_out else '回到现有搜索'
            task.info_set('历练星芒', f'左移后复读 {rereads_done} 次仍未见星芒（页面 {fresh.page}），{tail}')
            return replace(fresh, reward_star=None), False

        while True:
            guard()
            check_budget()
            if current.page in ('reward_prompt', 'single', 'double', 'result'):
                return current
            point = current.reward_star
            saw_star |= point is not None
            # 只有纯搜索阶段完整扫过一段仍无目标，才允许交还原有回传流程。
            # 一旦进入对中、侧移或冲刺，丢标也不能当作首次搜索失败。
            if (prepare and not saw_star and (guide_sweeps or guide_turns >= 72)):
                task.sleep(.35)
                check_budget()
                current = sample(True)
                if current.page in interaction:
                    return current
                task.sleep(.12)
                check_budget()
                fresh = sample(True)
                if fresh.page in interaction:
                    return fresh
                if (current.page not in reward_routes | search_pages
                        or not current.reward_star_checked or not fresh.reward_star_checked
                        or not _same_view(current, fresh)):
                    raise missed('搜索后画面未稳定，未回传或领取')
                if current.reward_star or fresh.reward_star:
                    saw_star = True
                    current = fresh
                    continue
                search_missed = True
                task.info_set('历练选路', '主动搜索并停稳复核后仍未见星芒，检查备用路线')
                return fresh
            source = '领奖点'
            if point is None:
                crossings = 0
                # 屏边宝箱图标只用于引路：告诉镜头往哪边转。绝不把屏边图标
                # 坐标当作画内落点、对中点或前进目标，也不把图标当可领取证据。
                page = current.page
                icon_x = current.reward_edge[0] if current.reward_edge is not None else None
                # 方向只在第一次取得，此后一路同向找完这一圈。旧识别会在转动时把
                # 同一图标报成 left/right/adjacent 交替，逐帧听它会原地来回摆头。
                if guide_direction is None:
                    if page.startswith('reward_right') or (icon_x is not None and icon_x >= 960):
                        guide_direction = 'right_far'
                    else:
                        guide_direction = 'left_far'
                guide = guide_direction
                if _can_aim_sweep(native):
                    # 平滑引路：鼠标线程持续同向转动，识别并行进行。初始方向只取
                    # 一次，之后即使途中丢帧也不再按左右页逐帧反向摆头。
                    if clock() >= guide_deadline:
                        raise RuntimeError(f'已连续寻找 {STAR_SECONDS:.0f} 秒仍未观察到蓝白星芒；未前进、未按 F')
                    sweep = 'right' if guide == 'right_far' else 'left'
                    state = {'last': current, 'seen': None}

                    def observe_guide():
                        if clock() >= guide_deadline:
                            raise RuntimeError(f'已连续寻找 {STAR_SECONDS:.0f} 秒仍未观察到蓝白星芒；未前进、未按 F')
                        seen = sample(True)
                        state['last'] = seen
                        if prepare and not readable(seen):
                            return seen     # 先停转，再原地复看
                        if (seen.page in ('reward_prompt', 'single', 'double', 'result')
                                or seen.reward_star is not None):
                            state['seen'] = seen
                            return seen
                        return None

                    task.info_set('历练星芒 引路',
                                  f'屏内未见领奖点；平滑单向 {sweep} 寻找（当前方向页 {page} 仅参考，不逐帧反向）')
                    found = native.training_aim_sweep(sweep, check_budget, observe_guide, max_seconds=15.0)
                    current = found if found is not None else state['last']
                    if prepare and not readable(current):
                        current = look_again(current)
                        continue    # 这一段没扫完，不算找过
                    guide_sweeps += 1
                    star = current.reward_star
                    saw_star |= star is not None
                    task.info_set('历练星芒 引路',
                                  f'平滑单向 {sweep} 第 {guide_sweeps} 段结束：'
                                  + (f'领奖点 x={star[0]:.0f}' if star is not None
                                     else f'页面 {current.page}，未观察到蓝白星芒'))
                    # 引路也是连续转动，停下时镜头仍可能滑行/采集稍滞后；等停稳后重新取位置，
                    # 不能拿运动中的旧坐标直接当作已对中。
                    if current.reward_star is not None and current.page not in ('reward_prompt', 'single', 'double', 'result'):
                        task.sleep(.50)
                        settled = sample(True)
                        for _retry in range(2):
                            if settled.page in ('reward_prompt', 'single', 'double', 'result') or settled.reward_star is not None:
                                break
                            task.sleep(.30)
                            settled = sample(True)
                        steady = settled.reward_star
                        task.info_set('历练星芒 引路停稳复核',
                                      f'停止时 x={star[0]:.0f}，停稳后 ' + (f'x={steady[0]:.0f}' if steady is not None else f'页面 {settled.page}，未见到领奖点'))
                        current = settled if readable(settled) else look_again(settled)
                    continue
                if clock() >= guide_deadline:
                    raise RuntimeError(f'已连续寻找 {STAR_SECONDS:.0f} 秒仍未观察到蓝白星芒；未前进、未按 F')
                if guide_turns >= 72:
                    raise RuntimeError('已单向寻找一圈（72 次实际转向），仍未观察到蓝白星芒；未前进、未按 F')
                if guide_attempts >= 84:
                    raise RuntimeError(f'领奖点引路尝试 {guide_attempts} 次仅转 {guide_turns} 次，未观察到蓝白星芒，停止输入')
                outcome = native.training_turn(guide, check_budget)
                guide_attempts += 1
                if outcome == 'turned':
                    guide_turns += 1
                elif outcome not in ('recentered', 'edge_retry'):
                    raise RuntimeError(f'领奖点引路转向未执行（{outcome}），停止输入')
                task.info_set('历练星芒 引路', f'屏内未见领奖点；锁定单向 {guide}（当前宝箱方向页 {page} 仅参考）无右键 尝试{guide_attempts} → {outcome}；已转{guide_turns}/72')
                task.sleep(.08)
                current = sample(True)
                continue
            dx = point[0] - 960
            if abs(dx) <= center_tol:
                if clock() >= guide_deadline:
                    raise RuntimeError(f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向')
                epoch = recoveries()
                steady = True
                # 两个位置可能成对交替。和宝箱标记一样，连续四帧稳定才起步。
                # 与首帧比较，避免每次小幅漂移累计成明显跳位。
                for _ in range(3):
                    task.sleep(.12)
                    check_budget()
                    verified = sample(True)
                    if epoch != recoveries():
                        raise RuntimeError('对中复核期间发生重连，未向领奖点前进')
                    if verified.page in ('reward_prompt', 'single', 'double', 'result'):
                        return verified
                    if not readable(verified):
                        verified = look_again(verified, aiming=True, stop_message='对中复核未确认领奖场景，未前进或按 F')
                        steady = False
                        break
                    fresh = verified.reward_star
                    if (verified.page not in field_pages or fresh is None or abs(fresh[0] - 960) > center_tol
                            or max(abs(a-b) for a, b in zip(point, fresh)) > center_tol):
                        steady = False
                        break
                if not steady:
                    # 单帧晃动、短暂丢失或复看恢复不停整轮：拿新画面回到对准流程重新复核，仍受同一总时限约束。
                    task.info_set('历练星芒', '对中复核时领奖点还在晃动，继续对准')
                    current = verified
                    crossings = 0
                    continue
                if clock() >= guide_deadline:
                    raise RuntimeError(f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向')
                point = fresh
                advance_tol = center_tol
                break
            if clock() >= guide_deadline:
                raise RuntimeError(f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向')
            if attempts >= turn_cap + 3:
                raise RuntimeError(f'领奖点对中尝试 {attempts} 次后仍无法前进（已转 {turns} 次），停止输入')
            if turns >= turn_cap:
                raise RuntimeError(f'领奖点对中 {turns} 次后仍在 x={point[0]:.0f}（dx={dx:+.0f}），停止转向')
            if _can_aim_sweep(native):
                # 一次平滑连续无右键转向：独立鼠标线程按真实时间均匀移动，
                # 识别并行观察星芒，到中线或越过中线立即停。途中丢帧（背景
                # 变亮/遮挡使白光暂不可见）不能当成已经对中，保持同向继续观察。
                sign = 1 if dx > 0 else -1
                task.info_set('历练星芒', f'{source} x={point[0]:.0f}, dx={dx:+.0f}；开始一次连续无右键转向（到中线±{center_tol}px即停）')
                state = {'last': current}

                def observe_sweep():
                    if clock() >= guide_deadline:
                        raise RuntimeError(f'领奖点搜索与对中超过 {STAR_SECONDS:.0f} 秒仍未对准，停止转向')
                    seen = sample(True)
                    state['last'] = seen
                    if seen.page in interaction or not readable(seen):
                        return seen     # 认不出时先停转，再原地复看
                    star = seen.reward_star
                    if star is None:
                        return None
                    after = star[0] - 960
                    # 到达容差或预计滑行后会越过中线即停止，不再冲过头后反复微调。
                    stop_tol = AIM_STOP_TOL if abs(dx) <= AIM_FINE_DISTANCE else center_tol
                    sweep_speed = (AIM_COARSE_SPEED if abs(dx) > AIM_FINE_DISTANCE
                                   else AIM_MID_SPEED if abs(dx) > AIM_MID_DISTANCE
                                   else AIM_FINE_SPEED)
                    if _aim_stop_reached(after, sign, sweep_speed, stop_tol):
                        return seen
                    return None

                sweep = 'right' if dx > 0 else 'left'
                distance = abs(dx)
                if distance > AIM_FINE_DISTANCE:
                    sweep_speed = AIM_COARSE_SPEED
                elif distance > AIM_MID_DISTANCE:
                    sweep_speed = AIM_MID_SPEED
                else:
                    sweep_speed = AIM_FINE_SPEED
                task.info_set('历练星芒 对中速度',
                              f'距中线 {distance:.0f}px，用 {sweep_speed:.0f}/秒平滑靠近；停稳复核后再决定是否前进')
                result = native.training_aim_sweep(
                    sweep, check_budget, observe_sweep,
                    max_seconds=AIM_FINE_SECONDS, speed=sweep_speed)
                before = current
                current = result if result is not None else state['last']
                turns += 1
                attempts += 1
                if not readable(current):
                    current = look_again(current, aiming=True)
                    crossings = 0
                    guide_direction = 'right_far' if sign > 0 else 'left_far'
                    continue
                finished = current.reward_star
                task.info_set('历练星芒 连续转向', f'{source} 结束于 ' + (f'x={finished[0]:.0f}' if finished is not None else f'页面 {current.page}') + f'；第 {turns} 次连续转向')
                if current.page not in ('reward_prompt', 'single', 'double', 'result'):
                    # 连续转向时画面采集可能略滞后，且停下鼠标后镜头还会滑行一小段。
                    # 等镜头真正停稳，再用新的静止画面复核；只有这一刻仍在容差内才允许前进。
                    task.sleep(.55)
                    settled = sample(True)
                    for _retry in range(2):
                        if settled.page in ('reward_prompt', 'single', 'double', 'result') or settled.reward_star is not None:
                            break
                        task.sleep(.30)
                        settled = sample(True)
                    steady = settled.reward_star
                    task.info_set(
                        '历练星芒 停稳复核',
                        ('停止时 x=%.0f，停稳后 x=%.0f（须在 960±%spx 内才前进）'
                         % (finished[0], steady[0], center_tol))
                        if finished is not None and steady is not None
                        else ('停止时未见领奖点，停稳后仍未见到，继续寻找'
                              if steady is None else f'停止时未确认领奖点，停稳后领奖点 x={steady[0]:.0f}'))
                    # 仅用静止帧计数，单次越线、远距离大转向或仅见屏边指引均不横移。
                    crossed = (steady is not None and finished is not None
                               and before.page in field_pages and settled.page in field_pages
                               and before.reward_star_checked and settled.reward_star_checked
                               and settled.reward_edge is None and not settled.reward_recovered
                               and abs(dx) <= AIM_FINE_DISTANCE and dx * (steady[0] - 960) < 0
                               and center_tol < abs(steady[0] - 960) <= AIM_FINE_DISTANCE
                               and abs(steady[1] - point[1]) <= center_tol)
                    crossings = crossings + 1 if crossed else 0
                    current = settled if readable(settled) else look_again(settled, aiming=True)
                    if crossings >= 2 and (not sidestepped or abs(steady[0] - 960) <= walk_tol):
                        allow_sidestep = not sidestepped
                        current, ready_to_sprint = clear_view(current, allow_sidestep=allow_sidestep)
                        if ready_to_sprint:
                            point = current.reward_star
                            advance_tol = center_tol if abs(point[0] - 960) <= center_tol else walk_tol
                            break
                        crossings = 0
                if current.reward_star is None and current.page not in interaction:
                    # 转向或左移后星芒暂时不可见：共用同一总截止时间，不续期；
                    # 有方向页或屏边提示时按新线索找，否则沿刚才实际移动的方向找回。
                    if current.page.startswith('reward_right') or (
                            current.reward_edge is not None and current.reward_edge[0] >= 960):
                        guide_direction = 'right_far'
                    elif current.page.startswith('reward_left') or (
                            current.reward_edge is not None and current.reward_edge[0] < 960):
                        guide_direction = 'left_far'
                    else:
                        guide_direction = 'right_far' if sign > 0 else 'left_far'
                continue
            small_turn = 'right_small' if dx > 0 else 'left_small'
            outcome = native.training_turn(small_turn, check_budget)
            attempts += 1
            if outcome == 'turned':
                turns += 1
            elif outcome not in ('recentered', 'edge_retry'):
                raise RuntimeError(f'领奖点对中转向未执行（{outcome}），停止输入')
            # recentered 只把光标挪到可行起点，并没有转视角；下一帧重新认星再转。
            # edge_retry 同理未发送位移。二者都不能算转向，更不能据此说完成或继续前进。
            task.info_set('历练星芒', f'{source} x={point[0]:.0f}, dx={dx:+.0f}；无右键 {small_turn} 尝试{attempts} → {outcome}；已转{turns}/{turn_cap}')
            task.sleep(.12)
            current = sample(True)
        task.info_set('历练星芒', f'已对中：{source} x={point[0]:.0f}（容差±{advance_tol}px），转向{turns}次；一次长按 W+Shift 并全程连点 F')
        taps = [0]
        next_f = [0.0]
        stopped = [None]
        lost = [False]          # 因为没看到星芒或偏离才松键，不是因为看到了领奖提示或窗口

        def should_release(*, recheck=True):
            # 守卫或取帧异常沿调用栈上交，交由驱动的 finally 松键，不能吞掉停止信号。
            if walk_probe is not None:
                ui, star = walk_probe()
            else:
                seen = sample(True)
                ui, star = seen.page, seen.reward_star
            if ui == 'reward_prompt':
                stopped[0] = '新帧确认领奖提示已出现'
                return True
            if ui in ('single', 'double', 'reward_panel', 'result'):
                stopped[0] = '新帧确认单倍/双倍面板已出现'
                return True
            if star is None:
                stopped[0], lost[0] = '新帧未见领奖星芒', True
                return True
            if abs(star[0] - 960) > walk_tol:
                # 近距离星芒可能短暂跳动。小幅越界时立即复读一次，中间不按 F。
                if recheck and abs(star[0] - 960) <= 2 * walk_tol:
                    check_budget()
                    return should_release(recheck=False)
                stopped[0], lost[0] = f'星芒已偏离中线（x={star[0]:.0f}，允许 ±{walk_tol:.0f}px）', True
                return True
            return False

        def tap_f_while_walking():
            if clock() < next_f[0] or monotonic() >= walk_deadline:
                return False
            check_budget()
            if should_release():
                return True
            # 取帧探针本身也会耗时；在发送 F 之前再核对一次 6 秒长按上限。
            # 到限就让驱动松键，不能把最后一次点按拖到限外。
            if monotonic() >= walk_deadline:
                return False
            native.activity_tap_during_hold('f', check_budget)
            taps[0] += 1
            next_f[0] = clock() + f_period
            if monotonic() >= walk_deadline:
                return False
            return should_release()

        if short_sprints:
            check_budget()
            walk_seconds = min(walk_seconds, guide_deadline - clock())
            if walk_seconds < 1.:
                raise missed(f'重新接近奖励超过 {APPROACH_SECONDS:.0f} 秒，停止移动，未领取')
        epoch = recoveries()    # 按键之前取：F 发出后到松键前断过线，也说不准它有没有生效
        walk_started = clock()
        walk_deadline = monotonic() + walk_seconds
        native.activity_keys(('w', 'shift'), walk_seconds, check_budget,
                             release_when=tap_f_while_walking)
        walked = max(0.0, min(walk_seconds, clock() - walk_started))
        released = f'提前松开：{stopped[0]}' if stopped[0] else '到 6 秒上限松开'
        task.info_set('历练星芒', f'冲刺一段已释放：{walked:.2f} 秒，连点 F {taps[0]} 次，{released}')
        until = clock() + 8.0
        last = None
        walking = 0
        # 放开按键后只观察，既限制墙钟时间也限制采样次数。
        for index in range(PANEL_FRAMES):
            if clock() >= until:
                break
            guard()
            check_budget()
            seen = sample(True)
            last = seen.page
            task.info_set('历练星芒', f'松键后第 {index+1} 帧 {last}，F {taps[0]} 次')
            if seen.page in ('single', 'double', 'result'):
                return seen
            if seen.page == 'reward_prompt':
                return seen
            if seen.page not in field_pages or not seen.reward_star_checked or epoch != recoveries():
                lost[0] = False     # 中间有过认不出的画面，说不准 F 有没有生效，只继续看
            walking += 1
            if (lost[0] and walking >= STILL_WALKING and seen.reward_star and short_sprints < SPRINTS-1
                    and seen.reward_distance is not None and seen.reward_distance >= OUT_OF_REACH
                    and clock()-approach_started < APPROACH_SECONDS):
                short_sprints += 1
                task.info_set('历练星芒', f'提前松键后仍可走动，重新对准再接近（第 {short_sprints+1} 次）')
                return star_reward(seen)
            if index < PANEL_FRAMES-1:
                task.sleep(.15)
        if last in ('reward_walk', 'reward_adjacent'):
            raise missed(f'一次 {walked:.1f} 秒长按后仍在战后移动页，F 连点 {taps[0]} 次；未确认领奖页，未重复按 F 或领取')
        reason = f'；提前松手原因：{stopped[0]}' if stopped[0] else ''
        raise missed(f'领奖点对中并冲刺 {walked:.1f} 秒后未确认领奖页；连点 F {taps[0]} 次，最后页面 {last}，未提交领取{reason}')

    if leftover:    # 提示不见了就停，不到处找，也不再传送
        view = wait({'reward_prompt'}, 3, reason='走到可领取的奖励旁，没停在能领取的地方')
    else:
        view = wait(reward_routes | search_pages, 14, choose_route=bool(prepare and auto_rate),
                    reason='未确认战后大世界或奖励指引，未转动或领奖')
        receipt.fought = True
    # 只在第一次战后观察时选路。开始对中后，交互或画面不明时停手。
    use_star = auto_rate and view.reward_star_checked and view.page != 'reward_prompt'
    if use_star:
        task.info_set('历练导航', '战后原地对准星芒')
        # 取帧可能触发重连。先让驱动松键或结束转向线程，再等待网络。
        # 中断时无法知道最后一次 F 是否已生效，不从旧坐标继续移动或补按。
        approached = None
        watch = getattr(native, 'watch_player', None)
        # 仅前台驱动监听本机真实按键，子会话沿用自身的接管保护。
        with (watch() if callable(watch) else nullcontext()) as player:
            with release_on_reconnect():
                approached = star_reward(view)
            check_player()
        player = None
        if approached is None:
            fresh = sample(True)
            raise missed(f'星芒接近中发生重连，恢复后页面 {fresh.page}，未补按 F 或提交领取')
        view = approached
        if view.page == 'result':
            raise hard_stop('星芒接近时已见结算页，未提交领取，请人工核对')
        if view.page == 'reward_prompt':
            send(view, True)
            view = reward_panel()
        elif view.page in ('single', 'double'):
            view = reward_panel()       # 冲刺后刚认出的只有一帧，窗口可能还在淡入
    if not use_star or search_missed:
        # 有领取提示就直接领。只对已核对过目标的场次回传一次，不再走入场流程。
        known_target = start_page in ('prep', 'scroll', 'list', 'travel') or expected_energy is not None
        # 腐化实验可能需要再下翻才能找回卡片，离开前无法确认列表位置；保留现场，按原路线找奖。
        if (prepare and known_target and view.page != 'reward_prompt' and target != '腐化实验'
                and (view.page in search_pages or view.reward_marker or view.reward_edge)):
            check_budget()
            journal.assert_clear()
            task.info_set('历练导航', f'战后返回「{target}」领取奖励')
            native.send_reward_esc(check_budget)
            reward = False
            prepare(task, native, lease, journal, sample, check_budget, after_combat=True)
            view = wait({'prep', 'scroll', 'list'})
            if view.energy is None or (not all_energy and not regenerated(baseline, view.energy)):
                raise RuntimeError('战后回传时精力与入场基线不符，未继续')
            if reason := travel_to_target(returning=True):
                return reason
            reward = True
            view = wait(reward_routes | search_pages, 32, reason='回传后未确认奖励画面，未进入新挑战')
        if view.page in search_pages:
            # 已确认战斗结束且回到可安全原地转动的画面。先向一个方向扫描，
            # 每次重新看画面；方向只在稳定找到奖励提示后才交给接近流程。
            search.open_round('战后未见奖励标记')
            view = search_reward(view, reward_routes, 'right', initial=True)

        def check_walk():
            check_budget()
            journal.assert_clear()

        marker = view.reward_marker or view.reward_edge
        if marker:
            check_walk()
            check_turn(check_walk)
        if marker and calibrated:
            view = walk_reward(task, native, sample, check_walk, measure_turn, search, monotonic, marker,
                               anchor_loops=view.reward_loops)
        else:
            # 没量到转角时仍按原来的小步和上限逐次核对。
            view = approach(view, 'reward_walk', 'reward_prompt')
        if view.page == 'reward_prompt':
            view = settled('reward_prompt', check_walk, '走到宝箱旁，没停在能领取的地方')
        send(view, True)
        view = reward_panel()
    if view.energy is None:
        return '领奖页未读清当前精力，未提交领取'
    if not all_energy:
        # 官方行为：战后只容许自然恢复的 +1/+2，其他任何精力出入都停止。
        if view.energy != baseline and regenerated(baseline, view.energy):
            task.info_set('历练精力', f'战斗期间自然恢复 {view.energy-baseline} 点，按 {view.energy} 核对')
            baseline = receipt.energy_before = view.energy
        if view.energy != baseline:
            return f'战后精力与预算基线不一致（应剩 {baseline}，实读 {view.energy}），未提交领取'
    else:
        # 全部消耗按领奖页实读余额重新核对预留和倍率。
        baseline = view.energy
        receipt.energy_before = baseline
        if baseline < 30:
            raise RuntimeError(f'领奖页当前精力 {baseline}，不足单倍 30，已停止')
    if auto_rate:
        available = min(remaining_authorization, available_energy(baseline, reserve, shared))
        limit = 60 if not single_only and charge_limit != 30 and available >= 60 else 30
        if below_reserve(baseline):
            raise RuntimeError(reserve_reason(baseline, '未领奖'))
        check_shared(baseline)
    desired, label = ('single', '单倍') if limit == 30 else ('double', '双倍')
    if view.page != desired:
        send(view, True)
        view = wait({desired})
        if view.energy is not None and regenerated(baseline, view.energy):
            baseline = receipt.energy_before = view.energy
    check_budget()
    if ((view.energy is None or (view.energy < baseline if all_energy else view.energy != baseline))
            or not view.point
            or not (1040 <= view.point[0] < 1223 and 711 <= view.point[1] < 813)
            or not unchanged(view, lambda: sample(reward))):
        raise RuntimeError(f'领奖前未确认精力、{label}选项和领取按钮')
    check_budget()
    check_shared(baseline)
    plan = ActionPlan('training','training_reward',desired,'training_confirm',
                      f'{target}，入场前精力 {baseline}，{label}标价 {limit}，核对历练成功及获得页面',mutating=True)
    held = None

    def hold(token):
        """先占用共享精力额度，占不到就不提交。"""
        nonlocal held
        if shared is None:
            return
        if not shared.begin(token, limit, balance=baseline, authorized=remaining_authorization):
            raise RuntimeError(shared.blocked(limit, balance=baseline, authorized=remaining_authorization)
                               or '历练共享预算记录未建立，未提交领取')
        held = token

    def confirm_guard():
        check_budget()
        if shared is not None and (reward_budget.shared_resource(task, 'energy') is not shared or shared.pending != held):
            raise RuntimeError('共享精力预算已变化，已停止历练')

    def charge(token):
        if shared is not None and not shared.confirm_charge(token, limit, verified=True):
            raise RuntimeError('历练共享预算扣费未核验，不重试')

    reward_click = ClaimClick()

    def submit_reward():
        nonlocal claim_trip
        if auto_rate or charge_limit is not None:
            receipt.charged = limit
        reward_click.send(native, 'training_confirm', view.point, confirm_guard)
        claim_trip = None   # 已经点下，之后只核对结果

    result = _confirm_reward(
        journal, receipt, plan, label, check_budget=check_budget, wait=wait, hold=hold, charge=charge,
        submit=submit_reward, click=reward_click, shared=shared,
    )
    # 结算页读不到余额：独立历练只在预计余额还够下一场最低单倍 30 时原地续战；全部消耗允许按下一场实际门槛 30 继续。
    next_floor = 30 if auto_rate else limit
    retry_price_ok = result.retry_label_cost == 30
    if (retry_next and shared is None and not reserve and baseline-limit >= next_floor
            and result.retry_point and retry_price_ok):
        check_budget()
        journal.assert_clear()
        if not unchanged(result, lambda: sample(True, prefer_result=True)):
            raise RuntimeError('再来一次按钮或结算页已变化，未提交续战')
        retry_token = journal.begin(ActionPlan(
            'training','training_restart','result','training_retry',
            f'{target}：在已核验结算页续战一次；界面标价 30，下一场领奖前再次核对实际精力',
            mutating=True))
        try:
            native.click_client('training_retry', result.retry_point, check_budget)
            reward = False
            wait({'battle'}, 32, reason='点再来一次后未确认进入战斗，未重复点击')
            journal.confirm(retry_token,'再来一次后两张新帧确认限时战斗；实际精力将在下一次领奖前复核')
        except Exception:
            journal.mark_uncertain(retry_token,'续战结果未明，未重复点击；请核对实际精力和游戏状态')
            raise
        receipt.restarted = receipt.exited = True
        if not auto_rate:
            receipt.retry_cost = result.retry_label_cost
        task.info_set('历练导航','已通过再来一次原地续战')
        return f'已核验{label}奖励，通过「再来一次」进入下一场'
    reward = False
    send(replace(result, retry_point=None, retry_label_cost=None))
    wait({'open_prompt','gate_walk','world'}, 20)
    receipt.exited = True
    if limit == 30:
        return '已按单倍提交，确认历练成功、获得和退出。未核实实际倍率、数量或剩余精力'
    return '历练成功，已显示双倍奖励并退出。未核对库存或剩余精力'


def open_session(task, native, lease, *, target, settings, navigable=False, auto_rate=False):
    """一次连续挑战的取帧与守卫。settings() 在设置变化时抛出；队列每项各开一次，识别与守卫不复制。

    sample 的 landing 只用于行装直达后接近入口。leaving 只供独立队列、全部消耗的后续组和读培养目标列表时导航使用，
    把副本入口的交互提示或靠近画面改按大世界导航识别，不对该入口做任何操作；其他调用方不传。"""
    if auto_rate:
        _require_foreground_training(native)
    gate = FrameGate()
    deadline = monotonic()+min(900, max(10, int(task.config['总超时（秒）'])))
    features = task.executor.feature_set
    checked = False

    def guard():
        lease.assert_valid()
        check_key_runtime(task)
        task.check_exit_policy()
        settings()
        native.check()
        if monotonic() >= deadline:
            raise RuntimeError('历练任务达到总超时')

    turn_last = None
    turn_pending = None
    marker_last = None
    near_hint = None

    def arm_turn_probe(label):
        nonlocal turn_pending
        if turn_last is not None:
            turn_pending = (label, turn_last, marker_last, [])

    def measure_turn(check):
        """站着核对转角。认不出战后的大世界就不量，照原来的比例转，不因此停下。"""
        def picture():
            view, frame = sample(True, with_frame=True)
            return frame if view.page in (*TURNS, 'reward_world', 'reward_search_world', 'reward_walk', 'reward_adjacent') else None
        return turn_rate.ready(native, picture, check, task.sleep)

    def capture():
        nonlocal checked, turn_pending, turn_last, marker_last, near_hint
        guard()
        frame = read_frame(gate, task, native, guard)
        if (frame.shape[:2] != (1080,1920) or not supported_size(native.size)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            raise RuntimeError('历练窗口或客户区变化')
        if gate.resumed:
            turn_pending = turn_last = marker_last = near_hint = None
        if not checked:
            from src.daily_flow.modules.training_level import NEEDS as LEVEL_NEEDS
            if not features.check_size(frame) or not all(
                    features.feature_exists('sp_auto_'+k) for k in (*NEEDS,*combat.NEEDS,*LEVEL_NEEDS)):
                raise TrainingSkip('本地历练或战斗模板不完整')
            checked = True
        return frame

    def walk_probe():
        """W+Shift 长按期间的一帧轻量观察：(领奖界面, 星芒位置)。

        复用 sample 的 guard、窗口身份、客户区与 FrameGate 时间戳校验：重复/过期帧、
        窗口变化或守卫失败都会抛出，由冲刺回调立刻松手。只比模板与星芒，不做 OCR。
        """
        frame = capture()
        return _walk_probe_result(frame, features)

    def sample(reward=False, *, leaving=False, with_frame=False, landing=False, prefer_result=False, walking=False):
        nonlocal turn_last, turn_pending, marker_last, near_hint
        frame = capture()

        def hit(name,x,y,r,b,threshold=.90):
            spec = Feature.auto(name, x, y, r, b)
            point = unique_hit(frame, features, spec, threshold)
            if not point and name == 'training_prep_entry':
                # 选中时蓝色底板会变亮，用同一门槛复核灰度字形。
                return unique_hit(frame, features, spec, threshold, gray=True)
            if not point and reward and name == 'training_take' and plain_key():
                return _soft_take_label(frame, features)
            return point

        def edge_hit(name,x,y,r,b,threshold):
            return unique_hit(frame, features, Feature.auto(name, x, y, r, b), threshold, gray=True)

        def glow():
            templates = []
            for name in GLOW_SHAPES:
                feature = features.get_feature_by_name(frame, 'sp_auto_'+name)
                if feature is None:
                    return None
                templates.append(feature.mat)
            return glow_marker(frame, templates)

        def shape(box):
            mark = features.get_feature_by_name(frame, 'sp_auto_training_mark')
            return mark is not None and mark_shape(frame, mark.mat, box)

        def bright_key():
            return hud_key(frame, features)

        def plain_key():
            return _plain_key(frame, features)

        evidence = {} if reward else None
        if not reward:
            near_hint = None
        view = recognize(frame, task, hit, reward, target, edge_hit=edge_hit if reward else None,
                         marker_evidence=evidence, near_hint=near_hint, glow=glow if reward else None,
                         shape=shape if reward else None,
                         bright_key=bright_key, plain_key=plain_key, landing=landing, prefer_result=prefer_result,
                         features=features, walking=walking)
        if reward and auto_rate and not walking and view.page not in {'single', 'double', 'result', 'reward_prompt'}:
            from src.daily_flow.modules.training_reward_star import daily_star_point
            star = daily_star_point(frame)
            view = replace(view, reward_star=star, reward_star_checked=True)
        if (reward and view.page in ('reward_walk','reward_adjacent') and view.reward_marker is not None
                and not view.reward_recovered and not view.reward_loops):
            near_hint = view.reward_marker
        if navigable and not reward and (view.page == 'unknown'
                                         or leaving and view.page in ('open_prompt', 'gate_walk')):
            from src.daily_flow.modules.training_nav import navigation_scene
            nav = navigation_scene(frame, task, features, hit, bright_key)
            view = replace(nav, detail=view.detail) if nav.page in ('unknown', 'world') else nav
        guard()
        if reward:
            try:
                traceable = view.page in TURNS or view.page in {'reward_world', 'reward_search_world'}
                if turn_pending is not None or traceable:
                    tiles = _turn_tiles(frame)
                    current_marker = view.page + ' [' + _marker_readout(evidence) + ']'
                    if turn_pending is not None:
                        label, before, before_marker, results = turn_pending
                        results.append(_turn_witness(before, tiles) + ' · ' + current_marker)
                        if len(results) == 2:
                            task.info_set('历练转向诊断', f'{label} · 转向前 {before_marker} · 转向后 ' + ' / '.join(results))
                            turn_pending = None
                    turn_last = tiles if traceable else None
                    marker_last = current_marker if turn_last is not None else None
                else:
                    turn_last = None
            except Exception as exc:
                turn_last = turn_pending = None
                task.info_set('历练转向诊断', f'画面比对不可用（{type(exc).__name__}）')
        if reward and (view.reward_marker or view.reward_edge):
            view = replace(view, picture=frame)
        return (view, frame) if with_frame else view

    return SimpleNamespace(sample=sample, guard=guard, turn_probe=arm_turn_probe, measure_turn=measure_turn,
                           walk_probe=walk_probe)



def run_training(task, native, lease, journal, prepare=None, *, target=EXERCISE, receipt=None, direct_only=False,
                 chosen=None, potions=None, auto_rate=False, planned_runs=None, all_plan_targets=None,
                 single_only=False, single_last=False, charge_limits=None):
    """chosen()：副本不来自下拉框时（如按培养目标选择），返回当前仍有效的目标，供运行中核对设置。
    potions：本次运行已用的体力药，换副本再调用时传同一份。
    charge_limits：次数消耗清单为本次连续挑战预设的逐场扣费序列（30/60）。
    all_plan_targets：全部消耗首次分组时传入所选副本；随后各分组只传 planned_runs/single_last。"""
    if target not in TARGETS:
        raise RuntimeError('当前历练目标未适配，未执行')
    task.info_set(TARGET, target)
    charges = tuple(charge_limits) if charge_limits is not None else None
    if charges is not None and (not charges or auto_rate
                                or any(type(fee) is not int or fee not in (30, 60) for fee in charges)):
        raise TrainingSkip('历练限次扣费计划无效')
    explicit = planned_runs is not None or all_plan_targets is not None or charges is not None

    shared = reward_budget.shared_resource(task, 'energy') if direct_only else None

    def plan_settings():
        # 自动和单倍的入场门槛都是 30，仅比较门槛看不出玩家改了倍率或调低了单项预算。
        from src.daily_flow import consumption_plan as consumption
        read = (consumption.training_count_entries_from_config if charges is not None
                else consumption.training_all_targets_from_config)
        return (task.config.get(training_options.AUTO), task.config.get(consumption.TRAIN_MODE_KEY),
                task.config.get(RATE), RunPolicy._reserve(task), read(task.config))

    def settings():
        if shared is not None and reward_budget.shared_resource(task, 'energy') is not shared:
            raise RuntimeError('共享精力预算已变化，已停止历练')
        chosen_target = chosen() if chosen else training_options.selected(task.config, daily=direct_only)
        if (chosen or not explicit) and chosen_target != target:
            raise RuntimeError('历练目标已变化，本轮停止')
        if (cost(task) != original_rate or authorized(task) != original_allow
                or explicit and plan_settings() != original_plan):
            raise RuntimeError('历练倍率或授权变化，本轮停止')
        if not explicit and RunPolicy.read(task, daily=direct_only) != policy:
            raise RuntimeError('历练配置已变化，本轮停止' if direct_only else '历练场数、预算或预留精力变化，本轮停止')

    # 与拆分前相同的顺序：先取总超时和模板集，再读策略。
    open_kwargs = {'navigable': prepare is not None}
    if auto_rate:  # 旧路径不传新参数，保持已有替身/调用方签名兼容
        open_kwargs['auto_rate'] = True
    session = open_session(task, native, lease, target=target, settings=settings, **open_kwargs)
    original_rate = cost(task)
    original_allow = authorized(task)
    original_plan = plan_settings() if explicit else None
    policy = RunPolicy.read(task, daily=direct_only)
    if all_plan_targets is None and charges is None:
        if receipt is not None:
            receipt.planned_runs = policy.runs
        if original_allow and not policy.allows(0):
            raise TrainingSkip('当前实际精力不足以支付单场，未入场' if direct_only
                               else '本轮精力预算低于单场费用，未入场；'+TAKEOVER_HINT)
    if prepare:
        # 全部消耗只有后续组预先分好了场数。上组退出时可能仍有旧机关提示，
        # 仅导航时按大世界重新核对，再从列表选本组目标。首次入场和局内续战不变。
        next_group = (direct_only and auto_rate and all_plan_targets is None
                      and type(planned_runs) is int and planned_runs > 0)
        navigate = (lambda: session.sample(leaving=True)) if next_group else session.sample
        prepare(task, native, lease, journal, navigate, session.guard)
    if all_plan_targets is not None:
        # 全部消耗的体力药只能在首次分组前使用一次：补到余额能支付更多场（每瓶+60＝多2份），
        # 之后按更新后的余额分配；后续分组 potions=None。
        if original_allow and potions is not None:
            refill_policy = policy
            if shared is not None:
                runs = 0 if shared.pending or shared.journal_locked else min(policy.runs, shared.remaining // policy.cost)
                refill_policy = replace(policy, runs=runs)
            if refill_policy.runs:
                energy_refill.before_training(task, native, journal, session.sample, session.guard,
                                              refill_policy, potions, all_energy=True,
                                              shared_reserve=shared.reserve if shared is not None else 0)
        # 全部消耗：在真正开始历练、拿到第一手余额后才分配；不足30不进场。
        from src.daily_flow import consumption_plan as consumption
        energy = _opening_energy(task, session.sample)
        if energy is None:
            raise TrainingSkip('未读到当前精力，未安排全部消耗场次')
        available = available_energy(energy, policy.reserve, shared)
        if available < 30 <= energy:
            if shared is not None:
                reason = shared.blocked(30, balance=energy, authorized=30)
                if reason:
                    raise LimitReached(reason)
            raise LimitReached(f'读到余额 {energy}，扣除本场 30 后低于预留 {policy.reserve}，未进入')
        allocations = consumption.split_training_runs(tuple(all_plan_targets), available)
        battles = tuple((name, (count + 1) // 2, bool(count % 2)) for name, count in allocations)
        schedule = tuple(name for name, count, _odd in battles for _ in range(count))
        task._daily_all_allocations = allocations
        task._daily_all_battles = battles
        task._daily_all_schedule = schedule
        parts = []
        for name, count in allocations:
            detail = f'{count // 2} 次双倍' + ('＋1 次单倍' if count % 2 else '') if count else '0 场'
            parts.append(f'{name} {detail}')
        task.info_set('历练分配', '；'.join(parts)
                      + f'（开始任务时精力 {energy}，可用 {available}，共 {available // 30} 份单倍等效次数）')
        if schedule:
            task.info_set('历练顺序', ' → '.join(schedule))
        if not schedule:
            raise TrainingSkip(f'当前精力 {energy}，不足单倍 30，未安排全部消耗场次')
        # 同一副本的场次连续成组，由结算页「再来一次」接续；只有切换副本时才回到历练列表重新选目标。
        planned_runs = next((count for _target, count, _odd in battles if count), 0)
        # 末场是否强制单倍只属于本次分配出的这一组，不写到 task 上按目标名复用。
        single_last = next((odd for name, count, odd in battles if name == target and count), False)
    if charges is not None:
        # 次数消耗：逐场按该副本的扣费序列执行；固定倍率每场同价，自动选择可为 60/30 序列。
        planned_runs = len(charges)
        policy = RunPolicy(max(charges), planned_runs, sum(charges), policy.reserve, True)
    elif planned_runs is not None:
        if type(planned_runs) is not int or planned_runs < 0:
            raise TrainingSkip('历练分配场次无效')
        policy = RunPolicy(30, planned_runs, 30 * planned_runs, policy.reserve, True)
    if receipt is not None:
        receipt.planned_runs = policy.runs  # 入场前停止时也显示计划场数
    if original_allow and not policy.allows(0):
        raise TrainingSkip('当前实际精力不足以支付单场，未入场' if direct_only
                           else '本轮精力预算低于单场费用，未入场；'+TAKEOVER_HINT)
    if all_plan_targets is None and original_allow:
        refill_policy = policy
        if shared is not None:
            # 自动倍率末场可能只扣 30，按剩余点数限制补药，不能按最高单价折算场数。
            budget = 0 if shared.pending or shared.journal_locked else min(policy.budget, shared.remaining)
            refill_policy = replace(policy, budget=budget)
        if refill_policy.budget >= (charges[0] if charges else policy.cost):
            kwargs = {'costs': charges} if charges is not None else {}
            energy_refill.before_training(task, native, journal, session.sample, session.guard, refill_policy, potions,
                                          shared_reserve=shared.reserve if shared is not None else 0, **kwargs)
    return run_rounds(policy, task, native, lease, journal, session.sample, session.guard, target=target,
                      receipt=receipt, direct_only=direct_only, auto_rate=auto_rate, single_only=single_only,
                      single_last=single_last, charge_limits=charges,
                      turn_probe=session.turn_probe, measure_turn=session.measure_turn,
                      walk_probe=getattr(session, 'walk_probe', None),
                      prepare=prepare)


def run_rounds(policy, task, native, lease, journal, sample, guard, *,
               target, receipt=None, direct_only=False, turn_probe=None, measure_turn=None, walk_probe=None, expected_energy=None,
               auto_rate=False, prepare=None, single_only=False, single_last=False, charge_limits=None):
    """expected_energy：队列中相邻同一副本接续时，上一项末场入场前余额减本场费用；首场即按退回入口再进核对。"""
    from src.daily_flow import consumption_plan as consumption
    if receipt is not None:
        receipt.planned_runs = policy.runs
    shared = reward_budget.shared_resource(task, 'energy') if direct_only else None
    flexible = auto_rate or (charge_limits is not None and task.config.get(RATE) == consumption.RATE_AUTO)
    limits = charge_limits
    if auto_rate:
        limits = tuple(30 if single_only or (single_last and i == policy.runs - 1) else 60
                       for i in range(policy.runs))
    minimum = 30 if flexible else policy.cost
    spent = 0
    results = []
    expected = expected_energy
    from_restart = False
    shown = [None]  # 最近一次「历练有效场数」给出的场数
    played = []  # 本轮各场回执；已核验按 receipt.verified 计，与独立入口「本轮核对场数」一致

    def show_effective(balance, confirmed, paid):
        if limits is not None:
            available = available_energy(balance, policy.reserve, shared)
            count, total = paid, spent
            for maximum in limits[paid:]:
                fee = 30 if flexible and available < 60 else maximum
                if fee > available:
                    break
                available -= fee
                total += fee
                count += 1
        else:
            count = paid + policy.remaining(paid, balance)
            total = count * policy.cost
        shown[0] = count
        task.info_set(EFFECTIVE, f'{count} 场 · 预计最多消耗 {total} 精力（第 {paid+1} 场入场前'
                                 f'{"核实" if confirmed else "读到"}余额 {balance}，预留 {policy.reserve}；'
                                 '预计值，实际以每场结算核对为准）')
    try:
        for index in range(policy.runs):
            guard()
            journal.assert_clear()
            new_ui = new_plan_active(task.config)
            if index and not (authorized(task) and (cost(task) == policy.cost or (direct_only and new_ui))):
                results.append('精力授权或倍率已变化，未开始下一场')
                break
            this_limit = charge_limits[index] if charge_limits is not None else None
            if index and ((charge_limits is None and not policy.allows(index)) or expected < minimum):
                results.append('剩余精力不足以领取下一场，已停止' if (auto_rate or charge_limits is not None)
                               else '预算或剩余精力不足以领取下一场，已停止')
                if receipt is not None:
                    receipt.limit_reached = True
                break
            if index and expected - minimum < policy.reserve:
                # 预计值只用来停止；继续时下一场入场前还会核实实际余额。
                results.append(f'预计剩余精力 {expected}（未核实）扣除下一场 {minimum} 后低于预留 {policy.reserve}，已停止')
                if receipt is not None:
                    receipt.limit_reached = True
                break
            reentered = False
            if index and not from_restart and prepare is not None and limits is not None:
                # 退出结算页后可能已回到大世界或主菜单，按正常导航重新入场。
                prepare(task, native, lease, journal, sample, guard)
                reentered = True
            current = receipt if index == 0 and receipt is not None else TrainingReceipt()
            if index:
                current.energy_cap = played[-1].energy_cap
                if receipt is not None:
                    receipt.later_rounds.append(current)
            played.append(current)
            on_entry = (lambda balance, confirmed, paid=index: show_effective(balance, confirmed, paid)) if policy.reserve else None
            # 全部消耗按本场可能领取的最高倍率授权。次数消耗和旧预算只减去已核验的费用。
            remaining = limits[index] if auto_rate else (policy.budget or 0) - spent
            try:
                message = execute(task, native, lease, journal, sample, guard, target=target, receipt=current,
                                  prepare=prepare,
                                  direct_only=direct_only, auto_rate=flexible, single_only=single_only,
                                  charge_limit=this_limit, expected_energy=expected, turn_probe=turn_probe,
                                  from_restart=from_restart, measure_turn=measure_turn, walk_probe=walk_probe,
                                  reentered=reentered,
                                  retry_next=bool(shared is None and charge_limits is None and index+1 < policy.runs
                                                  and policy.allows(index+1) and not policy.reserve
                                                  and (auto_rate or not policy.verify_each)),
                                  reserve=policy.reserve, on_entry=on_entry,
                                  remaining_authorization=remaining)
            except TrainingSkip as error:
                if not index or current.entered or current.submitted:
                    raise
                results.append(f'第 {index+1} 场未入场：{error}')
                if isinstance(error, LimitReached) and receipt is not None:
                    receipt.limit_reached = True  # 核实余额后的预留停止与预计值停止同样是正常上限
                break
            done = current.submitted and current.verified and current.exited and current.energy_before is not None
            if policy.runs == 1:
                return message
            results.append(f'第 {index+1} 场：{message}')
            if not done:
                break
            charged = current.charged if current.charged is not None else policy.cost
            spent += charged
            if auto_rate or charge_limits is not None:
                # 一键日常以每场领奖页的实读精力为准，不把「再来一次」的标价预扣。
                expected = current.energy_before - charged
            else:
                # 独立入口保持官方估计：领奖后点「再来一次」已预付下一场费用（policy.cost）。
                expected = current.energy_before - policy.cost
            from_restart = current.restarted
            task.info_set(VERIFIED, index+1)
            if shared is not None and index+1 < policy.runs:
                # 本场双倍后，下一场仍可能只需单倍。预计余额只用于提前停止。
                current.shared_stop = shared.exhausted(minimum, expected)
            if current.shared_stop and index+1 < policy.runs:
                results.append(f'未继续历练：{current.shared_stop}')
                if receipt is not None:
                    receipt.limit_reached = True
                break
        return '\n'.join(results)
    finally:
        verified = sum(r.verified for r in played)  # 领奖回执已核验即计入，不论是否已退出结算页
        if shown[0] is not None and verified < shown[0]:
            # 提前停止（含异常）时不保留旧的有效场数。
            task.info_set(EFFECTIVE, f'已核验 {verified} 场后停止（入场时预计最多 {shown[0]} 场），原因见停止原因或结果')
