"""旅馆特殊页与免费纪念品选择，识别补给商店、宝箱和退房提示。"""
import re

from src.daily_flow.modules.hotel_door import objective, whole
from src.daily_flow.key_vision import button_key, f_prompt
from src.daily_flow.mode_prompt import dialog_buttons
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.ocr import blank_hint
from src.daily_flow.window_retry import hard_stop

MODAL_TITLE = (466, 262, 626, 326)
SETTLE_ROW = 762  # 「客房寻珍」里「取消」「确认」那一行
_MODAL_WORDS = re.compile('[\u4e00-\u9fff]{2}')  # 选牌时这里是第一张牌的图案，「火欧珀」的三角形会被认成 A
BATTLE_TITLE = (815, 207, 1104, 279)
SUMMARY_TITLE = (835, 29, 1078, 86)
ROOM_TITLE = (101, 45, 259, 94)
CHOICE_COST = (1550, 888, 1880, 951)
CHOICE_LABEL = (1660, 955, 1790, 1019)
# 实录按钮金底在 y=960..1015。让指针留在下一页灰按钮检测区下方、文字裁区左侧。
CHOICE_CONFIRM = (1610, 1008)
SHOP_PAGE = '已识别商店，未购买'
SHOP_BUY = (1580, 965, 1743, 1015)
SHOP_EXIT = ('退出补给商店', 'esc')
SOUVENIR_STOP = '未确认免费纪念品选择状态，未选择或确认，请手动处理'

MODALS = {
    '住宿激励': '住宿激励可能消耗 60/120 精力，未领取或放弃，请手动处理',
    '客房寻珍': '这是终止结算确认，未提交，请手动处理',
}
ABORTED = '住宿中止，不视为通关，未退出或重新挑战'
HOTEL_PAGES = frozenset({SHOP_PAGE, ABORTED, *MODALS.values()})  # 只有旅馆里才有的页面，不知道房号也认得准


def check_settlement(frame, task):
    """走门和战斗也逐帧检查。先看两个按钮的底色，避免每帧都读字。"""
    if (getattr(frame, 'shape', ())[:2] == (1080, 1920) and callable(getattr(task, 'ocr', None))
            and dialog_buttons(frame, SETTLE_ROW) and ''.join(_read(frame, task, *MODAL_TITLE)) == '客房寻珍'):
        # 一键日常也在这里停，不再尝试退回大世界。
        raise hard_stop(MODALS['客房寻珍'])


def stop_reason(frame, task) -> str | None:
    """基于实录标题裁区的精确匹配；仅读取，未知画面不猜测。"""
    shape = getattr(frame, 'shape', ())
    if len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3:
        return None
    if not callable(getattr(task, 'ocr', None)):
        return None

    modal = _read(frame, task, *MODAL_TITLE)
    modal_text = ''.join(modal)
    if reason := MODALS.get(modal_text):
        return reason
    if ''.join(_read(frame, task, *BATTLE_TITLE)) == '战斗失败':
        return '旅馆战斗失败，未终止结算或重新挑战'
    if ''.join(_read(frame, task, *SUMMARY_TITLE)) == '住宿中止':
        return ABORTED
    title = _read(frame, task, *ROOM_TITLE)
    if ''.join(title) in ('商店', '补给商店') and ''.join(_read(frame, task, *SHOP_BUY)) in ('购买','F购买'):
        if modal:
            return '商店有弹窗，未购买或退出'
        return SHOP_PAGE
    if ''.join(title) == '纪念品选择':
        return SOUVENIR_STOP
    return None


def hotel_shop_identity(frame, task):
    """从商店内启动时，通用商店标题和购买按钮不足以确认旅馆。"""
    if ''.join(_read(frame, task, *ROOM_TITLE)) == '补给商店':
        return True
    words = task.ocr(frame=frame[:, :, :3], x=40/1920, y=20/1080,
                     to_x=1880/1920, to_y=940/1080, threshold=.8)
    labels = {str(getattr(word, 'name', '')).strip() for word in words or ()}
    return ('入住招待券' in labels or '希尔伯特旅馆' in labels
            or len(labels & {'催化剂', '礼宾卡', '纪念品'}) >= 2)


SUMMARY_EXIT = ('退出退房结算', (716, 989))


def summary_exit(frame, task, room=None):
    """只点通关结算页左侧退出，避开右侧重新挑战和奖励区。"""
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    if ''.join(_read(frame,task,*SUMMARY_TITLE)) != '退房离店':
        return None
    counter = ''.join(_read(frame,task,962,79,1060,131)).split('/')
    if (len(counter)!=2 or counter[0]!=counter[1] or not counter[0].isdecimal()
            or not 1<=len(counter[0])<=2 or int(counter[0])<1):
        return None
    if room and tuple(map(int,counter)) != room:
        return None
    if (not _read(frame,task,*MODAL_TITLE)
            and ''.join(_read(frame,task,730,952,861,1026))=='退出'
            and ''.join(_read(frame,task,1050,952,1220,1026))=='重新挑战'):
        return SUMMARY_EXIT
    return None


