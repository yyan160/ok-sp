"""咖啡、速清与红藤共用真实行程预算，画面、点击和待核记录使用替身。"""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import reward_budget
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import coffee_reward as coffee, vine_reward as vine


def preview(shares, balance=80):
    return vine.Reward('ready', '竞秘胜利', balance, 300, (1300, 990), shares, 3,
                       (795, 524) if shares > 1 else None)


class SharedActivityTests(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(config={'领取次数': 3}, sleep=Mock(), info_set=Mock())
        self.journal = Mock(spec=ActionJournal)
        self.journal.coffee_reward.return_value = self.journal
        self.journal.begin.side_effect = ['first', 'second']
        self.clicks = []
        self.configure(32, 0)

    def configure(self, limit, reserve):
        config = {reward_budget.ENABLED: True, reward_budget.TRIP_LIMIT: limit, reward_budget.TRIP_RESERVE: reserve}
        owner = SimpleNamespace(config=config, shared_budget=reward_budget.SharedBudget.start(config))
        self.task.within = owner
        self.shared = owner.shared_budget.idle_trip

    def claim(self, module, frames, authorized):
        def click(action, point, guard):
            guard()
            self.clicks.append(action)
            if action != 'vine_minus':
                self.assertTrue(self.shared.pending)

        native = SimpleNamespace(click_client=click)
        return module.claim_once(self.task, native, Mock(spec=['assert_valid']), self.journal, Mock(side_effect=frames),
                                 Mock(), authorized)

    def coffee_claim(self, price=20, after=80):
        ready = coffee.Reward('ready', 100, 300, price, (1298, 990), 0)
        paid = coffee.Reward('paid', after, 300, 0, None, price * 1000)
        return self.claim(coffee, [ready]*3 + [paid]*26, 20)

    def test_high_balance_is_saved_as_points_and_resumed(self):
        before = coffee.Reward('ready', 405, 350, 20, (1298, 990), 0)
        after = coffee.Reward('paid', 385, 350, 0, None, 20000)
        self.assertEqual(self.claim(coffee, [before]*3 + [after]*2, 20), 20)
        saved = self.shared.snapshot()
        self.assertEqual(saved['entries'], [['first', 20, 405, 385]])
        resumed = reward_budget.ResourceBudget.resume(saved)
        self.assertEqual((resumed.remaining, resumed.balance), (12, 385))

    def test_idle_then_vine_reduces_to_two_whole_shares_and_stops(self):
        self.task.idle_clear = True
        self.task.config = {'消耗模式': '部分', '部分领取次数': 1}
        self.assertEqual(self.coffee_claim(), 20)
        self.task.config = {'领取次数': 3}
        paid = vine.Reward('paid', '竞秘胜利', 70, 300, shares=2)
        self.assertEqual(self.claim(vine, [preview(3)]*3 + [preview(2)]*2 + [paid]*2, 15), 10)
        self.assertEqual(self.shared.spent, 30)
        blocked = self.claim(vine, [preview(3, 70)]*3, 15)
        self.assertFalse(blocked)
        self.assertIn(self.shared.blocked(5, balance=70, authorized=15), blocked.text)
        self.assertEqual(self.journal.begin.call_count, 2)
        self.assertEqual(self.clicks, ['coffee_claim', 'vine_minus', 'vine_claim'])

    def test_coffee_uses_visible_price_and_reserve(self):
        self.configure(20, 94)
        blocked = self.coffee_claim(15)
        self.assertFalse(blocked)
        self.assertIn(self.shared.blocked(15, balance=100, authorized=20), blocked.text)
        self.journal.begin.assert_not_called()
        self.assertEqual(self.coffee_claim(6, 94), 6)
        self.assertEqual(self.shared.spent, 6)

    def test_refused_binding_keeps_record_without_clicking(self):
        with patch.object(self.shared, 'begin', return_value=False), self.assertRaises(RuntimeError):
            self.coffee_claim()
        self.journal.mark_uncertain.assert_called_once()
        self.journal.confirm.assert_not_called()
        self.assertEqual(self.clicks, [])

    def test_changed_settings_after_journal_prevent_input(self):
        def change_limit(plan):
            self.task.within.config[reward_budget.TRIP_LIMIT] = 0
            return 'first'

        self.journal.begin.side_effect = change_limit
        with self.assertRaises(vine.RewardUncertain):
            self.claim(vine, [preview(1)]*3, 5)
        self.assertEqual(self.shared.pending, 'first')
        self.journal.mark_uncertain.assert_called_once()
        self.assertEqual(self.clicks, [])

    def test_unverified_coffee_locks_vine(self):
        with self.assertRaises(RuntimeError):
            self.coffee_claim(after=81)
        self.assertFalse(self.claim(vine, [preview(3)]*3, 15))
        self.assertEqual(self.shared.pending, 'first')
        self.assertEqual(self.shared.spent, 0)
        self.journal.begin.assert_called_once()
        self.journal.confirm.assert_not_called()
        self.assertEqual(self.clicks, ['coffee_claim'])

    def test_vine_regeneration_is_not_an_exact_balance_change(self):
        paid = vine.Reward('paid', '竞秘胜利', 76, 300)
        with self.assertRaises(vine.RewardUncertain):
            self.claim(vine, [preview(1)]*3 + [paid]*2, 5)
        self.assertEqual(self.shared.pending, 'first')
        self.journal.confirm.assert_not_called()
        self.journal.mark_uncertain.assert_called_once()
        self.assertEqual(self.clicks, ['vine_claim'])

    def test_vine_unread_amount_cannot_hide_a_cap_change(self):
        paid = vine.Reward('paid', '竞秘胜利', 70, 350, shares=0)
        with self.assertRaises(vine.RewardUncertain):
            self.claim(vine, [preview(2)]*3 + [paid]*vine.UNREAD_FRAMES, 10)
        self.assertEqual(self.shared.spent, 0)
        self.assertTrue(self.shared.pending)
        self.journal.mark_uncertain.assert_called_once()

    def test_vine_unread_amount_charges_only_after_verified_balance(self):
        paid = vine.Reward('paid', '竞秘胜利', 70, 300, shares=0)
        result = self.claim(vine, [preview(2)]*3 + [paid]*vine.UNREAD_FRAMES, 10)
        self.assertEqual(result.reason, 'amount_unread')
        self.assertEqual(self.shared.spent, 10)
        self.journal.confirm.assert_called_once()


class ActivityTapPhysicalKeyTests(unittest.TestCase):
    """前台并发点按只查自己的键会漏掉交叉组合；后台 PostMessage 约定保持不变。"""

    TAP_VKS = {'f': 70, '1': 49, '2': 50, '3': 51}
    HELD_VKS = (70, 49, 50, 51, 1, 2, 4)

    def live(self, *, background=False, calls=None):
        import src.estate_live as live_module
        from src.estate_live import LiveInput

        calls = [] if calls is None else calls
        device = SimpleNamespace(press=lambda code: calls.append(('press', code)),
                                 release=lambda code: calls.append(('release', code)))
        driver = object.__new__(LiveInput)
        driver.acting = False
        driver.is_background = background
        driver._post = object() if background else None
        driver._key_controller = lambda key: (device, key)
        driver.check = lambda: calls.append(('check', None))
        return live_module, LiveInput, driver, calls

    def test_live_tap_refuses_every_held_auto_or_mouse_key_before_press(self):
        # 自动点 f/1/2/3 时，物理按住 F/1/2/3 或鼠标左/右/中键的任意一个都必须拒绝。
        for key in self.TAP_VKS:
            for held_vk in self.HELD_VKS:
                with self.subTest(key=key, held_vk=held_vk):
                    live_module, LiveInput, driver, calls = self.live()
                    with patch.object(live_module.win32api, 'GetAsyncKeyState',
                                      side_effect=lambda vk: 0x8000 if vk == held_vk else 0):
                        with self.assertRaisesRegex(RuntimeError, '手动按键'):
                            LiveInput.activity_tap_during_hold(
                                driver, key, lambda: calls.append(('guard',)))
                    self.assertEqual(calls.count(('guard',)), 1)
                    self.assertEqual([x for x in calls if x[0] in ('press', 'release')], [])
                    self.assertNotIn(('check', None), calls)

    def test_live_tap_does_not_self_trigger_on_own_auto_key_or_held_w_shift(self):
        for key, tap_vk in self.TAP_VKS.items():
            with self.subTest(key=key):
                calls = []
                # 本模块长按的 W+Shift 不算人工输入；按下后自己的自动键也会被系统报告。
                active = {87, 16}
                live_module, LiveInput, driver, calls = self.live(calls=calls)
                device = SimpleNamespace(
                    press=lambda code: (calls.append(('press', code)), active.add(tap_vk)),
                    release=lambda code: (active.discard(tap_vk), calls.append(('release', code))))
                driver._key_controller = lambda code: (device, code)

                owner = threading.current_thread()

                def key_state(vk):
                    if threading.current_thread() is not owner:
                        # 其它测试遗留的窗口恢复/F10 轮询线程也会读同一块全局键表，
                        # 不计入本测试线程的按下前物理键复核断言。
                        return 0x8000 if vk in active else 0
                    calls.append(('key_state', vk))
                    return 0x8000 if vk in active else 0

                with patch.object(live_module.win32api, 'GetAsyncKeyState', side_effect=key_state):
                    LiveInput.activity_tap_during_hold(
                        driver, key, lambda: calls.append(('guard',)))
                self.assertEqual([x for x in calls if x[0] in ('press', 'release')],
                                 [('press', key), ('release', key)])
                self.assertIn(('check', None), calls)
                queried = [i for i, x in enumerate(calls) if x[0] == 'key_state']
                self.assertTrue(queried)
                self.assertLess(max(queried), calls.index(('press', key)))

    def test_background_post_tap_keeps_existing_contract_without_physical_check(self):
        live_module, LiveInput, driver, calls = self.live(background=True)
        owner = threading.current_thread()
        reads = []

        def physical_read(vk):
            # 同一进程里其它测试留下的窗口恢复/F10 轮询线程也会读这块全局键表；
            # 它们不属于本测试的输入路径，放行即可，不混入本驱动的物理键断言。
            if threading.current_thread() is not owner:
                return 0
            reads.append(vk)
            raise AssertionError(f'后台 PostMessage 点按不应读取物理按键：{vk}')

        with patch.object(live_module.win32api, 'GetAsyncKeyState', side_effect=physical_read):
            LiveInput.activity_tap_during_hold(
                driver, 'f', lambda: calls.append(('guard',)))
        self.assertEqual(reads, [])
        self.assertEqual([x for x in calls if x[0] in ('press', 'release')],
                         [('press', 'f'), ('release', 'f')])
        self.assertNotIn(('check', None), calls)
