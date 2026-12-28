"""打轴定时按键。用模拟时钟核对时刻，真线程只核对顺序和松键。"""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from src.daily_flow import axis, axis_sender
from src.daily_flow.axis_play import Play, Seen
from src.daily_flow.axis_sender import Scheduled, Sender, Timing
from src.daily_flow.modules import combat
from tests import test_combat_entries as entries
from tests.test_combat_parry_timing import Sim


class ClockTests(unittest.TestCase):
    def setUp(self):
        self.sim = Sim()
        from tests import test_combat_parry_timing as timing
        self.enterContext(patch.object(timing, 'BUTTONS', timing.BUTTONS | set('1234f')))
        self.journal = SimpleNamespace(assert_clear=lambda: None)
        self.enterContext(patch.object(axis_sender, 'perf_counter', lambda: self.sim.now))
        self.enterContext(patch.object(axis_sender, 'Timer', self.sim.timer))
        self.enterContext(patch.object(combat, '_cursor_covered', lambda _: False))
        self.enterContext(patch.object(combat, '_controller', self.controller))

    def controller(self, native, guard, *, own_left):
        self.assertEqual(own_left, 'left' in self.sim.down)
        guard()
        return lambda key: (self.sim, key)

    def begin(self, steps):
        self.play = Play(axis.parse('队伍: 灰姑娘, 汀思黎, 库拉蒂\n'+steps))
        self.sender = Scheduled(self.play, None, self.journal, Timing())
        self.sender.start(lambda: None)
        self.addCleanup(self.sender.close)

    def frame(self, t, slot=1, **icons):
        self.sim.advance(t)
        events = self.sender.fill(Seen(slot, **icons), False, False)
        self.assertTrue(all(t <= e.at <= t+.5 for e in events))

    def fight(self, spec, scene=None, **options):
        self.begin('1 普攻 2秒')
        planned = []

        def choose(frame, state, now):
            planned.append(now)
            return self.sender.fill(Seen(1), False, False)

        config = {'总超时（秒）': 90, **dict.fromkeys(combat.OPTIONAL.values(), True)}
        with patch.object(entries, 'Sim', lambda: self.sim), patch.dict(entries.SCENES, {'x': scene}):
            _, result, _ = entries.play('打轴', entries.frames(spec), config=config, untimed=True,
                                        sender=self.sender, choose_attack=choose, **options)
        self.assertNotIsInstance(result, Exception, result)
        self.assertFalse(self.sim.down)
        return planned

    def test_ambiguous_parry_with_dodge_cancels_pending_keys(self):
        scene = {**entries.SCENES['R'], **entries.DODGE, 'combat_parry_icon': RuntimeError('视觉目标存在多个匹配')}
        self.fight('2A 5x', scene)
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left')])

    def test_unreadable_prompt_cancels_pending_keys(self):
        scene = {**entries.SCENES['R'], 'combat_dodge_key': RuntimeError('无效视觉模板')}
        self.fight('2A 5x', scene)
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left')])

    def test_local_prompt_on_unknown_page_only_stops_input(self):
        scene = {**entries.SCENES['R'], 'combat_dodge_prompt': (960, 705)}
        self.fight('2A 5x', scene, local=('combat_dodge_prompt',))
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left')])

    def test_ambiguous_local_prompt_cancels_pending_keys(self):
        scene = {**entries.SCENES['R'], 'combat_dodge_prompt': RuntimeError('视觉目标存在多个匹配')}
        self.fight('2A 5x', scene, local=('combat_dodge_prompt',))
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left')])

    def test_gap_keeps_old_taps_but_new_layout_needs_two_frames(self):
        moved = {name: (x+60 if x > 1700 else x, y) for name, (x, y) in entries.HUD.items()}
        planned = self.fight('2A 2R 2x 2A', moved)
        self.assertEqual(planned, [.04, .20, .28])
        self.assertIn((.14, 'down', 'left'), self.sim.events)

    def test_single_changed_layout_does_not_extend_the_plan(self):
        planned = self.fight('2A 9R X 6R')
        self.assertEqual(planned, [.04])
        self.assertTrue(all(t < .54 for t, op, _ in self.sim.events if op == 'down'))

    def test_layout_change_releases_and_cancels_the_old_plan(self):
        moved = {name: (x+60 if x > 1700 else x, y) for name, (x, y) in entries.HUD.items()}
        self.assertEqual(self.fight('2A x 2R 2x 2R', moved), [.04, .24])
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left'),
                                           (.24, 'down', 'left'), (.29, 'up', 'left')])

    def test_clock_change_releases_and_cancels_the_old_plan(self):
        self.assertEqual(self.fight('2A X 2R 2X 2R'), [.04, .24])
        self.assertEqual(self.sim.events, [(.04, 'down', 'left'), (.08, 'up', 'left'),
                                           (.24, 'down', 'left'), (.29, 'up', 'left')])

    def test_first_matching_frame_after_a_miss_keeps_only_the_old_deadline(self):
        self.assertEqual(self.fight('2A 2R A 11R 2A'), [.04, .68])
        self.assertEqual([t for t, op, _ in self.sim.events if op == 'down'], [.04, .14, .24, .34, .44, .68])

    def test_uneven_frames_do_not_move_taps_holds_or_switch(self):
        self.begin('1 普攻 0.23秒, 等待 0.13秒, 长按普攻 0.19秒, 等待 0.03秒, 长按技能 0.21秒\n2 普攻 1秒')
        for t in (0, .05, .21, .31, .49, .89):
            self.frame(t, skill=True)
        self.assertEqual(self.sim.events, [
            (0, 'down', 'left'), (.05, 'up', 'left'), (.1, 'down', 'left'), (.15, 'up', 'left'),
            (.2, 'down', 'left'), (.23, 'up', 'left'), (.36, 'down', 'left'), (.55, 'up', 'left'),
            (.58, 'down', 'e'), (.79, 'up', 'e'), (.79, 'down', '2'), (.84, 'up', '2')])
        self.assertLess(self.sender.timing.largest, .02)

    def test_hold_across_switches_and_retry_without_following_a_failed_switch(self):
        self.begin('1 普攻 0.1秒, 按住普攻\n2 奇袭\n3 等待 0.17秒, 松开普攻, 等待 1秒')
        for t, slot in [(0, 1), (.21, 1), (.36, 1), (.51, 2), (.7, 2), (.91, 3), (1.12, 3)]:
            self.frame(t, slot)
        self.assertEqual(self.sim.events, [
            (0, 'down', 'left'), (.05, 'up', 'left'), (.1, 'down', 'left'),
            (.1, 'down', '2'), (.15, 'up', '2'), (.36, 'down', '2'), (.41, 'up', '2'),
            (.78, 'down', '3'), (.83, 'up', '3'), (1.08, 'up', 'left')])
        self.assertFalse(self.sim.down)

    def test_new_picture_invalidates_a_skill_and_a_finisher_needs_its_own_picture(self):
        self.begin('1 等待 0.37秒, 技能, 处决, 等待 1秒')
        self.frame(0)
        self.frame(.2, skill=True)
        self.assertIn('e', [e.key for e in self.sender.queue])
        self.frame(.3)
        self.frame(.41, skill=False)
        self.frame(.57, skill=True)
        self.sim.advance(.95)
        self.assertEqual([k for _, kind, k in self.sim.events if kind == 'down'], ['left', 'e'])

    def test_lit_skill_or_ultimate_can_follow_a_wait_but_only_once(self):
        for step, key in [('技能', 'e'), ('绝技', 'q'), ('长按技能 0.08秒, 技能', 'e')]:
            with self.subTest(step):
                play = Play(axis.parse(f'队伍: 灰姑娘\n1 等待 0.31秒, {step}, 等待 1秒'))
                play.plan(Seen(1), 0., False)
                events = play.plan(Seen(1, skill=True, ultimate=True), .18, False)
                self.assertEqual([(e.at, e.key) for e in events if e.down], [(.31, key)])

    def test_opening_releases_before_classic_attacks_resume_on_new_frames(self):
        self.begin('[启动]\n1 普攻 2下 0.2秒+长按技能 0.2秒')
        self.frame(0)
        self.frame(.16, skill=True)
        self.sim.advance(.5)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.05, 'up', 'left'),
                                           (.1, 'down', 'left'), (.15, 'up', 'left'),
                                           (.2, 'down', 'e'), (.4, 'up', 'e')])
        self.assertIsNone(self.play.track.step)
        for t in (.51, .54, .57, .63):
            self.frame(t, slot=2)
        self.sim.advance(.7)
        self.assertEqual(self.sim.events[6:], [(.51, 'down', 'left'), (.56, 'up', 'left'),
                                               (.61, 'down', 'left'), (.66, 'up', 'left')])
        self.sender.timing.late(self.play.axis, self.play.track.n, .1, '发键晚')
        self.assertFalse(self.sender.timing.worst)

    def test_simple_mode_keeps_holding_after_the_opening(self):
        """4K 一张图要 0.2 秒左右，两张图之间不能松手，不然简化模式的连招会断。没有新图时照旧松开。"""
        self.begin('[启动]\n1 等待 0.1秒')
        for i in range(12):
            self.sim.advance(i*.2)
            self.sender.fill(Seen(1), True, False)
        self.assertIsNone(self.play.track.step)
        self.assertEqual([(way, key) for _, way, key in self.sim.events], [('down', 'left')])
        self.sim.advance(3.2)
        self.assertEqual([(way, key) for _, way, key in self.sim.events], [('down', 'left'), ('up', 'left')])
        self.assertLess(self.sim.events[-1][0]-2.2, .52)

    def test_failed_last_switch_releases_the_charge_before_simple_attack(self):
        self.begin('[启动]\n1 按住普攻\n2 松开普攻')
        for i in range(86):
            self.sim.advance(i*.05)
            self.sender.fill(Seen(1), True, False)
        self.assertIsNone(self.play.track.step)
        self.assertEqual([way for _, way, key in self.sim.events if key == 'left'][:3], ['down', 'up', 'down'])
        self.sender.pause()
        self.sender.reconnected()
        self.assertFalse(self.sim.down)

    def test_simple_attack_expires_at_the_old_limit(self):
        self.begin('1 普攻 1秒')
        self.sender.fill(Seen(1), True, False)
        self.sim.advance(.11)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.1, 'up', 'left')])

    def test_a_full_gauge_needs_another_picture(self):
        self.begin('1 等待 0.08秒, 普攻到充满\n2 等待 1秒')
        self.frame(0, full=True)
        self.frame(.17)
        self.assertEqual(self.sim.events, [(.17, 'down', 'left')])
        self.frame(.34, full=True)
        self.assertEqual(self.sim.events[-1], (.34, 'down', '2'))

    def test_pause_cancels_the_next_key_and_keeps_unspent_time(self):
        self.begin('1 长按普攻 0.28秒\n2 等待 1秒')
        self.frame(0)
        self.sim.advance(.12)
        self.sender.pause()
        self.assertFalse(self.sim.down)
        self.frame(1.1)
        self.sim.advance(1.35)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.12, 'up', 'left'),
                                          (1.1, 'down', 'left'), (1.26, 'up', 'left'),
                                          (1.26, 'down', '2'), (1.31, 'up', '2')])

    def test_no_more_pictures_releases_the_button(self):
        self.begin('1 长按普攻 1秒')
        self.frame(0)
        self.frame(.16)
        self.assertTrue(self.sender.live())
        self.sim.advance(.62)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.61, 'up', 'left')])
        self.assertFalse(self.sender.live())

    def test_defence_while_checking_the_next_key_cancels_the_wait(self):
        self.begin('1 普攻 1秒')

        def controller(native, guard, **options):
            self.sender.reaction(True)
            guard()
            self.fail('玩家在格挡，不能接着等按键超时')

        with patch.object(combat, '_controller', controller):
            self.frame(0.)
            self.sender.check()
        self.assertFalse(self.sim.down)
        self.sender.reaction(False)
        self.frame(.4)
        self.assertEqual(self.sim.events, [(.4, 'down', 'left')])

    def test_a_slowly_read_picture_does_not_press_the_switch_twice(self):
        """按下后 0.14 秒拍的画面还没换人，认完已过 0.31 秒，不能当成没换过去。"""
        for taken, again in ((.14, False), (.26, True)):
            with self.subTest(taken=taken):
                self.sim.events.clear()
                self.sim.now = 0.
                self.begin('1 等待 0.1秒\n2 普攻 1秒')
                self.frame(0)
                self.sim.advance(.41)
                self.sender.fill(Seen(1), False, False, .41-.1-taken)
                self.sim.advance(.45)
                self.assertEqual([e for e in self.sim.events if e[1] == 'down'],
                                 [(.1, 'down', '2')]+[(.41, 'down', '2')]*again)

    def test_late_picture_after_a_switch_never_eats_unsent_presses(self):
        """认到新人的画面晚了 0.16 秒：只从等待里扣，普攻按满次数，长按按满时间。"""
        for steps, expected in (('普攻 1下 0.1秒', [(.4, .45)]),
                                ('普攻 4下 0.4秒', [(.4, .45), (.5, .55), (.6, .65), (.7, .75)]),
                                ('长按普攻 0.2秒', [(.4, .6)]),
                                ('等待 0.3秒, 普攻 1下 0.1秒', [(.55, .6)])):
            with self.subTest(steps):
                self.sim.events.clear()
                self.sim.now = 0.
                self.begin(f'1 等待 0.1秒\n2 {steps}, 等待 1秒')
                self.frame(0)
                self.sim.advance(.4)
                self.sender.fill(Seen(2), False, False, .16)
                self.sim.advance(.85)
                left = [(t, op) for t, op, key in self.sim.events if key == 'left']
                self.assertEqual([(a[0], b[0]) for a, b in zip(left[::2], left[1::2])], expected)
                self.assertEqual([op for _, op in left], ['down', 'up']*len(expected))

    def test_late_switch_skill_and_picture_are_measured_from_the_plan(self):
        self.begin('2 等待 0.2秒, 技能, 等待 1秒')
        self.frame(0)
        self.frame(.32, 2)
        self.frame(.5, 2)
        self.frame(.6, 2)
        self.frame(.93, 2, skill=True)
        text = self.sender.timing.report()
        self.assertIn('循环1 切人确认晚 0.17 秒', text)
        self.assertIn('循环3 技能没亮 0.41 秒', text)
        self.assertLess(text.index('技能没亮'), text.index('切人确认晚'))
        self.begin('1 等待 0.12秒, 技能, 等待 1秒')
        self.frame(1.)
        self.frame(1.4, skill=True)
        self.assertIn('循环3 画面晚 0.28 秒', self.sender.timing.report())

    def test_only_the_three_latest_distinct_cells_including_slow_keys(self):
        self.begin('1 普攻 4下 1秒, 等待 0.2秒, 技能, 等待 1秒')
        press = self.sim.press

        def slow(key):
            press(key)
            self.sim.now += .06

        self.sim.press = slow
        self.frame(0)
        timing = self.sender.timing
        for n, delay in ((2, .02), (3, .15), (4, .08), (8, .2)):
            timing.late(self.play.axis, n, delay, '画面晚')
        report = timing.report()
        self.assertEqual(report.count('循环'), 3)
        self.assertIn('循环2 发键晚 0.06 秒', report)
        self.assertNotIn('循环3', report)
        self.assertIn('循环4 画面晚 0.20 秒', report)
        self.assertLess(report.index('循环4'), report.index('循环5'))

    def test_counted_taps_resume_after_defence_without_repeating_the_first(self):
        self.begin('1 普攻 4下 1.04秒, 等待 1秒')
        self.frame(0)
        self.sim.advance(.1)
        self.sender.pause()
        self.frame(1.)
        self.frame(1.4)
        self.frame(1.8)
        self.assertEqual([t for t, op, _ in self.sim.events if op == 'down'], [0, 1.16, 1.42, 1.68])

    def test_watchdog_release_then_fill_before_step(self):
        self.begin('1 普攻 3下 0.3秒, 等待 1秒')
        self.frame(0)
        self.sender.alarm.cancel()  # 发送线程没醒，只有保护计时器能松键
        self.sim.advance(.45)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.45, 'up', 'left')])
        for t in range(46, 68, 3):
            self.frame(t/100)
        self.assertEqual(self.sim.events[2:], [(.5, 'down', 'left'), (.55, 'up', 'left'),
                                             (.6, 'down', 'left'), (.65, 'up', 'left')])
        self.assertEqual(self.play.hits, 3)
        self.assertFalse(self.play.tapping)

    def test_watchdog_during_plan_does_not_renew_the_old_press(self):
        self.begin('1 普攻 2下 0.2秒, 等待 1秒')
        self.frame(0)
        self.sender.alarm.cancel()
        plan = self.play.plan

        def slow(*args):
            events = plan(*args)
            self.sim.advance(.45)
            return events

        self.sim.advance(.44)
        with patch.object(self.play, 'plan', slow):
            self.assertEqual(self.sender.fill(Seen(1), False, False), [])
        self.assertFalse(self.sender.live())
        self.frame(.46)
        self.sim.advance(.58)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.45, 'up', 'left'),
                                          (.5, 'down', 'left'), (.55, 'up', 'left')])

    def test_watchdog_during_plan_keeps_unsent_dodge_for_next_frame(self):
        self.begin('1 长按普攻 0.4秒, 闪避, 等待 1秒')
        self.frame(0)
        self.sender.alarm.cancel()
        plan = self.play.plan

        def slow(*args):
            events = plan(*args)
            self.assertIn('shift', [e.key for e in events if e.down])
            self.sim.advance(.45)
            return events

        self.sim.advance(.44)
        with patch.object(self.play, 'plan', slow):
            # 直接排键，让下一帧赶在发送线程醒来前到达。
            self.assertEqual(Sender.fill(self.sender, Seen(1), False, False), [])
        self.frame(.46)
        self.sim.advance(.55)
        self.assertEqual(self.sim.events, [(0, 'down', 'left'), (.45, 'up', 'left'),
                                          (.46, 'down', 'shift'), (.51, 'up', 'shift')])

    def test_watchdog_before_press_returns_counts_the_tap_once(self):
        self.begin('1 普攻 2下 0.2秒, 等待 1秒')
        press = self.sim.press

        def slow(key):
            press(key)
            self.sim.advance(.45)

        with patch.object(self.sim, 'press', slow):
            self.frame(0)
        self.assertFalse(self.sim.down)
        self.assertEqual(self.play.hits, 1)
        self.frame(.46)
        self.sim.advance(.8)
        self.assertEqual(self.sender.attacks, 2)
        self.assertFalse(self.sim.down)

    def test_auto_tap_released_by_the_watchdog_is_counted_once(self):
        """按时长连点时，保护计时器松开的那一下也只算一次，不管先醒的是新帧还是发送线程。"""
        press = self.sim.press

        def slow(key):
            press(key)
            self.sim.advance(self.sim.now+.45)

        for blocked in (True, False):
            with self.subTest(blocked=blocked):
                start = self.sim.now+1.
                self.begin('1 普攻 2秒 第3下起算数, 等待 1秒')
                with patch.object(self.sim, 'press', slow if blocked else press):
                    self.frame(start)
                if not blocked:
                    self.sender.alarm.cancel()
                    self.sim.advance(start+.45)
                self.assertFalse(self.sim.down)
                self.frame(start+.46)
                self.assertEqual(self.play.hits, 1)
                self.sender.close()

    def test_late_counted_press_or_release_moves_the_following_steps(self):
        order = axis.parse('队伍: 灰姑娘\n1 普攻 4下 0.1秒, 等待 0.04秒, 长按普攻 0.06秒, 等待 1秒')
        for late in (.03, .08, .2):
            for due in (.0625, .075, .0875):
                for replan in (True, False):
                    with self.subTest(late=late, due=due, replan=replan):
                        sender = axis_sender.Replay(Play(order))
                        sender.fill(Seen(1), False, False)
                        clock = sender.clock
                        clock.advance(due-.001)
                        clock.now = due+late  # 发送线程醒晚了，新帧可能先换掉旧计划
                        if replan:
                            sender.fill(Seen(1), False, False)
                        clock.advance(clock.now+.005)
                        sender.fill(Seen(1), False, False)
                        clock.advance(.45)
                        sender.close()
                        self.assertEqual([(e.key, e.down) for e in sender.events], [('left', True), ('left', False)]*5)
                        times = [i*.0125 for i in range(8)]+[.14, .2]
                        for e, t in zip(sender.events, times):
                            self.assertAlmostEqual(e.at, t+(late if t >= due else 0.))

    def test_stop_during_late_counted_taps_releases_without_catching_up(self):
        for reason in ('按下 F10', '窗口失焦', '手动接管'):
            with self.subTest(reason):
                sender = axis_sender.Replay(Play(axis.parse('队伍: 灰姑娘\n1 普攻 4下 0.1秒, 等待 1秒')))
                clock = sender.clock

                def guard():
                    if clock.now >= .11:
                        raise RuntimeError(reason)

                sender.start(guard)
                sender.fill(Seen(1), False, False)
                clock.advance(.02)
                clock.now = .105
                clock.advance(1.)
                with self.assertRaisesRegex(RuntimeError, reason):
                    sender.fill(Seen(1), False, False)
                with self.assertRaisesRegex(RuntimeError, reason):
                    sender.close()
                clock.advance(2.)
                self.assertEqual([e.down for e in sender.events], [True, False]*2)
                self.assertAlmostEqual(sender.events[-1].at, .1175)
                self.assertFalse(sender.keys)

    def test_counted_taps_wait_for_the_previous_steps_late_release(self):
        order = axis.parse('队伍: 灰姑娘\n1 普攻 0.1秒, 普攻 4下 0.1秒, 等待 1秒')
        for replan in (True, False):
            with self.subTest(replan=replan):
                sender = axis_sender.Replay(Play(order))
                sender.fill(Seen(1), False, False)
                sender.clock.now = .11
                if replan:
                    sender.fill(Seen(1), False, False)
                sender.clock.advance(.4)
                sender.close()
                self.assertEqual([e.down for e in sender.events], [True, False]*5)
                self.assertEqual(sender.events[1].at, .11)
                for a, b in zip(sender.events[1:], sender.events[2:]):
                    self.assertAlmostEqual(b.at-a.at, .0125)

    def test_pause_releases_a_late_press_once_and_resume_skips_it(self):
        self.begin('1 普攻 4下 0.1秒, 等待 1秒')
        self.frame(0)
        self.sim.advance(.02)
        self.sim.now = .105
        self.sim.advance(.109)
        self.assertEqual(self.play.hits, 1)
        self.sender.pause()
        self.assertEqual(self.sim.events[-1], (.109, 'up', 'left'))
        self.frame(.2)
        self.sim.advance(.4)
        self.assertEqual([t for t, op, _ in self.sim.events if op == 'down'], [0, .105, .221, .246])

    def test_report_is_for_dispatched_keys_only(self):
        timing = Timing()
        for diff in (.001, .003, .008):
            timing.record(diff)
        self.assertEqual(timing.report(), '打轴计时：按下和松开共 3 次，最大偏差 8.00 毫秒，平均偏差 4.00 毫秒')


