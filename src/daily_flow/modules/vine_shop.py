"""红藤桌边服务。只用已核验的本局秘密线索逐笔购买，不刷新。"""
from dataclasses import dataclass, replace
import re
from unicodedata import normalize

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.modules.vine_prompt import Line, lettering_confirmed
from src.daily_flow.ocr import read_region_words as _read

OPTION = '使用秘密线索升级牌型'
COST = 3
# 只接受录像中能核对升级前后等级及分值的品种。
UPGRADES = (
    ('flush', '同心拉格', '同族', 15, 3),
    ('four', '四彩拉格', '四家族', 40, 4),
    ('straight_flush', '完美拉格', '族中秘闻', 40, 5),
)
NEEDS = tuple('vine_shop_'+key for key in (
    'ledger', 'cost3', 'buy', 'empty', *(row[0] for row in UPGRADES)))
# 标题下面的深红徽记有镂空又半透明，亮房间的墙会透上来，整块得分随之下降，字不变（#336）。
# 两个按钮仍按原门槛认，所以标题不设整块下限，也不复读文字。
TITLE = Line('桌边服务', ('shop', (421, 225), (52, 168, 3)), (4, 44), ((11, 50), (49, 88), (88, 126), (126, 164)),
             (342, 192, 677, 298), (508, 249), 0, .70, ())
# 空格的底板半透明，背后有亮金属时整块得分同样下降，字不变。范围和中心按左上格写，其他格平移。
EMPTY = Line('暂无道具', ('shop_empty', (639, 343), (116, 107, 3)), (102, 115), ((27, 39), (42, 55), (56, 69), (72, 84)),
             (640, 430, 760, 476), (694, 451), 0, .70, ())


@dataclass(frozen=True)
class Offer:
    kind: str
    delta: tuple[int, int]
    clues: int
    slot: tuple[int, int]
    point: tuple[int, int]
    price: int = 3
    category: str = 'upgrade'
    name: str = ''
    owned: int | None = None
    effect: str = ''
    description: str = ''
    capacity: int | None = None

    def matches(self, other):
        # 悬停、缩放会让按钮检测中心略移。按格位、商品、价格和库存复核。
        return other is not None and replace(other, point=self.point) == self


def _extra_offers(frame, task, hit, clues, *, include_full=False):
    from src.daily_flow.modules.vine_shop_goods import read_offers
    return read_offers(frame, task, hit, clues, include_full=include_full)


def _owned_count(frame, task, category):
    from src.daily_flow.modules.vine_shop_goods import owned_count
    return owned_count(frame, task, category)


def _full_notice(frame, task, category):
    from src.daily_flow.modules.vine_shop_goods import full_notice
    return full_notice(frame, task, category)


def shop_page(frame, hit):
    """「桌边服务」页：标题、刷新和下一回合都在时，返回「下一回合」的位置。牌局循环和购物都问这里。

    标题整块达到原门槛就认，不够时逐字比笔画。"""
    return (hit('vine_refresh', 612, 902, 866, 1020, threshold=.80)
            and (hit('vine_shop', *TITLE.region) or lettering_confirmed(frame, TITLE))
            and hit('vine_next', 1060, 901, 1335, 1037, threshold=.80))


def _shop(frame, hit):
    return (shop_page(frame, hit) and hit('vine_shop_ledger', 279, 15, 355, 104)
            and not hit('vine_notice', 870, 355, 1050, 469, threshold=.86))


def _clues(frame, task):
    words = _read(frame, task, 331, 39, 410, 94)
    if len(words) == 1 and re.fullmatch('[0-9]{1,3}', words[0]):
        return int(words[0])


