from collections import Counter
from itertools import combinations

RANKS = '23456789tjqka'
# 发齐时支持的张数。牌堆空了以后用实际张数定位，不能用短手牌反推上限。
HAND_COUNTS = (8, 9, 10, 11)
LIVE_HAND_COUNTS = tuple(range(1, 8)) + HAND_COUNTS
HAND_TEXTS = {f'{n}/{n}': n for n in HAND_COUNTS}   # 手牌已发齐的数量读数，须整串相同
SHORT_HANDS = {f'{n}/{limit}': (n, limit) for limit in (8, 9, 10) for n in range(1, limit)}
MASKED = '??'  # 仅由画面层确认的灰纹遮蔽牌；普通识别失败不能使用。
# 国服《红藤》录像 270 秒，1 级「传闻 × 可信度」，不含知情者等加成。
VALUES = {
    '族中秘闻': (100, 10), '四家族': (80, 8), '三二互证': (60, 6),
    '同族': (50, 6), '连环': (40, 4), '三方': (40, 3),
    '双发': (40, 2), '成对': (30, 2), '散证': (10, 1),
}

def _five_alike(cards):
    """五张同点数只有出现重复牌时才可能凑出，计分没有证据，不作为候选。"""
    return len(cards) == 5 and len({c[0] for c in cards}) == 1


def score(cards, levels=None):
    """返回牌型、估分和参与计分的牌索引。A 可接在 2 前或 K 后，仍计 11 分。同牌面的牌按张计，索引各自独立。"""
    if (not 1 <= len(cards) <= 5
            or any(len(c) != 2 or c[0] not in RANKS or c[1] not in 'RYGB' for c in cards)):
        raise ValueError('牌组不合法')
    if _five_alike(cards):
        raise ValueError('五张相同点数未验证')
    ranks = [RANKS.index(c[0])+2 for c in cards]
    freq = Counter(ranks)
    flush = len(cards) == 5 and len({c[1] for c in cards}) == 1
    straight = len(freq) == 5 and (max(freq)-min(freq) == 4 or set(freq) == {2, 3, 4, 5, 14})
    if straight and flush:
        kind = '族中秘闻'
    elif 4 in freq.values():
        kind = '四家族'
    elif sorted(freq.values()) == [2, 3]:
        kind = '三二互证'
    elif flush:
        kind = '同族'
    elif straight:
        kind = '连环'
    elif 3 in freq.values():
        kind = '三方'
    elif list(freq.values()).count(2) == 2:
        kind = '双发'
    elif 2 in freq.values():
        kind = '成对'
    else:
        kind = '散证'
    if kind == '散证':
        indices = (ranks.index(max(ranks)),)
    elif kind in ('三方', '四家族', '双发', '成对'):
        indices = tuple(i for i, n in enumerate(ranks) if freq[n] > 1)
    else:
        indices = tuple(range(len(cards)))
    # 仅覆盖调用方已核实的本局升级，不修改下一局共用的基础表。
    base, multiplier = levels.get(kind, VALUES[kind]) if levels else VALUES[kind]
    # 录像 56.8、88、164、250 秒的 210、356、240、21 与此估算一致。
    return kind, (base + sum(11 if ranks[i] == 14 else min(ranks[i], 10)
                             for i in indices))*multiplier, indices


def thrown_gone(before, chosen, after):
    """提交后画面上的手牌里，所选的牌是否都已离手（#196）。按张数比较：同牌面没有选的那几张应当还在。

    所选牌面多一张都不算。单看手牌分不清是旧牌还是刚补的同牌，由牌桌另核对牌堆和留牌。"""
    kept = Counter(card for i, card in enumerate(before) if i not in chosen)
    now = Counter(after)
    return all(now[before[i]] == kept[before[i]] for i in chosen)


