"""速清空闲行程：五杯一轮、退出领奖与余额不足 20 的收尾。不连接游戏。"""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.idle_balance import Balance
from src.daily_flow.modules import coffee, coffee_business, coffee_idle, coffee_reward


def cup_states(rounds=1):
    states = []
    for _ in range(rounds):
        states += [{'page': page} for page in ('beans', 'extras', 'brew', 'foam')] * 5
        states += [{'page': 'beans'}]
        paid = {'page': 'result', 'layout': 'three', 'won': True, 'again': (1298, 990), 'exit': None}
        paid_done = {'page': 'result', 'layout': 'paid', 'won': True, 'again': (1214, 990), 'exit': (705, 990)}
        states += [paid, dict(paid), paid_done, dict(paid_done)]
    return states


class IncomeReadingTest(TestCase):
    def test_wide_gap_inside_eleven_is_not_the_edge_of_the_icon(self):
        frame, boxes = np.zeros((1080, 1920, 3), np.uint8), []
        for left, right in ((1730, 1767), (1791, 1795), (1813, 1835), (1840, 1862)):  # 图标、1、15、8
            frame[48:74, left:right] = 240
        with patch.object(coffee_idle, 'read_region_words', lambda f, t, *box: boxes.append(box) or ('1158',)):
            self.assertEqual(coffee_idle._income(frame, None), 1158)
        self.assertLess(boxes[0][0], 1791)
        self.assertGreater(boxes[0][0], 1767)


