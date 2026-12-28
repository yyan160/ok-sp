"""WGC 与 ChildSession 互相切换：真实的 OK 设备管理器和子会话驱动，截图、agent 与宿主输入用替身。"""
import importlib.util
import itertools
from pathlib import Path
import random
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import child_session_runtime as rt, child_title
from src.estate_run import BONUS
from tests.child_agent_fakes import FakeAgentClient
from tests.child_title_fakes import CONFIRM, HOME, LOADING, WAKE, F10Keys, enter

HAS_OK = importlib.util.find_spec('ok') is not None
if HAS_OK:
    from ok.device import DeviceManager as dm_module
    from ok.task.TaskExecutor import TaskExecutor
    from ok.task.exceptions import TaskDisabledException
    from ok.util.handler import ExitEvent, Handler


class Scheduler:
    """ok.util.handler.Handler 的排队规则，由测试决定何时执行。"""

    def __init__(self):
        self.queue, self.executing = [], None

    def post(self, task, delay=0, remove_existing=False, skip_if_running=False):
        if remove_existing:
            self.queue = [item for item in self.queue if item != task]
        if skip_if_running and self.executing == task:
            return None
        self.queue.append(task)
        return True

    def drain(self):
        errors = []
        while self.queue:
            self.executing = self.queue.pop(0)
            try:
                self.executing()
            except Exception as exc:  # 与 Handler 相同：记录后继续
                errors.append(exc)
            finally:
                self.executing = None
        return errors


class HostCapture:
    closed = False

    def close(self):
        self.closed = True

    def connected(self):
        return not self.closed

    def get_frame(self, busy_wait=0):
        return None


class HostInput:
    def __init__(self, capture, hwnd_window=None):
        self.capture = capture

    def should_capture(self):
        return True

    def on_run(self):
        pass

    on_destroy = on_run


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class SwitchCase(unittest.TestCase):
    def setUp(self):
        from ok.core.events import communicate
        self.addCleanup(rt.INTERRUPTIONS.clear)
        self.events = []  # 宿主截图的创建，用来核对先后
        self.host_result = lambda: HostCapture()
        self.og = SimpleNamespace(executor=SimpleNamespace(current_task=None, current_job=None, _exclusive_owner=None,
                                                           onetime_tasks=[]),
                                  app=SimpleNamespace(start_controller=SimpleNamespace(starting=False)))
        self.signals = SimpleNamespace(adb_devices=Mock(), overlay_source_changed=Mock())
        self.alert = Mock()
        self.enterContext(patch.object(rt, 'time', SimpleNamespace(**vars(rt.time))))
        for mocker in (patch('ok.og', self.og), patch.object(rt, '_f10_pressed', return_value=False),
                       patch.object(rt.time, 'sleep'),
                       patch.object(dm_module, 'ChildSessionInteraction', rt.ChildSessionAdapter),
                       patch.object(dm_module, 'update_capture_method', side_effect=self.host_capture),
                       patch.object(dm_module, 'communicate', self.signals),
                       patch.object(communicate, 'adb_devices', self.signals.adb_devices),
                       patch.object(communicate, 'overlay_source_changed', self.signals.overlay_source_changed),
                       patch('ok.core.notifications.alert_error', self.alert)):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.enterContext(patch('src.child_start._f10_pressed', rt._f10_pressed))
        self.client = FakeAgentClient()
        self.dm = self.og.device_manager = self.manager(Scheduler())
        rt._install_switch_guards(self.dm)

    def manager(self, handler, capture='WGC'):
        dm = dm_module.DeviceManager.__new__(dm_module.DeviceManager)
        window = SimpleNamespace(hwnd=0, stop=lambda: None, update_window=lambda *args: None)
        dm.__dict__.update(
            windows_capture_config={'exe': ['game.exe'], 'capture_method': ['WGC'], 'interaction': [HostInput]},
            child_session_config={'resolution': (1920, 1080)}, _child_session_client=self.client,
            device_dict={'pc': {'device': 'windows', 'imei': 'pc'}}, in_child_session=False,
            config={'preferred': 'pc', 'capture': capture, 'interaction': 'HostInput'},
            win_interaction_class=HostInput, interaction=None, capture_method=None, hwnd_window=window,
            _pc_hwnd_window=None, exit_event=ExitEvent(), handler=handler, global_config=None)
        return dm

    def host_capture(self, config, current, window, exit_event=None, selected_method=None):
        self.events.append('host')
        if current is not None and not isinstance(current, HostCapture):
            current.close()
        return self.host_result()

    def switch(self, *targets):
        for target in targets:
            self.dm.set_capture(target)
        return self.dm.handler.drain()

    def child(self):
        self.assertEqual(self.switch('ChildSession'), [])
        self.assertIsInstance(self.dm.interaction, rt.ChildSessionAdapter)
        return self.dm.interaction.foreground_input()

    def assert_dead(self, driver):
        before = list(self.client.landed)
        for act in (driver.check, lambda: driver.send_key('w'),
                    lambda: driver.click_client('activity_hand', (600, 460), lambda: None)):
            with self.assertRaises(RuntimeError):
                act()
        self.assertEqual(self.client.landed, before)

    def finish_task(self, driver):
        """任务结束时撤销注册。"""
        driver.hwnd_window.visible_monitors.remove(driver)


