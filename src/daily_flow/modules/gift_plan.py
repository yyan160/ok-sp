"""每日送礼的规则：设置是否有效、名字怎么认、缺的礼物买哪几件。只做计算，不读画面、不发输入。"""
from collections import Counter
from dataclasses import dataclass
from itertools import product
import re

ENABLED, PEOPLE, EACH = '每日送礼', '每天送几个人', '每人送几件'
ONLY, SKIP, ANY = '只送给这些人', '不送这些人', '不喜欢的也送'
BUY, ORDER, RESERVE, LIMIT = '礼物不够就去买', '先买哪种', '古董币至少留多少', '最多花多少古董币'
BEST, CHEAP = '好感加得多的', '便宜的'
DAILY_LIMIT = 3   # 每人每天最多收几件（游戏规则）
MAX_PEOPLE = 4    # 每天总共能送 12 件
MAX_COINS = 9_999_999
# 设置里可选的名字。没列出的新角色照样能按角色列表的顺序送，只是不能在设置里点选。
NAMES = ('汀思黎', '阿芙', '库拉蒂', '梭闪', '古科', '边沁', '劳伦', '厄什栗', '馨西亚二世', '考狄莱', '摩戈', '法索',
         '尔阁', '咯噔队长', '蓝舌', '格林', '雷可司', '菲斯', '红蔷薇')

DEFAULTS = {ENABLED: False, PEOPLE: 1, EACH: DAILY_LIMIT, BUY: True, ORDER: BEST, RESERVE: 0, LIMIT: 0,
            ONLY: [], SKIP: [], ANY: False}
_COINS = {'min': 0, 'max': MAX_COINS, 'step': 1000}
CONFIG_TYPE = {ENABLED: {'sub_configs': {True: [PEOPLE, EACH, BUY, ONLY, SKIP, ANY]}},
               BUY: {'sub_configs': {True: [ORDER, RESERVE, LIMIT]}},
               PEOPLE: {'min': 1, 'max': MAX_PEOPLE}, EACH: {'min': 1, 'max': DAILY_LIMIT},
               ORDER: {'type': 'drop_down', 'options': [BEST, CHEAP]}, RESERVE: _COINS, LIMIT: _COINS,
               ONLY: {'options_available': list(NAMES)}, SKIP: {'options_available': list(NAMES)}}
DESCRIPTIONS = {
    ENABLED: '送喜欢的礼物，不够就花古董币买；默认每天最多 30000，可关、可限额。',
    PEOPLE: '按角色列表从前往后；被任务占用或没有喜欢的礼物可送的人跳过。',
    EACH: '每人每天最多收 3 件，手动送过的也算在内。',
    ONLY: '不选就按角色列表；选了只送他们，按排好的先后，不看人数。',
    SKIP: '这些人永远跳过。',
    BUY: '确认他今天还能收才去「内幕交换」买，只花古董币；关闭只送已有的。',
    ORDER: '钱不够凑满件数时，自动换便宜的凑满。',
    RESERVE: '买完至少剩这么多。0 表示不留。',
    LIMIT: '每次运行最多花多少，再运行会重新算。0 表示不限。',
    ANY: '关闭时只送带爱心标记的；打开后喜欢的不够才拿别的凑。'}


@dataclass(frozen=True)
class Settings:
    people: int
    each: int
    only: tuple[str, ...]
    skip: tuple[str, ...]
    any_gift: bool
    buy: bool
    order: str
    reserve: int
    limit: int


def settings(config):
    """读出设置。有一项无效就返回 None，什么都不送。"""
    values = {key: config.get(key, default) for key, default in DEFAULTS.items() if key != ENABLED}
    number = lambda key, low, high: type(values[key]) is int and low <= values[key] <= high
    listed = lambda key: isinstance(values[key], (list, tuple)) and all(isinstance(name, str) for name in values[key])
    if not (number(PEOPLE, 1, MAX_PEOPLE) and number(EACH, 1, DAILY_LIMIT)
            and number(RESERVE, 0, MAX_COINS) and number(LIMIT, 0, MAX_COINS)
            and listed(ONLY) and listed(SKIP) and values[ORDER] in (BEST, CHEAP)
            and type(values[BUY]) is bool and type(values[ANY]) is bool):
        return None
    return Settings(values[PEOPLE], values[EACH], tuple(values[ONLY]), tuple(values[SKIP]), values[ANY],
                    values[BUY], values[ORDER], values[RESERVE], values[LIMIT])


@dataclass(frozen=True)
class Good:
    """内幕交换里的一种礼物。"""
    name: str
    price: int


def plain(text):
    """只留汉字、字母和数字。书名号、括号和混进来的图标在不同画面里读出来不一样。"""
    return re.sub(r'[^\u4e00-\u9fffA-Za-z0-9]', '', text)


def alike(a, b):
    """两处读到的是不是同一个名字。长名字允许认错一个字；不同的礼物、不同的人最多只有两个字相同。"""
    return sum((Counter(a) & Counter(b)).values()) >= .7*max(len(a), len(b), 1)


def who(text):
    """画面上的人名。旁边的图标偶尔会混进来，已知的名字按名单认；没见过的新角色用原文。"""
    text = plain(text)
    known = [name for name in NAMES if name in text] or [name for name in NAMES if alike(name, text)]
    return known[0] if len(known) == 1 else text or None


def budget(coins, reserve, limit, spent=0):
    """还能花多少古董币。limit 为 0 表示不限。"""
    left = coins - reserve
    return max(0, left if limit == 0 else min(left, limit - spent))


def purchase(liked, goods, need, money, order=BEST):
    """要买的 [(礼物, 件数)]。先保证件数尽量够，再按 order 决定买贵的还是便宜的。

    贵的礼物加的好感多，但一件的钱能买好几件便宜的；钱不够时凑满件数加得更多。"""
    options = [good for good in goods if good.price > 0 and any(alike(good.name, name) for name in liked)]
    best, chosen = (0, 0), ()
    for counts in product(range(need + 1), repeat=len(options)):
        total, cost = sum(counts), sum(n*good.price for n, good in zip(counts, options))
        score = (total, cost if order == BEST else -cost)
        if 0 < total <= need and cost <= money and score > best:
            best, chosen = score, counts
    return [(good, n) for good, n in zip(options, chosen) if n]
