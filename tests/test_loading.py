"""用合成金环和假时钟模拟读盘，不连接游戏。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src import log_overlay
from src.daily_flow import activities, failure, loading, reconnect
from src.daily_flow.modules import activity_nav, bounty, daily_training, go_home, pc_ui, street_hunt, training_run
from src.daily_flow.modules.reward_types import Snapshot
from src.daily_flow.window_retry import INTERRUPTIONS
from tests.test_daily_flow_estate import FakeDriver, FakeExecutor, load_task


def ring():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    cv2.circle(frame, (1849, 985), 23, (110, 188, 238), 3)
    return frame


class LoadingTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.sent, self.messages, self.pages = [], [], []
        self.enterContext(patch.object(reconnect, 'wall_time', lambda: self.now))
        self.addCleanup(reconnect._spent.reset, reconnect._spent.set(0.))
        self.addCleanup(reconnect._recoveries.reset, reconnect._recoveries.set(0))
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.native = FakeDriver()
        self.native.click_client = lambda name, point, guard: self.sent.append(name)
        self.executor = FakeExecutor(self.native)
        self.executor.ocr_lib = lambda _: self
        self.executor.next_frame = self.capture
        self.lease = NS(assert_valid=lambda: None)
        self.journal = NS(assert_clear=lambda: None)
        self.rows = [('65%', .98)]
        self.task = NS(executor=self.executor, sleep=self.sleep, next_frame=self.capture,
                       main_page=self.page, in_world=lambda *a: self.page(*a) == go_home.HOME,
                       info_set=lambda key, value: self.messages.append(value),
                       stop_exceptions=(), log_warning=lambda text, **kw: self.messages.append(text),
                       ocr=lambda **kw: [NS(name='网络重新连接中')] if self.here == '重连' else [])
        self.frames = [ring(), ring()]
        self.scene = lambda: '加载' if self.now < 60 else '世界'

    def sleep(self, seconds):
        self.now = round(self.now+seconds, 4)
        self.assertLess(self.now, 200)

    def ocr(self, line, det):
        self.assertFalse(det)
        self.assertEqual(line.shape, (21, 41, 3))
        return [self.rows]

    def capture(self):
        self.here = self.scene()
        self.executor._last_frame_time += 1
        frame = self.frames[int(self.executor._last_frame_time) % 2]
        if self.here not in ('加载', '重连'):
            frame[955:1016, 1819:1880] = 0
        else:
            cv2.circle(frame, (1849, 985), 23, (110, 188, 238), 3)
        frame[625:645, 900:960] = 160 if self.here == '重连' else 0
        return frame

    def page(self, *_):
        self.pages.append(self.here)
        return go_home.HOME if self.here == '世界' else None

    def home(self):
        go_home.HomeRun(self.task, self.native, self.lease, self.journal).run()

    def test_ring_and_one_confident_percent_are_both_required(self):
        frame = ring()
        for text in ('0%', '65%', '100%'):
            self.rows = [(text, .95)]
            self.assertEqual(loading.loading_percent(frame, self.task), text)
        for rows in ([], [('65', .98)], [('101%', .99)], [('65%', .8)], [('65%', .98)]*2):
            self.rows = rows
            self.assertIsNone(loading.loading_percent(frame, self.task))
        self.rows = [('65%', .98)]
        for blank in (np.zeros_like(frame), np.full_like(frame, (110, 188, 238)), frame//3):
            self.assertIsNone(loading.loading_percent(blank, self.task))

    def test_still_percent_then_two_new_world_frames(self):
        self.scene = lambda: '加载' if 0 < self.now < 60 else '世界'
        self.home()
        self.assertEqual(self.pages, ['世界']*3)
        self.assertFalse(self.sent)
        message = '游戏正在加载（65%），等它读完'
        self.assertEqual(self.messages, [message])
        self.assertEqual(log_overlay.translate('任务', 'info_set 加载进度 '+message)[1], message)

    def test_loading_cap(self):
        def slow_load():
            self.rows = [('65%' if self.now < 70 else '96%', .98)]
            return '加载' if self.now < 130 else '世界'

        self.scene = slow_load
        with self.assertRaisesRegex(RuntimeError, '加载.*120') as error:
            self.home()
        self.assertEqual(self.now, 120)
        self.assertEqual(self.messages, ['游戏正在加载（65%），等它读完', '游戏正在加载（96%），等它读完'])
        for prefix in ('', '开始前没有回到大世界：', '做完后没有回到大世界：'):
            self.assertEqual(failure.known_cause(prefix+str(error.exception)).kind, failure.Kind.TIMEOUT)
        self.assertEqual(INTERRUPTIONS.hard_stop, str(error.exception))
        self.assertEqual(failure.stop_cause(INTERRUPTIONS.hard_stop).kind, failure.Kind.TIMEOUT)
        self.assertFalse(self.sent)

    def test_unknown_time_is_never_reset(self):
        for duration in (0, 60):
            self.now = 0.
            self.scene = lambda: '加载' if 10 <= self.now < 10+duration else '未知'
            with self.assertRaisesRegex(RuntimeError, '没有认出能退回大世界'):
                self.home()
            self.assertEqual(self.now, 25+duration)
            self.assertFalse(self.sent)

    def test_loading_cap_includes_earlier_pauses_and_the_last_frame(self):
        for end in (121, 130):
            self.now = 0.
            INTERRUPTIONS.clear()
            self.scene = lambda: '未知' if 60 <= self.now < 61 else '加载' if self.now < end else '世界'
            with self.subTest(end=end), self.assertRaisesRegex(RuntimeError, loading.LOAD_TIMEOUT):
                self.home()
            self.assertEqual(self.now, 121)
            self.assertFalse(self.sent)

    def test_loading_during_exit_or_recheck_never_repeats_the_click(self):
        for begin in (.2, 1.7):
            self.now, self.sent = 0., []
            self.scene = lambda: '加载' if begin <= self.now < 60 else '结算'
            with (self.subTest(begin=begin), patch.object(go_home, 'leave_button', new=lambda *_: (626, 988)),
                  self.assertRaisesRegex(RuntimeError, '没有退回大世界')):
                self.home()
            self.assertEqual(self.sent, ['home_back'])

    def test_unclaimed_result_after_loading_is_left_alone(self):
        self.scene = lambda: '加载' if self.now < 60 else '结算'
        with (patch.object(go_home, 'leave_button', new=lambda *_: (626, 988)),
              self.assertRaisesRegex(RuntimeError, go_home.UNCLAIMED)):
            go_home.HomeRun(self.task, self.native, self.lease, self.journal, leave=False).run()
        self.assertFalse(self.sent)

    def test_f10_takeover_and_total_deadline(self):
        for name, owner, key in (('F10', self.native, 'check'), ('总超时', self.task, 'check_exit_policy')):
            def stop():
                if self.now >= .5:
                    raise RuntimeError(name)

            self.now = 0.
            with patch.object(owner, key, new=stop, create=True), self.assertRaisesRegex(RuntimeError, name):
                self.home()
            self.assertEqual(self.now, .5)
            self.assertFalse(self.sent)

    def test_cursor_may_move_while_loading(self):
        """等加载时不点东西，鼠标离开上次点的位置也接着等。"""
        def moved():
            raise RuntimeError('光标偏移，停止点击。')
        self.scene = lambda: '加载' if self.now < 60 else '世界'
        with patch.object(self.native, 'clickable', new=moved, create=True):
            self.home()
        self.assertFalse(self.sent)

    def test_reconnect_during_loading(self):
        self.scene = lambda: '重连' if 50 <= self.now < 70 else '加载' if self.now < 130 else '世界'
        self.home()
        self.assertEqual(self.pages, ['世界', '世界'])
        self.assertIn(reconnect.RESUMED, self.messages)
        self.assertFalse(self.sent)

    def test_window_change_and_network_timeout_take_priority(self):
        def changed():
            if self.now >= .5:
                self.executor.method.hwnd_window = None
            return '加载'

        self.scene = changed
        with self.assertRaisesRegex(RuntimeError, '窗口或客户区变化'):
            self.home()
        self.assertEqual(self.now, .6)  # 取帧时换了窗口，下次取帧前就停
        self.executor.method.hwnd_window = self.native.hwnd_window
        self.scene = lambda: '加载' if self.now < 70 else '重连'
        with self.assertRaisesRegex(reconnect.NetworkTimeout, '网络一直在重新连接'):
            self.home()
        self.assertEqual(self.now, 130)
        self.assertFalse(self.sent)

    def test_result_exit_then_slow_loading_and_delayed_world(self):
        self.scene = lambda: '结算' if not self.sent else '加载' if self.now < 60 else '未知' if self.now < 65 else '世界'
        def exit_button(*_):
            if self.here == '结算':
                return 626, 988
        with patch.object(go_home, 'leave_button', new=exit_button):
            self.home()
        self.assertEqual(self.sent, ['home_back'])
        self.assertNotIn('加载', self.pages)
        self.assertEqual(self.pages[-2:], ['世界', '世界'])

    def test_daily_return_and_training_handoff(self):
        daily = go_home.DailyHome(self.task, self.native, self.lease, self.journal, lambda: None)
        self.task.daily_start_page = self.page
        self.assertEqual(daily.run(), go_home.HOME)
        self.now = 0.
        gateway = NS(journal=self.journal, expired=lambda: False)
        self.assertTrue(daily_training._back_in_world(self.task, self.native, self.lease, gateway))
        self.assertEqual(self.pages, ['世界']*4)

    def test_daily_loading_does_not_allow_another_escape_on_the_same_page(self):
        daily = go_home.DailyHome(self.task, self.native, self.lease, self.journal, lambda: None)
        self.native.send_reward_esc = lambda guard: self.sent.append('Esc')
        self.scene = lambda: '加载' if self.sent and self.now < 60 else '邮件'
        self.task.daily_start_page = lambda _: self.here
        with self.assertRaisesRegex(RuntimeError, '没有退回大世界'):
            daily.run()
        self.assertEqual(self.sent, ['Esc'])

    def test_loading_on_the_last_check_blocks_escape(self):
        self.native.send_reward_esc = lambda guard: self.sent.append('Esc')
        self.scene = lambda: '邮件' if self.executor._last_frame_time < 2 else '加载'
        for page in ('邮件', go_home.MENU):
            self.executor._last_frame_time = 0
            self.task.daily_start_page = lambda _: page
            daily = go_home.DailyHome(self.task, self.native, self.lease, self.journal, lambda: None)
            with self.subTest(page=page), self.assertRaisesRegex(RuntimeError, '返回前页面变化'):
                daily.run(world_only=True)
            self.assertFalse(self.sent)

    def test_loading_during_late_escape_check_needs_new_world_frames(self):
        daily = go_home.DailyHome(self.task, self.native, self.lease, self.journal, lambda: None)
        self.task.daily_start_page = self.page
        with patch.object(go_home, 'full_page', new=lambda *_: None):
            self.assertEqual(daily._settled_page(), go_home.HOME)
        self.assertEqual(self.pages, ['世界']*32)
        self.assertFalse(self.sent)

    def test_street_and_bounty_teleport(self):
        for cls in (bounty.BountyRun, street_hunt.HuntRun):
            self.now, self.sent, self.pages = 0., [], []
            extra = {} if cls is bounty.BountyRun else {'person': NS(acting=lambda: False)}
            run = cls(self.task, self.native, self.lease, self.journal, NS(claims=0), **extra)
            self.scene = lambda: '加载' if self.now < 80 else '世界'
            run.offered = lambda _: None
            run.depart(bounty.ui.TRAVEL, (1600, 980))
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.pages, ['世界', '世界'])

    def test_training_waits_for_the_entrance_before_checking_battle(self):
        self.task.config = {training_run.ALLOW: True, training_run.RATE: training_run.SINGLE}
        def sample(_):
            if not self.sent:
                return training_run.Scene('travel', (1600, 980))
            if self.now < 60:
                return training_run.recognize(self.capture(), self.task, lambda *a: None)
            return training_run.Scene('battle')
        with self.assertRaisesRegex(RuntimeError, '传送后已在战斗中'):
            training_run.execute(self.task, self.native, self.lease, self.journal, sample, lambda: None)
        self.assertEqual(self.sent, ['training_travel'])

    def test_training_notice_still_blocks_travel(self):
        def hit(name, *_):
            return name in ('training_notice', 'training_indirect')

        with self.assertRaisesRegex(training_run.TargetUnavailable, '没有副本直达按钮'):
            training_run.recognize(self.capture(), self.task, hit)

    def test_activity_travel_waits_for_landing(self):
        for mode in ('coffee', 'vine'):
            self.now, self.sent = 0., []
            self.scene = lambda: '地图' if not self.sent else '加载' if self.now < 60 else '世界'
            travel = 'travel', (1618, 988)
            def observe(*args, **kwargs):
                return travel if self.here == '地图' else ('ready', None) if self.here == '世界' else None
            with patch.object(activity_nav, 'observe', new=observe):
                self.assertIsNone(activity_nav.navigate(mode, travel, self.task, self.native, self.journal,
                                                        lambda: None, self.capture, lambda _: None))
            self.assertEqual(self.sent, ['activity_travel'])

    def test_travel_still_stops_if_the_map_did_not_close(self):
        travel = 'travel', (1618, 988)
        self.scene = lambda: '加载' if self.sent and self.now < 60 else '地图'
        with patch.object(activity_nav, 'observe', new=lambda *a, **kw: travel):
            result = activity_nav.navigate('coffee', travel, self.task, self.native, self.journal,
                                           lambda: None, self.capture, lambda _: None)
        self.assertEqual(result, '快速移动后未确认下一步，已停止导航')
        self.assertEqual(self.sent, ['activity_travel'])
        self.assertAlmostEqual(self.now, 95, delta=.2)

    def test_loading_after_training_prompt_does_not_allow_a_second_f(self):
        self.task.config = {training_run.ALLOW: True, training_run.RATE: training_run.SINGLE}
        self.native.activity_keys = lambda keys, *_: self.sent.extend(keys)

        def sample(_):
            if not self.sent:
                return training_run.Scene('travel', (1600, 980))
            if 'f' in self.sent and self.now < 10:
                return training_run.Scene('loading', detail='65%')
            return training_run.Scene('open_prompt')

        with self.assertRaisesRegex(RuntimeError, '未确认最高已解锁难度或标价'):
            training_run.execute(self.task, self.native, self.lease, self.journal, sample, lambda: None)
        self.assertEqual(self.sent, ['training_travel', 'f'])

    def test_daily_recovery_keeps_the_original_frame_budget(self):
        task, _ = load_task()
        task.executor, task.next_frame, task.sleep = self.executor, self.capture, self.sleep
        task.info_set = self.task.info_set
        self.scene = lambda: '未知' if self.now < .9 else '加载' if self.now < 60 else '世界'
        self.executor.feature_set = None
        gateway = NS(journal=self.journal, expired=lambda: False)

        def read(*args, **kwargs):
            return Snapshot(go_home.HOME) if self.here == '世界' else Snapshot()

        with patch.object(pc_ui, 'read_pc', new=read):
            self.assertEqual(task.recover_daily(None, self.lease, gateway), 'home')
        self.assertEqual(self.messages.count('1/3'), 1)
        self.assertFalse(self.sent)

    def test_pending_exit_is_not_repeated_after_loading(self):
        task, _ = load_task()
        task.config['自动执行授权'] = True
        task.executor, task.sleep = self.executor, self.sleep
        self.executor.feature_set = None
        self.native.clickable = lambda: True
        self.native.send_reward_esc = lambda guard: self.sent.append('Esc')
        pending = NS(kind='mail')
        self.journal.scoped_records = lambda: {'mail': pending}
        gateway = NS(journal=self.journal, expired=lambda: False)
        self.scene = lambda: '加载' if self.sent and self.now < 60 else '邮件'
        with patch.object(pc_ui, 'read_pc', new=lambda *a, **kw: Snapshot(pc_ui.PENDING_EXIT)):
            self.assertIsNone(task.recover_daily(None, self.lease, gateway, exit_page=True, pending=pending))
        self.assertEqual(self.sent, ['Esc'])

    def test_exit_to_next_activity_screen(self):
        self.task.config = {'领取次数': 0, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': True, '总超时（秒）': 150}
        self.executor.feature_set = NS(check_size=lambda _: True)
        self.scene = lambda: '结算' if not self.sent else '重连' if self.now < 3 else '加载' if self.now < 60 else '列表'

        def step(*args):
            if self.here == '结算':
                return dict(page=page, click=(735, 989), label='跳过并退出')
            if self.here == '加载':
                self.fail('加载中不应再判断操作')
            return dict(page='stuck', label='已到列表')

        for mode, page in (('coffee', 'campaign_exit'), ('vine', 'exit_win')):
            self.now, self.sent, self.messages = 0., [], []
            with (self.subTest(mode=mode), patch.object(activities, 'monotonic', lambda: self.now),
                  patch.object(activities, 'VINE_STALL_SECONDS', 5)):
                result = activities.run_activity(self.task, self.native, self.lease, self.journal,
                                                 mode, lambda: NS(step=step), ())
                self.assertEqual(result, '已到列表')
                self.assertEqual(self.sent, ['activity_'+page])
                self.assertIn(reconnect.RESUMED, self.messages)
                self.assertLess(self.messages.index(reconnect.WAITING), self.messages.index('游戏正在加载（65%），等它读完'))