class SwitchTests(SwitchCase):
    def test_switching_hands_input_over_completely(self):
        driver = self.child()
        driver.click_client('activity_hand', (600, 460), lambda: None)
        self.finish_task(driver)
        adapter = self.dm.interaction
        self.switch('WGC')
        self.assertIsInstance(self.dm.interaction, HostInput)
        self.assertIs(self.dm.interaction.capture, self.dm.capture_method)
        self.assert_dead(driver)
        for create in (adapter.foreground_input, adapter.estate_input):
            self.assertRaises(RuntimeError, create)
        self.assertFalse(adapter.should_capture())
        host = self.dm.capture_method
        again = self.child()
        self.assertTrue(host.closed)
        again.click_client('activity_hand', (600, 460), lambda: None)
        self.assertEqual(self.client.landed, ['click', 'click'])
        self.assert_dead(driver)

    def test_queued_switch_already_blocks_input_but_not_release(self):
        driver = self.child()
        driver.send_key_down('w')
        self.dm.set_capture('WGC')
        with self.assertRaises(rt.InputNotSent):
            driver._call('click', x=11, y=22)
        self.assertFalse(self.dm.interaction.should_capture())
        driver.send_key_up('w')
        self.assertEqual(self.client.state['down'], [])
        self.assertEqual(self.client.landed, ['key_down'])

    def test_held_keys_are_released_before_the_host_connects(self):
        driver = self.child()
        driver.send_key_down('w')
        driver.mouse_down(key='left')
        self.host_result = lambda: self.events.append(list(self.client.state['down'])) or HostCapture()
        self.switch('WGC')
        self.assertEqual(self.events[-1], [])
        self.assertEqual(driver.held_names(), [])

    def test_input_in_flight_finishes_before_the_host_connects(self):
        driver = self.child()
        started, finish = threading.Event(), threading.Event()
        real = self.client.call

        def slow(cmd, **kwargs):
            if cmd == 'click':
                started.set()
                finish.wait(5)
                self.events.append('click')
            return real(cmd, **kwargs)
        self.client.call = slow
        clicking = threading.Thread(target=driver.click_client,
                                    args=('activity_hand', (600, 460), lambda: None))
        clicking.start()
        self.assertTrue(started.wait(5))
        self.dm.set_capture('WGC')
        applying = threading.Thread(target=self.dm.handler.drain)
        applying.start()
        applying.join(.2)
        self.assertNotIn('host', self.events)
        finish.set()
        for thread in (clicking, applying):
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.events, ['click', 'host'])
        self.assert_dead(driver)

    def test_rapid_switches_end_on_the_last_choice(self):
        old = self.child()
        self.finish_task(old)
        for target in ('WGC', 'ChildSession'):
            self.dm.set_capture(target)
        self.assertFalse(self.dm.interaction.should_capture())  # 切回来也要等 do_start 完成
        self.assertRaises(RuntimeError, self.dm.interaction.foreground_input)
        self.assertEqual(self.switch('WGC', 'ChildSession', 'WGC', 'ChildSession'), [])
        current = self.dm.interaction.foreground_input()
        current.send_key('w')
        self.assert_dead(old)
        self.assertEqual(self.switch('WGC', 'ChildSession', 'WGC'), [])
        self.assertIsInstance(self.dm.interaction, HostInput)
        self.assert_dead(current)

    def test_choice_made_while_switching_is_applied_last(self):
        picks = ['ChildSession', 'WGC', 'ChildSession']

        def busy_factory():
            if picks:
                self.dm.set_capture(picks.pop(0))
            return HostCapture()
        self.host_result = busy_factory
        self.dm.do_start()
        while picks or self.dm.handler.queue:
            self.dm.handler.drain()
            if picks:
                self.dm.set_capture(picks.pop(0))
        self.assertEqual(self.dm.config['capture'], 'ChildSession')
        self.dm.interaction.foreground_input().check()

    def test_random_switches_on_the_real_handler(self):
        for seed in range(8):
            with self.subTest(seed=seed):
                handler = Handler(ExitEvent(), 'switch-test', daemon=True)
                self.addCleanup(handler.exit_event.set)
                self.dm = self.og.device_manager = self.manager(handler)
                rt._install_switch_guards(self.dm)
                rng, adapters = random.Random(seed), set()
                for _ in range(30):
                    target = rng.choice(('WGC', 'ChildSession'))
                    self.dm.set_capture(target)
                    if rng.random() < .3:
                        threading.Event().wait(rng.random() / 200)
                    if isinstance(self.dm.interaction, rt.ChildSessionAdapter):
                        adapters.add(self.dm.interaction)
                idle = threading.Event()
                handler.post(idle.set)
                self.assertTrue(idle.wait(5))
                current = self.dm.interaction
                self.assertIsInstance(current, rt.ChildSessionAdapter if target == 'ChildSession' else HostInput)
                live = [item for item in adapters | {current} if isinstance(item, rt.ChildSessionAdapter)
                        and item.should_capture()]
                self.assertEqual(live, [current] if target == 'ChildSession' else [])

    def test_refresh_during_a_task_keeps_its_driver(self):
        """连接面板的刷新按钮在任务运行时也能点。"""
        driver = self.child()
        self.og.executor.current_task = object()
        adapter, seen = self.dm.interaction, []
        original = self.dm.ensure_hwnd
        self.dm.ensure_hwnd = lambda *args, **kwargs: seen.append(driver.check()) or original(*args, **kwargs)
        self.dm.do_start(notify=False)
        self.assertEqual(seen, [True])
        self.assertIs(self.dm.interaction, adapter)
        driver.send_key('w')

    def test_switch_and_refresh_never_run_together(self):
        """刷新来自「开始」的线程，切换在设备线程；同时执行会各建一个适配器。"""
        original, running, most = self.dm.ensure_hwnd, [], []

        def slow(*args, **kwargs):
            running.append(1)
            most.append(len(running))
            threading.Event().wait(.03)
            original(*args, **kwargs)
            running.pop()
        self.dm.ensure_hwnd = slow
        self.dm.set_capture('ChildSession')
        threads = [threading.Thread(target=run) for run in (self.dm.handler.drain, self.dm.do_start)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        self.assertEqual(most, [1, 1])
        self.dm.interaction.foreground_input().check()

    def test_only_the_installed_adapter_may_send(self):
        self.child()
        old = self.dm.interaction
        self.dm.interaction = rt.ChildSessionAdapter(self.dm.capture_method, client=self.client)
        self.assertFalse(old.should_capture())
        self.assertRaises(RuntimeError, old.foreground_input)

    def test_one_switch_is_never_half_refused(self):
        """框架切换截图时会再设置输入方式；中途有任务启动也要完成这一次切换。"""
        self.child()
        with patch.object(rt, '_ok_switch_busy', side_effect=[None, '任务正在启动']):
            self.dm.set_capture('WGC')
        self.assertEqual((self.dm.config['capture'], self.dm.config['interaction']), ('WGC', 'HostInput'))
        self.alert.assert_not_called()

    def test_switch_arriving_during_a_refresh_still_releases_the_old_driver(self):
        driver = self.child()
        driver.send_key_down('w')
        original, late = self.dm.ensure_hwnd, [lambda: self.dm.set_capture('WGC')]
        self.dm.ensure_hwnd = lambda *args, **kwargs: late and late.pop()() or original(*args, **kwargs)
        self.dm.do_start(notify=False)
        self.assertIsInstance(self.dm.interaction, HostInput)
        self.assertEqual((self.client.state['down'], driver.held_names()), ([], []))
        self.assert_dead(driver)

    def test_switch_survives_a_device_list_change(self):
        """宿主游戏窗口出现或关闭会换掉设备编号；框架那一次 do_start 只重新选定设备，不连接。"""
        self.dm.do_start()
        self.dm.set_capture('ChildSession')
        self.dm.device_dict = {'pc_101': {'device': 'windows', 'imei': 'pc_101'}}
        self.dm.handler.drain()
        self.dm.interaction.foreground_input().check()


class StuckKeyTests(SwitchCase):
    """切走时 agent 没有应答：没松开的键不能忘掉，否则切回来会一直被当成人工按键。"""

    def setUp(self):
        super().setUp()
        self.frozen, real = False, self.client.call

        def call(cmd, **kwargs):
            if self.frozen:
                raise TimeoutError('timed out')
            return real(cmd, **kwargs)
        self.client.call = call
        driver = self.child()
        driver.send_key_down('w')
        driver.mouse_down(key='left')
        self.finish_task(driver)
        self.frozen = True
        self.switch('WGC')
        self.frozen = False
        self.assertEqual(self.client.state['down'], [87, 1])

    def test_the_next_task_after_switching_back_releases_them(self):
        self.assertEqual(self.alert.call_count, 1)
        for text in ('left、w', '没能松开'):
            self.assertIn(text, self.alert.call_args.args[0])
        self.switch('ChildSession')
        self.dm.interaction.foreground_input().check()
        self.assertEqual(self.client.state['down'], [])
        self.assertEqual(self.alert.call_count, 1)

    def test_they_survive_a_failed_switch_and_more_switches(self):
        with patch.object(self.dm, 'child_session_client', side_effect=OSError('boom')):
            self.switch('ChildSession')
        self.switch('WGC')
        self.switch('ChildSession')
        self.switch('WGC')  # 没有运行任务就又切走：这次 agent 有应答，直接松开
        self.assertEqual(self.client.state['down'], [])
        self.switch('ChildSession')
        self.dm.interaction.foreground_input().check()

    def test_a_replaced_agent_refuses_with_its_own_message(self):
        self.client.state['agent_pid'] = 13
        self.switch('ChildSession')
        with self.assertRaisesRegex(RuntimeError, 'agent 已更换，上次按住的 left、w 可能没有松开'):
            self.dm.interaction.foreground_input()
        self.assertEqual(self.client.state['down'], [87, 1])  # 可能是用户按着的，不代为松开
        self.client.state['down'].clear()
        self.dm.interaction.foreground_input().check()

    def test_a_replaced_session_drops_the_record(self):
        self.client.state.update(agent_pid=13, session=3, down=[])
        self.switch('ChildSession')
        self.dm.interaction.foreground_input().check()
        self.assertEqual(self.dm.interaction._drivers[0].held_names(), [])
        self.assertEqual(len(self.dm.interaction._drivers), 1)


class ChangeOfMindTests(SwitchCase):
    """切走时 agent 卡住，用户在松键结束前又选回子会话：框架沿用同一个适配器。"""

    def setUp(self):
        super().setUp()
        self.frozen, self.picks, real = True, [], self.client.call

        def call(cmd, **kwargs):
            if cmd in ('key_up', 'mouse_up'):
                if self.picks:
                    self.dm.set_capture(self.picks.pop(0))
                if self.frozen:
                    raise TimeoutError('timed out')
            return real(cmd, **kwargs)
        driver = self.child()
        self.adapter = self.dm.interaction
        driver.send_key_down('w')
        driver.mouse_down(key='left')
        self.finish_task(driver)
        self.client.call = call

    def change_mind(self, *picks):
        self.picks = list(picks)
        errors = self.switch('WGC')
        self.assertEqual(self.picks, [])
        self.frozen = False
        return errors

    def next_task(self):
        """新任务能开始，没有键仍按住，也没有留下旧记录。"""
        driver = self.dm.interaction.foreground_input()
        driver.check()
        self.assertEqual(self.client.state['down'], [])
        self.assertEqual(self.dm.interaction._drivers, [driver])
        return driver

    def test_the_same_adapter_still_releases_the_keys(self):
        self.assertEqual(self.change_mind('ChildSession'), [])
        self.assertIs(self.dm.interaction, self.adapter)
        self.assertEqual(self.client.state['down'], [87, 1])
        self.next_task()

    def test_changing_twice(self):
        self.assertEqual(self.change_mind('ChildSession', 'WGC'), [])
        self.assertIsInstance(self.dm.interaction, HostInput)
        self.switch('ChildSession')
        self.finish_task(self.next_task())
        self.switch('WGC')
        self.switch('ChildSession')
        self.assertEqual(self.dm.interaction._drivers, [])  # 已松开的不再传下去

    def test_release_that_succeeds_leaves_no_record(self):
        self.frozen = False
        self.change_mind('ChildSession')
        self.assertEqual(self.client.state['down'], [])
        self.alert.assert_not_called()
        self.client.state['down'].append(87)  # 之后由用户按住：不能代为松开
        releases = self.client.names().count('key_up')
        with self.assertRaisesRegex(RuntimeError, '手动按键'):
            self.dm.interaction.foreground_input()
        self.assertEqual(self.client.names().count('key_up'), releases)
        self.client.state['down'].clear()
        self.next_task()

    def test_followed_by_a_failed_switch(self):
        with patch.object(self.dm, 'child_session_client', side_effect=OSError('boom')):
            self.assertEqual(len(self.change_mind('ChildSession')), 2)  # 正在执行的和排在后面的两次都失败
            self.assertIsInstance(self.dm.interaction, rt._Disconnected)
        self.dm.do_start(notify=False)
        self.next_task()


class FailureTests(SwitchCase):
    def test_failed_refresh_ends_the_running_task_with_a_reason(self):
        """interaction 为空时 OK 的 sleep 会一直等待，任务必须由切换保护结束。"""
        driver = self.child()
        task = SimpleNamespace(_enabled=True, enabled=True, paused=False, running=True, sleep_check_interval=-1,
                               info_set=Mock(), unpause=Mock())
        task.disable = lambda: task.__dict__.update(_enabled=False, enabled=False)
        queued = SimpleNamespace(enabled=True, paused=False, info_set=Mock())
        queued.disable = lambda: queued.__dict__.update(enabled=False)
        executor = self.og.executor = TaskExecutor.__new__(TaskExecutor)
        executor.__dict__.update(device_manager=self.dm, exit_event=ExitEvent(), paused=False, current_task=task,
                                 current_job=None, debug_mode=False, _exclusive_owner=None, _wake_version=0,
                                 onetime_tasks=[task, queued], pause_end_time=0, _frame=None, scene=None,
                                 _wake_condition=threading.Condition())
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start, notify=False)
        ended = []

        def sleep():
            try:
                executor.sleep(.01)
            except TaskDisabledException:
                ended.append(True)
        waiting = executor.thread = threading.Thread(target=sleep, daemon=True)
        waiting.start()
        waiting.join(3)
        self.addCleanup(executor.exit_event.set)
        self.assertEqual(ended, [True])
        self.assertFalse(queued.enabled)
        self.assertEqual(self.alert.call_count, 1)
        self.assertIn('已停止正在进行的操作', self.alert.call_args.args[0])
        task.info_set.assert_called_once()
        self.assert_dead(driver)

    def test_failed_switch_leaves_nothing_and_a_retry_recovers(self):
        self.dm.do_start()
        host = self.dm.capture_method
        with patch.object(self.dm, 'child_session_client', side_effect=OSError('boom')):
            self.assertEqual(len(self.switch('ChildSession')), 1)
            self.assertEqual((type(self.dm.interaction), self.dm.capture_method), (rt._Disconnected, None))
            self.assertTrue(host.closed)
            self.assertTrue(self.dm._ok_switch_failed)
            self.assertEqual(self.alert.call_count, 1)
            self.assertRaises(OSError, self.dm.do_start, notify=False)
            self.assertTrue(self.dm._ok_switch_failed)
        self.dm.do_start(notify=False)  # 连接面板的刷新按钮和「开始」都会执行；界面不会对已选中的项再发一次选择
        driver = self.dm.interaction.foreground_input()
        driver.send_key('w')
        self.assertEqual(self.client.landed, ['key_down'])
        self.assertFalse(self.dm._ok_switch_failed)

    def test_failed_refresh_closes_the_old_driver_and_releases_its_keys(self):
        driver = self.child()
        adapter = self.dm.interaction
        driver.send_key_down('w')
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start)
        self.assertEqual(self.client.state['down'], [])
        self.assert_dead(driver)
        self.assertRaises(RuntimeError, adapter.foreground_input)

    def test_failure_can_be_left_by_choosing_the_host(self):
        with patch.object(self.dm, 'child_session_client', side_effect=OSError('boom')):
            self.switch('ChildSession')
        self.switch('WGC')
        self.assertIsInstance(self.dm.interaction, HostInput)
        self.assertFalse(self.dm._ok_switch_failed)

    def test_switching_to_wgc_without_a_game_is_not_a_failure(self):
        """宿主没有打开游戏时截图为空。之后要能由「开始」启动游戏，与默认启动相同。"""
        driver = self.child()
        self.host_result = lambda: None
        self.assertEqual(self.switch('WGC'), [])
        self.assertFalse(self.dm._ok_switch_failed)
        self.alert.assert_not_called()
        self.assert_dead(driver)
        self.host_result = HostCapture
        self.dm.do_start(notify=False)
        self.assertIsInstance(self.dm.capture_method, HostCapture)


