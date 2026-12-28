"""《白银之城》角色静态档案与策略元数据（纯数据模块，无 GUI/输入副作用）。

供角色识别引擎、旅馆/假想实验编队策略以及外部脚本统一查询：
- 中英文名与别名映射（支持 OCR / 手动配置标准化到 canonical slug）
- 7 大潜质（元素）、6 大职业、4 大定位、细分作战风格
- 旅馆核心流派标签与专属礼宾卡
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CharacterInfo:
    slug: str
    zh_name: str
    en_name: str
    aliases: tuple[str, ...]
    rarity: int
    element: str        # ignis / glacies / fulmen / gravitas / radiatio / alba / ferrugo
    element_zh: str     # 燃烧 / 凝结 / 电激 / 重力 / 辐射 / 纯化 / 腐化
    char_class: str     # hero / guardian / saviour / witness / outlaw / victim
    class_zh: str       # 英雄 / 护卫 / 救星 / 证人 / 凶手 / 亡者
    role: str           # striker / breaker / support / healer
    combat_style: str   # 战技输出 / 谐振输出 / 战技压制 / 谐振压制 / 战场支援 / 战技支援 / 谐振支援 / 生存治疗
    hotel_tags: tuple[str, ...]        # 旅馆页面显示的主控标签
    privilege_cards: tuple[str, ...]   # 角色专属紫色礼宾卡名称
    hotel_assist_tags: tuple[str, ...] = ()  # 旅馆页面显示的协战标签

    def hotel_card_tags(self, is_lead: bool) -> tuple[str, ...]:
        """选牌和按流派选人时，治疗对应卡牌上的生存。"""
        if is_lead or not self.hotel_assist_tags:
            return self.hotel_tags
        return tuple('生存' if tag == '治疗' else tag for tag in self.hotel_assist_tags)


ELEMENT_ZH: dict[str, str] = {
    'ignis': '燃烧',
    'glacies': '凝结',
    'fulmen': '电激',
    'gravitas': '重力',
    'radiatio': '辐射',
    'alba': '纯化',
    'ferrugo': '腐化',
}

ELEMENTS: tuple[str, ...] = tuple(ELEMENT_ZH.keys())

CHARACTERS: tuple[CharacterInfo, ...] = (
    CharacterInfo(
        slug='detective-muninn', zh_name='侦探', en_name='Detective',
        aliases=('侦探', '雾宁', '海基', '主角', 'detective', 'muninn', 'munin', 'huginn'),
        rarity=5, element='gravitas', element_zh='重力', char_class='hero', class_zh='英雄',
        role='striker', combat_style='战技输出',
        hotel_tags=('低频', '直伤'), hotel_assist_tags=('低频', '直伤'),
        privilege_cards=('猎鹿时节', '猎狼时节'),
    ),
    CharacterInfo(
        slug='cinderella', zh_name='灰姑娘', en_name='Cinderella',
        aliases=('灰姑娘', '厄什栗', 'cinderella'),
        rarity=5, element='ignis', element_zh='燃烧', char_class='outlaw', class_zh='凶手',
        role='striker', combat_style='战技输出',
        hotel_tags=('高频', '直伤'), hotel_assist_tags=('高频', '直伤'),
        privilege_cards=('火海流淌', '火中锻剑'),
    ),
    CharacterInfo(
        slug='tinsley', zh_name='汀思黎', en_name='Tinsley',
        aliases=('汀思黎', '汀思梨', 'tinsley'),
        rarity=5, element='alba', element_zh='纯化', char_class='guardian', class_zh='护卫',
        role='breaker', combat_style='谐振压制',
        hotel_tags=('低频', '异常'), hotel_assist_tags=('破韧', '增益'),
        privilege_cards=(),
    ),
    CharacterInfo(
        slug='cynthia-ii', zh_name='馨西亚二世', en_name='Cynthia II',
        aliases=('馨西亚二世', '馨西亚', 'cynthia', 'cynthia-ii', 'cynthia ii'),
        rarity=5, element='alba', element_zh='纯化', char_class='witness', class_zh='证人',
        role='support', combat_style='战场支援',
        hotel_tags=('低频', '异常'), hotel_assist_tags=('低频', '增益'),
        privilege_cards=('香料与甜甜圈', '美好砂糖'),
    ),
    CharacterInfo(
        slug='red-rose', zh_name='红蔷薇', en_name='Red Rose',
        aliases=('红蔷薇', 'red-rose', 'red rose'),
        rarity=5, element='ignis', element_zh='燃烧', char_class='saviour', class_zh='救星',
        role='support', combat_style='战技支援',
        hotel_tags=('低频', '直伤'), hotel_assist_tags=('低频', '增益'),
        privilege_cards=('欢宴时刻', '咏爱之人'),
    ),
    CharacterInfo(
        slug='gratia', zh_name='库拉蒂', en_name='Gratia',
        aliases=('库拉蒂', 'gratia'),
        rarity=5, element='glacies', element_zh='凝结', char_class='guardian', class_zh='护卫',
        role='healer', combat_style='生存治疗',
        hotel_tags=('低频', '直伤'), hotel_assist_tags=('低频', '生存'),
        privilege_cards=('英勇与怜悯', '荣誉与谦卑'),
    ),
    CharacterInfo(
        slug='rex', zh_name='雷可司', en_name='Rex',
        aliases=('雷可司', 'rex'),
        rarity=5, element='fulmen', element_zh='电激', char_class='hero', class_zh='英雄',
        role='striker', combat_style='谐振输出',
        hotel_tags=('高频', '异常'), hotel_assist_tags=('高频', '异常'),
        privilege_cards=('公正裁决', '雨夜追凶'),
    ),
    CharacterInfo(
        slug='morgane', zh_name='摩戈', en_name='Morgane',
        aliases=('摩戈', 'morgane'),
        rarity=5, element='ferrugo', element_zh='腐化', char_class='victim', class_zh='亡者',
        role='support', combat_style='谐振支援',
        hotel_tags=('高频', '异常'), hotel_assist_tags=('高频', '治疗'),
        privilege_cards=(),
    ),
    CharacterInfo(
        slug='alf', zh_name='阿芙', en_name='Alf',
        aliases=('阿芙', 'alf'),
        rarity=4, element='ignis', element_zh='燃烧', char_class='hero', class_zh='英雄',
        role='striker', combat_style='谐振输出',
        hotel_tags=('破韧', '异常'), hotel_assist_tags=('低频', '增益'),
        privilege_cards=('再看一次烟火', '女仆的尝试'),
    ),
    CharacterInfo(
        slug='argos', zh_name='尔阁', en_name='Argos',
        aliases=('尔阁', 'argos'),
        rarity=4, element='glacies', element_zh='凝结', char_class='witness', class_zh='证人',
        role='support', combat_style='战场支援',
        hotel_tags=('高频', '直伤'), hotel_assist_tags=('高频', '增益'),
        privilege_cards=('血橙与琴蕾', '冰块切割'),
    ),
    CharacterInfo(
        slug='bentham', zh_name='边沁', en_name='Bentham',
        aliases=('边沁', 'bentham'),
        rarity=4, element='glacies', element_zh='凝结', char_class='outlaw', class_zh='凶手',
        role='striker', combat_style='谐振输出',
        hotel_tags=('高频', '异常'), hotel_assist_tags=('高频', '异常'),
        privilege_cards=('日程空闲', '多线程工作'),
    ),
    CharacterInfo(
        slug='captain-kaboom', zh_name='咯噔队长', en_name='Captain Kaboom',
        aliases=('咯噔队长', '咯噔', 'captain-kaboom', 'captain kaboom'),
        rarity=4, element='radiatio', element_zh='辐射', char_class='saviour', class_zh='救星',
        role='breaker', combat_style='战技压制',
        hotel_tags=('破韧', '直伤'), hotel_assist_tags=('破韧', '增益'),
        privilege_cards=('拧动扳手', '连环爆破熊'),
    ),
    CharacterInfo(
        slug='cordelia', zh_name='考狄莱', en_name='Cordelia',
        aliases=('考狄莱', 'cordelia'),
        rarity=4, element='ignis', element_zh='燃烧', char_class='victim', class_zh='亡者',
        role='breaker', combat_style='战技压制',
        hotel_tags=('破韧', '直伤'), hotel_assist_tags=('破韧', '增益'),
        privilege_cards=(),
    ),
    CharacterInfo(
        slug='feys', zh_name='菲斯', en_name='Feys',
        aliases=('菲斯', 'feys'),
        rarity=4, element='gravitas', element_zh='重力', char_class='guardian', class_zh='护卫',
        role='healer', combat_style='生存治疗',
        hotel_tags=('低频', '异常'), hotel_assist_tags=('低频', '生存'),
        privilege_cards=(),
    ),
    CharacterInfo(
        slug='firtho', zh_name='法索', en_name='Firtho',
        aliases=('法索', 'firtho'),
        rarity=4, element='radiatio', element_zh='辐射', char_class='guardian', class_zh='护卫',
        role='healer', combat_style='生存治疗',
        hotel_tags=('低频', '直伤'), hotel_assist_tags=('低频', '治疗'),
        privilege_cards=('薄荷与迷迭香', '药草浸润'),
    ),
    CharacterInfo(
        slug='grimm', zh_name='格林', en_name='Grimm',
        aliases=('格林', 'grimm'),
        rarity=4, element='fulmen', element_zh='电激', char_class='witness', class_zh='证人',
        role='support', combat_style='战场支援',
        hotel_tags=('低频', '异常'), hotel_assist_tags=('低频', '增益'),
        privilege_cards=('拍摄取证', '深入调查'),
    ),
    CharacterInfo(
        slug='gucia', zh_name='古科', en_name='Gucia',
        aliases=('古科', 'gucia'),
        rarity=4, element='alba', element_zh='纯化', char_class='saviour', class_zh='救星',
        role='support', combat_style='谐振支援',
        hotel_tags=('低频', '异常'), hotel_assist_tags=('低频', '增益'),
        privilege_cards=('介入研究', '博闻深思'),
    ),
    CharacterInfo(
        slug='lorin', zh_name='劳伦', en_name='Lorin',
        aliases=('劳伦', 'lorin'),
        rarity=4, element='fulmen', element_zh='电激', char_class='guardian', class_zh='护卫',
        role='breaker', combat_style='谐振压制',
        hotel_tags=('破韧', '异常'), hotel_assist_tags=('破韧', '增益'),
        privilege_cards=('闪电与雷鸣', '再来一杯'),
    ),
    CharacterInfo(
        slug='skink', zh_name='蓝舌', en_name='Skink',
        aliases=('蓝舌', 'skink'),
        rarity=4, element='radiatio', element_zh='辐射', char_class='outlaw', class_zh='凶手',
        role='support', combat_style='战场支援',
        hotel_tags=('高频', '异常'), hotel_assist_tags=('高频', '增益'),
        privilege_cards=(),
    ),
    CharacterInfo(
        slug='susan', zh_name='梭闪', en_name='Susan',
        aliases=('梭闪', 'susan'),
        rarity=4, element='gravitas', element_zh='重力', char_class='guardian', class_zh='护卫',
        role='support', combat_style='战场支援',
        hotel_tags=('高频', '直伤'), hotel_assist_tags=('高频', '增益'),
        privilege_cards=(),
    ),
)

BY_SLUG: dict[str, CharacterInfo] = {c.slug: c for c in CHARACTERS}
EXTRA_LOOKS = {'detective-muninn': ('detective-huginn',)}
BY_ELEMENT: dict[str, tuple[str, ...]] = {
    elem: tuple(c.slug for c in CHARACTERS if c.element == elem) for elem in ELEMENTS
}

_ALIAS_MAP: dict[str, str] = {}
for _char in CHARACTERS:
    for _alias in (_char.slug, _char.zh_name, _char.en_name, *_char.aliases):
        _ALIAS_MAP[_alias.strip().casefold()] = _char.slug


def resolve_character(name: str | None) -> CharacterInfo | None:
    """将中英文名、别名或 slug 解析为标准 CharacterInfo。"""
    if not name or not isinstance(name, str):
        return None
    key = ''.join(name.split()).casefold()
    slug = _ALIAS_MAP.get(key)
    if slug:
        return BY_SLUG[slug]
    # 兜底子串匹配（如 OCR 读出「侦探·雾宁」或「馨西亚二世Lv.30」）
    for alias, target in sorted(_ALIAS_MAP.items(), key=lambda kv: len(kv[0]), reverse=True):
        if len(alias) >= 2 and alias in key:
            return BY_SLUG[target]
    return None


def zh_name(slug: str | None) -> str:
    if not slug:
        return '未知'
    info = BY_SLUG.get(slug)
    return info.zh_name if info else slug


def is_huginn(name: str) -> bool:
    """只在明确写了海基时区分外观，角色档案仍共用侦探。"""
    return '海基' in name or 'huginn' in name.casefold()
