"""红藤桌边服务。只用已核验的本局秘密线索逐笔购买和更换商品。"""
from collections import Counter
from dataclasses import dataclass, replace
import re
from unicodedata import normalize

from src.daily_flow.contracts import ActionPlan
from src.daily_flow.modules.vine_prompt import Line, lettering_confirmed
from src.daily_flow.modules.vine_recog import template_image
from src.daily_flow.modules.vine_rules import VALUES
from src.daily_flow.modules import vine_wait
from src.daily_flow.modules.vine_wait import shop_frames
# 保留从 vine_shop 导入的商品类型和页面判断。
from src.daily_flow.modules.vine_shop_goods import (
    REFRESH_TEXT, SLOTS, TITLE, Offer, buy_button, shop_page, shop_ready as _shop, stock,
    _category, buy_price,
    full_notice as _full_notice, owned_count as _owned_count, read_offers as _extra_offers,
)
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.vine_engine.market import LAGER
from src.daily_flow.window_retry import WindowTemporarilyBlocked

OPTION = '使用秘密线索升级牌型'
REFRESH_OPTION = '自动更换商品'
COST = 3
# 只接受录像中能核对升级前后等级及分值的品种。
UPGRADES = (
    ('flush', '同心拉格', '同族', 15, 3),
    ('four', '四彩拉格', '四家族', 40, 4),
    ('straight_flush', '完美拉格', '族中秘闻', 40, 5),
)
NEEDS = tuple('vine_shop_'+key for key in (
    'ledger', 'cost3', 'buy', 'empty', *(row[0] for row in UPGRADES)))
# 空格的底板半透明，背后有亮金属时整块得分同样下降，字不变。范围和中心按左上格写，其他格平移。
EMPTY = Line('暂无道具', ('shop_empty', (639, 343), (116, 107, 3)), (102, 115), ((27, 39), (42, 55), (56, 69), (72, 84)),
             (640, 430, 760, 476), (694, 451), 0, .70, ())


def _clues(frame, task):
    words = _read(frame, task, 331, 39, 410, 94)
    if len(words) == 1 and re.fullmatch('[0-9]{1,3}', words[0]):
        return int(words[0])


def _lit(frame, point):
    # 模板在整体变暗时仍能命中。和关卡页的黑底亮字一样，再看按钮文字有没有亮起。
    x, y = point
    # 720p 模糊后放大的「购买」模板仍有 40 多个亮点。
    return (frame[y-15:y+15, x-28:x+28, :3].min(axis=2) > 165).sum() >= 40


def _all_offers(frame, task, hit, *, include_full=False):
    if frame is None or frame.shape[:2] != (1080, 1920) or not _shop(frame, hit, task):
        return ()
    clues = _clues(frame, task)
    if clues is None or clues <= 0:
        return ()
    offers = []
    for key, name, kind, base, multiplier in UPGRADES:
        if clues < COST:
            break
        for x, y in SLOTS:
            if not hit('vine_shop_'+key, 582+x, 270+y, 941+x, 370+y):
                continue
            price = hit('vine_shop_cost3', 786+x, 450+y, 855+x, 500+y)
            buy = buy_button(frame, hit, x, y)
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
                and 1 <= offer.price <= clues and offer.clues == clues
                and offer.category in ('upgrade', 'white', 'red')
                and all(offer.slot != old.slot for old in offers)):
            offers.append(offer)
    if include_full:
        return tuple(offers)
    if offers and _extra_prompt(frame, task):
        return ()
    return tuple(o for o in offers if _lit(frame, o.point))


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


def _confirmation(frame, task):
    centre = ''.join(_read(frame, task, 660, 366, 1260, 750))
    return re.search('是否|确认|确定|取消|空闲行程|古董币', centre)


def _extra_prompt(frame, task):
    if _confirmation(frame, task):
        return True
    # 左侧知情者的出售弹层可能没有遮住货架标题。
    return any(word in ('出售', '卖出') for word in _read(frame, task, 470, 218, 558, 615))


def _shelf(frame, task, hit):
    """按格读商品名，空格是 ''，有购买按钮但名字没读出来是 None。位置对不上就整架不认。"""
    shelf = _read_shelf(frame, task, hit, None)
    if shelf:
        return shelf[0]