def _all_offers(frame, task, hit, *, include_full=False):
    if frame is None or frame.shape[:2] != (1080, 1920) or not _shop(frame, hit):
        return ()
    clues = _clues(frame, task)
    if clues is None or clues <= 0:
        return ()
    offers = []
    for key, name, kind, base, multiplier in UPGRADES:
        if clues < COST:
            break
        for x, y in ((0, 0), (540, 0), (0, 222), (540, 222)):
            if not hit('vine_shop_'+key, 582+x, 270+y, 941+x, 370+y):
                continue
            price = hit('vine_shop_cost3', 786+x, 450+y, 855+x, 500+y)
            buy = hit('vine_shop_buy', 851+x, 450+y, 938+x, 500+y)
            if not (price and buy and abs(buy[0]-894-x) <= 5 and abs(buy[1]-475-y) <= 5
                    and abs(price[1]-buy[1]) <= 3 and 66 <= buy[0]-price[0] <= 76):
                continue
            if not re.fullmatch(r'3\|?购买', ''.join(_read(frame, task, 821+x, 460+y, 937+x, 496+y))):
                continue
            label = _read(frame, task, 589+x, 285+y, 945+x, 376+y)
            if label != (name, f'提升{kind}等级,+{base}传闻+{multiplier}可信度'):
                continue
            offers.append(Offer(kind, (base, multiplier), clues, (x, y), buy,
                                name=name, description=label[1]))
    for offer in _extra_offers(frame, task, hit, clues, include_full=include_full):
        if (isinstance(offer, Offer) and type(offer.price) is int
                and 1 <= offer.price <= min(9, clues) and offer.clues == clues
                and offer.category in ('upgrade', 'white', 'red')
                and all(offer.slot != old.slot for old in offers)):
            offers.append(offer)
    return tuple(offers)


def _offer(frame, task, hit, blocked=(), strategy=None):
    available = [offer for offer in _all_offers(frame, task, hit)
                 if (offer.kind, offer.slot) not in blocked]
    if strategy is not None:
        return strategy.prefer(available)
    return next(iter(available), None)


def _banner(frame, task, offer):
    words = _read(frame, task, 785, 236, 1148, 338)
    if len(words) != 3:
        return None
    from src.daily_flow.modules.vine_rules import VALUES
    title = re.fullmatch(r'(.+?)([1-9][0-9]?)级', words[0])
    if title and title[1] in VALUES and title[1] != offer.kind:
        raise RuntimeError('升级动画与所选牌型不一致')
    level = re.fullmatch(offer.kind+r'([1-9][0-9]?)级', words[0])
    if level and all(re.fullmatch('[0-9]{1,4}', w) for w in words[1:]):
        return int(level[1]), int(words[1]), int(words[2])


def _refusal_texts(frame, task):
    """识别明确拒购语义，不能把余额不变、普通提示或询问当作拒购回执。

    不依赖未知弹窗坐标；只在本次购买后读取。通用文案仍需真实买满画面验证。
    """
    ocr = getattr(task, 'ocr', None)
    if not callable(ocr):
        return set()
    words = ocr(frame=frame, threshold=.80, log=False, screenshot=False)
    result = set()
    for word in words or ():
        name = getattr(word, 'name', None)
        if not isinstance(name, str):
            continue
        text = ''.join(normalize('NFKC', name).split())
        if any(w in text for w in ('是否', '确认', '?', '未达', '尚未')):
            continue
        if re.search(r'(?:无法购买|不能购买|不可购买|已售罄|'
                     r'(?:购买次数|升级次数|等级)(?:已)?(?:达到|达|至)(?:最大|最高)?上限|'
                     r'(?:已达到|已达)(?:最大|最高)等级|等级已满)', text):
            result.add(text)
    return result


def _refusal(frame, task, baseline=()):
    return next(iter(sorted(_refusal_texts(frame, task).difference(baseline))), '')


class VineShopUncertain(RuntimeError):
    """局内商店交易已发或回执不明，不允许重买。"""


def _empty(frame, hit, x, y):
    if hit('vine_shop_empty', 592+x, 300+y, 808+x, 491+y, threshold=.78):
        return True
    left, top, right, bottom = EMPTY.region
    return lettering_confirmed(frame, replace(EMPTY, region=(left+x, top+y, right+x, bottom+y),
                                              centre=(EMPTY.centre[0]+x, EMPTY.centre[1]+y)))


