"""红藤试验换卡。只负责当前局、已核验来源的知情者；不接账户资源。"""
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.vine_engine import market
from src.daily_flow.modules.vine_shop_goods import stock
from src.daily_flow.modules.vine_wait import shop_frames

# 左侧列表及弹层布局参考 silverpalace-auto/es_shop.py @ 4adeadae3c44
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
SALE_OPTION = 'E_s 自动出售知情者换卡'


@dataclass(frozen=True)
class Sale:
    point: tuple[int,int]
    refund: int

    def matches(self, other):
        # 悬停或缩放会让「出售」按钮的 OCR 框中心略移；同弹层复核允许小幅抖动，且退款必须一致。
        return (isinstance(other, Sale) and self.refund == other.refund
                and abs(self.point[0] - other.point[0]) <= 8
                and abs(self.point[1] - other.point[1]) <= 6)


def _core(text):
    # 货架上的稀有度前缀不是效果，成长卡的实时数字也会变。
    text = re.sub(r'^(?:普通|罕见|稀有|至高)', '', text).replace('×', 'x')
    return re.sub(r'\d|[^\w\u4e00-\u9fff]', '', re.split(r'(?:宿命|恐惧|狡猾|愉悦|怵悦)[:：]', text)[0])


def same_description(text, card, held):
    got = _core(text)
    wanted = _core(card.get('description', ''))
    if min(len(got), len(wanted)) < 8:
        return False
    best = SequenceMatcher(None, wanted, got, autojunk=False).ratio()
    rivals = [SequenceMatcher(None, _core(k.get('description','')), got, autojunk=False).ratio()
              for k in held if k is not card]
    return best >= .88 and best - max(rivals, default=0.) >= .08


def _buttons(frame, task, row):
    return task.ocr(frame=frame[:, :, :3], x=482/1920, y=(row-27)/1080,
                    to_x=545/1920, to_y=(row+27)/1080, threshold=.86)


def read_sale(frame, task, row, card, held, expected):
    if getattr(frame,'shape',())[:2] != (1080,1920):
        return None
    boxes = _buttons(frame, task, row)
    if len(boxes or ()) != 1 or boxes[0].name.strip() not in ('出售','卖出'):
        return None
    box = boxes[0]
    cx, cy = box.center()
    if not 487 <= cx <= 535 or abs(cy-row)>25:
        return None
    title = _read(frame,task,cx-20,cy+26,cx+90,cy+60)
    if title != (card['name'],):
        return None
    desc = ''.join(_read(frame,task,428,cy+75,637,min(1080,cy+200)))
    if market.sale_status({'desc':desc}) is False or not same_description(desc,card,held):
        return None
    digits = ''.join(_read(frame,task,cx-84,cy-14,cx-52,cy+14))
    if not re.fullmatch(rf'\+?{re.escape(str(expected))}[|｜]?', digits):
        return None
    return Sale((cx,cy),expected)


class _SaleChanged(Exception):
    """悬停后读数变了，还没按下出售。"""


def _skip_sale(task, native, sample, check_input, unchanged, all_offers, row, original, note='没看清出售弹层，这次不卖'):
    def close_guard():
        check_input()
        if not unchanged(*sample()):
            raise RuntimeError('未确认回到商店，未出售')
        check_input()

    # 两列货架中间是空白。只点一次，不用可能退出商店的返回键。
    native.click_client('vine_close_sale', (960, 540), close_guard)
    # 出售弹层不一定挡住标题，按钮没认出来也不代表已经关了。
    area = 428, row-27, 637, row+200
    background = _read(original, task, *area)
    if not any(background):
        raise RuntimeError('未确认回到商店，未出售')
    restored = 0
    for frame, hit, _ in shop_frames(task, sample, 3):
        if (unchanged(frame, hit) and not any(b.name.strip() in ('出售', '卖出')
                                              for b in _buttons(frame, task, row) or ())
                and _read(frame, task, *area) == background
                and all_offers(frame, task, hit, include_full=True)):
            restored += 1
            if restored == 2:
                task.info_set('出售知情者', note)
                return
        else:
            restored = 0
    raise RuntimeError('未确认回到商店，未出售')


def _replacement_eligible(task, offer):
    """出售前复核替换商品的实际购买准入条件，避免卖掉旧牌后买不进新牌。"""
    if (getattr(offer, 'effect', '') == 'hand_limit'
            or getattr(offer, 'name', '') == '特权'
            or '手牌上限+1' in (getattr(offer, 'description', '') or '')):
        return getattr(task, 'vine_hand_count', None) == 8
    return True