def _objective(frame, task, text):
    return (getattr(frame, 'shape', ())[:2] == (1080,1920)
            and bool(objective(lambda *box: ''.join(_read(frame, task, *box)), text)))


def checkout_prompt(frame, task):
    return _objective(frame, task, '交互后结算本局')


def checkout_action(frame, task):
    """末房打完后：退房提示在手边就按 F，否则走过去。"""
    if not checkout_prompt(frame,task):
        return None
    label = ''.join(_read(frame,task,1050,537,1300,590))
    if label == '退房离店' and f_prompt(frame):
        return '退房离店','f'
    key = ''.join(_read(frame,task,920,540,970,585))
    if (key=='F' and label=='退房离店'
            and ''.join(_read(frame,task,870,505,1310,610))=='F退房离店'):
        return '退房离店','f'
    return '走向退房离店','checkout_walk'


def offers(frame, task):
    """画面中间的交互提示写着什么。手边有两样东西时有两行，F 选的是上面那行，字也按从上到下连起来。"""
    return ''.join(_read(frame, task, 985, 500, 1340, 625))


def healed(frame, task):
    """补给房餐桌按 F 以后，画面上方出现「全队角色已恢复100%最大生命值」。"""
    return '已恢复100%' in ''.join(_read(frame, task, 700, 130, 1220, 185))


def event_waiting(frame, task):
    """这间是随机事件，还没开始。"""
    return _objective(frame, task, '与目标交互后进行随机事件')


EVENT_START = '电话开启随机事件', 'f'


def event_target(frame, task):
    """随机事件还没开始：提示在手边就按 F，否则走过去。"""
    if not event_waiting(frame, task):
        return None
    option = ''.join(_read(frame,task,1050,537,1300,590))
    if option == '开启事件' and f_prompt(frame):
        return EVENT_START
    key = ''.join(_read(frame,task,920,540,970,585))
    if key == 'F' and option == '开启事件' and ''.join(_read(frame,task,870,505,1310,610)) == 'F开启事件':
        return EVENT_START
    return '走向随机事件','event'


EVENT_CONTINUE = ('关闭事件增益展示', (960, 950))
BONUS_CONTINUE = ('关闭催化剂升级展示', (960, 950))
BLANK_CONTINUE = ('点击空白处关闭', (960, 950))
CATALYST_REFORGE = ('确认催化剂重塑', 'f')
CFG_CLAIM_REWARD = '自动领取宝箱奖励'
CFG_REWARD_MULT = '领奖倍率'
REWARD_MULT_SINGLE = '单倍领取'
REWARD_MULT_DOUBLE = '双倍领取'
REWARD_MULT_OPTIONS = (REWARD_MULT_SINGLE, REWARD_MULT_DOUBLE)
CFG_FOUR_FLOOR = '四层速刷'


def catalyst_reforge_action(frame, task):
    """识别「催化剂重塑」确认页，核实免费空费用栏与金色 F 确认按钮后按 F。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    if ''.join(_read(frame, task, *ROOM_TITLE)) != '催化剂重塑':
        return None
    if ''.join(_read(frame, task, 1345, 29, 1479, 87)) != '查看催化剂':
        return None
    if _read(frame, task, *CHOICE_COST):
        return None
    return CATALYST_REFORGE if gold_confirm(frame, task) else None


def _dismiss_hint(bottom):
    """底部有没有写着点空白处关闭或继续。这一块里可能还有别的说明，所以在整段文字里找。"""
    return (any(word in bottom for word in ('点击空白', '点击任意', '点击屏幕', '点击继续', '轻触空白'))
            or any(blank_hint(bottom[i:i + len(hint)], hint) for i in range(len(bottom))
                   for hint in ('点击空白处关闭', '点击空白区域关闭', '点击空白处继续')))


def blank_overlay_action(frame, task):
    """通用空白点击关闭展示页（升级/进化 Bonus、事件奖励、连弹道具提示等）。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    if any(_read(frame, task, *box) for box in (CHOICE_COST, CHOICE_LABEL)):
        return None
    if ''.join(_read(frame, task, *SUMMARY_TITLE)) in ('退房离店', '住宿中止', '战斗失败'):
        return None
    bottom = ''.join(_read(frame, task, 560, 840, 1360, 1060))
    if any(word in bottom for word in ('购买', '确认', '消耗', '领取', '放弃', '退出', '挑战', '兑换')):
        return None
    if not _dismiss_hint(bottom):
        return None
    banner = ''.join(_read(frame, task, 820, 255, 1100, 335)).lower()
    if 'bonus' in banner:
        # 催化剂升级/进化页是全屏半透明暗底，背景可能透出上一页的标题残影；
        # 已确认无费用、无确认按钮、非结算页且底部明确写出「点击空白处关闭」时直接放行。
        return BONUS_CONTINUE
    if ''.join(_read(frame, task, *ROOM_TITLE)) in ('纪念品选择', '礼宾卡选择', '催化剂选择', '商店', '补给商店'):
        return None
    modal = ''.join(_read(frame, task, *MODAL_TITLE))
    if modal and any(word in modal for word in ('购买', '确认', '消耗', '提示', '退出', '放弃', '挑战', '兑换')):
        return None
    return BLANK_CONTINUE