class AutoStartTests(SwitchCase):
    """连接后自动启动游戏的命令不经过输入驱动，也要遵守「切换失败或排队时不发送输入」。"""

    def setUp(self):
        super().setUp()
        self.sent, self.info = [], {'ok': True, 'launcher_found': True, 'startable': True}
        self.agent_call, self.client.call = self.client.call, self.call  # 只接管启动器命令
        self.dm.get_preferred_device = lambda: {'device': 'windows'}
        self.dm.get_exe_path = lambda device: 'D:/Game/game.exe'
        self.on_info = lambda: None
        win_api = SimpleNamespace(child_session_id=lambda: 31)
        for mocker in (patch.object(rt, 'find_launcher', return_value='D:/Game/Launcher.exe'),
                       patch.dict('sys.modules', {'ok.child_session.win_api': win_api}),
                       patch('ok.child_session.win_api', win_api, create=True),
                       patch('src.child_start.wait_for_window', return_value=(True, None)),
                       patch('src.child_start._listen_f10', F10Keys().listen),
                       patch.object(rt, 'request_entry', lambda dm, f10: None)):
            mocker.start()
            self.addCleanup(mocker.stop)

    def call(self, cmd, **kwargs):
        if cmd == 'launcher_info':
            self.on_info()
            return dict(self.info)
        if cmd not in ('launch', 'launcher_start'):
            return self.agent_call(cmd, **kwargs)
        self.sent.append(cmd)
        self.info = {'ok': True, 'launcher_found': True, 'startable': True}
        return {'invoked': True}

    def ready(self):
        status = {'session': 31, 'agent': {'exists': False}}
        tab = SimpleNamespace(_disposed=False, _starting=False, _agent_ready=True, settings={}, _status=status,
                              _ok_user_connect=True, _ok_consent_generation=None, _launch_generation=None,
                              view=SimpleNamespace(is_connected=True), device_manager=self.dm)
        started = rt.maybe_auto_start_child_game(tab, status)
        if started:
            tab._ok_autostart_thread.join(5)
            self.assertFalse(tab._ok_autostart_thread.is_alive())
        return started

    def fail(self, msg=None):
        if msg is not None:
            return super().fail(msg)
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start, notify=False)
        self.assertTrue(self.dm._ok_switch_failed)

    def test_failed_or_queued_switch_starts_nothing(self):
        self.switch('ChildSession')
        self.fail()
        self.assertFalse(self.ready())
        self.dm.do_start(notify=False)  # 恢复后，下一次状态刷新照常启动
        self.dm._ok_switch_seq += 1
        self.assertFalse(self.ready())
        self.dm._ok_switch_seq -= 1
        self.assertEqual(self.sent, [])
        self.assertTrue(self.ready())
        self.assertEqual(self.sent, ['launcher_start'])

    def test_failure_while_waiting_for_the_launcher_sends_nothing_more(self):
        for info, before in (({'ok': True, 'launcher_found': True, 'startable': True}, []),
                             ({'ok': True, 'launcher_found': False}, []),
                             ({'ok': True, 'launcher_found': False}, ['launch'])):
            with self.subTest(info=info, before=before):
                self.dm.do_start(notify=False)
                self.switch('ChildSession')
                self.sent, self.info, self.on_info = [], info, lambda: None

                def on_info():
                    if self.sent == before and not self.dm._ok_switch_failed:
                        self.fail()
                self.on_info = on_info
                self.assertTrue(self.ready())
                self.assertEqual(self.sent, before)


