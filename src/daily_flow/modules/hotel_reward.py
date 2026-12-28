"""住宿激励宝箱的单次领取。弹窗、倍率、费用和精力都核实后只点一次；连续两帧读到「已获得」才算领到。

奖励页会盖住精力，读不到余额不要紧；同一个对不上的余额读到两次，就算有「已获得」也留待核验。"""
from dataclasses import dataclass, replace
import re

import numpy as np

from src.daily_flow.reconnect import monotonic, recoveries
from src.daily_flow import reward_budget
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.idle_balance import parse_balance
from src.daily_flow.modules import hotel_special as special
from src.daily_flow.ocr import read_region_words as _read

CLAIM = ('核对住宿激励', 'reward_claim')
TRIES = 3   # 按下前画面变了可以重新核对几次；按下以后不重发
BODY, GIVE_UP, RECEIVED = (760, 520, 1160, 575), (560, 730, 680, 790), (890, 208, 1030, 262)
# 倍率（即按钮文字）→ 费用、费用文字的位置、按钮文字的位置
BUTTONS = {special.REWARD_MULT_SINGLE: (60, (825, 730, 910, 790), (930, 730, 1085, 790)),
           special.REWARD_MULT_DOUBLE: (120, (1165, 730, 1262, 790), (1275, 730, 1435, 790))}


@dataclass(frozen=True)
class Offer:
    energy: int
    cap: int
    cost: int
    point: tuple[int, int]


class _Changed(Exception):
    """按下之前弹窗、倍率、费用或精力变了，这一下没有按。"""


def _text(frame, task, box):
    return ''.join(_read(frame, task, *box))


def popup(frame, task):
    """住宿激励的付费弹窗，不核对费用。"""
    return (getattr(frame, 'shape', ())[:2] == (1080, 1920)
            and _text(frame, task, special.MODAL_TITLE) == '住宿激励')


def energy(frame, task):
    """弹窗右上角的精力。扣减后的数字只显示约 0.2 秒，跳过文字检测，直接读这一行。

    数字靠右排，位数越多越往左伸，和左边图标之间空着 12 像素以上，字与字之间不到 8 像素：从空隙处截。"""
    line = frame[34:83, 1690:1841, :3]
    bright = line[12:38].max(axis=(0, 2)).astype(int)
    lit = np.flatnonzero(bright*2 >= max(60, bright.max()))
    if not len(lit):
        return None
    gaps = np.flatnonzero(np.diff(lit) >= 11)
    start = lit[gaps[-1]+1] if len(gaps) else lit[0]
    answers = task.executor.ocr_lib('default').ocr(line[:, max(0, start-6):], det=False)[0]
    if not answers or len(answers) != 1:
        return None
    text, score = answers[0]
    return parse_balance(text, digits=4) if score >= .90 else None