class IdlePlayerTest(TestCase):
    def setUp(self):
        amounts = iter((60, 180, 360, 600, 1000))
        self.enterContext(patch.object(coffee_idle, '_income', lambda *_: next(amounts)))

    def test_counts_exactly_five_cups_then_escapes(self):
        p = coffee_idle.IdlePlayer()
        states = cup_states(1)
        seq = iter(states)
        task, hit = NS(), Mock()
        with patch.object(coffee.Player, 'step', side_effect=lambda *a: next(seq)):
            outcome = None
            for _ in range(40):
                outcome = p.step(None, task, hit)
                if outcome.get('page') == 'idle_escape':
                    break
        self.assertEqual(outcome['page'], 'idle_escape')
        self.assertEqual(p.cups_completed, 5)
        self.assertEqual(p.ending, 'escape')

    def test_four_cups_do_not_escape(self):
        p = coffee_idle.IdlePlayer()
        seq = iter([{'page': page} for page in ('beans', 'extras', 'brew', 'foam')] * 4 + [{'page': 'beans'}])
        task, hit = NS(), Mock()
        with patch.object(coffee.Player, 'step', side_effect=lambda *a: next(seq)):
            for _ in range(17):
                state = p.step(None, task, hit)
                self.assertNotEqual(state['page'], 'idle_escape')
        self.assertEqual(p.cups_completed, 4)
        self.assertIsNone(p.ending)

    def test_cups_without_foam_stage_are_still_counted(self):
        """实机有些订单没有奶泡步骤，中间还夹着 unknown/transition。"""
        p = coffee_idle.IdlePlayer()
        stages = []
        for index in range(5):
            stages += [{'page': 'beans'}, {'page': 'unknown'}, {'page': 'extras'},
                       {'page': 'transition'}, {'page': 'brew'}, {'page': 'unknown'}]
            if index % 2 == 0:
                stages += [{'page': 'foam'}, {'page': 'unknown'}]
        stages += [{'page': 'transition'}, {'page': 'beans'}]
        seq = iter(stages)
        task, hit = NS(), Mock()
        with patch.object(coffee.Player, 'step', side_effect=lambda *a: next(seq)):
            for _ in range(len(stages)):
                state = p.step(None, task, hit)
                if state.get('page') == 'idle_escape':
                    break
        self.assertEqual(state['page'], 'idle_escape')
        self.assertEqual(p.cups_completed, 5)

    def test_exit_transitions_and_pause_detection(self):
        p = coffee_idle.IdlePlayer()
        p.ending = 'escape'
        self.assertEqual(p.step(None, None, None)['page'], 'transition')
        p.escape_sent()
        task = NS()
        def end_step(frame, task_, phase):
            if phase == 'pause':
                return {'page': 'leave', 'click': (191, 985)}
            return {'page': 'end', 'click': (1131, 640)} if p.leave_clicks >= 2 else {'page': 'transition'}

        with patch.object(coffee_business, 'end_step', side_effect=end_step) as end:
            state = p.step(None, task, None)
            self.assertEqual(state['page'], 'idle_leave')
            self.assertEqual(end.call_args.args, (None, task, 'pause'))
            p.after_click(state, task)
            self.assertEqual(p.ending, 'pause')
            self.assertEqual(p.leave_clicks, 1)
            # 第一次点击被淡入动画吞掉时，下一帧仍是暂停菜单；此时要允许再次点击。
            state = p.step(None, task, None)
            self.assertEqual(state['page'], 'idle_leave')
            p.after_click(state, task)
            self.assertEqual(p.leave_clicks, 2)
            self.assertIn('重试 2/4', state.get('label', ''))
            # 确认框出现后只接受确认控件，不再把底下的暂停菜单点一遍。
            state = p.step(None, task, None)
            self.assertEqual(state['page'], 'idle_confirm')
            self.assertEqual(end.call_args.args, (None, task, 'leave'))
            p.after_click(state, task)
            self.assertEqual(p.ending, 'reward')

    def test_error_box_leaves_pause_button_visible_but_blocks_exit(self):
        player = coffee_idle.IdlePlayer()
        player.ending = 'pause'
        frame = np.zeros((1080, 1920, 3), np.uint8)
        task = NS(ocr=lambda **kwargs: [NS(name='退出经营')])
        frame[390:724, 540:1290] = 245
        self.assertNotIn('click', player.step(frame, task, None))
        frame[390:724, 540:1290] = 0
        self.assertEqual(player.step(frame, task, None)['page'], 'idle_leave')

    def test_exit_click_retry_has_a_limit_and_keeps_waiting_for_dialog(self):
        p = coffee_idle.IdlePlayer()
        p.ending = 'escape'
        p.escape_sent()
        task = NS()
        with patch.object(coffee_business, 'end_step', side_effect=lambda frame, task_, phase:
                          {'page': 'leave', 'click': (191, 985)} if phase == 'pause' else
                          {'page': 'transition'}):
            for _ in range(coffee_idle.MAX_LEAVE_CLICKS):
                state = p.step(None, task, None)
                self.assertEqual(state['page'], 'idle_leave')
                p.after_click(state, task)
            self.assertEqual(p.ending, 'confirm')
            self.assertEqual(p.step(None, task, None)['page'], 'transition')
            # 即使已经停止重试，确认框若随后出现仍可继续，不重复点退出经营。
            with patch.object(coffee_business, 'end_step', return_value={'page': 'end', 'click': (1131, 640)}):
                self.assertEqual(p.step(None, task, None)['page'], 'idle_confirm')

    def test_forces_theory_stage_instead_of_another_selected_stage(self):
        p = coffee_idle.IdlePlayer()
        wanted = {'page': 'select', 'click': (230, 462), 'label': '选择理论与实践', 'level': 6}
        with patch.object(coffee.Player, 'step', return_value={'page': 'list', 'click': (1, 1), 'level': 3}), \
             patch.object(coffee_business, 'business', return_value=wanted) as business:
            self.assertEqual(p.step(None, NS(), Mock()), wanted)
            self.assertEqual(business.call_args.args[3], coffee_business.DAILY)

    def test_brew_uses_fast_short_space_tap_without_precise_target(self):
        p = coffee_idle.IdlePlayer()
        precise = {'page': 'brew', 'keys': ('space',), 'seconds': .95, 'target_y': 449}
        with patch.object(coffee.Player, 'step', return_value=precise):
            state = p.step(None, NS(), Mock())
        self.assertEqual(state['page'], 'brew')
        self.assertEqual(state['keys'], ('space',))
        self.assertEqual(state['seconds'], coffee_idle.FAST_TAP_SECONDS)
        self.assertNotIn('target_y', state)

    def test_confirm_dialog_accepts_decoration_read_as_first_ocr_word(self):
        def read(frame, task, x, y, r, b):
            return {
                (550, 300): ('EESIVE8OALADEDONFAINS', '结束经营', '是否结束当前的日常营业关卡?'),
                (697, 604): ('取消',),
                (1040, 604): ('确认',),
            }[(x, y)]
        with patch.object(coffee_business, '_read', side_effect=read):
            state = coffee_business.end_step(None, NS(), 'leave')
        self.assertEqual(state, {'page': 'end', 'click': (1131, 640), 'label': '确认结束经营'})