def bonus_continue(frame, task):
    """催化剂升级展示页（Bonus / 点击空白处关闭），点击下方空白关闭。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    if any(_read(frame, task, *box) for box in (MODAL_TITLE, CHOICE_COST, CHOICE_LABEL)):
        return None
    if ''.join(_read(frame, task, *ROOM_TITLE)) in ('纪念品选择', '礼宾卡选择', '催化剂选择', '商店', '补给商店'):
        return None
    if ''.join(_read(frame, task, *SUMMARY_TITLE)) in ('退房离店', '住宿中止', '战斗失败'):
        return None
    banner = ''.join(_read(frame, task, 820, 255, 1100, 335)).lower()
    if 'bonus' not in banner:
        return None
    bottom = ''.join(_read(frame, task, 800, 850, 1120, 930))
    if any(word in bottom for word in ('购买', '确认', '消耗', '领取', '放弃', '退出', '挑战', '兑换')):
        return None
    if _dismiss_hint(bottom):
        return BONUS_CONTINUE
    return None


def reward_hud_visible(frame, task) -> bool:
    """检查左侧任务栏是否出现「(可选)消耗精力换取奖励」。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return False
    text = ''.join(_read(frame, task, 30, 290, 410, 400))
    return '消耗精力' in text or '换取奖励' in text