class ThreadTests(unittest.TestCase):
    def test_timer_can_release_even_when_press_is_blocked(self):
        unblock, up = threading.Event(), threading.Event()
        events = []

        def press(key):
            events.append(('按', key))
            unblock.wait(3)

        def release(key):
            events.append(('松', key))
            up.set()

        device = SimpleNamespace(press=press, release=release)
        play = Play(axis.parse('队伍: 灰姑娘\n1 长按普攻 3秒'))
        sender = Sender(play, None, SimpleNamespace(assert_clear=lambda: None), Timing())
        with patch.object(combat, '_controller', lambda *a, **k: lambda key: (device, key)), \
                patch.object(combat, '_cursor_covered', lambda _: False):
            sender.start(lambda: None)
            try:
                sender.fill(Seen(1), False, False)
                self.assertTrue(up.wait(2))
            finally:
                unblock.set()
                sender.close()
        self.assertEqual(events, [('按', 'left'), ('松', 'left'), ('松', 'left')])

    def test_guard_errors_stop_the_thread_and_release_all_keys(self):
        for reason in ('按下 F10', '窗口失焦', '手动按键', '租约失效'):
            with self.subTest(reason):
                down, up, stop = threading.Event(), threading.Event(), threading.Event()
                events = []

                def guard():
                    if stop.is_set():
                        raise RuntimeError(reason)

                def press(key):
                    events.append(('按', key))
                    if key == '2':
                        down.set()

                def release(key):
                    events.append(('松', key))
                    if key == 'left':
                        up.set()

                device = SimpleNamespace(press=press, release=release)
                play = Play(axis.parse('队伍: 灰姑娘, 汀思黎\n1 按住普攻\n2 等待 1秒, 松开普攻'))
                sender = Sender(play, None, SimpleNamespace(assert_clear=lambda: None), Timing())
                with patch.object(combat, '_controller', lambda *a, **k: lambda key: (device, key)), \
                        patch.object(combat, '_cursor_covered', lambda _: False):
                    sender.start(guard)
                    sender.fill(Seen(1), False, False)
                    self.assertTrue(down.wait(2))
                    stop.set()
                    self.assertTrue(up.wait(2))
                    with self.assertRaisesRegex(RuntimeError, reason):
                        sender.close()
                    self.assertEqual(events[:2], [('按', 'left'), ('按', '2')])
                    self.assertCountEqual(events[2:], [('松', 'left'), ('松', '2')])
                    self.assertFalse(sender.thread.is_alive())
