"""补给房商店：用本局的入住招待券买东西。

只认当前这一页：标题「商店」、右上角余额、各行的牌名和价格。名字不在旅馆资料里、已售罄或买不起的都不碰。
任何一步认不准就离开，由旅馆流程直接去下一扇门。右上角余额旁的「+」不在任何点击位置里。"""
from dataclasses import dataclass
from unicodedata import normalize

from src.daily_flow.reconnect import monotonic
from src.daily_flow.modules import hotel_policy, hotel_strategy
from src.daily_flow.modules.hotel_catalog import exact_item

KINDS = ('催化剂', '礼宾卡', '纪念品')
TITLE, BALANCE = (100, 40, 270, 94), (1640, 38, 1722, 84)
SHELVES = (36, 122, 1384, 1000)              # 三行商品
NAME, PRICE = (1400, 138, 1650, 204), (1400, 888, 1870, 936)
BUY = (1580, 965, 1743, 1015)
BUY_POINT, CLOSE_POINT = (1662, 989), (960, 950)
SHORT = '不足'
MAX_BUYS = 12
VISIT_SECONDS = 90.
PAY_SECONDS = 10.    # 点了购买以后，最多等多久看结果


@dataclass(frozen=True)
class Item:
    kind: str
    name: str        # 旅馆资料里的名字
    price: int
    at: tuple        # 牌面中心
    sold: bool = False


def _words(frame, task, box, zoom=1):
    """(文字, 中心 x, 中心 y)。zoom 为放大倍数，小字才需要。"""
    import cv2
    x, y, r, b = box
    crop = frame[y:b, x:r, :3]
    if zoom != 1:
        crop = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
    out = []
    for w in task.ocr(frame=crop, threshold=.75, log=False, screenshot=False) or ():
        text = ''.join(normalize('NFKC', w.name).split())
        if text:
            out.append((text, x+(w.x+w.width/2)/zoom, y+(w.y+w.height/2)/zoom))
    return out


def _text(frame, task, box):
    return ''.join(w[0] for w in sorted(_words(frame, task, box, 2), key=lambda w: w[1]))


def _number(text):
    return int(text) if text.isdecimal() and len(text) <= 5 else None


def is_open(frame, task):
    return getattr(frame, 'shape', ())[:2] == (1080, 1920) and _text(frame, task, TITLE) in ('商店', '补给商店')


def balance(frame, task):
    """入住招待券余额；读不到（包括 0，单个 0 认不出）时为 None。"""
    return _number(_text(frame, task, BALANCE))


def shelves(frame, task):
    """货架上名字和价格都读得准的东西。每一行以行首标题定位，行数变了也跟着变。"""
    words = _words(frame, task, SHELVES)
    out = []
    for kind, _, top in [w for w in words if w[0] in KINDS and w[1] < 140]:
        names = [w for w in words if 184 <= w[2]-top <= 222]
        prices = [w for w in words if 226 <= w[2]-top <= 260]
        marks = [w for w in words if 112 <= w[2]-top <= 150 and '售罄' in w[0]]
        for text, x, _ in names:
            item = exact_item(kind, text)
            cost = [n for t, u, _ in prices if abs(u-x) <= 50 and (n := _number(t)) is not None]
            if item is not None and len(cost) == 1:
                out.append(Item(kind, item.name, cost[0], (round(x), round(top+100)),
                                any(abs(u-x) <= 50 for _, u, _ in marks)))
    return out


def _lit(frame):
    """购买按钮是金色的；买不起时是深灰。"""
    x, y, r, b = BUY
    return float(frame[y:b, x-90:x-20, :3].min(axis=2).mean()) > 110


def panel(frame, task):
    """右侧详情：(名字, 价格文字, 购买按钮是否亮着)。"""
    return _text(frame, task, NAME), _text(frame, task, PRICE), _lit(frame) and _text(frame, task, BUY) in ('购买', 'F购买')


def selected(frame, task, item):
    """右侧显示的就是这件，价格一致，而且买得起。"""
    name, price, lit = panel(frame, task)
    found = exact_item(item.kind, name)
    return bool(lit and found is not None and found.name == item.name and _number(price) == item.price)


def _score(item, profile):
    info = exact_item(item.kind, item.name)
    return {'催化剂': hotel_strategy.score_catalyst, '礼宾卡': hotel_strategy.score_privilege_card,
            '纪念品': hotel_strategy.score_curio}[item.kind](info, profile)


