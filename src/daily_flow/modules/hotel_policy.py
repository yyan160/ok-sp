"""希尔伯特旅馆全局三档选牌策略（伤害 / 平衡 / 保守）与催化剂伤害类型偏向（通用 / 普攻 / 技能 / 绝技）。"""
import re

from src.daily_flow.modules import hotel_lead
from src.daily_flow.modules.hotel_catalog import (
    CATALYSTS_BY_NAME,
    DAMAGE_KIND_ZH,
    PRIVILEGE_BY_NAME,
    catalyst_damage_kind,
    exact_item,
)

MODE = '旅馆选牌策略'
TRACK = '伤害类型偏向'
LEGACY_TRACK = '催化剂流派'
WISHLIST = '优先牌名'
OPTIONS = ('伤害', '平衡', '保守')
TRACK_OPTIONS = ('通用', '普攻', '技能', '绝技')
TRACK_TO_KIND = {zh: k for k, zh in DAMAGE_KIND_ZH.items()}
_LEGACY_MODES = {
    '输出优先': '伤害',
    '生存优先': '保守',
    '固定中间': '平衡',
}
TRACKS = {
    zh: [c.name for c in CATALYSTS_BY_NAME.values() if catalyst_damage_kind(c.name) == kind]
    for kind, zh in DAMAGE_KIND_ZH.items()
}
KNOWN = {
    '礼宾卡': frozenset(PRIVILEGE_BY_NAME),
    '催化剂': frozenset(CATALYSTS_BY_NAME),
}


def normalize_mode(mode: str | None) -> str:
    """将新旧策略档位统一映射到 伤害 / 平衡 / 保守。"""
    if mode in OPTIONS:
        return mode
    if mode in _LEGACY_MODES:
        return _LEGACY_MODES[mode]
    return OPTIONS[0]


def normalize_track(track: str | None) -> str:
    """将伤害类型偏向统一映射到 通用 / 普攻 / 技能 / 绝技。"""
    return track if track in TRACK_OPTIONS else '通用'


def migrate_config(raw: dict, config: dict) -> list[str]:
    """迁移旧版选牌策略值与旧键名（催化剂流派 -> 伤害类型偏向）。"""
    notes: list[str] = []
    old = raw.get(MODE)
    if old in _LEGACY_MODES:
        new = _LEGACY_MODES[old]
        config[MODE] = new
        notes.append(f'「{MODE}」从旧值 {old!r} 迁移为 {new!r}')
    if LEGACY_TRACK in raw and TRACK not in raw:
        old_track = raw.get(LEGACY_TRACK)
        new_track = old_track if old_track in TRACK_OPTIONS else '通用'
        config[TRACK] = new_track
        config.pop(LEGACY_TRACK, None)
        notes.append(f'「{LEGACY_TRACK}」({old_track!r}) 迁移为「{TRACK}」({new_track!r})')
    elif config.get(TRACK) not in TRACK_OPTIONS:
        bad_track = config.get(TRACK)
        config[TRACK] = '通用'
        if TRACK in raw:
            notes.append(f'「{TRACK}」({bad_track!r}) 修正为 {"通用"!r}')
    if '自动使用免费刷新' in raw and '自动刷新三选一' not in raw:
        config['自动刷新三选一'] = False
        config.pop('自动使用免费刷新', None)
        notes.append('「自动使用免费刷新」迁移为「自动刷新三选一」（默认关闭，单次消耗 20 入住招待券）')
    return notes


def configure(task):
    task.default_config.update({MODE: OPTIONS[0], TRACK: '通用', WISHLIST: ''})
    task.config_type[MODE] = {'type': 'drop_down', 'options': list(OPTIONS)}
    task.config_description[MODE] = '伤害先输出与联动，平衡成型后补辅助保命，保守优先防御保命。'
    task.config_type[TRACK] = {'type': 'drop_down', 'options': list(TRACK_OPTIONS)}
    task.config_description[TRACK] = '偏向普攻/技能/绝技催化剂，选定后强绑定契合礼宾卡与纪念品。'
    task.config_description[WISHLIST] = '逗号分隔，置顶优先于三档策略与联动评分。'


def priorities(task, kind):
    manual = re.split(r'[,，、\s]+', str((getattr(task, 'config', None) or {}).get(WISHLIST, '')))
    team = getattr(task, 'hotel_card_priority', {}).get(kind, ())
    return list(dict.fromkeys(item.name for name in (*manual, *team)
                              if (item := exact_item(kind, name)) is not None))


def groups(mode, track='通用', lead=None):
    """兼容旧调用：非「通用」流派时返回对应催化剂列表，否则返回空元组。"""
    matched = TRACKS.get(track, ())
    return (list(matched),) if matched else ()


def candidates(kind, names, mode, *, priority=(), track='通用', lead=None):
    """返回可供策略打分的候选槽位；仅在优先牌名命中时硬锁定，其余交给三档评分器统一排序。"""
    if kind not in KNOWN or not names or len(names) != 3:
        return (1,)
    resolved = tuple(item.name if (item := exact_item(kind, name)) is not None else None for name in names)
    if None in resolved or len(set(resolved)) != 3:
        return (1,)
    for name in priority:
        item = exact_item(kind, name)
        if item is not None and item.name in resolved:
            return (resolved.index(item.name),)
    if hotel_lead.known(lead):
        return tuple(sorted((1, 0, 2), key=lambda i: -hotel_lead.score(lead, resolved[i])))
    return (1, 0, 2)


def choose(kind, names, mode, *, priority=(), track='通用'):
    """无评分器上下文时的回退入口：优先命中优先牌名，否则返回首选候选槽位。"""
    return candidates(kind, names, mode, priority=priority, track=track)[0]
