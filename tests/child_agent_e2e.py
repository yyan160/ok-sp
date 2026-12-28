"""端到端用例：真实的 AgentClient、agent 服务与 src/child_session_agent.py 经本地 TCP 通信，只模拟 Windows API。

由 tests/test_child_agent_e2e.py 在独立进程中运行。这里会替换 win32 与 pynput 模块并安装 agent 补丁，
不能与其他测试同进程。手动运行：python -m unittest tests.child_agent_e2e -v
"""
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

HWND, OTHER = 101, 999


class Desktop:
    """子会话桌面：光标、按下的键和已发生的输入。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.cursor, self.down, self.log = (500, 400), set(), []
        self.front, self.covered, self.size, self.title = HWND, False, (1920, 1080), 'SilverPalace '

    def under(self, point):
        inside = 0 <= point[0] < self.size[0] and 0 <= point[1] < self.size[1]
        return HWND if inside and not self.covered else OTHER


desk = Desktop()


class Stub(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return MagicMock(name=name)


def stub(name, **members):
    module = sys.modules[name] = Stub(name)
    module.__dict__.update(members)


class Mouse:
    BUTTONS = {'left': 1, 'right': 2, 'middle': 4, 'x1': 5, 'x2': 6}

    @property
    def position(self):
        return desk.cursor

    @position.setter
    def position(self, point):
        desk.cursor = tuple(point)

    def press(self, button):
        desk.down.add(self.BUTTONS[button])
        desk.log.append(('press', button))

    def release(self, button):
        desk.down.discard(self.BUTTONS[button])
        desk.log.append(('release', button))

    def scroll(self, _, amount):
        desk.log.append(('wheel', amount))


class Keyboard:
    @staticmethod
    def vks(key):
        return {'shift': {16, 160}, 'esc': {27}, 'space': {32}, 'f2': {113}}.get(key) or {ord(key.upper())}

    def press(self, key):
        desk.down |= self.vks(key)
        desk.log.append(('press', key))

    def release(self, key):
        desk.down -= self.vks(key)
        desk.log.append(('release', key))


def relative(dx, dy):
    desk.cursor = desk.cursor[0] + dx, desk.cursor[1] + dy
    desk.log.append(('turn', dx))


stub('win32gui', IsWindow=lambda h: h == HWND, IsWindowVisible=lambda h: True, IsIconic=lambda h: False,
     GetClientRect=lambda h: (0, 0, *desk.size), GetForegroundWindow=lambda: desk.front,
     GetCursorPos=lambda: desk.cursor, GetWindowText=lambda h: desk.title,
     GetClassName=lambda h: 'UnrealWindow', EnumWindows=lambda f, _: f(HWND, None), GetAncestor=lambda h, _: h,
     ScreenToClient=lambda h, p: tuple(p), ClientToScreen=lambda h, p: tuple(p), WindowFromPoint=desk.under)
stub('win32con', GA_ROOT=2)
stub('win32api', GetAsyncKeyState=lambda vk: 0x8000 if vk in desk.down else 0)
stub('win32process', GetWindowThreadProcessId=lambda h: (1, 88))
try:
    import winreg  # noqa: F401
except ImportError:
    stub('winreg')
stub('pynput', mouse=SimpleNamespace(Controller=Mouse, Button=SimpleNamespace(**{k: k for k in Mouse.BUTTONS})),
     keyboard=SimpleNamespace(Controller=Keyboard, Key={k: k for k in ('shift', 'esc', 'space', 'f2')}))

STATE = tempfile.TemporaryDirectory()
os.environ['OK_SP_CHILD_STATE_DIR'] = STATE.name

import psutil  # noqa: E402
from ok.child_session import agent_server, client as ok_client, protocol, win_api  # noqa: E402

from src import child_session_agent as agent_module, child_session_runtime as rt, child_start  # noqa: E402
from tests.child_agent_fakes import FakeAgentClient  # noqa: E402
from tests.child_title_fakes import CONFIRM, HOME, enter  # noqa: E402

psutil.Process = lambda pid=None: SimpleNamespace(exe=lambda: rt.GAME_EXE, name=lambda: rt.GAME_EXE,
                                                  create_time=lambda: time.time() - 1000.5)
win_api.current_session_id = lambda: 2
win_api.is_elevated = lambda: True
agent_module._install()
agent_module._send_relative_mouse_input = relative
rt._f10_pressed = lambda: False


def nothing():
    return None


class Session:
    """lose[cmd]=n：执行后不应答并断开；stall[cmd]=事件：收到后等事件再执行；mute 中的命令执行后不应答。"""

    def __init__(self):
        desk.reset()
        self.lose, self.stall, self.mute, self.seen = {}, {}, set(), []
        self.finish = threading.Event()
        self.threads, self.conns, self.listeners = [], [], []
        self.start_agent(os.getpid(), 2)
        self.client = ok_client.AgentClient(STATE.name)
        window = SimpleNamespace(hwnd=0, visible_monitors=[], is_child_session=True)
        capture = SimpleNamespace(client=self.client, hwnd_window=window, capture_hwnd=0)
        self.adapter = rt.ChildSessionAdapter(capture, window, self.client)
        self.driver = self.adapter.foreground_input()
        self.seen.clear()

    def start_agent(self, pid, session):
        """启动 agent 并写状态文件；再次调用即换成另一个 agent，原有连接断开。"""
        for conn in self.conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.agent = agent_server.Agent(STATE.name, lambda *parts: None)
        self.agent.window.configure({'exe': rt.GAME_EXE, 'hwnd_class': rt.GAME_CLASS})
        self.agent.session = session
        real = self.agent.handle

        def handle(cmd, req):
            self.seen.append(cmd)
            if cmd in self.stall:
                self.stall[cmd].wait(10)
            reply = real(cmd, req)
            if cmd == 'ok_probe':
                reply[0]['agent_pid'] = pid
            if self.lose.get(cmd, 0) > 0:
                self.lose[cmd] -= 1
                raise SystemExit
            if cmd in self.mute:
                self.finish.wait(10)
            return reply
        self.agent.handle = handle
        server = socket.create_server(('127.0.0.1', 0))
        accepting = threading.Thread(target=self.accept, args=(server, self.agent))
        self.listeners.append((server, accepting))
        accepting.start()
        protocol.write_json(protocol.agent_file(STATE.name), {
            'port': server.getsockname()[1], 'token': self.agent.token, 'pid': pid, 'session': session})

    def accept(self, server, agent):
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            if self.finish.is_set():
                conn.close()
                return
            thread = threading.Thread(target=self.serve, args=(conn, agent))
            self.conns.append(conn)
            self.threads.append(thread)
            thread.start()

    def serve(self, conn, agent):
        try:
            agent.serve_connection(conn)
        except SystemExit:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def close(self):
        self.finish.set()
        for event in self.stall.values():
            event.set()
        self.client.close()
        for server, accepting in self.listeners:
            with socket.create_connection(server.getsockname()):
                pass  # 唤醒 accept
            accepting.join(5)
            server.close()
        for conn in self.conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            # Windows 上 shutdown 唤不醒正在 recv 的线程；makefile 还引用着连接，close 也不会真正关闭。
            fd = conn.detach()
            if fd != -1:
                socket.close(fd)
        for thread in self.threads:
            thread.join(5)
        alive = [thread for thread in (*(item[1] for item in self.listeners), *self.threads) if thread.is_alive()]
        if alive:
            raise AssertionError(f'未结束的线程：{alive}')


def hold(session, key):
    device, code = session.driver._key_controller(key)
    device.press(code)
    return device, code


CLICK = [('press', 'left'), ('release', 'left')]
ACTIONS = {
    'click': ('click', CLICK, lambda s: s.driver.click_client('activity_hand', (600, 460), nothing)),
    'reward': ('click', CLICK, lambda s: s.driver.send_reward_point('training_tab', (600, 230), nothing)),
    'esc': ('key_down', [('press', 'esc'), ('release', 'esc')], lambda s: s.driver.back()),
    'keys': ('key_down', [('press', 'w'), ('release', 'w')],
             lambda s: s.driver.activity_keys(('w',), .08, nothing)),
    'attack': ('mouse_down', CLICK, lambda s: (lambda d: d[0].release(d[1]))(hold(s, 'left'))),
    'mouse_down': ('mouse_down', CLICK, lambda s: (s.driver.mouse_down(600, 460), s.driver.mouse_up())),
    'scroll': ('scroll', [('wheel', -1)], lambda s: s.driver.scroll(600, 460, -1)),
    'training_scroll': ('scroll', [('wheel', -1)], lambda s: s.driver.training_scroll((1160, 672), nothing)),
    'swipe': ('swipe', CLICK, lambda s: s.driver.swipe(600, 460, 700, 460, 60)),
    'turn': ('move_relative', [('turn', -500)], lambda s: s.driver.view_turn(-500, nothing)),
    'hotel_turn': ('move_relative', [('turn', -100)], lambda s: s.driver.hotel_turn_step(-50, nothing)),
    'f2': ('key_down', [('press', 'f2'), ('release', 'f2')], lambda s: s.driver.send_key('f2', down_time=.06)),
    'qte': ('key_down', [('press', 'f'), ('release', 'f')],
            lambda s: s.driver.activity_keys(('f',), 2.2, nothing, lambda: True)),
}


class RealAgentTests(unittest.TestCase):
    def session(self):
        rt.INTERRUPTIONS.clear()
        session = Session()
        self.addCleanup(session.close)
        return session

    def short_timeout(self, session, seconds=1.5):
        session.client.close()  # 重新连接后新的超时才生效
        mocker = patch.object(ok_client, 'CALL_TIMEOUT', seconds)
        mocker.start()
        self.addCleanup(mocker.stop)

    def test_every_action_works_once(self):
        for name, (_, expected, act) in ACTIONS.items():
            with self.subTest(name=name):
                session = self.session()
                act(session)
                self.assertEqual(desk.log, expected)
                self.assertEqual(desk.down, set())

    def test_lost_reply_is_never_resent_and_stops_the_driver(self):
        for name, (cmd, expected, act) in ACTIONS.items():
            with self.subTest(name=name):
                session = self.session()
                session.lose[cmd] = 1
                with self.assertRaisesRegex(rt.InputUnclear, '未重发'):
                    act(session)
                self.assertEqual(session.seen.count(cmd), 1)
                self.assertEqual([x for x in desk.log if x[0] != 'release'], [x for x in expected if x[0] != 'release'])
                self.assertEqual(desk.down, set())
                self.assertEqual((session.driver._held_keys, session.driver._held_buttons), (set(), set()))
                log = list(desk.log)
                with self.assertRaisesRegex(rt.InputNotSent, '不再发送输入'):
                    session.driver.click_client('activity_hand', (10, 10), nothing)
                self.assertEqual(desk.log, log)

    def test_faults_while_a_key_is_held_release_it_once_and_send_nothing_more(self):
        """真实 agent 自己核对：宿主核验之后才变化的，由它拒绝。"""
        faults = {
            'f10': lambda: desk.down.add(0x79), 'manual': lambda: desk.down.add(69), 'manual f2': lambda: desk.down.add(113),
            'focus': lambda: setattr(desk, 'front', OTHER), 'resized': lambda: setattr(desk, 'size', (1280, 720)),
        }
        turning = lambda s: s.driver.activity_keys(('w',), 3., nothing, lambda: s.driver.hotel_turn_step(300, nothing) and False)
        holding = lambda s: s.driver.activity_keys(('f',), 2.2, nothing, lambda: False)
        for name, fault in faults.items():
            for key, act, cmd, number in (('w', turning, 'move_relative', 3), ('w', turning, 'ok_probe', 6),
                                          ('f', holding, 'ok_probe', 5)):
                with self.subTest(fault=name, key=key, cmd=cmd):
                    session = self.session()
                    real, seen, marks = session.agent.handle, [], []

                    def handle(command, req, cmd=cmd, number=number, real=real, fault=fault, seen=seen, marks=marks):
                        seen.append(command)
                        if command == cmd and seen.count(cmd) == number:
                            marks.append(len(desk.log))
                            fault()
                        return real(command, req)
                    session.agent.handle = handle
                    with self.assertRaises(RuntimeError):
                        act(session)
                    self.assertEqual(desk.log[marks[0]:], [('release', key)])
                    self.assertEqual(desk.log.count(('press', key)), 1)
                    self.assertNotIn(ord(key.upper()), desk.down)

    def test_manual_f2_stops_and_is_not_released_for_the_player(self):
        session = self.session()
        desk.down.add(113)
        with self.assertRaisesRegex(RuntimeError, '手动按键'):
            session.driver.send_key('e')
        self.assertEqual((desk.down, desk.log), ({113}, []))

    def test_lost_move_reply_sends_no_click(self):
        session = self.session()
        session.lose['move'] = 1
        with self.assertRaises(rt.InputUnclear):
            ACTIONS['click'][2](session)
        self.assertEqual((session.seen.count('move'), desk.log), (1, []))

    def test_estate_lost_reply_clicks_once_and_keeps_the_record(self):
        session = self.session()
        driver = session.adapter.estate_input()
        session.lose['click'] = 1
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'pending.txt'
            with patch.object(rt, 'LOCK', lock), patch.object(rt, 'button', return_value=(110, 400)):
                with self.assertRaises(rt.InputUnclear):
                    driver.send(rt.BONUS, ())
                self.assertEqual((desk.log.count(('press', 'left')), lock.exists(), driver.pending),
                                 (1, True, rt.BONUS))
                with self.assertRaises(RuntimeError):
                    driver.send(rt.BONUS, ())
                with self.assertRaisesRegex(RuntimeError, '未核实'):
                    session.adapter.estate_input()
                self.assertEqual(desk.log.count(('press', 'left')), 1)

    def test_estate_click_works_once(self):
        session = self.session()
        driver = session.adapter.estate_input()
        with tempfile.TemporaryDirectory() as folder:
            lock = Path(folder) / 'pending.txt'
            with patch.object(rt, 'LOCK', lock), patch.object(rt, 'button', return_value=(110, 400)):
                self.assertTrue(driver.send(rt.BONUS, ()))
                self.assertEqual((desk.log, desk.cursor, lock.exists()), (CLICK, (110, 400), True))
                driver.confirmed(rt.BONUS)
                self.assertFalse(lock.exists())

    def test_unclear_title_click_is_not_repeated_by_the_next_task(self):
        for cmd, expected in (('click', 1), ('move', 0)):
            with self.subTest(cmd=cmd):
                session = self.session()
                session.lose[cmd] = 1
                self.assertRaises(rt.InputUnclear, enter, session.adapter, CONFIRM)
                self.assertEqual(desk.log.count(('press', 'left')), expected)
                # 点击不明只等待；只移动过则可以再点
                self.assertTrue(enter(session.adapter, CONFIRM, CONFIRM, CONFIRM, HOME)[0])
                self.assertEqual(desk.log.count(('press', 'left')), 1)

    def test_start_commands_are_executed_once_when_the_reply_is_lost(self):
        """AgentClient.call 会重发；启动命令不能重发。"""
        done = []
        with patch.object(agent_server.os, 'startfile', lambda path, **kwargs: done.append(path), create=True), \
                patch.object(agent_module, '_launcher_control',
                             lambda invoke=False: done.append(invoke) or {'invoked': invoke}):
            for cmd, kwargs in (('launch', {'path': 'Launcher.exe'}), ('launcher_start', {})):
                with self.subTest(cmd=cmd):
                    session = self.session()
                    session.lose[cmd] = 1
                    request = child_start.StartRequest(child_start.GameStart(), session.client)
                    done.clear()
                    self.assertIsNone(request.send(cmd, **kwargs))
                    self.assertRaises(rt.InputNotSent, request.send, cmd, **kwargs)
                    self.assertEqual((len(done), session.seen.count(cmd)), (1, 1))

    def test_stalled_click_lands_once_after_the_caller_stopped(self):
        session = self.session()
        self.short_timeout(session)
        session.stall['click'] = threading.Event()
        with self.assertRaises(rt.InputUnclear):
            ACTIONS['click'][2](session)
        self.assertNotIn(('press', 'left'), desk.log)
        session.stall['click'].set()
        for thread in session.threads[:-1]:  # 最后一条连接用于松开，仍在使用
            thread.join(5)
        self.assertEqual(desk.log.count(('press', 'left')), 1)
        self.assertEqual(session.seen.count('click'), 1)
        self.assertEqual(desk.down, set())

    def test_refused_press_leaves_the_users_input_alone(self):
        for name, vk in (('click', 1), ('swipe', 1), ('mouse_down', 1), ('attack', 1), ('keys', 87), ('f2', 113), ('qte', 70)):
            with self.subTest(name=name):
                session = self.session()
                cmd, _, act = ACTIONS[name]
                real = session.agent.handle

                def handle(command, req, cmd=cmd, real=real, vk=vk):
                    if command == cmd:
                        desk.down.add(vk)  # 核验之后、按下之前，用户自己按下同一个键
                    return real(command, req)
                session.agent.handle = handle
                with self.assertRaisesRegex(rt.InputNotSent, 'manual key/button pressed'):
                    act(session)
                self.assertEqual((desk.down, desk.log), ({vk}, []))
                self.assertEqual((session.driver._held_keys, session.driver._held_buttons), (set(), set()))

    def test_hung_agent_gets_one_release_per_exit(self):
        session = self.session()
        hold(session, 'w')
        hold(session, 'left')
        self.short_timeout(session)
        session.mute = {'ok_probe', 'key_up', 'mouse_up'}
        with self.assertRaises(RuntimeError):
            session.driver.check()
        # AgentClient.call 自身对松开命令最多发两次。
        self.assertEqual((session.seen.count('key_up'), session.seen.count('mouse_up')), (2, 2))
        for release in (lambda: session.driver.send_key_up('w'), session.driver.mouse_up):
            with self.assertRaisesRegex(RuntimeError, '未应答'):
                release()
        self.assertEqual((session.seen.count('key_up'), session.seen.count('mouse_up')), (2, 2))
        session.driver.on_destroy()
        self.assertEqual((session.seen.count('key_up'), session.seen.count('mouse_up')), (4, 4))

    def test_agent_that_recovers_gets_the_release(self):
        session = self.session()
        hold(session, 'w')
        self.short_timeout(session)
        session.stall['key_up'] = threading.Event()
        with self.assertRaises(RuntimeError):
            session.driver.send_key_up('w')
        self.assertEqual(session.driver._held_keys, {'w'})
        session.stall['key_up'].set()
        session.adapter.hwnd_window.visible_monitors.remove(session.driver)
        session.adapter.foreground_input()
        self.assertEqual((desk.down, session.driver._held_keys), (set(), set()))

    def leave_held(self):
        """上一任务按住 W 后松开失败（agent 未应答），任务已退出。"""
        session = self.session()
        hold(session, 'w')
        real = session.agent.handle
        session.agent.handle = lambda cmd, req: (
            ({'error': 'key_up failed'}, None) if cmd == 'key_up' else real(cmd, req))
        self.assertFalse(session.driver.release_all(suppress=True))
        session.agent.handle = real
        session.adapter.hwnd_window.visible_monitors.remove(session.driver)
        session.seen.clear()
        return session

    def test_same_agent_gets_the_saved_release(self):
        session = self.leave_held()
        session.adapter.foreground_input()
        self.assertEqual((desk.down, session.driver._held_keys), (set(), set()))

    def test_replacement_agent_leaves_the_users_key_alone(self):
        pid = os.getpid()
        for name, new_pid, new_session in (('agent', pid + 1, 2), ('session', pid + 1, 3), ('same pid', pid, 3)):
            with self.subTest(name=name):
                session = self.leave_held()
                log = list(desk.log)
                session.start_agent(new_pid, new_session)  # desk.down 中的 W 现在由用户按着
                with self.assertRaisesRegex(RuntimeError, '手动按键'):
                    session.adapter.foreground_input()
                self.assertEqual((desk.down, desk.log), ({87}, log))
                self.assertNotIn('key_up', session.seen)
                desk.down.clear()
                second = session.adapter.foreground_input()
                self.assertEqual(session.adapter._drivers, [second])

    def test_agent_replaced_between_the_check_and_the_release(self):
        session = self.session()
        hold(session, 'w')
        self.assertTrue(session.driver.check())
        session.start_agent(os.getpid() + 1, 2)
        with self.assertRaises(rt.AgentChanged):
            session.driver.send_key_up('w')
        self.assertEqual(desk.down, {87})
        self.assertNotIn('key_up', session.seen)

    def test_release_works_again_once_the_agent_answers(self):
        session = self.session()
        hold(session, 'w')
        self.short_timeout(session)
        session.stall['key_up'] = threading.Event()
        with self.assertRaises(RuntimeError):
            session.driver.send_key_up('w')
        session.stall['key_up'].set()
        session.driver.manual_keys_pressed()  # agent 恢复应答
        desk.down.add(87)
        session.driver.send_key_up('w')
        self.assertEqual((desk.down, session.driver._held_keys), (set(), set()))

    def test_agent_finds_only_the_exact_title(self):
        """宿主配置的标题是正则，框架不会传给 agent；只比对程序和窗口类会选中同进程的其他窗口。"""
        session = self.session()
        self.assertIsNone(session.agent.window.title)
        for title, found in (('SilverPalace', 1), ('SilverPalace  ', 1), ('SilverPalace Helper', 0), ('', 0)):
            with self.subTest(title=title):
                desk.title = title
                session.agent.window.configure({'exe': [rt.GAME_EXE], 'hwnd_class': rt.GAME_CLASS, 'title': None})
                self.assertEqual(session.client.call('ok_probe')['match_count'], found)
                self.assertEqual(session.agent.window.exists, bool(found))

    def test_fake_agent_answers_like_the_real_one(self):
        def both(change):
            session, fake = self.session(), FakeAgentClient()
            change(fake)
            return session, fake

        def compare(session, fake, cmd, **kwargs):
            real = session.agent.handle(cmd, dict(kwargs))[0]
            mine = fake.call(cmd, **kwargs)
            for reply in (real, mine):
                reply.pop('agent_pid', None)
            if 'error' in real:
                self.assertEqual(real['error'].split('(')[0], mine.get('error', '').split('(')[0])
            else:
                self.assertEqual(real, mine)

        def front(fake):
            desk.front, fake.state['foreground'] = OTHER, False

        def covered(fake):
            desk.covered = True
            fake.state.update(cursor_on_game=False, point_clear=False)

        def manual(fake):
            desk.down.add(69)
            fake.state['down'].append(69)

        def f10(fake):
            desk.down.add(0x79)
            fake.state['down'].append(0x79)

        def outside(fake):
            desk.cursor = (-5, 10)
            fake.state.update(cursor_client=[-5, 10])
        for change in (lambda fake: None, front, covered, manual, f10, outside):
            with self.subTest(change=getattr(change, '__name__', '')):
                session, fake = both(change)
                compare(session, fake, 'ok_probe')
                compare(session, fake, 'ok_probe', x=500, y=400)
                compare(session, fake, 'ok_probe', x=7, y=8)
            for cmd, kwargs in (('move', {'x': 600, 'y': 460}), ('mouse_down', {'key': 'left', 'x': -1, 'y': -1}),
                                ('click', {'x': 500, 'y': 400, 'key': 'left', 'down_time': .01}),
                                ('key_down', {'key': 'shift'}), ('key_down', {'key': 'f2'}),
                                ('scroll', {'x': 500, 'y': 400, 'amount': -1})):
                with self.subTest(change=getattr(change, '__name__', ''), cmd=cmd):
                    session, fake = both(change)
                    compare(session, fake, cmd, **kwargs)
                    compare(session, fake, 'ok_probe')


if __name__ == '__main__':
    unittest.main()
