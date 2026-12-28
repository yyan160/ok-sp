"""红藤知情者。部分用例移植自 silverpalace-auto/test_strategy.py、test_extra.py @ b796ac5d。
Copyright (c) 2026 Gloaming02 · MIT · licenses/silverpalace-auto-MIT.txt
"""
from dataclasses import replace
import unittest
from unittest.mock import patch

from src.daily_flow.modules.vine_plan import CLASSIC_POLICY, ES_POLICY, Strategy
from src.daily_flow.modules.vine_shop_goods import Offer
from src.daily_flow.vine_engine import advise, es_value, market, rollout, strategy

# 卡面原文、初始权重，以及不能买的错字或错数。
CARDS = {
    '公信之冠': ('将当前传闻类型等级总和x2增加至可信度 当前可信度+0', 15, 'x2', 'x3'),
    '孤行之冠': ('每打出1张未被计分的传闻，这名知情者获得+4可信度 当前可信度+5', 15, '+5', '+50'),
    '稳定结构': ('计分时,若恰好仅有2张传闻不参与计分,这名知情者获得+10可信度 当前可信度+0', 13, '2张', '3张'),
    '群像': ('所有传闻均视为人物传闻', 6, '人物', '偶数'),
    '奇巧之冠': ('奇数传闻(A、9、7、5、3)计分时+31传闻', 8, '+31', '+30'),
    '众者之冠': ('打出的传闻包含三方类型+12可信度', 9, '三方', '双发'),
    '镜中之冠': ('打出的传闻包含双发类型+10可信度', 10, '双发', '成对'),
    '同乐之冠': ('打出的传闻包含同族类型+10可信度', 10, '+10', '+11'),
    '流淌之冠': ('打出的传闻包含连环类型+12可信度', 9, '连环', '同族'),
    '白银生长': ('回合结束时获得4则秘密线索。', 10, '4则', '3则'),
}


def held(*names):
    return [dict(id=es_value.IDS.get(n, 'named'), name=n) for n in names]


def offer(name, owned=0, capacity=6):
    return Offer(name, (0, 0), 24, (0, 0), (894, 475), 5, 'white', name, owned,
                 description=CARDS[name][0], capacity=capacity)


