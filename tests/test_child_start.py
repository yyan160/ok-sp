"""子会话里启动游戏：真实的 OK 启动控制器、执行器循环（含常驻的模糊保持）、设备管理器和子会话驱动。

启动器、游戏画面、OCR 和等窗口的时间用替身，不连接游戏。
"""
import threading
import unittest
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src import child_session_runtime as rt, child_session_transport as transport, child_start, child_title, start_queue
from tests import test_child_switch as base
from tests.child_title_fakes import HAS_OK, PROMPT_POINT, SCENES, WAKE_POINT, F10Keys, boxes

if HAS_OK:
    import numpy as np
    from ok.core.start_controller import StartController
    from ok.task import TaskExecutor as executor_module
    from ok.task.task import BaseTask


@unittest.skipUnless(HAS_OK, '需要 OK 运行库')
class EntryPageTests(unittest.TestCase):
    def test_standalone_login_uses_the_captured_frame(self):
        from src.daily_flow.modules import pc_ui
        from src.daily_flow.modules.reward_ui import MENU, Snapshot

        executor = SimpleNamespace(paused=False, scene=None, feature_set=object())
        task = rt._entry_task(executor, F10Keys())
        frame = object()
        with patch.object(pc_ui, 'read_pc', return_value=Snapshot(MENU)) as read:
            self.assertEqual(rt._task_start_page(frame, task), MENU)
            read.assert_called_once_with(frame, task, executor.feature_set, 'roam')


class FineClock:
    """执行器记录画面时间用的时钟。Windows 的系统时间约 16 毫秒才走一格，测试里取帧更快，会被当成重复画面。"""
    monotonic, sleep = staticmethod(time.monotonic), staticmethod(time.sleep)

    def __init__(self):
        self.last = 0.

    def time(self):
        self.last = max(self.last + 1e-6, time.time())
        return self.last

STARTABLE = {'ok': True, 'launcher_found': True, 'startable': True, 'status': '开始游戏', 'invoked': False}
RUNNING = {'ok': True, 'launcher_found': True, 'startable': False, 'status': '游戏运行中', 'invoked': False}
NO_LAUNCHER = {'ok': False, 'launcher_found': False}
COMMANDS = ('launch', 'launcher_start')


class StartCase(base.ExecutorLoopTests):
    """启动器点击后，游戏窗口在 self.delay 秒后出现，依次显示 self.scenes。"""

    def setUp(self):
        self.reachable, self.keys = True, F10Keys()
        self.addCleanup(self.listeners_closed)
        super().setUp()
        self.launcher, self.outcome, self.sent = dict(STARTABLE), {}, []
        self.delay, self.scenes, self.scene, self.appear_at = 0, ['home'], 'black', None
        self.now, self.on_wait, self.clicks, self.pid = 0., lambda: None, [], 87
        self.on_info = lambda: None
        self.agent_call, self.client.call = self.client.call, self.call
        self.client.frame = self.frame
        self.client.wait_until_reachable = self.wait_until_reachable
        self.close_game()
        self.dm.get_exe_path = lambda device: 'D:/Game/game.exe'
        self.dm.do_refresh = lambda current=False: self.dm.do_start(notify=False)
        self.emitted = []
        signals = Mock()
        signals.starting_emulator.emit = lambda done, error, seconds: self.emitted.append(error)
        signals.child_session_connect.emit = self.connect
        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=self.wait)
        for mocker in (patch.object(child_start, '_listen_f10', self.keys.listen),
                       patch.object(executor_module, 'time', FineClock()),
                       patch('ok.core.start_controller.og', self.og), patch('ok.core.start_controller.communicate', signals),
                       patch('ok.core.events.communicate', signals),
                       patch('ok.task.task.og', self.og, create=True),
                       patch.object(StartController, 'check_device_error', return_value=None),
                       patch.object(StartController, 'check_auto_hdr'),
                       patch.object(StartController, '_start_gpu_driver_post_processing_check'),
                       patch.object(BaseTask, 'ocr', lambda task, **kwargs: boxes(SCENES[self.scene] or ())),
                       patch.object(rt, 'find_launcher', return_value='D:/Game/Launcher.exe'),
                       patch.object(rt, '_launcher_conflict', return_value=None),
                       patch.object(child_title, 'task_start_page',
                                    lambda frame, task: self.scene if self.scene in ('home', 'menu') else None),
                       patch('ok.device.capture_methods.child_session.INFO_TTL', -1),  # 等窗口的时间是模拟的
                       patch.object(child_start, 'time', clock), patch.object(child_title, 'time', clock), patch.object(child_title, 'POLL', .002)):
            mocker.start()
            self.addCleanup(mocker.stop)
        for name in ('std', 'mean'):  # 黑屏判断只抽样统计，否则每张整帧画面要二十多毫秒
            self.enterContext(patch.object(np, name, lambda pixels, real=getattr(np, name): real(pixels[::9, ::7])))
        self.executor.feature_set = None
        self.controller = StartController({'windows': {'start_exe': True}}, self.executor.exit_event)
        self.og.app = SimpleNamespace(start_controller=self.controller, tr=str)
        type(self.manual).__module__ = 'src.tasks.CombatTask'  # 需要标题进入的任务
        rt.prepare_child_app(SimpleNamespace(task_executor=self.executor,
                                             app=SimpleNamespace(start_controller=self.controller)))
        start_queue.install_full_start(self.controller)  # 与正式界面相同

    def listeners_closed(self):
        for job in self.executor._job_queue:  # 与 OK 退出时相同，取消还没执行的
            job.future.cancel()
        self.assertEqual(self.keys.active, [])

    # ---- 替身 ----
    def close_game(self):
        self.client.state.update(exists=False, visible=False, match_count=0, match_hwnds=[], hwnd=0, game_pid=0)
        self.launcher = dict(STARTABLE)

    def open_game(self):
        self.pid += 1
        self.client.state.update(exists=True, visible=True, match_count=1, match_hwnds=[101], hwnd=101, game_pid=self.pid,
                                 foreground=True, game_age=300)
        self.launcher, self.shown = dict(RUNNING), list(self.scenes)

    def wait(self, seconds):
        self.now += seconds
        self.on_wait()
        if self.appear_at is not None and self.now >= self.appear_at:
            self.appear_at = None
            self.open_game()

    def frame(self):
        threading.Event().wait(.001)
        if not self.client.state['exists']:
            return None
        self.scene = self.shown.pop(0) if len(self.shown) > 1 else self.shown[0]
        pixels = np.zeros((1080, 1920, 3), np.uint8)
        if SCENES[self.scene] is not None:
            pixels[:, ::2] = 120
        return pixels

    def connect(self):
        self.reachable = True

    def wait_until_reachable(self, timeout, exit_event, cancelled):
        return self.reachable

    def call(self, cmd, **kwargs):
        if not self.reachable:
            raise OSError('unreachable')
        if cmd == 'ping':
            return {'ok': True}
        if cmd == 'window_info':
            return {key: self.client.state[key] for key in ('exists', 'hwnd', 'width', 'height', 'foreground')}
        if cmd == 'front':
            self.client.state['foreground'] = True
            return {'ok': True}
        if cmd == 'launcher_info':
            self.on_info()
            return dict(self.launcher)
        if cmd not in COMMANDS:
            reply = self.agent_call(cmd, **kwargs)
            if cmd == 'click' and not reply.get('error'):
                self.clicks.append((kwargs['x'], kwargs['y']))
                self.shown = {WAKE_POINT: ['prompt'], PROMPT_POINT: ['black', 'loading', 'home']}[self.clicks[-1]]
            return reply
        self.sent.append((cmd, kwargs.get('path')))
        outcome = self.outcome.get(cmd)
        if outcome == 'error':
            return {'error': '找不到文件'}
        if outcome == 'closed':
            self.launcher = dict(NO_LAUNCHER)
            return dict(NO_LAUNCHER)
        if outcome == 'not found':
            return {'ok': False, 'invoked': False, 'reason': 'launcher window is not in front'}
        if cmd == 'launch':
            self.launcher = dict(STARTABLE if outcome != 'slow' else NO_LAUNCHER)
        elif outcome != 'dead':
            self.appear_at = self.now + self.delay
        if outcome == 'lost':
            raise TimeoutError('timed out')
        if outcome == 'no result':
            return {'ok': False, 'reason': 'launcher control timed out'}
        return {'ok': True, 'invoked': True}

    # ---- 操作 ----
    def commands(self):
        return [cmd for cmd, _ in self.sent]

    def start(self, task=None):
        """点「开始」。先让常驻任务停下，各用例的先后顺序才固定。"""
        if task is not None:
            self.stop_triggers()
        result = self.controller.do_start(task)
        self.pump._enabled = self.assist._enabled = True
        return result

    def stop_triggers(self):
        """没有画面时模糊保持每次会等几秒，期间不会执行 job。"""
        self.pump._enabled = self.assist._enabled = False
        self.executor._wake_executor()
        self.until(lambda: self.executor.current_task is None)

    def idle(self):
        """等自动进入结束。job 按提交顺序执行；只看 current_job 会漏掉已取出、还没开始的那一刻。"""
        self.executor.submit(lambda: None).future.result(15)

    def ready(self, session=2):
        """手动连接子会话后，界面收到就绪状态。返回自动启动的线程。"""
        status = {'session': session, 'agent': {'exists': False}}
        tab = SimpleNamespace(_disposed=False, _starting=False, _agent_ready=True, settings={}, _status=status,
                              _ok_user_connect=True, _ok_consent_generation=None, _launch_generation=None,
                              view=SimpleNamespace(is_connected=True), device_manager=self.dm)
        api = SimpleNamespace(child_session_id=lambda: session)
        for mocker in (patch.dict('sys.modules', {'ok.child_session.win_api': api}),
                       patch('ok.child_session.win_api', api, create=True)):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.assertTrue(rt.maybe_auto_start_child_game(tab, status))
        return tab