def read_offer(frame, task, multiple):
    """所选倍率的费用、按钮和当前精力。任何一处与已知弹窗不符都返回 None，不用其他按钮代替。"""
    if multiple not in BUTTONS or not popup(frame, task):
        return None
    cost, price, button = BUTTONS[multiple]
    if (_text(frame, task, BODY) != '消耗精力获得住宿激励' or _text(frame, task, GIVE_UP) != '放弃'
            or not re.fullmatch(f'[xX×]{cost}', _text(frame, task, price)) or _text(frame, task, button) != multiple):
        return None
    left = energy(frame, task)
    return None if left is None else Offer(*left, cost, ((button[0]+button[2])//2, (button[1]+button[3])//2))


def decline(task, native, read, guard):
    """精力不够时点「放弃」关掉弹窗。没反应就再点，最多三次；关掉了返回 True。"""
    x, y, r, b = GIVE_UP
    for _ in range(3):
        if _text(read(), task, GIVE_UP) == '放弃':
            native.click_client('hotel_放弃', ((x+r)//2, (y+b)//2), guard)
        for _ in range(8):
            task.sleep(.18)
            if not popup(read(), task):
                return True
    return False


def claim_once(task, native, journal, read, guard):
    """返回 (扣掉的精力, '')；没有提交时返回 (0, 原因)，精力不够时返回 (None, 原因)。点击后核验不全则保留记录并抛错，不重发。"""
    multiple = task.config.get(special.CFG_REWARD_MULT, special.REWARD_MULT_SINGLE)

    shared = reward_budget.shared_resource(task, 'energy')

    def check():
        guard()
        if shared is not None and reward_budget.shared_resource(task, 'energy') is not shared:
            raise RuntimeError('共享预算设置已变更，已停止本轮')
        if (task.config.get(special.CFG_CLAIM_REWARD) is not True
                or task.config.get(special.CFG_REWARD_MULT, special.REWARD_MULT_SINGLE) != multiple):
            raise RuntimeError('领奖设置已变化，未领取住宿激励')

    def quote():
        """跨过弹窗淡入，隔开的三帧完全一致才算核实。"""
        offer, same, online = None, 0, recoveries()
        for _ in range(12):
            check()
            seen = read_offer(read(), task, multiple)
            if online != recoveries():      # 断线前后的画面不算连续
                offer, online = None, recoveries()
            same = same+1 if seen and seen == offer else 0
            if same == 2:
                return offer
            offer = seen
            task.sleep(.18)

    def last_look():
        """点击前可能要等玩家松手、等光标落稳。落稳后、按下前换新画面再核对一遍，有变化就不按。"""
        check()
        if (getattr(native, 'point', None) is not None
                and read_offer(read(), task, multiple) not in (offer, replace(offer, energy=offer.energy+1))):
            raise _Changed

    journal.assert_clear()
    for _ in range(TRIES):
        offer = quote()
        if offer is None:
            return 0, '住宿激励的倍率、费用或精力没有核对上，未领取，请手动处理'
        left = offer.energy-offer.cost
        if left < 0:
            return None, f'精力 {offer.energy} 不够{multiple}的 {offer.cost}，未领取住宿激励'
        if shared is not None and shared.available(balance=offer.energy, authorized=offer.cost) < offer.cost:
            reason = shared.blocked(offer.cost, balance=offer.energy, authorized=offer.cost)
            # 额度或预留确实不够才放弃这一箱往下走；有待核记录等情况照旧停下。
            return (None if shared.exhausted(offer.cost, offer.energy) else 0), f'{reason}，未领取住宿激励'
        plan = ActionPlan('hotel', 'hotel_reward', 'result', multiple,
                          f'精力 {offer.energy} → {left}，住宿激励{multiple}', mutating=True)
        token, clicked = journal.begin(plan), False   # 停止说明从这两个变量看有没有一笔没核对、点没点过
        if not token:
            raise RuntimeError('住宿激励领奖记录缺失，未提交')
        try:
            if shared is not None and not shared.begin(token, offer.cost, balance=offer.energy, authorized=offer.cost):
                raise _Changed
            native.click_client('hotel_'+multiple, offer.point, last_look)
            clicked = True
            deadline = monotonic()+10
            deducted = False
            got = wrong = 0
            online = recoveries()
            odd = None                                   # 对不上的余额；同一个数读到几次记在 wrong 里
            while monotonic() < deadline:
                frame = read()
                if online != recoveries():
                    got = wrong = 0
                    online = recoveries()
                reading = energy(frame, task)
                if reading and reading.cap != offer.cap:
                    raise RuntimeError('精力上限前后不一致')
                now = reading.amount if reading else None
                got = got+1 if _text(frame, task, RECEIVED) == '已获得' else 0
                if now in (left, left+1, offer.energy, offer.energy+1):  # 期间可能自然恢复 1 点
                    deducted, wrong = deducted or now in (left, left+1), 0
                elif now is not None:
                    wrong, odd = wrong+1 if now == odd else 1, now
                if wrong == 3 or wrong == 2 and got >= 2:
                    raise RuntimeError(f'精力变为 {odd}，与费用不符')
                if got >= 2 and (now is None or not wrong):  # 这一帧的余额对不上就再看一帧
                    # 获得弹窗会盖住精力。沿用两帧回执与报价，不把预计余额当实读。
                    if shared is not None and not shared.confirm_charge(token, offer.cost, verified=True):
                        raise RuntimeError('住宿激励领奖结果不明，已保留记录，不重试')
                    journal.confirm(token, plan.expected_effect)
                    return offer.cost, ''
            if not deducted:
                raise RuntimeError('未读到精力扣减')
            raise RuntimeError('未读到连续两帧「已获得」')
        except _Changed:    # 只在按下前抛出：没有提交，撤回这条记录再重新核对
            if not journal.withdraw_unsent(token):
                raise RuntimeError('住宿激励没有点击，但领奖记录未能撤回，请人工核对') from None
            if shared is not None:
                shared.withdraw_unsent(token)
            token = None
        except Exception as error:
            journal.mark_uncertain(token, '住宿激励领奖未核验：'+type(error).__name__)
            if str(error) == special.MODALS['客房寻珍']:
                raise
            raise RuntimeError('住宿激励领奖结果不明，已保留记录，不重试') from error
    return 0, '点领取前弹窗、费用或精力一直在变，没有点击，未领取，请手动处理'