class KnowerTests(unittest.TestCase):
    def test_sale_compares_effect_without_rarity_or_growth_numbers(self):
        from src.daily_flow.modules.vine_sale import same_description
        cards = [dict(name=n, description=text) for n, text in market.EFFECTS.items()]
        for rarity in ('普通', '罕见', '稀有', '至高'):
            for card in cards:
                name = card['name']
                with self.subTest(rarity=rarity, name=name):
                    stored = dict(card, description=rarity+card['description'])
                    rivals = [k for k in cards if k is not card]
                    text = CARDS[name][0].replace('当前可信度+', '当前可信度+12').replace('x2', '×2')
                    self.assertTrue(same_description(text, stored, [stored, *rivals]))
                    self.assertTrue(same_description(rarity+text, stored, [stored, *rivals]))
                    for other in rivals:
                        self.assertFalse(same_description(other['description'], stored, [stored, *rivals]))
                        self.assertFalse(same_description(rarity+other['description'], stored, [stored, *rivals]))

    def test_hand_scores_in_all_modes(self):
        # 传闻和可信度分别手算，未参与计分的牌不触发奇巧。
        for names, cards, blue, red in (
                ('公信之冠', 'AS', 10+11, 1+9*2),
                ('孤行之冠', '9M 9R 4S 2F', 30+18, 2+5+2*4),
                ('孤行之冠', '9M 9R', 30+18, 2+5),
                ('稳定结构', '9M 9R 4S 2F', 30+18, 2+10),
                ('稳定结构', '9M 9R 4S 2F AS', 30+18, 2),
                ('孤行之冠 稳定结构', '9M 9R 4S 2F', 30+18, 25),
                ('群像 上流阶层 加冕', '9M', 10+9+30, 1),
                ('群像 加冕', '9M', 10+9, 1),
                ('群像 首秀 安可', '9M', 10+9*2, 1+6*2),
                ('奇巧之冠 奇数至上', 'AS 9R 7M 5F 3S', 10+(11+31)*2, 1),
                ('奇巧之冠', '9M 9R', 30+(9+31)*2, 2),
                ('奇巧之冠', '8M 8R 7S', 30+16, 2),
                ('众者之冠', '9M 9R 9F', 40+27, 3+12),
                ('众者之冠', '9M 9R 9F 9S', 80+36, 8+12),
                ('众者之冠', '9M 9R 2F 2S', 40+18+4, 2),
                ('镜中之冠', '9M 9R 2F 2S', 40+18+4, 2+10),
                ('镜中之冠', '9M 9R 9F', 40+27, 3),
                ('镜中之冠 众者之冠', '9M 9R 9F 2F 2S', 60+27+4, 6+10+12),
                ('同乐之冠', '9M 7M 5M 4M 2M', 50+27, 6+10),
                ('同乐之冠', '6M 5S 4M 3M 2M', 40+20, 4),
                ('流淌之冠', '6M 5S 4M 3M 2M', 40+20, 4+12),
                ('流淌之冠', '9M 7M 5M 4M 2M', 50+27, 6),
                ('同乐之冠 流淌之冠', '6M 5M 4M 3M 2M', 100+20, 10+10+12),
                ('白银生长', 'AS', 10+11, 1)):
            for mode in ({}, {'offline_eval': True}, {'enhanced': True}):
                with self.subTest(names=names, cards=cards, mode=mode):
                    st = dict(levels={}, knowers=held(*names.split()), **mode)
                    r = advise.evaluate(cards.split(), st)
                    self.assertEqual((r['传闻'], r['可信度'], r['分数']), (blue, red, blue*red))

    def test_all_nine_levels_include_upgrades_to_other_hands(self):
        st = dict(levels={'散证': [20, 3]}, knowers=held('公信之冠'))
        self.assertEqual(advise.evaluate(['AS'], st)['可信度'], 23)
        st['levels']['同族'] = (80, 12)
        self.assertEqual(advise.evaluate(['AS'], st)['可信度'], 3+2*(9+1+2))
        st.update(levels={'散证': None}, knowers=[])
        self.assertEqual(advise.evaluate(['9M', '9R'], st)['可信度'], 2)

    def test_only_buy_when_description_matches_and_never_against_kurati(self):
        s = Strategy()
        s.policy, s.round = CLASSIC_POLICY, '3/14'
        for name, (text, weight, old, wrong) in CARDS.items():
            with self.subTest(name=name):
                s.role = 1
                s.knowers = held('首秀') if name == '群像' else []
                item = offer(name, len(s.knowers))
                self.assertEqual(market.WEIGHTS.get(name), weight)
                self.assertEqual(s.prefer([item]), item)
                self.assertIsNone(s.prefer([replace(item, description=text.replace(old, wrong))]))
                self.assertIsNone(s.prefer([replace(item, description='普通+10可信度')]))
                s.role = 6
                self.assertIsNone(s.prefer([replace(item, description=text+'愉悦：可信度x1.5')]))
        s.role = 1
        item = offer('公信之冠')
        item = replace(item, description='普通'+item.description.replace('x2', ' × 2 '))
        self.assertEqual(s.prefer([item]), item)
        for name in ('互斥集', '好事之徒'):
            self.assertIsNone(s.prefer([replace(item, name=name)]))

    def test_radiate_excludes_both_ways(self):
        s = Strategy()
        s.policy, s.role, s.round = CLASSIC_POLICY, 1, '4/14'
        for name in ('二进之冠', '孤行之冠', '稳定结构', '弃子之冠'):
            item = offer(name, 1) if name in CARDS else replace(
                offer('孤行之冠', 1), name=name, description='每有1张不计分的传闻+20传闻')
            with self.subTest(name=name):
                s.knowers = held('辐射')
                self.assertIsNone(s.prefer([item]))
                s.knowers = held(name)
                self.assertIsNone(s.prefer([replace(item, name='辐射', description='每张打出的传闻都会被计分')]))

    def test_synergy_and_late_weights(self):
        def weight(name, *others, rnd=6, no_face=False, extra=''):
            st = dict(slots=6, cur_round=f'{rnd}/14', knowers=held(*others), no_face=no_face)
            row = market.rate(st, name, CARDS[name][0]+extra if name in CARDS else '')
            return row and row[0]

        self.assertIsNone(weight('群像', '加冕', extra='愉悦：可信度x1.5'))
        for partner in ('上流阶层', '首秀', '安可'):
            self.assertEqual(weight('群像', partner, extra='愉悦：可信度x1.5'), 6+8+6)
        self.assertEqual(weight('奇巧之冠', '奇数至上', no_face=True), 8+4+3)
        for name in ('偶合之冠', '偶数至上', '奇数至上'):
            self.assertEqual(weight(name, no_face=True), weight(name)+3)
        self.assertEqual(weight('同乐之冠', '同盟'), 10+3)
        self.assertEqual(weight('流淌之冠', '跳跃'), 9+3)
        self.assertEqual(weight('白银生长'), 10)
        self.assertEqual(weight('白银生长', rnd=7), 5)
        self.assertEqual(weight('最后一战', '跳跃', '辐射', '特权', '节俭', rnd=9), 12)
        self.assertEqual(weight('最后一战', rnd=6), 10)
        for name in ('苦修', '加冕', '亲与爱', '顺与从'):
            self.assertEqual(weight('最后一战', name, rnd=7), 10)

    def test_lauren_draws_have_no_face_cards(self):
        s = Strategy()
        s.role, s.policy = 3, CLASSIC_POLICY
        with patch.object(strategy, 'plan', wraps=strategy.plan) as plan:
            s.decide('aR 9R 9G 7B 6G 5B 4Y 3G'.split(), 0, 1, 100, {})
        deck = strategy.unseen([], plan.call_args.args[1])
        self.assertEqual({c[0] for c in deck}, set('A23456789T'))