def _buy_one(task, native, lease, journal, read, guard, offer, refusal_baseline,
             full_baseline=False):
    """每笔独立记账，返回是否升级及已核验分值；明确拒购返回 False。"""
    def check():
        lease.assert_valid()
        guard()

    def sample():
        check()
        frame, hit = read()
        check()
        return frame, hit

    def refusal(frame):
        if offer.category == 'upgrade':
            return _refusal(frame, task, refusal_baseline)
        return ('库存已满' if not full_baseline and
                _full_notice(frame, task, offer.category) else '')

    check()
    expected = offer.clues-offer.price
    plan = ActionPlan('vine', 'shop_upgrade', 'shop', 'vine_upgrade',
                      f'{offer.name or offer.kind}，秘密线索 {offer.clues} → {expected}', mutating=True)
    token = journal.begin(plan)
    if not token:
        raise RuntimeError('红藤升级记录缺失，未提交')

    def input_guard():
        check()
        if task.config.get(OPTION) is not True:
            raise RuntimeError('已关闭秘密线索升级')

    try:
        input_guard()
        native.click_client('vine_upgrade', offer.point, input_guard)
        old = None
        confirmed = None
        settled = False
        refused = ''
        rejected_settled = False
        debit_seen = False
        for _ in range(60):
            task.sleep(.06)
            frame, hit = sample()
            if frame is None or frame.shape[:2] != (1080, 1920):
                raise RuntimeError('升级期间窗口画面无效')
            clues = _clues(frame, task)
            debit_seen = debit_seen or (clues is not None and clues != offer.clues)
            notice = hit('vine_notice', 870, 355, 1050, 469, threshold=.86)
            if notice:
                settled = False
                refused = refused or refusal(frame)
                if not refused:
                    raise RuntimeError('出现额外确认提示')
                rejected_settled = False
                # 只等提示自行消失。未观察过的弹窗不猜确认或关闭坐标。
                continue
            if not _shop(frame, hit):
                settled = False
                rejected_settled = False
                value = _banner(frame, task, offer) if offer.category == 'upgrade' else None
                if value is None:
                    continue
                if old is None:
                    old = value
                # 不能把已有的二级数值当成本次升级结果，必须亲眼读到等级和两个增量。
                if value == (old[0]+1, old[1]+offer.delta[0], old[2]+offer.delta[1]):
                    confirmed = value[1:]
                continue
            # 有明确扣款时优先核对商品格，避免整帧 OCR 拖慢后续购买。
            current_refusal = refusal(frame) if old is None and not debit_seen else ''
            refused = refused or current_refusal
            if refused and old is None and not debit_seen:
                # 拒购提示后回到同一商品且余额未动，连续两帧核对后才结束记录。
                same_product = any(offer.matches(replace(candidate, owned=offer.owned))
                                   for candidate in _all_offers(frame, task, hit, include_full=True))
                rejected = not current_refusal and same_product
                if rejected and rejected_settled:
                    check()
                    journal.confirm(token, f'购买被拒绝：{refused}；秘密线索仍为 {offer.clues}，商品未变')
                    info = getattr(task, 'info_set', None)
                    if callable(info):
                        info('本局升级', f'{offer.kind} 已达上限或不可购买，继续其他商品')
                    return False, {}
                rejected_settled = rejected
                continue
            x, y = offer.slot
            empty = _empty(frame, hit, x, y)
            available = empty and not hit('vine_shop_buy', 851+x, 450+y, 938+x, 500+y)
            if offer.category in ('white', 'red'):
                owned = _owned_count(frame, task, offer.category)
                confirmed = (owned if type(offer.owned) is int and type(owned) is int
                             and owned == offer.owned + 1 else None)
                available = available and confirmed is not None
            elif not empty and confirmed and clues == expected:
                # 同槽仍有商品时，必须看到本次完整的升级变化。
                available = any(replace(offer, clues=expected).matches(candidate)
                                for candidate in _all_offers(frame, task, hit))
            # 商品已消失且余额精确扣减，双帧可独立确认成交。
            # 仅在确实读到升级动画前后数值时才更新估分。
            if not available or clues != expected or refused:
                settled = False
                continue
            if settled:
                check()
                evidence = f'核验结果 {confirmed}' if confirmed else '原商品格已空，未读全升级分值'
                journal.confirm(token, f'{plan.expected_effect}，{evidence}')
                if offer.effect == 'hand_limit':
                    task.vine_hand_count = 9
                return True, {offer.kind: confirmed} if offer.category == 'upgrade' and confirmed else {}
            settled = True
        raise RuntimeError('缺少牌型升级、空槽或秘密线索差额回执')
    except Exception as error:
        journal.mark_uncertain(token, '红藤升级待核验：'+type(error).__name__)
        raise VineShopUncertain('红藤升级结果不明，已停止并保留记录，不重试') from error


