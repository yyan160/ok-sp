"""战后回传的合成页面。使用真实导航、领取流程和临时提交记录。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import training_nav, training_run as tr
from src.daily_flow.modules.training_vision import Scene
from src.daily_flow.window_retry import INTERRUPTIONS


class ReturnToRewardTests(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root/'daily.json', root/'legacy.txt')
        self.task = SimpleNamespace(config={tr.ALLOW: True, tr.RATE: tr.SINGLE}, info_set=Mock(), sleep=Mock())
        self.receipt = tr.TrainingReceipt()
        self.actions = []
        self.listing = Scene('list', (872, 458), 120)
        self.travel = Scene('travel', (1624, 986))
        self.after = Scene('reward_adjacent', reward_marker=(815, 184))
        self.landing = Scene('reward_prompt')
        self.arrival = Scene('enter', (1675, 987), 120, 4)
        self.map_after = self.travel
        self.state = self.listing
        self.time = 0
        self.return_energy = 120
        self.payout_energy = 120
        self.reset_list = False

    def clock(self):
        self.time += .05
        return self.time

    def combat(self, *args, **kwargs):
        self.actions.append('battle')
        self.state = self.after
        return '模拟结束'

    def click(self, name, point, guard):
        guard()
        self.actions.append(name)
        returning = 'battle' in self.actions
        self.state = {
            'training_list': self.map_after if returning else self.travel,
            'training_travel': self.landing if returning else self.arrival,
            'training_enter': Scene('battle'),
            'esc': Scene('menu', (440, 300)),
            'roam_entry': Scene('roam', (640, 220)),
            'training_tab': Scene('prep', (440, 488), self.return_energy),
            'training_prep': Scene('scroll' if self.reset_list else 'list', self.listing.point, self.return_energy),
            'f': Scene('single', (1132, 762), self.payout_energy, alternate=(1314, 611)),
            'training_confirm': Scene('result', (708, 988)),
            'training_result': Scene('open_prompt'),
        }[name]

    def scroll(self, point, check):
        check()
        self.assertNotIn('scroll', self.actions, '同一轮驱动不允许二次下翻')
        self.actions.append('scroll')
        self.state = self.listing

    def turn(self, direction, check):
        check()
        self.assertEqual(self.state.page, 'reward_world')
        self.actions.append('原地寻奖')
        self.state = Scene('reward_prompt')
        return 'turned'

    def sample(self, reward=False, *, landing=False):
        if landing:
            self.assertNotIn('battle', self.actions, '战后回传不能按首次行装落地的 HUD 重新进场')
            self.assertEqual(self.actions[-1], 'training_travel')
        return self.state

    def sweep(self, direction, guard, observe, *, max_seconds):
        guard()
        self.actions.append('主动搜索')
        return observe()

    def play(self, *, target='凶手的执意', all_energy=False, reserve=0, daily=True, expected=None):
        native = SimpleNamespace(click_client=self.click, send_reward_point=self.click,
                                 training_scroll=self.scroll, training_turn=self.turn, training_aim_sweep=self.sweep,
                                 send_reward_esc=lambda check: self.click('esc', None, check),
                                 activity_keys=lambda keys, seconds, check: self.click(keys[0], None, check))
        with patch.object(tr, 'monotonic', self.clock), patch.object(training_nav, 'monotonic', self.clock), \
                patch.object(tr.combat, 'run_combat', self.combat):
            tr.run_rounds(tr.RunPolicy(30, 1, 60 if all_energy else 30, reserve), self.task, native,
                          Mock(spec=["assert_valid"]), self.journal,
                          self.sample, lambda: None, target=target, auto_rate=all_energy,
                          direct_only=daily, receipt=self.receipt, expected_energy=expected,
                          prepare=training_nav.prepare if daily else None)

    def test_checked_but_missing_star_returns_once(self):
        self.after = Scene('reward_adjacent', reward_marker=(815, 184), reward_star_checked=True)
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('主动搜索'), 1)
        self.assertLess(self.actions.index('主动搜索'), self.actions.index('esc'))
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('f'), 1)

    def test_uncertain_after_search_does_not_return(self):
        self.after = Scene('reward_world', reward_star_checked=True)
        def lost(*args, **kwargs):
            self.state = Scene('unknown')
        self.sweep = lost
        with self.assertRaisesRegex(RuntimeError, '搜索后画面未稳定'):
            self.play(all_energy=True, reserve=60)
        self.assertIsNone(INTERRUPTIONS.hard_stop)     # 只放弃这一场
        self.assertNotIn('esc', self.actions)
        self.assertNotIn('f', self.actions)

    def test_star_flash_cannot_start_a_sprint(self):
        self.after = Scene('reward_world', reward_star_checked=True)
        original = self.sample
        flashed = False

        def sample(reward=False, **kwargs):
            nonlocal flashed
            if reward and self.state is self.after and not flashed:
                flashed = True
                return tr.replace(self.after, reward_star=(960, 410))
            return original(reward, **kwargs)

        self.sample = sample
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertTrue(flashed)
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertEqual(self.receipt.charged, 30)

    def test_unread_price_says_what_was_seen_and_claims_nothing(self):
        """#1072：只写「未确认单倍消耗30精力」时，分不出是字没认出、认错，还是识别图差一点。"""
        import numpy as np
        wrong = [SimpleNamespace(name='x3O获取奖励', confidence=.62)]
        for name, ocr, expected in (('misread', Mock(return_value=wrong), 'x3O获取奖励 0.62'),
                                    ('nothing', Mock(return_value=[]), '没读到字'),
                                    ('reader broken', Mock(side_effect=ValueError('坏了')), None)):
            with self.subTest(name):
                self.setUp()
                self.after, self.task.ocr = Scene('reward_prompt'), ocr
                base, frame = type(self).sample.__get__(self), np.zeros((1080, 1920, 3), np.uint8)

                def sample(reward=False, *, landing=False, with_frame=False, page=base, picture=frame):
                    if self.state.page == 'single':
                        self.state = Scene(detail='未确认单倍消耗30精力')
                    view = page(reward, landing=landing)
                    return (view, picture) if with_frame else view

                self.sample = sample
                with self.assertRaisesRegex(RuntimeError, '未确认单倍消耗30精力'):
                    self.play()
                notes = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == '领奖窗口读数']
                self.assertEqual(len(notes), 1 if expected else 0)
                if expected:
                    self.assertIn(expected, notes[0])
                self.assertNotIn('training_confirm', self.actions)

    def test_reading_is_only_logged_for_the_same_reward_window(self):
        """停下后补取的那一张可能已经不是领奖窗口，别处的字不能写进日志。"""
        import numpy as np
        stuck = '未确认单倍消耗30精力'
        for name, later, cut, expected in (
                ('left the window', Scene('reward_world'), 0, None), ('unknown page', Scene(), 0, None),
                ('other problem', Scene(detail='未确认领奖倍率选中状态'), 0, None),
                ('reconnected', Scene(detail=stuck), 1, None),
                ('readable now', Scene('single', (1132, 762), 120), 0, '已经能读对'),
                ('still stuck', Scene(detail=stuck), 0, '补取')):
            with self.subTest(name):
                self.setUp()
                self.after = Scene('reward_prompt')
                self.task.ocr = Mock(return_value=[SimpleNamespace(name='别处的字', confidence=.9)])
                base, count, frame = type(self).sample.__get__(self), [0], np.zeros((1080, 1920, 3), np.uint8)

                def sample(reward=False, *, landing=False, with_frame=False, page=base, last=later, add=cut, picture=frame, seen=count):
                    if with_frame:
                        seen[0] += add
                        return last, picture
                    if self.state.page == 'single':
                        self.state = Scene(detail=stuck)
                    return page(reward, landing=landing)

                self.sample = sample
                with patch.object(tr, 'recoveries', lambda seen=count: seen[0]), self.assertRaisesRegex(RuntimeError, stuck):
                    self.play()
                notes = [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == '领奖窗口读数']
                self.assertEqual(len(notes), 1 if expected else 0, notes)
                if expected:
                    self.assertIn(expected, notes[0])
                self.assertEqual(self.task.ocr.called, name == 'still stuck')

    CLAIMED = ['training_list', 'training_travel', 'f', 'training_confirm', 'training_result']

    def test_reward_left_from_before_a_restart_is_claimed_without_a_new_fight(self):
        """#1013：重启前打完没领。传送到核对过的目标后看到「领取」，直接领，不再打一场。"""
        self.arrival = Scene('reward_prompt')
        self.play()
        self.assertEqual(self.actions, self.CLAIMED)
        self.assertTrue(self.receipt.submitted and self.receipt.verified and self.receipt.exited)
        self.assertEqual(self.receipt.energy_before, 120)
        self.assertFalse(self.journal.has_pending())

    def test_leftover_reward_is_found_while_walking_to_the_gate(self):
        self.arrival, native_keys = Scene('gate_walk'), []
        prompt = Scene('reward_prompt')

        def follow(native, look, guard, **_):
            self.assertEqual(look().action, tr.marker_walk.WALK)
            native_keys.append('w')
            self.state = prompt
            return look(True)

        with patch.object(tr.marker_walk, 'follow', follow):
            self.play()
        self.assertEqual((self.actions, native_keys), (self.CLAIMED, ['w']))

    def test_only_a_confirmed_finish_counts_as_fought(self):
        """点了「进入历练」、领以前留下的奖励都会记 entered，但这一场没打完，不能算打过。"""
        def press(name, point, guard, *, real=type(self).click):
            real(self, name, point, guard)
            if name == stuck:
                self.state = Scene('unknown')

        enter = Scene('enter', (1675, 987), 120, 4)
        for name, arrival, stuck, after, fought in (
                ('entry not confirmed', enter, 'training_enter', self.after, False),
                ('fight end not seen', enter, None, Scene('unknown'), False),
                ('reward from before', Scene('reward_prompt'), 'f', self.after, False),
                ('finished', enter, 'f', self.after, True)):
            with self.subTest(name):
                self.setUp()
                self.arrival, self.after, self.click = arrival, after, press
                with self.assertRaises((RuntimeError, tr.TrainingSkip)):
                    self.play()
                self.assertEqual((self.receipt.entered, self.receipt.fought, self.receipt.submitted),
                                 (True, fought, False))

    def test_prompt_that_shows_only_after_the_walk_limit_is_still_used(self):
        """走到时限刚松键，人还在往前滑，这时才露出「领取」。"""
        self.arrival, prompt = Scene('gate_walk'), Scene('reward_prompt')

        def follow(native, look, guard, **_):
            look()
            self.time += 5      # 用完前进时限，松键时还没看到提示
            end = look(True)
            self.state = prompt
            return end

        with patch.object(tr.marker_walk, 'follow', follow):
            self.play()
        self.assertEqual(self.actions, self.CLAIMED)

    def test_reconnect_anywhere_after_the_list_check_drops_the_claim(self):
        """核对副本之后断过线，就不能证明旁边的「领取」还是这个副本的。逐次取帧都断一回，领取前的哪一次都不能领。"""
        def run(cut, arrival):
            self.setUp()
            self.arrival, count, frames = arrival, [0], [0]
            read, click = type(self).sample.__get__(self), type(self).click.__get__(self)
            clicked_at = []

            def sample(*args, **kwargs):
                frames[0] += 1
                if frames[0] == cut:
                    count[0] += 1
                return read(*args, **kwargs)

            def record(name, point, guard):
                click(name, point, guard)
                if name == 'training_confirm':
                    clicked_at.append(frames[0])

            def follow(native, look, guard, **_):
                look()
                self.state = Scene('reward_prompt')
                return look(True)

            self.sample, self.click = sample, record
            error = None
            with patch.object(tr, 'recoveries', lambda: count[0]), patch.object(tr.marker_walk, 'follow', follow):
                try:
                    self.play()
                except (RuntimeError, tr.TrainingSkip) as stop:
                    error = str(stop)
            return clicked_at, error, frames[0]

        for name, arrival in (('landed', Scene('reward_prompt')), ('walked', Scene('gate_walk'))):
            clicked, error, _ = run(0, arrival)
            self.assertEqual((len(clicked), error), (1, None))
            listed = 3      # 前几帧还在列表上核对卡片，断线后重新核对
            self.assertGreater(clicked[0], listed + 8)
            for cut in range(listed + 1, clicked[0] + 1):
                with self.subTest(name, cut=cut):
                    got, error, _ = run(cut, arrival)
                    self.assertEqual(got, [], self.actions)
                    self.assertNotIn('battle', self.actions)
                    self.assertIsNotNone(known_cause(error), error)
                    self.assertFalse(self.journal.has_pending())
                    self.assertFalse(self.receipt.submitted)
            with self.subTest(name, cut='after the claim'):     # 领取后断线照旧只核对结果，不重复领
                got, error, _ = run(clicked[0] + 1, arrival)
                self.assertEqual((len(got), error), (1, None))
                self.assertTrue(self.receipt.verified)

    def execute_with_reconnect(self, when, **options):
        """when 在每次取帧时判断要不要断一回线，只断一回。"""
        count, read = [0], type(self).sample.__get__(self)

        def sample(reward=False, **kwargs):
            if not count[0] and when():
                count[0] = 1
            return read(reward, **kwargs)

        native = SimpleNamespace(click_client=self.click, activity_keys=lambda keys, seconds, check: self.click(keys[0], None, check))
        with patch.object(tr, 'monotonic', self.clock), patch.object(tr, 'recoveries', lambda: count[0]):
            message = tr.execute(self.task, native, Mock(spec=['assert_valid']), self.journal, sample, lambda: None,
                                 target='凶手的执意', receipt=self.receipt, direct_only=True, **options)
        self.assertEqual(count, [1])
        return message

    def test_reconnect_while_landing_skips_only_the_training(self):
        """还没碰奖励，只放弃这一项，后面的日常照常做。"""
        self.arrival = Scene('reward_prompt')
        with self.assertRaisesRegex(tr.TrainingSkip, '断过线'):
            self.execute_with_reconnect(lambda: self.actions[-1:] == ['training_travel'])
        self.assertFalse(self.receipt.entered)
        self.assertEqual(self.actions, ['training_list', 'training_travel'])

    def test_reconnect_after_the_claim_does_not_block_the_next_fight(self):
        """已经领到了，断线只影响领取前的判断，「再来一次」照旧。"""
        self.arrival, click = Scene('reward_prompt'), type(self).click.__get__(self)

        def press(name, point, guard):
            if name == 'training_retry':
                guard()
                self.actions.append(name)
                self.state = Scene('battle')
                return
            click(name, point, guard)
            if name == 'training_confirm':
                self.state = Scene('result', (708, 988), retry_point=(1214, 989), retry_label_cost=30)

        self.click = press
        message = self.execute_with_reconnect(lambda: self.actions[-1:] == ['training_confirm'], retry_next=True)
        self.assertIn('再来一次', message)
        self.assertEqual(self.actions, ['training_list', 'training_travel', 'f', 'training_confirm', 'training_retry'])

    def test_prompt_seen_before_the_travel_page_is_not_taken(self):
        """点了列表卡片，但没看到这个副本的传送页：目标没有确认。"""
        for daily in (True, False):
            with self.subTest(daily=daily):
                self.setUp()
                self.travel = self.map_after = Scene('reward_prompt')
                with self.assertRaises((RuntimeError, tr.TrainingSkip)):
                    self.play(daily=daily)
                self.assertEqual(self.actions, ['training_list'])

    def test_prompt_that_disappears_is_not_searched_for(self):
        """「领取」不见了就停，不像战后那样到处找，也不再传送一次。"""
        for after in ('reward_world', 'reward_adjacent', 'unknown'):
            with self.subTest(after):
                self.setUp()
                self.arrival, real = Scene('reward_prompt'), type(self).sample.__get__(self)

                def sample(reward=False, *, page=after, read=real, **kwargs):
                    if reward:
                        self.state = Scene(page)
                    return read(reward, **kwargs)

                self.sample = sample
                with self.assertRaises((RuntimeError, tr.TrainingSkip)):
                    self.play()
                self.assertEqual(self.actions, ['training_list', 'training_travel'])

    def test_every_new_stop_has_advice(self):
        for text in ('走到可领取的奖励旁，没停在能领取的地方', '没读到当前精力，旁边有可领取的奖励，未领取',
                     '当前精力 20，不够这一场的 30，旁边有可领取的奖励，未领取', '没有打开「允许消耗精力领奖」，旁边有可领取的奖励，未领取'):
            with self.subTest(text):
                self.assertIsNotNone(known_cause(text))

    def test_leftover_reward_keeps_every_spending_check(self):
        self.arrival = Scene('reward_prompt')
        for name, changes, words in (('not allowed', {tr.ALLOW: False}, None), ('reserve', {}, '预留'),
                                     ('energy changed', {}, '预算基线'), ('unclear before', {}, '没看清结果')):
            with self.subTest(name=name):
                self.setUp()
                self.arrival = Scene('reward_prompt')
                self.task.config.update(changes)
                if name == 'energy changed':
                    self.payout_energy = 80
                if name == 'unclear before':
                    plan = tr.ActionPlan('training', 'training_reward', 'single', 'training_confirm', '', mutating=True)
                    self.journal = self.journal.for_module('training')     # 编排器交给历练的就是分项回执
                    self.journal.begin(plan)
                try:
                    self.play(reserve=100 if name == 'reserve' else 0)
                except (RuntimeError, tr.TrainingSkip) as error:
                    if words and name != 'energy changed':
                        self.assertIn(words, str(error))
                self.assertNotIn('training_confirm', self.actions)
                self.assertNotIn('battle', self.actions)

    def test_claim_prompt_without_a_checked_trip_is_never_used(self):
        """没有先在列表里核对副本就看到「领取」，说不准属于哪一场；连续挑战的下一场也不接受。"""
        gate, prompt = Scene('gate_walk', energy=120), Scene('reward_prompt')

        def walk(native, look, guard, **_):
            look()
            self.state = prompt
            return look(True)

        for name, start, options in (('already there', prompt, {}), ('walking there', gate, {}),
                                     ('travel page first', self.travel, {}), ('next round', gate, {'expected': 120})):
            with self.subTest(name=name):
                self.setUp()
                self.state, self.arrival = start, prompt
                with patch.object(tr.marker_walk, 'follow', walk), self.assertRaises((RuntimeError, tr.TrainingSkip)):
                    self.play(daily=False, **options)
                self.assertFalse({'f', 'training_confirm'} & set(self.actions), self.actions)

    def test_next_round_after_returning_to_the_list_does_not_take_the_prompt(self):
        """上一场刚领完又从列表回来：这时的「领取」不可能是重启前留下的。"""
        self.arrival = Scene('reward_prompt')
        with patch.object(tr, 'monotonic', self.clock), self.assertRaises((RuntimeError, tr.TrainingSkip)):
            tr.execute(self.task, SimpleNamespace(click_client=self.click), Mock(spec=['assert_valid']), self.journal, self.sample,
                       lambda: None, target='凶手的执意', receipt=self.receipt, expected_energy=120, reentered=True,
                       direct_only=True)
        self.assertEqual(self.actions, ['training_list', 'training_travel'])

    def test_settings_changed_during_the_trip_stop_before_the_first_key(self):
        """传送途中关掉授权、改大预留都要在按 F 之前发现。"""
        self.arrival, click = Scene('reward_prompt'), self.click

        def switched_off(name, point, guard):
            click(name, point, guard)
            if name == 'training_travel':
                self.task.config[tr.ALLOW] = False

        self.click = switched_off
        try:
            self.play()
        except (RuntimeError, tr.TrainingSkip):
            pass
        self.assertEqual(self.actions, ['training_list', 'training_travel'])

    def test_return_once_then_claim_original_round(self):
        self.play()
        self.assertEqual(self.actions, [
            'training_list', 'training_travel', 'training_enter', 'battle',
            'esc', 'roam_entry', 'training_tab', 'training_prep', 'training_list', 'training_travel',
            'f', 'training_confirm', 'training_result'])
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def test_gear_landing_hint_is_for_initial_teleport_only(self):
        read = self.sample
        self.sample = Mock(side_effect=read)
        self.play(target='督察的管制')
        self.assertTrue(any(c.kwargs.get('landing') for c in self.sample.call_args_list))
        self.assertEqual(self.actions.count('training_travel'), 2)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertTrue(self.receipt.verified)

    def test_return_before_search_when_marker_is_off_screen(self):
        self.after = Scene('reward_world')
        self.play()
        self.assertEqual(self.actions.count('esc'), 1)
        self.assertTrue(self.receipt.verified)

    def test_already_in_range(self):
        self.after = Scene('reward_prompt')
        self.play()
        self.assertNotIn('esc', self.actions)
        self.assertTrue(self.receipt.verified)

    def test_reset_decay_list_searches_in_place_before_leaving_reward(self):
        self.state = Scene('scroll', (1160, 672), 120)
        self.reset_list = True
        self.after = Scene('reward_world')
        self.play(target='腐化实验')
        self.assertEqual(self.actions, ['scroll', 'training_list', 'training_travel', 'training_enter',
                                       'battle', '原地寻奖', 'f', 'training_confirm', 'training_result'])
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def check_all_energy_single(self, *, returning):
        self.after = Scene('reward_world' if returning else 'reward_prompt')
        self.return_energy = self.payout_energy = 90
        self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('esc'), int(returning))
        self.assertEqual(self.actions.count('training_travel'), 1 + int(returning))
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertEqual(self.actions.count('training_confirm'), 1)
        self.assertEqual((self.receipt.energy_before, self.receipt.charged), (90, 30))
        self.assertTrue(self.receipt.verified)
        self.assertFalse(self.journal.has_pending())

    def test_all_energy_returns_with_single_fee_above_reserve(self):
        self.check_all_energy_single(returning=True)

    def test_all_energy_chest_already_in_range_allows_same_single_fee(self):
        self.check_all_energy_single(returning=False)

    def test_all_energy_final_balance_cannot_spend_reserve_after_return(self):
        self.after = Scene('reward_world')
        self.return_energy, self.payout_energy = 90, 89
        with self.assertRaisesRegex(RuntimeError, '低于预留'):
            self.play(all_energy=True, reserve=60)
        self.assertNotIn('training_confirm', self.actions)
        self.assertFalse(self.receipt.submitted)
        self.assertFalse(self.journal.has_pending())

    def changing_return_list(self, energy):
        click = self.click
        def changed(name, point, guard):
            click(name, point, guard)
            if name == 'training_prep' and 'battle' in self.actions:
                self.state = tr.replace(self.state, energy=energy)
        self.click = changed

    def test_return_rejects_drop_even_if_list_matches_original_entry(self):
        # 120 入场，战后分类 121、列表 120；不能只看它与入场相等就认为切页无误。
        self.return_energy = 121
        self.changing_return_list(120)
        with self.assertRaisesRegex(tr.TrainingSkip, '切换历练分类时精力读数变化'):
            self.play()
        self.assertEqual(self.actions.count('training_list'), 1)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_all_energy_return_reserve_stops_before_second_map(self):
        self.return_energy = 89
        with self.assertRaisesRegex(tr.LimitReached, '低于预留 60'):
            self.play(all_energy=True, reserve=60)
        self.assertEqual(self.actions.count('training_prep'), 0)
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_scroll_rereads_energy_before_target_click(self):
        self.state = Scene('prep', (440, 488), 120)
        self.reset_list = True
        self.listing = tr.replace(self.listing, energy=119)
        with self.assertRaisesRegex(tr.TrainingSkip, '翻页时精力读数变化'):
            self.play(target='腐化实验')
        self.assertEqual(self.actions, ['training_prep', 'scroll'])
        self.assertFalse(self.receipt.entered)

    def test_unrecognized_destination(self):
        self.map_after = Scene()
        with self.assertRaisesRegex(RuntimeError, '直接快速移动'):
            self.play()
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertFalse(self.receipt.submitted)

    def test_changed_return_energy_stops_before_second_travel_or_claim(self):
        self.return_energy = 90
        with self.assertRaisesRegex(RuntimeError, '战后回传时精力与入场基线不符') as stopped:
            self.play()
        self.assertEqual(known_cause(stopped.exception).kind, Kind.CONFLICT)
        self.assertEqual(self.actions.count('training_travel'), 1)
        self.assertNotIn('f', self.actions)
        self.assertFalse(self.receipt.submitted)

    def test_landing_at_challenge_prompt_never_starts_again(self):
        self.landing = Scene('open_prompt')
        with self.assertRaisesRegex(RuntimeError, '回传后') as stopped:
            self.play()
        self.assertEqual(known_cause(stopped.exception).kind, Kind.UNRECOGNIZED)
        self.assertEqual(self.actions.count('training_enter'), 1)
        self.assertNotIn('f', self.actions)
        self.assertFalse(self.receipt.submitted)
