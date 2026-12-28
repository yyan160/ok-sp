"""游戏关闭后强制关闭对应官方启动器的单元测试（含双实例、不同会话、归属核验与重启取消）。"""
from pathlib import Path
from types import SimpleNamespace
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import game_start, windows

CN_ROOT = r'D:\Games\SilverPalaceLauncherCN'
CN_GAME = CN_ROOT + r'\Silver Palace\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe'
CN_MAIN = CN_ROOT + r'\1.2.8.2416\SilverPalaceLauncherCN.exe'
CN_WRAPPER = CN_ROOT + r'\Launcher.exe'
CN_MONITOR = CN_ROOT + r'\1.2.8.2416\SilverPalaceMonitorCN.exe'
CN_WEB = CN_ROOT + r'\1.2.8.2416\EpicWebHelper.exe'

CN2_ROOT = r'E:\Games\SilverPalaceLauncherCN'
CN2_GAME = CN2_ROOT + r'\Silver Palace\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe'
CN2_MAIN = CN2_ROOT + r'\1.2.8.2416\SilverPalaceLauncherCN.exe'
CN2_MONITOR = CN2_ROOT + r'\1.2.8.2416\SilverPalaceMonitorCN.exe'
CN2_WEB = CN2_ROOT + r'\1.2.8.2416\EpicWebHelper.exe'

GLOBAL_ROOT = r'D:\Games\SilverPalaceLauncherGlobal'
GLOBAL_GAME = GLOBAL_ROOT + r'\Silver Palace\SilverPalace\Binaries\Win64\SilverPalaceClient-Win64-Shipping.exe'
GLOBAL_MAIN = GLOBAL_ROOT + r'\1.2.8.2416\silverpalacelauncherglobal.exe'


class FakeProc:
    def __init__(self, pid, name, exe='', *, session=1, create_time=1000.0,
                 fail_exe=False, fail_ctime=False, fail_kill=False, parents=()):
        self.pid = pid
        self.session = session
        self.info = {'pid': pid, 'name': name}
        if exe and not fail_exe:
            self.info['exe'] = exe
        if create_time is not None and not fail_ctime:
            self.info['create_time'] = create_time
        self._exe = exe
        self._ctime = create_time
        self._fail_exe = fail_exe
        self._fail_ctime = fail_ctime
        self._fail_kill = fail_kill
        self._parents = list(parents)
        self.killed = False

    def exe(self):
        if self._fail_exe:
            raise OSError('access denied')
        return self._exe

    def create_time(self):
        if self._fail_ctime:
            raise OSError('access denied')
        return self._ctime

    def parents(self):
        return [SimpleNamespace(pid=p) for p in self._parents]

    def kill(self):
        if self._fail_kill:
            raise OSError('cannot kill')
        self.killed = True


def _session_map(procs):
    mapping = {p.pid: p.session for p in procs}
    return lambda pid: mapping.get(pid)


def _bound(pid=100, ctime=900.0, session=1, game_path=CN_GAME, root=CN_ROOT):
    return {
        'pid': pid,
        'create_time': ctime,
        'session_id': session,
        'game_path': game_path,
        'launcher_root': root,
    }