for _name in [name for name in dir(base.ExecutorLoopTests) if name.startswith('test')]:
    setattr(StartCase, _name, None)  # 只借用准备步骤


class OnceTests(StartCase):
    def test_each_command_is_sent_once_whatever_the_reply(self):
        for launcher, expected in ((STARTABLE, ['launcher_start']), (NO_LAUNCHER, ['launch', 'launcher_start'])):
            for cmd in expected:
                for outcome in (None, 'lost', 'no result'):
                    if cmd == 'launch' and outcome == 'no result':
                        continue
                    with self.subTest(cmd=cmd, outcome=outcome, launcher=launcher['launcher_found']):
                        self.launcher, self.outcome, self.sent = dict(launcher), {cmd: outcome}, []
                        self.now += 100
                        self.assertTrue(self.start())
                        self.assertEqual(self.commands(), expected)
                        self.idle()
                        self.close_game()

    def test_request_right_after_a_lost_reply_only_waits(self):
        """第一次请求没收到结果，又被用户取消；马上再点开始不会再点启动器。"""
        self.outcome, self.delay = {'launcher_start': 'lost'}, 20
        self.on_wait = lambda: self.now > 5 and self.controller.cancel_start()
        self.assertFalse(self.start())
        self.on_wait = lambda: None
        self.assertTrue(self.start())
        self.assertEqual(self.commands(), ['launcher_start'])
        self.idle()
        self.assertEqual(self.dm.interaction._ok_title_started_pid, self.pid)  # 仍是由本程序启动的

    def test_later_request_may_start_again_when_nothing_came_up(self):
        self.outcome = {'launcher_start': 'dead'}
        self.assertFalse(self.start())
        self.assertIn('又回到了「开始游戏」', self.emitted[-1])
        self.outcome = {}
        self.assertTrue(self.start())
        self.assertEqual(self.commands(), ['launcher_start'] * 2)

    def test_refused_click_is_not_counted(self):
        self.outcome = {'launcher_start': 'not found'}
        self.assertFalse(self.start())
        self.assertIn('not in front', self.emitted[-1])

    def test_launcher_closed_before_the_click(self):
        """agent 没有找到启动器窗口：肯定没有点，不等窗口，马上可以重新开始。"""
        self.outcome = {'launcher_start': 'closed'}
        self.assertFalse(self.start())
        self.assertIn('启动器已关闭', self.emitted[-1])
        self.assertLess(self.now, 5)
        self.outcome = {}
        self.assertTrue(self.start())
        self.assertEqual(self.commands(), ['launcher_start', 'launch', 'launcher_start'])
        self.assertLess(self.now, 15)

    def slow_launcher(self):
        """启动器打开后迟迟不显示；等启动器也使用模拟的时间。"""
        self.launcher, self.outcome = dict(NO_LAUNCHER), {'launch': 'slow'}
        real = threading.Event().wait

        def sleep(seconds):
            real(.001)
            self.now += seconds
            self.on_wait()
        rt.time.sleep.side_effect = sleep
        self.enterContext(patch.object(rt.time, 'monotonic', lambda: self.now))

    def test_launcher_is_not_opened_again_while_it_is_opening(self):
        self.slow_launcher()
        for _ in range(3):
            began = self.now
            self.on_wait = lambda: self.commands() and self.now > began + 4 and self.controller.cancel_start()
            self.assertFalse(self.start())
        self.assertEqual(self.commands(), ['launch'])
        self.on_wait = lambda: self.now > 30 and self.launcher.update(STARTABLE)
        self.scenes = ['home']
        self.assertTrue(self.start())
        self.assertEqual(self.commands(), ['launch', 'launcher_start'])

    def test_closed_launcher_is_opened_again_later(self):
        self.slow_launcher()
        self.on_wait = lambda: self.commands() and self.controller.cancel_start()
        self.assertFalse(self.start())
        self.on_wait, self.outcome = lambda: None, {}
        self.assertTrue(self.start())
        self.assertGreater(self.now, child_start.REOPEN_AFTER)
        self.assertEqual(self.commands(), ['launch', 'launch', 'launcher_start'])

    def test_new_child_session_does_not_wait_for_the_old_start(self):
        self.outcome = {'launcher_start': 'dead'}
        self.on_wait = lambda: self.now > 5 and self.controller.cancel_start()
        self.assertFalse(self.start())
        self.on_wait, self.outcome = lambda: None, {}
        self.client.state['session'] = 3
        self.assertTrue(self.start())
        self.assertLess(self.now, 15)
        self.assertEqual(self.commands(), ['launcher_start'] * 2)

    def test_agent_replaced_before_sending(self):
        def replaced():
            self.client.state['agent_pid'] += 1
            return dict(STARTABLE)
        real = self.client.call
        self.client.call = lambda cmd, **kwargs: replaced() if cmd == 'launcher_info' else real(cmd, **kwargs)
        self.assertFalse(self.start())
        self.assertEqual(self.sent, [])
        self.client.call = real
        self.assertTrue(self.start())
        self.assertEqual(self.commands(), ['launcher_start'])
        self.assertLess(self.now, 15)  # 确定没有发出，不用等上一次生效

    def test_failed_switch_and_round_trip_do_not_start_twice(self):
        for breaking in ('failed', 'round trip'):
            with self.subTest(breaking=breaking):
                self.now += 100
                self.sent, self.delay = [], 20

                def interrupt():
                    if self.commands() and not self.dm._ok_switch_failed:
                        self.on_wait = lambda: None
                        self.break_refresh()
                self.on_wait = interrupt
                self.assertFalse(self.start())
                self.assertEqual(self.commands(), ['launcher_start'])
                if breaking == 'round trip':
                    self.switch('WGC')
                    self.switch('ChildSession')
                else:
                    self.dm.do_start(notify=False)
                self.assertFalse(self.dm._ok_switch_failed)
                self.assertTrue(self.start())
                self.assertEqual(self.commands(), ['launcher_start'])
                self.idle()
                self.close_game()

    def test_automatic_and_manual_start_at_the_same_time(self):
        """两边都准备发送时再放行。有互斥时另一边走不到这里，只多等一会儿；没有互斥时两边都会发送。"""
        gates = {cmd: threading.Barrier(2) for cmd in COMMANDS}
        send = child_start.StartRequest.send

        def together(request, cmd, **kwargs):
            try:
                gates[cmd].wait(1)
            except threading.BrokenBarrierError:
                pass
            return send(request, cmd, **kwargs)
        controllers = [StartController({'windows': {}}, self.executor.exit_event) for _ in range(2)]
        for launcher, expected in ((NO_LAUNCHER, ['launch', 'launcher_start']), (STARTABLE, ['launcher_start'])):
            with self.subTest(expected=expected), patch.object(child_start.StartRequest, 'send', together):
                self.launcher, self.sent, self.now = dict(launcher), [], self.now + 1000
                for gate in gates.values():
                    gate.reset()
                results = []
                threads = [threading.Thread(target=lambda each=each: results.append(
                    rt.start_game_via_launcher(each, self.client, {'device': 'windows'}))) for each in controllers]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(20)
                self.assertFalse(any(thread.is_alive() for thread in threads))
                self.assertEqual((results, self.commands()), ([True, True], expected))
                self.close_game()

    def test_manual_start_joins_the_automatic_one(self):
        """从两个入口各自开始：连接后的自动启动和顶部的「开始」。"""
        tab = self.ready()
        self.assertTrue(self.start())
        tab._ok_autostart_thread.join(10)
        self.assertEqual(self.commands(), ['launcher_start'])
        self.idle()

    def test_record_is_dropped_with_the_child_session(self):
        record = child_start.GameStart()
        record.note(2, 'launch')
        record.note(3, 'launcher_start')
        self.assertEqual(record.remaining(3, 'launch', 60), 0)
        self.assertGreater(record.remaining(3, 'launcher_start', 30), 0)

    def test_launcher_that_failed_to_open_can_be_opened_again_at_once(self):
        self.launcher, self.outcome = dict(NO_LAUNCHER), {'launch': 'error'}
        self.assertFalse(self.start())
        self.assertIn('找不到文件', self.emitted[-1])
        self.outcome = {}
        waited = []
        with patch.object(rt, '_wait_for_launcher', side_effect=lambda *args: waited.append(self.commands().count('launch'))
                          or dict(STARTABLE)):
            self.assertTrue(self.start())
        self.assertEqual((self.commands(), waited), (['launch', 'launch', 'launcher_start'], [2]))  # 打开之后才等

    def test_window_that_vanishes_is_not_started_by_ok(self):
        """窗口刚稳定就消失：OK 自己会直接启动 EXE，这里不允许。"""
        wait = child_start.wait_for_window

        def vanish(*args):
            result = wait(*args)
            self.close_game()
            return result
        with patch.object(child_start, 'wait_for_window', vanish):
            self.assertFalse(self.start())
        self.assertEqual(self.sent, [('launcher_start', None)])
        self.assertIn('刚出现又消失', self.emitted[-1])

    def test_unconnected_session_goes_through_the_launcher(self):
        self.reachable = False
        self.assertTrue(self.start())
        self.assertEqual(self.sent, [('launcher_start', None)])

    def test_window_that_just_appeared_while_the_button_is_unchanged(self):
        for lost in (False, True):
            with self.subTest(lost=lost):
                self.sent, self.outcome, self.delay = [], {'launcher_start': 'lost'}, 28
                if lost:  # 上一次的窗口在等待快结束时才出现
                    self.on_wait = lambda: self.commands() and self.controller.cancel_start()
                    self.assertFalse(self.start())
                    self.on_wait = lambda: self.launcher.update(STARTABLE)
                else:
                    self.open_game()
                    self.launcher = dict(STARTABLE)
                self.controller._cancel_requested.clear()
                self.assertTrue(rt.start_game_via_launcher(self.controller, self.client, {'device': 'windows'}))
                self.assertEqual(self.commands(), ['launcher_start'] if lost else [])
                self.close_game()

    def test_running_game_is_not_started(self):
        self.open_game()
        self.assertTrue(self.start())
        self.idle()
        self.assertEqual((self.sent, self.clicks), ([], []))

    def test_host_launch_arguments_are_untouched(self):
        with patch.object(self.og, 'global_config', SimpleNamespace(get_config=lambda name: None), create=True):
            self.assertRaises(RuntimeError, self.controller._launch_arguments, {'device': 'windows'})
            self.switch('WGC')
            self.assertIsNone(self.controller._launch_arguments({'device': 'windows'}))


