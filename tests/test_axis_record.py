"""打轴录制。按键和画面独立到达，回放用发送器的模拟时钟。"""
from random import Random
import unittest
from unittest.mock import patch

from src.daily_flow import axis, axis_record
from src.daily_flow.axis_play import Play, Seen
from src.daily_flow.axis_record import Recording
from src.daily_flow.axis_sender import Clock, Replay

TEAM = ('灰姑娘', '考狄莱', '馨西亚二世', '库拉蒂')


def record(keys, pictures, end):
    raw = Recording(TEAM)
    for args in pictures:
        raw.look(*args)
    for at, key, duration in keys:
        raw.press(key, at)
        raw.release(key, at+duration)
    raw.keys.sort()
    raw.end = end
    return raw


def steps(found):
    return [(s.kind, s.slot or s.seconds) for s in found.steps]


def rotation():
    keys, pictures = [], []
    for t in (0, 24):
        keys += [(t, 'lmb', .05), (t+.1, 'lmb', 21.9), (t+1, '3', .05), (t+8, '4', .05),
                 (t+16, '2', .05), (t+22.3, 'lmb', 1.7)]
        for i in range(240):
            slot = 2 if i < 11 or i >= 161 else 3 if i < 81 else 4
            pictures.append((t+i/10, Seen(slot, full=i == 80)))
    return record(keys, pictures, 48)


def long_recordings():
    random = Random(615)
    turn = [(key, .08) for slot in '2341' for key in
            (slot, 'e', 'lmb', 'lmb', 'q', 'lmb', 'shift', 'lmb', 'e', 'lmb', 'lmb', 'shift', 'f', 'lmb', 'lmb')]
    for name, presses in (
            ('同键', [('lmb', .4)]*400),
            ('交替', [('e' if i%2 else 'lmb', random.choice((.3, .45, .8))) for i in range(400)]),
            ('随机', [(random.choice(('lmb', 'e', 'q', 'shift', 'f')), .08) for _ in range(400)]),
            ('六轮多四十格', turn*6+turn[:40])):
        keys, pictures, slot = [], [], 1
        for i, (key, duration) in enumerate(presses):
            at = i*.9
            keys.append((at, key, duration))
            pictures.append((at, Seen(slot, skill=True, ultimate=True, finish=True)))
            if key.isdigit():
                slot = int(key)
            pictures.append((at+.15, Seen(slot)))
        yield name, record(keys, pictures, 360.)