class CloseLauncherTest(unittest.TestCase):
    def test_default_disabled(self):
        self.assertFalse(game_start.close_launcher_enabled(None))
        fake_og = SimpleNamespace(global_config=SimpleNamespace(get_config=lambda _name: {}))
        self.assertFalse(game_start.close_launcher_enabled(fake_og))
        fake_on = SimpleNamespace(
            global_config=SimpleNamespace(get_config=lambda _name: {game_start.CLOSE_LAUNCHER_SWITCH: True})
        )
        self.assertTrue(game_start.close_launcher_enabled(fake_on))

    def test_match_requires_bound_root_and_path(self):
        # 未绑定安装根目录或读不到路径时，专名也不命中
        self.assertEqual(game_start._is_official_launcher_process('SilverPalaceLauncherCN.exe', CN_MAIN, launcher_root=''), 0)
        self.assertEqual(game_start._is_official_launcher_process('SilverPalaceLauncherCN.exe', '', launcher_root=CN_ROOT), 0)
        self.assertEqual(game_start._is_official_launcher_process('SilverPalaceMonitorCN.exe', '', launcher_root=CN_ROOT), 0)
        self.assertEqual(game_start._is_official_launcher_process('silverpalacelauncherglobal.exe', GLOBAL_MAIN, launcher_root=CN_ROOT), 0)
        # 目录前缀混淆和 .. 穿越均拒绝
        self.assertEqual(
            game_start._is_official_launcher_process(
                'SilverPalaceLauncherCN.exe',
                r'D:\Games\SilverPalaceLauncherCN_2\1.2.8.2416\SilverPalaceLauncherCN.exe',
                launcher_root=CN_ROOT,
            ),
            0,
        )
        self.assertEqual(
            game_start._is_official_launcher_process(
                'Launcher.exe',
                r'D:\Games\SilverPalaceLauncherCN\..\Other\Launcher.exe',
                launcher_root=CN_ROOT,
            ),
            0,
        )
        # 未绑定根目录时不按 TapTap/通用后缀匹配
        self.assertEqual(
            game_start._is_official_launcher_process('Launcher.exe', r'D:\Games\Other\PC Games\754910\TapTap\Launcher.exe', launcher_root=CN_ROOT),
            0,
        )
        self.assertEqual(
            game_start._is_official_launcher_process('EpicWebHelper.exe', r'C:\Program Files (x86)\Epic Games\EpicWebHelper.exe', launcher_root=CN_ROOT),
            0,
        )
        # 绑定根目录内的主/辅助进程正常分类
        self.assertEqual(game_start._is_official_launcher_process('SilverPalaceLauncherCN.exe', CN_MAIN, launcher_root=CN_ROOT), 1)
        self.assertEqual(game_start._is_official_launcher_process('Launcher.exe', CN_WRAPPER, launcher_root=CN_ROOT), 1)
        self.assertEqual(game_start._is_official_launcher_process('SilverPalaceMonitorCN.exe', CN_MONITOR, launcher_root=CN_ROOT), 2)
        self.assertEqual(game_start._is_official_launcher_process('EpicWebHelper.exe', CN_WEB, launcher_root=CN_ROOT), 2)
        self.assertEqual(game_start._is_official_launcher_process(game_start.GAME_EXE, CN_GAME, launcher_root=CN_ROOT), 0)

    def test_dual_install_same_session_only_kills_bound_install(self):
        procs = [
            FakeProc(10, 'EpicWebHelper.exe', CN_WEB, session=1),
            FakeProc(11, 'SilverPalaceMonitorCN.exe', CN_MONITOR, session=1),
            FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1),
            FakeProc(13, 'Launcher.exe', CN_WRAPPER, session=1),
            # 另一安装（CN2）与国际服的启动器、辅助进程和正在运行的游戏均须保留
            FakeProc(20, 'SilverPalaceLauncherCN.exe', CN2_MAIN, session=1),
            FakeProc(21, 'SilverPalaceMonitorCN.exe', CN2_MONITOR, session=1),
            FakeProc(22, 'EpicWebHelper.exe', CN2_WEB, session=1),
            FakeProc(23, game_start.GAME_EXE, CN2_GAME, session=1, create_time=800.0),
            FakeProc(30, 'silverpalacelauncherglobal.exe', GLOBAL_MAIN, session=1),
            FakeProc(31, game_start.GAME_EXE, GLOBAL_GAME, session=1, create_time=850.0),
            # 当前绑定游戏（PID/创建时间匹配，正在收尾）不阻止关闭自身启动器
            FakeProc(100, game_start.GAME_EXE, CN_GAME, session=1, create_time=900.0),
            # 自身进程与读不到路径的同名进程须跳过
            FakeProc(900, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1),
            FakeProc(901, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1, fail_exe=True),
        ]
        killed = game_start.kill_official_launchers(
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            process_iter=lambda: procs,
            session_of=_session_map(procs),
            self_pid=900,
        )
        self.assertEqual([item[0] for item in killed], [12, 13, 10, 11])
        for pid in (20, 21, 22, 23, 30, 31, 100, 900, 901):
            proc = next(p for p in procs if p.pid == pid)
            self.assertFalse(proc.killed, f'pid={pid} 不应被关闭')

    def test_different_session_same_install_only_kills_bound_session(self):
        procs = [
            # 宿主会话（Session 1）的启动器与辅助进程
            FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1),
            FakeProc(13, 'SilverPalaceMonitorCN.exe', CN_MONITOR, session=1),
            # 子会话（Session 2）同安装路径的游戏与启动器均须保留
            FakeProc(200, game_start.GAME_EXE, CN_GAME, session=2, create_time=950.0),
            FakeProc(201, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=2),
            FakeProc(202, 'SilverPalaceMonitorCN.exe', CN_MONITOR, session=2),
            FakeProc(203, 'EpicWebHelper.exe', CN_WEB, session=2),
            # 查不到会话归属的启动器须跳过
            FakeProc(300, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=None),
        ]
        killed = game_start.kill_official_launchers(
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            process_iter=lambda: procs,
            session_of=_session_map(procs),
            self_pid=999,
        )
        self.assertEqual([item[0] for item in killed], [12, 13])
        for pid in (200, 201, 202, 203, 300):
            proc = next(p for p in procs if p.pid == pid)
            self.assertFalse(proc.killed, f'pid={pid} 不应被关闭')

    def test_skips_when_ownership_unverified_or_new_game_running(self):
        cn_launcher = FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1)
        # 缺少 launcher_root（无法核对安装路径）
        self.assertEqual(
            game_start.kill_official_launchers(
                game_path='',
                launcher_root='',
                target_session=1,
                process_iter=lambda: [cn_launcher],
                session_of=_session_map([cn_launcher]),
                self_pid=999,
            ),
            [],
        )
        # 缺少会话归属
        self.assertEqual(
            game_start.kill_official_launchers(
                game_path=CN_GAME,
                launcher_root=CN_ROOT,
                target_session=None,
                process_iter=lambda: [cn_launcher],
                session_of=lambda _pid: None,
                self_pid=999,
            ),
            [],
        )
        # 同会话同安装已启动新局（PID 不同）
        new_game = FakeProc(101, game_start.GAME_EXE, CN_GAME, session=1, create_time=999.0)
        self.assertEqual(
            game_start.kill_official_launchers(
                bound_game=_bound(pid=100, ctime=900.0, session=1),
                process_iter=lambda: [cn_launcher, new_game],
                session_of=_session_map([cn_launcher, new_game]),
                self_pid=999,
            ),
            [],
        )
        # 同会话有读不到路径的游戏进程：保守跳过
        unknown_game = FakeProc(102, game_start.GAME_EXE, CN_GAME, session=1, fail_exe=True)
        self.assertEqual(
            game_start.kill_official_launchers(
                bound_game=_bound(pid=100, ctime=900.0, session=1),
                process_iter=lambda: [cn_launcher, unknown_game],
                session_of=_session_map([cn_launcher, unknown_game]),
                self_pid=999,
            ),
            [],
        )
        # 自身进程树中的子进程跳过
        child_launcher = FakeProc(13, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1, parents=(999,))
        self.assertEqual(
            game_start.kill_official_launchers(
                bound_game=_bound(pid=100, ctime=900.0, session=1),
                process_iter=lambda: [child_launcher],
                session_of=_session_map([child_launcher]),
                self_pid=999,
            ),
            [],
        )
        self.assertFalse(cn_launcher.killed)
        self.assertFalse(child_launcher.killed)

    def test_reverify_before_kill_skips_reused_pid(self):
        proc = FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1, create_time=1000.0)
        # 模拟快照后 PID 被新进程复用（创建时间变化）
        calls = {'n': 0}

        def shifting_ctime():
            calls['n'] += 1
            return 1000.0 if calls['n'] == 1 else 2000.0

        proc.info.pop('create_time', None)
        proc.create_time = shifting_ctime
        killed = game_start.kill_official_launchers(
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            process_iter=lambda: [proc],
            session_of=_session_map([proc]),
            self_pid=999,
        )
        self.assertEqual(killed, [])
        self.assertFalse(proc.killed)

    def test_kill_continues_after_single_failure(self):
        procs = [
            FakeProc(1, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1, fail_kill=True),
            FakeProc(2, 'SilverPalaceMonitorCN.exe', CN_MONITOR, session=1),
        ]
        killed = game_start.kill_official_launchers(
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            process_iter=lambda: procs,
            session_of=_session_map(procs),
            self_pid=999,
        )
        self.assertEqual(killed, [(2, 'SilverPalaceMonitorCN.exe')])

    def test_wait_and_kill_waits_for_dying_game_and_cancels_on_new_game(self):
        now = [0.0]
        dying = FakeProc(100, game_start.GAME_EXE, CN_GAME, session=1, create_time=900.0)
        launcher = FakeProc(12, 'SilverPalaceLauncherCN.exe', CN_MAIN, session=1)
        snapshots = iter([[dying, launcher], [launcher]])
        killed = []
        result = game_start.wait_and_kill_launchers(
            timeout=5.0,
            poll_interval=0.5,
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            clock=lambda: now[0],
            process_iter=lambda: next(snapshots),
            session_of=lambda pid: 1 if pid in (100, 12) else None,
            killer=lambda: killed.append(True),
        )
        self.assertTrue(result)
        self.assertEqual(killed, [True])

        # 等待期间若出现同会话同安装的新局，必须立即取消
        new_game = FakeProc(101, game_start.GAME_EXE, CN_GAME, session=1, create_time=950.0)
        killed2 = []
        result2 = game_start.wait_and_kill_launchers(
            timeout=5.0,
            poll_interval=0.5,
            bound_game=_bound(pid=100, ctime=900.0, session=1),
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            clock=lambda: now[0],
            process_iter=lambda: [dying, new_game, launcher],
            session_of=lambda pid: 1,
            killer=lambda: killed2.append(True),
        )
        self.assertFalse(result2)
        self.assertEqual(killed2, [])

    def test_wait_and_kill_skips_when_cancelled_or_timeout_or_disabled(self):
        now = [0.0]
        killed = []
        self.assertFalse(game_start.wait_and_kill_launchers(
            timeout=1.0,
            poll_interval=0.5,
            sleep=lambda s: now.__setitem__(0, now[0] + s),
            clock=lambda: now[0],
            game_present=lambda: True,
            killer=lambda: killed.append(True),
        ))
        self.assertFalse(game_start.wait_and_kill_launchers(
            timeout=1.0,
            should_run=lambda: False,
            game_present=lambda: False,
            killer=lambda: killed.append(True),
        ))
        self.assertFalse(game_start.wait_and_kill_launchers(
            timeout=1.0,
            cancelled=lambda: True,
            game_present=lambda: False,
            killer=lambda: killed.append(True),
        ))
        self.assertEqual(killed, [])

    def test_main_defines_advanced_switch(self):
        text = (ROOT / 'main.py').read_text(encoding='utf-8')
        self.assertIn(f"'{game_start.CLOSE_LAUNCHER_SWITCH}': False", text)
        self.assertIn(f"'{game_start.CLOSE_LAUNCHER_SWITCH}':", text)

    def test_install_launcher_closer_hooks_events_and_cancels_on_restart(self):
        from ok.core.events import EventSignal

        window_sig = EventSignal('window')
        start_success = EventSignal('start_success')
        starting_emulator = EventSignal('starting_emulator')
        notification = EventSignal('notification')
        quit_sig = EventSignal('quit')
        fake_comm = SimpleNamespace(
            window=window_sig,
            start_success=start_success,
            starting_emulator=starting_emulator,
            notification=notification,
            quit=quit_sig,
        )
        advanced = {game_start.CLOSE_LAUNCHER_SWITCH: True}
        fake_og = SimpleNamespace(
            global_config=SimpleNamespace(get_config=lambda _name: advanced),
            device_manager=SimpleNamespace(config={'pc_full_path': CN_GAME}),
        )
        app = SimpleNamespace()
        current_bound = [_bound(pid=100, ctime=900.0, session=1)]
        kill_calls = []
        waiting_started = threading.Event()
        worker_done = threading.Event()

        def fake_wait(**kwargs):
            waiting_started.set()
            # 模拟等待旧游戏退出期间被外部取消
            kwargs['sleep'](1.0)
            worker_done.set()
            return False if kwargs['cancelled']() else True

        def fake_kill(**kwargs):
            kill_calls.append((kwargs['bound_game']['pid'], kwargs['target_session'], kwargs['launcher_root']))
            return [(12, 'SilverPalaceLauncherCN.exe')]

        with patch('ok.og', fake_og), \
                patch('ok.core.events.communicate', fake_comm), \
                patch.object(windows, '_capture_bound_game_info', side_effect=lambda: current_bound[0]), \
                patch.object(game_start, 'wait_and_kill_launchers', side_effect=fake_wait), \
                patch.object(game_start, 'kill_official_launchers', side_effect=fake_kill):
            windows.install_launcher_closer(app)
            windows.install_launcher_closer(app)  # idempotent
            self.assertEqual(len(notification._subscribers), 1)
            self.assertEqual(len(quit_sig._subscribers), 1)

            # 更新重启等无关 quit 不关启动器
            quit_sig.emit()
            self.assertEqual(kill_calls, [])

            # Game Exited 后再启动新游戏：须立刻取消旧关闭动作
            notification.emit('Game Exited', None, True, True, None, None, None)
            self.assertTrue(waiting_started.wait(timeout=2.0))
            starting_emulator.emit(False, None, 120)
            self.assertTrue(worker_done.wait(timeout=2.0))
            self.assertEqual(kill_calls, [])

            # Auto exit 后若在 on_quit 前检测到新游戏窗口（新 PID），须取消旧关闭动作
            notification.emit('Auto exit because game exited', None, False, True, None, None, None)
            current_bound[0] = _bound(pid=101, ctime=950.0, session=1)
            window_sig.emit()
            quit_sig.emit()
            self.assertEqual(kill_calls, [])

            # 正常 Auto exit + quit 立即强杀，且带上已绑定的会话与安装根目录
            notification.emit('Auto exit because game exited', None, False, True, None, None, None)
            quit_sig.emit()
            self.assertEqual(len(kill_calls), 1)
            self.assertEqual(kill_calls[0][0], 101)
            self.assertEqual(kill_calls[0][1], 1)

            # 开关关闭时不关启动器
            advanced[game_start.CLOSE_LAUNCHER_SWITCH] = False
            notification.emit('Auto exit because game exited', None, False, True, None, None, None)
            quit_sig.emit()
            self.assertEqual(len(kill_calls), 1)

            # 子会话模式下宿主不关启动器
            advanced[game_start.CLOSE_LAUNCHER_SWITCH] = True
            with patch('src.config.child_selected', return_value=True):
                notification.emit('Auto exit because game exited', None, False, True, None, None, None)
                quit_sig.emit()
            self.assertEqual(len(kill_calls), 1)


if __name__ == '__main__':
    unittest.main()
