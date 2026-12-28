"""红藤任务和纯策略之间的转换。单局状态只在核实回执后更新。

选牌检查与成长逻辑移植自 silverpalace-auto/pilot.py，cb9afc49、b796ac5d。
Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""
from collections import Counter
import re

from src.daily_flow.modules.vine_rules import (
    HAND_COUNTS, LIVE_HAND_COUNTS, MASKED, RANKS, _draw_keep, _remainder, choose,
)
from src.daily_flow.vine_engine import advise, es_play, es_value, highscore, market, planner, rollout, strategy

SUIT = {'Y': 'M', 'R': 'R', 'B': 'S', 'G': 'F'}
POLICY_OPTION = '红藤出牌策略'
LOCAL_POLICY = '原版'
CLASSIC_POLICY = '上游经典'
ES_POLICY = '上游新策略 E_s'
HIGHSCORE_POLICY = '高分稳过'
POLICIES = (CLASSIC_POLICY, ES_POLICY, HIGHSCORE_POLICY, LOCAL_POLICY)

KULATI_FLUSH = {'同心拉格', '金月之冠', '长风之冠', '亲与爱', '血亲之冠', '饱和集'}
KULATI_EARLY = KULATI_FLUSH | {'加冕', '双射之冠', '特权', '最后一战', '苦修', '节俭', '穷途之冠', '同谋', '储君之冠'}
KULATI_UPGRADES = {effect for name, effect in market.LAGER.items() if name in KULATI_EARLY}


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


def _remaining_suits(cards, st):
    counts = Counter(c[1] for c in strategy.unseen(cards, st))
    return {suit: counts[code] for suit, code in SUIT.items()}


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
        counted = [i-1 for i in advise.scoring_slots(best)]
        if st['no_face'] or st.get('copies'):
            keep = _draw_keep(known, ranks, counted, remaining=_remaining_suits(cards, st))
        else:
            spent = Counter(c[1] for c in set(st['seen']) - set(cards))
            seen = {suit: spent[code] for suit, code in SUIT.items()}
            keep = _draw_keep(known, ranks, counted, seen=seen)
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
        self.pile = None
        self.played = Counter()
        self.round = None
        self.money = None
        self.target = None
        self.decision_trace = None
        self.policy = LOCAL_POLICY
        self.role = None
        self.round_shape = None
        self.base_hand_obs = None  # 扣除特权后的基础手牌上限（避免同店续局重复扣减特权）
        self.base_hand_uncertain = False  # 旧续局记录缺失 base_hand 且含特权时，实见新手牌前禁止自动出售
        self.hand_limit = None  # 牌堆空了、手牌不满时，游戏标着的手牌上限
        self.latest_levels = {}
        self.stock = None
        self.refreshes = 0
        self.sold = False
        self.hold = False  # 接手时没认准是不是原来那局，这家店不买卖
        self.last_sale_policy = None

    def decide(self, cards, discards, plays, needed, levels):
        return self._decide(cards, discards, plays, needed, levels, protect_flush=True)

    def _decide(self, cards, discards, plays, needed, levels, *, protect_flush):
        self.decision_trace = None
        # seen 只记已出、已弃的牌，重复牌也按实际张数扣。中途接手时以牌堆读数为准。
        pile = self.pile
        if pile is None:
            pile = max(0, (40 if self.role == 3 else 52) - len(self.seen) - len(cards))
        # 灰纹牌始终留在原位，不参与计分或补牌。
        # 牌面可以重复（#196），每个位置是一张实体牌；同一张牌被读两次由画面层按牌位拦截。
        visible = [i for i,c in enumerate(cards) if c != MASKED]
        known = [cards[i] for i in visible]
        counts = LIVE_HAND_COUNTS if self.pile == 0 else HAND_COUNTS
        if (not 1 <= plays <= 4 or not 0 <= discards <= 4 or (needed is not None and needed <= 0)
                or len(cards) not in counts or len(known) < min(5, len(cards))
                or any(not isinstance(c, str) or len(c) != 2 or c[0] not in RANKS or c[1] not in SUIT for c in known)):
            raise ValueError('手牌、比分或次数异常')
        st = dict(plays=plays, disc=discards, pile=pile, last_play=plays == 1, levels=levels,
                  knowers=self.knowers, seen=self.seen, money=self.money, cur_round=self.round,
                  no_face=self.role == 3)
        if self.role == 6:
            st['suits'] = 'MF'
            st['copies'] = 2
        if needed is None and pile:
            self.decision_trace = {'path': 'legacy_no_score'}
            remaining = _remaining_suits(list(map(convert, known)), st) if self.role in (3, 6) else None
            return choose(cards, discards, plays, needed, levels, remaining=remaining)
        if plays + discards > 0:
            sizes = max(len(cards), self.hand_limit or 0), plays, discards
            if self.round_shape is not None:
                sizes = tuple(max(a,b) for a,b in zip(self.round_shape,sizes))
            self.round_shape = sizes
            if pile > 0 or self.hand_limit:
                priv_cnt = sum(1 for k in self.knowers if k.get('name') == '特权')
                self.base_hand_obs = max(self.base_hand_obs or 1, max(len(cards), self.hand_limit or 0) - priv_cnt)
                self.base_hand_uncertain = False
        self.latest_levels = dict(levels)
        # 在实机证明平分也能赢之前，沿用本地严格大于目标的规则。
        # 已成的五张同色不拿去赌下一次抽牌；仍可兑现有已核实加成的
        # 更高分牌型。只用完整识别的可见牌，灰纹牌不参与。
        # 有遮蔽牌时，以及对劳伦、库拉蒂时，E_s 交给上游经典策略。
        es = self.policy == ES_POLICY and len(known) == len(cards) and self.role not in (3, 6)
        classic = not es and self.policy in (CLASSIC_POLICY, ES_POLICY)
        if not pile:
            # 没牌可补，保留弃牌次数参与计分，同分时少带走余牌。算分的口径跟着选中的策略。
            path = 'empty_pile'
            st['enhanced'] = not classic
            choices = advise.solve(list(map(convert, known)), st, discards=discards)
            best = choices[0]
            if plays > 1 and needed and best['分数'] <= needed:
                # 剩下的牌都看得见，几手怎么分直接算到底，四种策略都一样。
                best = strategy.finish(choices, st, needed + 1) or best
            action, indices = 'play', best['位置']
        elif es:
            path = 'upstream_es'
            action, indices, best = es_play.choose(list(map(convert, known)), st, needed + 1)
        elif self.policy == HIGHSCORE_POLICY:
            path = 'highscore'
            action, indices, best = highscore.choose(list(map(convert, known)), st, needed + 1)
        elif classic:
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
                                   scoring_mode='enhanced' if path in ('planner', 'upstream_es', 'highscore')
                                   or path == 'empty_pile' and not classic else 'standard')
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
            trace = self.decision_trace or {}
            classic = trace.get('path') == 'upstream_classic' or (
                trace.get('path') == 'empty_pile' and trace['scoring_mode'] == 'standard')
            result = advise.evaluate(cards, dict(knowers=self.knowers, levels=levels, enhanced=not classic,
                                     last_play=hand['plays'] == 1),
                                     discards=hand['discards'])
            self.played[result['牌型']] += 1
            unused = len(cards) - len(result['计分牌'])
            pair, five = result['牌型'] in strategy.PAIR, len(result['计分牌']) == 5
            for k in self.knowers:
                if k['name'] == '双射之冠' and pair:
                    k['red'] = k.get('red', 0) + 8
                if k['name'] == '饱和集' and five:
                    k['red'] = k.get('red', 0) + 4
                if k['name'] == '孤行之冠' and unused:
                    k['red'] = k.get('red', 0) + 4 * unused
                if k['name'] == '稳定结构' and unused == 2:
                    k['red'] = k.get('red', 0) + 10

    def won_round(self, discards):
        if discards >= 3:
            for k in self.knowers:
                if k['name'] == '苦修':
                    k['mult'] = round(k.get('mult', 1) + .3, 2)

    def rate(self, offer):
        if offer.name == '弃子之冠' and not self.shop_round():
            return None
        # 库拉蒂只有月亮和羽毛，按计分时使用的花色判断。
        if self.role == 6 and (offer.name in market.EFFECTS or advise.suit_bonus.get(offer.name) in ('R', 'S')):
            return None
        slots = getattr(offer, 'capacity', None) or 5
        if offer.category == 'white':
            if type(offer.owned) is not int or not 0 <= offer.owned < slots:
                return None
            # 中途接手时库存可多于已核实的知情者，不能虚增空位。
            slots -= max(0, offer.owned - len(self.knowers))
        st = dict(knowers=self.knowers, slots=slots, played=self.played, cur_round=self.round,
                  no_face=self.role == 3)
        return market.rate(st, offer.name, offer.description)

    def _round_numbers(self):
        match = re.fullmatch(r'([1-9]\d?)/([1-9]\d?)', self.round or '')
        return tuple(map(int, match.groups())) if match else (None, None)

    def _shop_rounds(self):
        """中途接手后重挑战可能没有角色记录，只能用已见过的手牌和次数判断购物条件。"""
        rnd, total = self._round_numbers()
        if not rnd:
            return None, None
        resumed = self.role is None and self.round_shape == (8, 4, 3)
        if (self.role == 1 or resumed) and self.policy in (CLASSIC_POLICY, ES_POLICY, HIGHSCORE_POLICY):
            if total == 14 and rnd < total:
                return rnd, total
        if self.role != 1 and rnd == total - 1:
            return rnd, total
        return None, None

    def shop_round(self):
        return self._shop_rounds()[0]

    def refresh_rounds(self):
        """这家店可以考虑换货时，返回第几回合、共几回合。红蔷薇以外的对手每家店都可以。"""
        rnd, total = self._shop_rounds()
        if not rnd and self.role not in (None, 1) and self.policy != LOCAL_POLICY:
            rnd, total = self._round_numbers()
        return (rnd, total) if rnd and rnd < total else (None, None)

    def should_refresh(self, money, price, count):
        rnd, total = self.refresh_rounds()
        if not rnd or count not in (0, 1) or not 4 <= price <= 4+count:
            return False
        # 前期保留四档利息。最后三店逐步放开，换完至少还买得起一瓶拉格。边沁的牌组没有利息，攒着没用。
        return money-price >= (3 if self.role == 4 else min(20, 3+6*(total-1-rnd)))

    def _enhanced_shop(self, offers):
        # 上游估值曲线仅对应 14 回合。只评价我们已核验可购买的商品。
        # 劳伦打满 14 回合时目标分相同，只是没有人物牌。末店余钱作废，改按商品分值买。
        rnd = self.shop_round()
        if self.role == 3 and not rnd:
            match = re.fullmatch(r'([1-9]|1[0-2])/14', self.round or '')
            rnd = match and int(match[1])
        elif self.role != 1:
            return None, False
        if not rnd or not self.round_shape:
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
        state = dict(knowers=self.knowers, levels=self.latest_levels, slots=capacities.pop(), no_face=self.role == 3,
                     base_hand=(self.base_hand_obs if self.base_hand_obs is not None
                                else max(1, hand-sum(k['name']=='特权' for k in self.knowers))),
                     max_plays=plays, max_disc=disc)
        shop = es_value.ValueShop(state, candidates[0].clues, rnd, es_value.TARGETS)
        kind, slot, _ = shop.choose(items, rerolls=2)
        return (candidates[slot] if kind == 'buy' else None), True

    def sell_pair(self, offers):
        self.last_sale_policy = None
        rnd = self.shop_round()
        if (self.policy not in (ES_POLICY, HIGHSCORE_POLICY)
                or self.role != 1 or not rnd or not self.round_shape
                or self.base_hand_uncertain):
            return None
        held = self.knowers
        white = [o for o in offers if o.category == 'white' and o.owned == o.capacity == len(held)
                 and o.name in es_value.MODELED and o.name in market.WEIGHTS]
        if not (white and 1 <= len(held) <= 6 and all(k.get('paid') and k.get('description') for k in held)):
            return None
        hand, plays, disc = self.round_shape
        state = dict(knowers=held,levels=self.latest_levels,slots=len(held),base_hand=hand,
                     max_plays=plays,max_disc=disc)
        shop=es_value.ValueShop(state,white[0].clues,rnd,es_value.TARGETS)
        kind, slot, index=shop.choose([dict(name=o.name,desc=o.description,price=o.price)
                                     for o in white],rerolls=2)
        if kind=='swap':
            # 换卡后也必须能按同一套规则登记新牌，否则卖掉旧牌就无法恢复。
            remaining = held[:index] + held[index+1:]
            if not market.rate(dict(state, knowers=remaining), white[slot].name, white[slot].description):
                return None
            refund=shop.refund(held[index])
            if refund and refund+white[slot].clues>=white[slot].price:
                self.last_sale_policy = self.policy
                return white[slot],index,refund
        return None

    def prefer(self, offers):
        rnd, total = self._shop_rounds()
        last = rnd is not None and rnd == total - 1
        kulati = (self.role == 6 and self.policy in (ES_POLICY, HIGHSCORE_POLICY)
                  and self.refresh_rounds()[1] == 14)
        # 红蔷薇沿用原来的牌型优先级，其他对手末店直接比较核实过的商品分值。
        by_value = last and self.role != 1
        if rnd and not last:
            # 反复进店时，先把成对和同族升起来。最后一店再用余钱补其他牌型。
            offers = [o for o in offers if o.category != 'upgrade' or o.kind in ('成对', '同族')]
        if self.policy in (ES_POLICY, HIGHSCORE_POLICY):
            chosen, active = self._enhanced_shop(offers)
            if active:
                return chosen
        rows = []
        fallback = []
        for offer in offers:
            if offer.category == 'red':
                if self.policy == LOCAL_POLICY and not by_value:
                    fallback.append(offer)
                continue
            rated = self.rate(offer)
            if not rated:
                if (offer.category == 'upgrade' and not by_value
                        and (not kulati or (offer.kind, *offer.delta) in KULATI_UPGRADES)):
                    fallback.append(offer)
                continue
            weight, rec = rated
            # 库拉蒂只有两种花色。前十二店给同族、成长和强化知情者留位置和线索。
            if kulati and not last and offer.name not in KULATI_EARLY:
                if not rec or not {'blue', 'red', 'joy'} & rec.keys():
                    continue
            if bool(rec) != (offer.category == 'white'):
                continue
            if not rec and market.LAGER[offer.name] != (offer.kind, *offer.delta):
                continue
            if market.affordable(weight, offer.price, offer.clues, rec, offer.owned is not None, last=last):
                rows.append((weight, offer.name, offer))
        if rows:
            if kulati:
                rows = [row for row in rows if row[1] in KULATI_FLUSH] or rows
            main = [] if by_value else market.select_lagers({'played': self.played}, rows)
            return max(main or rows, key=lambda row: row[0])[2]
        return fallback[0] if fallback else None

    def bought(self, offer):
        self.money = offer.clues - offer.price
        if offer.category == 'white':
            if offer.capacity is not None:
                self.stock = offer.owned+1, offer.capacity
            rated = self.rate(offer)
            if rated and rated[1]:
                if rated[1].get('name') == '特权' and self.base_hand_obs is None and self.round_shape:
                    priv_before = sum(1 for k in self.knowers if k.get('name') == '特权')
                    self.base_hand_obs = max(1, self.round_shape[0] - priv_before)
                self.knowers.append(dict(rated[1], paid=offer.price, description=offer.description,
                                         fated=market.sale_status({'desc':offer.description}) is False))
