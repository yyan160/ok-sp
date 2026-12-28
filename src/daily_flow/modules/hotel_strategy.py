"""希尔伯特旅馆三档选牌策略引擎（催化剂 / 礼宾卡 / 纪念品）。

支持三档模式：
- 伤害：催化剂优先凑「重塑(T1->T2) / 熔铸(T2+T2->T3)」联动与高输出卡；
        礼宾卡尽量拿伤害加成/暴击/攻击/专属输出；
        纪念品有伤害选伤害，没伤害选钱（经济/招待券）。
- 平衡：前期催化剂与输出核心未成型时偏伤害和联动；成型后补辅助增伤与保命卡。
- 保守：优先防御、护盾、治疗、复活等保命卡，没有再选输出与经济。

同时保留队伍身份（`TeamState`）、跨卡点名联动（`CARD_SYNERGIES`）与本局已选牌记录。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from src.daily_flow.char_catalog import BY_SLUG, zh_name
from src.daily_flow.char_recog import TeamState
from src.daily_flow.modules import hotel_lead, hotel_policy
from src.daily_flow.modules.hotel_catalog import (
    CATALYST_PROFILE,
    CATALYSTS_BY_NAME,
    DAMAGE_KIND_ZH,
    PRIVILEGE_BY_NAME,
    PRIVILEGE_DAMAGE_KIND,
    CatalystInfo,
    CurioInfo,
    PrivilegeCardInfo,
    catalyst_binding,
    catalyst_damage_kind,
    catalyst_scale,
    catalyst_t2_form,
    exact_item as _exact_item,
    item_category,
    melt_partners,
    synergy_partners,
)

CFG_SMART_CARDS = '旅馆智能选卡'
CFG_AUTO_REFRESH = '自动刷新三选一'
LEGACY_AUTO_REFRESH = '自动使用免费刷新'
_PICKED_BONUSES = (2.0, 1.0, 0.5)
_HIGH_RISK_CURIOS = frozenset(('金枝之剪', '藏匿的尖刺'))
_PROTECT_NOTES = (
    '可重塑↑', '熔铸:', '绑定:', '联动:', '配礼宾', '配炼金药', '配双重灼烧',
    '配强运纸牌', '配噩梦侵蚀', '配加护勋章', '配幸运吊坠',
    '配训练的基础', '配异常药剂测试', '配饮鸩之鞭',
)
_PROTECT_CURIOS = frozenset(('秘密雪克杯', '警用餐盒'))
LEAD_CATALYST_SLOTS = 3


@dataclass(frozen=True)
class RefreshDecision:
    should_refresh: bool
    reason: str
    best_score: float = 0.0


@dataclass(frozen=True)
class BuildProfile:
    active: str | None
    members: frozenset[str]
    active_element: str | None
    team_elements: frozenset[str]
    tag_weights: dict[str, float]
    has_healer: bool
    has_support: bool
    active_style: str
    complete: bool                 # 队伍里的人都认出来了
    mode: str = '伤害'             # 伤害 | 平衡 | 保守
    owned: frozenset[str] = frozenset()
    owned_t2: frozenset[str] = frozenset()
    owned_lead_families: frozenset[str] = frozenset()
    has_damage_core: bool = False
    has_survival_pick: bool = False
    preferred_track: str = '通用'


@dataclass(frozen=True)
class CardChoice:
    index: int                     # 0=左卡, 1=中卡, 2=右卡
    matched_name: str | None
    scores: tuple[float, float, float]
    used_strategy: bool
    reason: str


def build_profile(
    team: TeamState | None,
    *,
    preferred_tags: Iterable[str] = (),
    picked_tags: Iterable[str] = (),
    mode: str | None = None,
    owned: Iterable[str] = (),
    preferred_track: str = '通用',
) -> BuildProfile:
    """将当前队伍身份、三档策略、已选牌名与标签汇总为统一画像。"""
    active = team.active if team and team.active in BY_SLUG else None
    members = frozenset(m for m in (team.members if team else ()) if m and m in BY_SLUG)
    if active and active not in members:
        members = members | {active}

    tag_weights: dict[str, float] = {}
    team_elements: set[str] = set()
    has_healer = False
    has_support = False
    active_element = None
    active_style = ''

    for slug in members:
        info = BY_SLUG[slug]
        team_elements.add(info.element)
        if info.role == 'healer':
            has_healer = True
        if info.role in ('support', 'breaker'):
            has_support = True
        is_lead = slug == active
        w = 3.0 if is_lead else 1.0
        for tag in info.hotel_card_tags(is_lead):
            tag_weights[tag] = tag_weights.get(tag, 0.0) + w
        if is_lead:
            active_element = info.element
            active_style = info.combat_style

    for tag in dict.fromkeys(preferred_tags):
        if tag and tag != '自动':
            tag_weights[tag] = tag_weights.get(tag, 0.0) + 3.5

    counts: dict[str, int] = {}
    for tag in picked_tags:
        if not tag:
            continue
        used = counts.get(tag, 0)
        if used < len(_PICKED_BONUSES):
            tag_weights[tag] = tag_weights.get(tag, 0.0) + _PICKED_BONUSES[used]
            counts[tag] = used + 1

    owned_set = frozenset(n for n in owned if isinstance(n, str) and n)
    owned_t2 = frozenset(t2 for n in owned_set if (t2 := catalyst_t2_form(n)) is not None)
    owned_lead_families = frozenset(
        t2 for n in owned_set
        if n in CATALYSTS_BY_NAME and '协战' not in CATALYSTS_BY_NAME[n].tags
        and (t2 := catalyst_t2_form(n)) is not None
    )
    owned_catalysts = sum(1 for n in owned_set if n in CATALYSTS_BY_NAME)
    owned_dmg_priv = sum(
        1 for n in owned_set
        if n in PRIVILEGE_BY_NAME and item_category('礼宾卡', n) in ('damage', 'assist_damage')
    )
    has_survival_pick = any(
        (n in CATALYSTS_BY_NAME and item_category('催化剂', n) == 'survival')
        or (n in PRIVILEGE_BY_NAME and item_category('礼宾卡', n) == 'survival')
        for n in owned_set
    )

    return BuildProfile(
        active=active,
        members=members,
        active_element=active_element,
        team_elements=frozenset(team_elements),
        tag_weights=tag_weights,
        has_healer=has_healer,
        has_support=has_support,
        active_style=active_style,
        complete=bool(members) and team.complete,
        mode=hotel_policy.normalize_mode(mode),
        owned=owned_set,
        owned_t2=owned_t2,
        owned_lead_families=owned_lead_families,
        has_damage_core=owned_catalysts >= 2 and owned_dmg_priv >= 3,
        has_survival_pick=has_survival_pick,
        preferred_track=hotel_policy.normalize_track(preferred_track),
    )


def prefers_survival(profile: BuildProfile, kind: str, name: str) -> bool:
    # 主控表分数可达数百；只对有主控表的队伍保留保命优先级，避免压掉原有档位。
    return (hotel_lead.known(profile.active)
            and (profile.mode == '保守' or profile.mode == '平衡'
                 and profile.has_damage_core and not profile.has_survival_pick)
            and item_category(kind, name) == 'survival')


def _catalyst_synergy_score(info: CatalystInfo, profile: BuildProfile) -> tuple[float, str]:
    """计算重塑（T1->T2 同名升级）、熔铸（T2+T2->T3）与主控 3 槽位约束分。"""
    pts = 0.0
    notes: list[str] = []
    mode = profile.mode
    cat = item_category('催化剂', info.name)
    family = catalyst_t2_form(info.name)
    is_assist = '协战' in info.tags
    lead_full = len(profile.owned_lead_families) >= LEAD_CATALYST_SLOTS
    has_reshape_or_melt = False

    # 1) 同名 T1 已在手：拿重复卡推动升满 Lv.3 单独重塑成 T2
    if info.tier == 1 and info.name in profile.owned:
        if mode == '保守':
            bonus = 55.0 if cat == 'survival' else 25.0
        elif mode == '平衡':
            bonus = 40.0
        else:
            bonus = 48.0 if cat != 'survival' else 18.0
        if lead_full:
            bonus += 30.0  # 主控 3 槽已满时，优先把已有 T1 砸到 Lv.3 重塑
        pts += bonus
        notes.append('可重塑↑')
        has_reshape_or_melt = True

    # 2) 熔铸配对：两张契合的 T2 融合为 T3（2->1，不额外占主控槽）
    partners = melt_partners(info.name)
    if partners:
        matched = [(p, out) for p, out in partners if p in profile.owned_t2]
        if matched:
            both_t2 = any(info.tier >= 2 and p in profile.owned for p, _ in matched)
            partner, out = matched[0]
            if mode == '保守' and cat != 'survival':
                bonus = 25.0 if both_t2 else 18.0
            else:
                bonus = 55.0 if both_t2 else 36.0
            if lead_full:
                bonus += 20.0
            pts += bonus
            notes.append(f'熔铸:{partner}->{out}')
            has_reshape_or_melt = True
        elif mode in ('伤害', '平衡') and not (mode == '平衡' and profile.has_damage_core):
            pts += min(len(partners), 5) * 3.5

    # 3) 主控最多装 3 个催化剂：已满 3 槽且既非重塑也非熔铸的新主控催化剂大幅降权（协战不占主控槽）
    if (lead_full and not is_assist and not has_reshape_or_melt
            and family is not None and family not in profile.owned_lead_families):
        pts -= 45.0
        notes.append('主控满3槽')

    return pts, '·'.join(notes)


def _card_synergy_score(name: str, profile: BuildProfile) -> tuple[float, str]:
    """计算显式点名跨卡联动加分（点燃苦艾/弹奏竖琴 ↔ 双重灼烧、秘银重盾 ↔ 秘银鸢盾）。"""
    matched = [(p, note) for p, note in synergy_partners(name) if p in profile.owned]
    if not matched:
        return 0.0, ''
    partner, _ = matched[0]
    bonus = 65.0
    if profile.mode == '保守' and name in ('秘银重盾', '秘银鸢盾'):
        bonus += 15.0
    return bonus, f'联动:{partner}'


def _score_catalyst_detail(info: CatalystInfo, profile: BuildProfile) -> tuple[float, str]:
    mode = profile.mode
    cat = item_category('催化剂', info.name)
    own = hotel_lead.score(profile.active, info.name)
    if own is not None and own < 0:
        return own, ''  # 已知主控的负伤害收益不能被通用加分反转。
    pts = own if own is not None else (22.0 if info.tier >= 2 else 8.0)

    # 三档功能定位分
    if mode == '伤害':
        pts += {'damage': 26.0, 'buff': 22.0, 'survival': -16.0}.get(cat, 0.0)
    elif mode == '平衡':
        if profile.has_damage_core:
            pts += {
                'damage': 14.0,
                'buff': 28.0,
                'survival': 46.0 if not profile.has_survival_pick else 16.0,
            }.get(cat, 0.0)
        else:
            pts += {'damage': 22.0, 'buff': 20.0, 'survival': 0.0}.get(cat, 0.0)
    else:  # 保守
        pts += {'survival': 65.0, 'buff': 14.0, 'damage': 6.0}.get(cat, 0.0)
        if info.name in ('火欧珀', '焰中影'):
            pts += 16.0

    # 属性适配（真伤/泛用不挑属性）
    if own is None:
        if info.element is None:
            pts += 16.0
        elif profile.active_element and info.element == profile.active_element:
            pts += 34.0
        elif info.element in profile.team_elements:
            pts += 14.0
        elif profile.complete:
            pts -= 12.0

    # 催化剂侧评分：按「伤害类型偏向」（通用 / 普攻 / 技能 / 绝技）给催化剂加分
    pref_dk = hotel_policy.TRACK_TO_KIND.get(profile.preferred_track)
    cat_dk = catalyst_damage_kind(info.name)
    cat_sc = catalyst_scale(info.name)
    syn_extra: list[str] = []
    if pref_dk and cat_dk == pref_dk:
        pts += 32.0
        syn_extra.append(f'偏向:{profile.preferred_track}')

    # 反向绑定：已持有的同伤害类型催化剂 / 礼宾卡 / 纪念品会拉高对应催化剂分
    owned_cat_dks = {dk for n in profile.owned if n in CATALYSTS_BY_NAME and (dk := catalyst_damage_kind(n))}
    if cat_dk and cat_dk in owned_cat_dks:
        pts += 18.0
    owned_priv_dks = {dk for n in profile.owned if (dk := PRIVILEGE_DAMAGE_KIND.get(n))}
    if cat_dk and cat_dk in owned_priv_dks:
        pts += 45.0
        syn_extra.append(f'配礼宾({DAMAGE_KIND_ZH[cat_dk]})')
    if cat_sc and f'炼金药·{ {"atk": "攻击", "hp": "生命", "def": "防御"}[cat_sc] }' in profile.owned:
        pts += 35.0
        syn_extra.append('配炼金药')
    if info.trigger == 'crit' and '双重灼烧' in profile.owned:
        pts += 40.0
        syn_extra.append('配双重灼烧')
    if '强运纸牌' in profile.owned and 'prob' in CATALYST_PROFILE.get(info.name, (None, None, ()))[2]:
        pts += 40.0
        syn_extra.append('配强运纸牌')
    if '噩梦侵蚀' in profile.owned and 'dot' in CATALYST_PROFILE.get(info.name, (None, None, ()))[2]:
        pts += 35.0
        syn_extra.append('配噩梦侵蚀')
    if '加护勋章' in profile.owned and info.name in ('蛇石灰', '蛇杖石'):
        pts += 45.0
        syn_extra.append('配加护勋章')
    if '幸运吊坠' in profile.owned and info.trigger == 'side':
        pts += 35.0
        syn_extra.append('配幸运吊坠')
    if '训练的基础' in profile.owned and 'freq' in CATALYST_PROFILE.get(info.name, (None, None, ()))[2]:
        pts += 40.0
        syn_extra.append('配训练的基础')
    if '异常药剂测试' in profile.owned and '异常' in info.tags:
        pts += 40.0
        syn_extra.append('配异常药剂测试')
    if '饮鸩之鞭' in profile.owned and cat_dk == 'normal':
        pts += 45.0
        syn_extra.append('配饮鸩之鞭')

    # 轻量角色标签权重（保留对主控/协战的偏好，但不让抽象词条压过档位与联动）
    for tag in info.tags:
        pts += profile.tag_weights.get(tag, 0.0) * 4.0

    # 触发方式加分（基于修正后的 102 条准确 trigger）
    if own is None:
        if info.trigger == 'side':
            pts += 6.0 if profile.has_support else 2.0
        elif info.trigger == 'crit':
            pts += 8.0 if mode == '伤害' else 4.0
        elif info.trigger == 'break':
            pts += 6.0
        elif info.trigger == 'skill' and '战技' in profile.active_style:
            pts += 6.0
        elif info.trigger == 'normal' and ('输出' in profile.active_style or not profile.active_style):
            pts += 5.0

    syn_pts, syn_note = _catalyst_synergy_score(info, profile)
    pts += syn_pts
    all_note = '·'.join(part for part in (syn_note, *syn_extra) if part)
    if own == 0 and not all_note and not (cat == 'survival' and mode != '伤害'):
        return 0.0, ''  # 无主控收益、无实际联动的牌不靠通用分变成正收益。
    return round(pts, 2), all_note


def score_catalyst(info: CatalystInfo, profile: BuildProfile) -> float:
    return _score_catalyst_detail(info, profile)[0]


def _score_privilege_detail(info: PrivilegeCardInfo, profile: BuildProfile) -> tuple[float, str]:
    mode = profile.mode
    cat = item_category('礼宾卡', info.name)
    own = hotel_lead.score(profile.active, info.name)
    if own is not None and own < 0:
        return own, ''
    if (own is not None and info.exclusive_char and info.exclusive_char != profile.active
            and (mode == '伤害' or info.exclusive_char not in profile.members)):
        return own, ''  # 伤害档遵循主控专属收益；平衡/保守仍可补实际队友。
    pts = own if own is not None else {4: 24.0, 3: 12.0, 2: 4.0}.get(info.rarity, 4.0)

    # 三档功能定位分
    if mode == '伤害':
        pts += {'damage': 38.0, 'assist_damage': 18.0, 'survival': -16.0}.get(cat, 0.0)
    elif mode == '平衡':
        if profile.has_damage_core:
            pts += {
                'damage': 20.0,
                'assist_damage': 42.0,
                'survival': 54.0 if not profile.has_survival_pick else 20.0,
            }.get(cat, 0.0)
        else:
            pts += {'damage': 34.0, 'assist_damage': 20.0, 'survival': -4.0}.get(cat, 0.0)
    else:  # 保守
        pts += {'survival': 68.0, 'assist_damage': 16.0, 'damage': 4.0}.get(cat, 0.0)

    # 专属礼宾卡
    if info.exclusive_char:
        if profile.active and info.exclusive_char == profile.active:
            pts += 90.0
        elif info.exclusive_char in profile.members:
            pts += 52.0
        elif profile.complete:
            pts -= 40.0
        else:
            pts -= 5.0

    # 属性适配
    if own is None:
        if info.element:
            if profile.active_element and info.element == profile.active_element:
                pts += 22.0
            elif info.element in profile.team_elements:
                pts += 8.0
            elif profile.complete:
                pts -= 10.0

    for tag in info.tags:
        pts += profile.tag_weights.get(tag, 0.0) * 4.5

    if info.universal and (mode != '保守' or cat == 'survival'):
        pts += 14.0

    syn_notes: list[str] = []
    # 最高优先级：已持有催化剂强绑定非常契合的礼宾卡
    bind_pts, bind_note = catalyst_binding('礼宾卡', info.name, profile.owned)
    if bind_pts > 0:
        if mode == '保守' and cat != 'survival':
            bind_pts *= 0.35
        pts += bind_pts
        syn_notes.append(bind_note)
    elif (pref_dk := hotel_policy.TRACK_TO_KIND.get(profile.preferred_track)) and PRIVILEGE_DAMAGE_KIND.get(info.name) == pref_dk:
        # 尚未拿到催化剂时，若已设定伤害类型偏向，先给同类型礼宾卡轻度引导
        pts += 24.0 if mode != '保守' else 10.0
        syn_notes.append(f'偏向:{profile.preferred_track}')

    syn_pts, syn_note = _card_synergy_score(info.name, profile)
    pts += syn_pts
    if syn_note:
        syn_notes.append(syn_note)
    if (own == 0 and not syn_notes and info.exclusive_char not in profile.members
            and not (cat == 'survival' and mode != '伤害')):
        return 0.0, ''
    return round(pts, 2), '·'.join(syn_notes)


def score_privilege_card(info: PrivilegeCardInfo, profile: BuildProfile) -> float:
    return _score_privilege_detail(info, profile)[0]


def _score_curio_detail(info: CurioInfo, profile: BuildProfile) -> tuple[float, str]:
    mode = profile.mode
    cat = item_category('纪念品', info.name)
    own = hotel_lead.score(profile.active, info.name)
    pts = own if own is not None else info.base_score + info.rarity * 2.5

    if own is not None and own < 0:
        return min(own, -40.0) if cat == 'trap' else own, ''
    if cat == 'trap':
        # 负面纪念品（下行债券 / 贪婪之口 / 贵宾服务礼单 / 损坏的时间）全档位严格避雷
        pts = min(pts, -40.0)
    elif mode == '伤害':
        # 伤害档：伤害 > 给/刷礼宾卡的纪念品 > 钱 > 其他功能
        pts += {'damage': 60.0, 'money': 36.0, 'utility': 18.0}.get(cat, 0.0)
        if info.name == '秘密雪克杯':
            pts += 18.0  # 立刻获得 1~2 张随机礼宾卡
        elif info.name == '警用餐盒':
            pts += 25.5  # 每次选礼宾卡额外刷新 1 次
    elif mode == '平衡':
        if profile.has_damage_core:
            pts += {'money': 38.0, 'damage': 30.0, 'utility': 28.0}.get(cat, 0.0)
        else:
            pts += {'damage': 44.0, 'money': 36.0, 'utility': 20.0}.get(cat, 0.0)
        if info.name == '秘密雪克杯':
            pts += 20.0
        elif info.name == '警用餐盒':
            pts += 24.0
        if info.name in _HIGH_RISK_CURIOS:
            pts += 10.0 if profile.has_healer else -24.0
    else:  # 保守
        pts += {'money': 42.0, 'utility': 36.0, 'damage': 18.0}.get(cat, 0.0)
        if info.name == '秘密雪克杯':
            pts += 4.0
        elif info.name == '警用餐盒':
            pts += 14.0
        elif info.name == '金枝之剪':
            pts -= 35.0
        elif info.name == '藏匿的尖刺':
            pts -= 65.0
        elif info.name == '加护勋章':
            pts += 25.0

    for tag in info.synergy_tags:
        pts += profile.tag_weights.get(tag, 0.0) * 3.5
    for tag in info.avoid_tags:
        pts -= profile.tag_weights.get(tag, 0.0) * 6.0

    syn_notes: list[str] = []
    # 最高优先级：已持有催化剂强绑定非常契合的纪念品（陷阱牌绝不绑定覆盖，保守档不强推增伤负效应）
    if cat != 'trap' and not (mode == '保守' and info.name in _HIGH_RISK_CURIOS):
        bind_pts, bind_note = catalyst_binding('纪念品', info.name, profile.owned)
        if bind_pts > 0:
            if mode == '保守' and info.name != '加护勋章':
                bind_pts *= 0.45
            pts += bind_pts
            syn_notes.append(bind_note)

    syn_pts, syn_note = _card_synergy_score(info.name, profile)
    pts += syn_pts
    if syn_note:
        syn_notes.append(syn_note)
    return round(pts, 2), '·'.join(syn_notes)


def score_curio(info: CurioInfo, profile: BuildProfile) -> float:
    return _score_curio_detail(info, profile)[0]


def owned_summary(owned: Iterable[str]) -> str:
    """将本局已持牌汇总为运行面板可读的简短状态。"""
    items = [n for n in dict.fromkeys(owned) if isinstance(n, str) and n]
    cats = [n for n in items if n in CATALYSTS_BY_NAME]
    privs = [n for n in items if n in PRIVILEGE_BY_NAME]
    other = [n for n in items if n not in CATALYSTS_BY_NAME and n not in PRIVILEGE_BY_NAME]
    dmg_privs = sum(
        1 for n in privs if item_category('礼宾卡', n) in ('damage', 'assist_damage')
    )
    stage = '核心已成型' if len(cats) >= 2 and dmg_privs >= 3 else '前期凑牌中'
    lead_fams = {
        t2 for n in cats
        if '协战' not in CATALYSTS_BY_NAME[n].tags and (t2 := catalyst_t2_form(n)) is not None
    }
    head = f'催{len(cats)}(主控{len(lead_fams)}/{LEAD_CATALYST_SLOTS}) / 礼{len(privs)} / 纪{len(other)}（{stage}）'
    if not cats:
        return head
    preview = '、'.join(cats[:5]) + ('…' if len(cats) > 5 else '')
    return f'{head} | 催化剂：{preview}'


def extract_item_tags(kind: str, name: str | None) -> tuple[str, ...]:
    """根据已确认选中的卡名提取流派标签，用于本局后续选卡协同。"""
    info = _exact_item(kind, name)
    if isinstance(info, CurioInfo):
        return info.synergy_tags
    return info.tags if info else ()


def remember_selection(task, kind: str, x: int, names, index: int) -> None:
    """保存可核实的选中牌；下一次确认必须对应同种类、同横坐标。"""
    items = tuple(_exact_item(kind, name) for name in (names or ()))
    distinct = {item.name for item in items if item}
    choice = (kind, x, items[index].name) if len(items) == len(distinct) == 3 else None
    try:
        task._hotel_last_choice = choice
    except AttributeError:
        pass


def consume_selection_tags(task, pending_card) -> tuple[str, ...]:
    """只在现有确认流程完成后消费一次，绝不将旧牌记到其他卡位。"""
    choice = getattr(task, '_hotel_last_choice', None)
    task._hotel_last_choice = None
    if choice and choice[:2] == pending_card:
        return extract_item_tags(choice[0], choice[2])
    return ()


def choose_card_index(
    kind: str,
    names: tuple[str, str, str] | list[str],
    team: TeamState | None = None,
    *,
    preferred_tags: Iterable[str] = (),
    picked_tags: Iterable[str] = (),
    fallback_index: int | None = None,
    eligible_indices: Iterable[int] = (0, 1, 2),
    mode: str | None = None,
    owned: Iterable[str] = (),
    preferred_track: str = '通用',
) -> CardChoice:
    """在允许的候选槽位内按三档策略与联动打分，平手时保留首选槽位。"""
    default_idx = fallback_index if fallback_index in (0, 1, 2) else (0 if kind == '纪念品' else 1)
    eligible = tuple(dict.fromkeys(i for i in eligible_indices if i in (0, 1, 2)))
    if eligible and default_idx not in eligible:
        default_idx = eligible[0]
    zero = (0.0, 0.0, 0.0)
    if len(names) != 3 or not eligible:
        return CardChoice(default_idx, None, zero, False, '无可比较的三选一候选，沿用原策略')

    score_fn = {
        '催化剂': _score_catalyst_detail,
        '礼宾卡': _score_privilege_detail,
        '纪念品': _score_curio_detail,
    }.get(kind)
    if score_fn is None:
        return CardChoice(default_idx, None, zero, False, f'未知卡片类型 {kind}')

    resolved = tuple(_exact_item(kind, name) for name in names)
    known = tuple(item.name for item in resolved if item)
    valid = [i for i in eligible if resolved[i] is not None]
    if not valid or len(set(known)) != len(known):
        return CardChoice(default_idx, None, zero, False, f'{kind}牌名未识别或重复，沿用原策略')

    profile = build_profile(
        team,
        preferred_tags=preferred_tags,
        picked_tags=picked_tags,
        mode=mode,
        owned=owned,
        preferred_track=preferred_track,
    )
    details = [score_fn(item, profile) if item is not None else (0.0, '') for item in resolved]
    scores = tuple(d[0] for d in details)
    survival = [i for i in valid if scores[i] > 0 and prefers_survival(profile, kind, resolved[i].name)]
    best_idx = max(survival or valid, key=lambda i: (scores[i], i == default_idx, -i))
    if resolved[default_idx] is None and scores[best_idx] < 0:
        return CardChoice(default_idx, None, scores, False, '已知候选均为负收益，沿用原策略')

    picked_name = resolved[best_idx].name
    lead_desc = zh_name(profile.active) if profile.active else '未识别主控'
    pos_zh = ('左', '中', '右')[best_idx]
    syn_note = f' · {details[best_idx][1]}' if details[best_idx][1] else ''
    summary = '/'.join(
        f'{item.name if item else "未识别"}({scores[i]:+.1f})' for i, item in enumerate(resolved)
        if i in eligible
    )
    return CardChoice(
        index=best_idx,
        matched_name=picked_name,
        scores=scores,
        used_strategy=True,
        reason=f'[{profile.mode}|{lead_desc}] 选{pos_zh}卡「{picked_name}」{syn_note} | {summary}',
    )


def should_refresh(
    kind: str,
    names: tuple[str, str, str] | list[str] | None,
    team: TeamState | None = None,
    *,
    free_left: int = 0,
    cost: int = 0,
    tickets: int | None = None,
    max_cost: int = 50,
    refresh_used: int = 0,
    max_refreshes: int = 3,
    priority: Iterable[str] = (),
    preferred_tags: Iterable[str] = (),
    picked_tags: Iterable[str] = (),
    mode: str | None = None,
    owned: Iterable[str] = (),
    preferred_track: str = '通用',
) -> RefreshDecision:
    """判定当前三选一页面是否值得消耗「刷新」（实测单次 20 入住招待券，剩余 3/3）重抽。

    护栏：剩余次数 >= 1、未达本页刷新上限、费用 <= max_cost 且余额足够（付费时）；
    持有「挥金如土」（每 10 张招待券 +1% 终伤）时不花券刷新；三张牌未全精确识别时不盲刷；
    命中优先牌名、重塑/熔铸/跨卡联动/催化剂强绑定、队伍专属卡或给/刷礼宾卡纪念品时绝不刷。
    """
    if free_left <= 0:
        return RefreshDecision(False, '无剩余刷新次数')
    if refresh_used >= max_refreshes:
        return RefreshDecision(False, f'已达本页刷新上限({max_refreshes})')
    if cost > 0:
        if cost > max_cost:
            return RefreshDecision(False, f'刷新费用 {cost} 超过上限 {max_cost}')
        if tickets is None or tickets < cost:
            return RefreshDecision(False, f'招待券余额未确认或不足({tickets} < {cost})')
        if '挥金如土' in set(owned):
            return RefreshDecision(False, '持有「挥金如土」，保留招待券不刷新')
    if not names or len(names) != 3 or kind not in ('催化剂', '礼宾卡', '纪念品'):
        return RefreshDecision(False, '三选一候选不完整，不盲刷')

    resolved = tuple(_exact_item(kind, name) for name in names)
    if any(item is None for item in resolved) or len({item.name for item in resolved}) != 3:
        return RefreshDecision(False, f'{kind}牌名未全识别或重复，不盲刷')

    # 保护锁 1：命中手动优先牌名
    wish = {item.name for name in priority if (item := _exact_item(kind, name)) is not None}
    hit_wish = [item.name for item in resolved if item.name in wish]
    if hit_wish:
        return RefreshDecision(False, f'命中优先牌名「{hit_wish[0]}」，不刷新')

    profile = build_profile(
        team,
        preferred_tags=preferred_tags,
        picked_tags=picked_tags,
        mode=mode,
        owned=owned,
        preferred_track=preferred_track,
    )
    score_fn = {
        '催化剂': _score_catalyst_detail,
        '礼宾卡': _score_privilege_detail,
        '纪念品': _score_curio_detail,
    }[kind]
    details = [score_fn(item, profile) for item in resolved]
    best_idx = max(range(3), key=lambda i: details[i][0])
    best_item = resolved[best_idx]
    best_score, best_note = details[best_idx]

    # 三档已有合适保命候选，不因主控表高低或伤害类型偏向而花券刷新。
    for item, (score, _) in zip(resolved, details):
        if score > 0 and prefers_survival(profile, kind, item.name):
            return RefreshDecision(False, f'命中{profile.mode}档保命牌「{item.name}」，不刷新', best_score)
    # 主控收益表把队友专属卡记为零伤害；仍保留原有“不花券刷新队伍专属卡”保护。
    if kind == '礼宾卡':
        for item, (score, _) in zip(resolved, details):
            if (item.exclusive_char in profile.members and
                    hotel_lead.score(profile.active, item.name) == 0):
                return RefreshDecision(False, f'命中队伍专属卡「{item.name}」，不刷新', best_score)
    # 必刷局：三张全为负收益/陷阱（或保守档全为增伤负效应）
    if best_score <= 0:
        return RefreshDecision(True, f'{kind}三张最高分仅 {best_score:+.1f}（避雷），刷新', best_score)

    # 保护锁 2：任一正分候选命中重塑/熔铸/强绑定/跨卡联动
    for item, (score, note) in zip(resolved, details):
        if score > 0 and any(marker in note for marker in _PROTECT_NOTES):
            return RefreshDecision(False, f'「{item.name}」命中联动({note})，不刷新', best_score)

    # 保护锁 3：任一正分候选为主控/队友专属礼宾卡
    if kind == '礼宾卡':
        for item, (score, _) in zip(resolved, details):
            if score > 0 and item.exclusive_char and item.exclusive_char in profile.members:
                return RefreshDecision(False, f'命中队伍专属卡「{item.name}」，不刷新', best_score)

    # 保护锁 4：任一正分候选为给/刷礼宾卡的纪念品
    if kind == '纪念品':
        for item, (score, _) in zip(resolved, details):
            if score > 0 and item.name in _PROTECT_CURIOS:
                return RefreshDecision(False, f'命中礼宾卡辅助纪念品「{item.name}」，不刷新', best_score)

    # 触发刷新：低分阈值或与当前伤害类型偏向完全不匹配
    if kind == '催化剂':
        if len(profile.owned_lead_families) >= LEAD_CATALYST_SLOTS and all(
            '主控满3槽' in note for _, note in details
        ):
            return RefreshDecision(True, '主控催化剂已满3槽且三张均为无关新主控卡，刷新', best_score)
        pref_dk = hotel_policy.TRACK_TO_KIND.get(profile.preferred_track)
        if pref_dk and all(catalyst_damage_kind(item.name) != pref_dk for item in resolved):
            return RefreshDecision(True, f'三张催化剂均不符合偏向「{profile.preferred_track}」，刷新', best_score)
        owned_cat_dks = {dk for n in profile.owned if n in CATALYSTS_BY_NAME and (dk := catalyst_damage_kind(n))}
        if owned_cat_dks and all(
            catalyst_damage_kind(item.name) not in owned_cat_dks
            and item.element not in (profile.active_element, None)
            for item in resolved
        ):
            return RefreshDecision(True, '三张催化剂均与已持流派/主控不匹配，刷新', best_score)
        cutoff = 45.0 if profile.mode == '伤害' else 35.0
        if best_score < cutoff:
            return RefreshDecision(True, f'催化剂最高分 {best_score:+.1f} < {cutoff:.0f}，刷新', best_score)
    elif kind == '礼宾卡':
        cutoff = 48.0 if profile.mode == '伤害' else 38.0
        if best_score < cutoff:
            return RefreshDecision(True, f'礼宾卡最高分 {best_score:+.1f} < {cutoff:.0f}，刷新', best_score)
    else:  # 纪念品
        cutoff = 60.0 if profile.mode == '伤害' else 58.0
        if best_score < cutoff:
            return RefreshDecision(True, f'纪念品无伤害/无钱/无礼宾辅助({best_score:+.1f} < {cutoff:.0f})，刷新', best_score)

    return RefreshDecision(False, f'最优「{best_item.name}」({best_score:+.1f}) 达标，不刷新', best_score)
