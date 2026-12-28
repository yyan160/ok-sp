"""希尔伯特旅馆选卡词库（102 催化剂 / 140 个礼宾卡显示名 / 28 纪念品 + 重塑/熔铸/跨卡联动）。

纯静态结构化数据，供 hotel_strategy.py / hotel_policy.py 按三档策略（伤害 / 平衡 / 保守）、
重塑/熔铸联动与角色专属礼宾卡做三选一打分。
"""
from __future__ import annotations

from dataclasses import dataclass
import difflib
import re
from unicodedata import normalize

_CLEAN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")


@dataclass(frozen=True)
class CatalystInfo:
    name: str
    tier: int                  # 1=基础催化剂, 2=强化催化剂
    element: str | None        # 对应 7 潜质之一，None 表示泛用/真伤
    tags: tuple[str, ...]
    trigger: str               # normal | skill | crit | side | break | any


@dataclass(frozen=True)
class PrivilegeCardInfo:
    name: str
    rarity: int                # 内部评分档：蓝2、紫3、金4
    tags: tuple[str, ...]
    element: str | None
    exclusive_char: str | None # 角色专属礼宾卡 canonical slug
    universal: bool            # 通用高收益增伤/暴击/减防类


@dataclass(frozen=True)
class CurioInfo:
    name: str
    rarity: int                # 1=灰, 2=绿, 3=蓝, 4=紫
    base_score: float          # 通用净收益分（负面纪念品为强负分）
    synergy_tags: tuple[str, ...]
    avoid_tags: tuple[str, ...]


