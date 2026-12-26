"""各角色在轴里怎么用：按队伍排一套参考轴，写轴时给提醒，程序打时知道哪个键只能按一次。只有数据，不发送输入。

按游戏内的技能说明和玩家公开的打法归纳，秒数是玩家实测，会随版本变。拿来当起点，再照自己的练度改。"""
from dataclasses import dataclass, replace

from src.daily_flow.axis import EMPTY, KINDS, AxisError, make, parse
from src.daily_flow.char_catalog import resolve_character

ORDER = {'support': 0, 'healer': 1, 'breaker': 2, 'striker': 3}  # 加增益的先上，输出最后上、待得最久


@dataclass(frozen=True)
class Use:
    line: str             # 上场后依次做什么，和轴文件的写法一样
    quick: bool = False   # 最后一下按完就能走，下一个人可以紧跟着切（合轴）
    hold: bool = False    # 技能要长按，点一下发挥不出来
    stay: tuple = ()      # (动作, 秒数, 说明)：放完这一下至少还要在场这么久
    once: tuple = ()      # 放完图标仍亮、多按一下会出别的招的动作：每步只按一次，不补按


USES = {
    '灰姑娘': Use('技能?, 普攻 2.5秒, 绝技?, 技能?, 普攻 4秒, 长按普攻 1秒, 普攻 4.5秒, 技能?, 普攻 2秒',
               stay=('ultimate', 11, '绝技后的爆发约 12 秒'), once=('skill', 'ultimate')),
    '汀思黎': Use('长按普攻 1.2秒, 技能?, 普攻 5秒, 绝技?', stay=('skill', 4.5, '技能后开枪约 5 秒'), once=('skill',)),
    '馨西亚二世': Use('绝技?, 长按普攻 1秒, 技能?', quick=True, once=('skill',)),
    '库拉蒂': Use('绝技?, 技能?', quick=True),
    '考狄莱': Use('绝技?, 技能?', quick=True, once=('skill',)),
    '侦探': Use('绝技?, 技能?, 等待 1秒, 技能?, 等待 1秒, 技能?, 普攻 3秒, 长按技能? 1秒, 普攻 1秒', once=('skill',)),
    '法索': Use('长按技能? 1.8秒, 等待 0.4秒, 绝技?', hold=True, once=('skill',)),
    '阿芙': Use('技能?, 普攻 4.5秒, 长按普攻 1秒, 绝技?, 长按普攻 1秒', stay=('skill', 4.4, '技能后的架枪约 4.4 秒')),
    '格林': Use('绝技?, 技能?, 等待 1秒, 技能?, 等待 1.4秒', once=('skill',)),
    '劳伦': Use('技能?, 绝技?, 普攻 2.5秒, 技能?, 长按技能? 1秒, 普攻 2秒'),
    '尔阁': Use('绝技?, 普攻 1.5秒, 技能?, 等待 1.3秒', once=('skill',)),
    '边沁': Use('绝技?, 技能?, 等待 1秒, 技能?, 长按普攻 2.5秒', once=('skill',)),
    '咯噔队长': Use('技能?, 长按普攻 1秒, 绝技?'),
    '蓝舌': Use('绝技?, 普攻 2.5秒, 长按技能? 1秒', hold=True, once=('skill',)),
    '梭闪': Use('技能?, 长按技能? 1秒, 绝技?, 长按普攻 0.5秒'),
    '菲斯': Use('绝技?, 普攻 1.5秒, 技能?, 长按普攻 1.2秒, 等待 1秒', once=('skill',)),
    '古科': Use('绝技?, 长按普攻 1秒, 长按技能? 1秒', hold=True),
    '雷可司': Use('技能?, 等待 1秒, 技能?, 等待 1秒, 技能?, 等待 1秒, 绝技?, 技能?, 等待 1秒, 技能?, 普攻 3秒', once=('skill',)),
    '红蔷薇': Use('绝技?, 普攻 2.5秒, 技能?, 长按普攻 1秒, 等待 1秒'),
    '摩戈': Use('技能?, 长按普攻 0.7秒, 绝技?', once=('ultimate',)),
}
OTHER = Use('绝技?, 技能?, 普攻 2秒')  # 名录里还没有的新角色

SAMPLE = """名称: 灰姑娘队（示例）
队伍: 灰姑娘, 汀思黎, 馨西亚二世, 库拉蒂
[启动]
库拉蒂 绝技?, 技能
+馨西亚二世 绝技?, 技能
+汀思黎 技能, 普攻 5秒, 绝技?
[循环]
灰姑娘 技能?, 普攻 2.5秒, 绝技?, 技能?, 普攻 4秒, 长按普攻 1秒, 普攻 4.5秒, 技能?, 普攻 2秒
库拉蒂 绝技?, 技能?
+馨西亚二世 绝技?, 技能?
+汀思黎 技能?, 普攻 5秒, 绝技?
"""


def suggest(team):
    """给这支队伍排一套参考循环，返回步骤。同类角色里，排在前面的位置后上场。"""
    def rank(name):
        info = resolve_character(name)
        return ORDER.get(info.role, 2) if info else 2
    slots = sorted((n for n, name in enumerate(team, 1) if name != EMPTY), key=lambda n: (rank(team[n-1]), -n))
    if not slots:
        raise AxisError(['还没选队伍'])
    lines, joined = [], False
    for slot in slots:
        use = USES.get(team[slot-1], OTHER)
        lines.append(f'{"+"*joined}{slot} {use.line}')
        joined = use.quick
    loop = parse('\n'.join([f'队伍: {", ".join(team)}', '[循环]', *lines]), draft=True).loop
    if not any(step.kind == 'attack' for step in loop):  # 全是按一下就走的辅助
        loop += (replace(make('attack'), seconds=3.),)
    return loop


def tips(axis):
    """写法没错但打起来会吃亏的地方，每条一句。"""
    found = []

    def say(text):
        if text not in found:
            found.append(text)
    for steps in (axis.opening, axis.loop):
        stays, name = [], None  # 按每次上场分段：(谁, 这次上场的步骤)
        for step in steps:
            if step.kind == 'switch':
                name = axis.team[step.slot-1] if 0 < step.slot <= len(axis.team) else None
                stays.append((name, []))
            elif stays:
                stays[-1][1].append(step)
        alone = len(stays) < 2 and steps is axis.loop  # 整圈只有一个人，不会切走
        for name, own in stays:
            use, kinds = USES.get(name), [step.kind for step in own]
            if use is None:
                continue
            if use.hold and 'skill' in kinds:
                say(f'{name}的技能要按住才有用，把「技能」换成「长按技能」')
            if name == '库拉蒂' and ('skill', 'ultimate') in zip(kinds, kinds[1:]):
                say('库拉蒂要先绝技后技能，反过来技能会被吞掉')
            if name == '灰姑娘' and kinds.count('ultimate') > 1:
                say('灰姑娘上场一次只放一个绝技，再按一次会提前结束爆发')
            if use.stay and not alone and use.stay[0] in kinds:
                at = len(kinds)-1-kinds[::-1].index(use.stay[0])
                spent = sum(step.seconds for step in own[at+1:] if KINDS[step.kind].seconds)
                if spent < use.stay[1]:
                    say(f'{name}{use.stay[2]}，后面只留了 {spent:g} 秒，切走就打不完')
    return found
