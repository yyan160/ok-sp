"""高分稳过出牌策略：在蒙特卡洛推演中纳入带废牌滤牌（cycle）与多手斩杀搜索。

纯决策模块，不依赖窗口、GUI 或持久化状态；完全复用 advise.evaluate 计分规则。
"""
from collections import Counter
from functools import lru_cache
from itertools import combinations
import random

from . import advise
from . import rollout as mc
from . import strategy

SAMPLES = 192
MAX_OPTIONS = 24
PRUNE_AT = (32, 80)
RUNS = tuple(advise.RANKS[i:i + 5] for i in range(9)) + ('A2345',)


def _rank_idx(card):
    return advise.RANKS.index(card[0])


def _drop_indices(cards, keep):
    """保留 keep 内的 0 起下标，其余按点数从低到高最多选 5 张。"""
    spare = [i for i in range(len(cards)) if i not in keep]
    if len(spare) > 5:
        spare = sorted(spare, key=lambda i: _rank_idx(cards[i]))[:5]
    return tuple(sorted(spare))


def _flush_draws(cards, st, alliance):
    """返回可追同族的弃牌下标组合（0 起），按张数和剩余花色数排序。"""
    groups = {}
    for i, c in enumerate(cards):
        key = ('M' if c[1] in 'MR' else 'S') if alliance else c[1]
        groups.setdefault(key, []).append(i)
    pool = mc.unseen(cards, st)
    unseen = Counter(('M' if c[1] in 'MR' else 'S') if alliance else c[1] for c in pool)
    draws = []
    for suit, ids in groups.items():
        if not 3 <= len(ids) < 5 or unseen[suit] < 5 - len(ids):
            continue
        drop = _drop_indices(cards, ids)
        if 1 <= len(drop) <= 5:
            draws.append((len(ids), unseen[suit], sum(advise.val(cards[i]) for i in ids), drop))
    return [drop for *_, drop in sorted(draws, reverse=True)]


def _discard_options(cards, choices, alliance):
    """生成高价值弃牌候选（0 起下标）：全换、留最强牌、留对子、留同族、留近顺。"""
    singles = sorted(range(len(cards)), key=lambda i: -advise.val(cards[i]))

    def hold(ids):
        kept = list(dict.fromkeys(ids))
        for i in singles:
            if len(kept) >= 3:
                break
            if i not in kept:
                kept.append(i)
        return _drop_indices(cards, kept[:5])

    yield hold([])
    if choices:
        yield hold([i - 1 for i in choices[0]['位置']])
    counts = Counter(c[0] for c in cards)
    paired = [i for i, c in enumerate(cards) if counts[c[0]] >= 2]
    if paired:
        yield hold(paired)
    for suit in ('MS' if alliance else 'MRSF'):
        ids = [i for i in singles if (('M' if cards[i][1] in 'MR' else 'S') if alliance else cards[i][1]) == suit]
        if len(ids) >= 3:
            yield hold(ids)
    for run in RUNS:
        ids = {}
        for i in singles:
            if cards[i][0] in run:
                ids.setdefault(cards[i][0], i)
        if len(ids) >= 3:
            yield hold(ids.values())


def _cycle_play(cards, drop, eval_fn):
    """将待弃的 1~5 张杂牌作为一次出牌滤牌评估，避免误算五同点。"""
    if not 1 <= len(drop) <= 5:
        return None
    combo = tuple(cards[i] for i in drop)
    if advise.five_alike(combo):
        return None
    res = eval_fn(combo)
    return dict(位置=[i + 1 for i in drop], 出牌=list(combo), **res)


def _exact_finish(choices, st, need):
    """仅用当前手牌寻找多手必过路线（不依赖后续摸牌）。"""
    plays = st['plays']
    if plays == 2:
        hit = strategy.two_play_finish(choices, st, need, choices[0])
        if hit:
            return hit
        return None
    if plays < 3:
        return None
    # 多手无成长快速搜索：按位置掩码避免同一张牌被出两次。
    masks = [sum(1 << (i - 1) for i in c['位置']) for c in choices]

    def search(start, used, left, gap):
        for idx in range(start, len(choices)):
            move = choices[idx]
            if move['分数'] * left < gap:
                break
            if masks[idx] & used:
                continue
            if move['分数'] >= gap or (left > 1 and search(idx + 1, used | masks[idx], left - 1, gap - move['分数'])):
                return move
        return None

    return search(0, 0, plays, need)