class ValueTests(unittest.TestCase):
    def test_growth_is_average_per_round_on_both_probe_decks(self):
        for name, step in (('孤行之冠', 19.5), ('稳定结构', 3.125)):
            st = dict(knowers=held(name), levels={}, offline_eval=True)
            total = 0
            for no_face in (False, True):
                for hand in es_value.probe_hands(8, 4, 3, 16, no_face):
                    choices = [(cards, advise.evaluate(cards, st)) for cards in rollout.proposals(hand, {name})]
                    cards, best = max(choices, key=lambda pair: pair[1]['分数'])
                    unused = len(cards)-len(best['计分牌'])
                    total += 4*unused if name == '孤行之冠' else 10*(unused == 2)
            self.assertEqual(total/32, step)
            st['knowers'][0]['red'] = 10
            shop = es_value.ValueShop(st, 20, 6, es_value.TARGETS)
            self.assertEqual(shop.project(st, 2)['knowers'][0]['red'], 10+2*step)
            self.assertEqual(st['knowers'][0]['red'], 10)

    def test_income_is_only_valuable_with_future_shops(self):
        st = dict(knowers=[], levels={}, slots=5, max_plays=4, max_disc=3)
        item = dict(name='白银生长', desc=CARDS['白银生长'][0], price=5)
        for rnd, expected in ((6, .28), (13, 0)):
            shop = es_value.ValueShop(st, 20, rnd, es_value.TARGETS)
            kind, slot, _, after, cost, uses = next(shop.candidates([item]))
            _, gain = shop.score_action(shop.value(shop.st), kind, slot, after, cost, uses, [item])
            self.assertAlmostEqual(gain, expected)

    def test_only_valid_replacements_are_valued(self):
        self.assertTrue(CARDS.keys() <= es_value.MODELED)
        st = dict(knowers=held('首秀', '辐射'), slots=2, levels={})
        for card in st['knowers']:
            card.update(fated=False, paid=6)
        shop = es_value.ValueShop(st, 20, 6, es_value.TARGETS)
        items = [dict(name=n, desc=CARDS[n][0], price=5) for n in ('群像', '稳定结构')]
        items.append(dict(name='公信之冠', desc='其他效果', price=5))
        # 卖掉首秀就不能买群像，留下辐射就不能买稳定结构。
        self.assertEqual([row[:3] for row in shop.candidates(items)], [('swap', 0, 1), ('swap', 1, 1)])

    def test_red_rose_keeps_old_sale_rules(self):
        s = Strategy()
        s.role, s.policy, s.round, s.round_shape = 1, ES_POLICY, '8/14', (8, 4, 3)
        s.knowers = held('饱和集', '节俭', '长风之冠')
        for card in s.knowers:
            card.update(fated=False, paid=5, description='已核对的知情者')
        s.knowers[1]['fated'] = True
        item = replace(offer('众者之冠', 3, 3), name='双射之冠', kind='双射之冠',
                       description='打出的传闻包含成对类型，这名知情者获得+8可信度')
        self.assertEqual(s.sell_pair([item]), (item, 2, 2))
        self.assertIsNone(s.sell_pair([replace(offer('公信之冠', 3, 3), description='其他效果')]))
        s.knowers[2]['fated'] = True
        self.assertIsNone(s.sell_pair([item]))