class RefusalTests(SwitchCase):
    def pick(self, name):
        """上游槽函数没有 try/except：拒绝时不能抛出，还要走到刷新选项这一步。"""
        from ok.ui.qt.shell.connection import ConnectionPopover
        popover = SimpleNamespace(_capture_names=[name], _interaction_names=['HostInput'],
                                  _refresh_device_state=Mock(), changed=Mock())
        ConnectionPopover._on_capture_picked(popover, 0)
        popover._refresh_device_state.assert_called_once_with()
        ConnectionPopover._on_interaction_picked(popover, 0)

    @unittest.skipUnless(importlib.util.find_spec('PySide6'), '需要 OK 界面模块')
    def test_busy_switch_is_refused_and_the_driver_stays(self):
        driver = self.child()
        adapter, executor = self.dm.interaction, self.og.executor
        tab = self.dm._ok_child_tab = SimpleNamespace()
        self.dm._ok_child_tabs = [tab]
        for owner, name, value in ((executor, 'current_job', object()),
                                   (executor, '_exclusive_owner', 'mcp'), 
                                   # 已取出但还没设为 current_task 的任务也是 enabled
                                   (executor, 'onetime_tasks', [SimpleNamespace(enabled=True)]),
                                   (self.og.app.start_controller, 'starting', True),
                                   (tab, '_starting', True), (tab, '_ok_autostart_running', True)):
            with self.subTest(name=name):
                before = getattr(owner, name, None)
                setattr(owner, name, value)
                self.alert.reset_mock()
                self.signals.adb_devices.emit.reset_mock()
                self.pick('WGC')
                setattr(owner, name, before)
                self.assertEqual(self.dm.config['capture'], 'ChildSession')
                self.assertEqual(self.dm.config['interaction'], 'ChildSession')
                self.assertEqual(self.dm.handler.queue, [])
                self.assertIs(self.dm.interaction, adapter)
                self.assertEqual(self.alert.call_count, 2)
                self.assertIn('不能切换', self.alert.call_args.args[0])
                self.assertEqual(self.signals.adb_devices.emit.call_count, 2)
                driver.send_key('w')

    def test_title_entry_runs_inside_the_task_so_switching_is_refused(self):
        """标题进入在任务准备阶段执行，此时 current_task 已设置。"""
        self.child()
        adapter, task = self.dm.interaction, SimpleNamespace(enabled=True)
        self.og.executor.current_task = task
        self.og.executor.onetime_tasks = [task]
        executor = SimpleNamespace(current_task=task, interaction=adapter)

        def enter(*args):
            self.dm.set_capture('WGC')
            return True
        with patch('src.child_title.ensure_title_entered', side_effect=enter):
            self.assertTrue(rt.maybe_enter_title_for_executor(executor, None))
        self.assertEqual(self.dm.config['capture'], 'ChildSession')
        self.assertTrue(adapter.should_capture())