class WaitTests(StartCase):
    def test_slow_start_is_not_given_up(self):
        self.delay = 500
        self.on_wait = lambda: self.commands() and setattr(self, 'launcher', dict(RUNNING))
        self.assertTrue(self.start())
        self.assertGreater(self.now, 500)
        self.assertEqual(self.commands(), ['launcher_start'])

    def test_total_wait_is_bounded(self):
        self.outcome = {'launcher_start': 'dead'}
        self.on_wait = lambda: self.commands() and setattr(self, 'launcher', dict(NO_LAUNCHER))
        self.assertFalse(self.start())
        self.assertIn('10 分钟', self.emitted[-1])
        self.assertLess(self.now, child_start.WINDOW_TIMEOUT + 5)

    def test_stops_at_the_next_check(self):
        def cancel():
            self.controller.cancel_start()

        def f10():
            rt._f10_pressed.return_value = True

        def failed():
            if not self.dm._ok_switch_failed:
                self.break_refresh()

        def leave():
            self.executor.exit_event.set()
        for stop in (cancel, f10, failed, leave):
            with self.subTest(stop=stop.__name__):
                self.now += 100
                self.sent, self.delay, at = [], 9999, self.now + 10

                def later():
                    if self.now >= at:
                        stop()
                self.on_wait = later
                self.assertFalse(self.start())
                self.assertLess(self.now - at, 2)
                self.assertEqual(self.commands(), ['launcher_start'])
                rt._f10_pressed.return_value = False
                self.dm.do_start(notify=False)

    def test_nothing_is_sent_after_a_stop(self):
        rt._f10_pressed.return_value = True
        self.assertFalse(self.start())
        self.assertEqual(self.sent, [])


