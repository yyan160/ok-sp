"""每日送礼的规则。"""
import unittest

from src.daily_flow.modules import gift_plan as rules
from src.daily_flow.modules.gift_plan import BEST, CHEAP, Good, alike, budget, purchase, settings, who

GOODS = [Good('永生花束', 10000), Good('大耳兔奶糖', 2000), Good('魔术扑克', 2000)]


class PurchaseTests(unittest.TestCase):
    def buy(self, need, money, order=BEST, goods=GOODS, liked=('永生花束', '大耳兔奶糖')):
        return [(good.name, n) for good, n in purchase(liked, goods, need, money, order)]

    def test_enough_money_buys_by_order(self):
        self.assertEqual(self.buy(3, 99999), [('永生花束', 3)])
        self.assertEqual(self.buy(3, 99999, CHEAP), [('大耳兔奶糖', 3)])

    def test_short_of_money_fills_the_count_first(self):
        self.assertEqual(self.buy(3, 14000), [('永生花束', 1), ('大耳兔奶糖', 2)])
        self.assertEqual(self.buy(3, 10000), [('大耳兔奶糖', 3)])
        self.assertEqual(self.buy(3, 2500), [('大耳兔奶糖', 1)])
        self.assertEqual(self.buy(3, 1999), [])

    def test_never_buys_what_was_not_asked_for(self):
        self.assertEqual(self.buy(0, 99999), [])
        self.assertEqual(self.buy(3, 99999, liked=('没卖的礼物',)), [])
        self.assertEqual(self.buy(3, 99999, goods=[Good('永生花束', 0)]), [])

    def test_one_misread_character_still_matches(self):
        self.assertEqual(self.buy(1, 99999, liked=('永生花東',)), [('永生花束', 1)])
        self.assertTrue(alike('科学前沿合订本', '合订科学前沿'))
        self.assertFalse(alike('观赏型液银生物', '袖珍液银卡尺'))

    def test_budget_keeps_the_reserve_and_the_limit(self):
        self.assertEqual(budget(50000, 0, 0), 50000)
        self.assertEqual(budget(50000, 45000, 0), 5000)
        self.assertEqual(budget(50000, 60000, 0), 0)
        self.assertEqual(budget(50000, 0, 20000, 12000), 8000)
        self.assertEqual(budget(50000, 0, 20000, 30000), 0)


class NameTests(unittest.TestCase):
    def test_known_names_survive_noise(self):
        for text, name in (('丝阿芙', '阿芙'), ('蓝舌。', '蓝舌'), ('咯瞪队长', '咯噔队长'), ('新来的人', '新来的人'), ('·', None)):
            self.assertEqual(who(text), name)

    def test_names_are_told_apart(self):
        for name in rules.NAMES:
            self.assertEqual([other for other in rules.NAMES if other in name or alike(other, name)], [name])


class SettingsTests(unittest.TestCase):
    def test_defaults_need_no_care(self):
        plan = settings({})
        self.assertEqual((plan.people, plan.each, plan.buy, plan.order, plan.reserve, plan.limit), (1, 3, True, BEST, 0, 0))
        self.assertEqual((plan.only, plan.skip, plan.any_gift), ((), (), False))
        self.assertIs(rules.DEFAULTS[rules.ENABLED], False)

    def test_bad_values_are_refused(self):
        for config in ({rules.PEOPLE: 0}, {rules.PEOPLE: 5}, {rules.EACH: 4}, {rules.EACH: True}, {rules.ANY: 1},
                       {rules.BUY: None}, {rules.ORDER: '随便'}, {rules.RESERVE: -1}, {rules.LIMIT: 1.5},
                       {rules.ONLY: '阿芙'}, {rules.SKIP: [1]}):
            self.assertIsNone(settings(config), config)

    def test_every_option_has_a_default_and_a_description(self):
        self.assertEqual(set(rules.DEFAULTS), set(rules.DESCRIPTIONS))
        shown = [key for spec in rules.CONFIG_TYPE.values() for keys in spec.get('sub_configs', {}).values() for key in keys]
        self.assertEqual(sorted([*shown, rules.ENABLED]), sorted(rules.DEFAULTS))


if __name__ == '__main__':
    unittest.main()