class ExecutorLoopTests(SwitchCase):
    """真实的 OK 执行器循环：常驻的模糊保持（FramePumpTask）、实时辅助和普通任务。"""

    def setUp(self):
        from ok.core import events
        from ok.task import task
        from src.tasks import AssistTask
        from src.tasks.FramePumpTask import FramePumpTask
        import numpy as np
        # 先加载任务，避免首次导入时保存切换测试的错误提示和信号替身。
        super().setUp()
        self.assertIs(task.communicate, events.communicate)
        signals = Mock()
        real_sleep = threading.Event().wait
        rt.time.sleep.side_effect = lambda seconds: real_sleep(min(seconds, .01))
        for mocker in (patch('ok.task.TaskExecutor.communicate', signals), patch('ok.task.task.communicate', signals),
                       patch('ok.task.TaskExecutor.prevent_sleeping'),
                       patch('ok.device.capture_methods.child_session.ChildSessionCaptureMethod.connected',
                             return_value=True),
                       patch.object(AssistTask, 'player_idle', return_value=9),
                       patch.object(AssistTask, 'f10_down', return_value=False)):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.notices, case = signals.notification.emit, self
        self.fight, self.fighting, self.step = threading.Event(), threading.Event(), ''
        frame = np.zeros((1080, 1920, 3), np.uint8)
        self.client.frame = lambda: real_sleep(.001) or frame
        self.assertEqual(self.switch('ChildSession'), [])
        executor = self.executor = self.og.executor = TaskExecutor.__new__(TaskExecutor)
        executor.__dict__.update(
            device_manager=self.dm, exit_event=ExitEvent(), paused=False, pause_start=0, pause_end_time=0,
            current_task=None, current_job=None, _exclusive_owner=None, debug_mode=False, scene=None, _frame=None,
            _last_frame=None, _last_frame_time=0, lock=threading.RLock(), _wake_condition=threading.Condition(),
            _wake_version=0, _job_queue=[], onetime_tasks=[], onetime_task_queue=[], trigger_task_index=-1,
            basic_options={'Trigger Interval': 1}, trigger_tasks=[],
            # 叠加一直需要新画面，模糊保持就会不停取帧
            blur_overlay_processor=SimpleNamespace(enabled=lambda: True, visible=True, overlay_active=False,
                                                   last_submitted=0, interval=lambda: 0, next_frame=lambda frame: None))

        class Fighter(AssistTask.Assist):
            """接手、租约、让开和报错都用真实的 Assist.run，只替换识别和战斗内容。"""
            on_foreground = picture = lambda self: True

            def seen(self, frame):
                return case.fight.is_set()

            def engage(self, native, lease):
                native.send_key_down('w')
                while case.fight.is_set():
                    lease.assert_valid()
                    if case.step != '只等画面':
                        native.check()
                    case.fighting.set()
                    if case.step == '只检查输入':
                        rt.time.sleep(.005)
                    elif case.step == '只等画面':
                        self.next_frame()
                    else:
                        self.sleep(.005)
                native.send_key_up('w')

        class Manual(AssistTask.CombatTask):
            def run(self):
                case.running.set()
                while True:
                    self.sleep(.005)

        self.running = threading.Event()
        self.pump, self.assist = self.task(FramePumpTask, '模糊保持'), self.task(Fighter, '实时辅助')
        self.manual = self.task(Manual, '普通任务', enabled=False)
        executor.trigger_tasks, executor.onetime_tasks = [self.pump, self.assist], [self.manual]
        executor.thread = threading.Thread(target=executor.execute, daemon=True)
        self.addCleanup(self.finish)
        executor.thread.start()
        self.until(lambda: executor.current_task is self.pump)

    def finish(self):
        self.fight.clear()
        self.executor.exit_event.set()
        self.executor._wake_executor()  # 否则空闲的执行器要等满 1 秒才看到退出
        self.executor.thread.join(5)
        self.assertFalse(self.executor.thread.is_alive())

    def task(self, kind, name, enabled=True):
        with patch.object(kind, '__init__', lambda self: None):
            task = kind()
        task.__dict__.update(name=name, _enabled=enabled, config={'_enabled': enabled}, trigger_interval=0,
                             last_trigger_time=0, running=False, _executor=self.og.executor, sleep_check_interval=-1,
                             last_sleep_check_time=0, in_sleep_check=False, _paused=False, info={}, start_time=0,
                             exit_after_task=False, _app=SimpleNamespace(tr=str), logger=Mock())
        return task

    def until(self, condition, seconds=5):
        tick = threading.Event()
        for _ in range(int(seconds / .002)):
            if condition():
                return
            tick.wait(.002)
        self.fail(f'等待超时：{self.executor.current_task} 暂停={self.executor.paused} {self.dm.interaction} '
                  f'{self.dm.capture_method} 线程={self.executor.thread.is_alive()}')

    def test_capture_lost_just_before_the_foreground_check_keeps_the_assist_on(self):
        """实时辅助刚取到画面，刷新失败就撤掉了截图方式：算不在前台，不能报错后被框架保存为关闭。"""
        from src.tasks.AssistTask import Assist
        checks = []

        def lost(task):
            with patch.object(self.dm, 'capture_method', None):
                result = Assist.on_foreground(task)
            checks.append(1)
            return result
        with patch.dict('sys.modules', {'win32gui': SimpleNamespace(GetForegroundWindow=lambda: 0)}), \
                patch.object(type(self.assist), 'on_foreground', lost):
            self.until(lambda: len(checks) >= 3 or not self.assist._enabled)
        self.assertTrue(self.assist._enabled)
        self.assertEqual(self.assist.config, {'_enabled': True})
        self.assertFalse(self.fighting.is_set())

    def start_fight(self):
        self.fight.set()
        self.assertTrue(self.fighting.wait(5))

    def start_manual(self):
        self.manual._enabled = True
        self.executor.enqueue_onetime_task(self.manual)
        self.assertTrue(self.running.wait(5))

    def pick(self, target):
        self.alert.reset_mock()
        self.assertEqual(self.switch(target), [])
        return self.dm.config['capture'] == target

    def break_refresh(self):
        self.alert.reset_mock()
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start, notify=False)

    def assert_frames(self):
        """模糊保持仍在取新画面。"""
        before = self.executor._last_frame_time
        self.until(lambda: self.executor._last_frame_time > before)

    def assert_triggers_kept(self):
        for task in (self.pump, self.assist):
            self.assertEqual((task._enabled, task.config), (True, {'_enabled': True}), task.name)

    def test_idle_triggers_never_block_a_switch(self):
        for _ in range(20):
            for target in ('WGC', 'ChildSession'):
                self.assertTrue(self.pick(target))
        # OK 只在暂停时允许选择截图方式。还没有画面时暂停，模糊保持会一直停在取帧里，current_task 就是它。
        def connected(*_):
            if self.executor.is_executor_thread() and self.executor.current_task is self.pump:
                self.executor.pause()  # 正在取帧时暂停，不靠时间碰运气
            return False
        with patch('ok.device.capture_methods.child_session.ChildSessionCaptureMethod.connected', connected):
            self.until(lambda: self.executor.paused)
            self.assertIs(self.executor.current_task, self.pump)
            self.assertTrue(self.pick('WGC'))
            self.assertIs(self.executor.current_task, self.pump)
        self.executor.start()
        self.assertTrue(self.pick('ChildSession'))
        self.assert_frames()
        self.alert.assert_not_called()
        self.assert_triggers_kept()

    def test_one_time_task_blocks_a_switch(self):
        self.start_manual()
        self.assertFalse(self.pick('WGC'))
        self.executor.pause()
        self.assertFalse(self.pick('WGC'))
        self.executor.start()
        self.manual.disable()
        self.until(lambda: self.executor.current_task is not self.manual)
        self.assertTrue(self.pick('WGC'))
        self.assert_triggers_kept()

    def test_fighting_trigger_blocks_a_switch_until_it_lets_go(self):
        self.start_fight()
        self.assertFalse(self.pick('WGC'))
        self.assertIn('正在操作游戏', self.alert.call_args.args[0])
        self.fight.clear()
        self.until(lambda: not rt.default_lease_manager().held)
        self.assertTrue(self.pick('WGC'))
        self.assertEqual(self.client.state['down'], [])
        self.assert_triggers_kept()

    def test_failed_refresh_leaves_idle_triggers_alone(self):
        for paused in (False, True):
            with self.subTest(paused=paused):
                if paused:
                    self.executor.pause()
                self.break_refresh()
                self.alert.assert_not_called()  # 没有打断任何操作
                self.assert_triggers_kept()
                self.dm.do_start(notify=False)
                self.executor.start()
                self.assert_frames()
        self.notices.assert_not_called()

    def test_failed_refresh_ends_the_one_time_task_only(self):
        self.start_manual()
        self.break_refresh()
        self.until(lambda: self.executor.current_task is not self.manual)
        self.assertFalse(self.manual._enabled)
        self.assertIn('已停止正在进行的操作', self.alert.call_args.args[0])
        self.assert_triggers_kept()

    def test_failed_refresh_ends_the_fight_without_switching_the_assist_off(self):
        for self.step in ('', '只检查输入', '只等画面') * 3:
            self.fight.clear()
            self.until(lambda: not rt.default_lease_manager().held)
            self.fighting.clear()
            self.start_fight()
            self.break_refresh()
            self.until(lambda: not rt.default_lease_manager().held)
            self.assertIn('已停止正在进行的操作', self.alert.call_args.args[0])
            self.assertEqual(self.client.state['down'], [])
            self.assert_triggers_kept()
            self.assertTrue(self.pick('WGC'))  # 不会一直占着
            self.assertTrue(self.pick('ChildSession'))
        self.step = ''
        self.fighting.clear()
        self.assertTrue(self.fighting.wait(5))  # 恢复后自动接着打

    def test_trigger_that_takes_over_during_a_switch_is_not_switched_off(self):
        """连接还没换好时刚好接手：输入被拒绝，这一次结束，开关不变。"""
        self.dm._ok_switch_seq += 1
        with patch.object(rt.ChildSessionAdapter, 'should_capture', return_value=True):
            self.fight.set()
            self.until(lambda: self.notices.called)
        self.assertFalse(self.fighting.is_set())
        self.assertEqual(self.notices.call_args.args[:2], ('Stopped', '实时辅助'))
        self.assert_triggers_kept()
        self.dm._ok_switch_seq -= 1
        self.assertTrue(self.fighting.wait(5))


