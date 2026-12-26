"""红藤任务和纯策略之间的转换。单局状态只在核实回执后更新。

选牌检查与成长逻辑移植自 silverpalace-auto/pilot.py，cb9afc49。
Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""
from collections import Counter
import re

from src.daily_flow.modules.vine_rules import HAND_COUNTS, MASKED, RANKS, _draw_keep, _remainder, choose
from src.daily_flow.vine_engine import advise, es_play, es_value, market, planner, rollout, strategy

SUIT = {'Y': 'M', 'R': 'R', 'B': 'S', 'G': 'F'}
POLICY_OPTION = '红藤出牌策略'
LOCAL_POLICY = '原版'
CLASSIC_POLICY = '上游经典'
ES_POLICY = '上游新策略 E_s'
POLICIES = (CLASSIC_POLICY, ES_POLICY, LOCAL_POLICY)



def convert(card):
    return card[0].upper() + SUIT[card[1]]


def read_scores(text):
    m = re.fullmatch(r'我方[:：]?([0-9]{1,8})对方[:：]?([0-9]{3,8})', text)
    if m and int(m[2]) >= 100:
        return int(m[1]), int(m[2])


def read_round(text):
    m = re.fullmatch(r'回合([1-9]\d?)[/／]([1-9]\d?)', text)
    if m and int(m[1]) <= int(m[2]):
        return f'{m[1]}/{m[2]}'


def check_action(action, idx, size, discards):
    if (action not in ('play', 'discard') or not 1 <= len(idx) <= 5
            or any(type(i) is not int or not 1 <= i <= size for i in idx)
            or len(set(idx)) != len(idx) or (action == 'discard' and discards < 1)):
        raise ValueError('红藤策略返回了无效动作，未选牌')


def _high_target(known, st, need):
    """无已核实知情者且目标较高时，优先兑现强牌，保留有成型机会的余牌。"""
    plays, disc = st['plays'], st['disc']
    cards = list(map(convert, known))
    choices = advise.solve(cards, st, discards=disc)
    best = choices[0]
    if best['分数'] >= need or plays == 1 and not disc:
        return 'play', best['位置'], best
    if plays == 2:
        finish = strategy.two_play_finish(choices, st, need, best)
        if finish:
            return 'play', finish['位置'], finish
    ranks = [advise.RANKS.index(c[0])+2 for c in cards]
    threshold = max(180, min(240, (need-1)//plays + 1))
    if best['牌型'] in st['levels']:
        threshold = max(threshold, min(420, .70*need/plays))
    if disc and (plays == 1 or best['分数'] < threshold):
        spent = Counter(c[1] for c in set(st['seen']) - set(cards))
        seen = {suit: spent[code] for suit, code in SUIT.items()}
        keep = _draw_keep(known, ranks, [i-1 for i in advise.scoring_slots(best)], seen=seen)
        drop = sorted((i for i in range(len(cards)) if i not in keep), key=ranks.__getitem__)[:5]
        if drop:
            return 'discard', [i+1 for i in drop], best
    # 同分时尽量带走不计分的牌，保留下一手的同族和对子。
    if plays > 1 and len(best['位置']) < 5:
        tied = [c for c in choices if c['分数'] == best['分数'] and c['牌型'] == best['牌型']]
        best = max(tied, key=lambda c: (len(c['位置']), _remainder(
            cards, ranks, [i-1 for i in c['位置']])))
    return 'play', best['位置'], best


class Strategy:
    def __init__(self):
        self.knowers = []
        self.seen = []
        self.played = Counter()
        self.round = None
        self.money = None
        self.target = None
        self.decision_trace = None
        self.policy = LOCAL_POLICY
        self.role = None
        self.round_shape = None
        self.latest_levels = {}

    def decide(self, cards, discards, plays, needed, levels):
        return self._decide(cards, discards, plays, needed, levels, protect_flush=True)

    def _decide(self, cards, discards, plays, needed, levels, *, protect_flush):
        self.decision_trace = None
        if needed is None:
            self.decision_trace = {'path': 'legacy_no_score'}
            return choose(cards, discards, plays, needed, levels)
        # 灰纹牌始终留在原位，不参与计分或补牌。只规划可见的 5～9 张牌。
        # 牌面可以重复（#196），每个位置是一张实体牌；同一张牌被读两次由画面层按牌位拦截。
        visible = [i for i,c in enumerate(cards) if c != MASKED]
        known = [cards[i] for i in visible]
        if (not 1 <= plays <= 4 or not 0 <= discards <= 4 or needed <= 0
                or len(cards) not in HAND_COUNTS or len(known) < 5
                or any(not isinstance(c, str) or len(c) != 2 or c[0] not in RANKS or c[1] not in SUIT for c in known)):
            raise ValueError('手牌、比分或次数异常')
        st = dict(plays=plays, disc=discards, last_play=plays == 1, levels=levels,
                  knowers=self.knowers, seen=self.seen, money=self.money, cur_round=self.round)
        if plays + discards > 0:
            sizes = len(cards), plays, discards
            if self.round_shape is not None:
                sizes = tuple(max(a,b) for a,b in zip(self.round_shape,sizes))
            self.round_shape = sizes
        self.latest_levels = dict(levels)
        # 在实机证明平分也能赢之前，沿用本地严格大于目标的规则。
        # 已成的五张同色不拿去赌下一次抽牌；仍可兑现有已核实加成的
        # 更高分牌型。只用完整识别的可见牌，灰纹牌不参与。
        if self.policy == ES_POLICY and len(known) == len(cards) and self.role not in (3, 6):
            path = 'upstream_es'
            action, indices, best = es_play.choose(list(map(convert, known)), st, needed + 1)
        elif self.policy in (CLASSIC_POLICY, ES_POLICY):
            path = 'upstream_classic'
            hand = list(map(convert, known))
            action, indices, best = (rollout.last_stand(hand, st, needed + 1)
                                     or strategy.plan(hand, st, needed + 1))
        elif protect_flush and max(Counter(c[1] for c in known).values()) >= 5:
            path = 'temporary_flush_guard'
            best = advise.solve(list(map(convert, known)), st, discards=discards)[0]
            action, indices = 'play', best['位置']
        elif not self.knowers and (self.target or needed) > 1200:
            path = 'high_target_heuristic'
            action, indices, best = _high_target(known, st, needed + 1)
        else:
            path = 'planner'
            action, indices, best = planner.choose(list(map(convert, known)), st, needed + 1)
        self.decision_trace = dict(path=path, chips=best['传闻'], multiplier=best['可信度'],
                                   scoring_cards=best['计分牌'], estimate=best['分数'],
                                   estimate_kind='played_combo' if action == 'play' else 'current_hand_preview',
                                   scoring_mode='enhanced' if path in ('planner','upstream_es') else 'standard')
        check_action(action, indices, len(known), discards)
        selected = tuple(sorted(visible[i - 1] for i in indices))
        return action, selected, best['牌型'], best['分数']

    def receipt(self, hand, levels):
        picked = [hand['cards'][i] for i in hand['choice']]
        if MASKED in picked:
            raise ValueError('不能提交遮蔽牌')
        cards = list(map(convert, picked))
        self.seen.extend(cards)
        if hand['action'] == 'play':
            result = advise.evaluate(cards, dict(knowers=self.knowers, levels=levels,
                                     enhanced=not (self.decision_trace or {}).get('path') == 'upstream_classic',
                                     last_play=hand['plays'] == 1),
                                     discards=hand['discards'])
            self.played[result['牌型']] += 1
            pair, five = result['牌型'] in strategy.PAIR, len(result['计分牌']) == 5
            for k in self.knowers:
                if k['name'] == '双射之冠' and pair:
                    k['red'] = k.get('red', 0) + 8
                if k['name'] == '饱和集' and five:
                    k['red'] = k.get('red', 0) + 4

    def won_round(self, discards):
        if discards >= 3:
            for k in self.knowers:
                if k['name'] == '苦修':
                    k['mult'] = round(k.get('mult', 1) + .3, 2)

    def rate(self, offer):
        slots = getattr(offer, 'capacity', None) or 5
        if offer.category == 'white':
            if type(offer.owned) is not int or not 0 <= offer.owned < slots:
                return None
            # 中途接手时库存可多于已核实的知情者，不能虚增空位。
            slots -= max(0, offer.owned - len(self.knowers))
        st = dict(knowers=self.knowers, slots=slots, played=self.played, cur_round=self.round)
        return market.rate(st, offer.name, offer.description)

    def _enhanced_shop(self, offers):
        # 上游估值曲线仅对应 14 回合。只评价我们已核验可购买的商品。
        # 出售、刷新不生成点击：仍走旧购买回执，不新增交易接口。
        match = re.fullmatch(r'([1-9]|1[0-3])/14', self.round or '')
        if self.role != 1 or not match or not self.round_shape:
            return None, False
        white = [o for o in offers if o.category == 'white']
        if not white or any(o.owned != len(self.knowers) for o in white):
            return None, False
        capacities = {getattr(o, 'capacity', None) for o in white}
        if len(capacities) != 1 or None in capacities:
            return None, False
        candidates = [o for o in offers if o.category in ('white','upgrade')
                      and self.rate(o) and (o.category != 'upgrade' or
                          market.LAGER.get(o.name) == (o.kind,*o.delta))]
        if not candidates:
            return None, True
        hand, plays, disc = self.round_shape
        items = [dict(name=o.name, desc=o.description, price=o.price) for o in candidates]
        state = dict(knowers=self.knowers, levels=self.latest_levels, slots=capacities.pop(),
                     base_hand=max(1, hand-sum(k['name']=='特权' for k in self.knowers)),
                     max_plays=plays, max_disc=disc)
        shop = es_value.ValueShop(state, candidates[0].clues, int(match[1]), es_value.TARGETS)
        kind, slot, _ = shop.choose(items, rerolls=2)
        return (candidates[slot] if kind == 'buy' else None), True

    def sell_pair(self, offers):
        match = re.fullmatch(r'([1-9]|1[0-3])/14', self.round or '')
        if self.policy != ES_POLICY or self.role != 1 or not match or not self.round_shape:
            return None
        held = self.knowers
        white = [o for o in offers if o.category == 'white' and o.owned == o.capacity == len(held)
                 and o.name in es_value.MODELED]
        if not (white and 1 <= len(held) <= 6 and all(k.get('paid') and k.get('description') for k in held)):
            return None
        hand, plays, disc = self.round_shape
        state = dict(knowers=held,levels=self.latest_levels,slots=len(held),base_hand=hand,
                     max_plays=plays,max_disc=disc)
        shop=es_value.ValueShop(state,white[0].clues,int(match[1]),es_value.TARGETS)
        kind, slot, index=shop.choose([dict(name=o.name,desc=o.description,price=o.price)
                                     for o in white],rerolls=2)
        if kind=='swap':
            refund=shop.refund(held[index])
            if refund and refund+white[slot].clues>=white[slot].price:
                return white[slot],index,refund
        return None

    def prefer(self, offers):
        if self.policy == ES_POLICY:
            chosen, active = self._enhanced_shop(offers)
            if active:
                return chosen
        rows = []
        fallback = []
        for offer in offers:
            if offer.category == 'red':
                if self.policy == LOCAL_POLICY:
                    fallback.append(offer)
                continue
            rated = self.rate(offer)
            if not rated:
                if offer.category == 'upgrade':
                    fallback.append(offer)
                continue
            weight, rec = rated
            if bool(rec) != (offer.category == 'white'):
                continue
            if not rec and market.LAGER[offer.name] != (offer.kind, *offer.delta):
                continue
            if market.affordable(weight, offer.price, offer.clues, rec, offer.owned is not None):
                rows.append((weight, offer.name, offer))
        if rows:
            main = market.select_lagers({'played': self.played}, rows)
            return max(main or rows, key=lambda row: row[0])[2]
        return fallback[0] if fallback else None

    def bought(self, offer):
        self.money = offer.clues - offer.price
        if offer.category == 'white':
            rated = self.rate(offer)
            if rated and rated[1]:
                self.knowers.append(dict(rated[1], paid=offer.price, description=offer.description,
                                         fated=market.sale_status({'desc':offer.description}) is False))
