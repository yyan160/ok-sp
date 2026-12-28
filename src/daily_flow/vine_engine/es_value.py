# silverpalace-auto/es_value.py @ 4adeadae3c4447825361ec185c0d352c5e1f01ca
# b796ac5d 的知情者由本项目补充估值。
# Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""Production E_s shop valuation, frozen six-round horizon."""
from functools import lru_cache
import random
from . import advise
from . import market
from . import rollout as mc

TARGETS = (150,225,300,1500,2250,3000,4000,6000,8000,10000,15000,20000,25000,37500)
CORE = {'双射之冠', '饱和集'}
MODELED = set('储君之冠 偶合之冠 首秀 上流阶层 加冕 金月之冠 霜雪之冠 血蔷之冠 长风之冠 奇数至上 偶数至上 安可 穷途之冠 '
              '节俭 同谋 双子之冠 双射之冠 孪生之冠 默契之冠 二进之冠 同乐之冠 镜中之冠 血亲之冠 亲与爱 顺与从 流淌之冠 '
              '公信之冠 孤行之冠 稳定结构 群像 奇巧之冠 众者之冠 '
              '承继之冠 最后一战 饱和集 弃子之冠 互斥集 辐射 同盟 跳跃 苦修 特权 白银生长'.split())
IDS = {'穷途之冠': 'qiongtu', '同盟': 'alliance', '辐射': 'radiate', '苦修': 'kuxiu'}
# 红蔷薇和劳伦各取 16 回合，每回合 4 手。单带孤行有 156 张未计分，单带稳定有 10 手恰好两张未计分。
GROWTH = {'双射之冠': ('red', 8 * 1.5), '饱和集': ('red', 4 * 1.0), '苦修': ('mult', .3 * .5),
          '孤行之冠': ('red', 4 * 156 / 32), '稳定结构': ('red', 10 * 10 / 32)}


@lru_cache(maxsize=32)
def probe_hands(hand_size, plays, discards, rounds, no_face=False):
    deck = mc.unseen([], {'no_face': no_face})
    rng = random.Random('value-policy-probes-v1')
    size = min(len(deck), hand_size + min(2, discards))
    return tuple(tuple(sorted(rng.sample(deck, size), key=mc.order)) for _ in range(rounds * plays))


def knower_key(st):
    return tuple((k['name'], k.get('red', 0), k.get('blue', 0), k.get('mult', 1), k.get('joy', 1)) for k in st['knowers'])


