# silverpalace-auto/rollout.py @ cb9afc49b2a3a82a46810cbf821d21b014a68244，本地补充低位 A（参照 7cd3ef67f7c02a5281394c2884bd3b68eac5b937）
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Shared deterministic multi-play search, independent of simulator and GUI."""
from collections import Counter, defaultdict
from functools import lru_cache
from itertools import combinations
import random

from . import advise
from . import strategy
from .strategy import order, unseen


def groups(hand, alliance):
    suits = defaultdict(list)
    ranks = defaultdict(list)
    for c in hand:
        ranks[c[0]].append(c)
        key = ('M' if c[1] in 'MR' else 'S') if alliance else c[1]
        suits[key].append(c)
    return ranks, suits


def proposals(hand, owned):
    # Cheap follow-up policy. Score representative hands with the real evaluator.
    ranks, suits = groups(hand, '同盟' in owned)
    yield hand[:1]
    yield hand[:4] if advise.five_alike(hand[:5]) else hand[:5]
    pairs = []
    for group in ranks.values():
        if len(group) >= 2:
            pairs.append(group)
            yield tuple(group[:2])
            if len(group) > 2:
                yield tuple(group[:4])   # 重复牌可使同点数超过四张
    for a,b in combinations(pairs,2):
        yield tuple(a[:2]+b[:2])
        if len(a)>=3:
            yield tuple(a[:3]+b[:2])
        if len(b)>=3:
            yield tuple(a[:2]+b[:3])
    for group in suits.values():
        if len(group)>=5 and not advise.five_alike(group[:5]):
            yield tuple(group[:5])
    high = [v[0] for v in ranks.values()]
    for start in range(len(high)-4):
        run = high[start:start+5]
        if advise.RANKS.index(run[0][0])-advise.RANKS.index(run[-1][0]) <= (8 if '跳跃' in owned else 4):
            yield tuple(run)
    # 手牌按点数从大到小排，低位顺子要把最前的 A 和末尾四种点数合起来。
    if 'A' in ranks and len(high) >= 5:
        low = [-1] + [advise.RANKS.index(c[0]) for c in reversed(high[-4:])]
        step = 2 if '跳跃' in owned else 1
        if all(b-a <= step for a,b in zip(low, low[1:])):
            yield (high[0], *high[-4:])


def gain(result):
    return int(result['牌型'] in strategy.PAIR), int(len(result['计分牌'])==5)


def candidates(cards, st, base, choices):
    actions = [base]
    keys = {(base[0], tuple(sorted(base[1])))}

    def add(kind, indices, result):
        key = kind, tuple(sorted(indices))
        if indices and key not in keys:
            keys.add(key)
            actions.append((kind, list(indices), result))

    best = choices[0]
    if st['plays'] > 1:
        add('play', best['位置'], best)
        alt = next((x for x in choices if x['计分牌'] != best['计分牌']
                    and x['分数'] >= .75*best['分数']), None)
        if alt:
            add('play', alt['位置'], alt)
    if st['disc']:
        def keep(group):
            left = Counter(group)
            drop = []
            for i,c in reversed(list(enumerate(cards,1))):
                if left[c] > 0:
                    left[c] -= 1      # 逐张保留：同牌面的另一张仍可弃
                else:
                    drop.append(i)
            add('discard', drop[:5], best)
        keep(best['计分牌'])
        ranks, suits = groups(cards, '同盟' in strategy.names(st))
        keep([c for v in ranks.values() if len(v)>=2 for c in v])
        for suit in suits.values():
            if len(suit)>=3:
                keep(suit)
        keep([])
    return actions


def kicker_moves(cards, st, choices, base):
    """Score the proposed discard as a play and consider tied kicker sets."""
    # With two redraws left, spending a play for turnover is rarely urgent.
    if st['plays'] < 2 or st['disc'] > 1 or '辐射' in strategy.names(st):
        return []
    best = choices[0]
    if best['牌型'] not in strategy.PAIR or len(best['计分牌']) >= 5:
        return []
    result = []
    if base[0] == 'discard':
        drop = sorted(base[1])
        same = next((c for c in choices if c['位置'] == drop), None)
        if same and same['分数'] == best['分数'] and same['牌型'] == best['牌型']:
            result.append(same)

    # Compare equal scores separately by draw count. Keep duplicate ranks,
    # four-card runs and long suits rather than always shedding low cards.
    def potential(move):
        left = [c for i,c in enumerate(cards,1) if i not in move['位置']]
        ranks, suits = groups(left, '同盟' in owned)
        runs = ('A2345', *(advise.RANKS[i:i+5] for i in range(9)))
        run = max(sum(r in ranks for r in window) for window in runs)
        suit = max(map(len,suits.values()),default=0)
        pairs = sum(len(group)-1 for group in ranks.values())
        return (int(run>=4)+int(suit>=4), pairs, max(run,suit), sum(map(advise.val,left)))

    owned = strategy.names(st)
    by_size = defaultdict(list)
    for c in choices:
        if c['分数'] < best['分数']:
            break
        if c['牌型'] == best['牌型'] and len(c['位置']) > len(c['计分牌']):
            by_size[len(c['位置'])].append(c)
    for group in by_size.values():
        result.append(max(group,key=potential))
    return result


def _scorer(st):
    @lru_cache(None)
    def state(last, pairs, fives):
        ks = [dict(k) for k in st['knowers']]
        for k in ks:
            if k['name'] in ('双射之冠','饱和集'):
                k['red'] = k.get('red',0)+(8*pairs if k['name']=='双射之冠' else 4*fives)
        return dict(st, knowers=ks, last_play=last)

    @lru_cache(16384)
    def score(combo, last, disc, pairs, fives):
        b = advise.evaluate(combo, state(last,pairs,fives), discards=disc)
        return b['分数'], tuple(b['计分牌']), gain(b)

    return score


def last_stand(cards, st, need):
    """最后一战：先比较用余牌拿分、补牌后能留给末手的分数。"""
    owned = strategy.names(st)
    if st['plays'] == 1 or '最后一战' not in owned or '辐射' in owned:
        return None
    choices = advise.solve(cards, st, discards=st['disc'])
    best = choices[0]
    if best['分数'] >= need:
        return strategy.plan(cards, st, need, choices=choices)
    if st['plays'] == 2:
        finish = strategy.two_play_finish(choices, st, need, best)
        if finish:
            return 'play', finish['位置'], finish
    pool = unseen(cards, st)
    if strategy.available(pool, st) < 5:
        return None

    # 比较直接打、保留计分牌、留同族和留对子或三张同点。每种留法都用真实牌位。
    ranks, suits = groups(cards, '同盟' in owned)
    holds = [set(), set(advise.scoring_slots(best))]
    holds.append({i for i,c in enumerate(cards,1) if len(ranks[c[0]]) >= 2})
    for group in [*suits.values(), *ranks.values()]:
        if len(group) >= 3:
            holds.append({i for i,c in enumerate(cards,1) if c in group})
    moves = {}
    for hold in holds:
        free = (c for c in choices if hold.isdisjoint(c['位置']))
        move = max(free, key=lambda c: (c['分数'], len(c['位置'])), default=None)
        if move:
            moves[tuple(move['位置'])] = move

    # 各方案共用同一批补牌，只算本手和留到最后的一手，中间还有出牌机会时逐手重算。
    score = _scorer(st)
    rng = random.Random(''.join(cards))
    draws = [rng.sample(pool, 5) for _ in range(32)]

    def value(move):
        rest = advise.without(cards, move['出牌'])
        boost = gain(move)
        totals = []
        for draw in draws:
            hand = tuple(sorted(rest + draw[:len(move['位置'])], key=order))
            last = max(score(c, True, st['disc'], *boost)[0] for c in proposals(hand, owned))
            totals.append(move['分数'] + last)
        return sum(t >= need for t in totals), sum(min(need, t) for t in totals)

    chosen = max(moves.values(), key=value)
    return 'play', chosen['位置'], chosen


def evaluator(cards, st, need):
    """Return a pure round evaluator shared by search and offline comparisons."""
    owned = strategy.names(st)
    score = _scorer(st)

    def rollout(action, deck):
        kind, idx, b = action
        hand = tuple(cards)
        picked = tuple(cards[i-1] for i in idx)
        plays, disc, left = st['plays'], st['disc'], need
        pairs = fives = offset = 0
        points, boost = b['分数'], gain(b)
        while True:
            if kind == 'play':
                left -= points
                plays -= 1
                pairs += boost[0]
                fives += boost[1]
                if left <= 0 or not plays:
                    return need - left
            else:
                disc -= 1
            end = offset+len(picked)
            hand = tuple(sorted(advise.without(hand, picked)+deck[offset:end], key=order))
            offset = end
            if not hand:
                return need - left
            (points, used, boost), combo = max(
                ((score(x, plays == 1, disc, pairs, fives), x) for x in proposals(hand, owned)),
                key=lambda item: item[0][0])
            if points >= left:
                return need - left + points
            if disc and offset < len(deck) and (plays==1 or points*plays < left*.85):
                kind = 'discard'
                _, suits = groups(hand,'同盟' in owned)
                suit = max(suits.values(),key=len)
                keep = suit if len(suit)==4 and len(used)<4 else used
                picked = tuple(reversed(advise.without(hand, keep)))[:5]
            else:
                kind, picked = 'play', combo  # non-scoring cards leave too

    return rollout


def search(cards, st, need, base, actions, stats):
    pool = unseen(cards, st)
    rng = random.Random('|'.join(cards)+f"/{need}/{st['disc']}/{st['plays']}")
    if strategy.available(pool, st) < 5*(st['plays']+st['disc']-1):
        return base
    rollout = evaluator(cards, st, need)
    wins = [0]*len(actions)
    n = 0
    for limit in (64,128,256):
        while n < limit:
            deck = rng.sample(pool, len(pool))
            for i,a in enumerate(actions):
                wins[i] += int(rollout(a,deck) >= need)
            n += 1
        top = max(range(len(actions)), key=wins.__getitem__)
        gap = wins[top]-wins[0]
        if not gap or gap >= .20*n or gap < .04*n:
            break
    stats['searches'] += 1
    stats['samples'] += n
    if gap >= .10*n:
        stats['switches'] += 1
        return actions[top]
    return base


def preserves_flush_draw(cards, st, base):
    # The fallback policy values pairs highly and can spend the last
    # discard breaking a four-card flush draw the original policy kept.
    if st['disc'] != 1 or base[0] != 'discard':
        return False
    kept = [c for i,c in enumerate(cards,1) if i not in base[1]]
    _, suits = groups(kept,'同盟' in strategy.names(st))
    return any(len(group)>=4 for group in suits.values())


def plan(cards, st, need, stats, *, kickers=False, base=None, choices=None):
    if base is None:
        base = strategy.plan(cards,st,need,choices=choices)
    kind, _, b = base
    plays, disc = st['plays'], st['disc']
    if (kind=='play' and b['分数']>=need) or (plays==1 and not disc):
        return base
    # Representative follow-ups omit kicker variants. Their scores are
    # unreliable when every card counts. Protect strong penultimate plays.
    if '辐射' in strategy.names(st) or preserves_flush_draw(cards,st,base):
        return base
    if plays==2 and kind=='play' and b['分数']*plays >= need*.85:
        return base
    if plays>3 or (plays>1 and b['分数']*plays >= need*(.95 if plays==3 else 1.2)):
        return base
    if choices is None:
        choices = advise.solve(cards,st,discards=disc)
    if plays==2 and strategy.two_play_finish(choices,st,need,b):
        return base
    actions = candidates(cards,st,base,choices)
    if kickers:
        keys = {(kind,tuple(sorted(idx))) for kind,idx,_ in actions}
        for move in kicker_moves(cards,st,choices,base):
            key = 'play',tuple(move['位置'])
            if key not in keys:
                actions.append(('play',move['位置'],move))
                keys.add(key)
    if len(actions)<2:
        return base
    return search(cards,st,need,base,actions,stats)