class TitleRecordTests(SwitchCase):
    def enter(self):
        result, looks = enter(self.dm.interaction, CONFIRM, CONFIRM, CONFIRM, CONFIRM, HOME, HOME)
        return result, bool(looks)

    def test_title_is_clicked_once_across_switches(self):
        self.switch('ChildSession')
        self.assertRaises(RuntimeError, enter, self.dm.interaction, CONFIRM, CONFIRM, CONFIRM, CONFIRM, LOADING)
        self.assertEqual(self.client.landed, ['click'])
        first = self.dm.interaction
        self.switch('WGC')
        self.switch('ChildSession')
        self.assertIsNot(self.dm.interaction, first)
        self.assertEqual(self.enter(), (True, True))  # 只等待，不再点击
        self.switch('WGC')
        self.switch('ChildSession')
        self.assertEqual(self.enter(), (False, False))  # 已确认进入，直接开始任务
        self.assertEqual(self.client.landed, ['click'])

    def test_every_title_record_follows_the_switch(self):
        """唤醒过、只看到过提示、只看到过标题：切换后同样不重复唤醒，也不放行加载画面。"""
        for views, clicks in (((WAKE, WAKE, WAKE, WAKE, LOADING), 1), ((CONFIRM, CONFIRM, LOADING), 0),
                              ((('title', None),), 0)):
            with self.subTest(views=views):
                self.client.landed.clear()
                self.client.state['game_pid'] += 1
                self.switch('ChildSession')
                self.assertRaises(RuntimeError, enter, self.dm.interaction, *views)
                self.switch('WGC')
                self.switch('ChildSession')
                after = (WAKE, WAKE, WAKE, LOADING) if clicks or views[0] is CONFIRM else (LOADING,)
                self.assertRaises(RuntimeError, enter, self.dm.interaction, *after)
                self.assertEqual(len(self.client.landed), clicks)
                self.switch('WGC')

    def test_failed_switch_also_keeps_the_record(self):
        self.switch('ChildSession')
        self.enter()
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start)
        self.dm.do_start()
        self.assertEqual(self.enter(), (False, False))
        self.assertEqual(self.client.landed, ['click'])

    def test_failure_after_the_new_adapter_exists_keeps_the_record(self):
        self.switch('ChildSession')
        self.enter()
        self.switch('WGC')
        from ok.device.capture_methods.child_session import ChildSessionCaptureMethod
        with patch.object(ChildSessionCaptureMethod, 'connected', side_effect=TypeError('boom')):
            self.assertEqual(len(self.switch('ChildSession')), 1)  # 适配器已经建好，随后出错
        self.dm.do_start()
        self.assertEqual(self.dm.interaction._ok_title_clicked_pid, self.client.state['game_pid'])
        self.enter()
        self.assertEqual(self.client.landed, ['click'])

    def test_another_agent_with_the_same_game_pid_must_confirm_again(self):
        for changed, before in itertools.product(({'agent_pid': 13}, {'session': 3}), (False, True)):
            with self.subTest(changed=changed, before=before):
                self.client.landed.clear()
                self.client.state.update(agent_pid=12, session=2, game_pid=self.client.state['game_pid'] + 1)
                self.switch('ChildSession')
                self.assertEqual(self.enter(), (True, True))
                if before:  # agent 在切走之前就已更换
                    self.client.state.update(changed)
                self.switch('WGC')
                self.client.state.update(changed)
                self.switch('ChildSession')
                self.assertIsNone(self.dm.interaction._ok_title_entered_pid)
                self.assertEqual(self.enter(), (True, True))
                self.assertEqual(self.client.landed, ['click'])
                self.switch('WGC')