def _samples(cards, st, count=SAMPLES):
    """构造均衡的确定性牌堆样本，所有候选动作共享同一批未见牌序列。"""
    pool = mc.unseen(cards, st)
    size = strategy.available(pool, st)
    if not size:
        return []
    rng = random.Random('|'.join(cards) + f"/{st['plays']}/{st['disc']}/{len(pool)}/highscore")
    out = []
    while len(out) < count:
        deck = list(pool)
        rng.shuffle(deck)
        for idx, first in enumerate(deck[:count - len(out)]):
            rest = deck[:idx] + deck[idx + 1:]
            rng.shuffle(rest)
            out.append((first, *rest[:size - 1]))
    return out


def choose(cards, st, need):
    """返回 ('play'|'discard', 1起位置列表, 评估结果字典)。"""
    s = dict(st, enhanced=True)
    plays, disc = s['plays'], s['disc']
    owned = strategy.names(s)
    alliance = '同盟' in owned
    radiate = '辐射' in owned
    choices = advise.solve(cards, s, discards=disc)
    best = choices[0]

    # 1. 已有明确一击或手牌内必过路线，直接兑现。
    margin = (need * 6 + 4) // 5
    if best['分数'] >= margin or best['分数'] >= need or (plays == 1 and not disc):
        return 'play', list(best['位置']), best
    for target in (margin, need):
        finish = _exact_finish(choices, s, target)
        if finish:
            return 'play', list(finish['位置']), finish

    pool = mc.unseen(cards, s)
    available = strategy.available(pool, s)
    if not available:
        return 'play', list(best['位置']), best
    if available < 5:
        return strategy.plan(cards, s, need, choices=choices)

    # 2. 构造候选动作集合：强出牌 + 弃牌 + 带废牌出牌滤牌（cycle）。
    draws = _flush_draws(cards, s, alliance)
    disc_opts = list(dict.fromkeys(
        drop for drop in (*draws, *_discard_options(cards, choices, alliance))
        if 1 <= len(drop) <= min(5, len(pool))
    ))
    eval_now = lambda combo: advise.evaluate(combo, s, discards=disc)

    actions = []
    seen_keys = set()

    def add(kind, idx1, result):
        key = (kind, tuple(sorted(idx1)))
        if idx1 and key not in seen_keys:
            seen_keys.add(key)
            actions.append((kind, list(sorted(idx1)), result))

    if plays > 1:
        add('play', best['位置'], best)
    if disc:
        for drop in disc_opts:
            add('discard', [i + 1 for i in drop], best)
    if plays > 1:
        if not radiate:
            for drop in disc_opts:
                cycled = _cycle_play(cards, drop, eval_now)
                if cycled:
                    add('play', cycled['位置'], cycled)
        for c in choices[1:]:
            if c['牌型'] in ('同族', '连环', '族中秘闻'):
                add('play', c['位置'], c)
            if len(actions) >= MAX_OPTIONS - 5:
                break
        for c in choices[1:4]:
            add('play', c['位置'], c)
        if '最后一战' in owned and len(choices) > 1:
            add('play', choices[-1]['位置'], choices[-1])
        for drop in disc_opts[:6]:
            keep = set(range(1, len(cards) + 1)) - {i + 1 for i in drop}
            spare = next((c for c in choices if keep.isdisjoint(c['位置'])), None)
            if spare:
                add('play', spare['位置'], spare)

    actions = actions[:MAX_OPTIONS]
    if not actions:
        return 'play', list(best['位置']), best
    if len(actions) == 1:
        return actions[0]

    # 3. 带记忆化的多回合蒙特卡洛推演（支持中途淘汰弱候选加速）。
    @lru_cache(None)
    def make_state(last, pairs, fives):
        ks = [dict(k) for k in s['knowers']]
        for k in ks:
            if k['name'] in ('双射之冠', '饱和集'):
                k['red'] = k.get('red', 0) + (8 * pairs if k['name'] == '双射之冠' else 4 * fives)
        return dict(s, knowers=ks, last_play=last)

    @lru_cache(16384)
    def score_combo(combo, last, d, pairs, fives):
        res = advise.evaluate(combo, make_state(last, pairs, fives), discards=d)
        return res['分数'], tuple(res['计分牌']), res['牌型'], mc.gain(res)

    def _pick_slots(hand, combo):
        left_c = Counter(combo)
        slots = []
        for i, c in enumerate(hand):
            if left_c[c] > 0:
                left_c[c] -= 1
                slots.append(i)
        return slots

    def rollout_one(action, deck):
        kind, idx1, b0 = action
        hand = list(cards)
        p = plays - int(kind == 'play')
        d = disc - int(kind == 'discard')
        total = b0['分数'] if kind == 'play' else 0
        pairs, fives = mc.gain(b0) if kind == 'play' else (0, 0)
        picked = [i - 1 for i in idx1]
        offset = 0
        while p > 0 and total < need:
            # 最后一次可能补不齐，没补到的牌位从手牌中移除。
            draws = len(deck) - offset
            for i in picked[:draws]:
                hand[i] = deck[offset]
                offset += 1
            if draws < len(picked):
                for i in sorted(picked[draws:], reverse=True):
                    hand.pop(i)
                if not hand:
                    break
            ordered = tuple(sorted(hand, key=mc.order))
            (pts, used, cname, boost), combo = max(
                ((score_combo(x, p == 1, d, pairs, fives), x) for x in mc.proposals(ordered, owned)),
                key=lambda t: t[0][0],
            )
            gap = need - total
            if (offset == len(deck) or pts >= gap or (p == 1 and not d)
                    or (p > 1 and (pts >= 400 or (pts * p >= gap and len(used) == 5)))):
                total += pts
                p -= 1
                pairs += boost[0]
                fives += boost[1]
                picked = _pick_slots(hand, combo)
                continue
            # 后续仍需补牌：优先保 4 同色 / 三方 / 双发 / 4 连顺，弃掉杂牌或无弃牌时带杂牌滤牌。
            ranks, suits = mc.groups(ordered, alliance)
            best_suit = max(suits.values(), key=lambda g: (len(g), sum(advise.val(c) for c in g)))
            if len(best_suit) >= 4:
                keep_cards = best_suit[:4]
            elif cname in ('三方', '双发'):
                keep_cards = list(used)
            elif gap <= 360 or (p > 1 and gap <= 880):
                keep_cards = list(used)
                for run in reversed(RUNS):
                    found = [ranks[r][0] for r in run if r in ranks]
                    if len(found) == 4:
                        keep_cards = found
                        break
            else:
                keep_cards = list(used)
            keep_cnt = Counter(keep_cards)
            drop_pos = []
            for i, c in enumerate(hand):
                if keep_cnt[c] > 0:
                    keep_cnt[c] -= 1
                else:
                    drop_pos.append(i)
            if len(drop_pos) > 5:
                drop_pos = sorted(drop_pos, key=lambda i: _rank_idx(hand[i]))[:5]
            if not drop_pos:
                total += pts
                p -= 1
                pairs += boost[0]
                fives += boost[1]
                picked = _pick_slots(hand, combo)
                continue
            if d:
                if p >= 3 and not radiate:
                    c_combo = tuple(hand[i] for i in drop_pos)
                    if not advise.five_alike(c_combo):
                        c_pts, _, _, c_boost = score_combo(c_combo, p == 1, d, pairs, fives)
                        if c_pts >= 90:
                            total += c_pts
                            p -= 1
                            pairs += c_boost[0]
                            fives += c_boost[1]
                            picked = drop_pos
                            continue
                d -= 1
                picked = drop_pos
            elif not radiate and pts * p < gap:
                c_combo = tuple(hand[i] for i in drop_pos)
                if not advise.five_alike(c_combo):
                    c_pts, _, _, c_boost = score_combo(c_combo, p == 1, d, pairs, fives)
                    total += c_pts
                    p -= 1
                    pairs += c_boost[0]
                    fives += c_boost[1]
                    picked = drop_pos
                    continue
                total += pts
                p -= 1
                pairs += boost[0]
                fives += boost[1]
                picked = _pick_slots(hand, combo)
            else:
                total += pts
                p -= 1
                pairs += boost[0]
                fives += boost[1]
                picked = _pick_slots(hand, combo)
        return total, p

    samples = _samples(cards, s, SAMPLES)
    totals = {i: [0, 0, 0, 0, 0] for i in range(len(actions))}
    active = list(range(len(actions)))
    evaluated = 0
    for start in range(0, len(samples), 4):
        batch = samples[start:start + 4]
        for idx in active:
            act = actions[idx]
            stat = totals[idx]
            for deck in batch:
                total, left = rollout_one(act, deck)
                if total >= need:
                    stat[0] += 1
                    stat[1] += left
                stat[2] += min(total, need)
                stat[3] += int(total * 5 >= need * 6)
                stat[4] += total
        evaluated += len(batch)
        if evaluated in PRUNE_AT and len(active) > 3:
            def _prune_key(i):
                wins, _, capped, safe, raw = totals[i]
                return wins + capped / need * .25, safe, raw
            active = sorted(active, key=_prune_key, reverse=True)[:max(3, len(active) // 2)]

    def _final_key(i):
        wins, remaining, capped, safe, raw = totals[i]
        return wins, safe, capped, raw, remaining, actions[i][0] == 'play'

    best_idx = max(active, key=_final_key)
    return actions[best_idx]