def _read_shelf(frame, task, hit, remaining):
    """扣款后另记商品边框和替代按钮的标价。名字偶尔漏读，仍能对照同一格的边框。"""
    names = []
    marks = {}
    for x, y in SLOTS:
        buy = buy_button(frame, hit, x, y)
        if _empty(frame, hit, x, y):
            if buy:
                return None
            names.append('')
            continue
        if buy and (abs(buy[0]-894-x) > 12 or abs(buy[1]-475-y) > 9):
            return None
        if remaining is not None:
            category = _category(frame, x, y)
            price = None if buy else buy_price(frame, task, x, y)
            if not buy and (not category or price is None or price <= remaining):
                return None
            if category:
                marks[x, y] = category, price
        elif not buy:
            return None
        label = _read(frame, task, 590+x, 286+y, 793+x, 329+y)
        names.append(label[0] if len(label) == 1 and re.fullmatch(r'[\u4e00-\u9fff]{2,9}', label[0]) else None)
    return tuple(names), marks


def _new_goods(old, previous, current):
    """连续两帧读到的货比原来多。空格补货可以同名，单纯换位或商品消失不算。"""
    first, marks = previous
    names, now = current
    if marks != now or (first != names and not _same_shelf(first, names)):
        return False
    if names.count('') < old.count('') and any(
            before == '' and a == b and slot in marks for slot, before, a, b in zip(SLOTS, old, first, names)):
        return True
    # 原来没读出名字的几格，可能就是现在读到的货换了位置。多出来的件数超过这几格，才一定有新货。
    seen = Counter(a for a, b in zip(first, names) if a and a == b)
    return (seen - Counter(old)).total() > old.count(None)


def _same_shelf(a, b):
    """名字漏读时至少要有一格读到同名商品。有货但没读到名字，不能当成空格。"""
    return (all(x == y or (None in (x, y) and '' not in (x, y)) for x, y in zip(a, b))
            and (any(x and x == y for x, y in zip(a, b)) or a == b and None not in a))


@dataclass(frozen=True)
class Refresh:
    clues: int
    price: int
    point: tuple[int, int]
    names: tuple[str, ...]
    held: tuple[int, int] | None


def _refresh_view(frame, task, hit):
    import cv2
    if frame is None or frame.shape[:2] != (1080, 1920) or not _shop(frame, hit, task):
        return None
    point = hit('vine_refresh', 612, 902, 866, 1020, threshold=.80)
    if not point or abs(point[0]-747) > 6 or abs(point[1]-968) > 5 or not _lit(frame, point):
        return None
    # 更换按钮里的小红本比余额旁的小一号。两处都得是秘密线索。
    icon = template_image('shop_ledger', (298, 40), (47, 41, 3))
    if icon is None:
        return None
    icon = cv2.resize(icon, (34, 39), interpolation=cv2.INTER_AREA)
    area = frame[946:990, 576:616, :3]
    score = cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED).max()
    if not score >= .88:
        return None
    clues = _clues(frame, task)
    # 整段读到按钮文字，不能只截第一位数字。两段文字的识别顺序会变。
    label = sorted(_read(frame, task, *REFRESH_TEXT))
    # 鼠标移上去按钮会变亮，标价旁边的竖线也会读出来。
    price = re.fullmatch(r'([0-9])[|｜]?', label[0]) if len(label) == 2 and label[1] == '更换' else None
    if clues is None or not price or clues < int(price[1]):
        return None
    if _extra_prompt(frame, task):
        raise RuntimeError('出现额外确认提示')
    names = _shelf(frame, task, hit)
    if names is not None:
        return Refresh(clues, int(price[1]), point, names, stock(frame, task, 'white'))


class RefreshChanged(RuntimeError):
    """移到「更换」上再看，商品、标价或余额和刚才不一样，没有点。"""


_MISSED = object()  # 只代表刚才这一笔已核实没点上
# 释放左键后短停，待界面处理完点击再将指针移到货架间空白处。
LEAVE_BUTTON_DELAY = .05


def _leave_button(task, native, guard):
    # 两列货架中间是空白。点击已发，移开时被挡或关掉更换也要继续核对这笔交易。
    if hasattr(native, 'center_cursor'):
        try:
            guard()
            task.sleep(LEAVE_BUTTON_DELAY)
            guard()
            native.center_cursor(0, guard)
        except (WindowTemporarilyBlocked, RefreshChanged):
            return False
    return True