class IncomeTest(TestCase):
    def setUp(self):
        self.player = coffee_idle.IdlePlayer()
        self.reads = []
        self.task = NS(info_set=Mock(), ocr=self.ocr)
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[44:78, 1741:1788] = 240
        self.frame[47:74, 1807:1863] = 240

    def ocr(self, frame, **kwargs):
        self.reads.append(self.amount)
        self.assertLess(frame.shape[1], 240)
        return [] if self.amount is None else [NS(name=str(self.amount))]

    def step(self, page, amount=None, cards=()):
        self.amount = amount
        state = {'page': page, 'cards': cards}
        with patch.object(coffee.Player, 'step', lambda *args: state):
            return self.player.step(self.frame.copy(), self.task, lambda *args: None)['page']

    def test_spoiled_third_cup_and_fourth_delivery(self):
        self.step('beans', 0)
        for page, amount, cups in (('brew', 60, 1), ('brew', 180, 2), ('extras', 180, 2),
                                   ('brew', 360, 3), ('foam', 600, 4)):
            self.step(page)
            self.assertEqual(self.step('beans', amount), 'beans')
            self.assertEqual(self.player.cups_completed, cups)
            self.step('beans', amount)
        self.assertEqual(self.reads, [60, 180, 180, 360, 600])
        self.task.info_set.assert_any_call('已完成杯数', '3/5（营收 360）')

    def test_waits_for_goal_after_five_deliveries(self):
        for amount in (40, 100, 200, 400, 600, 999):
            self.step('brew')
            self.assertEqual(self.step('beans', amount), 'beans')
        self.step('extras')
        self.assertEqual(self.step('beans', '1,000'), 'idle_escape')
        self.assertEqual(self.player.cups_completed, 7)

    def test_eight_cup_limit(self):
        for cup in range(1, 9):
            self.step('foam')
            self.assertEqual(self.step('beans', cup * 100), 'beans' if cup < 8 else 'idle_escape')

    def test_two_misses_need_brew_or_foam_and_do_not_prove_goal(self):
        self.player.cups_completed = 4
        for page, cups in (('extras', 4), ('brew', 5), ('foam', 6)):
            self.step(page)
            self.step('unknown')
            self.assertEqual(self.step('beans', '6,00'), 'transition')
            self.assertEqual(self.step('beans'), 'beans')
            self.assertEqual(self.player.cups_completed, cups)
            self.step('beans')
        self.assertEqual(len(self.reads), 6)

    def test_new_frame_can_correct_a_miss(self):
        self.step('brew')
        self.step('beans', 60)
        self.step('brew')
        self.assertEqual(self.step('beans'), 'transition')
        self.step('beans', 60)
        self.assertEqual(self.player.cups_completed, 1)

    def test_lower_reading_does_not_make_old_income_count_twice(self):
        for amount in (180, 80, 180):
            self.step('brew')
            self.step('beans', amount)
        self.assertEqual(self.player.cups_completed, 1)

    def test_spoiled_order_gets_its_own_first_press(self):
        def next_step():
            state = {'page': 'beans', 'label': '下一步', 'cards': ('wine', 'nut')}
            with patch.object(coffee.Player, 'step', lambda *_: state):
                return self.player.step(self.frame, self.task, None)

        next_step()
        self.step('extras')
        self.step('beans', 0, ('wine', 'nut'))
        self.assertIn('keys', next_step())
        self.task.info_set.assert_any_call('咖啡速清操作', '咖啡豆与杯型·下一步短按空格 1/2')
        self.assertEqual(self.player.cups_completed, 0)

    def test_new_order_after_transition_when_intermediate_pages_were_missed(self):
        self.step('beans', 0, ('fruit',))
        self.step('transition')
        self.step('unknown')
        self.step('beans', 60, ('fruit', 'medium'))
        self.assertEqual(self.player.cups_completed, 1)

    def test_error_box_on_beans_is_not_a_cup_transition(self):
        self.step('beans', 0, ('fruit', '?'))
        self.frame[390:724, 540:1290] = 245
        self.frame[337:352, 1446:1471] = 220
        self.frame[211:239, 1535:1563] = 245
        self.frame[974:1003, 1644:1721] = 220
        marks = {'coffee_beans': (1485, 162), 'coffee_cups': (1484, 380),
                 'coffee_fruit': (204, 273), 'coffee_next': (1668, 988)}

        def hit(name, *args, **kwargs):
            return marks.get(name)

        for _ in range(3):
            state = self.player.step(self.frame, self.task, hit)
            self.assertEqual(state, {'page': 'unknown'})
            self.assertEqual(self.player.cups_completed, 0)
        self.frame[390:724, 540:1290] = 0
        self.amount = 60
        self.assertEqual(self.player.step(self.frame, self.task, hit)['keys'], ('space',))
        self.assertEqual(self.player.cups_completed, 0)
        self.assertEqual(self.reads, [])

    def test_finish_rereading_even_if_the_card_was_unclear(self):
        self.step('beans', 0, ('wine', 'nut'))
        self.step('transition')
        self.step('beans', None, ('wine', '?'))
        self.step('beans', 0, ('wine', 'nut'))
        self.assertEqual(self.reads, [None, 0])
        self.assertEqual(self.player.cups_completed, 0)


