"""红藤试验换卡。只负责当前局、已核验来源的知情者；不接账户资源。"""
from dataclasses import dataclass
from difflib import SequenceMatcher
import re

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.vine_engine import market
from src.daily_flow.modules.vine_shop_goods import stock

# 左侧列表及弹层布局参考 silverpalace-auto/es_shop.py @ 4adeadae3c44
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
SALE_OPTION = 'E_s 自动出售知情者换卡'


@dataclass(frozen=True)
class Sale:
    point: tuple[int,int]
    refund: int


def _core(text):
    # 成长卡的实时数字会随打法变化，不把数字差当成两种卡。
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


def read_sale(frame, task, row, card, held, expected):
    if getattr(frame,'shape',())[:2] != (1080,1920):
        return None
    boxes = task.ocr(frame=frame[:, :, :3], x=482/1920, y=(row-27)/1080,
                     to_x=545/1920, to_y=(row+27)/1080, threshold=.86)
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
    if digits not in (str(expected),'+'+str(expected)):
        return None
    return Sale((cx,cy),expected)


def execute_sale(task,native,lease,journal,read,guard,*,offer,index,held,all_offers,shop,clues,refund):
    """只开一个已核验格。售价与文字多帧一致才允许一次写入。"""
    capacity, before = offer.capacity, offer.clues
    if (type(index) is not int or not 0 <= index < len(held)
            or not 1 <= refund <= 9 or capacity != len(held) or capacity > 6):
        return None
    card = held[index]
    stock_before = capacity,capacity
    def enabled():
        from src.daily_flow.modules.vine_plan import ES_POLICY, POLICY_OPTION
        return (task.config.get(SALE_OPTION) is True
                and task.config.get('使用秘密线索升级牌型') is True
                and task.config.get(POLICY_OPTION) == ES_POLICY)
    def check():
        lease.assert_valid()
        guard()
    def check_input():
        check()
        if not enabled():
            raise RuntimeError('红藤自动卖卡已关闭')
    def sample():
        check()
        return read()
    def source():
        frame,hit=sample()
        if not shop(frame,hit) or stock(frame,task,'white') != stock_before or clues(frame,task)!=before:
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
    row=source()
    if row is None or source()!=row:
        return None
    def open_guard():
        check_input()
        if getattr(native,'point',None) is not None and source()!=row:
            raise RuntimeError('知情者槽位、余额或替换商品已变化')
    native.click_client('vine_inspect_knower',(340,row),open_guard)
    task.sleep(.35)
    def proposal():
        frame,hit=sample()
        if stock(frame,task,'white')!=stock_before or clues(frame,task)!=before:
            return None
        return read_sale(frame,task,row,card,held,refund)
    proposed=proposal()
    if proposed is None or proposal()!=proposed:
        raise RuntimeError('出售弹层的名称、效果或售价未复核，未出售')
    plan=ActionPlan('vine','shop_sell','shop','vine_sell',
                    f"出售{card['name']}；库存 {capacity} → {capacity-1}，线索 {before} → {before+refund}",
                    mutating=True)
    token=None
    def sale_guard():
        nonlocal token
        check_input()
        if getattr(native,'point',None) is None:
            return
        if proposal()!=proposed:
            raise RuntimeError('出售目标最后复核不符，未出售')
        check_input()
        token=journal.begin(plan)
        if not token:
            raise RuntimeError('无法记录出售，未提交')
    try:
        native.click_client('vine_sell',proposed.point,sale_guard)
        if not token:
            raise RuntimeError('出售派发边界未记录')
        hits=0
        for _ in range(15):
            task.sleep(.20)
            frame,hit=sample()
            paid=shop(frame,hit) and stock(frame,task,'white')==(capacity-1,capacity) and clues(frame,task)==before+refund
            hits=hits+1 if paid else 0
            if hits==2:
                journal.confirm(token,plan.expected_effect)
                return before+refund
        raise RuntimeError('未确认库存和退款')
    except Exception as exc:
        if token:
            journal.mark_uncertain(token,'红藤出售待核：'+type(exc).__name__)
        raise