def _refresh(task, native, journal, sample, check, view):
    """悬停后复读，留记录再点一次。只认新商品和精确扣款同时稳定的两帧。复读对不上就不点，返回 None。"""
    expected = view.clues - view.price
    plan = ActionPlan('vine', 'shop_refresh', 'shop', 'vine_refresh',
                      f'更换商品，秘密线索 {view.clues} → {expected}', mutating=True)
    token = None

    def check_options():
        check()
        if task.config.get(OPTION) is not True:
            raise RuntimeError('已关闭秘密线索升级')
        if task.config.get(REFRESH_OPTION) is not True:
            raise RefreshChanged

    def input_guard():
        nonlocal token
        check_options()
        if native.point is None:
            return
        frame, hit = sample()
        now = _refresh_view(frame, task, hit)
        if now is None or replace(now, names=view.names) != view or not _same_shelf(now.names, view.names):
            raise RefreshChanged
        check_options()
        if not token:
            token = journal.begin(plan)
            if not token:
                raise RuntimeError('无法记录更换商品，未提交')

    try:
        native.click_client('vine_refresh', view.point, input_guard)
        if not token:
            raise RuntimeError('无法记录更换商品，未提交')
        clicked = vine_wait.monotonic()
        moved = _leave_button(task, native, check_options)
        previous = None
        same = moved and view.held is not None and None not in view.names
        for frame, hit, long_enough in shop_frames(task, sample, since=clicked):
            if frame is None or frame.shape[:2] != (1080, 1920) or not _shop(frame, hit, task):
                previous = None  # 换货时货架会淡出再淡入
                same = False
                continue
            if _extra_prompt(frame, task):
                raise RuntimeError('出现额外确认提示')
            # 红色的「-5」可能被读成 5，恰好等于余额。避开左侧红账本，等飘字消失。
            b, g, r = frame[39:94, 339:410, :3].astype('int16').transpose(2, 0, 1)
            clues = None if ((r-g > 35) & (r-b > 35)).any() else _clues(frame, task)
            same = same and clues == view.clues and _refresh_view(frame, task, hit) == view
            if same and long_enough:
                check()
                journal.confirm(token, '更换未生效，秘密线索、库存、标价和整架商品未变')
                return _MISSED
            shelf = _read_shelf(frame, task, hit, expected) if clues == expected else None
            if shelf and previous and _new_goods(view.names, previous, shelf):
                check()
                journal.confirm(token, plan.expected_effect+'，已见新商品')
                return expected
            previous = shelf
        raise RuntimeError('更换商品后未确认新商品和秘密线索扣款')
    except RefreshChanged:
        return None
    except Exception as error:
        if token:
            journal.mark_uncertain(token, '更换商品待核验：'+type(error).__name__)
        raise


