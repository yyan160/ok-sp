"""只用合成的截图对象和捕获时间。"""
from contextlib import nullcontext
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import frame_gate, reconnect
from src.daily_flow.modules import daily_training, reward_ui


class Picture:
    shape = (1080, 1920, 3)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.now = 100.
        self.enterContext(patch.object(frame_gate, 'monotonic', new=lambda: self.now, create=True))
        window = NS(hwnd=1)
        self.checks, self.taken, self.lines = [], [], []
        self.native = NS(size=(1920, 1080), target=1, hwnd_window=window, check=lambda: self.checks.append('窗口'),
                         release_all=lambda: self.checks.append('松键'))
        self.executor = NS(method=NS(hwnd_window=window), _last_frame_time=0)
        self.task = NS(next_frame=self.capture, executor=self.executor, log_info=self.lines.append,
                       sleep=lambda _: None, _result_frames=[])
        self.gate = frame_gate.FrameGate()

    def feed(self, *samples):
        self.samples = iter(samples)

    def capture(self):
        frame, stamp, seconds = next(self.samples)
        self.now += seconds
        self.executor._last_frame_time = stamp
        self.taken.append(frame)
        return frame

    def read(self):
        return frame_gate.read_frame(self.gate, self.task, self.native, lambda: self.checks.append('急停'))

    def test_clock_change_in_middle_of_run(self):
        for back in (.01, 3, 7200, 0):
            with self.subTest(back=back):
                start = 10000.
                jump = start - back
                a, b, c, d = Picture(), Picture(), Picture(), Picture()
                self.gate = frame_gate.FrameGate()
                self.feed((a, start, 0), (b, jump, 0), (c, jump+.001, .1), (d, jump+.002, .1))
                self.assertIs(self.read(), a)
                self.assertIs(self.read(), c)
                self.assertTrue(self.gate.resumed)
                self.assertEqual(self.task._result_frames, [(self.gate, c)])
                self.assertIs(self.read(), d)
                self.assertFalse(self.gate.resumed)

    def test_last_object_and_refused_stamp_are_not_evidence(self):
        """上一张和刚拒掉的那张都不能再用。截图后端轮流复用两块内存时，换回来的那块配上新时间算新画面。"""
        a, b, c, d = [Picture() for _ in range(4)]
        self.feed((a, 1, 0), (b, 2, 0), (b, 5, 0), (c, 5, .1), (b, 6, .1), (a, 7, .1), (d, 8, .1))
        self.assertIs(self.read(), a)
        self.assertIs(self.read(), b)
        self.assertIs(self.read(), a)
        self.assertEqual(self.checks.count('松键'), 1)
        self.assertGreaterEqual(self.checks.count('急停'), 3)
        self.assertGreaterEqual(self.checks.count('窗口'), 3)
        self.assertIs(self.read(), d)

    def test_missing_stamp_or_picture_and_quiet_log(self):
        for n, stamp in enumerate((None, float('nan'), 0, 4)):
            good = Picture()
            self.feed((Picture() if n < 3 else None, stamp, 10 if n == 3 else 0), (good, n+1, .1))
            self.assertIs(self.read(), good)
            self.assertTrue(self.gate.resumed)
        self.assertEqual(self.lines, ['画面停了一下，已恢复，约 0.1 秒'] * 2)

    def test_missing_forever_and_late_success(self):
        for last in (None, Picture()):
            with self.subTest(last=last):
                self.taken.clear()
                self.feed((None, None, 0), (None, None, 1), (last, 4, 1.01))
                with self.assertRaisesRegex(RuntimeError, '未取得画面，停止输入。'):
                    self.read()
                self.assertEqual(len(self.taken), 3)
                self.assertIs(self.taken[-1], last)
                self.assertFalse(self.lines)

    def test_six_second_timeout_gets_one_bounded_read_without_prompt_clicks(self):
        timeouts = []
        def retry(time_out):
            timeouts.append(time_out)
            return None
        self.executor.next_frame = retry
        self.feed((None, None, 6))
        with self.assertRaisesRegex(RuntimeError, '未取得画面'):
            self.read()
        self.assertEqual(len(timeouts), 1)
        self.assertTrue(0 < timeouts[0] <= 2)

    def test_changed_binding_during_capture(self):
        def changed(time_out):
            self.executor.method.hwnd_window = NS(hwnd=2)
            return self.capture()
        self.executor.next_frame = changed
        self.feed((None, None, 0), (Picture(), 1, .1))
        with self.assertRaisesRegex(RuntimeError, '窗口'):
            self.read()
        self.assertFalse(self.lines)

    def test_guard_during_gap(self):
        def stop():
            raise RuntimeError(reason)
        for reason in ('F10', '窗口变化'):
            with self.subTest(reason=reason):
                self.feed((None, 0, 0), (Picture(), 1, .1))
                self.native.check = stop if reason == '窗口变化' else lambda: None
                with self.assertRaisesRegex(RuntimeError, reason):
                    frame_gate.read_frame(self.gate, self.task, self.native, stop if reason == 'F10' else lambda: None)
                self.assertIsNone(self.taken[-1])
                self.assertEqual(self.checks[-1], '松键')

    def test_released_f10_during_the_gap_ends_the_run(self):
        """停顿里按了一下 F10 又松开：画面随后恢复也不往下走，这一轮之后的每次检查都停。"""
        from src.daily_flow.key_runtime import check_key_runtime
        from src.daily_flow.window_retry import INTERRUPTIONS
        stop = '^按下 F10，停止本次前台操作$'
        self.task.start_time = 100.
        self.executor.check_enabled = lambda **kw: None
        self.addCleanup(INTERRUPTIONS.clear)

        def capture():
            if self.taken:                      # 重取画面的途中按了一下
                self.task._f10_run = self.task.start_time
            return self.capture()
        self.task.next_frame = capture
        for walking in (False, True):
            with self.subTest(walking=walking):
                self.task._f10_run = None
                self.taken.clear()
                self.checks.clear()
                self.feed((None, 0, 0), (None, 0, .1), (Picture(), 1, .1))
                guard = lambda: check_key_runtime(self.task)
                with self.assertRaisesRegex(RuntimeError, stop), reconnect.release_on_reconnect() if walking else nullcontext():
                    frame_gate.read_frame(self.gate, self.task, self.native, guard)
                self.assertEqual(self.taken, [None, None])
                self.assertIn('松键', self.checks)
                with self.assertRaisesRegex(RuntimeError, stop):
                    guard()

    def test_cursor_may_move_during_gap(self):
        """只重取画面，不点东西。进房间后游戏会把鼠标收走，不能当成手动接管。"""
        def moved():
            raise RuntimeError('光标偏移，停止点击。')
        self.native.clickable = moved
        good = Picture()
        self.feed((None, 0, 0), (good, 1, .1))
        self.assertIs(self.read(), good)

    def test_bad_size_during_retry_stops_immediately(self):
        wrong = NS(shape=(720, 1280, 3))
        self.feed((None, 0, 0), (wrong, 0, .1), (Picture(), 1, .1))
        with self.assertRaisesRegex(RuntimeError, '截图尺寸'):
            self.read()
        self.assertIs(self.taken[-1], wrong)

    def test_walk_unwinds_before_retry(self):
        def retry(time_out):
            self.assertEqual(self.checks[0], '松开方向键')
            return self.capture()
        self.feed((Picture(), 3, 0))
        first = self.read()
        self.feed((first, 4, 0), (Picture(), 5, .1))
        before = reconnect.recoveries()
        self.executor.next_frame = retry
        with reconnect.release_on_reconnect():
            try:
                self.read()
                self.fail('不应继续走')
            finally:
                self.checks.append('松开方向键')
        self.assertTrue(self.gate.resumed)
        self.assertEqual(reconnect.recoveries(), before+1)
        self.feed((Picture(), 6, .1))
        self.read()
        self.assertTrue(self.gate.resumed)

    def test_world_confirmation_starts_again(self):
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        self.task.in_world = lambda _: True
        gateway = NS(journal=NS(assert_clear=lambda: None), expired=lambda: False)
        with patch.object(daily_training, 'check_task_runtime', new=lambda _: None):
            self.assertTrue(daily_training._back_in_world(self.task, self.native, NS(assert_valid=lambda: None), gateway))
        self.assertEqual(len(self.taken), 4)

    def test_mode_training_and_estate_restart_confirmation(self):
        from src.daily_flow import battle_mode
        from src.daily_flow.modules import estate, training_nav, training_return
        from src.estate import HOME, View
        lease = NS(assert_valid=lambda: None)
        self.executor.feature_set = None
        self.executor.check_enabled = lambda **kw: None
        self.task.check_exit_policy = lambda: None
        gateway = NS(journal=NS(assert_clear=lambda: None), expired=lambda: False)

        def sample(value):
            self.read()
            return value

        for entry in ('简化模式', '历练入口', '历练返回', '地产入口', '地产返回'):
            with self.subTest(entry=entry):
                self.gate = frame_gate.FrameGate()
                self.taken.clear()
                self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
                if entry == '简化模式':
                    battle_mode.wait_page(lambda: sample(('world', None)), self.task.sleep, 'world')
                elif entry == '历练入口':
                    training_nav.prepare(self.task, self.native, lease, gateway.journal,
                                         lambda: sample(training_nav.Scene('list')), lambda: None)
                elif entry == '历练返回':
                    with patch.object(training_return, 'recognize', new=lambda *_: ('world', None)):
                        training_return.back(self.task, self.native, lease, gateway, None, settings=lambda: None)
                else:
                    def look():
                        return sample((View(HOME), (), ()))
                    with patch.object(estate, 'check_task_runtime', new=lambda _: None):
                        if entry == '地产入口':
                            estate.EstateModule._initial_page(self.task, look, lease)
                        else:
                            estate.EstateModule._return_page(self.task, look, lease, NS(observe=lambda v, _: v))
                self.assertEqual(len(self.taken), 4)

    def test_activity_navigation_rechecks_before_pressing(self):
        from src.daily_flow.modules import activity_nav
        self.task.info_set = lambda *_: None
        self.executor.feature_set = NS(feature_exists=lambda _: True)
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12, 13)])
        clicked = []
        self.native.activity_keys = lambda *_: clicked.append(len(self.taken))
        self.read()
        pages = iter([('interact', 'f'), ('interact', 'f'), ('ready', None)])
        with patch.object(activity_nav, 'observe', new=lambda *a, **kw: next(pages)):
            self.assertIsNone(activity_nav.navigate('vine', ('interact', 'f'), self.task, self.native,
                              NS(assert_clear=lambda: None), lambda: None, self.read, lambda _: None))
        self.assertEqual(clicked, [4])

    def test_training_goal_needs_two_fresh_reads(self):
        from src.daily_flow.modules import training_goal as goal
        self.task.info_set = lambda *_: None
        self.task.config = {goal.GOAL: True}
        self.executor.feature_set = None
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        page = goal.Goal('goal', None, (('纯化实验', 740),), only=False)
        with (patch.object(goal, 'open_session', new=lambda *a, **kw: NS(guard=lambda: None)),
              patch.object(goal, 'read_goal', new=lambda *_: page)):
            self.assertEqual(goal.choose(self.task, self.native, None, None, lambda *_: None), '纯化实验')
        self.assertEqual(len(self.taken), 4)

    def test_reward_reader_accepts_new_time_base(self):
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 7, 8, 9)])
        self.executor.feature_set = None
        reader = reward_ui.NativeReader(self.task, NS(native=self.native, guard=lambda: None),
                                        reward_ui.Profile(execution_scope=reward_ui.PC), 'mail')
        with patch('src.daily_flow.modules.pc_ui.read_pc', new=lambda *a, **kw: '邮件'):
            self.assertEqual(reader(), '邮件')
            self.assertEqual(reader(), '邮件')
            self.assertTrue(reader.gate.resumed)
            self.assertEqual(reader(), '邮件')
            self.assertFalse(reader.gate.resumed)

    def test_activity_exit_needs_a_fresh_pair(self):
        from src.daily_flow.modules import coffee_idle, vine_reward
        self.task.info_set = lambda *_: None
        journal = NS(assert_clear=lambda: None)
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        with patch('src.daily_flow.modules.vine_skip.result_action', return_value='exit'):
            self.assertEqual(vine_reward.leave_unpaid(self.task, self.native, journal, self.read, None, None), '')
        self.assertEqual(len(self.taken), 4)
        self.taken.clear()
        self.feed(*[(Picture(), stamp, .1) for stamp in (20, 20, 21, 22, 23, 24)])
        pressed = []
        self.native.send_reward_esc = lambda _: pressed.append(len(self.taken))
        self.native.click_client = lambda *_: None
        with (patch.object(coffee_idle.Player, 'step', return_value={'page': 'list'}),
              patch.object(coffee_idle.coffee_business, 'end_step', return_value={'page': 'workshop_exit', 'click': (1, 2)})):
            coffee_idle.finish(self.task, self.native, journal, self.read, lambda _: lambda *a: False, lambda: None)
        self.assertEqual(pressed, [4])

    def test_reward_observation_and_key_effect_require_a_new_pair(self):
        from src.daily_flow.modules import key_watch, reward_cycle
        from src.daily_flow.modules.reward_types import SIGN, Snapshot

        def look():
            self.read()
            return Snapshot(SIGN)

        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        module = NS(decision=lambda _: 'skip', result=lambda *a: None)
        with patch.object(reward_cycle, 'check_task_runtime', new=lambda _: None):
            reward_cycle.RewardModule.observe(module, self.task, look)
        self.assertEqual(len(self.taken), 4)

        class End:
            def __init__(self, profile):
                pass

            def execute(self, *args):
                return self.confirmed

        class Watch(key_watch.KeyWatch, End):
            goal = SIGN

            def effect(self, *_):
                return (SIGN,)

        self.taken.clear()
        self.feed(*[(Picture(), stamp, .1) for stamp in (20, 20, 21, 22)])
        watch = Watch(waiting=('菜单', '打开'))
        self.assertTrue(watch.execute(self.task, None, None, None, look))
        self.assertEqual(len(self.taken), 4)

    def test_gift_counts_do_not_span_a_gap(self):
        from src.daily_flow.modules import gift
        run = gift.GiftRun(self.task, self.native, None, NS(journal=None), None)
        run.guard = run.open_companions = lambda: None
        run.pick = lambda _, name: name
        page = NS(today=1, left=3)
        run.visit = lambda _: page
        self.executor.next_frame = lambda time_out: self.capture()
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        with (patch.object(gift.ui, 'gift_page', return_value=page),
              patch.object(gift, 'uid', return_value=1), patch.object(gift, 'account_mark', return_value='本人')):
            self.assertEqual(run.previous_counts('同伴', '本人'), (1, 3))
        self.assertEqual(len(self.taken), 4)

    def test_missing_capture_checks_guard_between_short_reads(self):
        waits = []
        def retry(time_out):
            waits.append(time_out)
            self.now += time_out
        self.executor.next_frame = retry
        self.feed((None, 0, 0))
        with (patch.object(frame_gate, 'sleep', new=lambda _: None, create=True),
              self.assertRaisesRegex(RuntimeError, '未取得画面')):
            self.read()
        self.assertLessEqual(max(waits), .1)
        self.assertAlmostEqual(sum(waits), 2)
        self.assertGreaterEqual(self.checks.count('急停'), len(waits))

    def test_gap_during_network_wait_after_releasing_keys(self):
        picture = Picture()
        self.feed((None, 0, .1), (picture, 12, .1))
        self.task.info_set = lambda *_: None
        with reconnect.release_on_reconnect():
            reconnect.wait(self.task, self.read, lambda: None)
        self.assertIs(self.taken[-1], picture)

    def test_estate_cycle_needs_two_fresh_home_frames(self):
        from src.estate import HOME, View
        from src.estate_run import EstateRun
        from tests.test_daily_flow_estate import FakeDriver, shared_cycle

        def read():
            self.read()
            return View(HOME), (), ()

        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11, 12)])
        flow = EstateRun(reconnect.monotonic())
        flow.returning = True
        cycle, _ = shared_cycle(read, flow, FakeDriver())
        self.assertTrue(cycle.home)
        self.assertEqual(len(self.taken), 4)

    def test_training_return_rechecks_after_stale_final_read(self):
        from src.daily_flow.modules import training_return
        self.executor.feature_set = None
        self.executor.check_enabled = lambda **kw: None
        self.task.check_exit_policy = lambda: None
        gateway = NS(journal=NS(assert_clear=lambda: None), expired=lambda: False)
        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 11, 11, 12, 13, 14, 15, 16)])
        sent = []
        self.native.send_reward_esc = lambda _: sent.append(len(self.taken))
        def page(*_):
            return ('world' if sent else 'menu', None)
        with patch.object(training_return, 'recognize', new=page):
            result = training_return.back(self.task, self.native, NS(assert_valid=lambda: None),
                                          gateway, None, settings=lambda: None)
        self.assertEqual(sent, [6])
        self.assertEqual(result, 'world')

    def test_reward_escape_and_scroll_restart_after_a_gap(self):
        from src.daily_flow.modules import pc_cycle
        from src.daily_flow.modules.reward_types import ROAM, Snapshot
        page = Snapshot(ROAM)

        def stable(test, budget, **_):
            previous = False
            for _ in range(budget):
                self.read()
                ready = test(page)
                if previous and ready:
                    return page
                previous = ready

        self.feed(*[(Picture(), stamp, .1) for stamp in (10, 10, 11)])
        self.assertEqual(pc_cycle._read_one(stable), page)
        self.assertIsNone(pc_cycle._read_one(stable))

        self.taken.clear()
        self.feed(*[(Picture(), stamp, .1) for stamp in (20, 21, 21, 22, 23, 24, 25)])
        paging = NS(ready=lambda *_: True, settled=False, step=lambda *_: None)
        with patch.object(pc_cycle.roam_paging, 'same_list', new=lambda a, b: a == b):
            pc_cycle._turn_roam_page(None, page, paging, 0, self.task, stable, None)
        self.assertEqual(len(self.taken), 7)

    def test_roam_total_must_stop_changing_after_the_gap(self):
        from src.daily_flow.modules import roam_reader as roam
        before, current = NS(), NS(payload=(60,))
        arrived = roam.Arrival(before, lambda: self.now)
        self.feed((Picture(), 1, 0), (Picture(), 1, 0), (Picture(), 2, 1.6), (Picture(), 3, 2))
        with patch.object(roam, 'receipt_evidence', return_value=(roam.SWEPT, None)):
            self.read()
            self.assertFalse(arrived(current))
            self.read()
            self.assertFalse(arrived(current))
            self.read()
            self.assertTrue(arrived(current))