def ranked(items, task, *, extra_owned=()):
    """按三档策略与商店采购偏好排序：优先牌名置顶；其余优先买纪念品与礼宾卡；
    主控催化剂已满 3 槽且既非重塑也非熔铸的新主控催化剂跳过不买，把招待券留给礼宾卡和纪念品。"""
    from src.daily_flow.modules.hotel_catalog import CATALYSTS_BY_NAME, catalyst_t2_form, melt_partners
    config = getattr(task, 'config', None) or {}
    mode = config.get(hotel_policy.MODE, hotel_policy.OPTIONS[0])
    track = config.get(hotel_policy.TRACK, '通用')
    owned = (*getattr(task, '_hotel_owned', ()), *extra_owned)
    profile = hotel_strategy.build_profile(
        getattr(task, '_hotel_team', None),
        preferred_tags=getattr(task, '_hotel_preferred_tags', ()),
        picked_tags=getattr(task, '_hotel_picked_tags', ()),
        mode=mode,
        owned=owned,
        preferred_track=track,
    )
    wish = set(name for kind in KINDS for name in hotel_policy.priorities(task, kind))
    lead_full = len(profile.owned_lead_families) >= hotel_strategy.LEAD_CATALYST_SLOTS
    keyed = []
    for item in items:
        score = _score(item, profile)
        rank = 0 if item.name in wish else 1
        if rank != 0 and item.kind == '催化剂':
            info = CATALYSTS_BY_NAME.get(item.name)
            family = catalyst_t2_form(item.name)
            is_reshape = bool(info and info.tier == 1 and item.name in profile.owned)
            is_melt = any(p in profile.owned_t2 for p, _ in melt_partners(item.name))
            is_assist = bool(info and '协战' in info.tags)
            if lead_full and not is_assist and not is_reshape and not is_melt and family not in profile.owned_lead_families:
                continue  # 主控 3 槽已满，不花券买无关第 4 张新主控催化剂
            shop_bonus = 12.0 if (is_reshape or is_melt) else 0.0
        elif item.kind == '纪念品':
            shop_bonus = 32.0
        elif item.kind == '礼宾卡':
            shop_bonus = 26.0
        else:
            shop_bonus = 0.0
        if score > 0 or rank == 0:
            survival_rank = 0 if rank == 0 or hotel_strategy.prefers_survival(profile, item.kind, item.name) else 1
            keyed.append((rank, survival_rank, -(score + shop_bonus), item.price, item))
    return [entry[-1] for entry in sorted(keyed, key=lambda e: e[:4])]


def visit(task, look, click, note, *, kinds=KINDS, sleep=None, clock=monotonic):
    """已经打开商店。返回 (买到的名字, 离开的原因)。

    look() 给一张新画面；click(名称, 坐标或按键, 核对) 动手前会再看一张新画面，核对(画面) 为假就不点并返回 False。
    货架显示已售罄才算买到。购买点下去以后只等结果，不再点第二次；等不到就不再买东西。"""
    from src.daily_flow.modules.hotel_special import blank_overlay_action, catalyst_reforge_action
    sleep = sleep or task.sleep
    until = clock()+VISIT_SECONDS

    def wait(check, seconds):
        end = min(until, clock()+seconds)
        while True:
            found = check(look())
            if found or clock() >= end:
                return found
            sleep(.1)

    def press(name, point, still, done, seconds):
        """点一下等结果；画面还停在点之前的样子就补点，最多 3 次。只用于不花钱的点击。"""
        for _ in range(3):
            clicked = click(name, point, still)
            found = wait(done, seconds)
            if found or not clicked:
                return found
        return None

    def settle(name):
        """买完先弹获得页，催化剂还可能接着弹升级和重塑。都按掉，等货架上这件盖上「已售罄」。"""
        end, back = min(until, clock()+30.), None
        while clock() < end:
            frame = look()
            if is_open(frame, task):
                back = clock() if back is None else back
                if any(i.name == name and i.sold for i in shelves(frame, task)):
                    return True
                if clock()-back > 4.:
                    break
            elif blank_overlay_action(frame, task):
                back = None
                click('关闭', CLOSE_POINT, lambda now: bool(blank_overlay_action(now, task)))
                sleep(.5)
            elif catalyst_reforge_action(frame, task):
                back = None
                click('确认催化剂重塑', 'f', lambda now: bool(catalyst_reforge_action(now, task)))
                sleep(1.)
            sleep(.1)
        return False

    def page(frame):
        if not is_open(frame, task):
            return None
        items, coins = shelves(frame, task), balance(frame, task)
        return (items, coins) if items else None

    bought, tried = [], set()
    while clock() < until and len(bought) < MAX_BUYS:
        seen = wait(page, 3.)
        if not seen:
            return bought, '货架没读清'
        items, coins = seen
        if coins is None:
            return bought, '没读到余额，按没有招待券处理'
        choice = next((i for i in ranked(items, task, extra_owned=bought) if i.kind in kinds and not i.sold
                       and i.price <= coins and i.name not in tried), None)
        if choice is None:
            return bought, '剩下的买不起或不需要'
        tried.add(choice.name)
        shown = lambda frame: is_open(frame, task) and selected(frame, task, choice)
        if not shown(look()) and not press('商品', choice.at, lambda frame: is_open(frame, task), shown, 1.5):
            continue   # 右侧没有换成这件，或显示买不起

        def paid(frame):
            """看得出已经付款：弹出获得页，或者货架上这件已售罄，或者余额正好少了这么多。"""
            if not is_open(frame, task):
                return blank_overlay_action(frame, task)
            return (balance(frame, task) == coins-choice.price
                    or any(i.name == choice.name and i.sold for i in shelves(frame, task)))
        # click 返回 False 是按下前画面变了、没有按，才可以再试；按过一次就只等结果。
        if not any(wait(shown, 1.5) and click('购买', BUY_POINT, shown) for _ in range(3)):
            continue
        if not wait(paid, PAY_SECONDS):
            return bought, f'点了购买「{choice.name}」，没看到结果，不再买'
        if not settle(choice.name):
            return bought, f'没确认「{choice.name}」已售罄，不再买'
        bought.append(choice.name)
        note(f'买到「{choice.name}」，花了 {choice.price} 入住招待券')
    return bought, '够了'