class TitleClickInFlightTests(SwitchCase):
    """标题点击还在等应答时，截图连接断开或被切走。用事件固定先后，不靠等待时间。"""

    view = CONFIRM

    def setUp(self):
        super().setUp()
        self.switch('ChildSession')
        self.first = self.dm.interaction
        self.sent, self.reply, self.closing = threading.Event(), threading.Event(), threading.Event()
        self.returned, self.record = threading.Event(), threading.Event()
        self.addCleanup(lambda: [event.set() for event in (self.reply, self.record)])
        self.outcome, real, build = 'late', self.client.call, self.first._new

        def call(cmd, **kwargs):
            if cmd != 'click' or self.sent.is_set():
                return real(cmd, **kwargs)
            result = {'error': 'not sent: target point is covered'} if self.outcome == 'not sent' else real(cmd, **kwargs)
            self.sent.set()
            self.reply.wait(10)
            if self.outcome == 'lost':
                raise TimeoutError('timed out')
            return result
        self.client.call = call

        def new(estate=False):
            driver = build(estate)
            click, destroy = driver.click_client, driver.on_destroy

            def click_client(*args, **kwargs):
                try:
                    return click(*args, **kwargs)
                finally:  # 已有结果，旧任务还没有继续
                    self.returned.set()
                    self.record.wait(10)

            def on_destroy():
                self.closing.set()
                destroy()
            driver.click_client, driver.on_destroy = click_client, on_destroy
            return driver
        self.first._new = new

    def enter(self):
        """在标题画面运行一次任务；点击之后一直没有进入。"""
        self.assertRaises(RuntimeError, enter, self.dm.interaction, self.view, self.view, self.view, self.view, LOADING)

    def run_case(self, outcome, *steps, write_last):
        """steps 在点击等待应答时执行；write_last 为真时，等新适配器装好后旧任务才继续。"""
        self.outcome = outcome
        clicking = threading.Thread(target=self.enter)
        clicking.start()
        self.assertTrue(self.sent.wait(5))
        breaking = threading.Thread(target=lambda: [step() for step in steps])
        breaking.start()
        self.assertTrue(self.closing.wait(5))  # 旧驱动正在关闭，等这次点击结束
        self.reply.set()
        self.assertTrue(self.returned.wait(5))
        if not write_last:
            self.record.set()
            clicking.join(5)
        breaking.join(5)
        self.assertFalse(breaking.is_alive())
        self.assertIsInstance(self.dm.interaction, rt.ChildSessionAdapter)
        self.assertIsNot(self.dm.interaction, self.first)
        self.record.set()
        clicking.join(5)
        self.assertFalse(clicking.is_alive())

    def broken_refresh(self):
        with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
            self.assertRaises(OSError, self.dm.do_start, notify=False)
        self.dm.do_start(notify=False)

    def round_trip(self):
        self.switch('WGC')
        self.switch('ChildSession')

    def test_a_click_that_may_have_landed_is_never_repeated(self):
        for breaking in (self.broken_refresh, self.round_trip):
            for outcome in ('late', 'lost'):
                for write_last in (False, True):
                    with self.subTest(breaking=breaking.__name__, outcome=outcome, write_last=write_last):
                        self.run_case(outcome, breaking, write_last=write_last)
                        self.enter()
                        self.round_trip()
                        self.enter()
                        self.assertEqual(self.client.landed, ['click'])
                    self.doCleanups()
                    self.setUp()

    def test_a_click_that_was_not_sent_may_be_sent_by_the_next_task(self):
        for breaking in (self.broken_refresh, self.round_trip):
            with self.subTest(breaking=breaking.__name__):
                self.run_case('not sent', breaking, write_last=True)
                self.assertEqual(self.client.landed, [])
                self.dm.interaction.client.call('ok_clear_stop')
                self.enter()
                self.enter()
                self.assertEqual(self.client.landed, ['click'])
            self.doCleanups()
            self.setUp()

    def test_a_restarted_game_gets_its_own_click(self):
        self.run_case('late', self.broken_refresh, write_last=True)
        self.client.state['game_pid'] += 1
        self.enter()
        self.enter()
        self.assertEqual(self.client.landed, ['click', 'click'])

    def test_late_confirmation_on_a_closed_adapter_is_not_trusted(self):
        """「已进入」会放行任务：旧适配器关闭后才写入的不算，下一个任务重新确认。"""
        self.round_trip()
        self.first._ok_title_seen_pid = self.first._ok_title_clicked_pid = self.first._ok_title_entered_pid = 88
        self.first._ok_title_entered_by = 2, 12, 101
        self.assertEqual(self.dm.interaction._ok_title_clicked_pid, 88)
        self.assertIsNone(self.dm.interaction._ok_title_entered_pid)
        self.round_trip()
        self.assertRaises(RuntimeError, enter, self.dm.interaction, LOADING)

    def reserving(self, name):
        """停在登记之后、得到结果之前。"""
        entry = child_title.TitleEntry(self.first, SimpleNamespace(executor=SimpleNamespace(
            check_enabled=lambda check_pause=True: None, blocked_by_pause=lambda: False), paused=False, info_set=Mock()),
                                       SimpleNamespace(pressed=False))
        entry.open()
        entry.frame_at = child_title.time.monotonic()
        self.addCleanup(entry.close)
        return entry.reserve(name)

    def test_undo_after_the_adapter_was_replaced(self):
        """确定没有发出时才撤销：写到共用的记录里，只撤销自己的进程。"""
        for name in ('_ok_title_wake_pid', '_ok_title_clicked_pid'):
            for later, left in ((None, 77), (99, 99)):
                with self.subTest(name=name, later=later):
                    setattr(self.first, name, 77)  # 更早的进程
                    with self.assertRaises(rt.InputNotSent), self.reserving(name):
                        self.round_trip()
                        self.assertIsNot(self.dm.interaction, self.first)
                        self.assertEqual(getattr(self.dm.interaction, name), 88)
                        if later:
                            setattr(self.dm.interaction, name, later)
                        raise rt.InputNotSent('not sent')
                    self.assertEqual(getattr(self.dm.interaction, name), left)
                self.doCleanups()
                self.setUp()