CATALYSTS: tuple[CatalystInfo, ...] = (
    # T1 基础催化剂（51 张，现行 5 位 ID 池 10001..10051）
    CatalystInfo('发烟硫', 1, 'ignis', ('高频', '直伤'), 'normal'),
    CatalystInfo('斜长晶', 1, 'glacies', ('高频', '直伤'), 'skill'),
    CatalystInfo('绿磷叶', 1, 'gravitas', ('高频', '直伤'), 'skill'),
    CatalystInfo('绿铜矿', 1, 'fulmen', ('高频', '直伤'), 'crit'),
    CatalystInfo('云母铀', 1, 'radiatio', ('高频', '异常'), 'normal'),
    CatalystInfo('生水银', 1, 'alba', ('高频', '异常'), 'skill'),
    CatalystInfo('辰砂泥', 1, 'ferrugo', ('高频', '异常'), 'skill'),
    CatalystInfo('猫眼晶', 1, None, ('高频', '真伤'), 'normal'),
    CatalystInfo('沸腾矾', 1, 'ignis', ('低频', '直伤'), 'normal'),
    CatalystInfo('寒水方', 1, 'glacies', ('低频', '直伤'), 'skill'),
    CatalystInfo('绀石英', 1, 'gravitas', ('低频', '直伤'), 'skill'),
    CatalystInfo('斑铜矿', 1, 'fulmen', ('低频', '异常'), 'normal'),
    CatalystInfo('振钴华', 1, 'radiatio', ('低频', '异常'), 'skill'),
    CatalystInfo('无垢金', 1, 'alba', ('低频', '异常'), 'skill'),
    CatalystInfo('变色钴', 1, 'ferrugo', ('低频', '异常'), 'break'),
    CatalystInfo('火彩晶', 1, None, ('低频', '直伤'), 'normal'),
    CatalystInfo('烟黄晶', 1, None, ('低频', '真伤'), 'any'),
    CatalystInfo('橘硫磺', 1, 'ignis', ('破韧', '直伤'), 'break'),
    CatalystInfo('浸水蓝', 1, 'glacies', ('破韧', '直伤'), 'break'),
    CatalystInfo('锂辉石', 1, 'gravitas', ('破韧', '直伤'), 'break'),
    CatalystInfo('焦化铜', 1, 'fulmen', ('破韧', '异常'), 'break'),
    CatalystInfo('射气泉', 1, 'radiatio', ('破韧', '异常'), 'break'),
    CatalystInfo('透石英', 1, 'alba', ('破韧', '异常'), 'break'),
    CatalystInfo('千层山', 1, None, ('破韧', '真伤'), 'break'),
    CatalystInfo('淡红银', 1, 'ignis', ('持续', '直伤'), 'normal'),
    CatalystInfo('钴华晶', 1, 'glacies', ('持续', '直伤'), 'crit'),
    CatalystInfo('透绿柱', 1, 'gravitas', ('持续', '直伤'), 'skill'),
    CatalystInfo('黑煤晶', 1, 'fulmen', ('持续', '直伤'), 'skill'),
    CatalystInfo('萃取钴', 1, 'radiatio', ('持续', '异常'), 'normal'),
    CatalystInfo('暗淡蓝', 1, 'alba', ('持续', '异常'), 'break'),
    CatalystInfo('溶蚀盐', 1, 'ferrugo', ('持续', '异常'), 'skill'),
    CatalystInfo('斑驳金', 1, 'ferrugo', ('持续', '异常'), 'skill'),
    CatalystInfo('幽影晶', 1, None, ('持续', '真伤'), 'normal'),
    CatalystInfo('紫金砂', 1, 'ferrugo', ('协战', '直伤'), 'side'),
    CatalystInfo('白柱盐', 1, 'gravitas', ('协战', '异常'), 'side'),
    CatalystInfo('白云母', 1, None, ('协战', '真伤'), 'side'),
    CatalystInfo('水坦桑', 1, 'fulmen', ('协战', '直伤'), 'side'),
    CatalystInfo('水绿矾', 1, 'radiatio', ('协战', '异常'), 'side'),
    CatalystInfo('熔炼晶', 1, None, ('协战', '真伤'), 'side'),
    CatalystInfo('红玛瑙', 1, 'ignis', ('协战', '直伤'), 'side'),
    CatalystInfo('雾凇晶', 1, 'glacies', ('协战', '异常'), 'side'),
    CatalystInfo('闪雷晶', 1, None, ('协战', '真伤'), 'side'),
    CatalystInfo('硫黄华', 1, None, ('协战', '增益'), 'side'),
    CatalystInfo('红石髓', 1, None, ('协战', '生存'), 'side'),
    CatalystInfo('白灵砂', 1, None, ('协战', '增益'), 'side'),
    CatalystInfo('猛火油', 1, None, ('协战', '增益'), 'side'),
    CatalystInfo('蛇石灰', 1, None, ('协战', '生存'), 'side'),
    CatalystInfo('日出红', 1, None, ('协战', '生存'), 'side'),
    CatalystInfo('月石英', 1, None, ('协战', '生存'), 'side'),
    CatalystInfo('水蓝贝', 1, None, ('协战', '增益'), 'side'),
    CatalystInfo('火欧珀', 1, None, ('协战', '生存'), 'any'),
    # T2 重塑强化催化剂（51 张，现行 5 位 ID 池 20001..20051）
    CatalystInfo('熔融硫', 2, 'ignis', ('高频', '直伤'), 'normal'),
    CatalystInfo('簇生晶', 2, 'glacies', ('高频', '直伤'), 'skill'),
    CatalystInfo('柱星叶', 2, 'gravitas', ('高频', '直伤'), 'skill'),
    CatalystInfo('翠绿铜', 2, 'fulmen', ('高频', '直伤'), 'crit'),
    CatalystInfo('粒子碳', 2, 'radiatio', ('高频', '异常'), 'normal'),
    CatalystInfo('熟水银', 2, 'alba', ('高频', '异常'), 'skill'),
    CatalystInfo('血辰石', 2, 'ferrugo', ('高频', '异常'), 'skill'),
    CatalystInfo('星光晶', 2, None, ('高频', '真伤'), 'normal'),
    CatalystInfo('炽热矾', 2, 'ignis', ('低频', '直伤'), 'normal'),
    CatalystInfo('棱冰方', 2, 'glacies', ('低频', '直伤'), 'skill'),
    CatalystInfo('星石英', 2, 'gravitas', ('低频', '直伤'), 'skill'),
    CatalystInfo('雷击铜', 2, 'fulmen', ('低频', '异常'), 'normal'),
    CatalystInfo('交响钴', 2, 'radiatio', ('低频', '异常'), 'skill'),
    CatalystInfo('百炼金', 2, 'alba', ('低频', '异常'), 'skill'),
    CatalystInfo('律钴华', 2, 'ferrugo', ('低频', '异常'), 'break'),
    CatalystInfo('榴尖晶', 2, None, ('低频', '真伤'), 'normal'),
    CatalystInfo('金晶硫', 2, None, ('低频', '真伤'), 'any'),
    CatalystInfo('绯硫磺', 2, 'ignis', ('破韧', '直伤'), 'break'),
    CatalystInfo('冰海纹', 2, 'glacies', ('破韧', '直伤'), 'break'),
    CatalystInfo('柱锂辉', 2, 'gravitas', ('破韧', '直伤'), 'break'),
    CatalystInfo('雷击灰', 2, 'fulmen', ('破韧', '异常'), 'break'),
    CatalystInfo('沉枢铁', 2, 'radiatio', ('破韧', '异常'), 'break'),
    CatalystInfo('绿玉髓', 2, 'alba', ('破韧', '异常'), 'break'),
    CatalystInfo('四季石', 2, None, ('破韧', '真伤'), 'break'),
    CatalystInfo('深红银', 2, 'ignis', ('持续', '直伤'), 'normal'),
    CatalystInfo('钴华簇', 2, 'glacies', ('持续', '直伤'), 'crit'),
    CatalystInfo('金绿柱', 2, 'gravitas', ('持续', '直伤'), 'skill'),
    CatalystInfo('黝黑铜', 2, 'fulmen', ('持续', '直伤'), 'skill'),
    CatalystInfo('极钴华', 2, 'radiatio', ('持续', '异常'), 'normal'),
    CatalystInfo('昏星粉', 2, 'alba', ('持续', '异常'), 'break'),
    CatalystInfo('消溶盐', 2, 'ferrugo', ('持续', '异常'), 'skill'),
    CatalystInfo('钝光金', 2, 'ferrugo', ('持续', '异常'), 'skill'),
    CatalystInfo('彩蝶晶', 2, None, ('持续', '真伤'), 'normal'),
    CatalystInfo('流银方', 2, 'ferrugo', ('协战', '直伤'), 'side'),
    CatalystInfo('金辉盐', 2, 'gravitas', ('协战', '异常'), 'side'),
    CatalystInfo('白莫桑', 2, None, ('协战', '真伤'), 'side'),
    CatalystInfo('泪坦桑', 2, 'fulmen', ('协战', '直伤'), 'side'),
    CatalystInfo('玫瑰矾', 2, 'radiatio', ('协战', '异常'), 'side'),
    CatalystInfo('爆花晶', 2, None, ('协战', '真伤'), 'side'),
    CatalystInfo('南红石', 2, 'ignis', ('协战', '直伤'), 'side'),
    CatalystInfo('南极水', 2, 'glacies', ('协战', '异常'), 'side'),
    CatalystInfo('异火晶', 2, None, ('协战', '真伤'), 'side'),
    CatalystInfo('爆裂硝', 2, None, ('协战', '增益'), 'side'),
    CatalystInfo('红碧玺', 2, None, ('协战', '生存'), 'side'),
    CatalystInfo('金刚砂', 2, None, ('协战', '增益'), 'side'),
    CatalystInfo('橘火石', 2, None, ('协战', '增益'), 'side'),
    CatalystInfo('蛇杖石', 2, None, ('协战', '生存'), 'side'),
    CatalystInfo('暖阳石', 2, None, ('协战', '生存'), 'side'),
    CatalystInfo('冷月石', 2, None, ('协战', '生存'), 'side'),
    CatalystInfo('车渠贝', 2, None, ('协战', '增益'), 'side'),
    CatalystInfo('焰中影', 2, None, ('协战', '生存'), 'any'),
)