class IdleTaskFlowTest(TestCase):
    def run_idle(self, energy, rounds, first_leave_click_fails=False, partial=None):
        from src.daily_flow.activities import run_activity

        task = NS(config={'总超时（秒）': 60, '领取次数': 15}, idle_clear=True,
                  max_claims=15, sleep=Mock(), info_set=Mock())
        if partial is not None:
            task.config.update({'消耗模式': '部分', '部分领取次数': partial})
        win = NS(hwnd=1)
        task.executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
        def button(**kwargs):
            done = task._energy < 20 or (partial and energy - task._energy == partial * 20)
            return [NS(name='退出' if done else '重新挑战')]

        task.ocr = Mock(side_effect=button)
        frames = cup_states(rounds)
        index = [0]
        frame = np.zeros((1080, 1920, 3), np.uint8)

        def next_frame():
            task.executor._last_frame_time += 1
            return frame.copy()

        task.next_frame = next_frame
        task._energy = energy

        def claim(task_, *args):
            task_._coffee_last_energy = Balance(task_._energy - coffee_reward.COST, 300)
            task_._energy -= coffee_reward.COST
            return coffee_reward.COST

        def reward_read(frame, task_, hit):
            return coffee_reward.Reward('ready', task_._energy, 300, coffee_reward.COST, (1298, 990), 0)

        native = NS(hwnd_window=win, target=1, size=(1920, 1080), point=None,
                    check=Mock(), click_client=Mock(), send_reward_esc=Mock(), activity_keys=Mock())
        task._native = native

        def fake_step(player, frame, task_, hit):
            if type(player) is coffee.Player:
                return {'page': 'list'}
            if index[0] >= len(frames):
                raise AssertionError('超出行程帧序列')
            state = frames[index[0]]
            index[0] += 1
            return state

        def end_step(frame, task_, phase):
            if phase == 'pause':
                return {'page': 'leave', 'click': (191, 985)}
            if phase == 'workshop':
                return {'page': 'workshop_exit', 'click': (1131, 640)}
            if phase == 'leave':
                if first_leave_click_fails and native.click_client.call_count < 2:
                    return {'page': 'transition'}
                return {'page': 'end', 'click': (1131, 640)}
            return {'page': 'transition'}

        amounts = iter([60, 180, 360, 600, 1000] * rounds)
        with patch.object(coffee.Player, 'step', fake_step), \
             patch.object(coffee_idle, '_income', lambda *_: next(amounts)), \
             patch.object(coffee_business, 'end_step', side_effect=end_step), \
             patch('src.daily_flow.activities.unique_hit', return_value=None), \
             patch.object(coffee_reward, 'balance', side_effect=lambda *a: Balance(task._energy, 300)), \
             patch.object(coffee_idle, 'skip_point', return_value=(622, 990)), \
             patch.object(coffee_reward, 'read_reward', reward_read), \
             patch.object(coffee_reward, 'claim_once', side_effect=claim):
            status = run_activity(task, native, NS(assert_valid=Mock()), NS(assert_clear=Mock()),
                                  'coffee', coffee_idle.IdlePlayer, ())
        return status, native, task

    def test_five_cups_then_exit_and_final_exit(self):
        status, native, task = self.run_idle(31, 1)
        task.info_set.assert_any_call('当前操作', '已完成 5 杯，退出经营')
        labels = [call.args[0] for call in native.click_client.call_args_list]
        self.assertEqual(labels, ['activity_idle_leave', 'activity_idle_confirm', 'activity_result', 'activity_workshop_exit'])
        self.assertEqual(native.click_client.call_args_list[-2].args[1], (705, 990))
        self.assertEqual(native.send_reward_esc.call_count, 2)
        self.assertIn('已核验领取 1/15', status)
        self.assertIn('11/300', status)
        self.assertEqual(task._energy, 11)

    def test_first_swallowed_leave_click_is_dispatched_again(self):
        status, native, task = self.run_idle(31, 1, first_leave_click_fails=True)
        labels = [call.args[0] for call in native.click_client.call_args_list]
        self.assertEqual(labels, ['activity_idle_leave', 'activity_idle_leave',
                                  'activity_idle_confirm', 'activity_result', 'activity_workshop_exit'])
        self.assertIn('已核验领取 1/15', status)
        self.assertEqual(task._energy, 11)

    def test_rechallenges_until_energy_below_twenty(self):
        status, native, task = self.run_idle(51, 2)
        labels = [call.args[0] for call in native.click_client.call_args_list]
        self.assertEqual(labels, ['activity_idle_leave', 'activity_idle_confirm', 'activity_result',
                                  'activity_idle_leave', 'activity_idle_confirm', 'activity_result', 'activity_workshop_exit'])
        self.assertEqual(native.click_client.call_args_list[2].args[1], (1214, 990))
        self.assertEqual(native.click_client.call_args_list[-2].args[1], (705, 990))
        self.assertEqual(native.send_reward_esc.call_count, 3)
        self.assertIn('已核验领取 2/15', status)
        self.assertIn('11/300', status)
        self.assertEqual(task._energy, 11)


    def test_partial_stops_with_energy_left(self):
        status, native, task = self.run_idle(191, 2, partial=2)
        self.assertIn('已核验领取 2/2', status)
        self.assertIn('已点击「退出」', status)
        self.assertEqual(task._energy, 151)
        self.assertEqual(native.send_reward_esc.call_count, 3)

    def test_low_balance_skips_without_claim(self):
        for energy in (0, 19):
            status, native, task = self.run_idle(energy, 1)
            self.assertIn('已核验领取 0/15', status)
            self.assertIn('已点击「退出」', status)
            self.assertEqual(task._energy, energy)
            self.assertEqual(native.click_client.call_args_list[-2].args[1], (622, 990))
            self.assertEqual(native.send_reward_esc.call_count, 2)

    def test_exact_cost_is_claimed(self):
        status, _, task = self.run_idle(20, 1)
        self.assertIn('已核验领取 1/15', status)
        self.assertEqual(task._energy, 0)

    def test_skip_requires_balance_and_exact_button(self):
        hit = Mock(return_value=(622, 990))
        with patch.object(coffee_reward, 'result_view', return_value={'layout': 'three'}), \
             patch.object(coffee_reward, 'balance', return_value=Balance(19, 350)), \
             patch.object(coffee_idle, 'read_region_words', return_value=('跳过并退出',)) as words:
            self.assertEqual(coffee_idle.skip_point(None, None, hit, Balance(19, 350)), (622, 990))
            self.assertIsNone(coffee_idle.skip_point(None, None, hit, Balance(18, 350)))
            self.assertIsNone(coffee_idle.skip_point(None, None, hit, Balance(19, 300)))
            self.assertTrue(coffee_idle._same_balance(Balance(406, 350), Balance(405, 350), True))
            self.assertFalse(coffee_idle._same_balance(Balance(406, 300), Balance(405, 350), True))
            self.assertIsNone(coffee_idle.skip_point(None, None, hit, Balance(20, 350)))
            words.return_value = ('领取奖励',)
            self.assertIsNone(coffee_idle.skip_point(None, None, hit, Balance(19, 350)))

    def test_workshop_exit_requires_its_own_prompt_and_buttons(self):
        dialog = [('装饰', '结束经营'), ('是否退出咖啡工坊?',), ('返回',), ('退出',)]
        with patch.object(coffee_business, '_read', side_effect=dialog):
            state = coffee_business.end_step(None, NS(), 'workshop')
            self.assertEqual(state['page'], 'workshop_exit')
            self.assertEqual(state['click'], (1131, 640))
        for index, word in enumerate(('提示', '是否结束当前的日常营业关卡?', '取消', '确认')):
            wrong = dialog.copy()
            wrong[index] = (word,)
            with self.subTest(word=word), patch.object(coffee_business, '_read', side_effect=wrong):
                self.assertNotIn('click', coffee_business.end_step(None, NS(), 'workshop'))

    def test_unknown_list_or_dialog_stops_without_confirming(self):
        for page in ('unknown', 'list'):
            task, native = Mock(), Mock(point=None)
            with patch.object(coffee.Player, 'step', return_value={'page': page}), \
                 patch.object(coffee_business, 'end_step', return_value={'page': 'transition'}):
                result = coffee_idle.finish(task, native, NS(assert_clear=Mock()), Mock(), lambda f: lambda *a: None, Mock())
            self.assertIn('未确认', result)
            self.assertEqual(native.send_reward_esc.call_count, int(page == 'list'))
            native.click_client.assert_not_called()