def _draw_keep(cards, ranks, counted, *, seen=None, remaining=None):
    """弃牌时优先留四张同族、三张同点，再考虑三张同族、双发、近顺。"""
    suits = [tuple(i for i, card in enumerate(cards) if card[1] == suit) for suit in 'RYGB']
    def left(group):
        if remaining is not None and group:
            return remaining[cards[group[0]][1]]
        # 按牌面算剩余：手里有两张相同的牌时只占一种。
        return 13 - len({cards[i] for i in group}) - (seen.get(cards[group[0]][1], 0) if group and seen else 0)
    suit = max(suits, key=lambda group: (len(group), left(group), sum(ranks[i] for i in group)))
    if len(suit) >= 4 and left(suit) > 0:
        return sorted(suit, key=ranks.__getitem__, reverse=True)[:4]
    freq = Counter(ranks)
    triple = max((n for n in freq if freq[n] >= 3), default=None)
    if triple is not None:
        return [i for i, n in enumerate(ranks) if n == triple][:3]
    pairs = sorted((n for n in freq if freq[n] == 2), reverse=True)
    # 三张同色还差两张。已见同色多、同时又有两对时转向三二互证。
    if len(suit) == 3 and left(suit) >= 2 and (len(pairs) < 2 or left(suit) > 5):
        return suit
    if len(pairs) >= 2:
        return [i for i, n in enumerate(ranks) if n in pairs[:2]]
    low = [n for n in (2, 3, 4, 5, 14) if n in freq]
    if len(low) != 4 and (seen is not None or remaining is not None) and len(suit) == 2 and left(suit) > 7:
        return suit
    # 2、3、4、5 可以补 A 或 6，优先于只差一张且只有一种补法的牌。
    runs = [(False, low)] if len(low) == 4 else []
    for high in range(14, 5, -1):
        nums = [n for n in range(high-4, high+1) if n in freq]
        if len(nums) == 4:
            both_ends = nums[-1]-nums[0] == 3 and nums[-1] < 14
            runs.append((both_ends, nums))
    if runs:
        return [ranks.index(n) for n in max(runs)[1]]
    return counted


def _remainder(cards, ranks, play):
    # 同分组合才比较余牌。优先留下三方、同族或对子。
    rest = [i for i in range(len(cards)) if i not in play]
    distinct = len({ranks[i] for i in rest})
    return (distinct == 1, len({cards[i][1] for i in rest}) == 1, distinct == 2,
            sum(ranks[i] for i in rest))


def choose(cards, discards, plays, needed=None, levels=None, *, remaining=None):
    """支持的手牌数内，原牌位中只使用可见牌，不选择或猜测灰纹遮蔽牌。"""
    if len(cards) not in HAND_COUNTS or not 1 <= plays <= 4 or not 0 <= discards <= 4:
        raise ValueError('手牌或剩余次数异常')
    visible = tuple(i for i, card in enumerate(cards) if card != MASKED)
    known = tuple(cards[i] for i in visible)
    # 牌面可以重复（#196）：每个索引是一张实体牌。同一张牌被读两次由画面层按牌位拦截。
    if (len(known) < 5 or any(not isinstance(c, str) or len(c) != 2
                            or c[0] not in RANKS or c[1] not in 'RYGB' for c in known)):
        raise ValueError('可见手牌不足或未识别')
    action, selected, kind, value = _choose_visible(known, discards, plays, needed, levels, remaining)
    return action, tuple(visible[i] for i in selected), kind, value


def _choose_visible(cards, discards, plays, needed, levels, remaining):
    options = []
    for ix in combinations(range(len(cards)), 5):
        if _five_alike([cards[i] for i in ix]):
            ix = ix[:4]     # 改按其中四张比较
        kind, value, counted = score([cards[i] for i in ix], levels)
        options.append((value, kind, tuple(ix[i] for i in counted), ix))
    value, kind, keep, _ = max(options, key=lambda a: a[0])
    # 平分未证实能过关。已能超过目标时只打计分牌。
    if needed is not None and value > needed:
        return 'play', keep, kind, value
    ranks = [RANKS.index(c[0])+2 for c in cards]
    # 剩余每手需超过的均分。多手时至少沿用原 180 门槛，达到最低连环 240
    # 即可先兑现，避免为追高分把有限弃牌全部耗尽。末手不够则继续找牌。
    threshold = max(180, min(240, (needed or 0)//plays + 1))
    if not discards or (value >= threshold and (plays > 1 or needed is None)):
        if plays > 1 and needed is not None and len(keep) < 5:
            # 帮助页允许随打不计分牌。只选重新计分后仍是同一牌型、同分的组合。
            choices = (ix for v, k, _, ix in options if v == value and k == kind)
            keep = max(choices, key=lambda ix: _remainder(cards, ranks, ix))
        return 'play', keep, kind, value
    keep = _draw_keep(cards, ranks, keep, remaining=remaining)
    toss = sorted((i for i in range(len(cards)) if i not in keep), key=ranks.__getitem__)[:5]
    if not toss:
        # 恰好五张可见牌且策略全保留时，正常出牌，不返回空弃牌动作。
        _, _, counted, _ = max(options, key=lambda a: a[0])
        return 'play', counted, kind, value
    return 'discard', tuple(sorted(toss)), kind, value