def handle_shop(task, native, lease, journal, read, guard, *, strategy=None, on_verified=lambda: None):
    """用本次入店线索连续购买，逐笔确认后累积分值，满级商品本店不再提交。每笔核验后调用 on_verified。"""
    updated = {}
    blocked = set()
    limit = None
    expected_balance = None

    def sample():
        lease.assert_valid()
        guard()
        frame, hit = read()
        lease.assert_valid()
        guard()
        return frame, hit

    retries = getattr(task, 'vine_retry', {}).get('红藤重新识别次数', 3)
    if type(retries) is not int or not 1 <= retries <= 5:
        retries = 3
    attempts = 0
    purchases = 0
    tried_sale = False
    while task.config.get(OPTION) is True:
        journal.assert_clear()
        if limit is not None and attempts >= limit:
            return updated
        # 动画刚结束时商品、价格和余额可能分帧出现。只重读，不补发购买。
        candidate = None
        for scan in range(2 + retries):
            if scan:
                task.sleep(.20)
            frame, hit = sample()
            if task.config.get(OPTION) is not True:
                return updated
            offer = _offer(frame, task, hit, blocked, strategy)
            if not offer or (expected_balance is not None and offer.clues != expected_balance):
                candidate = None
                continue
            if offer.matches(candidate):
                break
            candidate = offer
            refusal_baseline = _refusal_texts(frame, task) if offer.category == 'upgrade' else set()
            full_baseline = (offer.category != 'upgrade'
                             and _full_notice(frame, task, offer.category))
        else:
            from src.daily_flow.modules.vine_sale import SALE_OPTION, execute_sale
            if (not tried_sale and task.config.get(SALE_OPTION) is True and strategy is not None
                    and hasattr(strategy,'sell_pair')):
                tried_sale = True
                options = _all_offers(frame,task,hit,include_full=True)
                pair = strategy.sell_pair(options)
                if pair:
                    wanted,index,refund=pair
                    balance=execute_sale(task,native,lease,journal,read,guard,offer=wanted,index=index,
                                         held=strategy.knowers,all_offers=_all_offers,shop=_shop,
                                         clues=_clues,refund=refund)
                    if balance is not None:
                        on_verified()
                        strategy.knowers.pop(index)
                        strategy.money=expected_balance=balance
                        frame,hit=sample()
                        wanted=replace(wanted,clues=balance,owned=wanted.owned-1)
                        found=next((o for o in _all_offers(frame,task,hit) if wanted.matches(o)),None)
                        if not found:
                            raise RuntimeError('已核验出售，替换商品变更，未购买')
                        bought,values=_buy_one(task,native,lease,journal,read,guard,found,set(),False)
                        if not bought:
                            raise RuntimeError('已核验出售，未核验替换商品买入')
                        on_verified()
                        strategy.bought(found)
                        updated.update(values)
                        expected_balance=balance-found.price
                        purchases+=1
                        continue
            if callable(getattr(task, 'info_set', None)):
                task.info_set('购物结束', f'已核验 {purchases} 件，复查后未发现可确认购买的商品')
            return updated
        if limit is None:
            limit = offer.clues + 4
        if offer.category == 'upgrade':
            refusal_baseline.update(_refusal_texts(frame, task))
        else:
            full_baseline = full_baseline or _full_notice(frame, task, offer.category)
            if full_baseline:
                blocked.add((offer.kind, offer.slot))
                continue
        bought, values = _buy_one(task, native, lease, journal, read, guard,
                                  offer, refusal_baseline, full_baseline)
        attempts += 1
        if bought:
            on_verified()
            if strategy is not None:
                strategy.bought(offer)
                if hasattr(strategy, 'latest_levels'):
                    strategy.latest_levels.update(values)
            updated.update(values)
            expected_balance = offer.clues - offer.price
            purchases += 1
            info = getattr(task, 'info_set', None)
            if callable(info):
                info('本次购物', f'已核验 {purchases} 件，刚买入{offer.name or offer.kind}，剩余 {expected_balance} 枚本局线索')
            if expected_balance == 0:
                return updated
        else:
            blocked.add((offer.kind, offer.slot))
            expected_balance = offer.clues
    return updated