def reward_interact_action(frame, task):
    """识别 4/12、12/12 等紫色宝箱中央 [F] 领奖交互（开关关闭时不调用）。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    if ''.join(_read(frame, task, *ROOM_TITLE)) in ('纪念品选择', '礼宾卡选择', '催化剂选择', '商店', '补给商店'):
        return None
    label = ''.join(_read(frame, task, 1020, 520, 1340, 600))
    if not label or any(bad in label for bad in ('购买', '兑换', '支付', '退出', '退房')):
        return None
    if not any(ok in label for ok in ('住宿激励', '领取', '领奖', '开启宝箱', '查看奖励', '换取奖励')):
        return None
    key = 'F' if f_prompt(frame) else ''.join(_read(frame, task, 913, 530, 983, 600))
    if key == 'F' or (not key and 'F' in ''.join(_read(frame, task, 870, 505, 1310, 610))):
        return '领取宝箱奖励', 'f'
    return None


def event_continue(frame, task, *, hud_visible=False):
    """仅由电话事件免费选牌确认后的短窗口调用，点击下方空白一次。"""
    if getattr(frame, 'shape', ())[:2] != (1080,1920):
        return None
    if any(_read(frame,task,*box) for box in (MODAL_TITLE, CHOICE_COST, CHOICE_LABEL)):
        return None
    if ''.join(_read(frame,task,*ROOM_TITLE)) in ('纪念品选择','礼宾卡选择','催化剂选择','商店','补给商店'):
        return None
    if ''.join(_read(frame,task,*SUMMARY_TITLE)) in ('退房离店','住宿中止','战斗失败'):
        return None
    bottom = ''.join(_read(frame,task,560,840,1360,1060))
    if any(word in bottom for word in ('购买','确认','消耗','领取','放弃','退出','挑战','兑换')):
        return None
    if _dismiss_hint(bottom):
        return EVENT_CONTINUE
    # 部分展示不写继续提示。只在 HUD 隐去、中央有内容且落点为空时补点。
    if hud_visible or _read(frame,task,72,287,365,328):
        return None
    title = ''.join(_read(frame,task,825,199,1100,275))
    if title not in ('已获得','获得增益','获得礼宾卡','获得催化剂','获得纪念品','获得效果'):
        return None
    # 留出鼠标悬停时的光标位置，落点左右不能有文字或按钮。
    for x in (840,1000):
        patch = frame[925:975,x:x+80,:3]
        if patch.mean()>125 or (patch.min(axis=2)>170).mean()>.02:
            return None
    return EVENT_CONTINUE


EVENT_OPTIONS_AREA = (1000, 360, 1840, 880)
EVENT_DIALOGUE_SPEAKER = (565, 816, 840, 868)
EVENT_DIALOGUE_LINE = (570, 864, 1390, 990)
EVENT_DIALOGUE_ADVANCE = (960, 1004)
_EVENT_DANGER_LINE_WORDS = ('消耗', '支付', '扣除', '花费', '兑换', '充值', '精力')
_EVENT_DANGER_OPTION_WORDS = ('购买确认', '确认购买', '立即购买', '支付', '扣除', '消耗精力', '兑换')
_EVENT_REJECT_SPEAKERS = ('补给商店', '商店', '住宿激励', '客房寻珍', '纪念品选择', '礼宾卡选择', '催化剂选择')
_EVENT_PRICE_ONLY_RE = None


def _is_price_or_noise_option(text: str) -> bool:
    import re
    global _EVENT_PRICE_ONLY_RE
    if _EVENT_PRICE_ONLY_RE is None:
        _EVENT_PRICE_ONLY_RE = re.compile(r'^[0-9０-９xX×/+\-.,，。·:\s]+$')
    clean = text.strip()
    # 碎字拼成行后再判断，单个字可能是对白上方的花纹。
    if len(clean) <= 1 or clean in ('ESC', 'esc'):
        return True
    if _EVENT_PRICE_ONLY_RE.fullmatch(clean):
        return True
    return any(w in clean for w in _EVENT_DANGER_OPTION_WORDS)


def _read_event_options(frame, task) -> list[tuple[str, tuple[int, int]]]:
    """扫描右侧选项区（x=1000..1840, y=360..880），返回按 y 排序的 (文本, 点击中心) 列表。"""
    import cv2
    if not callable(getattr(task, 'ocr', None)):
        return []
    l, t, r, b = EVENT_OPTIONS_AREA
    crop = cv2.resize(frame[t:b, l:r, :3], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
    try:
        boxes = task.ocr(frame=crop, threshold=.75, log=False, screenshot=False)
    except Exception:
        return []
    from unicodedata import normalize
    raw_items: list[tuple[int, int, str]] = []
    for word in boxes or ():
        name = getattr(word, 'name', '')
        if not isinstance(name, str):
            continue
        text = ''.join(normalize('NFKC', name).split())
        if not text:
            continue
        try:
            wx = float(word.x) / 2.0 + l
            wy = float(word.y) / 2.0 + t
            ww = float(word.width) / 2.0
            wh = float(word.height) / 2.0
        except (AttributeError, TypeError, ValueError):
            continue
        if wh < 12 or wh > 72 or ww < 14:
            continue
        cx = int(round(wx + ww / 2.0))
        cy = int(round(wy + wh / 2.0))
        if not (1040 <= cx <= 1820 and 380 <= cy <= 865):
            continue
        raw_items.append((cy, cx, text))
    if not raw_items:
        return []
    # 将同一水平行（中心 y 差 <= 22px）的碎词按 x 拼合，并过滤纯图标/纯数字噪音。
    raw_items.sort(key=lambda item: (item[0], item[1]))
    rows: list[list[tuple[int, int, str]]] = []
    for item in raw_items:
        if rows and abs(item[0] - rows[-1][0][0]) <= 22:
            rows[-1].append(item)
        else:
            rows.append([item])
    merged: list[tuple[str, tuple[int, int]]] = []
    for row in rows:
        row.sort(key=lambda item: item[1])
        text = ''.join(part[2] for part in row)
        if _is_price_or_noise_option(text):
            continue
        avg_y = int(round(sum(part[0] for part in row) / len(row)))
        avg_x = int(round(sum(part[1] for part in row) / len(row)))
        merged.append((text, (max(1150, min(1760, avg_x)), max(390, min(860, avg_y)))))
    return merged


def _safe_dialogue_line(speaker: str, line: str) -> bool:
    """安全边界：拒绝含消费/扣费指令及非事件 UI 标题的对白或弹窗。"""
    if not speaker or not line:
        return False
    if any(bad in speaker for bad in _EVENT_REJECT_SPEAKERS):
        return False
    if any(w in line for w in _EVENT_DANGER_LINE_WORDS):
        return False
    # 「购买」只允许在明确属于随机事件叙事（如死神保险、盲盒）时通过，绝不在商店/确认弹窗放行。
    if '购买' in line and not any(k in (speaker + line) for k in ('死神保险', '保险推销员', '礼品商店', '盲盒', '意外险', '代金券')):
        return False
    return True


def _is_known_event_dialogue(speaker: str, line: str) -> bool:
    """核对是否为希尔伯特旅馆随机事件对白，避免误点无关过场或弹窗。"""
    from src.daily_flow.modules.hotel_event_strategy import (
        ALL_SPEAKERS,
        match_event,
        normalize_event_text,
    )
    norm_sp = normalize_event_text(speaker)
    if norm_sp in ('希尔伯特旅馆', '你'):
        return True
    if norm_sp in ALL_SPEAKERS:
        return True
    if any(len(s) >= 2 and (s in norm_sp or norm_sp in s) for s in ALL_SPEAKERS):
        return True
    return match_event((), speaker=speaker, line=line) is not None


def phone_dialogue(frame, task, room, *, begun=False):
    """处理本房随机事件对白推进与选项决策（覆盖全部 40 事件 / 96 选项）。

    兼容既有 `地狱厨神` 精确行校验测试；遇到其他事件时：
    - 检测到右侧选项列表（>= 2 个非消费选项）则调用 `hotel_event_strategy.choose_event_option()`，
      并通过 `task.info_set('旅馆事件策略', choice.reason)` 记录决策原因。
    - 检测到处于当前房间进度下的已知事件 NPC / 旁白对白时，点击底部推进区推进对话。
    - 严格拦截商店/消费/精力/确认弹窗等危险页面。

    begun：这间的事件对白已经开始过。玩家自己说话时写的是玩家的名字，事先认不出，也照常推进。
    room 为 None：对白进行到一半时启动，还不知道房号，左上角是「进度」和一个房号就行。
    """
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    counter = whole(_read(frame, task, 36, 88, 213, 185))
    number = f'{room[0]}/{room[1]}' if room else next((w for w in counter if re.fullmatch('[1-9][0-9]?/[1-9][0-9]?', w)), '')
    if sorted(counter) != sorted(('进度', number)):
        return None
    # 若当前是商店/终止确认等已知界面，绝不当作随机事件对白点击。
    # 仅在模态框或明确商店/其他选卡页标题出现时拦截；注意 FreeSouvenirTests 夹具默认放了 '纪念品选择'
    # 作为背景标题，因此只对商店和模态弹窗做前置短路。
    if _read(frame, task, *MODAL_TITLE):
        return None
    room_title = ''.join(_read(frame, task, *ROOM_TITLE))
    if room_title in ('商店', '补给商店'):
        return None
    speaker = ''.join(_read(frame, task, *EVENT_DIALOGUE_SPEAKER))
    line = ''.join(_read(frame, task, *EVENT_DIALOGUE_LINE))
    if not _safe_dialogue_line(speaker, line):
        return None
    advance = EVENT_DIALOGUE_ADVANCE

    # 1. 保留既有「地狱厨神」精确对白与双行校验（兼容已有单测与实录位置）。
    if speaker == '地狱厨神' and '食肉者狂欢' in line and '减脂沙拉' in line and '您的选择是' in line:
        words = [w.replace('減', '减') for w in _read(frame, task, 1000, 400, 1820, 878)]
        rows = ''.join(words)
        if len(rows) <= 1:
            return '电话对白·显示套餐选项', advance
        # 金线花纹会读成不同的字。两份套餐之外只容许多出一个独立的字。
        menu = '食肉者狂欢减脂沙拉'
        if rows == menu or any(len(word) == 1 and ''.join(words[:i] + words[i+1:]) == menu
                               for i, word in enumerate(words)):
            first = ''.join(_read(frame, task, 1280, 488, 1710, 554))
            second = ''.join(_read(frame, task, 1280, 555, 1710, 630)).replace('減', '减')
            if (first, second) == ('食肉者狂欢', '减脂沙拉'):
                from src.daily_flow.modules.hotel_event_strategy import choose_event_option
                choice = choose_event_option(
                    (first, second),
                    speaker=speaker,
                    line=line,
                    team=getattr(task, '_hotel_team', None),
                    preferred_tags=getattr(task, '_hotel_preferred_tags', ()),
                )
                info_set = getattr(task, 'info_set', None)
                if callable(info_set):
                    info_set('旅馆事件策略', choice.reason)
                target_pt = (1430, 521) if choice.index == 0 else (1430, 592)
                picked_label = first if choice.index == 0 else second
                return f'电话对白·{picked_label}', target_pt
        return None
    if speaker == '希尔伯特旅馆' and '客房的座机响了' in line:
        return '电话对白·接听', advance
    if speaker == '地狱厨神' and '准备了两种套餐' in line:
        return '电话对白·午餐介绍', advance
    if '我需要充足的能量' in line and '食肉者狂欢' in line:
        return '电话对白·答复', advance
    if speaker == '地狱厨神' and '双份的肉汁' in line:
        return '电话对白·备餐', advance
    if speaker == '希尔伯特旅馆' and '香气扑鼻的烤肉' in line:
        return '电话对白·用餐', advance

    # 2. 通用选项列表检测：拒绝在三选一卡片页上误扫选项；要求 >= 2 个有效选项且无价格/消费确认词。
    if room_title in ('纪念品选择', '礼宾卡选择', '催化剂选择'):
        return None
    option_rows = _read_event_options(frame, task)
    if len(option_rows) >= 2:
        option_texts = [text for text, _ in option_rows]
        from src.daily_flow.modules.hotel_event_strategy import choose_event_option
        choice = choose_event_option(
            option_texts,
            speaker=speaker,
            line=line,
            team=getattr(task, '_hotel_team', None),
            preferred_tags=getattr(task, '_hotel_preferred_tags', ()),
        )
        # 安全边界：未知事件且没有任何启发式命中时，不盲点不明按钮。
        if not choice.used_strategy and not _is_known_event_dialogue(speaker, line):
            return None
        picked_text, picked_pt = option_rows[choice.index]
        # 若所选文本本身带显式危险消费词，放弃自动点击。
        if any(w in picked_text for w in _EVENT_DANGER_OPTION_WORDS):
            return None
        info_set = getattr(task, 'info_set', None)
        if callable(info_set):
            info_set('旅馆事件策略', choice.reason)
        return f'事件选项·{picked_text}', picked_pt

    # 3. 通用事件对白推进：覆盖电话、女仆、客人、贵族、工人等全部已知事件 NPC 与旁白。
    if begun or _is_known_event_dialogue(speaker, line):
        return f'事件对白·推进({speaker})', advance
    return None


def choice_scale(frame):
    """用左上标题的亮字估计三通道的白点。字和底分不开时沿用原亮度。"""
    import numpy as np
    x, y, r, b = ROOM_TITLE
    title = frame[y:b, x:r, :3]
    dark, white = np.percentile(title, (50, 99), axis=(0, 1))
    # 同一处字迹的三个通道都要亮，不能把几块不同的颜色拼成白字。
    if np.percentile(title.min(axis=2), 99) < 160 or (white-dark).min() < 120:
        return np.ones(3)
    # 界面白字偏暖。缩到 1280 再放大，红通道可能只剩 246，只补明显偏暗的通道。
    scale = white / (231, 250, 255)
    scale[scale >= .96] = 1
    return scale


def choice_light(pixels, scale):
    """先按标题白字分别还原各通道，再取每个像素最暗的通道。"""
    return (pixels / scale).min(axis=2)


def choice_key(frame, x, scale):
    # 数字本就看得清时不再提亮，否则选中后的流光会被算进数字。
    pixels = frame[774:804, x-24:x+24, :3]
    key = pixels.min(axis=2)
    return choice_light(pixels, scale) if (key > 120).sum() < 55 else key


def gold_confirm(frame, task) -> bool:
    """右下角亮着的金色「F 确认」，费用栏是空的。单独一个 F 读字常漏掉，画面不动就一直漏，这时认键帽图案。"""
    label = ''.join(_read(frame, task, *CHOICE_LABEL))
    # 鼠标盖住“确认”时可能只读到 F；即使卡面高亮也不能提交。
    if label != 'F确认' and not (label == '确认' and button_key(frame)):
        return False
    key = frame[976:1000, 1677:1703, :3].min(axis=2)
    # 费用栏实录为空暗底，额外图标或 OCR 漏掉的价格也阻止确认。
    x, y, r, b = CHOICE_COST
    cost = frame[y:b, x:r, :3]
    if not .50 < (key < 98).mean() < .90 or cost.max() >= 120:
        return False

    def lit(scale):
        for x, r in ((1580, 1670), (1764, 1848)):
            wing = frame[972:1005, x:r, :3]
            if wing[:, :, 2].mean() <= wing[:, :, 0].mean():
                return False
            part = (wing / scale).clip(max=255)
            blue, green, red = part.mean(axis=(0, 1))
            if green <= 170 or red <= blue + 8 or (part.max(axis=2) < 150).sum() >= 20:
                return False
        # 悬停时局部金色会变白，落点周围应仍为连续亮底。
        x, y = CHOICE_CONFIRM
        return (frame[y-5:y+6, x-6:x+7, :3] / scale).min() >= 150

    if lit(1):
        return True
    # 只有键帽图案也吻合时才按标题校色，费用栏在校色前后都必须是暗底。
    scale = choice_scale(frame)
    return (label == '确认' or button_key(frame)) and (cost / scale).max() < 120 and lit(scale)


def choice_button(frame, task, kind: str) -> str | None:
    """三类选卡共用同一按钮。灰色只能选卡，金色必须是「F 确认」。"""
    if (''.join(_read(frame, task, *ROOM_TITLE)) != kind + '选择'
            or _MODAL_WORDS.search(''.join(_read(frame, task, *MODAL_TITLE)))
            or _read(frame, task, *CHOICE_COST)):
        return None
    if (''.join(_read(frame, task, *CHOICE_LABEL)) == '确认'
            and all((frame[972:1005, x:r, :3] > 100).sum() < 20 for x, r in ((1580, 1670), (1764, 1848)))):
        return '选择'
    return '确认' if gold_confirm(frame, task) else None


SOUVENIR_CENTERS = ((516, 580), (965, 580), (1413, 580))


def souvenir_names(frame, task) -> tuple[str, str, str] | None:
    """读取三张免费纪念品的卡名文本。"""
    if not callable(getattr(task, 'ocr', None)):
        return None
    return tuple(''.join(_read(frame, task, x - 126, 390, x + 126, 485)) for x, _ in SOUVENIR_CENTERS)


def free_souvenir(frame, task, *, selected_x=None, team=None, preferred_tags=(), picked_tags=(), smart=None) -> tuple[str, tuple[int, int]] | None:
    """核实免费三选一页。

    默认兼容原版选择第一张；开启智能选卡或提供当前队伍时，自动规避负面纪念品并按流派打分，
    仅在目标卡高亮且其余两卡未高亮、同时 F 确认按钮有效时确认。
    """
    from src.daily_flow.modules.hotel_strategy import CFG_SMART_CARDS, choose_card_index, remember_selection

    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not hasattr(frame, '__array_interface__') or not callable(getattr(task, 'ocr', None))):
        return None

    # 三列说明纸面和键帽都已就位，排除进场和单卡飞出动画。
    scale = choice_scale(frame)
    for x, _ in SOUVENIR_CENTERS:
        key = choice_key(frame, x, scale)
        if (not 55 <= (key > 120).sum() <= 340 or (key < 75).mean() < .20
                or (choice_light(frame[530:630, x-100:x+100, :3], scale) > 165).mean() < .60):
            return None
    if ''.join(_read(frame, task, 1345, 29, 1479, 87)) != '查看纪念品':
        return None

    target_idx = 0
    names = None
    strategy = None
    cfg = getattr(task, 'config', None) or {}
    active_team = team if team is not None else getattr(task, '_hotel_team', None)
    use_smart = smart if smart is not None else cfg.get(CFG_SMART_CARDS, active_team is not None)
    if selected_x is not None:
        columns = tuple(x for x, _ in SOUVENIR_CENTERS)
        if selected_x not in columns:
            return None
        target_idx = columns.index(selected_x)
    elif use_smart:
        names = souvenir_names(frame, task)
        if names:
            from src.daily_flow.modules import hotel_policy
            pref = preferred_tags or getattr(task, '_hotel_preferred_tags', ())
            picked = picked_tags or getattr(task, '_hotel_picked_tags', ())
            owned = getattr(task, '_hotel_owned', ())
            mode = cfg.get(hotel_policy.MODE, hotel_policy.OPTIONS[0])
            track = cfg.get(hotel_policy.TRACK, '通用')
            choice = choose_card_index('纪念品', names, team=active_team, preferred_tags=pref,
                                       picked_tags=picked, fallback_index=0, mode=mode,
                                       owned=owned, preferred_track=track)
            target_idx = choice.index
            if choice.used_strategy:
                strategy = choice

    button = choice_button(frame, task, '纪念品')
    if selected_x is None and button == '选择':  # 按钮还是灰的就是一张都没选，亮边只是稀有度或鼠标停在上面
        if (use_smart and names and cfg.get('自动刷新三选一', True)
                and not getattr(task, '_hotel_refresh_page_blocked', False)):
            from src.daily_flow.modules import hotel_policy, hotel_refresh
            from src.daily_flow.modules.hotel_strategy import should_refresh
            blocked = getattr(task, '_hotel_refresh_blocked', None) or set()
            screen_key = ('纪念品', tuple(names))
            if screen_key not in blocked:
                ref = hotel_refresh.refresh_button(frame, task, '纪念品')
                if ref is not None:
                    ref_pt, free_left, ref_cost = ref
                    coins = hotel_refresh.ticket_balance(frame, task) if ref_cost > 0 else None
                    if ref_cost > 0 and (coins is None or coins < ref_cost):
                        ref_dec = None
                    else:
                        ref_dec = should_refresh(
                            '纪念品', names, team=active_team, free_left=free_left,
                            cost=ref_cost, tickets=coins,
                            refresh_used=int(getattr(task, '_hotel_refresh_used', 0)),
                            priority=hotel_policy.priorities(task, '纪念品'),
                            preferred_tags=preferred_tags or getattr(task, '_hotel_preferred_tags', ()),
                            picked_tags=picked_tags or getattr(task, '_hotel_picked_tags', ()),
                            mode=cfg.get(hotel_policy.MODE, hotel_policy.OPTIONS[0]),
                            owned=getattr(task, '_hotel_owned', ()),
                            preferred_track=cfg.get(hotel_policy.TRACK, '通用'),
                        )
                    if ref_dec is not None and ref_dec.should_refresh:
                        info_set = getattr(task, 'info_set', None)
                        if callable(info_set):
                            info_set('旅馆选卡策略', ref_dec.reason)
                        return '刷新纪念品', ref_pt
        point = SOUVENIR_CENTERS[target_idx]
        remember_selection(task, '纪念品', point[0], names, target_idx)
        info_set = getattr(task, 'info_set', None)
        if strategy is not None and callable(info_set):
            info_set('旅馆选卡策略', strategy.reason)
        return '选择纪念品', point

    # 金色稀有度本身也会亮边，不能单看卡面颜色；同时核对按钮能否确认。
    def lit_edge(x, r):
        edge = choice_light(frame[270:403, x:r, :3], scale)
        # 细白光在缩放后只剩几列。核对沿纵向延伸的高光，排除局部金纹。
        return ((edge > 179).sum() > 700 or
                ((edge > 179).any(axis=1).sum() >= 110 and (edge > 220).sum(axis=0).max() >= 55))
    edges = [lit_edge(x, r) for x, r in (
        (338, 370), (654, 686), (784, 816), (1111, 1143), (1237, 1269), (1560, 1609))]
    other_edges = [v for i, v in enumerate(edges) if i // 2 != target_idx]
    if any(other_edges):
        return None
    if button == '确认' and all(edges[target_idx * 2:target_idx * 2 + 2]):
        return '确认纪念品', CHOICE_CONFIRM
    return None


def pause_texts(frame, task):
    """各项分开看。只读出一项也要停按 Esc，点击仍须同帧读全四项。"""
    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not callable(getattr(task, 'ocr', None))):
        yield False
        return
    yield '暂停中' in ''.join(_read(frame, task, 40, 40, 380, 160))
    yield ''.join(_read(frame, task, 100, 770, 360, 845)) == '继续'
    yield ''.join(_read(frame, task, 100, 855, 360, 935)) == '保留进度'
    yield ''.join(_read(frame, task, 100, 945, 360, 1020)) == '退出战斗'


def pause_cover(frame, task):
    """只用已有的标题和底部提示区域判断遮挡，不据此点按钮。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return ''
    areas = ROOM_TITLE, BATTLE_TITLE, MODAL_TITLE, SUMMARY_TITLE, (560, 840, 1360, 1060)
    text = ' '.join(''.join(_read(frame, task, *area)) for area in areas)
    if any(word in text for word in ('教程', '教学', '战斗方式')):
        return '教学提示'
    if '解锁' in text:
        return '解锁提示'
    if '已获得' in text or _dismiss_hint(text):
        return '奖励展示'
    return ''