class TitleWakeInFlightTests(TitleClickInFlightTests):
    """同样的先后，换成唤醒点击。"""
    view = WAKE

    def test_confirm_is_still_available_once_after_an_unclear_wake(self):
        self.run_case('lost', self.broken_refresh, write_last=True)
        for _ in range(2):
            self.assertRaises(RuntimeError, enter, self.dm.interaction, CONFIRM, CONFIRM, CONFIRM, LOADING)
        self.assertEqual(self.client.landed, ['click', 'click'])  # 唤醒一次、确认一次


class EstateInFlightTests(SwitchCase):
    def test_a_refresh_that_fails_during_the_claim_keeps_the_record(self):
        """地产记录在点击前已写入磁盘，不随适配器或驱动消失。"""
        from ok import Box
        self.switch('ChildSession')
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        lock = Path(folder.name, 'pending.txt')
        sent, reply, closing, real = threading.Event(), threading.Event(), threading.Event(), self.client.call

        def call(cmd, **kwargs):
            result = real(cmd, **kwargs)
            if cmd == 'click':
                sent.set()
                reply.wait(10)
            return result
        self.client.call = call
        with patch.object(rt, 'LOCK', lock):
            driver = self.dm.interaction.estate_input()
            destroy = driver.on_destroy
            driver.on_destroy = lambda: closing.set() or destroy()
            claiming = threading.Thread(target=driver.send, args=(BONUS, (Box(100, 390, 20, 20, name=BONUS),)))
            claiming.start()
            self.assertTrue(sent.wait(5))

            def refresh():
                with patch.object(self.dm, 'ensure_hwnd', side_effect=OSError('boom')):
                    self.assertRaises(OSError, self.dm.do_start, notify=False)
            breaking = threading.Thread(target=refresh)
            breaking.start()
            self.assertTrue(closing.wait(5))
            reply.set()
            for thread in (claiming, breaking):
                thread.join(5)
                self.assertFalse(thread.is_alive())
            self.dm.do_start(notify=False)
            self.assertTrue(lock.exists())
            self.assertRaisesRegex(RuntimeError, '未核实', self.dm.interaction.estate_input)
        self.assertEqual(self.client.landed, ['click'])


if __name__ == '__main__':
    unittest.main()