class ValueShop:
    def __init__(self, st, money, rnd, targets):
        self.st = dict(st, offline_eval=True)
        self.money, self.rnd, self.targets = money, rnd, targets
        self._cache = {}
        self.hand = st.get('base_hand', 8)
        self.p = dict(lam=.01, mu=.004, sigma=.02, reserve=25, rmax=2, horizon=6,
                      weights=(1, .8, .6, .5, .4, .3), rounds=16)

    def hand_size_of(self, st):
        return self.hand + sum(k['name'] == '特权' for k in st['knowers'])

    def round_scores(self, st):
        key = (knower_key(st), tuple(sorted((h, tuple(v)) for h, v in st['levels'].items())))
        if key in self._cache:
            return self._cache[key]
        plays = st['max_plays']
        hands = probe_hands(self.hand_size_of(st), plays, st['max_disc'], self.p['rounds'], st.get('no_face', False))
        owned = {k['name'] for k in st['knowers']}
        out, s = [], 0
        for i, h in enumerate(hands, 1):
            state = dict(st, last_play=(i % plays == 0))
            d = st['max_disc']
            s += max(advise.evaluate(c, state, discards=d)['分数'] for c in mc.proposals(h, owned))
            if i % plays == 0:
                out.append(s); s = 0
        self._cache[key] = out
        return out

    def project(self, st, j):
        if not j or not any(k['name'] in GROWTH and not k.get('static') for k in st['knowers']):
            return st
        ks = []
        for k in st['knowers']:
            k = dict(k)
            if k['name'] in GROWTH and not k.get('static'):
                field, step = GROWTH[k['name']]
                k[field] = k.get(field, 1 if field == 'mult' else 0) + step * j
            ks.append(k)
        return dict(st, knowers=ks)

    def value(self, st):
        targets = self.targets; nxt = self.rnd  # index of the next round's target
        v = 0.0
        for j, w in enumerate(self.p['weights'][:self.p['horizon']]):
            if nxt + j >= len(targets):
                break
            scores = self.round_scores(self.project(st, j))
            t = targets[nxt + j]
            capped = sum(min(s / t, 1.0) for s in scores) / len(scores)
            v += w * capped
        return v

    def rec_for(self, item):
        n = item['name']; desc = item.get('desc', '')
        rec = dict(id=IDS.get(n, 'named'), name=n, paid=item['price'], fated=market.sale_status(item) is False)
        if '恐惧' in desc: rec['blue'] = 50
        if '狡猾' in desc: rec['red'] = 10
        if '愉悦' in desc or '怵悦' in desc: rec['joy'] = 1.5
        return rec

    @staticmethod
    def refund(k):
        if (k.get('fated') is not False or k.get('name') in CORE or k.get('name') not in MODELED
                or type(k.get('paid')) is not int or not 1 <= k['paid'] <= 18):
            return None
        return k['paid'] // 2

    def candidates(self, shop):
        st = self.st; held = {k['name'] for k in st['knowers']}
        free = st['slots'] - len(st['knowers'])
        for slot, item in enumerate(shop):
            if not item:
                continue
            n = item['name']
            if n in market.LAGER:
                h, b, r = market.LAGER[n]; a, c = st['levels'].get(h, advise.BASE[h])
                yield ('buy', slot, None, dict(st, levels=dict(st['levels'], **{h: [a + b, c + r]})), item['price'], 0)
            elif n in MODELED and n not in held and market.matches_effect(n, item.get('desc', '')):
                if st.get('no_face') and n in ('加冕', '上流阶层', '首秀', '安可'):
                    continue
                rec = self.rec_for(item)
                if free > 0:
                    if not market.compatible(n, held):
                        continue
                    yield ('buy', slot, None, dict(st, knowers=st['knowers'] + [rec]), item['price'], 1)
                else:
                    for i, k in enumerate(st['knowers']):
                        credit = self.refund(k)
                        if credit is None or not market.compatible(n, held - {k['name']}):
                            continue
                        after = [x for j, x in enumerate(st['knowers']) if j != i] + [rec]
                        yield ('swap', slot, i, dict(st, knowers=after), item['price'] - credit, 0)

    def score_action(self, base, kind, slot, new_st, cost, uses_slot, shop):
        p = self.p; left = len(self.targets) - self.rnd
        gain = self.value(new_st) - base
        name = shop[slot]['name']
        if name == '白银生长':
            gain += 4 * max(0, left - 1) * p['lam'] * (left > 2)  # income, priced in coins
        last = left == 1
        lam = 0.0 if last else p['lam'] * min(left, 8) / 8
        m = self.money
        lost_interest = min(5, m // 5) - min(5, max(0, m - cost) // 5)
        pen = 0.0 if last else p['mu'] * lost_interest
        free = self.st['slots'] - len(self.st['knowers'])
        if uses_slot and not last:
            pen += p['sigma'] / max(free, 1)
        return gain - lam * cost - pen + (1e6 if name in CORE else 0), gain


    def choose(self, shop, rerolls):
        base = self.value(self.st)
        best = None
        for kind, slot, i, new_st, cost, uses in self.candidates(shop):
            if cost > self.money:
                continue
            score, _ = self.score_action(base, kind, slot, new_st, cost, uses, shop)
            if score > 0 and (best is None or score > best[0]):
                best = (score, kind, slot, i)
        if best:
            return best[1:]
        left = len(self.targets) - self.rnd
        room = (self.st['slots'] > len(self.st['knowers'])
                or any(self.refund(k) is not None for k in self.st['knowers']))
        reserve = 0 if left == 1 else self.p['reserve']
        if left > 0 and room and rerolls < self.p['rmax'] and self.money - (4 + rerolls) >= reserve:
            return 'reroll', None, None
        return 'leave', None, None
