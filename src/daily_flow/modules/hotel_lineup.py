"""希尔伯特旅馆自动配队的规则：默认主控用灰姑娘，2~4 号位是击破、生存、辅助各一名。不看画面，不发送输入。

先看练度，再看优先级：没练过的首选不如练过的次选。
"""
from dataclasses import dataclass

from src.daily_flow.char_catalog import resolve_character

LEAD = 'cinderella'
PREFERRED = {
    'alf': ('考狄莱', '古科', '法索'),
    'rex': ('劳伦', '格林', '法索'),
    'bentham': ('咯噔队长', '尔阁', '法索'),
    'detective-muninn': ('汀思黎', '梭闪', '法索'),
}
# 给灰姑娘搭队时每一类先用谁，1 最优先。没列出的按 3 算，类别看页面上的标签。
PARTNERS = {
    '击破': {'汀思黎': 1, '考狄莱': 2, '咯噔队长': 3, '劳伦': 3},
    '生存': {'库拉蒂': 1, '法索': 2, '摩戈': 2, '菲斯': 3},
    '辅助': {'馨西亚二世': 1, '红蔷薇': 1, '尔阁': 2, '梭闪': 3, '古科': 3, '阿芙': 3, '蓝舌': 3, '格林': 3},
}
DEALERS = '雷可司', '侦探', '边沁'  # 也是打主攻的，哪个位置都最后才用；侦探是主角，雾宁或海基
OTHERS = 3
LAST = OTHERS + 2  # 指定主 C 时，其他主攻只用来补空位
_LISTED = ({name: (kind, rank) for kind, names in PARTNERS.items() for name, rank in names.items()}
           | {name: (None, OTHERS + 1) for name in DEALERS})
_TAGS = ('生存', ('生存', '治疗')), ('击破', ('破韧',)), ('辅助', ('增益',))


@dataclass(frozen=True)
class Person:
    level: int
    kind: str | None = None  # 击破 / 生存 / 辅助；None 是哪一类都不算，'?' 是还没点开看过是谁
    rank: int = OTHERS
    star: int = 0


def listed(name, lead=None):
    info = resolve_character(name)
    if lead and info and info.role == 'striker':
        return None, LAST
    return _LISTED.get(info.zh_name if info else name)


def person(name, level, tags=(), lead=None):
    kind = next((kind for kind, words in _TAGS if set(words) & set(tags)), None)
    info = resolve_character(name)
    kind, rank = listed(name, lead) or (kind, OTHERS)
    if lead in PREFERRED and rank != LAST:
        rank = 1 if info and info.zh_name in PREFERRED[lead] else rank + 1
    return Person(level, kind, rank, info.rarity if info else 0)


def trained_level(advised, lead):
    """到这一级才算练过：登记页「推荐队伍等级」减 10，同时不低于主控减 20。"""
    return max((advised or 0) - 10, lead - 20)


def choose(people, need):
    """people 是按页面顺序排的 {卡位: Person}。返回要上阵的卡位；里面还有 '?' 的，点开看过名字再选一次。"""
    def ready(c):
        return people[c].level >= need

    def best(cells):  # 练过的先看优先级，再看等级、星级；都没练过就先看等级
        def order(c):
            p = people[c]
            return (0, p.rank, -p.level, -p.star) if ready(c) else (1, -p.level, p.rank, -p.star)
        return min(cells, key=order)

    def may_win(c, now):
        """还不知道是谁的 c，会不会比这一类现在最好的 now 更合适。"""
        if now is None or ready(c) and (not ready(now) or people[now].rank > 1):
            return True
        return ready(c) == ready(now) and people[c].level > people[now].level

    team = {}
    for kind in PARTNERS:
        left = [c for c in people if c not in team.values()]
        same = [c for c in left if people[c].kind == kind]
        now = best(same) if same else None
        unknown = [c for c in left if people[c].kind == '?' and may_win(c, now)]
        pick = min(unknown, key=lambda c: -people[c].level) if unknown else now
        if pick is not None:
            team[kind] = pick
    if any(people[c].kind == '?' for c in team.values()):
        return list(team.values())
    for kind in PARTNERS:  # 这一类一个人都没有，用剩下的人里最好的补上
        left = [c for c in people if c not in team.values()]
        if kind not in team and left:
            team[kind] = best([c for c in left if people[c].rank != LAST] or left)
    return [team[kind] for kind in PARTNERS if kind in team]