class ClaimBudgetTest(TestCase):
    def test_partial_authorization(self):
        from src.daily_flow.reward_budget import idle_limit
        self.assertEqual(idle_limit({'领取次数': 15}), 15)
        for value in (True, 0, 16, -1, '2', None):
            self.assertEqual(idle_limit({'消耗模式': '部分', '部分领取次数': value}), 0)
        self.assertEqual(idle_limit({'消耗模式': '错误'}), 0)
        self.assertEqual(idle_limit({'消耗模式': '部分', '部分领取次数': 2}), 2)


    def test_partial_rejects_excess_budget_before_input(self):
        task = NS(config={'消耗模式': '部分', '部分领取次数': 1}, idle_clear=True, max_claims=15)
        native = Mock()
        self.assertEqual(coffee_reward.claim_once(task, native, None, None, None, None, 40), 0)
        native.click_client.assert_not_called()

    def test_skip_rechecks_after_hover(self):
        native = NS(point=(618, 990), send_reward_esc=Mock())
        native.click_client = lambda action, point, guard: guard()
        with patch.object(coffee_idle, 'skip_point', side_effect=[(618, 990), (618, 990), None]):
            with self.assertRaisesRegex(RuntimeError, '停止点击'):
                coffee_idle.finish(Mock(), native, NS(assert_clear=Mock()), Mock(), Mock(), Mock(), skip_energy=Balance(19, 350))
        native.send_reward_esc.assert_not_called()

    def test_idle_task_only_allows_fifteen_claims(self):
        from src.daily_flow.reward_budget import claim_allowed
        config = {'领取次数': 15}
        self.assertFalse(claim_allowed(config, 300, 20))
        self.assertTrue(claim_allowed(config, 300, 20, max_count=15))
        self.assertTrue(claim_allowed(config, 20, 20, max_count=15))
        self.assertFalse(claim_allowed(config, 320, 20, max_count=15))

    def test_idle_task_config_keeps_five_cup_goal_and_runtime_limit(self):
        from src.tasks.ActivityTask import CoffeeIdleTask
        task = CoffeeIdleTask(executor=NS(scene=None), app=None)
        self.assertEqual(task.title, '速清空闲行程')
        self.assertIsInstance(task.player(), coffee_idle.IdlePlayer)
        self.assertTrue(task.idle_clear)
        self.assertEqual(task.default_config['消耗模式'], '全部')
        self.assertEqual(task.config_type['消耗模式']['options'], ['全部', '部分'])
        self.assertEqual(task.default_config['部分领取次数'], 1)
        self.assertNotIn('领取次数', task.default_config)
        self.assertEqual(task.default_config['总超时（秒）'], 3600)
        self.assertNotIn('通关后进入下一关', task.default_config)
        self.assertNotIn('末关额外次数', task.default_config)