class ShortF10Tests(StartCase):
    """短按 F10：按下和松开都落在一次等待或命令里，读取按键状态看不到。"""

    def tap_during(self, command, times=1):
        """在第 times 次执行这条 agent 命令期间短按。"""
        real, count = self.client.call, [0]

        def call(cmd, **kwargs):
            if cmd == command:
                count[0] += 1
                if count[0] == times:
                    self.keys.tap()
            return real(cmd, **kwargs)
        self.client.call = call
        self.addCleanup(setattr, self.client, 'call', real)

    def refused(self, commands):
        """启动停止：没有更多命令，正在等的任务取消，监听关闭。"""
        other = SimpleNamespace(name='另一个排队的任务', enabled=True)
        self.controller._add_pending(other)
        self.assertFalse(self.start(self.manual))
        self.assertFalse(self.controller.is_task_pending(other))
        self.assertEqual((self.commands(), self.clicks), (commands, []))
        self.assertFalse(self.manual.enabled or self.running.is_set())
        self.assertEqual(self.keys.active, [])

    def test_in_an_agent_command_before_anything_is_sent(self):
        for command in ('window_info', 'launcher_info', 'ok_clear_stop'):
            with self.subTest(command=command):
                self.tap_during(command)
                self.refused([])

    def test_after_the_launcher_was_opened(self):
        self.launcher = dict(NO_LAUNCHER)
        self.tap_during('launch')
        self.refused(['launch'])
        self.assertIn('F10', self.emitted[-1])

    def test_in_the_launcher_click(self):
        self.tap_during('launcher_start')
        self.delay = 20
        self.refused(['launcher_start'])
        self.assertLess(self.now, 5)

    def test_in_a_sleep(self):
        self.delay = 20
        self.on_wait = lambda: self.now > 6 and self.keys.tap()
        self.refused(['launcher_start'])
        self.assertLess(self.now, 10)

    def test_while_the_command_waits_for_the_connection(self):
        """另一条命令占着连接：等到之后要重新核对，不能把等待期间已取消的启动发出去。"""
        for launcher in (NO_LAUNCHER, STARTABLE):
            with self.subTest(found=launcher['launcher_found']):
                self.launcher = dict(launcher)
                real = transport._ready_connection

                def busy(client, identity, cmd):
                    self.keys.tap()
                    return real(client, identity, cmd)
                with patch.object(transport, '_ready_connection', busy):
                    self.refused([])

    def test_while_ok_waits_for_the_device(self):
        for error in ('not ready', None):  # 一直没就绪，或正好在这次检查里就绪
            with self.subTest(error=error):
                self.sent, self.now = [], self.now + 100

                def check(controller):
                    self.keys.tap()
                    return error
                with patch.object(StartController, 'check_device_error', check):
                    self.refused(['launcher_start'])
                self.assertEqual((self.executor.current_job, self.executor._job_queue), (None, []))
                self.close_game()

    def test_between_the_start_and_the_entry(self):
        """自动进入还在排队，任务也在等：都不再开始。"""
        self.scenes, hold, go = ['static'], threading.Event(), threading.Event()
        self.stop_triggers()
        self.executor.submit(lambda: hold.set() or go.wait(5))
        self.assertTrue(hold.wait(5))
        self.assertTrue(self.start(), self.emitted)
        self.manual._enabled = True
        self.keys.tap()
        go.set()
        self.idle()
        self.until(lambda: not self.manual.enabled)
        self.assertEqual((self.clicks, self.running.is_set()), ([], False))
        self.assertIn('F10', self.alert.call_args.args[0])

    def test_while_a_task_is_waiting_for_the_entry(self):
        """自动进入正要让给等待的任务时按下：停止，任务也不再开始。"""
        self.scenes, sleep, tapped = ['loading'], BaseTask.sleep, []

        def tap(task, seconds):
            sleep(task, seconds)
            if self.executor.current_job is not None and not tapped:
                tapped.append(True)
                self.shown, self.manual._enabled = ['static'], True
                self.keys.tap()
        with patch.object(BaseTask, 'sleep', tap):
            self.assertTrue(self.start())
            self.until(lambda: tapped and not self.manual.enabled)
            self.idle()
        self.assertEqual((self.clicks, self.running.is_set()), ([], False))

    def test_listener_is_closed_when_the_entry_cannot_be_queued(self):
        for submit in (Mock(side_effect=RuntimeError('busy')), Mock(side_effect=AttributeError)):
            with patch.object(self.executor, 'submit', submit):
                watch = child_start.begin(self.dm)
                self.assertIsNone(rt.request_entry(self.dm, watch))
                self.assertEqual(len(self.keys.active), 1)
                watch.release()
                self.assertEqual(self.keys.active, [])

    def test_in_the_entry(self):
        for command, times in (('ok_probe', 1), ('ok_probe', 5), ('ok_clear_stop', 2), ('move', 1)):
            with self.subTest(command=command, times=times):
                self.scenes, self.sent = ['static'], []
                self.now += 100
                self.tap_during(command, times)
                self.assertTrue(self.start())
                self.idle()
                self.assertEqual(self.clicks, [])
                self.assertIn('F10', self.alert.call_args.args[0])
                self.close_game()

    def test_the_automatic_start(self):
        self.tap_during('launcher_info')
        tab = self.ready()
        tab._ok_autostart_thread.join(10)
        self.idle()
        self.assertEqual((self.sent, self.keys.active, self.keys.opened), ([], [], 1))

    def test_listener_keeps_only_f10_presses(self):
        made, pressed = [], []

        class Listener:
            def __init__(self, win32_event_filter):
                self.filter, self.stopped = win32_event_filter, False
                made.append(self)

            def start(self):
                pass
            wait = start

            def stop(self):
                self.stopped = True
        listen = self.real_listen
        with patch.dict('sys.modules', pynput=SimpleNamespace(keyboard=SimpleNamespace(Listener=Listener))):
            listener = listen(lambda: pressed.append(1))
            for message, code in ((0x101, 0x79), (0x100, 0x78), (0x105, 0x79)):
                self.assertFalse(listener.filter(message, SimpleNamespace(vkCode=code)))
            self.assertEqual(pressed, [])
            for message in (0x100, 0x104):
                self.assertFalse(listener.filter(message, SimpleNamespace(vkCode=0x79)))
            self.assertEqual(pressed, [1, 1])
            with patch.object(child_start, '_listen_f10', listen):
                watch = child_start.join(None)
                self.assertFalse(watch.pressed)
                made[-1].filter(0x100, SimpleNamespace(vkCode=0x79))
                self.assertTrue(watch.pressed)
                self.assertFalse(made[-1].stopped)
                watch.release()
            self.assertTrue(made[-1].stopped)
        with patch.dict('sys.modules', pynput=None):  # 不能监听时仍可逐次读取
            self.assertIsNone(listen(lambda: None))
    real_listen = staticmethod(child_start._listen_f10)