def pause_save_action(frame, task) -> tuple[str, tuple[int, int]] | None:
    if all(pause_texts(frame, task)):
        return '保留进度', (210, 898)


def pause_elsewhere(frame, task):
    """暂停页出来了，上面却没有「保留进度」：不是旅馆里的战斗。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920) or '暂停中' not in ''.join(_read(frame, task, 40, 40, 380, 160)):
        return False
    rows = ''.join(_read(frame, task, 100, 600, 360, 1030))
    return '继续' in rows and not re.search('保留|进度', rows)


ABORT_EXIT = ('退出住宿中止结算', (795, 989))


def abort_summary_exit(frame, task):
    """四层速刷点击「退出战斗」后进入的「住宿中止」结算页，点击左侧「退出」。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    if ''.join(_read(frame, task, *SUMMARY_TITLE)) != '住宿中止':
        return None
    if (not _read(frame, task, *MODAL_TITLE)
            and ''.join(_read(frame, task, 730, 952, 861, 1026)) == '退出'
            and ''.join(_read(frame, task, 1050, 952, 1220, 1026)) == '重新挑战'):
        return ABORT_EXIT
    return None


def pause_quit_action(frame, task) -> tuple[str, tuple[int, int]] | None:
    if all(pause_texts(frame, task)):
        return '退出战斗', (210, 987)


def quit_confirm_action(frame, task) -> tuple[str, tuple[int, int]] | None:
    """识别「退出战斗」后的二次确认弹窗，仅通过 OCR 定位确认/退出按钮。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920) or not callable(getattr(task, 'ocr', None)):
        return None
    body = ''.join(_read(frame, task, 420, 260, 1500, 760))
    if any(bad in body for bad in ('购买', '重新挑战', '消耗')):
        return None
    if not any(ok in body for ok in ('退出', '中止', '结算', '放弃')):
        return None
    area = (600, 620, 1480, 980)
    l, t, r, b = area
    boxes = task.ocr(frame=frame[t:b, l:r, :3], threshold=.80, log=False, screenshot=False)
    for word in boxes or ():
        text = getattr(word, 'name', '')
        if not isinstance(text, str):
            continue
        text = ''.join(text.split())
        if text in ('确认', '确定', '退出'):
            try:
                cx = round(l + word.x + word.width / 2)
                cy = round(t + word.y + word.height / 2)
            except (AttributeError, TypeError):
                continue
            return '确认退出战斗', (cx, cy)
    return None
