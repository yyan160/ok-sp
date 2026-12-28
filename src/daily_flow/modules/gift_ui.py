"""每日送礼要读的画面：同谋页、角色列表、送礼指南、内幕交换和送礼页。只读画面，不发输入。

坐标为 1920×1080，取自 4K 实录（未入库）。"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import re

from src.daily_flow.modules.gift_plan import DAILY_LIMIT, Good, plain, who
from src.daily_flow.ocr import blank_hint

# 点击位置
ROSTER, BACK = (1610, 61), (1846, 61)       # 同谋页右上角的「角色列表」，和列表里的返回
CELLS = [(102 + 144*column, 188 + 165*row) for row in range(5) for column in range(4)]
PROFILE, RECORD = (112, 203), (102, 457)    # 左侧「侧写」「记录」
LIKED, NEXT, CLOSE = (285, 363), (1830, 914), (1448, 247)  # 送礼指南第一件；道具说明的下一件和关闭
GIFTS_TAB, MORE, BLANK = (393, 149), (1290, 642), (960, 991)  # 内幕交换的「礼物」页；兑换数量「＋」；空白处
INVITE = (822, 285)         # 「赠礼」图标；文字会上下左右浮动，所以点固定位置
# 文字区域
ENTRY_AREA = (1070, 575, 1200, 625)
NAME_AREA, INVITE_AREA, PROGRESS_AREA = (90, 60, 330, 95), (770, 215, 900, 275), (600, 422, 745, 460)
ROSTER_TITLE_AREA, ROSTER_NAME_AREA = (40, 28, 200, 72), (1597, 828, 1795, 876)
GUIDE_AREA, DETAIL_TITLE_AREA = (190, 268, 360, 310), (475, 225, 620, 268)
TRADE_AREA = (835, 460, 990, 700)           # 「内幕交换」一行，介绍文字越长越靠下
DETAIL_AREA, OWNED_AREA = (835, 285, 1330, 337), (560, 578, 730, 652)
SHOP_TITLE_AREA, COINS_AREA = (100, 62, 270, 96), (1480, 35, 1725, 85)
GOOD_X, GOOD_STEP, GOOD_COLUMNS = 146, 199.4, 9
GOOD_ROWS = ((394, 465), (697, 769))        # 每行价格和名字的高度
ORDER_NAME_AREA, ORDER_TITLE_AREA = (835, 330, 1330, 374), (475, 270, 620, 312)
COUNT_AREA, TOTAL_AREA, ORDER_CONFIRM_AREA = (840, 572, 1090, 612), (1190, 572, 1430, 612), (1060, 738, 1200, 788)
GOT_AREA, GOT_HINT_AREA = (874, 205, 1046, 260), (814, 965, 1106, 1015)
PROMPT_AREA, CONFIRM_AREA = (440, 495, 1480, 560), (1000, 610, 1260, 670)
BANNER_AREA = (600, 138, 1330, 181)         # 顶部提示，夹在两条金线之间，约停 3 秒
OPTIONS_AREA, TALK_AREA = (1030, 480, 1250, 720), (1400, 530, 1640, 740)
TITLE_AREA, LEFT_AREA, TODAY_AREA = (90, 42, 260, 88), (1700, 733, 1900, 787), (1620, 785, 1880, 825)
SUBMIT_AREA = (1390, 960, 1870, 1020)
CARD_X, CARD_STEP, CARDS = 72, 95, 12
# 格子上「已选/拥有」的白色笔画，已柔化：「1」「2」「3」各宽 14，「/」宽 10。
COUNT = Path(__file__).resolve().parents[3]/'assets/templates/sp_auto_gift_count_1920x1080_109_904.png'
SLASH = .65             # 连同缩放、锐化、错开半个像素的画面，有斜杠 .82 以上，没有时最高 .45
DIGIT, LEAD = .7, .2    # 对的数字 .78 以上，比第二像的多 .27 以上；错的最高 .64
FRAMED = 120            # 选中的格子有一圈米白色边框：146 以上；鼠标停在上面但没选，最高 57


@dataclass(frozen=True)
class Card:
    point: tuple[int, int]
    liked: bool
    usable: bool


@dataclass(frozen=True)
class GiftPage:
    left: int               # 这个人今天还能收几件，不含括号里多给的；多给的也用掉后是负数
    today: int              # 今天总共还能送几件
    cards: tuple[Card, ...]


@dataclass(frozen=True)
class Picked:
    chosen: int
    full: bool              # 这一格有几件就选了几件


@dataclass(frozen=True)
class Stock:
    """喜欢的礼物和背包里的件数。"""
    name: str
    owned: int


@dataclass(frozen=True)
class Order:
    """兑换窗口：哪种礼物、几件、一共多少古董币、「确认」在哪。"""
    name: str
    count: int
    total: int
    confirm: tuple[int, int]


def read(frame, task, area, *, scale=1):
    """一小块里的文字：[(去空白的文字, 中心点)]。"""
    x0, y0, x1, y1 = area
    crop = frame[y0:y1, x0:x1, :3]
    if scale != 1:
        import cv2
        crop = cv2.resize(crop, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    boxes = task.ocr(frame=crop, threshold=.8, log=False, screenshot=False)
    return [(re.sub(r'\s', '', b.name), (round(x0 + (b.x + b.width/2)/scale), round(y0 + (b.y + b.height/2)/scale)))
            for b in boxes]


def find(frame, task, area, name):
    """唯一写着这几个字的位置。选项的图标和字之间有道竖线，有时会连着字读出来，成了「|对话」。"""
    points = [point for text, point in read(frame, task, area) if text.strip('|丨｜') == name]
    return points[0] if len(points) == 1 else None


def number(frame, task, area):
    """一小块里唯一的一串数字。左边的古董币图标常被读成 0，不影响数值。"""
    found = [int(m[1]) for text, _ in read(frame, task, area) if (m := re.search(r'(\d+)$', text))]
    return found[0] if len(found) == 1 else None


def single(frame, task, area):
    texts = [text for text, _ in read(frame, task, area)]
    return texts[0] if len(texts) == 1 else None


def companion(frame, task):
    """同谋页当前这个人的名字；页面没加载完时为 None。"""
    if find(frame, task, INVITE_AREA, '赠礼') is None:
        return None
    return who(single(frame, task, NAME_AREA) or '')


def progress(frame, task):
    """这一级的默契进度，如 (310, 800)。满级后没有这一行。"""
    m = re.search(r'(\d+)/(\d+)', single(frame, task, PROGRESS_AREA) or '')
    return (int(m[1]), int(m[2])) if m else None


def roster(frame, task):
    """角色列表是否打开。"""
    return find(frame, task, ROSTER_TITLE_AREA, '选择角色')


def roster_name(frame, task):
    """角色列表里选中的人。"""
    return who(single(frame, task, ROSTER_NAME_AREA) or '') if roster(frame, task) else None


def guide(frame, task):
    """「记录」页的「送礼指南」是否出现。"""
    return find(frame, task, GUIDE_AREA, '送礼指南')


def _owned_count(frame, task):
    """标签已读到，单独读下方的白字。用整串笔画的宽度核对位数，防止把 10 读成 0。"""
    import cv2
    line = frame[615:647, 598:694, :3]
    strokes = (line.min(axis=2) > 130).astype('uint8')
    left, _, width, height = cv2.boundingRect(strokes)
    if not 14 <= height <= 22 or abs(left + width/2 - line.shape[1]/2) > 4:
        return None
    if not (4 <= width <= 16 or 18 <= width <= 32):
        return None
    rows = task.executor.ocr_lib('default').ocr(line[:, left-4:left+width+4], det=False)[0]
    if rows and len(rows) == 1:
        text, score = rows[0]
        if score >= .90 and re.fullmatch(r'0|[1-9][0-9]?', text) and len(text) == (1 if width <= 16 else 2):
            return int(text)


def stock(frame, task):
    """道具说明里的礼物名和「当前拥有数量」。"""
    if find(frame, task, DETAIL_TITLE_AREA, '道具详情') is None:
        return None
    name = plain(single(frame, task, DETAIL_AREA) or '')
    texts = [text for text, _ in read(frame, task, OWNED_AREA, scale=2)]
    if name and texts == ['当前拥有数量']:
        count = _owned_count(frame, task)
        return Stock(name, count) if count is not None else None
    counts = [int(text) for text in texts if text.isdigit()]
    return Stock(name, counts[0]) if name and '当前拥有数量' in texts and len(counts) == 1 else None


def goods(frame, task):
    """内幕交换「礼物」页的一屏：((Good, 点击位置), …)。逐行读，名字可能折成两行。"""
    if find(frame, task, SHOP_TITLE_AREA, '内幕交换') is None:
        return ()
    found = []
    for price_y, name_y in GOOD_ROWS:
        texts = read(frame, task, (40, price_y-19, 1880, name_y+30))
        for column in range(GOOD_COLUMNS):
            x = round(GOOD_X + GOOD_STEP*column)
            at = lambda y, reach: sorted((point[1], text) for text, point in texts
                                         if abs(point[0]-x) < 90 and abs(point[1]-y) < reach)
            name = plain(''.join(text for _, text in at(name_y, 24)))
            price = [int(m[1]) for _, text in at(price_y, 14) if (m := re.search(r'(\d+)$', text))]
            if name and len(price) == 1:
                found.append((Good(name, price[0]), (x, price_y - 110)))
    return tuple(found)


def coins(frame, task):
    """内幕交换右上角的古董币余额。"""
    return None if find(frame, task, SHOP_TITLE_AREA, '内幕交换') is None else number(frame, task, COINS_AREA)


def order(frame, task):
    """兑换窗口的内容，有一项读不到就是 None。"""
    if find(frame, task, ORDER_TITLE_AREA, '道具详情') is None:
        return None
    name, total = plain(single(frame, task, ORDER_NAME_AREA) or ''), number(frame, task, TOTAL_AREA)
    count = re.search(r'兑换数量[：:]?(\d+)$', ''.join(text for text, _ in read(frame, task, COUNT_AREA)))
    confirm = find(frame, task, ORDER_CONFIRM_AREA, '确认')
    return Order(name, int(count[1]), total, confirm) if name and total and count and confirm else None


def received(frame, task):
    """买完或好感升级后弹出的「已获得」，底部提示点空白处关闭。"""
    return (find(frame, task, GOT_AREA, '已获得') is not None
            and sum(blank_hint(text, '点击空白区域关闭') for text, _ in read(frame, task, GOT_HINT_AREA)) == 1)


def prompt(frame, task, name):
    """「是否…向某某赠送礼物？」的「确认」。人名和问句都对上才给。"""
    text = ''.join(text for text, _ in read(frame, task, PROMPT_AREA)).rstrip('?？')
    if not ('是否' in text and text.endswith(f'向{name}赠送礼物')):
        return None
    return find(frame, task, CONFIRM_AREA, '确认')


def banner(frame, task):
    """顶部提示的文字，如「某某已被任务占用，请取消任务追踪后再试」。没有提示时为空。"""
    text = ''.join(text for text, _ in sorted(read(frame, task, BANNER_AREA), key=lambda found: found[1]))
    return text if len(re.findall('[\u4e00-\u9fff]', text)) >= 4 else ''


def occupied(text, name):
    """顶部提示是不是说这个人被任务占用。名字也要对上：上一个人的提示可能还没消失。"""
    before, said, _ = plain(text).partition('已被任务占用')
    return bool(said) and who(before) == name


def row_selected(frame, y, area=OPTIONS_AREA):
    """选项列表里文字在 y 的这一行有没有被选中：选中行上下各有一条金线。"""
    def line(y0):
        strip = frame[y0:y0+14, area[0]:area[2], :3].astype(int)
        return ((strip[..., 2] - strip[..., 0] > 35) & (strip[..., 2] > 150)).mean(axis=1).max()
    return min(line(y-34), line(y+20)) > .8


def cards(frame):
    """礼物格子。底部有金色或紫色亮条才是能送的，暗的是对方不收；左上角粉红爱心表示喜欢。"""
    found = []
    for i in range(CARDS):
        x = CARD_X + CARD_STEP*i
        bar = frame[927:932, x+12:x+66, :3].astype(int).mean(axis=(0, 1))
        light, colour = bar.max(), bar.max() - bar.min()
        if light < 45 or colour < 15:
            break
        heart = frame[866:884, x+14:x+38, :3].astype(int)
        liked = ((heart[..., 2] > 225) & (abs(heart[..., 1] - 110) < 35) & (abs(heart[..., 0] - 110) < 40)).mean()
        found.append(Card((x+39, 892), bool(liked > .35), bool(light > 130 and colour > 35)))
    return tuple(found)


def gift_page(frame, task):
    if find(frame, task, TITLE_AREA, '赠送礼物') is None:
        return None
    today = [m for text, _ in read(frame, task, TODAY_AREA) if (m := re.search(r'可赠送[：:](\d+)$', text))]
    # 如「1/3 (+1)」：还能收 1 件，今天多给了 1 次。不扣掉多给的，送到 3 件看上去只少了 2 件
    line = ''.join(text for text, _ in read(frame, task, LEFT_AREA, scale=2))
    row = re.match(r'(\d)/(\d)(?:.*[(（]\+(\d)[)）])?$', line)
    if len(today) != 1 or row is None or int(row[2]) != DAILY_LIMIT:
        return None
    left = int(row[1]) - int(row[3] or 0)
    return GiftPage(left, int(today[0][1]), cards(frame)) if left <= DAILY_LIMIT else None


@lru_cache(None)
def _strokes():
    import cv2
    import numpy as np
    return cv2.imdecode(np.fromfile(COUNT, np.uint8), cv2.IMREAD_GRAYSCALE)


def picked(frame, card):
    """格子右下角的「已选/拥有」，如「2/4」。只写着拥有几件时是选了 0 件；看不清时为 None。

    直接比白字的笔画。文字识别会把斜杠和压在礼物图上的数字认错，同一个画面再读几次也一样错。"""
    import cv2
    x, y = card.point
    shapes = _strokes()
    # 只留三个颜色都接近白的部分，礼物的亮处大多就去掉了；笔画才两像素宽，柔化后差半个像素也对得上
    white = cv2.convertScaleAbs(cv2.subtract(frame[y+4:y+44, x-36:x+39, :3].min(axis=2), 170), alpha=255/65)
    white = cv2.GaussianBlur(white, (0, 0), .9)

    def best(area, shape):
        _, score, _, at = cv2.minMaxLoc(cv2.matchTemplate(area, shape, cv2.TM_CCOEFF_NORMED))
        return score, at

    def digit(left):
        cell = white[top:top+22, left-1:left+15]
        _, (second, _), (first, value) = sorted((best(cell, shapes[1:21, 14*i:14*i+14])[0], i+1) for i in range(3))
        return value if first >= DIGIT and first-second >= LEAD else None
    score, (left, top) = best(white[4:37, 17:61], shapes[:, 42:])  # 数字靠右写，拥有两三位数时斜杠往左移
    left, top = left+17, top+4
    if score < SLASH:
        edge = frame[y-32:y+28, x+37:x+46, :3].min(axis=2).max(axis=1)
        return None if (edge > FRAMED).mean() > .8 else Picked(0, False)
    chosen = digit(left-13)
    single = left > 41  # 拥有的是一位数
    return Picked(chosen, single and digit(left+10) == chosen) if chosen else None


def choices(page, any_gift):
    """能送的格子，照游戏的顺序：喜欢的、品质高的在前。"""
    return [card for card in page.cards if card.usable and (card.liked or any_gift)]