def execute_sale(task,native,lease,journal,read,guard,*,offer,index,held,all_offers,shop,clues,refund,
                 strategy=None,plan_policy=None):
    """只开一个已核验格。每次点出售前重新核对售价与文字。"""
    capacity, before = offer.capacity, offer.clues
    if (type(index) is not int or not 0 <= index < len(held)
            or type(refund) is not int or not 1 <= refund <= 9
            or type(capacity) is not int or capacity != len(held) or capacity > 6
            or not _replacement_eligible(task, offer)):
        return None
    card = held[index]
    stock_before = capacity,capacity
    from src.daily_flow.modules.vine_plan import ES_POLICY, HIGHSCORE_POLICY, POLICY_OPTION
    bound_policy = plan_policy
    if bound_policy is None and strategy is not None:
        bound_policy = getattr(strategy, 'last_sale_policy', None) or getattr(strategy, 'policy', None)
    policy = bound_policy if bound_policy is not None else task.config.get(POLICY_OPTION)
    def enabled():
        if (task.config.get(SALE_OPTION) is not True
                or task.config.get('使用秘密线索升级牌型') is not True
                or policy not in (ES_POLICY, HIGHSCORE_POLICY)
                or task.config.get(POLICY_OPTION) != policy
                or not _replacement_eligible(task, offer)):
            return False
        if strategy is not None and getattr(strategy, 'policy', None) != policy:
            return False
        if plan_policy is not None and plan_policy != policy:
            return False
        return True
    def check():
        lease.assert_valid()
        guard()
    def check_input():
        check()
        if not enabled():
            raise RuntimeError('红藤自动卖卡已关闭')
    def sample():
        check()
        result = read()
        check()
        return result
    def unchanged(frame, hit):
        return (frame is not None and shop(frame, hit)
                and stock(frame, task, 'white') == stock_before and clues(frame, task) == before)
    def source(frame, hit):
        if not unchanged(frame, hit):
            return None
        if not any(offer.matches(a) for a in all_offers(frame,task,hit,include_full=True)):
            return None
        boxes = task.ocr(frame=frame[:, :, :3], x=246/1920, y=204/1080,
                         to_x=405/1920, to_y=260/1080, threshold=.86)
        out = [b.center()[1]+48 for b in boxes or () if '知情者' in b.name]
        return out[0]+index*(63 if capacity<=5 else 55) if len(out)==1 and 245<=out[0]<=310 else None
    if not enabled():
        return None
    journal.assert_clear()
    original, hit = sample()
    row = source(original, hit)
    if row is None or source(*sample()) != row:
        return None
    def open_guard():
        check_input()
        if getattr(native,'point',None) is not None and source(*sample()) != row:
            raise RuntimeError('知情者槽位、余额或替换商品已变化')
    native.click_client('vine_inspect_knower',(340,row),open_guard)
    def proposal(frame, hit):
        check_input()
        if unchanged(frame, hit):
            return read_sale(frame, task, row, card, held, refund)

    plan=ActionPlan('vine','shop_sell','shop','vine_sell',
                    f"出售{card['name']}；库存 {capacity} → {capacity-1}，线索 {before} → {before+refund}",
                    mutating=True)
    def sale_guard():
        nonlocal token
        check_input()
        if getattr(native,'point',None) is None:
            return
        if not proposed.matches(proposal(*sample())):
            if token:
                raise RuntimeError('出售目标最后复核不符，未出售')
            raise _SaleChanged
        check_input()
        just_begun = False
        if not token:
            token=journal.begin(plan)
            just_begun = bool(token)
        if not token:
            raise RuntimeError('无法记录出售，未提交')
        # 日志同步和跨模块检查期间配置或状态可能变化；尚未进入点击驱动，最后复核并安全撤回未发出记录。
        try:
            check_input()
        except BaseException:
            if just_begun:
                withdraw = getattr(journal, 'withdraw_unsent', None)
                if callable(withdraw):
                    try:
                        if withdraw(token):
                            token = None
                    except Exception:
                        pass
            raise
    for attempt in range(2):
        proposed = None
        for frame, hit, _ in shop_frames(task, sample, 3):
            current = proposal(frame, hit)
            if current is not None and current.matches(proposed):
                proposed = current
                break
            proposed = current
        else:
            return _skip_sale(task, native, sample, check_input, unchanged, all_offers, row, original)

        token = None
        try:
            native.click_client('vine_sell', proposed.point, sale_guard)
            if not token:
                raise RuntimeError('出售派发边界未记录')
            hits = 0
            same = True
            for frame, hit, long_enough in shop_frames(task, sample):
                visible = frame is not None and shop(frame, hit)
                inventory = stock(frame, task, 'white') if visible else None
                balance = clues(frame, task) if visible else None
                paid = inventory == (capacity-1, capacity) and balance == before+refund
                hits = hits+1 if paid else 0
                if hits == 2:
                    check()
                    journal.confirm(token, plan.expected_effect)
                    return before+refund
                same = (same and inventory == stock_before and balance == before
                        and proposed.matches(read_sale(frame, task, row, card, held, refund)))
                if same and long_enough:
                    check()
                    journal.confirm(token, '出售未生效，出售弹层、库存和秘密线索未变')
                    break
            else:
                raise RuntimeError('未确认库存和退款')
        except _SaleChanged:
            return _skip_sale(task, native, sample, check_input, unchanged, all_offers, row, original)
        except Exception as exc:
            if token:
                journal.mark_uncertain(token, '红藤出售待核：'+type(exc).__name__)
            raise
        # 原弹层仍在，不再点知情者格。补点前复核原商品和槽位。
        journal.assert_clear()
        if attempt == 0 and source(*sample()) != row:
            return _skip_sale(task, native, sample, check_input, unchanged, all_offers, row, original)
    return _skip_sale(task, native, sample, check_input, unchanged, all_offers, row, original, '出售两次都没点上，这次不卖')