PRIVILEGE_CARDS: tuple[PrivilegeCardInfo, ...] = (
    PrivilegeCardInfo('午后秘话', 2, ('高频',), None, None, False),
    PrivilegeCardInfo('同频回响', 2, ('高频',), 'ignis', None, False),
    PrivilegeCardInfo('聚光灯下', 2, ('高频', '持续'), None, None, False),
    PrivilegeCardInfo('灵性增幅', 3, ('高频',), None, None, False),
    PrivilegeCardInfo('延音踏板', 3, ('高频',), None, None, False),
    PrivilegeCardInfo('甲胄洞穿', 4, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('刻录唱片', 4, ('高频',), None, None, False),
    PrivilegeCardInfo('落日海滩', 2, ('低频',), None, None, False),
    PrivilegeCardInfo('狩猎季节', 2, ('低频', '持续'), None, None, False),
    PrivilegeCardInfo('猎场谣言', 3, ('低频',), None, None, False),
    PrivilegeCardInfo('齿轮咬合', 3, (), None, None, False),
    PrivilegeCardInfo('齿轮旋转', 4, ('低频',), None, None, False),
    PrivilegeCardInfo('宫廷舞蹈', 4, ('低频',), None, None, False),
    PrivilegeCardInfo('弱点识破', 2, ('破韧',), None, None, False),
    PrivilegeCardInfo('深夜舞厅', 2, ('破韧',), None, None, False),
    PrivilegeCardInfo('暮霭昏沉', 2, ('破韧', '持续'), None, None, False),
    PrivilegeCardInfo('玻璃人偶', 3, (), None, None, False),
    PrivilegeCardInfo('银色舞鞋', 3, ('破韧', '持续'), None, None, True),
    PrivilegeCardInfo('舞曲的回声', 3, ('大招', '破韧'), None, None, True),
    PrivilegeCardInfo('双重奇袭', 4, (), None, None, True),
    PrivilegeCardInfo('追猎的印记', 4, ('破韧',), None, None, False),
    PrivilegeCardInfo('独舞之人', 4, ('破韧',), None, None, False),
    PrivilegeCardInfo('破晓金星', 2, ('持续',), None, None, False),
    PrivilegeCardInfo('血酒之吻', 2, ('持续',), None, None, False),
    PrivilegeCardInfo('诞生的星', 2, ('持续',), 'ignis', None, False),
    PrivilegeCardInfo('纸醉金迷', 3, ('持续',), None, None, False),
    PrivilegeCardInfo('盛血酒杯', 3, ('持续',), None, None, False),
    PrivilegeCardInfo('指数增长', 3, ('持续',), None, None, False),
    PrivilegeCardInfo('带翅的流言', 3, ('持续',), None, None, False),
    PrivilegeCardInfo('指数爆炸', 3, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('晚宴的毒汤', 4, ('持续',), None, None, False),
    PrivilegeCardInfo('红色假面', 4, ('持续',), None, None, False),
    PrivilegeCardInfo('黑色蜂蜜', 4, ('持续',), None, None, False),
    PrivilegeCardInfo('开幕鸣铳', 2, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('地窖陈酿', 2, ('直伤',), None, None, True),
    PrivilegeCardInfo('地窖新酒', 2, ('直伤',), None, None, True),
    PrivilegeCardInfo('开幕示威', 3, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('酩酊大醉', 3, ('生存', '直伤'), None, None, True),
    PrivilegeCardInfo('香槟喷涌', 3, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('点燃苦艾', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('手抄本·直击', 4, (), None, None, False),
    PrivilegeCardInfo('狩猎的骑士', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('吟游诗人之弓', 2, ('异常', '直伤'), None, None, True),
    PrivilegeCardInfo('吟游诗人之琴', 2, ('异常', '直伤'), None, None, True),
    PrivilegeCardInfo('梦乡的共鸣', 3, ('异常',), None, None, False),
    PrivilegeCardInfo('升华的共鸣', 3, ('异常',), None, None, False),
    PrivilegeCardInfo('弹奏竖琴', 4, ('异常', '直伤'), None, None, True),
    PrivilegeCardInfo('手抄本·异常', 4, (), None, None, False),
    PrivilegeCardInfo('狩猎的弓箭手', 4, ('异常', '直伤'), None, None, True),
    PrivilegeCardInfo('万物低语', 4, ('异常', '直伤'), None, None, True),
    PrivilegeCardInfo('高声合唱', 4, ('异常', '高频'), None, None, False),
    PrivilegeCardInfo('万物喝彩', 4, ('异常',), None, None, False),
    PrivilegeCardInfo('授勋仪式', 2, ('直伤',), None, None, True),
    PrivilegeCardInfo('无血的加护', 2, ('直伤',), None, None, True),
    PrivilegeCardInfo('缺血的加护', 3, ('生存', '直伤'), None, None, True),
    PrivilegeCardInfo('行进的号角', 3, ('持续', '直伤'), None, None, True),
    PrivilegeCardInfo('至死方休', 3, ('持续', '生存', '直伤'), None, None, True),
    PrivilegeCardInfo('以身化盾', 4, ('生存',), None, None, False),
    PrivilegeCardInfo('炼金药·攻击', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('处刑之王', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('密信的指引', 2, ('生存',), None, None, True),
    PrivilegeCardInfo('药用铃兰', 2, ('生存',), None, None, False),
    PrivilegeCardInfo('安神的草药', 2, ('生存',), None, None, True),
    PrivilegeCardInfo('无垢锋芒', 3, ('生存',), None, None, True),
    PrivilegeCardInfo('零值收敛', 3, ('生存',), None, None, False),
    PrivilegeCardInfo('开幕游行', 3, ('生存',), None, None, False),
    PrivilegeCardInfo('过度保护', 4, ('持续', '生存'), None, None, False),
    PrivilegeCardInfo('炼金药·生命', 4, ('生存',), None, None, False),
    PrivilegeCardInfo('生长祝福', 4, ('生存',), None, None, False),
    PrivilegeCardInfo('虔诚的祈祷', 2, ('直伤',), None, None, True),
    PrivilegeCardInfo('加护之盾', 2, ('生存',), None, None, False),
    PrivilegeCardInfo('青铜圆盾', 2, ('持续', '生存'), None, None, False),
    PrivilegeCardInfo('苦难与奇迹', 3, (), None, None, False),
    PrivilegeCardInfo('奖励小圆饼', 3, ('持续', '生存', '直伤'), None, None, True),
    PrivilegeCardInfo('以残躯铸盾', 3, ('生存',), None, None, False),
    PrivilegeCardInfo('炼金药·防御', 3, ('直伤',), None, None, True),
    PrivilegeCardInfo('盾与意志', 4, ('生存', '直伤'), None, None, True),
    PrivilegeCardInfo('盾上家徽', 4, ('生存',), None, None, False),
    PrivilegeCardInfo('挑战之猎物', 2, ('破韧',), None, None, True),
    PrivilegeCardInfo('奇袭的回声', 2, (), None, None, False),
    PrivilegeCardInfo('短暂的终结', 2, (), None, None, False),
    PrivilegeCardInfo('开始与终结', 2, (), None, None, False),
    PrivilegeCardInfo('印记之猎物', 3, ('破韧',), None, None, True),
    PrivilegeCardInfo('背负枷锁之人', 3, (), None, None, False),
    PrivilegeCardInfo('开幕准备', 3, (), None, None, False),
    PrivilegeCardInfo('鸢盾与骑枪', 3, ('生存',), None, None, False),
    PrivilegeCardInfo('秘银鸢盾', 3, ('真伤', '生存'), None, None, False),
    PrivilegeCardInfo('须臾繁华', 4, ('高频', '低频'), None, None, False),
    PrivilegeCardInfo('挥金如土', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('秘银重盾', 4, ('真伤',), None, None, False),
    PrivilegeCardInfo('马车冲撞', 4, ('低频',), None, None, False),
    PrivilegeCardInfo('等价交易', 4, ('生存',), None, None, False),
    PrivilegeCardInfo('赏金猎人', 4, (), None, None, False),
    PrivilegeCardInfo('隐秘的成长', 4, (), None, None, False),
    PrivilegeCardInfo('锋利的兵刃', 2, (), None, None, True),
    PrivilegeCardInfo('手抄本·击打', 3, (), None, None, False),
    PrivilegeCardInfo('高塔的泣声', 4, (), None, None, False),
    PrivilegeCardInfo('淬火的箭矢', 2, (), None, None, True),
    PrivilegeCardInfo('巷尾悬案', 3, ('生存',), None, None, False),
    PrivilegeCardInfo('手抄本·秘术', 3, (), None, None, False),
    PrivilegeCardInfo('荣誉的决斗', 2, (), None, None, True),
    PrivilegeCardInfo('演出安可', 3, (), None, None, False),
    PrivilegeCardInfo('手抄本·终结', 3, (), None, None, False),
    PrivilegeCardInfo('追猎的狂喜', 3, (), None, None, False),
    PrivilegeCardInfo('冰镇潘趣', 4, ('直伤',), None, None, True),
    PrivilegeCardInfo('游骑兵的慷慨', 4, (), None, None, False),
    PrivilegeCardInfo('再看一次烟火', 4, (), None, 'alf', False),
    PrivilegeCardInfo('女仆的尝试', 4, (), None, 'alf', False),
    PrivilegeCardInfo('血橙与琴蕾', 4, (), None, 'argos', False),
    PrivilegeCardInfo('冰块切割', 4, ('持续',), 'glacies', 'argos', False),
    PrivilegeCardInfo('日程空闲', 4, (), None, 'bentham', False),
    PrivilegeCardInfo('多线程工作', 4, (), None, 'bentham', False),
    PrivilegeCardInfo('拧动扳手', 4, (), None, 'captain-kaboom', False),
    PrivilegeCardInfo('连环爆破熊', 4, (), None, 'captain-kaboom', False),
    PrivilegeCardInfo('火海流淌', 4, (), None, 'cinderella', False),
    PrivilegeCardInfo('火中锻剑', 4, ('持续', '真伤'), None, 'cinderella', False),
    PrivilegeCardInfo('香料与甜甜圈', 4, (), None, 'cynthia-ii', False),
    PrivilegeCardInfo('美好砂糖', 4, (), None, 'cynthia-ii', False),
    PrivilegeCardInfo('猎鹿时节', 4, (), 'gravitas', 'detective-muninn', False),
    PrivilegeCardInfo('猎狼时节', 4, (), None, 'detective-muninn', False),
    PrivilegeCardInfo('薄荷与迷迭香', 4, (), None, 'firtho', False),
    PrivilegeCardInfo('药草浸润', 4, ('生存',), None, 'firtho', False),
    PrivilegeCardInfo('英勇与怜悯', 4, ('生存',), None, 'gratia', False),
    PrivilegeCardInfo('荣誉与谦卑', 4, (), None, 'gratia', False),
    PrivilegeCardInfo('拍摄取证', 4, (), None, 'grimm', False),
    PrivilegeCardInfo('深入调查', 4, (), None, 'grimm', False),
    PrivilegeCardInfo('介入研究', 4, (), None, 'gucia', False),
    PrivilegeCardInfo('博闻深思', 4, (), None, 'gucia', False),
    PrivilegeCardInfo('闪电与雷鸣', 4, (), None, 'lorin', False),
    PrivilegeCardInfo('再来一杯', 4, (), None, 'lorin', False),
    PrivilegeCardInfo('欢宴时刻', 4, (), None, 'red-rose', False),
    PrivilegeCardInfo('咏爱之人', 4, (), None, 'red-rose', False),
    PrivilegeCardInfo('公正裁决', 4, (), None, 'rex', False),
    PrivilegeCardInfo('雨夜追凶', 4, (), None, 'rex', False),
    # 本地现行表中可识别的补录，是否掉落以实机画面为准。
    PrivilegeCardInfo('爵士大调', 3, ('高频',), None, None, False),
    PrivilegeCardInfo('双重升华', 2, ('低频',), None, None, False),
    PrivilegeCardInfo('摸奖轮盘', 3, ('低频',), None, None, False),
    PrivilegeCardInfo('满载而归', 4, (), None, None, False),
    PrivilegeCardInfo('快马加鞭', 2, (), None, None, False),
    PrivilegeCardInfo('开幕礼花', 4, ('高频', '低频', '破韧', '持续'), None, None, False),
)

CURIOS: tuple[CurioInfo, ...] = (
    CurioInfo('祈梦之罟', 3, 16.0, (), ()),
    CurioInfo('守护吊坠', 3, 18.0, (), ()),
    CurioInfo('警用餐盒', 3, 20.0, (), ()),
    CurioInfo('启动资金', 2, 20.0, (), ()),
    CurioInfo('公正之秤', 4, 18.0, (), ()),
    CurioInfo('贪婪之口', 1, -75.0, (), ()),
    CurioInfo('黄金壶', 2, 24.0, (), ()),
    CurioInfo('促销优惠券', 2, 16.0, (), ()),
    CurioInfo('贵宾服务礼单', 1, -80.0, (), ()),
    CurioInfo('下行债券', 1, -85.0, (), ()),
    CurioInfo('上行债券', 2, 18.0, (), ()),
    CurioInfo('翻倍的筹码', 3, 22.0, (), ()),
    CurioInfo('奥古利亚纪念币', 4, 22.0, (), ()),
    CurioInfo('秘密雪克杯', 2, 34.0, (), ()),
    CurioInfo('金枝之剪', 4, 12.0, ('生存', '直伤'), ()),
    CurioInfo('藏匿的尖刺', 4, 8.0, ('生存', '直伤'), ()),
    CurioInfo('饮鸩之鞭', 4, 38.0, ('高频', '直伤'), ()),
    CurioInfo('损坏的时间', 4, -45.0, (), ()),
    CurioInfo('强运纸牌', 4, 35.0, ('高频', '异常', '持续'), ()),
    CurioInfo('隐忍与爆发', 4, 14.0, ('低频',), ('高频',)),
    CurioInfo('训练的基础', 4, 22.0, ('高频', '低频', '直伤'), ('异常',)),
    CurioInfo('异常药剂测试', 4, 18.0, ('异常',), ('直伤',)),
    CurioInfo('双重灼烧', 4, 42.0, ('直伤', '高频', '低频'), ()),
    CurioInfo('噩梦侵蚀', 4, 16.0, ('持续',), ()),
    CurioInfo('苦修之路', 4, 15.0, (), ()),
    CurioInfo('追猎', 4, 30.0, (), ()),
    CurioInfo('加护勋章', 4, 24.0, ('生存',), ()),
    CurioInfo('幸运吊坠', 4, 26.0, ('高频', '大招'), ()),
)

CATALYSTS_BY_NAME: dict[str, CatalystInfo] = {c.name: c for c in CATALYSTS}
PRIVILEGE_BY_NAME: dict[str, PrivilegeCardInfo] = {c.name: c for c in PRIVILEGE_CARDS}
CURIOS_BY_NAME: dict[str, CurioInfo] = {c.name: c for c in CURIOS}

# 现行 5 位 ID 池的 51 对「T1 基础 -> T2 重塑」映射（按 10xxx / 20xxx 序号一一对应）。
CATALYST_RESHAPE_PAIRS: tuple[tuple[str, str], ...] = tuple(
    (CATALYSTS[i].name, CATALYSTS[i + 51].name) for i in range(51)
)
T1_TO_T2: dict[str, str] = dict(CATALYST_RESHAPE_PAIRS)
T2_TO_T1: dict[str, str] = {t2: t1 for t1, t2 in CATALYST_RESHAPE_PAIRS}

# 熔铸（T2 + T2 -> T3）配方中双方原料均在现行 5 位 ID 池里的 29 条组合。
# 注：SilverWiki/Nuada 中这些配方挂在 3xx/3xxx 池，仅作选卡协同加分参考，不影响安全校验。
MELT_RECIPES: tuple[tuple[str, str, str], ...] = (
    ('熔融硫', '雷击铜', '焦化铜'),
    ('熔融硫', '熟水银', '辰砂泥'),
    ('熔融硫', '消溶盐', '炉底灰'),
    ('雷击铜', '熟水银', '紫金砂'),
    ('雷击铜', '消溶盐', '焦黑盐'),
    ('炽热矾', '熟水银', '血辰石'),
    ('炽热矾', '百炼金', '斑驳金'),
    ('炽热矾', '簇生晶', '污浊盐'),
    ('熔融硫', '深红银', '硫银粉'),
    ('熟水银', '深红银', '血石英'),
    ('棱冰方', '深红银', '夜明方'),
    ('雷击铜', '棱冰方', '雷击灰'),
    ('熟水银', '棱冰方', '流银方'),
    ('熔融硫', '星光晶', '火彩晶'),
    ('雷击铜', '星光晶', '闪雷晶'),
    ('深红银', '星光晶', '榴尖晶'),
    ('蛇杖石', '百炼金', '青金石'),
    ('钴华簇', '熔融硫', '硫黄华'),
    ('南红石', '南极水', '赤玉冰'),
    ('粒子碳', '绿玉髓', '射气泉'),
    ('爆花晶', '交响钴', '变色钴'),
    ('交响钴', '极钴华', '律钴华'),
    ('红碧玺', '簇生晶', '赤珊瑚'),
    ('车渠贝', '蛇杖石', '子安贝'),
    ('星石英', '簇生晶', '月石英'),
    ('白莫桑', '消溶盐', '琉璃盐'),
    ('金辉盐', '熔融硫', '金晶硫'),
    ('柱星叶', '炽热矾', '水绿矾'),
    ('绯硫磺', '消溶盐', '绯岩盐'),
)

_MELT_PARTNERS: dict[str, tuple[tuple[str, str], ...]] = {}
for _a, _b, _out in MELT_RECIPES:
    _MELT_PARTNERS.setdefault(_a, ())
    _MELT_PARTNERS[_a] = (*_MELT_PARTNERS[_a], (_b, _out))
    _MELT_PARTNERS.setdefault(_b, ())
    _MELT_PARTNERS[_b] = (*_MELT_PARTNERS[_b], (_a, _out))

# 跨卡显式点名联动（双向查询，用于已持有其中一张时给另一张大幅协同分）。
CARD_SYNERGIES: tuple[tuple[str, str, str], ...] = (
    ('点燃苦艾', '双重灼烧', '暴击伤害再+100%'),
    ('弹奏竖琴', '双重灼烧', '谐振暴击倍率再+100%'),
    ('秘银重盾', '秘银鸢盾', '真伤提升并移除上限'),
)

_SYNERGY_MAP: dict[str, tuple[tuple[str, str], ...]] = {}
for _x, _y, _note in CARD_SYNERGIES:
    _SYNERGY_MAP.setdefault(_x, ())
    _SYNERGY_MAP[_x] = (*_SYNERGY_MAP[_x], (_y, _note))
    _SYNERGY_MAP.setdefault(_y, ())
    _SYNERGY_MAP[_y] = (*_SYNERGY_MAP[_y], (_x, _note))

# 纪念品分类：damage（伤害）/ money（招待券与经济）/ utility（刷新与资源）/ trap（负面避雷）
CURIO_CATEGORIES: dict[str, str] = {
    # 伤害类
    '双重灼烧': 'damage',
    '饮鸩之鞭': 'damage',
    '强运纸牌': 'damage',
    '金枝之剪': 'damage',
    '藏匿的尖刺': 'damage',
    '追猎': 'damage',
    '训练的基础': 'damage',
    '异常药剂测试': 'damage',
    '隐忍与爆发': 'damage',
    '噩梦侵蚀': 'damage',
    '加护勋章': 'damage',
    # 钱 / 经济类（招待券获取、折扣、即时返券）
    '黄金壶': 'money',
    '促销优惠券': 'money',
    '翻倍的筹码': 'money',
    '奥古利亚纪念币': 'money',
    '启动资金': 'money',
    '上行债券': 'money',
    # 功能 / 间接资源类（送卡、送纪念品、刷新、任务翻倍、回能）
    '秘密雪克杯': 'utility',
    '公正之秤': 'utility',
    '祈梦之罟': 'utility',
    '守护吊坠': 'utility',
    '警用餐盒': 'utility',
    '苦修之路': 'utility',
    '幸运吊坠': 'utility',
    # 负面 / 风险坑货
    '贪婪之口': 'trap',
    '贵宾服务礼单': 'trap',
    '下行债券': 'trap',
    '损坏的时间': 'trap',
}

# 礼宾卡三分法：damage（直接输出/增伤/暴击/攻击）/ assist_damage（冷却/回能/削韧/处决/易伤辅助输出）/ survival（防御/护盾/治疗/生命）
_PRIVILEGE_SURVIVAL = frozenset({
    '以身化盾', '密信的指引', '药用铃兰', '安神的草药', '过度保护',
    '炼金药·生命', '生长祝福', '虔诚的祈祷', '加护之盾', '青铜圆盾',
    '苦难与奇迹', '奖励小圆饼', '以残躯铸盾', '炼金药·防御', '盾与意志',
    '盾上家徽', '鸢盾与骑枪', '缺血的加护', '至死方休', '药草浸润',
    '英勇与怜悯',
})
_PRIVILEGE_ASSIST_DAMAGE = frozenset({
    '奇袭的回声', '短暂的终结', '开始与终结', '快马加鞭', '开幕准备',
    '满载而归', '演出安可', '追猎的狂喜', '舞曲的回声', '银色舞鞋',
    '玻璃人偶', '暮霭昏沉', '追猎的印记', '巷尾悬案', '赏金猎人',
    '游骑兵的慷慨', '带翅的流言', '血酒之吻', '盛血酒杯', '红色假面',
    '秘银鸢盾', '秘银重盾', '等价交易', '背负枷锁之人',
})

# 催化剂中的纯保命/防御类（其余按攻击/增伤/真伤/异常伤害分类）
_CATALYST_DEFENSE = frozenset({
    '白灵砂', '金刚砂',   # 全队防御力
    '水蓝贝', '车渠贝',   # 主控韧性 / 免眩晕
})
_CATALYST_SURVIVAL = frozenset({
    '红石髓', '红碧玺',   # 全队最大生命
    '蛇石灰', '蛇杖石',   # 主控护盾
    '日出红', '暖阳石',   # 持续回血
    '月石英', '冷月石',   # 即时回血
    '火欧珀', '焰中影',   # 复活甲
})
_CATALYST_ATTACK_BUFF = frozenset({
    '硫黄华', '爆裂硝',   # 全队攻击力
    '猛火油', '橘火石',   # 全队伤害加成
})


# 102 张现行催化剂的 (damage_kind, scale, flags) 精准画像（来自 SilverWiki 正文）。
# damage_kind: 'normal'(普攻) | 'skill'(技能) | 'burst'(绝技) | None(增益/保命)
# scale: 'atk'(攻击) | 'hp'(生命) | 'def'(防御) | None
# flags: 'prob'(概率触发) | 'shield'(护盾) | 'dot'(持续) | 'side'(奇袭技/协战) | 'freq'(高/低频)
_CATALYST_PAIRS_META: tuple[tuple[str, str, str | None, str | None, tuple[str, ...]], ...] = (
    ('发烟硫', '熔融硫', 'normal', 'atk', ('prob', 'freq')),
    ('斜长晶', '簇生晶', 'skill', 'hp', ('prob', 'freq')),
    ('绿磷叶', '柱星叶', 'burst', 'def', ('prob', 'freq')),
    ('绿铜矿', '翠绿铜', 'normal', 'atk', ('prob', 'freq')),
    ('云母铀', '粒子碳', 'normal', 'atk', ('prob', 'freq')),
    ('生水银', '熟水银', 'skill', 'hp', ('prob', 'freq')),
    ('辰砂泥', '血辰石', 'burst', 'def', ('prob', 'freq')),
    ('猫眼晶', '星光晶', 'normal', 'atk', ('prob', 'freq')),
    ('沸腾矾', '炽热矾', 'normal', 'atk', ('freq',)),
    ('寒水方', '棱冰方', 'skill', 'hp', ('freq',)),
    ('绀石英', '星石英', 'burst', 'def', ('freq',)),
    ('斑铜矿', '雷击铜', 'normal', 'atk', ('freq',)),
    ('振钴华', '交响钴', 'skill', 'hp', ('freq',)),
    ('无垢金', '百炼金', 'burst', 'def', ('freq',)),
    ('变色钴', '律钴华', 'normal', 'atk', ('freq',)),
    ('火彩晶', '榴尖晶', 'normal', 'atk', ('freq',)),
    ('烟黄晶', '金晶硫', 'normal', 'atk', ('freq',)),
    ('橘硫磺', '绯硫磺', 'skill', 'atk', ()),
    ('浸水蓝', '冰海纹', 'skill', 'hp', ()),
    ('锂辉石', '柱锂辉', 'skill', 'def', ()),
    ('焦化铜', '雷击灰', 'skill', 'atk', ()),
    ('射气泉', '沉枢铁', 'skill', 'hp', ()),
    ('透石英', '绿玉髓', 'skill', 'def', ()),
    ('千层山', '四季石', 'normal', 'atk', ()),
    ('淡红银', '深红银', 'normal', 'atk', ('dot',)),
    ('钴华晶', '钴华簇', 'normal', 'atk', ('dot',)),
    ('透绿柱', '金绿柱', 'skill', 'hp', ('dot',)),
    ('黑煤晶', '黝黑铜', 'burst', 'def', ('dot',)),
    ('萃取钴', '极钴华', 'normal', 'atk', ('dot',)),
    ('暗淡蓝', '昏星粉', 'normal', 'atk', ('dot',)),
    ('溶蚀盐', '消溶盐', 'skill', 'hp', ('dot',)),
    ('斑驳金', '钝光金', 'burst', 'def', ('dot',)),
    ('幽影晶', '彩蝶晶', 'normal', 'atk', ('dot',)),
    ('紫金砂', '流银方', 'burst', 'atk', ('side', 'freq')),
    ('白柱盐', '金辉盐', 'burst', 'atk', ('side', 'freq')),
    ('白云母', '白莫桑', 'burst', 'atk', ('side', 'freq')),
    ('水坦桑', '泪坦桑', 'burst', 'atk', ('side',)),
    ('水绿矾', '玫瑰矾', 'burst', 'atk', ('side',)),
    ('熔炼晶', '爆花晶', 'burst', 'atk', ('side',)),
    ('红玛瑙', '南红石', 'burst', 'atk', ('dot', 'side')),
    ('雾凇晶', '南极水', 'burst', 'atk', ('dot', 'side')),
    ('闪雷晶', '异火晶', 'burst', 'atk', ('dot', 'side')),
    ('硫黄华', '爆裂硝', None, 'atk', ('side',)),
    ('红石髓', '红碧玺', None, 'hp', ('side',)),
    ('白灵砂', '金刚砂', None, 'def', ('side',)),
    ('猛火油', '橘火石', None, None, ('side',)),
    ('蛇石灰', '蛇杖石', None, 'hp', ('shield', 'side')),
    ('日出红', '暖阳石', None, 'hp', ('side',)),
    ('月石英', '冷月石', None, 'hp', ('side',)),
    ('水蓝贝', '车渠贝', None, None, ('side',)),
    ('火欧珀', '焰中影', None, 'hp', ()),
)
CATALYST_PROFILE: dict[str, tuple[str | None, str | None, tuple[str, ...]]] = {}
for _t1, _t2, _dk, _sc, _fl in _CATALYST_PAIRS_META:
    CATALYST_PROFILE[_t1] = (_dk, _sc, _fl)
    CATALYST_PROFILE[_t2] = (_dk, _sc, _fl)

_HEAL_CATALYSTS = frozenset(('日出红', '暖阳石', '月石英', '冷月石'))
DAMAGE_KIND_ZH = {'normal': '普攻', 'skill': '技能', 'burst': '绝技'}

# 礼宾卡对应的伤害类型（用于与已持有催化剂或伤害类型偏向强绑定）
PRIVILEGE_DAMAGE_KIND: dict[str, str] = {
    '锋利的兵刃': 'normal', '手抄本·击打': 'normal', '高塔的泣声': 'normal',
    '淬火的箭矢': 'skill', '巷尾悬案': 'skill', '手抄本·秘术': 'skill',
    '满载而归': 'skill', '快马加鞭': 'skill',
    '荣誉的决斗': 'burst', '演出安可': 'burst', '手抄本·终结': 'burst',
    '追猎的狂喜': 'burst', '开幕准备': 'burst', '短暂的终结': 'burst',
    '开始与终结': 'burst', '背负枷锁之人': 'burst',
}

# 催化剂 -> 礼宾卡/纪念品最高优先级绑定规则：(礼宾卡/纪念品名 -> 加分)
_CORE_KIND_PRIV = {
    'normal': (('手抄本·击打', 110.0), ('高塔的泣声', 105.0), ('锋利的兵刃', 88.0)),
    'skill': (('手抄本·秘术', 110.0), ('满载而归', 100.0), ('淬火的箭矢', 88.0), ('巷尾悬案', 80.0), ('快马加鞭', 78.0)),
    'burst': (('手抄本·终结', 110.0), ('演出安可', 100.0), ('荣誉的决斗', 88.0), ('追猎的狂喜', 85.0),
              ('开幕准备', 82.0), ('短暂的终结', 78.0), ('开始与终结', 78.0)),
}
_SCALE_PRIV = {
    'atk': (('炼金药·攻击', 95.0), ('授勋仪式', 55.0), ('行进的号角', 55.0), ('无血的加护', 55.0)),
    'hp': (('炼金药·生命', 95.0), ('密信的指引', 55.0), ('生长祝福', 55.0)),
    'def': (('炼金药·防御', 95.0), ('虔诚的祈祷', 55.0), ('盾与意志', 55.0)),
}
_FLAG_PRIV = {
    'prob': (('延音踏板', 90.0), ('灵性增幅', 85.0)),
    'dot': (('指数爆炸', 90.0), ('晚宴的毒汤', 85.0), ('红色假面', 80.0), ('血酒之吻', 75.0), ('盛血酒杯', 75.0)),
    'side': (('双重奇袭', 105.0), ('奇袭的回声', 82.0), ('舞曲的回声', 80.0), ('银色舞鞋', 78.0)),
    'shield': (('加护之盾', 82.0), ('盾与意志', 80.0), ('鸢盾与骑枪', 75.0)),
}
_FLAG_CURIO = {
    'prob': (('强运纸牌', 105.0),),
    'shield': (('加护勋章', 105.0),),
    'dot': (('噩梦侵蚀', 100.0),),
    'side': (('幸运吊坠', 95.0),),
    'freq': (('训练的基础', 85.0),),
}


def catalyst_damage_kind(name: str | None) -> str | None:
    """返回催化剂造成的伤害类型：'normal' | 'skill' | 'burst' | None。"""
    return CATALYST_PROFILE[name][0] if name in CATALYST_PROFILE else None


def catalyst_scale(name: str | None) -> str | None:
    """返回催化剂吃哪项属性倍率：'atk' | 'hp' | 'def' | None。"""
    return CATALYST_PROFILE[name][1] if name in CATALYST_PROFILE else None


def catalyst_binding(kind: str, name: str | None, owned_names) -> tuple[float, str]:
    """根据本局已持有的催化剂，给非常契合的礼宾卡/纪念品返回最高优先级绑定加分与说明。"""
    if not name or kind not in ('礼宾卡', '纪念品'):
        return 0.0, ''
    owned_cats = [n for n in owned_names if n in CATALYST_PROFILE]
    if not owned_cats:
        return 0.0, ''

    best_pts = 0.0
    best_note = ''

    def consider(pts: float, note: str) -> None:
        nonlocal best_pts, best_note
        if pts > best_pts:
            best_pts, best_note = pts, note

    for cat_name in owned_cats:
        dk, sc, fl = CATALYST_PROFILE[cat_name]
        info = CATALYSTS_BY_NAME.get(cat_name)
        if kind == '礼宾卡':
            if dk:
                for p_name, pts in _CORE_KIND_PRIV.get(dk, ()):
                    if name == p_name:
                        consider(pts, f'绑定:{cat_name}({DAMAGE_KIND_ZH[dk]})')
            if sc:
                for p_name, pts in _SCALE_PRIV.get(sc, ()):
                    if name == p_name:
                        sc_zh = {'atk': '攻击', 'hp': '生命', 'def': '防御'}[sc]
                        consider(pts, f'绑定:{cat_name}({sc_zh})')
            for flag in fl:
                for p_name, pts in _FLAG_PRIV.get(flag, ()):
                    if name == p_name:
                        fl_zh = {'prob': '概率', 'dot': '持续', 'side': '奇袭', 'shield': '护盾'}[flag]
                        consider(pts, f'绑定:{cat_name}({fl_zh})')
            if cat_name in _HEAL_CATALYSTS and name in ('等价交易', '过度保护', '安神的草药'):
                consider(85.0 if name == '等价交易' else 55.0, f'绑定:{cat_name}(治疗)')
            if info and '异常' in info.tags and name in ('手抄本·异常', '升华的共鸣', '万物喝彩'):
                consider(80.0, f'绑定:{cat_name}(异常)')
            if info and info.trigger == 'crit' and name in ('冰镇潘趣', '点燃苦艾', '地窖陈酿'):
                consider(90.0, f'绑定:{cat_name}(暴击)')
        else:  # 纪念品
            for flag in fl:
                for c_name, pts in _FLAG_CURIO.get(flag, ()):
                    if name == c_name:
                        fl_zh = {'prob': '概率', 'shield': '护盾', 'dot': '持续', 'side': '奇袭', 'freq': '增势'}[flag]
                        consider(pts, f'绑定:{cat_name}({fl_zh})')
            if info and info.trigger == 'crit' and name == '双重灼烧':
                consider(110.0, f'绑定:{cat_name}(暴击)')
            if info and '异常' in info.tags and name == '异常药剂测试':
                consider(80.0, f'绑定:{cat_name}(异常)')
            if dk == 'normal' and name == '饮鸩之鞭':
                consider(95.0, f'绑定:{cat_name}(普攻)')
    return best_pts, best_note


def catalyst_t2_form(name: str | None) -> str | None:
    """把 T1 或 T2 催化剂名统一映射到对应的 T2 重塑形态名。"""
    if not name:
        return None
    if name in T1_TO_T2:
        return T1_TO_T2[name]
    return name if name in T2_TO_T1 else None


def melt_partners(name: str | None) -> tuple[tuple[str, str], ...]:
    """返回该催化剂在熔铸配方里可配对的 (搭档 T2 名, 产物名) 列表。"""
    t2 = catalyst_t2_form(name)
    return _MELT_PARTNERS.get(t2, ()) if t2 else ()


def synergy_partners(name: str | None) -> tuple[tuple[str, str], ...]:
    """返回与该牌存在点名跨卡联动的 (搭档牌名, 效果说明) 列表。"""
    return _SYNERGY_MAP.get(name, ()) if name else ()


def item_category(kind: str, name: str | None) -> str:
    """返回三选一牌的功能大类，用于伤害 / 平衡 / 保守三档打分。"""
    if not name:
        return 'utility'
    if kind == '纪念品':
        return CURIO_CATEGORIES.get(name, 'utility')
    if kind == '礼宾卡':
        if name in _PRIVILEGE_SURVIVAL:
            return 'survival'
        if name in _PRIVILEGE_ASSIST_DAMAGE:
            return 'assist_damage'
        return 'damage'
    if kind == '催化剂':
        if name in _CATALYST_SURVIVAL or name in _CATALYST_DEFENSE:
            return 'survival'
        if name in _CATALYST_ATTACK_BUFF:
            return 'buff'
        return 'damage'
    return 'utility'

# 本地资料基于同编号核对的旧显示名。保留旧偏好和不同版本 OCR。
_PRIVILEGE_ALIASES = {
    '烧录唱片': '刻录唱片',
    '齿轮啮合': '齿轮咬合',
    '默默成长': '隐秘的成长',
    '多工作业': '多线程工作',
    '转动扳手': '拧动扳手',
}
# 后五个是文字识别常认成的形近字、繁体字：雾淞晶、甲冑洞穿、荣誉的決斗、奧古利亚纪念币、黃金壶。牌名里没有它们。
_TITLE_DOTS = str.maketrans('淞冑決奧黃', '凇胄决奥黄', '·・•‧')


def _title_key(raw: str | None) -> str:
    if not isinstance(raw, str):
        return ''
    return ''.join(normalize('NFKC', raw).split()).strip('【】「」[]()').translate(_TITLE_DOTS)


def _title_index(table, aliases=None):
    index = {}
    extra = ((alias, table[name]) for alias, name in (aliases or {}).items())
    for title, item in (*table.items(), *extra):
        key = _title_key(title)
        # 规范化后若对应不同条目，不能拿先后顺序猜测。
        index[key] = item if key not in index or index[key] == item else None
    return index


_EXACT_TITLES = {
    '催化剂': _title_index(CATALYSTS_BY_NAME),
    '礼宾卡': _title_index(PRIVILEGE_BY_NAME, _PRIVILEGE_ALIASES),
    '纪念品': _title_index(CURIOS_BY_NAME),
}


def exact_item(kind: str, name: str | None) -> CatalystInfo | PrivilegeCardInfo | CurioInfo | None:
    """自动选卡只用规范化后的精确名字，不用相似字符串猜牌。"""
    return _EXACT_TITLES.get(kind, {}).get(_title_key(name))


def _clean_name(raw: str | None) -> str:
    if not raw or not isinstance(raw, str):
        return ""
    return _CLEAN_RE.sub("", raw)


def _lookup(raw: str | None, table: dict, *, cutoff: float = 0.66):
    key = _clean_name(raw)
    if not key:
        return None
    if key in table:
        return table[key]
    # OCR 偶发前后夹带多余字时，优先匹配最长包含词条
    contained = [name for name in table if len(name) >= 2 and name in key]
    if contained:
        return table[max(contained, key=len)]
    # OCR 单字错别字模糊容错
    matches = difflib.get_close_matches(key, table.keys(), n=1, cutoff=cutoff)
    return table[matches[0]] if matches else None


def resolve_catalyst(name: str | None) -> CatalystInfo | None:
    return exact_item('催化剂', name) or _lookup(name, CATALYSTS_BY_NAME)


def resolve_privilege_card(name: str | None) -> PrivilegeCardInfo | None:
    return exact_item('礼宾卡', name) or _lookup(name, PRIVILEGE_BY_NAME)


def resolve_curio(name: str | None) -> CurioInfo | None:
    return exact_item('纪念品', name) or _lookup(name, CURIOS_BY_NAME)