class NextStepSpaceTest(TestCase):
    """速清把「下一步」改为空格短按，两次不推进就回退点击。"""

    def _step(self, player, state):
        with patch.object(coffee_idle.Player, "step", return_value=dict(state)):
            return player.step(None, NS(info_set=Mock()), Mock())

    def test_next_step_returns_space_state_without_click(self):
        p = coffee_idle.IdlePlayer()
        state = {"page": "beans", "label": "下一步", "click": (1648, 989), "cards": ("milk",)}
        got = self._step(p, state)
        self.assertEqual(got["page"], "beans")
        self.assertEqual(got["keys"], ("space",))
        self.assertTrue(got["next_key"])
        self.assertNotIn("click", got)
        self.assertEqual(got["seconds"], coffee_idle.FAST_TAP_SECONDS)
        self.assertEqual(got["cards"], ("milk",))

    def test_same_page_waits_interval_between_taps_then_falls_back_to_click(self):
        p = coffee_idle.IdlePlayer()
        state = {"page": "extras", "label": "下一步", "click": (1648, 989)}
        with patch.object(coffee_idle, "monotonic", return_value=100.0):
            first = self._step(p, state)
            second = self._step(p, state)
        self.assertIn("keys", first)
        self.assertEqual(second, {"page": "extras"})
        with patch.object(coffee_idle, "monotonic", return_value=100.6):
            self.assertNotIn("keys", self._step(p, state))
        with patch.object(coffee_idle, "monotonic", return_value=101.1):
            third = self._step(p, state)
        self.assertIn("keys", third)
        with patch.object(coffee_idle, "monotonic", return_value=101.3):
            self.assertNotIn("click", self._step(p, state))
        with patch.object(coffee_idle, "monotonic", return_value=102.2):
            fourth = self._step(p, state)
        self.assertEqual(fourth, state)

    def test_first_press_works_without_confirming_unselected_syrup(self):
        player = coffee_idle.IdlePlayer()
        order = ('wine', 'large', 'nut')
        beans = {'page': 'beans', 'label': '下一步', 'cards': order}
        with patch.object(coffee_idle, 'monotonic', lambda: 10):
            self.assertIn('keys', self._step(player, beans))
        with patch.object(coffee_idle, 'monotonic', lambda: 10.6):
            self.assertNotIn('keys', self._step(player, beans))
        with patch.object(coffee_idle, 'monotonic', lambda: 10.8):
            syrup = {'page': 'extras', 'label': '榛果糖浆', 'click': (1651, 503), 'cards': order}
            self.assertEqual(self._step(player, syrup), syrup)
            self.assertIn('keys', self._step(player, dict(beans, page='extras')))

    def test_same_page_with_different_order_does_not_get_second_press(self):
        for page in ('beans', 'extras'):
            player = coffee_idle.IdlePlayer()
            state = {'page': page, 'label': '下一步', 'cards': ('wine', 'nut')}
            with patch.object(coffee_idle, 'monotonic', lambda: 10):
                self.assertIn('keys', self._step(player, state))
            with patch.object(coffee_idle, 'monotonic', lambda: 12):
                self.assertNotIn('keys', self._step(player, dict(state, cards=('wine', 'sugar'))))

    def test_new_cup_resets_next_step_space_tries(self):
        p = coffee_idle.IdlePlayer()
        state = {"page": "beans", "label": "下一步", "click": (1648, 989)}
        p.cups_completed = 1
        p._next_key_page = ("beans", 1)
        p._next_key_tries = 2
        with patch.object(coffee_idle, "monotonic", return_value=200.0):
            got = self._step(p, state)
        self.assertEqual(got, state)
        p.cups_completed = 2
        with patch.object(coffee_idle, "monotonic", return_value=200.3):
            got = self._step(p, state)
        self.assertIn("keys", got)
