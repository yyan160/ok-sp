"""希尔伯特旅馆入场识别。只返回当前画面的一步建议，不发送输入。"""
from math import isfinite
import re
from unicodedata import normalize

from src.daily_flow import battle_mode
from src.daily_flow.char_recog import HOTEL_TIER_CENTERS
from src.daily_flow.menu import todo_point
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.modules import hotel_difficulty as difficulty
from src.daily_flow.modules.hotel_door import objective
from src.daily_flow.key_vision import f_prompt, hud_key

HOTEL = '希尔伯特旅馆'
# 大厅里三块层级牌子左侧的钥匙牌。点这里，光标不会挡住牌子上的字，没点上时还认得出、能再点。
PLATES = dict(zip(difficulty.LEVELS, ((1080, 981), (1381, 907), (1593, 806))))
OPEN_LEVEL = tuple(f'选择{name}层级' for name in PLATES)
TODO_TITLE = '待办事项'
START_LINES = '与目标交互后开启战斗', '开启战斗'  # 开打前左上角写的是哪句；打到一半保留进度，续订回来是后一句
NO_TEAM = '配置阵容·难度'  # 目标档位还没配队，或要换主控
NO_REWARD = '自选奖励·难度'  # 难度 IV 起住宿激励有两样要玩家自己挑，没挑过时进不去
REGISTER_BUTTONS = {'登记入住': '登记入住难度', '配置阵容': NO_TEAM, '自选奖励': NO_REWARD}  # 登记页右下的按钮
LINEUP_TITLE = 1415, 785, 1560, 835  # 登记页右下、四个头像左上方的「配置阵容」
LEAVE_PAGE = '关掉当前页面', 'esc'
_TODO_SIBLINGS = ('城中漫游', '历练', '假想实验', '作战范式')
TAB_TEXT_WIDTH = 138  # 页签上「希尔伯特旅馆」六个字的宽度


def _text(frame, task, box):
    return ''.join(_read(frame, task, *box))


def _start_line(frame, task, lines=START_LINES):
    return objective(lambda *box: _text(frame, task, box), *lines)


def _norm(text):
    return ''.join(normalize('NFKC', text).split())


def _ocr_boxes(frame, task, left, top, right, bottom, *, threshold=.80):
    """复用 ok-script 区域 OCR 返回整帧坐标下的 (规范文本, (cx, cy), (x1, y1, x2, y2))。"""
    ocr = getattr(task, 'ocr', None)
    if not callable(ocr):
        return []
    boxes = ocr(
        frame=frame[:, :, :3],
        x=left / 1920,
        y=top / 1080,
        to_x=right / 1920,
        to_y=bottom / 1080,
        threshold=threshold,
    )
    out = []
    for word in boxes or ():
        raw_name = getattr(word, 'name', None)
        if not isinstance(raw_name, str):
            continue
        name = _norm(raw_name)
        if not name:
            continue
        values = tuple(getattr(word, key, None) for key in ('x', 'y', 'width', 'height'))
        if all(isinstance(v, (int, float)) and isfinite(v) for v in values):
            x, y, w, h = values
            cx, cy = round(x + w / 2), round(y + h / 2)
            bbox = (round(x), round(y), round(x + w), round(y + h))
        else:
            try:
                cx, cy = word.center()
            except (AttributeError, TypeError):
                continue
            if not (isinstance(cx, (int, float)) and isinstance(cy, (int, float)) and isfinite(cx) and isfinite(cy)):
                continue
            cx, cy = round(cx), round(cy)
            bbox = (cx, cy, cx, cy)
        out.append((name, (cx, cy), bbox))
    return out


def _todo_header(frame, task):
    """核对左上「待办事项」主标题及当前页签副标题。"""
    top = _text(frame, task, (90, 22, 260, 68))
    if top != TODO_TITLE:
        return False, ''
    sub = _text(frame, task, (90, 52, 290, 102))
    return True, sub


def _is_tab(name, *tabs):
    """页签文字；左边的小图标有时会被读成一两个字，粘在前面。"""
    return any(name.endswith(tab) and len(name) <= len(tab) + 2 for tab in tabs)