class EveryStepTests(StartCase):
    """从点「开始」到任务可以运行，在每一步都短按一次 F10：之后不再发送命令，任务不运行，也不影响下一次开始。"""
    first_scene, shown = 'static', None
    INPUT = {'send_key', 'launch', 'launcher_start', 'front', 'ok_clear_stop', 'move', 'click', 'mouse_down', 'key_down'}

    def setUp(self):
        super().setUp()
        self.stop_triggers()
        self.executor.submit(self.executor.trigger_tasks.clear).future.result(15)
        executor_module.communicate.screenshot = SimpleNamespace(emit=lambda *args: None)  # Mock 会保留每张截图
        self.manual.run = self.act
        self.lock, self.steps, self.target, self.tapped, self.calls = threading.RLock(), [], None, None, []
        self.unwatched, self.clicked = [], False
        real = self.client.call

        def call(cmd, **kwargs):
            if cmd in self.INPUT:
                if self.executor.current_task is self.manual and self.shown == ['loading']:
                    self.shown = ['static']  # 自动进入等加载时让给了任务
                self.calls.append((threading.get_ident(), cmd))  # 按下时正在执行的这一条不算之后发送
            self.passing('命令 ' + cmd)
            reply = real(cmd, **kwargs)
            self.passing('应答 ' + cmd)
            return reply
        self.client.call = call
        self.on_wait = lambda: self.passing('等待')
        self.around(self.dm, 'do_refresh', '刷新')
        for name in ('do_start', '_do_start', 'start_device', '_start_child_session', '_wait_until_device_ready',
                     'check_auto_hdr', '_start_gpu_driver_post_processing_check', '_mark_task_enabled'):
            self.around(self.controller, name, name)
        for name in ('get_all_tasks', 'enqueue_onetime_task', 'start', 'submit', '_run_job', 'next_task', 'reset_scene',
                     '_prepare_task_for_run', 'next_frame'):
            self.around(self.executor, name, name)
        for name in ('hold', 'release'):  # 交接的前后
            original = getattr(child_start.F10Watch, name)
            self.start_patch(patch.object(child_start.F10Watch, name, self.stepped(original, name)))
        self.start_patch(patch.object(BaseTask, 'sleep', self.stepped(BaseTask.sleep, '识别间隔')))

    def act(self):
        """与前台任务相同：先取得输入驱动，再操作。"""
        self.passing('任务开始')
        native = self.executor.interaction.foreground_input()
        self.running.set()
        self.calls.append((threading.get_ident(), 'task input'))
        native.send_key('w')
        while True:
            self.manual.sleep(.005)

    def start_patch(self, mocker):
        mocker.start()
        self.addCleanup(mocker.stop)

    def stepped(self, original, name):
        def run(*args, **kwargs):
            self.passing(name + ' 之前')
            try:
                return original(*args, **kwargs)
            finally:
                self.passing(name + ' 之后')
        return run

    def around(self, owner, name, label):
        self.start_patch(patch.object(owner, name, self.stepped(getattr(owner, name), label)))

    def finished(self):
        """任务已通过自己的第一次停止检查，或没有任务时已确认进入。之后的 F10 不属于这次开始。"""
        return self.running.is_set() if self.waiting else self.dm.interaction._ok_title_entered_pid == self.pid

    def passing(self, name):
        with self.lock:
            if self.target is None or self.finished():
                return
            thread = threading.get_ident()
            if thread == self.executor.thread.ident and not self.clicked:
                return  # 点「开始」之前，执行线程可能还在给上一轮的 job 收尾，不属于这次开始
            # 反复等待和识别时，这个线程每发出一条命令后只取第一次。
            step = name, thread == self.executor.thread.ident, tuple(cmd for at, cmd in self.calls if at == thread)
            if self.tapped is not None or step in self.steps:
                return
            self.steps.append(step)
            if not self.keys.active:
                self.unwatched.append(step)
            if step == self.target:
                self.tapped = len(self.calls)
                self.keys.tap()

    def press_start(self, task):
        self.controller.start(task)
        self.clicked = True
        self.passing('点「开始」之后')
        handler = self.controller.handler
        # starting 清除之后，启动线程还要归还 F10 监听：等它整个执行完，只看 starting 会偶尔早一步。
        self.until(lambda: not self.controller.starting and (
            not handler.thread.is_alive() or not (handler.task_queue or handler.executing)), 15)

    def begin(self, running, task, target):
        """新的一次开始，在 target 这一步按下。返回是否按过。"""
        self.close_game()
        self.now += 1000
        self.pid += 1  # 上一次确认进入的进程不算这一次
        self.launcher, self.scenes, self.waiting = dict(NO_LAUNCHER), [self.first_scene], task
        if running:
            self.open_game()
        self.running.clear()
        self.clicked = False
        self.steps, self.tapped, self.calls, self.unwatched = [], None, [], []
        self.target = target
        self.press_start(task)
        self.until(lambda: self.tapped is not None or self.finished(), 15)
        if task and self.tapped is None:
            self.assertTrue(self.running.wait(10))
            task.disable()
        self.until(lambda: not self.manual.enabled and self.executor.current_task is None)
        self.idle()
        self.target = None
        return self.tapped is not None

    def every_step(self, running, task):
        self.assertFalse(self.begin(running, task, 'none'))
        steps, clicks, missed = self.steps, list(self.clicks), []
        self.assertEqual(self.unwatched, [])
        self.assertTrue(not task or {'任务开始', 'next_frame 之前', 'next_frame 之后'} <= {step[0] for step in steps})
        self.assertEqual(clicks, [] if self.first_scene == 'home' else [WAKE_POINT, PROMPT_POINT])
        for number, target in enumerate(steps):
            if not self.begin(running, task, target):
                missed.append(target)  # 线程先后略有不同，少数步骤不一定再出现
                continue
            with self.subTest(step=target):
                self.assertEqual(self.calls[self.tapped:], [])
                self.assertFalse(self.running.is_set())
                self.assertEqual((self.unwatched, self.keys.active), ([], []))
            if number % 10 == 0:  # 上一次的 F10 不影响这一次
                self.clicks.clear()
                self.assertFalse(self.begin(running, task, 'none'))
                self.assertEqual(self.clicks, clicks)
        self.assertLess(len(missed), len(steps) * .1, missed)

    def test_start_with_a_task(self):
        self.every_step(False, self.manual)

    def test_task_takes_over_while_the_game_is_loading(self):
        self.first_scene = 'loading'
        self.every_step(False, self.manual)

    def test_task_while_the_player_is_in_the_game(self):
        self.first_scene = 'home'
        self.every_step(True, self.manual)

    def test_start_without_a_task(self):
        self.every_step(False, None)

    def test_task_while_the_game_shows_the_title(self):
        self.every_step(True, self.manual)


    def handover(self, during):
        """任务准备好之后、第一次检查停止之前执行 during。返回任务是否操作过。"""
        self.waiting = None
        self.open_game()
        frame, done = self.executor.next_frame, []

        def first_frame(**kwargs):
            if kwargs == {'time_out': 4} and self.executor.current_task is self.manual and not done:
                done.append(True)
                during()
            return frame(**kwargs)
        with patch.object(self.executor, 'next_frame', first_frame):
            self.press_start(self.manual)
            self.until(lambda: done and (self.running.is_set() or not self.manual.enabled), 15)
            self.idle_after(self.manual)
        return self.running.is_set()

    def idle_after(self, task):
        task.disable()
        self.until(lambda: self.executor.current_task is None)
        self.idle()  # 任务出错时，OK 先清除当前任务，再收尾
        self.assertEqual((self.keys.active, 'run' in task.__dict__), ([], True))
        self.assertEqual(task.run, self.act)  # 换回原来的

    def test_listener_is_closed_whenever_the_task_does_not_run(self):
        def disabled():
            self.manual.disable()

        def broken():
            raise RuntimeError('取图失败')
        for during in (disabled, broken):
            with self.subTest(during=during.__name__):
                self.assertFalse(self.handover(during))
                self.assertTrue(self.handover(lambda: None))  # 下一次正常
                self.running.clear()

    def test_paused_before_the_first_frame(self):
        def pause():
            self.executor.pause(self.manual)
            self.manual._paused = True
            threading.Thread(target=resume).start()

        def resume():
            self.until(lambda: self.manual.paused)
            self.assertEqual(len(self.keys.active), 1)
            self.keys.tap()
            self.manual.unpause()
        self.assertFalse(self.handover(pause))
        self.assertIn('按下 F10', self.manual.info['结果'])

    def test_exit_before_the_first_frame(self):
        self.waiting = None
        self.open_game()
        with patch.object(self.executor, 'reset_scene', lambda **kwargs: None), \
                patch.object(self.executor, 'next_frame', side_effect=lambda **kwargs: self.leave()):
            self.press_start(self.manual)
            self.executor.thread.join(10)
        self.assertFalse(self.running.is_set() or self.executor.thread.is_alive())
        self.assertEqual(self.keys.active, [])

    def test_exit_while_the_task_is_still_queued(self):
        self.waiting, hold, go = None, threading.Event(), threading.Event()
        self.open_game()
        self.executor.submit(lambda: hold.set() or go.wait(5))
        self.assertTrue(hold.wait(5))
        self.press_start(self.manual)
        self.assertEqual(len(self.keys.active), 1)
        self.executor.exit_event.set()
        go.set()
        self.executor.thread.join(10)
        self.assertEqual((self.running.is_set(), self.keys.active), (False, []))

    def leave(self):
        self.executor.exit_event.set()
        raise executor_module.FinishedException()

    def test_f10_of_a_running_task_does_not_cancel_the_next_one(self):
        """前一个任务已经运行、还没有取得驱动时按下：不论它怎样结束，排在后面的任务照常。"""
        self.waiting, other = None, self.task(type(self.manual), '前一个任务', enabled=False)
        self.executor.onetime_tasks.insert(0, other)
        self.open_game()

        def fail():
            raise RuntimeError('读不到画面')
        # 出错和手动停止时，OK 在收尾之前就清除了当前任务。
        for ending in (fail, lambda: other.sleep(.001), lambda: None):
            for early in (True, False):  # 后面的任务在它运行之前或之后排队
                with self.subTest(ending=ending, early=early):
                    reading, hold, go = threading.Event(), threading.Event(), threading.Event()
                    other.run = lambda: reading.set() or go.wait(10) and ending()
                    self.running.clear()
                    self.executor.submit(lambda: hold.wait(10))
                    self.press_start(other)
                    if early:
                        self.press_start(self.manual)
                    hold.set()
                    self.assertTrue(reading.wait(10))
                    if not early:
                        self.press_start(self.manual)
                    self.keys.tap()
                    if ending is not fail:
                        other.disable()  # 停止按钮；直接返回时只是没有影响
                    go.set()
                    self.assertTrue(self.running.wait(10))
                    self.idle_after(self.manual)

    def test_f10_before_the_first_task_runs_cancels_both(self):
        other = self.task(type(self.manual), '后面的任务', enabled=False)
        other.run = self.running.set
        self.executor.onetime_tasks.append(other)

        def queue_and_tap():
            self.press_start(other)
            self.keys.tap()

        def then_fail():
            queue_and_tap()
            raise RuntimeError('取图失败')
        for during in (queue_and_tap, then_fail):
            with self.subTest(during=during.__name__):
                self.assertFalse(self.handover(during))
                self.until(lambda: not other.enabled and self.executor.current_task is None)
                self.idle()
                self.assertEqual((self.running.is_set(), self.keys.active), (False, []))

    def test_ending_task_leaves_other_starts_alone(self):
        """任务结束时，别的开始还在用同一份记录，或已经换成新的记录：都不受影响。"""
        record = child_start.GameStart.of(self.dm)
        for renewed in (False, True):
            with self.subTest(renewed=renewed):
                watch = child_start.begin(self.dm)
                handover = child_start.RunHandover(self.executor, self.manual, watch)
                handover.started = True
                self.keys.tap()
                if renewed:
                    watch.release()
                    watch = child_start.begin(self.dm)
                handover.close()
                self.assertIs(record.watch, watch)
                self.assertEqual(watch.pressed, not renewed)
                watch.release()
                self.assertIsNone(record.watch)

    def test_start_again_after_pause_and_f10(self):
        """首帧之前暂停、按 F10，再点一次「开始」就能运行。"""
        paused, refresh, frame = threading.Event(), self.dm.do_refresh, self.executor.next_frame

        def pause(**kwargs):
            if not paused.is_set():
                self.executor.pause(self.manual)
                self.manual._paused = True
                paused.set()
            return frame(**kwargs)

        def refreshed(current=False):
            self.until(lambda: self.executor.current_task is None)  # 上一次已经停下
            return refresh(current)
        self.waiting = None
        self.open_game()
        with patch.object(self.executor, 'reset_scene', lambda **kwargs: None), \
                patch.object(self.executor, 'next_frame', pause):
            self.press_start(self.manual)
            self.assertTrue(paused.wait(10))
            self.keys.tap()
            with patch.object(self.dm, 'do_refresh', refreshed):
                self.press_start(self.manual)
                self.assertTrue(self.running.wait(10))
        self.assertFalse(self.manual.paused)
        self.idle_after(self.manual)

    def test_stop_stays_for_the_whole_run(self):
        """任务的一步捕获了停止异常，又重新取得驱动：仍然停止。下一次开始不受影响。"""
        stops = []

        def act():
            self.keys.tap()
            for _ in range(2):
                try:
                    self.executor.interaction.foreground_input()
                except RuntimeError as error:
                    stops.append((str(error), rt.INTERRUPTIONS.hard_stop))
        self.manual.run, self.waiting = act, None
        self.open_game()
        self.press_start(self.manual)
        self.until(lambda: not self.manual.enabled and self.executor.current_task is None)
        self.idle()
        self.assertEqual(stops, [('按下 F10，停止本次前台操作',) * 2] * 2)
        self.assertEqual((self.keys.active, self.dm.interaction._drivers), ([], []))
        self.manual.run = self.act
        self.press_start(self.manual)
        self.assertTrue(self.running.wait(10))
        self.idle_after(self.manual)

    def test_later_f10_is_left_to_the_task_itself(self):
        """第一次检查之后，另一次开始可能还在用同一份记录：之后的 F10 不由这里停止任务。"""
        watch = child_start.begin(self.dm)
        handover = child_start.RunHandover(self.executor, self.manual, watch)
        self.assertFalse(handover.stopped())
        self.keys.tap()
        self.assertTrue(watch.pressed)
        self.assertFalse(handover.stopped())
        watch.release()

    def test_reason_shown_to_the_player(self):
        """准备前、准备中、准备后按下，结果都说明是 F10。"""
        for moment in ('before', 'during', 'after'):
            with self.subTest(moment=moment):
                self.manual.info.clear()
                self.waiting = None
                self.open_game()
                if moment == 'after':
                    self.assertFalse(self.handover(self.keys.tap))
                else:
                    owner, name = {'before': (self.executor, 'next_task'), 'during': (rt.ChildSessionAdapter, 'on_run')}[moment]
                    original = getattr(owner, name)

                    def tap(*args, original=original):
                        result = original(*args)
                        if self.manual.enabled:
                            self.keys.tap()
                        return result
                    with patch.object(owner, name, tap):
                        self.press_start(self.manual)
                        self.until(lambda: not self.manual.enabled and self.executor.current_task is None)
                self.assertEqual(self.manual.info['结果'], '普通任务 · 进入游戏｜手动接管：按下 F10，任务没有开始'
                                                         '｜建议：看清停留的画面，需要继续时再手动启动')
                self.assertFalse(self.running.is_set())

    def test_skipped_or_failed_start_leaves_nothing_behind(self):
        hold, go = threading.Event(), threading.Event()
        self.controller.handler.post(lambda: hold.set() or go.wait(5))
        self.assertTrue(hold.wait(5))
        self.controller.start(self.manual)
        self.controller.cancel_task(self.manual)
        go.set()
        self.until(lambda: not self.keys.active)
        self.assertFalse(self.controller.starting)
        with patch.object(self.controller.handler, 'post', side_effect=RuntimeError('已退出')):
            self.assertRaises(RuntimeError, self.controller.start, self.manual)
        self.assertEqual(self.keys.active, [])
        self.open_game()
        self.press_start(self.manual)  # 失败的那次没有留在队列里
        self.assertTrue(self.running.wait(10))
        self.idle_after(self.manual)

    def test_new_start_after_a_stopped_one(self):
        """任务还在排队时按过 F10，没有人检查；再点「开始」只取消旧的。"""
        self.waiting, hold, go = None, threading.Event(), threading.Event()
        self.open_game()
        other = self.task(type(self.manual), '后面的任务', enabled=False)
        self.executor.onetime_tasks.append(other)
        self.executor.submit(lambda: hold.set() or go.wait(5))
        self.assertTrue(hold.wait(5))
        self.press_start(other)
        self.assertTrue(other.enabled)
        self.keys.tap()
        self.press_start(self.manual)
        self.assertEqual((other.enabled, self.manual.enabled), (False, True))
        go.set()
        self.assertTrue(self.running.wait(10))
        self.manual.disable()

    def test_old_record_does_not_cancel_the_new_start(self):
        """旧的自动进入晚一步才停下时，新的「开始」已经登记了任务。"""
        old = child_start.begin(self.dm)
        self.keys.tap()
        new = child_start.begin(self.dm)
        self.controller._add_pending(self.manual)
        self.assertEqual((old.pressed, new.pressed), (True, False))
        old.stop()
        self.assertTrue(self.controller.is_task_pending(self.manual))
        old.release()
        self.assertEqual(len(self.keys.active), 1)
        new.release()

    def test_direct_start_without_the_button(self):
        """命令行直接调用 do_start()：游戏已在运行，在 OK 启用任务之前的检查里按下。"""
        self.open_game()
        with patch.object(self.controller, 'check_auto_hdr', self.keys.tap):
            self.assertFalse(self.controller.do_start(self.manual))
        self.until(lambda: not self.manual.enabled)
        self.idle()
        self.assertEqual((self.running.is_set(), self.keys.active), (False, []))

    def test_f10_before_connecting(self):
        self.waiting, self.reachable, refresh = None, False, self.dm.do_refresh
        with patch.object(self.dm, 'do_refresh', lambda current: self.keys.tap() or refresh(current)), \
                patch.object(rt, '_connect_child_session', return_value=False) as connect:
            self.press_start(self.manual)
        connect.assert_not_called()

    def test_task_cancelled_just_before_it_is_prepared(self):
        def prepare():
            self.executor.current_task = self.manual
            try:
                with self.assertRaises(executor_module.TaskDisabledException):
                    self.executor._prepare_task_for_run(False)
            finally:
                self.executor.current_task = None
        self.executor.submit(prepare).future.result(15)
        self.assertEqual(self.calls, [])

    def test_listener_is_closed_when_the_waiting_task_is_cancelled(self):
        self.waiting, hold, go = None, threading.Event(), threading.Event()
        self.open_game()
        self.executor.submit(lambda: hold.set() or go.wait(5))
        self.assertTrue(hold.wait(5))
        self.press_start(self.manual)
        self.assertEqual(len(self.keys.active), 1)
        self.manual.disable()
        self.assertEqual(self.keys.active, [])
        go.set()

    def test_f10_belongs_to_a_task_that_is_already_running(self):
        """前一个任务已经在运行：排在后面的任务不因为它的 F10 取消，监听已关闭。"""
        self.waiting = None
        self.open_game()
        self.press_start(self.manual)
        self.assertTrue(self.running.wait(10))
        other = self.task(type(self.manual), '后面的任务', enabled=False)
        self.executor.onetime_tasks.append(other)
        self.press_start(other)
        self.assertEqual((self.keys.active, other.enabled), ([], True))
        other.disable()
        self.manual.disable()

    def test_f10_while_connecting_also_stops_the_automatic_start(self):
        self.waiting, self.reachable = None, False
        tab = self.dm._ok_child_tab = SimpleNamespace(_ok_explicit_task_start=True, _ok_user_connect=True)

        def connecting(timeout, exit_event, cancelled):
            self.keys.tap()
            self.assertTrue(cancelled())
            return False
        self.client.wait_until_reachable = connecting
        self.press_start(self.manual)
        self.assertEqual((tab._ok_explicit_task_start, tab._ok_user_connect), (False, False))
        self.assertEqual((self.sent, self.keys.active, self.manual.enabled), ([], [], False))


