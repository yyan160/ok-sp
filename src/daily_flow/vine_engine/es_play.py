# silverpalace-auto/es_play.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""E_s paired remaining-hand search. Never consult the actual draw order."""
from collections import Counter
from . import advise as adv
from . import strategy as strat
from . import planner
from . import rollout as mc
import math, random
from functools import lru_cache

N, K, FLOOR, MARGIN, Z = 256, 10, .5, .02, 2.0


def choose(cards, st, need):
    s = dict(st, enhanced=True)
    saved = mc.last_stand(cards, s, need)
    if saved:
        return saved
    ref = planner.choose(cards, st, need)
    plays, disc = s['plays'], s['disc']
    base = strat.plan(cards, s, need)
    if base[0] == 'play' and base[2]['分数'] >= need:
        return ref                                   # already passes: never trade a sure pass for potential
    if plays == 1 and not disc:
        return ref                                   # last play: the highest score is the only thing that matters
    owned = strat.names(s)
    if '辐射' in owned:
        return ref                                   # outside the rollout model (released code excludes it too)
    pool = mc.unseen(cards, s)
    if strat.available(pool, s) < 5 * (plays + disc - 1):
        return ref
    choices = adv.solve(cards, s, discards=disc)
    actions, keys = [], set()

    def add(a):
        key = (a[0], tuple(sorted(a[1])))
        if key not in keys:
            keys.add(key); actions.append(a)
    add(ref); add(base)
    for a in mc.candidates(cards, s, base, choices):
        add(a)
    if plays > 1:
        best = choices[0]['分数']; left_seen = set(); extra = 0
        for c in choices:
            if c['分数'] < FLOOR * best or extra >= K:
                break
            left = tuple(sorted(x for i, x in enumerate(cards, 1) if i not in c['位置']))
            if left in left_seen:
                continue
            left_seen.add(left); extra += 1
            add(('play', list(c['位置']), c))
    if len(actions) < 2:
        return ref

    @lru_cache(None)
    def state(last, pairs, fives):
        ks = [dict(k) for k in s['knowers']]
        for k in ks:
            if k['name'] in ('双射之冠', '饱和集'):
                k['red'] = k.get('red', 0) + (8 * pairs if k['name'] == '双射之冠' else 4 * fives)
        return dict(s, knowers=ks, last_play=last)

    @lru_cache(16384)
    def score(combo, last, d, pairs, fives):
        b = adv.evaluate(combo, state(last, pairs, fives), discards=d)
        return b['分数'], tuple(b['计分牌']), mc.gain(b)

    def rollout(action, deck):                       # same follow-up policy as rollout.search
        kind, idx, b = action
        hand = tuple(cards); picked = tuple(cards[i - 1] for i in idx)
        p, d, rest = plays, disc, need
        pairs = fives = offset = 0
        points, boost = b['分数'], mc.gain(b)
        while True:
            if kind == 'play':
                rest -= points; p -= 1; pairs += boost[0]; fives += boost[1]
                if rest <= 0 or not p:
                    return int(rest <= 0)
            else:
                d -= 1
            end = offset + len(picked)
            hand = tuple(sorted(adv.without(hand, picked) + deck[offset:end], key=mc.order))
            offset = end
            (points, used, boost), combo = max(((score(x, p == 1, d, pairs, fives), x) for x in mc.proposals(hand, owned)),
                                               key=lambda t: t[0][0])
            if points >= rest:
                return 1
            if d and (p == 1 or points * p < rest * .85):
                kind = 'discard'
                _, suits = mc.groups(hand, '同盟' in owned)
                suit = max(suits.values(), key=len)
                keep = suit if len(suit) == 4 and len(used) < 4 else used
                picked = tuple(reversed(adv.without(hand, keep)))[:5]
            else:
                kind, picked = 'play', combo

    rng = random.Random('|'.join(cards) + f'/{need}/{disc}/{plays}/leftover')
    res = [[0] * len(actions) for _ in range(N)]
    for r in range(N):
        deck = rng.sample(pool, len(pool))
        for i, a in enumerate(actions):
            res[r][i] = rollout(a, deck)
    wins = [sum(row[i] for row in res) for i in range(len(actions))]
    top = max(range(len(actions)), key=lambda i: (wins[i], -i))
    fallback = keep_high(cards, ref, actions, wins, pool)
    if top == 0:
        return fallback
    b_ = sum(1 for row in res if row[top] and not row[0]); c_ = sum(1 for row in res if row[0] and not row[top])
    if b_ - c_ >= MARGIN * N and b_ - c_ >= Z * math.sqrt(max(b_ + c_, 1)):
        return actions[top]
    return fallback


def keep_high(cards, ref, actions, wins, pool):
    """Break ties only on unscored singles. Preserve pairs, draw count and MC odds."""
    kind, idx, best = ref
    used = best['计分牌']
    if kind != 'play' or len(used) == len(idx):
        return ref
    ranks = Counter(c[0] for c in cards)
    outs = Counter(c[0] for c in pool)

    def penalty(move):
        extras = [cards[i-1] for i in move[1] if cards[i-1] not in used]
        if any(ranks[c[0]] != 1 for c in extras):
            return None
        return sum(adv.val(c) * outs[c[0]] for c in extras)

    cost = penalty(ref)
    if cost is None:
        return ref
    choice = ref
    for move, wins_alt in zip(actions, wins):
        k, pos, result = move
        if (k != 'play' or len(pos) != len(idx) or wins_alt < wins[0]
                or result['分数'] != best['分数'] or result['牌型'] != best['牌型']
                or result['计分牌'] != used):
            continue
        other = penalty(move)
        if other is not None and other < cost:
            cost, choice = other, move
    return choice