def _buy_one(task, native, lease, journal, read, guard, offer, refusal_baseline,
             full_baseline=False, levels=None, held=None):
    """每笔独立记账。成交、明确拒购和没点上分开返回。"""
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
    estimate = None
    if offer.category == 'upgrade' and LAGER.get(offer.name) == (offer.kind, *offer.delta):
        # 中途接手时已知分值可能偏低，先加上这次增量，下次读全动画再按实际分值校正。
        base, mult = (levels or {}).get(offer.kind, VALUES[offer.kind])
        estimate = base + offer.delta[0], mult + offer.delta[1]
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
        clicked = vine_wait.monotonic()
        moved = _leave_button(task, native, input_guard)
        old = None
        confirmed = None
        settled = False
        refused = ''
        rejected_settled = False
        debit_seen = False
        # 知情者、印章的库存随商品一起读。升级另外核对左栏知情者数量和上限。
        same = moved and (held is not None if offer.category == 'upgrade' else offer.owned is not None)
        for frame, hit, long_enough in shop_frames(task, sample, interval=.06, since=clicked):
            if frame is None:
                same = settled = rejected_settled = False
                continue
            if frame.shape[:2] != (1080, 1920):
                raise RuntimeError('升级期间窗口画面无效')
            clues = _clues(frame, task)
            debit_seen = debit_seen or (clues is not None and clues != offer.clues)
            notice = hit('vine_notice', 870, 355, 1050, 469, threshold=.86)
            if notice:
                same = False
                settled = False
                refused = refused or refusal(frame)
                if not refused:
                    raise RuntimeError('出现额外确认提示')
                rejected_settled = False
                # 只等提示自行消失。未观察过的弹窗不猜确认或关闭坐标。
                continue
            if not _shop(frame, hit, task):
                same = False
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
            # 任一帧读不清或有变化，之后只等成交回执，不能重新计时补点。
            same = (same and not empty and clues == offer.clues and not refused
                    and offer in _all_offers(frame, task, hit)
                    and (offer.category != 'upgrade' or stock(frame, task, 'white') == held
                         and _banner(frame, task, offer) is None))
            if same and long_enough:
                check()
                journal.confirm(token, f'{offer.name or offer.kind}未买入，秘密线索、库存和商品未变')
                return _MISSED, {}
            available = empty and not buy_button(frame, hit, x, y)
            if offer.category in ('white', 'red'):
                owned = _owned_count(frame, task, offer.category)
                confirmed = (owned if type(offer.owned) is int and type(owned) is int
                             and owned == offer.owned + 1 else None)
                available = available and confirmed is not None
            elif not empty and confirmed and clues == expected:
                # 同槽仍有商品时，必须看到本次完整的升级变化。
                if clues < offer.price:
                    # 红价会被可买列表过滤。按付款前的预算只比对原商品，不交给选购策略。
                    available = any(offer.matches(item) for item in _extra_offers(frame, task, hit, offer.clues))
                else:
                    available = any(replace(offer, clues=expected).matches(candidate)
                                    for candidate in _all_offers(frame, task, hit))
            # 商品已消失且余额精确扣减，双帧可独立确认成交。
            if not available or clues != expected or refused:
                settled = False
                continue
            if settled:
                check()
                evidence = f'核验结果 {confirmed}' if confirmed else '原商品格已空，未读全升级分值'
                journal.confirm(token, f'{plan.expected_effect}，{evidence}')
                if offer.effect == 'hand_limit':
                    task.vine_hand_count = 9
                values = confirmed or estimate
                return True, {offer.kind: values} if offer.category == 'upgrade' and values else {}
            settled = True
        raise RuntimeError('缺少牌型升级、空槽或秘密线索差额回执')
    except Exception as error:
        journal.mark_uncertain(token, '红藤升级待核验：'+type(error).__name__)
        raise VineShopUncertain('红藤升级结果不明，已停止并保留记录，不重试') from error