class EntryTests(StartCase):
    """启动后自动进入：排在执行器线程上，与任务共用同一份点击记录。"""
    scenes = None

    def setUp(self):
        super().setUp()
        self.scenes = ['black', *['loading'] * 6, 'static']

    def entered(self):
        return self.dm.interaction._ok_title_entered_pid

    def test_automatic_start_enters_the_game(self):
        tab = self.ready()
        tab._ok_autostart_thread.join(10)
        self.until(self.entered)
        self.idle()
        self.assertEqual((self.commands(), self.clicks), (['launcher_start'], [WAKE_POINT, PROMPT_POINT]))
        self.assert_frames()  # 之后模糊保持照常取帧

    def test_manual_start_while_the_pump_is_running(self):
        self.assertTrue(self.start())
        self.until(self.entered)
        self.assertEqual(self.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_task_starts_only_after_the_world_is_confirmed(self):
        self.assertTrue(self.start(self.manual))
        self.assertTrue(self.running.wait(10))
        self.assertEqual((self.entered(), self.scene), (88, 'home'))
        self.assertEqual(self.clicks, [WAKE_POINT, PROMPT_POINT])
        self.manual.disable()

    def test_waiting_task_takes_over_from_the_automatic_entry(self):
        self.scenes = ['loading']
        self.assertTrue(self.start())
        self.until(lambda: self.dm.interaction._ok_title_started_pid)
        self.manual._enabled = True
        self.executor.enqueue_onetime_task(self.manual)
        self.until(lambda: self.executor.current_task is self.manual)
        self.assertFalse(self.running.is_set())
        self.shown = ['static']
        self.assertTrue(self.running.wait(10))
        self.assertEqual(self.clicks, [WAKE_POINT, PROMPT_POINT])
        self.alert.assert_not_called()
        self.manual.disable()

    def test_loading_page_does_not_start_a_task_after_the_entry_stopped(self):
        """自动进入被 F10 停止后，加载画面仍不能放行任务。"""
        self.scenes = ['loading']
        self.assertTrue(self.start())
        self.until(lambda: self.dm.interaction._ok_title_started_pid)
        rt._f10_pressed.return_value = True
        self.idle()
        self.assertIn('F10', self.alert.call_args.args[0])
        rt._f10_pressed.return_value = False
        self.switch('WGC')  # 换过适配器也一样
        self.switch('ChildSession')
        self.manual._enabled = True
        self.executor.enqueue_onetime_task(self.manual)
        self.until(lambda: self.executor.current_task is self.manual)
        self.assertFalse(self.running.wait(.2))
        self.manual.disable()
        self.until(lambda: self.executor.current_task is not self.manual)
        self.assertEqual((self.clicks, self.running.is_set()), ([], False))

    def test_entry_stops_on_focus_loss_pause_and_agent_change(self):
        def pause():
            self.executor.pause()
        for change in ({'foreground': False}, {'agent_pid': 13}, pause):
            with self.subTest(change=change):
                self.scenes, self.sent = ['loading'], []
                self.now += 100
                self.assertTrue(self.start())
                self.until(lambda: self.executor.current_job is not None
                           and self.dm.interaction._ok_title_started_pid == self.pid
                           and self.dm.interaction._drivers)  # 已经绑定当前的 agent
                change() if callable(change) else self.client.state.update(change)
                self.idle()
                self.assertEqual(self.clicks, [])
                self.client.state.update(foreground=True, agent_pid=12)
                self.executor.start()
                self.close_game()

    def test_window_behind_the_launcher_is_brought_forward_once(self):
        fronts, open_game, real = [], self.open_game, self.client.call

        def behind():
            open_game()
            self.client.state['foreground'] = False

        def call(cmd, **kwargs):
            if cmd == 'front':
                fronts.append(cmd)
            return real(cmd, **kwargs)
        self.open_game, self.client.call = behind, call
        tab = self.ready()
        tab._ok_autostart_thread.join(10)
        self.until(self.entered)
        self.assertEqual(len(fronts), 1)

    def test_player_input_before_the_entry(self):
        """玩家按着键，或 agent 刚触发过安全停止：不切到前台，也不清除停止。"""
        for change in ('key', 'f10', 'latched'):
            with self.subTest(change=change):
                sent, open_game, real = [], type(self).open_game, self.client.call

                def opened():
                    open_game(self)
                    sent.clear()
                    self.client.state['foreground'] = False
                    self.client.state['down'] = {'key': [69], 'f10': [rt.F10_VK], 'latched': []}[change]
                    self.client.latched = change == 'latched'

                def call(cmd, **kwargs):
                    sent.append(cmd)
                    return real(cmd, **kwargs)
                self.open_game, self.client.call, self.scenes = opened, call, ['static']
                self.now += 100
                tab = self.ready()
                tab._ok_autostart_thread.join(10)
                self.until(lambda: 'ok_probe' in sent)
                self.idle()
                self.assertEqual({'front', 'ok_clear_stop', 'click'} & set(sent), set())
                self.assertIn('松开后启动任务', self.alert.call_args.args[0])
                self.client.call = real
                self.client.state['down'] = []
                self.close_game()

    def test_switch_before_or_during_the_entry_sends_nothing_more(self):
        """排队时用户选了 WGC：旧适配器还在，但不能再切窗口、清除停止或点击。每条命令之前都要核对。"""
        self.stop_triggers()
        # 切换还没执行时，执行器会一直停在两次常驻任务之间。由 job 清空列表：那时没有在遍历它。
        self.executor.submit(self.executor.trigger_tasks.clear).future.result(15)
        for moment in ('queued', 'round trip', 'ok_probe', 'window_info', 'front', 'failed refresh', 'F10'):
            with self.subTest(moment=moment):
                self.scenes, sent, real = ['static'], [], self.client.call
                self.open_game()
                self.client.state['foreground'], self.client.latched = False, False
                switched, watch = [], SimpleNamespace(pressed=False, hold=lambda: None, stop=lambda: None)

                def call(cmd, **kwargs):
                    if switched:
                        sent.append(cmd)
                    reply = real(cmd, **kwargs)
                    at = {'failed refresh': 'ok_probe', 'F10': 'window_info'}.get(moment, moment)
                    if cmd == at and self.executor.is_executor_thread() and not switched:
                        switched.append(True)
                        if moment == 'failed refresh':
                            self.break_refresh()
                        elif moment == 'F10':
                            watch.pressed = True
                        else:
                            self.dm._ok_switch_seq += 1  # 已经选择，刷新还没有执行
                    return reply
                self.client.call = call
                jobs = []
                with patch.object(self.og.executor, 'submit', lambda fn, name: jobs.append(fn) or SimpleNamespace(
                        future=SimpleNamespace(add_done_callback=lambda done: None))):
                    rt.request_entry(self.dm, watch)
                if moment == 'queued':
                    self.dm.set_capture('WGC')
                    self.assertIsInstance(self.dm.interaction, rt.ChildSessionAdapter)
                    switched.append(True)
                elif moment == 'round trip':  # 已经切回来：那次启动的自动进入仍作废
                    self.switch('WGC')
                    self.switch('ChildSession')
                    switched.append(True)
                self.assertFalse(self.executor.submit(jobs[0]).future.result(15))
                self.assertTrue(switched)
                self.assertEqual((set(sent) & {'ok_probe', 'front', 'ok_clear_stop', 'move', 'click'}, self.clicks),
                                 (set(), []))
                self.client.call = real
                self.dm._ok_switch_seq = self.dm._ok_switch_applied_seq
                self.dm.config.update(capture='ChildSession', interaction='ChildSession')
                self.dm.handler.queue.clear()
                self.dm.do_start(notify=False)
                self.close_game()

    def test_start_is_remembered_even_if_the_entry_could_not_run(self):
        """自动进入一开始就停止，进程随后超过 2 分钟：加载画面仍不能放行任务。"""
        for reason in ('key', 'no answer', 'switched'):
            with self.subTest(reason=reason):
                self.scenes, real = ['loading'], self.client.call
                self.now += 100

                def call(cmd, **kwargs):
                    if cmd == 'ok_probe' and self.executor.current_job is not None:
                        if reason == 'no answer':
                            raise OSError('timed out')
                        if reason == 'switched':
                            self.dm._ok_switch_seq += 1
                        return dict(real(cmd, **kwargs), down=[69] if reason == 'key' else [])
                    return real(cmd, **kwargs)
                self.client.call = call
                self.assertTrue(self.start())
                self.idle()
                self.client.call = real
                self.dm._ok_switch_seq = self.dm._ok_switch_applied_seq
                self.assertEqual(self.client.state['game_age'], 300)
                self.manual._enabled = True
                self.executor.enqueue_onetime_task(self.manual)
                self.until(lambda: self.executor.current_task is self.manual)
                self.assertFalse(self.running.wait(.3))
                self.assertEqual(self.dm.interaction._ok_title_started_pid, self.pid)
                self.manual.disable()
                self.until(lambda: self.executor.current_task is not self.manual)
                self.close_game()

    def test_game_that_was_already_running_is_not_recorded_as_started(self):
        """游戏已运行很久，一次刷新没看到窗口：没有发送启动命令，认不出的画面不按加载处理。"""
        self.open_game()
        self.client.state['game_age'], self.shown = 3600, ['loading']
        missed, real = [], self.client.call

        def call(cmd, **kwargs):
            if cmd == 'window_info' and not missed:
                return missed.append(cmd) or {'exists': False}
            return real(cmd, **kwargs)
        self.client.call = call
        self.assertTrue(self.start(self.manual))
        self.assertTrue(self.running.wait(10))
        self.assertEqual((len(missed), self.sent, child_start.GameStart.of(self.dm).launched), (1, [], None))
        self.manual.disable()

    def test_agent_that_does_not_answer_is_reported(self):
        for connected in (True, False):  # 用户自己断开时不提示
            with self.subTest(connected=connected):
                self.alert.reset_mock()
                real = self.client.call

                def call(cmd, **kwargs):
                    if cmd in ('ok_probe', 'ping') and self.client.state['exists']:
                        raise OSError('timed out')
                    return real(cmd, **kwargs)
                self.client.call, self.now = call, self.now + 100
                self.dm._ok_child_tab = SimpleNamespace(view=SimpleNamespace(is_connected=connected))
                tab = self.ready()
                tab._ok_autostart_thread.join(10)
                self.idle()
                self.assertEqual(self.alert.called, connected)
                if connected:
                    self.assertIn('没有收到子会话的应答', self.alert.call_args.args[0])
                self.assertEqual(self.clicks, [])
                self.client.call = real
                del self.dm._ok_child_tab
                self.close_game()

    def test_switch_refusal_names_f10(self):
        self.scenes = ['loading']
        self.assertTrue(self.start())
        self.until(lambda: self.executor.current_job is not None and self.dm.interaction._drivers)
        self.assertFalse(self.pick('WGC'))
        self.assertIn('正在自动进入游戏', self.alert.call_args.args[0])
        self.assertIn('按 F10', self.alert.call_args.args[0])

    def test_task_page_start_launches_the_game_while_the_pump_runs(self):
        """模糊保持一直在轮转时，从任务页启动任务也会先启动游戏。"""
        self.until(lambda: self.executor.current_task is self.pump)
        self.assertTrue(self.controller.do_start(self.manual))
        self.assertTrue(self.running.wait(10))
        self.assertEqual((self.commands(), self.clicks), (['launcher_start'], [WAKE_POINT, PROMPT_POINT]))
        self.manual.disable()

    def test_task_without_a_game_is_refused(self):
        """不经过启动就排队的任务，没有游戏时说明怎么启动。"""
        self.manual._enabled = True
        self.executor.enqueue_onetime_task(self.manual)
        self.until(lambda: not self.manual._enabled, 15)  # OK 取帧等 6 秒
        self.assertFalse(self.running.is_set())
        self.assertIn('用顶部的「开始」启动游戏', self.manual.info['结果'])
        self.assertNotIn('原因未确定', self.manual.info['结果'])
        self.assertEqual(self.sent, [])


del StartCase
if __name__ == '__main__':
    base.unittest.main()
