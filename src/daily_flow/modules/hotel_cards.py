"""希尔伯特旅馆战后三选一。每帧只给出一个候选操作，不发送输入。"""
from src.daily_flow.modules import hotel_policy, hotel_refresh
from src.daily_flow.modules.hotel_catalog import exact_item
from src.daily_flow.ocr import read_region_words as _read
from src.daily_flow.modules.hotel_special import (
    CHOICE_CONFIRM, ROOM_TITLE, choice_button, choice_key, choice_light, choice_scale,
)
from src.daily_flow.modules.hotel_strategy import (
    CFG_AUTO_REFRESH,
    CFG_SMART_CARDS,
    choose_card_index,
    remember_selection,
    should_refresh,
)

CARD_CENTERS = ((506, 512), (960, 512), (1416, 512))
NAME_X = CENTERS = (506, 962, 1416)
CLICK_X = tuple(p[0] for p in CARD_CENTERS)
BUFF_KINDS = frozenset(('催化剂', '礼宾卡'))

def picking(frame, task):
    """三选一页是哪一类牌，不是就返回 None。1、2、3 键帽都在才去读标题，别的画面几乎不花时间。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920) or not hasattr(frame, '__array_interface__'):
        return None
    scale = choice_scale(frame)
    for x in CENTERS:
        key = choice_key(frame, x, scale)
        if not 55 <= (key > 120).sum() <= 340 or (key < 75).mean() < .20:
            return None
    title = ''.join(_read(frame, task, *ROOM_TITLE))
    return title[:-2] if title in ('催化剂选择', '礼宾卡选择', '纪念品选择') else None


def card_names(frame, task, kind='礼宾卡') -> tuple[str, str, str] | None:
    """只读标题带，避免把卡面说明里的其他牌名当作标题。"""
    if not callable(getattr(task, 'ocr', None)):
        return None
    # 催化剂标题在 720p 客户区 y≈305，归一化后约 458。
    top, bottom = (426, 490) if kind == '催化剂' else (393, 456)
    return tuple(''.join(_read(frame, task, x - 126, top, x + 126, bottom)) for x in NAME_X)


def group_names(frame, task, kind):
    """只用三张不同的、本类已知的完整牌名区分同房不同组。"""
    if kind not in BUFF_KINDS:
        return None
    names = card_names(frame, task, kind)
    if not names or len(names) != 3:
        return None
    items = tuple(exact_item(kind, name) for name in names)
    canonical = tuple(item.name for item in items if item is not None)
    return canonical if len(set(canonical)) == 3 else None


def cards_action(frame, task, *, selected_x=None, pending_kind=None, team=None, preferred_tags=(), picked_tags=(), smart=None) -> tuple[str, tuple[int, int]] | None:
    """识别催化剂/礼宾卡三选一页。

    先按用户设置筛选候选，智能评分只在同一优先级内生效，
    但确认前仍严格核验目标卡亮边、其余两卡未高亮以及金色 F 确认按钮无费用遮挡。
    """
    shape = getattr(frame, 'shape', ())
    if (len(shape) != 3 or shape[:2] != (1080, 1920) or shape[2] < 3
            or not hasattr(frame, '__array_interface__') or not callable(getattr(task, 'ocr', None))):
        return None

    # 两种页面的槽位略有横向差异。先核对 1、2、3 键帽都在，排除确认后的单卡动画。
    centers = NAME_X
    scale = choice_scale(frame)
    for x in centers:
        key = choice_key(frame, x, scale)
        # 选中后的流光会照亮键帽外侧，核对键帽内部的暗底和数字。
        inner = key[6:24,12:36]
        if (not 55 <= (key > 120).sum() <= 340
                or ((key < 75).mean() < .42 and not (
                    (inner < 75).mean() >= .35 and (inner > 120).sum() >= 35))):
            return None

    title = ''.join(_read(frame, task, 1345, 29, 1479, 87))
    if title not in ('查看催化剂', '查看礼宾卡'):
        return None
    kind = title[2:]
    for x in centers:
        # 礼宾卡说明是浅色纸面，催化剂说明是蓝底亮字，三列应与标题一致。
        ratio = (choice_light(frame[501:576, x-105:x+105, :3], scale) > 165).mean()
        if kind == '礼宾卡' and ratio < .58:
            return None
        if kind == '催化剂' and not .015 < ratio < .40:
            return None

    button = choice_button(frame, task, kind)
    if pending_kind is not None and pending_kind != kind:
        # 已切到另一类完整、免费的未选择页面：旧卡位不能替新页确认。
        if pending_kind not in BUFF_KINDS or selected_x not in CLICK_X or button != '选择':
            return None
        selected_x = None
    if not button or (selected_x is not None and button != '确认'):
        return None
    target_idx = 1
    names = None
    strategy = None
    cfg = getattr(task, 'config', None) or {}
    mode = cfg.get(hotel_policy.MODE, hotel_policy.OPTIONS[0])
    if selected_x is not None:
        if selected_x not in CLICK_X:
            return None
        target_idx = CLICK_X.index(selected_x)
    elif smart is not False:
        names = card_names(frame, task, kind)
        track = cfg.get(hotel_policy.TRACK, '通用')
        active_team = team if team is not None else getattr(task, '_hotel_team', None)
        use_smart = smart if smart is not None else cfg.get(CFG_SMART_CARDS, active_team is not None)
        slots = hotel_policy.candidates(kind, names, mode, priority=hotel_policy.priorities(task, kind),
                                        track=track,
                                        lead=getattr(active_team, 'active', None) if use_smart else None)
        target_idx = slots[0]
        if use_smart and len(slots) > 1:
            pref = preferred_tags or getattr(task, '_hotel_preferred_tags', ())
            picked = picked_tags or getattr(task, '_hotel_picked_tags', ())
            owned = getattr(task, '_hotel_owned', ())
            if (button == '选择' and cfg.get(CFG_AUTO_REFRESH, True)
                    and not getattr(task, '_hotel_refresh_page_blocked', False)):
                blocked = getattr(task, '_hotel_refresh_blocked', None) or set()
                screen_key = (kind, tuple(names or ()))
                if screen_key not in blocked:
                    ref = hotel_refresh.refresh_button(frame, task, kind)
                    if ref is not None:
                        ref_pt, free_left, ref_cost = ref
                        coins = hotel_refresh.ticket_balance(frame, task) if ref_cost > 0 else None
                        if ref_cost > 0 and (coins is None or coins < ref_cost):
                            ref_dec = None
                        else:
                            ref_dec = should_refresh(
                                kind, names, team=active_team, free_left=free_left,
                                cost=ref_cost, tickets=coins,
                                refresh_used=int(getattr(task, '_hotel_refresh_used', 0)),
                                priority=hotel_policy.priorities(task, kind),
                                preferred_tags=pref, picked_tags=picked, mode=mode,
                                owned=owned, preferred_track=track,
                            )
                        if ref_dec is not None and ref_dec.should_refresh:
                            info_set = getattr(task, 'info_set', None)
                            if callable(info_set):
                                info_set('旅馆选卡策略', ref_dec.reason)
                            return '刷新' + kind, ref_pt
            choice = choose_card_index(kind, names, team=active_team, preferred_tags=pref,
                                       picked_tags=picked, fallback_index=target_idx,
                                       eligible_indices=slots, mode=mode, owned=owned,
                                       preferred_track=track)
            if choice.used_strategy and choice.index in slots:
                target_idx = choice.index
                strategy = choice

    # 金色礼宾卡悬停时有大片金边，选中才有贯穿两侧的近白色光条。
    # 蓝/银色礼宾卡选中光边偏蓝白（min 通道较低但 b/g 通道高亮），兼容两种配色。
    raw_edges = [frame[270:403, x:r, :3] for x, r in (
        (322, 366), (651, 690), (784, 812), (1111, 1139), (1237, 1268), (1560, 1606))]
    edges = [choice_light(raw, scale) for raw in raw_edges]
    if kind == '礼宾卡':
        white = [edge > 220 for edge in edges]
        bright = [mask.any(axis=1).sum() for mask in white]
        conflict = [(mask[:,:-1] & mask[:,1:]).any(axis=1).sum() for mask in white]
        dark_limit, lit_limit = 50, 65
        if selected_x is not None and button == '确认' and min(bright[target_idx*2], bright[target_idx*2+1]) <= lit_limit:
            # 若目标卡是蓝/银色卡且其它卡无明确白光冲突，用蓝白通道复核选中态，避免因配色卡死。
            other_white = [conflict[i] for i in range(6) if i // 2 != target_idx]
            if max(other_white) <= dark_limit:
                b_lit = [(choice_light(raw[:, :, :2], scale[:2]) > 180).any(axis=1).sum()
                         for raw in raw_edges[target_idx*2:target_idx*2+2]]
                if min(b_lit) >= 10 and max(b_lit) >= 35:
                    bright[target_idx*2], bright[target_idx*2+1] = lit_limit + 1, lit_limit + 1
    else:
        bright = [(edge > 179).sum() for edge in edges]
        conflict = bright
        dark_limit, lit_limit = 60, 180
    if button == '选择' and selected_x is None:  # 按钮还是灰的就是一张都没选，亮边只是稀有度或鼠标停在上面
        remember_selection(task, kind, CLICK_X[target_idx], names, target_idx)
        info_set = getattr(task, 'info_set', None)
        if strategy is not None and callable(info_set):
            info_set('旅馆选卡策略', strategy.reason)
        return '选择' + kind, CARD_CENTERS[target_idx]
    if max(v for i, v in enumerate(conflict) if i // 2 != target_idx) > dark_limit:
        return None
    left, right = bright[target_idx * 2], bright[target_idx * 2 + 1]
    if button == '确认' and min(left, right) > lit_limit:
        return '确认' + kind, CHOICE_CONFIRM
    return None