def _find_todo_hotel_tab(frame, task):
    """在待办事项顶部页签栏动态定位唯一的「希尔伯特旅馆」页签，并要求至少一个同行页签交叉核验。"""
    words = _ocr_boxes(frame, task, 240, 190, 1680, 280, threshold=.80)
    hotel_tabs = []
    siblings = set()
    for name, (cx, cy), bbox in words:
        if not (280 <= cx <= 1640 and 200 <= cy <= 268):
            continue
        if _is_tab(name, HOTEL):
            # 图标读没读进来，文字框的左边会差四十像素，右边不变。
            hotel_tabs.append(((bbox[2] - TAB_TEXT_WIDTH // 2, cy), bbox))
        elif _is_tab(name, *_TODO_SIBLINGS):
            siblings.add(name)
    if len(hotel_tabs) == 1 and siblings:
        return hotel_tabs[0]
    return None


def _tab_is_selected(frame, tab_center, sub_title):
    """交叉核验左上副标题与顶部「希尔伯特旅馆」页签亮底选中态（过滤过渡未渲染帧）。"""
    if HOTEL not in sub_title:
        return False
    cx, cy = tab_center
    y1, y2 = max(0, cy - 20), min(1080, cy + 20)
    x1, x2 = max(0, cx - 85), min(1920, cx + 85)
    patch = frame[y1:y2, x1:x2, :3]
    if patch.size == 0:
        return False
    # 实机未选中/过渡帧亮底比例 <= 0.11，选中亮白底 >= 0.69。
    return float((patch.min(axis=2) > 155).mean()) >= 0.35


def _find_todo_hotel_card(frame, task):
    """动态识别「希尔伯特旅馆」页签下的左侧活动卡片，返回避开「积分兑换」的主画作安全点击坐标。"""
    words = _ocr_boxes(frame, task, 240, 280, 920, 860, threshold=.75)
    titles = []
    weeklies = []
    exchanges = []
    for name, (cx, cy), bbox in words:
        if name == HOTEL and 320 <= cx <= 840 and 520 <= cy <= 760:
            titles.append(((cx, cy), bbox))
        elif '每周积分' in name and 260 <= cx <= 720 and 290 <= cy <= 460:
            weeklies.append(((cx, cy), bbox))
        elif '积分兑换' in name and 260 <= cx <= 720 and 680 <= cy <= 840:
            exchanges.append(((cx, cy), bbox))
    if len(titles) != 1 or not (weeklies or exchanges):
        return None
    (tx, _), (_, ty1, _, ty2) = titles[0]
    click_x = tx
    if weeklies:
        _, (_, _, _, wy2) = weeklies[0]
        if ty1 <= wy2 + 60:
            return None
        click_y = round(wy2 + (ty1 - wy2) * 0.50)
    else:
        exchange_top = min(box[1] for _, box in exchanges)
        if exchange_top <= ty2:
            return None
        click_y = ty1 - 150
    if exchanges:
        exchange_top = min(box[1] for _, box in exchanges)
        if click_y > exchange_top - 80:
            click_y = exchange_top - 120
    if not (320 <= click_x <= 840 and 380 <= click_y <= 660):
        return None
    art = frame[max(0, click_y - 40):min(1080, click_y + 40),
                max(0, click_x - 60):min(1920, click_x + 60), :3]
    if art.size == 0 or float(art.std()) <= 8.0:
        return None
    return click_x, click_y


def todo_entry_inspect(frame, task):
    """检查待办事项入口页面，返回 (action, reject_reason)。"""
    if frame is None or getattr(frame, 'shape', ())[:2] != (1080, 1920) or task is None:
        return None, None
    is_todo, sub_title = _todo_header(frame, task)
    if not is_todo:
        return None, None
    tab = _find_todo_hotel_tab(frame, task)
    if tab is None:
        return None, '待办事项页签栏未就绪，等待新帧'
    tab_center, _ = tab
    if HOTEL not in sub_title:
        return ('切换希尔伯特旅馆页签', tab_center), None
    if not _tab_is_selected(frame, tab_center, sub_title):
        return None, '希尔伯特旅馆页签切换过渡中，等待亮底稳定'
    card_pos = _find_todo_hotel_card(frame, task)
    if card_pos is None:
        return None, '希尔伯特旅馆活动卡片加载中，等待渲染完成'
    return ('点击希尔伯特旅馆卡片', card_pos), None


def todo_entry_reject_reason(frame, task):
    """待办事项页尚未满足点击条件时返回具体原因，便于日志诊断。"""
    action, reject = todo_entry_inspect(frame, task)
    return None if action else reject


def _menu_todo_pos(frame, task, hit):
    """在主菜单中定位「待办事项」入口，优先复用 sp_auto_roam_entry 模板，再用区域 OCR 核验。"""
    menu_context = bool(
        hit('menu_anchor', 250, 255, 475, 355, threshold=.84)
        or hit('menu_label', 380, 575, 515, 625, threshold=.85)
        or _text(frame, task, (402, 582, 502, 622)) == '城中动向'
    )
    if not menu_context:
        return None
    roam = todo_point(hit)
    if roam is not None:
        return roam
    if _text(frame, task, (402, 582, 502, 622)) != '城中动向':
        return None
    matches = [
        center
        for name, center, _ in _ocr_boxes(frame, task, 501, 455, 615, 508, threshold=.80)
        if name == TODO_TITLE and 510 <= center[0] <= 608 and 462 <= center[1] <= 502
    ]
    if len(matches) == 1:
        return matches[0]
    return None


def _tier_title(frame, task, selected):
    """登记页和续订页右侧的「难度X」。补读只为了读准，文字、笔画和选中档仍须一致，否则返回 None。"""
    title = _text(frame,task,(1430,132,1565,174))
    if title in ('', '难度'):
        title = _text(frame,task,(1428,134,1530,176))
    # 2K 下两条竖线会多读成三条。换个范围补读，仍须与笔画和选中档一致。
    if selected == 'II' and title == '难度III':
        ink = frame[142:168, 1487:1524, :3].min(axis=2) > 105
        if not difficulty.two_bars(ink.sum(axis=0)):
            return None
        title = _text(frame,task,(1420,130,1540,180))
    # 缩放后宽裁区会把 III 读为 IIII/IIIII，或截掉竖线。只对 I 系列补读，
    # 最终仍要求 OCR、逐列笔画以及唯一高亮档三者一致。
    if (selected == 'III' and title != '难度III'
            and re.fullmatch(r'难度I{0,5}', title)):
        title = _text(frame,task,(1430,136,1524,169))
    return title if difficulty.title_matches(frame, title, selected) else None


def page_level(frame, task):
    """登记页和续订页是哪个层级的：左上、右上两处都要写着它，不是这两页返回 None。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    header = _text(frame, task, (100,29,297,98))
    name = difficulty.level_in(header)
    if (name and HOTEL in header and TODO_TITLE not in header
            and _text(frame, task, (1430,97,1650,138)) == name + '层级'):
        return name
    return None


def lobby_level(frame, task, name):
    """旅馆大厅里，点开这个层级的牌子。牌子上方有一排小花，字的前后常多读出 Xgx 这样的几个字母。"""
    x, y = PLATES[name]
    if (name + '层级' in _text(frame, task, (x+35, y-34, x+270, y+30))
            and '每周报酬' in _text(frame, task, (72,285,235,356))):
        return f'选择{name}层级', (x, y)
    return None


def _registration(frame, task):
    slots = difficulty.read_slots(frame)
    if not slots:
        return None
    selected, highest = slots
    config = getattr(task, 'config', {})
    wanted = difficulty.target(config, highest)
    if not wanted or not page_level(frame, task):
        return None
    button = _text(frame,task,(1539,953,1742,1026))
    # 退出一局后默认选中最高档，那一档还没配队、没挑过奖励时，按钮是「配置阵容」「自选奖励」。
    if button not in REGISTER_BUTTONS:
        return None
    mode = config.get(difficulty.MODE)
    if mode in difficulty.FIXED and difficulty.FIXED[mode] != wanted and not task.info_get('旅馆难度调整'):
        task.info_set('旅馆难度调整', f'{mode} 还没解锁，改打难度 {wanted}')
    if wanted != selected:
        # 点击徽章内侧，避开难度文字与选中光带。
        x = difficulty.CENTERS[difficulty.TIERS.index(wanted)]
        return '选择难度' + wanted, (x+17, 959)
    if not _tier_title(frame, task, selected):
        return None
    # 金色按钮有明暗动画，分别核实文字两侧亮底。点击左翼以便悬停后再读文字。
    dark, span = difficulty.levels(frame)
    for x in (1510, 1700):
        wing = frame[970:1006,x:x+65,:3]
        if (wing.min(axis=2) > dark + .40*span).mean() < .70 or wing[:,:,1].mean() < dark + .68*span:
            return None
    return REGISTER_BUTTONS[button] + wanted, (1518, 988)


def lineup_point(frame, task):
    """登记页已有队伍时，点主控的头像打开选人页。「配置阵容」在这里只是标题，点它没反应。"""
    return HOTEL_TIER_CENTERS[0] if _text(frame, task, LINEUP_TITLE) == '配置阵容' else None


def _features(task):
    return getattr(getattr(task, 'executor', None), 'feature_set', None)


def page_open(frame, task):
    """停在别的页面上：地图、背包、邮件这些全屏页和公告弹窗都有同一个金色的「✕」，按 Esc 退一层。

    只比金色（红减蓝），底色深浅都一样：实测 20 个页面在 4K、2K、1K 下都在 0.86 以上，没有「✕」的画面最高 0.56。"""
    features, name = _features(task), 'sp_auto_settings_close'
    if getattr(frame, 'shape', ())[:2] != (1080, 1920) or not features or not features.feature_exists(name):
        return False  # 模板用到才加载，feature_exists 会先去加载
    import cv2
    page, mark = (cv2.subtract(image[:, :, 2], image[:, :, 0])
                  for image in (frame[15:420, 1000:1910], features.feature_dict[name].mat))
    return float(cv2.matchTemplate(page, mark, cv2.TM_CCOEFF_NORMED).max()) >= .80


def _prompt_key_f(frame, task, expected_label):
    """核对交互提示按键为 F：先认键帽图案，没认出再读字；漏读时仅用完整交互条精确补证，冲突键绝不放行。"""
    if f_prompt(frame):
        return True
    key = _text(frame, task, (913, 533, 983, 599))
    if key:
        return key == 'F'
    return _text(frame, task, (870, 505, 1310, 610)) == 'F' + expected_label


def entry_action(frame, task, hit, level=None):
    """返回 (动作名称, 客户区坐标或 esc/f)，经由「待办事项」进入旅馆，所有消费与未知页均不给动作。"""
    if frame is None or frame.shape[:2] != (1080,1920) or task is None:
        return None
    header = _text(frame,task,(100,29,297,98))
    if HOTEL in header and TODO_TITLE not in header:
        if difficulty.level_in(header):
            reg = _registration(frame, task)
            if reg is not None:
                return reg
            return renew_action(frame, task)
        if level is None:
            level = getattr(task, 'config', {}).get(difficulty.LEVEL, difficulty.LEVELS[0])
        return lobby_level(frame, task, level)

    interaction = _text(frame,task,(1050,537,1300,590))
    if interaction in (HOTEL,'开启战斗') and _prompt_key_f(frame, task, interaction):
        if interaction == HOTEL:
            return '进入希尔伯特旅馆', 'f'
        if (re.fullmatch(r'1/[1-9][0-9]*', _text(frame,task,(49,111,160,187)).replace('进度',''))
                and difficulty.level_in(_text(frame,task,(50,238,370,276)))
                and _start_line(frame, task)):
            return '第一房开启战斗', 'f'
        return None

    todo_action, _ = todo_entry_inspect(frame, task)
    if todo_action is not None:
        return todo_action
    if _todo_header(frame, task)[0]:
        return None

    todo_pos = _menu_todo_pos(frame, task, hit)
    if todo_pos is not None:
        return '打开待办事项', todo_pos

    # 左上、右下（或左侧）、右上三处都认到才算大世界，和日常检查战斗设置同一套核对。
    mode = battle_mode.classify(hit, lambda: hud_key(frame, _features(task)),
                                tab_key=lambda: hud_key(frame, _features(task), 'hud_tab'))
    if mode and mode[0] == 'world':
        return '打开主菜单', 'esc'
    return None


def outside_run(frame, task, hit):
    """已不在这一局里：旅馆大厅、登记页或大世界、主菜单。能「续订客房」的登记页只是保留了进度，不算。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return False
    if page_level(frame, task):
        return _text(frame, task, (1539,953,1742,1026)) in REGISTER_BUTTONS
    action = entry_action(frame, task, hit)
    return bool(action and action[0] in (*OPEN_LEVEL, '打开主菜单', '打开待办事项'))


def room_start(frame, task):
    """This is not a generic F action; the runtime also binds it to the room counter."""
    if (_text(frame, task, (1050,537,1300,590)) != '开启战斗'
            or not _start_line(frame, task)):
        return False
    # 红毯上孤立的 F 常被 OCR 丢弃。仅在漏读时用完整交互条补证，冲突键不放行。
    return _prompt_key_f(frame, task, '开启战斗')


def start_waiting(frame, task, renewed):
    """这间要走到沙漏旁按 F 才开打，现在还没有 F 提示。

    左上角只写「开启战斗」时，续订回来的（renewed）才算：从门走进会自己开打的房间，头一秒写的也是这句。"""
    return (getattr(frame, 'shape', ())[:2] == (1080, 1920)
            and bool(_start_line(frame, task, START_LINES if renewed else START_LINES[:1]))
            and not _text(frame, task, (913,533,983,599)) and not _text(frame, task, (1050,537,1300,590)))


def _renew_scale(frame):
    """按同排难度栏的白字分别还原偏暗的通道。白字和底色分不开时沿用原色。"""
    import numpy as np
    dark, span = difficulty.levels(frame)
    if span < 90 or dark + span < 160:
        return np.ones(3)
    white = np.percentile(frame[940:996, 73:1350, :3], 99.25, axis=(0, 1))
    scale = white / (231, 250, 255)
    scale[scale >= .96] = 1
    return scale


def renew_action(frame, task, expected=None) -> tuple[str, tuple[int, int]] | None:
    """保留进度后的旅馆登记页，严格核对「续订客房」亮金按钮后再点击重进。"""
    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not callable(getattr(task, 'ocr', None))):
        return None
    if not page_level(frame, task):
        return None
    if expected and not _tier_title(frame, task, expected):
        return None
    label = _text(frame, task, (1635, 953, 1850, 1026))
    # 偏冷时右边框会被读成 H。只在这种情况下避开边框，分别核对两个按钮。
    if label == '续订客房H' and _text(frame, task, (1439, 960, 1592, 1016)) == '终止并结算':
        label = _text(frame, task, (1648, 960, 1832, 1016))
    if label != '续订客房':
        return None
    # 左侧「终止并结算」是深底；只允许点击右侧两翼均亮金的「续订客房」。
    scale = _renew_scale(frame)
    left = (frame[972:1004, 1520:1580, :3] / scale).clip(max=255)
    if left.min(axis=2).mean() > 110:
        return None
    for x in (1648, 1792):
        wing = frame[972:1004, x:x+40, :3]
        part = (wing / scale).clip(max=255)
        blue, green, red = part.mean(axis=(0, 1))
        if part.min(axis=2).mean() < 115 or green < 155 or red <= blue + 8:
            return None
        # 和选牌确认一样，不能把原本灰色的按钮补成金色。
        if wing[:, :, 2].mean() <= wing[:, :, 0].mean():
            return None
    return '续订客房', (1742, 988)


def renew_tier(frame, task) -> str | None:
    """读取续订客房界面当前锁定的难度档位，要求高亮槽与右侧标题一致。"""
    slots = difficulty.read_slots(frame)
    if not slots:
        return None
    selected, _ = slots
    return selected if _tier_title(frame, task, selected) else None
