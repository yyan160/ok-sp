# silverpalace-auto/planner.py @ cb9afc49b2a3a82a46810cbf821d21b014a68244
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Balance round survival, unused plays and growth with paired simulated draws."""
from collections import Counter
import random
from functools import lru_cache

from . import advise
from . import strategy
from . import rollout as mc

LAM, MU, TOL = 0.04, 0.02, 0.015
SAVE, GROW, DYNAMIC = True, True, True
CAP_ZERO = True   # coin value 0 at/above the 25 interest cap (ablation: red rose sits above it)


def coin_value(money, left):
    """Win-probability units per extra coin. One coin is worth more just below an interest step and while
    shops remain; above the 25 interest cap a coin is only spending money. `money` None = unknown (live)."""
    if left <= 0:
        return 0.0
    v = LAM * min(1.0, left / 6)
    if not DYNAMIC or money is None:
        return v
    if money < 25:
        bonus = 0.5 if (money + 1) % 5 == 0 else 0.2          # next coin completes an interest step
        return v * (1 + bonus * min(left, 4) / 4)
    if CAP_ZERO:
        return 0.0
    return v * (0.7 if money < 40 else 0.4)


def plan(cards, st, need, stats, tol=TOL):
    plays, disc = st['plays'], st['disc']
    owned = strategy.names(st)
    try:
        r, total = map(int, str(st.get('cur_round')).split('/'))
        left = total - r
    except ValueError:
        left = 0  # 未读到回合时只优化本回合，避免假定后续商店数量。
    # 同一决策共用组合和基础行动，避免将抽牌搜索重复运行两次。
    choices = advise.solve(cards, st, discards=disc)
    base = strategy.plan(cards, st, need, choices=choices)
    reference = lambda: mc.plan(cards, st, need, stats, base=base, choices=choices)
    if left <= 0:
        return reference()                       # final round: no shop left, pure survival
    kind, _, b = base
    if plays == 1 or not disc or (kind == 'play' and b['分数'] >= need):
        return reference()
    if '苦修' in owned or '辐射' in owned:          # 苦修 pays for unused discards; 辐射 is outside the rollout model
        return reference()
    pool = mc.unseen(cards, st)
    if strategy.available(pool, st) < 5 * (plays + disc - 1):
        return reference()
    ref = reference()
    actions = [ref]
    keys = {(ref[0], tuple(sorted(ref[1])))}
    for a in mc.candidates(cards, st, base, choices):
        k = (a[0], tuple(sorted(a[1])))
        if k not in keys:
            keys.add(k); actions.append(a)
    if len(actions) < 2:
        return ref
    lam = coin_value(st.get('money'), left) if SAVE else 0.0
    mu = (MU * min(1.0, left / 6)) if GROW else 0.0
    grow = {'双射之冠', '饱和集'} & owned
    rng = random.Random('|'.join(cards) + f'/{need}/{disc}/{plays}/thrift')

    @lru_cache(None)
    def state(last, pairs, fives):
        ks = [dict(k) for k in st['knowers']]
        for k in ks:
            if k['name'] in ('双射之冠', '饱和集'):
                k['red'] = k.get('red', 0) + (8 * pairs if k['name'] == '双射之冠' else 4 * fives)
        return dict(st, knowers=ks, last_play=last)

    @lru_cache(16384)
    def score(combo, last, d, pairs, fives):
        res = advise.evaluate(combo, state(last, pairs, fives), discards=d)
        return res['分数'], tuple(res['计分牌']), mc.gain(res)

    def rollout(action, deck):
        kind, idx, b0 = action
        hand = tuple(cards); picked = tuple(cards[i - 1] for i in idx)
        p, d, rest = plays, disc, need
        pairs = fives = offset = growth = 0
        points, boost = b0['分数'], mc.gain(b0)
        while True:
            if kind == 'play':
                rest -= points; p -= 1
                pairs += boost[0]; fives += boost[1]
                growth += (boost[0] if '双射之冠' in grow else 0) + (boost[1] if '饱和集' in grow else 0)
                if rest <= 0: return 1, p, growth
                if not p: return 0, 0, 0
            else:
                d -= 1
            end = offset + len(picked)
            hand = tuple(sorted(advise.without(hand, picked) + deck[offset:end], key=mc.order))
            offset = end
            best = max(((score(x, p == 1, d, pairs, fives), x) for x in mc.proposals(hand, owned)),
                       key=lambda t: t[0][0])
            (points, used, boost), combo = best
            if points >= rest or not d:
                kind, picked = 'play', tuple(combo)       # the whole played combination leaves the hand
            else:
                kind = 'discard'
                _, suits = mc.groups(hand, '同盟' in owned)
                suit = max(suits.values(), key=len)
                keep = suit if len(suit) == 4 and len(used) < 4 else used
                picked = tuple(reversed(advise.without(hand, keep)))[:5]

    n = 160
    wins = [0] * len(actions); value = [0.0] * len(actions)
    for _ in range(n):
        deck = rng.sample(pool, len(pool))
        for i, a in enumerate(actions):
            w, saved, g = rollout(a, deck)
            wins[i] += w; value[i] += w * (1 + lam * saved + mu * g)
    stats['thrift_searches'] += 1
    ok = [i for i in range(len(actions)) if wins[i] >= wins[0] - tol * n]   # within tolerance of the MC reference
    top = max(ok, key=value.__getitem__)
    if top != 0:
        stats['thrift_switches'] += 1
    return actions[top]


def choose(cards, st, need):
    return plan(cards, dict(st, enhanced=True), need, Counter())
