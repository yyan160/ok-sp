"""希尔伯特旅馆「选择角色」自动选人排位决策模块（纯视觉零输入）。

职责边界：
- 仅分析 1920×1080 归一化画面并给出下一步单步操作 `(label, (x, y))` 或核验完成的 `TeamState`，
  不直接发送键鼠输入，也不做任何战斗切人操作。
- 开启自动选人后由 `pick_step` 按主 C 配队，再配击破、生存、辅助各一名，规则在 hotel_lineup。
- 填了「旅馆目标阵容」时由 `plan_roster_step` 按头像把指定的 1~4 号位放进底部 4 个槽位（1 号为主控），
  若发现槽位错位、顺序不符或存在未知占位，优先点击清空按钮后按 1→4 顺序逐槽填入并逐帧核验。
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re
from typing import Iterable

import numpy as np

from src.daily_flow.reconnect import monotonic
from src.daily_flow.char_catalog import BY_SLUG, ELEMENT_ZH, resolve_character
from src.daily_flow.char_recog import (
    _LEVEL_RE,
    HOTEL_CLEAR_BUTTON,
    HOTEL_REGISTER_BUTTON,
    HOTEL_SLOT_CENTERS,
    ROSTER_COLS,
    ROSTER_ROWS,
    CharacterRecognizer,
    RosterCard,
    SlotState,
    TeamState,
    select_lineup,
)
from src.daily_flow.modules import hotel_lineup
from src.daily_flow.ocr import read_region_words as _read
from src.resolution import normalize_frame

# 1920×1080 实机标定裁区
ROSTER_HEADER_BOX = (30, 35, 360, 95)        # 左上「选择角色」
LEAD_LABEL_BOX = (675, 920, 780, 960)        # 1 号槽正下方「主控角色」
BOTTOM_HINT_BOX = (680, 775, 1130, 830)      # 「需上阵1名主控角色和至少1名协战角色」
REGISTER_LABEL_BOX = (1615, 955, 1815, 1020) # 右下「登记入住」文字区
REGISTER_WINGS = ((1580, 972, 1645, 1004), (1785, 972, 1848, 1004))

# 配置键名
CFG_AUTO_ROSTER = '旅馆自动选人'
CFG_LEAD = '主 C'
FOLLOW = '跟随队伍'
CFG_LINEUP = '旅馆目标阵容'
CFG_ELEMENT = '旅馆偏好属性'
CFG_STYLE = '旅馆流派偏好'
CFG_AUTO_REGISTER = '选人后自动登记'

_ELEMENT_BY_ZH = {zh: slug for slug, zh in ELEMENT_ZH.items()}
_ELEMENT_CHOICES = ['自动', *ELEMENT_ZH.values()]
_STYLE_CHOICES = ['自动', '高频', '低频', '破韧', '持续', '异常', '直伤', '真伤', '协战', '生存']
_SEP_RE = re.compile(r'[,，、/|;\s]+')


@dataclass(frozen=True)
class RosterDecision:
    page_matched: bool
    status: str  # not_roster_page | select_card | focus_slot | clear_slots | register | ready | blocked | unavailable
    action: tuple[str, tuple[int, int]] | None
    cards: tuple[RosterCard, ...] = ()
    slots: tuple[SlotState, ...] = ()
    target: tuple[RosterCard, ...] = ()
    team: TeamState | None = None
    missing: tuple[str, ...] = ()
    reason: str = ''


def configure(task) -> None:
    """为旅馆任务注册可选的选人排位配置项（不影响原有配置键）。"""
    task.default_config.update({
        CFG_AUTO_ROSTER: False,
        CFG_LEAD: FOLLOW,
        CFG_LINEUP: '',
        CFG_AUTO_REGISTER: True,
    })
    task.config_type[CFG_LEAD] = {'type': 'drop_down', 'options': [FOLLOW, '灰姑娘', '侦探', '阿芙', '雷可司', '边沁']}
    if hasattr(task, 'config_description'):
        task.config_description[CFG_AUTO_ROSTER] = '关闭时不改队伍。开启后按主 C 和队友练度配队。'
        task.config_description[CFG_LEAD] = '跟随队伍时按实际主控选牌，自动组新队用灰姑娘。'
        task.config_description[CFG_LINEUP] = (
            '按 1~4 号位顺序填写角色名（逗号分隔，如：灰姑娘,汀思黎,馨西亚二世,法索）；留空则自动选人。'
        )
        task.config_description[CFG_AUTO_REGISTER] = (
            '关闭后仅完成选人排位并停在「选择角色」页，方便外部脚本接管。'
        )


def parse_lineup_spec(raw: str | Iterable[str] | None) -> tuple[str, ...]:
    """解析逗号/顿号/空格分隔的目标阵容名单，去重保序。"""
    if not raw:
        return ()
    tokens = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    seen: set[str] = set()
    for item in tokens:
        if not isinstance(item, str):
            continue
        for part in _SEP_RE.split(item.strip()):
            part = part.strip()
            if not part:
                continue
            info = resolve_character(part)
            key = info.slug if info else part
            if key not in seen:
                seen.add(key)
                out.append(part)
    return tuple(out)


def lead_setting(cfg):
    """指定的主控、是否来自目标阵容。跟随队伍时照旧按实际主控选牌。"""
    if cfg.get(CFG_LEAD, FOLLOW) == FOLLOW:
        return None, False
    lineup = parse_lineup_spec(cfg.get(CFG_LINEUP))
    info = resolve_character(lineup[0] if lineup else cfg.get(CFG_LEAD))
    return (info.slug if info else None), bool(lineup)


def parse_element_pref(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    key = raw.strip()
    if not key or key == '自动':
        return None
    if key in _ELEMENT_BY_ZH:
        return _ELEMENT_BY_ZH[key]
    low = key.casefold()
    return low if low in ELEMENT_ZH else None


def parse_style_pref(raw: str | Iterable[str] | None) -> tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, str):
        parts = [p.strip() for p in _SEP_RE.split(raw.strip()) if p.strip() and p.strip() != '自动']
        return tuple(parts)
    return tuple(str(p).strip() for p in raw if str(p).strip() and str(p).strip() != '自动')


def _text(frame: np.ndarray, task, box: tuple[int, int, int, int]) -> str:
    return ''.join(_read(frame, task, *box))


def _norm_frame(frame) -> np.ndarray | None:
    shape = getattr(frame, 'shape', ())
    if len(shape) != 3 or shape[2] < 3 or not hasattr(frame, '__array_interface__'):
        return None
    if shape[:2] == (1080, 1920):
        return frame[:, :, :3]
    try:
        return normalize_frame(frame)[:, :, :3]
    except Exception:
        return None


def is_roster_page(frame, task) -> bool:
    """双锚点核验当前画面为旅馆「选择角色」页面。"""
    img = _norm_frame(frame)
    if img is None or task is None or not callable(getattr(task, 'ocr', None)):
        return False
    header = _text(img, task, ROSTER_HEADER_BOX)
    if '选择角色' not in header:
        return False
    lead_label = _text(img, task, LEAD_LABEL_BOX)
    if '主控' in lead_label:
        return True
    hint = _text(img, task, BOTTOM_HINT_BOX)
    return '主控角色' in hint or '协战角色' in hint


def detect_focused_slot(frame: np.ndarray, *, centers: tuple[tuple[int, int], ...] = HOTEL_SLOT_CENTERS) -> int | None:
    """检测底部 4 槽上方金色向下小箭头 `∨`，返回当前焦点槽位索引 (0..3)。"""
    img = _norm_frame(frame)
    if img is None:
        return None
    scores: list[int] = []
    for cx, cy in centers:
        # 箭头在圆槽上方 46..64px 处（1080p 下 y=828..846, x=cx-14..cx+14）
        patch = img[max(0, cy - 64):max(0, cy - 46), max(0, cx - 14):min(1920, cx + 14)]
        if patch.size == 0:
            scores.append(0)
            continue
        b, g, r = patch[:, :, 0].astype(np.int16), patch[:, :, 1].astype(np.int16), patch[:, :, 2].astype(np.int16)
        # 亮金/奶白色箭头像素：高亮度且偏暖（r >= b - 10, g > 170, r > 180）
        lit = int(((r > 180) & (g > 170) & (r >= b - 10)).sum())
        scores.append(lit)
    best_idx = int(np.argmax(scores))
    best = scores[best_idx]
    others = [v for i, v in enumerate(scores) if i != best_idx]
    second = max(others) if others else 0
    if best >= 18 and best >= second * 2 + 10:
        return best_idx
    return None


def register_button_ready(frame: np.ndarray, task) -> bool:
    """核验右下角「登记入住」按钮已激活（非灰底禁用态）。"""
    img = _norm_frame(frame)
    if img is None or task is None or not callable(getattr(task, 'ocr', None)):
        return False
    if _text(img, task, REGISTER_LABEL_BOX) != '登记入住':
        return False
    for x0, y0, x1, y1 in REGISTER_WINGS:
        wing = img[y0:y1, x0:x1]
        if wing.size == 0:
            return False
        # 禁用灰底平均亮度低（<95）；激活金色/高亮按钮两翼高亮度且偏暖或高亮白
        if float(wing.mean()) < 120.0 or float((wing.max(axis=2) > 155).mean()) < 0.55:
            return False
    return True


def _resolve_missing_desired(desired: Iterable[str], cards: Iterable[RosterCard]) -> tuple[str, ...]:
    present = {c.slug for c in cards}
    missing: list[str] = []
    for raw in desired:
        info = resolve_character(raw)
        if info is None or info.slug not in present:
            missing.append(raw)
    return tuple(missing)


def plan_roster_step(
    frame,
    task,
    *,
    recognizer: CharacterRecognizer | None = None,
    desired: Iterable[str] = (),
    preferred_element: str | None = None,
    preferred_tags: Iterable[str] = (),
    size: int = 4,
    read_levels: bool = False,
    auto_register: bool = True,
    allow_clear: bool = True,
    strict_desired: bool = False,
) -> RosterDecision:
    """分析当前选人页并输出下一步精准动作。

    排位策略：
    1. 校验画面为「选择角色」页；
    2. 识别左侧 4×5 角色网格并调用 `select_lineup()` 确定目标 1~4 号位顺序；
    3. 识别底部 4 个圆槽当前上阵状态；
    4. 若已有任意槽位与目标顺序不符或身份不明 → 先点清空按钮，保证后续按 1→4 精准落位；
    5. 若所有已上阵槽位均在正确位置上且尚未填满 → 核对焦点槽位，焦点偏离则先点目标空槽，
       否则点击下一个待上阵角色卡片；
    6. 若目标槽位全部逐一核验到位 → 返回完整 `TeamState`，按 `auto_register` 决定点击登记入住或返回 ready。
    """
    img = _norm_frame(frame)
    if img is None or not is_roster_page(img, task):
        return RosterDecision(False, 'not_roster_page', None, reason='非选人页面')

    recog = recognizer or CharacterRecognizer()
    if not recog.avatars:
        return RosterDecision(True, 'unavailable', None, reason='缺少角色头像模板，请关闭自动选人并手动选人。')
    cards = tuple(recog.recognize_roster_grid(img, task=task, read_levels=read_levels))
    if len(cards) < 2:
        return RosterDecision(True, 'blocked', None, cards=cards, reason=f'左侧仅识别到 {len(cards)} 名角色，不足 2 人')

    desired_list = parse_lineup_spec(desired)
    missing = _resolve_missing_desired(desired_list, cards)
    if strict_desired and missing:
        return RosterDecision(
            True, 'blocked', None, cards=cards, missing=missing,
            reason=f'指定角色未在当前列表识别到：{"、".join(missing)}',
        )

    target_size = max(2, min(4, int(size), len(cards)))
    target = tuple(select_lineup(
        cards,
        desired=desired_list,
        preferred_element=parse_element_pref(preferred_element),
        preferred_tags=parse_style_pref(preferred_tags),
        size=target_size,
    ))
    if len(target) < 2:
        return RosterDecision(True, 'blocked', None, cards=cards, target=target, reason='未能选出至少 2 名有效角色')

    slots = tuple(recog.recognize_hotel_slots(img))
    n = len(target)
    target_slugs = [c.slug for c in target]

    # 检查是否存在未知占位、多余占位或错位占位
    mismatch_reason = None
    for slot in slots:
        if not slot.occupied:
            continue
        if slot.slug is None:
            mismatch_reason = f'{slot.index + 1}号槽已占用但无法确认角色'
            break
        if slot.index >= n:
            mismatch_reason = f'多余槽位 {slot.index + 1} 存在角色 {slot.zh_name}'
            break
        if slot.slug != target_slugs[slot.index]:
            expected_zh = BY_SLUG[target_slugs[slot.index]].zh_name
            mismatch_reason = f'{slot.index + 1}号槽当前为 {slot.zh_name}，期望 {expected_zh}'
            break

    if mismatch_reason:
        if allow_clear:
            return RosterDecision(
                True, 'clear_slots', ('清空编队', HOTEL_CLEAR_BUTTON),
                cards=cards, slots=slots, target=target, missing=missing,
                reason=mismatch_reason,
            )
        return RosterDecision(
            True, 'blocked', None,
            cards=cards, slots=slots, target=target, missing=missing,
            reason=mismatch_reason,
        )

    # 找第一个尚未上阵的目标槽位
    next_idx = next((i for i in range(n) if not slots[i].occupied), None)
    if next_idx is not None:
        focused = detect_focused_slot(img)
        if focused is None:
            return RosterDecision(True, 'blocked', None, cards=cards, slots=slots, target=target,
                                  reason='无法确认当前焦点槽位，暂停选人。')
        if focused != next_idx:
            return RosterDecision(
                True, 'focus_slot', (f'选中{next_idx + 1}号槽位', HOTEL_SLOT_CENTERS[next_idx]),
                cards=cards, slots=slots, target=target, missing=missing,
                reason=f'当前焦点在 {focused + 1} 号槽，需切回 {next_idx + 1} 号槽',
            )
        card = target[next_idx]
        return RosterDecision(
            True, 'select_card', (f'上阵{next_idx + 1}号位{card.zh_name}', card.center),
            cards=cards, slots=slots, target=target, missing=missing,
            reason=f'准备上阵 {next_idx + 1} 号位：{card.zh_name}',
        )

    # 全部目标槽位均已核验到位！
    members = tuple(target_slugs + [None] * (4 - n))
    confs = [slots[i].score for i in range(n) if slots[i].score > 0]
    team = TeamState(
        active=target_slugs[0],
        members=members,
        source='hotel_slots',
        confidence=min(confs) if confs else 1.0,
    )
    if auto_register:
        if register_button_ready(img, task):
            return RosterDecision(
                True, 'register', ('选人登记入住', HOTEL_REGISTER_BUTTON),
                cards=cards, slots=slots, target=target, team=team, missing=missing,
                reason='目标阵容核验到位，登记入住',
            )
        return RosterDecision(
            True, 'ready', None,
            cards=cards, slots=slots, target=target, team=team, missing=missing,
            reason='目标阵容已到位，等待登记入住按钮激活',
        )
    return RosterDecision(
        True, 'ready', None,
        cards=cards, slots=slots, target=target, team=team, missing=missing,
        reason='目标阵容已核验到位（未启用自动登记）',
    )


# ---- 自动配队 ----
# 卡片上没有名字，只有「Lv.50」；点一下卡片就上阵，名字和标签写在右边。所以先读全部等级，再只点用得上的卡，
# 点完看名字认人，点错的再点一次取下。改已有队伍前先用头像确认原主控和要换上的人。
CARD_BADGE = 106, 0, 132, 24       # 相对卡片左上角：上阵后右上有白色「−」
CARD_LEVEL = 18, 118, 114, 154     # 相对卡片左上角：下面的「Lv.50」
ROLE_BOX = 690, 118, 830, 158      # 「主控角色」「协战角色」，点过卡片才有
LEAD_NAME = 1120, 540, 1460, 610
PARTNER_NAME = 848, 604, 1090, 650
PARTNER_TAGS = 1180, 352, 1500, 394
ADVISED = 1780, 182, 1880, 214     # 登记页「推荐队伍等级」那一行的「等级40」
STUCK_SECONDS = 20  # 没反应的点击，旅馆流程隔 2 秒补点，最多 3 次；补完还留了一倍的时间


class Picks:
    """这一次配队看到的东西。卡位是 (行, 列)，打开选人页后顺序不变。"""
    def __init__(self, advised=None):
        self.advised = advised
        self.levels = {}  # 卡位 → 等级，按页面顺序
        self.order = []   # 找主控时先点谁
        self.missing = False  # 已经提示过没找到指定的主 C
        self.known = {}   # 点开看过的：卡位 → (名字, 标签)；只在主控位看过的没有协战标签，是 None
        self.slots = {}   # 已上阵的：卡位 → 编队槽 0..3
        self._last = None, None, None
        self.seen, self.moved = set(), 0.  # 到过的样子，和上次出现新样子的时间

    def stuck(self, slots):
        """认出的人和编队变成没见过的样子才算进展：点了没反应、一直看不清、来回点同几步，都不算。"""
        now, state = monotonic(), (bool(self.levels), frozenset(self.known), frozenset(self.slots.items()), slots)
        if state not in self.seen:
            self.seen.add(state)
            self.moved = now
        return now - self.moved > STUCK_SECONDS

    def twice(self, frame, what, value):
        """在两张不同的画面上连着读到一样的才算数。"""
        seen, old, before = self._last
        self._last = frame, what, value
        return seen is not frame and (old, before) == (what, value)

    def person(self, cell, lead=None):
        name, tags = self.known.get(cell, ('', None))
        if tags is None and not hotel_lineup.listed(name, lead):
            return hotel_lineup.Person(self.levels[cell], '?')
        return hotel_lineup.person(name, self.levels[cell], tags or (), lead)

    def slug(self, cell):
        info = resolve_character(self.known.get(cell, ('',))[0])
        return info.slug if info else None

    def seat(self, worn, filled):
        """对上谁在几号槽。取下一个人后，不管后面的人往不往前补，先后次序都不变。"""
        taken = [i for i, full in enumerate(filled) if full]
        old = sorted((c for c in worn if c in self.slots), key=self.slots.get)
        new = [c for c in worn if c not in self.slots]
        if new:
            free = [i for i in taken if i not in self.slots.values()]
            if len(new) > 1 or len(free) != 1:
                return False
            self.slots = {c: self.slots[c] for c in old} | {new[0]: free[0]}
        else:
            self.slots = dict(zip(old, taken))
        return True


def start_picking(frame, task) -> None:
    """在登记页点「配置阵容」时调用：记下推荐队伍等级，重新开始配队。"""
    found = re.search(r'\d{1,3}', _text(frame, task, ADVISED)) if frame is not None else None
    task._hotel_picks = Picks(int(found.group()) if found else None)


def _corner(cell):
    return ROSTER_COLS[cell[1]], ROSTER_ROWS[cell[0]]


def _at(cell, box):
    x, y = _corner(cell)
    return x + box[0], y + box[1], x + box[2], y + box[3]


def _worn(img, cell) -> bool:
    x, y, r, b = _at(cell, CARD_BADGE)
    return float((img[y:b, x:r].min(axis=2) > 200).mean()) > .4  # 实测有「−」.77 以上，没有 0


def _stand_in(picks, cfg):
    """列表里没有想找的主控，按定位、等级、偏好属性和流派选。"""
    cards = []
    for cell in picks.levels:
        info = BY_SLUG.get(picks.slug(cell) or '')
        if info:
            x, y = _corner(cell)
            cards.append(RosterCard(*cell, info.slug, info.zh_name, info.element, (x + 66, y + 63),
                                    (x, y, x + 132, y + 126), 1., 0., 1., picks.levels[cell]))
    best = select_lineup(cards, size=1)
    return (best[0].row, best[0].col) if best else max(picks.levels, key=picks.levels.get)


def pick_step(frame, task, recognizer: CharacterRecognizer, *, auto_register: bool = True) -> RosterDecision:
    """先选主控，再配击破、生存、辅助各一名，见 hotel_lineup。"""
    img = _norm_frame(frame)
    if img is None or not is_roster_page(img, task):
        return RosterDecision(False, 'not_roster_page', None, reason='非选人页面')

    def wait(reason):
        return RosterDecision(True, 'blocked', None, reason=reason)

    def click(status, label, point, reason):
        return RosterDecision(True, status, (label, point), reason=reason)

    def card(cell, label, reason):
        x, y = _corner(cell)
        return click('select_card', f'{label}（第{cell[0] + 1}排第{cell[1] + 1}个）', (x + 66, y + 63), reason)

    def submit(team, reason):
        if auto_register and register_button_ready(img, task):
            return RosterDecision(True, 'register', ('选人登记入住', HOTEL_REGISTER_BUTTON), team=team, reason=reason)
        return RosterDecision(True, 'ready', None, team=team,
                              reason=reason + ('，等「登记入住」亮起' if auto_register else '（未启用自动登记）'))

    picks = task._hotel_picks
    cfg = task.config
    chosen, _ = lead_setting(cfg)
    target = chosen or hotel_lineup.LEAD
    target_name = BY_SLUG[target].zh_name
    clear = click('clear_slots', '清空编队', HOTEL_CLEAR_BUTTON, '编队里有不完整或认不准的人，清空后重新选')
    filled = [not CharacterRecognizer._is_empty_plus_slot(img[y - 46:y + 46, x - 46:x + 46])
              for x, y in HOTEL_SLOT_CENTERS]
    if not picks.levels:  # 还没动过手，槽里的人是玩家自己放的
        levels = {}
        for cell in ((r, c) for r in range(len(ROSTER_ROWS)) for c in range(len(ROSTER_COLS))):
            found = _LEVEL_RE.search(_text(img, task, _at(cell, CARD_LEVEL)))
            if found:
                levels[cell] = int(found.group(1))
        # 刚打开时编队槽从右边滑进来。要换主控时，原主控和新主控的卡位也要连续两眼一致。
        configured = chosen and filled[0] and any(filled[1:])
        old_lead = new_cell = None
        if configured:
            current = recognizer.recognize_heads(img, HOTEL_SLOT_CENTERS, 'hotel_slots')
            old_lead = current.active if current else None
            if old_lead and old_lead != chosen and len(levels) >= 2:
                new_cell = next(((c.row, c.col) for c in recognizer.recognize_roster_grid(img)
                                 if c.slug == chosen and c.margin > 0 and (c.row, c.col) in levels), None)
        stable = picks.twice(frame, 'levels', (filled, levels, old_lead, new_cell))
        if not stable or (not configured and len(levels) < 2):
            return wait(f'正在读角色等级，读到 {len(levels)} 个')
        if configured:
            if new_cell is not None:
                return replace(clear, reason=f'改用{target_name}当主控，重新配队')
            if old_lead and old_lead != chosen and not picks.missing:
                task.log_info(f'没找到{target_name}，保留原队伍，这局按{BY_SLUG[old_lead].zh_name}选牌')
                picks.missing = True
            return submit(current, '已经配好队伍，不改动')
        if all(filled):
            return submit(recognizer.recognize_heads(img, HOTEL_SLOT_CENTERS, 'hotel_slots'), '已经配好四个人，不改动')
        if any(filled):
            return clear
        picks.levels = levels
        cells = list(levels)
        picks.order = [cells[i] for i in recognizer.rank_cards(img, target, [_corner(c) for c in cells])]

    worn = [cell for cell in picks.levels if _worn(img, cell)]
    if len(worn) != sum(filled):
        return wait('编队和角色列表还对不上，等画面稳定')
    if worn and not filled[0] or not picks.seat(worn, filled):
        return clear

    for cell in worn:  # 刚点上去的人，看右边写的是谁
        leads = picks.slots[cell] == 0
        if cell in picks.known if leads else picks.person(cell, chosen).kind != '?':
            continue
        name = _text(img, task, LEAD_NAME if leads else PARTNER_NAME)
        tags = None if leads else _read(img, task, *PARTNER_TAGS)
        others = {known[0] for c, known in picks.known.items() if c != cell}
        if (_text(img, task, ROLE_BOX) != ('主控角色' if leads else '协战角色') or not name or name in others
                or tags == () and not hotel_lineup.listed(name, chosen) or not picks.twice(frame, cell, (name, tags))):
            return wait('正在看刚上阵的是谁')
        picks.known[cell] = name, tags

    def called(cell):
        return f'{picks.known.get(cell, ("还不知道是谁",))[0]} Lv.{picks.levels[cell]}'

    focus = detect_focused_slot(img)
    lead = next((cell for cell, slot in picks.slots.items() if slot == 0), None)
    found = next((cell for cell in picks.known if picks.slug(cell) == target), None)
    unseen = [cell for cell in picks.order if cell not in picks.known]
    wanted = found or (unseen[0] if unseen else _stand_in(picks, cfg))
    if lead is None:
        if focus != 0:
            return click('focus_slot', '选中1号槽位', HOTEL_SLOT_CENTERS[0], '先选主控')
        return card(wanted, '上阵1号位', f'找{target_name}' if unseen and found is None else
                    f'主控 {called(wanted)}' + ('' if found else f'：角色列表里没有{target_name}，按定位和等级代替'))
    if lead != wanted:
        return card(lead, '撤下1号位', f'{called(lead)} 不是要用的主控，取下')

    partner_for = picks.slug(lead) if chosen else None
    people = {cell: picks.person(cell, partner_for) for cell in picks.levels if cell != lead}
    team = hotel_lineup.choose(people, hotel_lineup.trained_level(picks.advised, picks.levels[lead]))
    extra = [cell for cell in worn if cell != lead and cell not in team]
    rest = [cell for cell in team if cell not in worn]
    if rest and not all(filled):
        slot = focus if focus is not None and not filled[focus] else None
        if slot is None:
            slot = filled.index(False)
            return click('focus_slot', f'选中{slot + 1}号槽位', HOTEL_SLOT_CENTERS[slot], '选中空的编队槽')
        return card(rest[0], f'上阵{slot + 1}号位', called(rest[0]))
    if extra:
        return card(extra[0], f'撤下{picks.slots[extra[0]] + 1}号位', f'{called(extra[0])} 换成更合适的人')
    seated = sorted(picks.slots, key=picks.slots.get)
    members = tuple(picks.slug(cell) for cell in seated) + (None,) * (4 - len(seated))
    return submit(TeamState(members[0], members, 'names', 1., complete=all(members)),
                  '队伍配好：' + '、'.join(map(called, seated)))


def roster_action(
    frame,
    task,
    *,
    recognizer: CharacterRecognizer | None = None,
) -> RosterDecision | None:
    """按 `task.config` 自动执行选人排位决策；若未开启自动选人则返回 None。"""
    cfg = getattr(task, 'config', None) or {}
    if not cfg.get(CFG_AUTO_ROSTER, False):
        return None
    auto_register = bool(cfg.get(CFG_AUTO_REGISTER, True))
    if getattr(task, '_hotel_picks', None) is None:
        task._hotel_picks = Picks()
    if parse_lineup_spec(cfg.get(CFG_LINEUP, '')):
        decision = plan_roster_step(
            frame,
            task,
            recognizer=recognizer,
            desired=cfg.get(CFG_LINEUP, ''),
            auto_register=auto_register,
        )
    else:
        decision = pick_step(frame, task, recognizer or CharacterRecognizer(), auto_register=auto_register)
    if not decision.page_matched:
        return None
    if task._hotel_picks.stuck(tuple((slot.occupied, slot.slug) for slot in decision.slots)):
        step = decision.action[0] if decision.action else decision.reason
        return replace(decision, status='unavailable', action=None,
                       reason=f'选人页 {STUCK_SECONDS} 秒没有进展，停在「{step}」。')
    return decision