def handle_shop(task, native, lease, journal, read, guard, *, strategy=None, levels=None, on_verified=lambda: None):
    """用本次入店线索连续购买，逐笔确认后累积分值，满级商品本店不再提交。每笔核验后调用 on_verified。"""
    updated = {}
    levels = getattr(strategy, 'latest_levels', levels)
    if levels is None:
        levels = {}
    blocked = set()
    limit = None
    expected_balance = None

    def check():
        lease.assert_valid()
        guard()

    def sample():
        check()
        frame, hit = read()
        check()
        return frame, hit

    def buy(frame, offer, baseline, *, replacement=False):
        held = stock(frame, task, 'white') if offer.category == 'upgrade' else None
        result = _buy_one(task, native, lease, journal, read, guard, offer, baseline, False, levels, held)
        if result[0] is not _MISSED:
            return result
        journal.assert_clear()
        for scan in range(2):
            if scan:
                task.sleep(.20)
            frame, hit = sample()
            if task.config.get(OPTION) is not True:
                return _MISSED, {}
            if replacement:
                current = next((o for o in _all_offers(frame, task, hit) if offer.matches(o)), None)
            else:
                current = _offer(frame, task, hit, blocked, strategy)
            if current != offer:
                return _MISSED, {}
            if offer.category == 'upgrade':
                if stock(frame, task, 'white') != held or _refusal_texts(frame, task) != baseline:
                    return _MISSED, {}
            elif _full_notice(frame, task, offer.category):
                return _MISSED, {}
        return _buy_one(task, native, lease, journal, read, guard, offer, baseline, False, levels, held)

    retries = getattr(task, 'vine_retry', {}).get('红藤重新识别次数', 3)
    if type(retries) is not int or not 1 <= retries <= 5:
        retries = 3
    attempts = 0
    purchases = 0
    refreshes = getattr(strategy, 'refreshes', 0)
    tried_sale = getattr(strategy, 'sold', False)
    if getattr(strategy, 'hold', False):
        return updated
    while task.config.get(OPTION) is True:
        journal.assert_clear()
        if limit is not None and attempts >= limit:
            return updated
        # 动画刚结束时商品、价格和余额可能分帧出现。只重读，不补发购买。
        candidate = None
        seen_offer = False
        for scan in range(2 + retries):
            if scan:
                task.sleep(.20)
            frame, hit = sample()
            if task.config.get(OPTION) is not True:
                return updated
            offer = _offer(frame, task, hit, blocked, strategy)
            # 刚买完时，下一件的按钮可能还暗着。不能当成无货去花线索更换。
            if purchases and not offer and any(
                    (item.kind, item.slot) not in blocked and not _lit(frame, item.point)
                    for item in _all_offers(frame, task, hit, include_full=True)):
                candidate = None
                for frame, hit, _ in shop_frames(task, sample):
                    if task.config.get(OPTION) is not True:
                        return updated
                    offer = _offer(frame, task, hit, blocked, strategy)
                    if offer:
                        break
                else:
                    return updated
            seen_offer = seen_offer or offer is not None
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
                options = _all_offers(frame,task,hit,include_full=True)
                before_policy = getattr(strategy, 'policy', None)
                if hasattr(strategy, 'last_sale_policy'):
                    strategy.last_sale_policy = None
                pair = strategy.sell_pair(options)
                if pair:
                    plan_policy = getattr(strategy, 'last_sale_policy', None) or before_policy
                    if before_policy is not None and (
                            getattr(strategy, 'policy', None) != before_policy
                            or plan_policy != before_policy):
                        return updated
                    wanted,index,refund=pair
                    if expected_balance is not None and wanted.clues != expected_balance:
                        return updated
                    tried_sale = True
                    balance=execute_sale(task,native,lease,journal,read,guard,offer=wanted,index=index,
                                         held=strategy.knowers,all_offers=_all_offers,
                                         shop=lambda frame, hit: _shop(frame, hit, task) and not _confirmation(frame, task),
                                         clues=_clues,refund=refund,
                                         strategy=strategy,plan_policy=plan_policy)
                    if balance is not None:
                        strategy.knowers.pop(index)
                        strategy.sold = True
                        strategy.stock = wanted.owned-1, wanted.capacity
                        strategy.money=expected_balance=balance
                        on_verified()
                        frame,hit=sample()
                        wanted=replace(wanted,clues=balance,owned=wanted.owned-1)
                        found=next((o for o in _all_offers(frame,task,hit) if wanted.matches(o)),None)
                        if not found:
                            raise RuntimeError('已核验出售，替换商品变更，未购买')
                        bought, values = buy(frame, found, set(), replacement=True)
                        if bought is _MISSED:
                            blocked.add((found.kind, found.slot))
                            continue
                        if not bought:
                            raise RuntimeError('已核验出售，未核验替换商品买入')
                        strategy.bought(found)
                        on_verified()
                        updated.update(values)
                        expected_balance=balance-found.price
                        purchases+=1
                        continue
                    # 没有出售，只复查原货架，既不重复开格也不花线索换货。
                    expected_balance = wanted.clues
                    refreshes = 2
                    continue
            if (task.config.get(REFRESH_OPTION) is True and not seen_offer and refreshes < 2 and frame is not None
                    and strategy is not None and strategy.refresh_rounds()[0]):
                view = _refresh_view(frame, task, hit)
                if (view and expected_balance in (None, view.clues)
                        and strategy.should_refresh(view.clues, view.price, refreshes)):
                    balance = _refresh(task, native, journal, sample, check, view)
                    if balance is _MISSED:
                        journal.assert_clear()
                        frame, hit = sample()
                        if (_refresh_view(frame, task, hit) == view
                                and strategy.should_refresh(view.clues, view.price, refreshes)):
                            balance = _refresh(task, native, journal, sample, check, view)
                    if balance is None or balance is _MISSED:
                        refreshes = 2  # 这家店不再更换，接着打牌
                        continue
                    expected_balance = balance
                    strategy.money = expected_balance
                    refreshes += 1
                    strategy.refreshes = refreshes
                    on_verified()
                    task.info_set('更换商品', f'已核验第 {refreshes} 次，花费 {view.price}，剩余 {expected_balance} 枚本局线索')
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
        bought, values = buy(frame, offer, refusal_baseline)
        attempts += 1
        if bought is True:
            if strategy is not None:
                strategy.bought(offer)
            levels.update(values)
            on_verified()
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