class RecordTests(unittest.TestCase):
    def test_replay_does_not_scan_back_to_the_start_on_each_picture(self):
        order = axis.Axis(opening=(axis.make('switch', 2),),
                          loop=(axis.make('switch', 1),)+(axis.make('attack'),)*400)
        with patch.object(axis.Axis, 'at', wraps=order.at) as at:
            for i in range(1, 402):
                self.assertEqual(order.slot(i), 1)
            self.assertLessEqual(at.call_count, 2*len(order.steps))
        self.assertEqual((order.entry(0), order.entry(401), order.entry(802)), (0, 1, 402))

    def test_replay_reuses_timer_type_but_cancels_only_one_alarm(self):
        clock, events = Clock(), []
        first = clock.timer(.1, events.append, (1,))
        second = clock.timer(.2, events.append, (2,))
        self.assertIs(type(first), type(second))
        first.start()
        second.start()
        first.cancel()
        clock.advance(.2)
        self.assertEqual(events, [2])

    def test_long_recordings_bound_comparisons_and_keep_the_tail(self):
        same = axis_record._same

        def counted(a, b):
            nonlocal calls
            calls += 1
            self.assertLessEqual(calls, 60000)
            return same(a, b)

        for name, raw in long_recordings():
            with self.subTest(name=name), patch.object(axis_record, '_same', counted):
                calls = 0
                order = raw.order()
                self.assertEqual((raw.total, raw.omitted), (400, 0))
                actions = raw._actions()
                self.assertEqual(len(actions), 400)
                if name == '六轮多四十格':
                    self.assertTrue(raw.repeats)
                    self.assertEqual([s.kind for s in order.loop if s.kind != 'wait'],
                                     ['switch']+[a.kind for a in actions[-60:]])
                    self.assertEqual(order.opening, axis_record._section(axis_record._cells(actions)[:40]))
                elif name == '同键':
                    self.assertEqual([s.kind for s in order.loop], ['switch', 'charge', 'wait', 'charge', 'wait'])
                else:
                    self.assertFalse(raw.repeats)
                    self.assertEqual(order.loop, axis_record._section(axis_record._cells(actions)))

    def test_search_limit_keeps_all_actions_even_when_a_loop_would_match(self):
        raw = rotation()
        with patch.object(axis_record, 'MAX_COMPARISONS', 3):
            order = raw.order()
        self.assertFalse(raw.repeats or order.opening)
        self.assertEqual(order.loop, axis_record._section(axis_record._cells(raw._actions())))

    def test_long_run_of_identical_keys_counts_previous_rounds_too(self):
        actions = [axis_record.Action('charge', 1, i, i+.5) for i in range(600)]
        self.assertIsNone(axis_record._split(axis_record._cells(actions), actions))

    def test_taps_pause_and_long_presses(self):
        keys = [(0, 'lmb', .05), (.1, 'lmb', .05), (.2, 'lmb', .1), (.55, 'lmb', .67), (1.55, 'e', .82)]
        raw = record(keys, [(i/10, Seen(1, skill=True)) for i in range(25)], 2.5)
        order = raw.order()
        self.assertFalse(raw.repeats or order.opening)      # 没有重复，整段当作循环，直接能用
        self.assertEqual(axis.check(order), [])
        self.assertEqual(steps(order), [('switch', 1), ('attack', .3), ('wait', .25), ('charge', .67),
                                        ('wait', .33), ('hold_skill', .82)])
        fixed = axis_record.mark_loop(order, 3)
        self.assertEqual(fixed.opening, order.loop[:3])
        self.assertEqual(fixed.loop, (axis.Step('switch', 1), *order.loop[3:]))
        self.assertEqual(axis.parse(axis.dump(fixed)), fixed)

    def test_mark_loop_rejects_a_loop_with_only_a_switch(self):
        order = axis.parse('队伍: 灰姑娘, 考狄莱\n1 普攻 1秒\n2')
        with self.assertRaisesRegex(axis.AxisError, '循环里至少'):
            axis_record.mark_loop(order, 2)

    def test_keys_use_the_picture_at_press_and_only_confirmed_switch_counts(self):
        keys = [(0, '3', .05), (.6, 'e', .05), (.69, 'e', .05), (.75, '2', .05),
                (1., 'e', .05), (1.2, 'f', .05), (1.5, 'f', .05), (1.8, 'q', .05), (2.3, 'q', .05)]
        pictures = [(0, Seen(1)), (.4, Seen(1)), (.6, Seen(1, skill=True, full=True)),
                    (.95, Seen(2, skill_dark=True)), (1.4, Seen(2, finish=True)), (1.75, Seen(2, ultimate=True)),
                    (2., Seen(2, ultimate_dark=True))]
        order = record(keys, pictures, 3).order()
        self.assertEqual([s.kind for s in order.steps if s.kind != 'wait'],
                         ['switch', 'skill', 'ambush', 'finish', 'ultimate'])
        self.assertTrue(order.steps[2].joined)
        self.assertFalse(any(s.optional for s in order.steps))

    def test_defence_count_and_planned_shift(self):
        keys = [(0, 'rmb', .05), (.4, 'shift', .05), (1., 'shift', .05)]
        raw = record(keys, [(0, Seen(1)), (.4, Seen(1), True), (.8, Seen(1))], 1.2)
        self.assertEqual(steps(raw.order()), [('switch', 1), ('dodge', 0)])
        self.assertEqual(raw.omitted, 2)

    def test_same_key_lit_again_is_not_lost(self):
        keys = [(0, 'e', .05), (.6, 'e', .05)]
        raw = record(keys, [(0, Seen(1, True)), (.2, Seen(1)), (.6, Seen(1, True))], 1.)
        self.assertEqual(steps(raw.order()), [('switch', 1), ('skill', 0), ('wait', .3), ('skill', 0)])

    def test_opening_and_median_only_when_the_lengths_match(self):
        for length, repeats in ((.9, True), (.95, False)):
            keys = [(0, 'e', .05), (.3, '2', .05), (.4, 'lmb', .5), (.9, '1', .05),
                    (1., '2', .05), (1.1, 'lmb', length), (1.1+length, '1', .05)]
            pictures = [(0, Seen(1, True)), (.4, Seen(2)), (1., Seen(1)), (1.1, Seen(2)),
                        (1.5, Seen(2)), (2.1, Seen(1))]
            raw = record(keys, pictures, 2.2)
            order = raw.order()
            self.assertEqual(raw.repeats, repeats)
            self.assertEqual(bool(order.opening), repeats)
            if repeats:
                self.assertEqual([s.kind for s in order.opening], ['switch', 'skill'])
                self.assertEqual(order.loop[1], axis.Step('charge', seconds=.7))

    def test_rounds_match_whether_the_wheel_was_full_or_not(self):
        def play(full):
            keys, pictures = [], []
            for n in range(3):
                t = n*4
                keys += [(t, '2', .05), (t+.6, 'lmb', .6), (t+2, '1', .05), (t+2.5, 'lmb', .7)]
                pictures += [(t, Seen(1, full=full[n])), (t+.1, Seen(2)), (t+1.9, Seen(2)), (t+2.1, Seen(1)), (t+3.9, Seen(1))]
            raw = record(keys, sorted(pictures, key=lambda p: p[0]), 12)
            return raw, raw.order()
        for full, kind in (((True, False, False), 'switch'), ((True, True, True), 'ambush')):
            with self.subTest(full=full):
                raw, order = play(full)
                self.assertTrue(raw.repeats)
                self.assertEqual([s.kind for s in order.loop if s.switches], [kind, 'switch'])
                self.assertEqual([s.kind for s in order.loop if s.kind != 'wait'], [kind, 'charge', 'switch', 'charge'])

    def test_a_press_still_held_at_the_end_is_closed_at_the_cut(self):
        keys = [(0, '2', .05), (.5, 'lmb', .6), (1.5, 'lmb', 3), (2., '3', .05)]
        raw = record(keys, [(0, Seen(1)), (.1, Seen(2)), (1.9, Seen(2)), (2.1, Seen(3)), (2.9, Seen(3))], 3)
        raw.keys = [k for k in raw.keys if k != (4.5, 'lmb', False)]
        order = raw.order()
        self.assertFalse(raw.repeats)
        self.assertEqual(axis.check(order), [])
        self.assertEqual(steps(order)[-5:], [('hold', 0), ('wait', .5), ('switch', 3), ('wait', .9), ('release', 0)])
        self.assertEqual(raw.total, 4)
        self.assertEqual(raw.omitted, 0)

    def test_a_short_pause_cannot_move_the_second_tap(self):
        keys = [(0, '2', .05), (.5, 'lmb', .05), (.65, 'lmb', .05), (.95, 'e', .05)]
        order = record(keys, [(0, Seen(1)), (.1, Seen(2, skill=True)), (.9, Seen(2, skill=True))], 2).order()
        self.assertEqual(order.loop[2], axis.Step('attack', seconds=.3, taps=2))
        self.assertEqual(order.loop[3], axis.Step('wait', seconds=.15))

    def test_optional_only_for_a_skill_missing_in_another_round(self):
        for key in ('e', 'q', 'f'):
            with self.subTest(key):
                keys = [(0, '2', .05), (.1, key, .05), (.4, 'lmb', .6), (1., '1', .05),
                        (1.5, '2', .05), (1.6, 'lmb', .6), (2.2, '1', .05)]
                pictures = [(0, Seen(1)), (.1, Seen(2, skill=True, ultimate=True, finish=True)),
                            (.5, Seen(2)), (1., Seen(2)), (1.1, Seen(1)), (1.6, Seen(2)),
                            (2., Seen(2)), (2.3, Seen(1))]
                order = record(keys, pictures, 3).order()
                self.assertEqual([s.key for s in order.loop if s.optional], [key])

    def test_first_round_without_skill_and_three_different_lengths(self):
        keys, pictures = [], []
        for start, length in ((0, .6), (2, .7), (4, 1.)):
            keys.append((start, '2', .05))
            if start:
                keys.append((start+.1, 'e', .05))
            keys += [(start+.4, 'lmb', length), (start+1.4, '1', .05)]
            pictures += [(start, Seen(1)), (start+.1, Seen(2, skill=True)), (start+.5, Seen(2)),
                         (start+1., Seen(2)), (start+1.5, Seen(1))]
        order = record(keys, pictures, 6).order()
        self.assertEqual([s.kind for s in order.loop if s.optional], ['skill'])
        self.assertEqual([s.seconds for s in order.loop if s.kind == 'charge'], [.7])
        self.assertFalse(order.opening)

    def test_refused_switch_does_not_split_held_button(self):
        raw = record([(0, 'lmb', .8), (.2, '2', .05)],
                     [(0, Seen(1)), (.4, Seen(None)), (.7, Seen(1))], 1.)
        self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', .8)])

    def test_live_rhythm_and_the_old_order_in_both_modes(self):
        # 12 月 27 日的三段记录。只取相对间隔和次数，合成三轮，画面每隔一段时间才来。
        old = axis.parse('队伍: 甲, 乙, 丙, 丁\n2 等待 0.45秒, 普攻 1.05秒, 按住普攻, 等待 0.45秒\n'
                         '3 等待 0.55秒\n4 等待 0.55秒\n2 等待 0.3秒, 松开普攻, 等待 1.2秒\n'
                         '3 等待 0.5秒, 普攻 2.15秒, 技能, 等待 0.7秒\n1 等待 0.5秒, 普攻 2秒, 等待 0.55秒')
        keys = []
        for t in (0, 12.18, 24.36):
            keys += [(t+at, key, .08) for at, key in ((0, '2'), (2.14, '3'), (2.82, '4'), (3.5, '2'),
                                                       (5.17, '3'), (7.98, 'e'), (8.96, '1'))]
            keys.append((t+1.71, 'lmb', 2.28))
            for first, count in ((.64, 4), (5.85, 8), (9.65, 8)):
                keys.extend((t+first+i*.267, 'lmb', .13) for i in range(count))
        keys.sort()
        switches = [(t+.15, int(k)) for t, k, _ in keys if k.isdigit()]
        for dt in (.05, .1, .2, .4, .48):
            pictures = []
            for i in range(int(36.1/dt)+1):
                t = i*dt
                slot = next((slot for at, slot in reversed(switches) if at <= t), 1)
                pictures.append((t, Seen(slot, skill=5.4 < t%12.18 < 8.01)))
            if dt == .1:
                # 旧回放截到第三轮第一次长按，前两轮各 54 次，再加 12 次。
                before = self.replay(old, pictures, 27)
                self.assertEqual(sum(op == 'down' and k == 'left' for _, op, k in before), 120)
            for simple in (False, True):
                with self.subTest(dt=dt, simple=simple):
                    raw = record(keys, pictures, 36.1)
                    raw.simple = simple
                    order = raw.order()
                    self.assertTrue(raw.repeats)
                    self.assertEqual([s.taps for s in order.loop if s.taps], [4, 8, 8])
                    self.assertEqual(axis.parse(axis.dump(order)), order)
                    self.assertEqual((raw.total, raw.omitted), (84, 0))
                    if dt == .48:  # 断帧超过 0.45 秒，保护松键，不能报成完全一样。
                        self.assertIsNotNone(raw.problem)
                        self.assertIn('第 1 轮', raw.report)
                        continue
                    self.assertEqual(raw.played, 84, raw.report)
                    slack = .06 if dt == .4 else .03     # 四成秒才来一张画面时，换人后的第一下会晚一点
                    self.assertLess(raw.largest, slack)
                    self.assertLess(raw.middle, .01)
                    self.assertIn('按键一下不差', raw.report)
                    events = self.replay(order, pictures, 36.1, simple)
                    left = [t for t, op, k in events if op == 'down' and k == 'left']
                    self.assertEqual(len(left), 63)
                    expected = [t for t, k, _ in keys if k == 'lmb']
                    self.assertLess(max(abs(a-b) for a, b in zip(left, expected)), slack)

    def test_bad_draft_does_not_try_to_replay_an_empty_rotation(self):
        raw = record([(0, '2', .08)], [(0, Seen(1)), (.1, Seen(2))], .5)
        self.assertEqual(steps(raw.order()), [('switch', 2)])
        self.assertIn('暂时不能核对', raw.report)

    def test_counted_rounds_keep_the_pace_even_when_the_count_matches(self):
        keys = []
        for start, gap in ((0, .14), (2, .23)):
            keys.extend((start+i*gap, 'lmb', .06) for i in range(4))
            keys.append((start+1, 'lmb', .6))
        raw = record(keys, [(i/10, Seen(1)) for i in range(40)], 3.7)
        order = raw.order()
        self.assertEqual([s.taps for s in order.loop if s.taps], [4, 4])
        self.assertFalse(raw.repeats)
        self.assertLess(raw.largest, .03)

    def test_center_taps_between_rounds_and_keep_the_loop_length(self):
        keys = []
        for start, first in ((0, .62), (2, .66), (4, .66)):
            keys.append((start, 'lmb', .31))
            keys.extend((start+first+.2*i, 'lmb', .08) for i in range(4))
        raw = record(keys, [(i/10, Seen(1)) for i in range(60)], 5.7)
        order = raw.order()
        self.assertTrue(raw.repeats)
        self.assertEqual(sum(s.seconds for s in order.loop), 2.)
        self.assertAlmostEqual(raw.largest, .02)
        self.assertIsNone(raw.problem)

    def test_uneven_taps_split_and_frequent_replans_never_add_a_tap(self):
        times = (0, .11, .35, .46, .77, .87, 1.)
        for simple in (False, True):
            raw = record([(t, 'lmb', .07) for t in times], [(0, Seen(1)), (.4, Seen(1)),
                         (.45, Seen(1)), (.85, Seen(1)), (1., Seen(1))], 1.06)
            raw.simple = simple
            order = raw.order()
            self.assertGreater(len(order.loop), 2)
            self.assertEqual(sum(s.taps for s in order.loop), len(times))
            self.assertEqual(raw.played, len(times))
            self.assertLess(raw.largest, .03)
            self.assertIsNone(raw.problem)

    def test_verify_counts_the_last_tap_even_if_a_picture_arrives_before_its_callback(self):
        class LateReplay(Replay):
            def __init__(self, play):
                super().__init__(play)
                self.clock.timer(.07, setattr, (self.clock, 'now', .105)).start()

        keys = [(i*.025, 'lmb', .01) for i in range(4)]+[(.1, 'shift', .05)]
        raw = record(keys, [(t, Seen(1)) for t in (0, .071, .2)], .35)
        with patch.object(axis_record, 'Replay', LateReplay):
            order = raw.order()
        self.assertEqual([s.taps for s in order.loop if s.taps], [4])
        self.assertEqual(raw.played, 5, raw.report)
        self.assertIsNone(raw.problem, raw.report)

    def test_every_skip_has_a_reason_even_without_a_usable_order(self):
        keys = [(-.1, '1', .03), (0, 'shift', .08), (.1, 'rmb', .05), (.2, '2', .03),
                (.3, 'e', .03), (.8, 'q', .04), (.9, 'q', .04), (2, 'lmb', .04)]
        raw = record(keys, [(0, Seen(1), True), (.7, Seen(1, ultimate=True))], 1.)
        raw.ignored['游戏不在前台'] += 1
        for _ in range(2):
            order = raw.order()
            self.assertEqual(steps(order), [('switch', 1), ('ultimate', 0)])
            self.assertEqual((raw.total, raw.omitted), (9, 8))
            self.assertEqual(raw.reasons, dict.fromkeys(('还没看到战斗', '提示闪避', '化解', '切人未确认',
                                                        '技能没亮', '重复按绝技', '战斗已结束', '游戏不在前台'), 1))
        raw.keys.clear()
        self.assertIsNone(raw.order())
        self.assertIn('按了 1 下，入轴 0 下，略过 1 下', raw.summary())

    def test_flash_wheel_confirmation_and_two_keys_in_one_picture(self):
        raw = record([(0, 'lmb', .05), (1., '2', .05), (1.11, 'lmb', .05), (1.21, 'lmb', .05)],
                     [(0, Seen(1)), (.2, Seen()), (1.8, Seen(2))], 2.)
        order = raw.order()
        self.assertEqual([s.slot for s in order.loop if s.switches], [1, 2])
        self.assertEqual([s.taps for s in order.loop if s.taps], [1, 2])
        self.assertEqual((raw.total, raw.omitted), (4, 0))

    def test_a_tail_after_two_rounds_or_different_counts_cannot_disappear(self):
        raw = rotation()
        raw.look(48, Seen(2))
        raw.press('lmb', 48.01)
        raw.end = 48.09
        order = raw.order()
        self.assertEqual(order.loop[-1].taps, 1)
        self.assertEqual((raw.total, raw.played), (13, 13))
        raw = record([(0, 'lmb', .05), (.2, 'lmb', .05), (.6, 'lmb', .5),
                      (1.5, 'lmb', .05), (1.7, 'lmb', .05), (1.9, 'lmb', .05), (2.1, 'lmb', .5)],
                     [(i/10, Seen(1)) for i in range(27)], 2.6)
        self.assertEqual([s.taps for s in raw.order().steps if s.taps], [2, 3])

    def test_compare_every_round_to_the_median_and_mark_the_first_difference(self):
        keys = [(t, 'lmb', duration) for t, duration in ((0, .5), (1, .7), (2, .5), (3, .7), (4, .82), (5, .7))]
        raw = record(keys, [(i/10, Seen(1)) for i in range(60)], 5.8)
        order = raw.order()
        self.assertTrue(raw.repeats)
        self.assertEqual(order.loop[1].seconds, .5)
        self.assertEqual(raw.problem, 1)
        self.assertIn('第 3 轮循环第 2 格', raw.report)
        self.assertAlmostEqual(raw.largest, .32)
        self.assertEqual(raw.played, 6)

    def replay(self, order, pictures, end, simple=False):
        sender = Replay(Play(order))
        sim = sender.clock
        try:
            for at, seen, *_ in pictures:
                if at >= end:
                    break
                sim.advance(at)
                sender.fill(seen, simple, False)
            sim.advance(end-.001)
            sender.check()
        finally:
            sender.close()
        return [(round(e.at, 3), 'down' if e.down else 'up', e.key) for e in sender.events]

    def test_24_second_rotation_holds_across_three_switches(self):
        raw = rotation()
        order = raw.order()
        self.assertFalse(order.opening)
        self.assertEqual(axis.check(order), [])
        self.assertEqual(steps(order), [('switch', 2), ('attack', .1), ('hold', 0), ('wait', .9),
                                        ('switch', 3), ('wait', 6.85), ('ambush', 4), ('wait', 7.85),
                                        ('switch', 2), ('wait', 5.85), ('release', 0), ('wait', .3), ('charge', 1.7)])
        events = self.replay(order, raw.pictures, 48)
        self.assertEqual([(t, key) for t, op, key in events if op == 'down'],
                         [(t, 'left' if key == 'lmb' else key) for t, key, down in raw.keys if down])
        self.assertIn((22., 'up', 'left'), events)

    def test_uneven_frames_keep_recorded_key_times_in_both_modes(self):
        keys = [(0, 'lmb', .05), (.5, 'e', .05), (1.2, 'shift', .05), (1.8, 'e', .45), (2.5, '2', .05)]
        pictures = [(t, Seen(1 if t < 2.6 else 2, skill=t < .6 or t >= 1.55))
                    for t in (0, .05, .2, .6, .85, 1., 1.3, 1.55, 1.9, 2.05, 2.2, 2.6)]
        raw = record(keys, pictures, 2.7)
        order = axis_record.mark_loop(raw.order(), 0)
        for simple in (False, True):
            events = self.replay(order, raw.pictures, 2.65, simple)
            self.assertEqual([(t, k) for t, op, k in events if op == 'down'],
                             [(t, 'left' if k == 'lmb' else k) for t, k, _ in keys])


if __name__ == '__main__':
    unittest.main()
