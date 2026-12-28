"""Isolated tests for the exact child-session startup guard.

Processes are in-memory fakes; only RealProcessTests touches a real one, a child it
started itself. The wrapper binding tests use temporary in-memory modules for
ok.child_session and restored globals.
"""
from __future__ import annotations
import importlib.util
import subprocess
import sys
import threading
import time
import types
import unittest
from contextlib import contextmanager, nullcontext
from unittest.mock import patch

from src import child_session_guard as guard
from src import child_session_agent as wrapper

# Synthetic manifest for the in-memory Agent; never read this machine's config.
CFG = [
    "TranslucentTB.exe", "clash-verge.exe", "PowerToys.exe",
    "PowerToys.QuickAccess.exe", "Microsoft.CmdPal.UI.exe", "msedge.exe",
    "msedgewebview2.exe", "OneDrive.exe", "Weixin.exe", "WeChatAppEx.exe",
    "QQ.exe", "Discord.exe",
]


# The guard exempts its own PID. In a container the real one is small and could equal
# a fake target's PID, so the guard sees this fixed PID instead.
SELF_PID = 4_000_000


def isolate(case, host):
    """Fixed own PID, and an in-memory stand-in for the Windows process handle."""
    for patcher in (patch.object(guard, "os", types.SimpleNamespace(getpid=lambda: SELF_PID)),
                    patch.object(guard, "_pinned", host.pin)):
        patcher.start()
        case.addCleanup(patcher.stop)


def use_this_guard(case):
    """Make the wrapper load the guard patched here, even if another file re-imported src.*."""
    name = "src.child_session_guard"
    saved = sys.modules.get(name)
    def restore():
        if saved is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = saved
    case.addCleanup(restore)
    sys.modules[name] = guard
    patcher = patch.object(importlib.import_module("src"), "child_session_guard", guard, create=True)
    patcher.start()
    case.addCleanup(patcher.stop)


class FakeHost:
    """In-memory processes shared by snapshot and fresh identity re-open."""
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = {}
        self.opened = []
        self.killed = []
        self.enum_threads = []
        self.next_id = 500
        self.after_iter = None
        self.on_open = None
        self.pins = []
        self.pin_errors = {}
        self.kill_errors = {}
        self.name_errors = {}

    @contextmanager
    def pin(self, pid):
        if pid in self.pin_errors:
            raise self.pin_errors[pid]
        self.pins.append(pid)
        try:
            yield
        finally:
            self.pins.remove(pid)

    def add(self, pid, name, created, session=16, parent=None):
        with self.lock:
            self.rows[int(pid)] = {"pid": int(pid), "name": name, "created": float(created),
                                   "session": session, "alive": True, "parent": parent}
        return pid

    def process_iter(self):
        def listed(row):
            name, created = row["name"], row["created"]  # as they were when listed
            def read_name():
                if row["pid"] in self.name_errors:
                    raise self.name_errors[row["pid"]]
                return name
            return types.SimpleNamespace(pid=row["pid"], name=read_name, create_time=lambda: created)
        with self.lock:
            snap = [listed(r) for r in self.rows.values() if r["alive"]]
            self.enum_threads.append(threading.current_thread().name)
            hook = self.after_iter
        if hook is not None:
            hook(self)
        return iter(snap)

    def session(self, pid):
        with self.lock:
            r = self.rows.get(int(pid))
            return r["session"] if r is not None and r["alive"] else None

    def Process(self, pid):
        host = self
        class P:
            def __init__(self, pid):
                self.pid = int(pid)
                if self.pid == SELF_PID:
                    return  # read only for its ancestors
                with host.lock:
                    host.opened.append(self.pid)
                    hook = host.on_open
                if hook is not None:
                    hook(self.pid)
            def _row(self):
                with host.lock:
                    r = host.rows.get(self.pid)
                    if r is None or not r["alive"]:
                        raise RuntimeError("NoSuchProcess")
                    return r
            def name(self):
                return self._row()["name"]
            def create_time(self):
                return self._row()["created"]
            def parents(self):
                found, row = [], self._row()
                while row["parent"] in host.rows:
                    row = host.rows[row["parent"]]
                    found.append(types.SimpleNamespace(pid=row["pid"]))
                return found
            def kill(self):
                if self.pid not in host.pins:
                    raise AssertionError("killed without a pinned PID")
                if self.pid in host.kill_errors:
                    raise host.kill_errors[self.pid]
                with host.lock:
                    host.rows[self.pid]["alive"] = False
                    host.killed.append(self.pid)
            def children(self, recursive=False):
                raise AssertionError("descendants must never be enumerated")
            def wait(self, timeout=None):
                return 0
        return P(pid)

    def api(self):
        return types.SimpleNamespace(process_iter=self.process_iter, Process=self.Process)


class Base(unittest.TestCase):
    def setUp(self):
        self.host = FakeHost()
        isolate(self, self.host)
        self.self_pid = SELF_PID
        self.host.add(self.self_pid, "python.exe", 1.0, 16)
        self.logs = []
        self.agent = types.SimpleNamespace(session=16, close_apps=list(CFG),
                                           exit_event=threading.Event(), log=self.logs.append)

    def close(self, names=None, *, child=None, current=None, console=None, host=None, cancel=None, pid=None):
        host = host or self.host
        names = self.agent.close_apps if names is None else names
        return guard._close_exact_snapshot(
            self.agent, names, process_iter=host.process_iter, process_cls=host.Process,
            session_of=host.session, in_child_session=child or (lambda: True),
            current_session=current or (lambda: 16), console_session=console or (lambda: 1),
            current_pid=self.self_pid if pid is None else pid, cancel=cancel)


class ExactSnapshotTests(Base):
    def test_synthetic_manifest_lists_only_exact_names_and_covers_two_requested_apps(self):
        for i, name in enumerate(CFG):
            self.host.add(100 + i, name, 1000.0 + i, 16)
        self.host.add(900, "TranslucentTB.exe.helper.exe", 2000.0, 16)
        self.host.add(901, "clash-verge-helper.exe", 2001.0, 16)
        closed, ok = self.close()
        self.assertTrue(ok)
        expected = sorted(n.lower() for n in CFG if not guard.is_protected_name(n))
        self.assertEqual(sorted(n.lower() for _, n in closed), expected)
        names = [n.lower() for _, n in closed]
        self.assertIn("translucenttb.exe", names)
        self.assertIn("clash-verge.exe", names)
        self.assertNotIn(900, self.host.killed)
        self.assertNotIn(901, self.host.killed)
        self.assertEqual(len(set(self.host.killed)), len(self.host.killed))

    def test_protected_and_self_are_exempt_and_unlisted_family_not_expanded(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.host.add(11, "msedge.exe", 11.0, 16)
        self.host.add(12, "PowerToys.exe", 12.0, 16)
        self.host.add(13, "Microsoft.CmdPal.UI.exe", 13.0, 16)
        self.host.add(14, "explorer.exe", 14.0, 16)
        self.host.add(15, "msedge.exe.helper.exe", 15.0, 16)
        self.host.rows[self.self_pid]["name"] = "TranslucentTB.exe"
        # all listed exact names in session 16 are eligible; unlisted helpers/family are not.
        closed, ok = self.close(names=["TranslucentTB.exe", "msedge.exe", "explorer.exe", "PowerToys.exe"])
        self.assertTrue(ok)
        self.assertEqual([pid for pid, _ in closed], [10, 11, 12])
        self.assertEqual(self.host.killed, [10, 11, 12])
        self.assertNotIn(15, self.host.killed)
        self.assertNotIn(self.self_pid, self.host.opened)
        # Without explicit PowerToys name or unlisted family helpers, only exact listed names apply.
        closed2, _ = self.close(names=["PowerToys.exe"])
        self.assertEqual(closed2, [])
        for unlisted in ("Microsoft.CmdPal.UI.exe", "msedge.exe.helper.exe"):
            self.host.after_iter = None
            self.host.add(20 if unlisted.startswith("Microsoft") else 21, unlisted, 20.0, 16)
        closed3, _ = self.close(names=["TranslucentTB.exe"])
        self.assertEqual(closed3, [])
        self.assertNotIn(13, self.host.killed); self.assertNotIn(14, self.host.killed)

    def test_host_console_and_other_session_same_names_untouched(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 1)
        self.host.add(11, "clash-verge.exe", 11.0, 17)
        self.host.add(12, "TranslucentTB.exe", 12.0, 16)
        self.host.add(13, "clash-verge.exe", 13.0, 16)
        closed, ok = self.close(names=["TranslucentTB.exe", "clash-verge.exe"])
        self.assertTrue(ok)
        self.assertEqual(closed, [(12, "TranslucentTB.exe"), (13, "clash-verge.exe")])
        self.assertEqual(self.host.killed, [12, 13])

    def test_trust_unavailable_or_false_or_mismatch_zero_enumeration_zero_open_zero_kill(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        def bad_child(): return False
        for children in (False, None, "yes"):
            with self.subTest(child=children):
                self.host.killed.clear(); self.host.opened.clear(); self.host.enum_threads.clear()
                got = guard._close_exact_snapshot(self.agent, ["TranslucentTB.exe"], process_iter=self.host.process_iter,
                    process_cls=self.host.Process, session_of=self.host.session,
                    in_child_session=lambda: children, current_session=lambda: 16,
                    console_session=lambda: 1, current_pid=self.self_pid)
                self.assertEqual(got, ([], False))
                self.assertEqual(self.host.killed, [])
                self.assertEqual(self.host.opened, [])
                self.assertEqual(self.host.enum_threads, [])
        for current, console, session in ((1, 1, 16), (16, 16, 16), (17, 1, 16)):
            self.host.killed.clear(); self.host.opened.clear(); self.host.enum_threads.clear()
            self.agent.session = session
            got = guard._close_exact_snapshot(self.agent, ["TranslucentTB.exe"], process_iter=self.host.process_iter,
                process_cls=self.host.Process, session_of=self.host.session,
                in_child_session=lambda: True, current_session=lambda: current,
                console_session=lambda: console, current_pid=self.self_pid)
            self.assertEqual(got, ([], False)); self.assertEqual(self.host.killed, []); self.assertEqual(self.host.opened, [])
        self.agent.session = 16

    def test_pid_reuse_new_create_time_or_name_or_session_before_reopen_no_kill(self):
        for attr, new_value in (("created", 99.0), ("name", "Notepady.exe"), ("session", 1)):
            with self.subTest(attr=attr):
                self.setUp()
                self.host.add(10, "TranslucentTB.exe", 10.0, 16)
                def corrupt(host, a=attr, v=new_value):
                    host.rows[10][a] = v
                self.host.after_iter = corrupt
                closed, ok = self.close(names=["TranslucentTB.exe"])
                self.assertEqual(closed, [])
                self.assertEqual(self.host.killed, [])
                if attr != "session":
                    self.assertIn(10, self.host.opened)

    def test_pid_reuse_after_fresh_identity_check_before_kill_no_kill(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        opened_once = {"n": 0}
        def mutate(pid):
            if pid == 10:
                opened_once["n"] += 1
                if opened_once["n"] == 2:
                    self.host.rows[10]["created"] = 99.0
        self.host.on_open = mutate
        closed, ok = self.close(names=["TranslucentTB.exe"])
        self.assertEqual(closed, [])
        self.assertEqual(self.host.killed, [])

    def test_trust_loss_after_snapshot_before_kill_zero_kill(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        verdict = {"ok": True}
        def opened(pid):
            if pid == 10:
                verdict["ok"] = False
        self.host.on_open = opened
        got = guard._close_exact_snapshot(self.agent, ["TranslucentTB.exe"], process_iter=self.host.process_iter,
            process_cls=self.host.Process, session_of=self.host.session,
            in_child_session=lambda: verdict["ok"], current_session=lambda: 16,
            console_session=lambda: 1, current_pid=self.self_pid)
        self.assertEqual(got, ([], False))
        self.assertEqual(self.host.killed, [])

    def test_trust_loss_on_each_tick_stops_bounded_cleanup_without_fallback(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.agent.close_apps = ["TranslucentTB.exe"]
        state = guard.arm_startup_cleanup(self.agent)
        fail = {"n": 0}
        def no_child():
            fail["n"] += 1
            return False
        with patch.object(guard, "trusted_child_session", side_effect=lambda *a, **k: None):
            first = guard.run_startup_cleanup(self.agent, process_iter=self.host.process_iter, process_cls=self.host.Process,
                session_of=self.host.session, interval=0.01, duration=0.05, in_child_session=no_child,
                current_session=lambda: 16, console_session=lambda: 1)
            self.assertEqual(first, 0)
            self.assertIsNone(state.cleanup_thread)
        self.assertEqual(self.host.opened, [])
        self.assertEqual(self.host.killed, [])

    def test_empty_manifest_never_enumerates(self):
        got = guard._close_exact_snapshot(self.agent, [], process_iter=lambda *a: (_ for _ in ()).throw(AssertionError("enum")),
            process_cls=self.host.Process, session_of=lambda pid: 16, in_child_session=lambda: True,
            current_session=lambda: 16, console_session=lambda: 1, current_pid=self.self_pid)
        self.assertEqual(got, ([], True))
        self.assertEqual(self.host.enum_threads, [])

    def test_snapshot_is_immutable_for_lifetime_and_new_agent_can_take_new_snapshot(self):
        agent = types.SimpleNamespace(session=16, close_apps=["TranslucentTB.exe"], exit_event=threading.Event(), log=self.logs.append)
        state = guard.arm_startup_cleanup(agent)
        agent.close_apps.append("clash-verge.exe")
        self.assertEqual(state.close_names, frozenset({"translucenttb.exe"}))
        fresh = types.SimpleNamespace(session=16, close_apps=["TranslucentTB.exe", "clash-verge.exe"], exit_event=threading.Event(), log=self.logs.append)
        self.assertEqual(guard.arm_startup_cleanup(fresh).close_names, frozenset({"translucenttb.exe", "clash-verge.exe"}))
        self.assertNotEqual(fresh._ok_guard_state.close_names, state.close_names)


    def test_final_verify_transient_trust_loss_stops_remaining_candidates(self):
        self.host.add(10, "TranslucentTB.exe", 10.0)
        self.host.add(11, "clash-verge.exe", 11.0)
        lost = False

        def child():
            nonlocal lost
            if not lost and self.host.opened.count(10) == 2:
                lost = True
                return False
            return True

        self.assertEqual(self.close(child=child), ([], False))
        self.assertTrue(lost)
        self.assertEqual(self.host.killed, [])
        self.assertEqual(self.host.opened, [10, 11, 10])

    def test_kill_happens_only_after_the_final_verify_passes(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        record = (10, "TranslucentTB.exe", 10.0)
        for verdict, expected in ((False, None), (None, None), (True, "TranslucentTB.exe")):
            got = guard._reverify_and_kill(record, 16, self.host.Process, self.host.session, SELF_PID,
                                           lambda: verdict, self.logs.append)
            self.assertEqual(got, expected)
            self.assertEqual(self.host.killed, [10] if expected else [])
        self.assertEqual(self.host.pins, [])

    def test_cleanup_cancelled_mid_snapshot_does_not_kill(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.host.add(11, "clash-verge.exe", 11.0, 16)
        self.agent.close_apps = ["TranslucentTB.exe", "clash-verge.exe"]
        state = guard.arm_startup_cleanup(self.agent)
        seen = {"n": 0}
        def cancel():
            seen["n"] += 1
            return seen["n"] >= 2
        got = guard._close_exact_snapshot(self.agent, state.close_names, process_iter=self.host.process_iter,
            process_cls=self.host.Process, session_of=self.host.session, in_child_session=lambda: True,
            current_session=lambda: 16, console_session=lambda: 1, current_pid=self.self_pid, cancel=cancel)
        self.assertEqual(got, ([], True))
        self.assertEqual(self.host.killed, [])


class BoundedStartupCleanupTests(Base):
    def _bounds(self, agent):
        return dict(process_iter=self.host.process_iter, process_cls=self.host.Process,
                    session_of=self.host.session, in_child_session=lambda: True,
                    current_session=lambda: 16, console_session=lambda: 1)

    def test_single_claimed_first_cleanup_blocks_second_concurrent_call(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.agent.close_apps=["TranslucentTB.exe"]
        guard.arm_startup_cleanup(self.agent)
        entered = threading.Event(); release = threading.Event()
        def blocking_iter():
            entered.set(); release.wait(1.0)
            return self.host.process_iter()
        api = types.SimpleNamespace(process_iter=blocking_iter, Process=self.host.Process)
        with patch.object(guard, "_runtime_psutil", return_value=api), \
             patch.object(guard, "_default_in_child_session", lambda: True), \
             patch.object(guard, "_default_session_of", self.host.session), \
             patch.object(guard, "_default_current_session_id", lambda: 16), \
             patch.object(guard, "_default_console_session_id", lambda: 1):
            first = threading.Thread(target=guard.run_startup_cleanup, args=(self.agent,), kwargs=dict(interval=0.01, duration=0.08), name="cleanup-first", daemon=True)
            first.start(); self.assertTrue(entered.wait(1.0))
            self.assertEqual(guard.run_startup_cleanup(self.agent, interval=0.01, duration=0.08), 0)
            release.set(); first.join(1.5)
            self.assertFalse(first.is_alive())
            self.assertIsNone(self.agent._ok_guard_state.cleanup_thread)

    def test_bounded_startup_window_180s_every_2s_closes_only_during_window_and_expires_quiet(self):
        # Fake clock + fake process API; verify exact 2s rhythm and 180s expiry stops all action.
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.agent.close_apps = ["TranslucentTB.exe", "clash-verge.exe"]
        now = {"t": 0.0}
        sleeps = []
        def mono(): return now["t"]
        def sleep(seconds):
            sleeps.append(seconds); now["t"] += seconds
        state = guard.arm_startup_cleanup(self.agent)
        self.assertEqual(guard.STARTUP_CLEANUP_SECONDS, 180)
        self.assertEqual(guard.STARTUP_CLEANUP_INTERVAL, 2.0)
        with patch.object(guard, "_runtime_psutil", return_value=self.host.api()), \
             patch.object(guard, "_wait_tick", lambda _exit, _stop, seconds: sleep(seconds)), \
             patch.object(guard, "_default_in_child_session", lambda: True), \
             patch.object(guard, "_default_session_of", self.host.session), \
             patch.object(guard, "_default_current_session_id", lambda: 16), \
             patch.object(guard, "_default_console_session_id", lambda: 1):
            closed = guard.run_startup_cleanup(self.agent, monotonic=mono)
        self.assertEqual(closed, 1)
        self.assertEqual(self.host.killed, [10])
        # 90 ticks at 0,2,...178 then final wait to 180 exits; every wait interval exactly 2s.
        self.assertEqual(len(sleeps), 90)
        self.assertTrue(all(s == 2.0 for s in sleeps))
        self.assertEqual(now["t"], 180.0)
        # Late exact-manifest process after 180s must never be enumerated or touched.
        self.host.add(60, "TranslucentTB.exe", 60.0, 16)
        self.host.add(61, "clash-verge.exe", 61.0, 16)
        before_enum = len(self.host.enum_threads); before_opened = list(self.host.opened); before_killed = list(self.host.killed)
        closed2 = guard.run_startup_cleanup(self.agent, monotonic=lambda: 180.0)
        self.assertEqual(closed2, 0)
        self.assertEqual(len(self.host.enum_threads), before_enum)
        self.assertEqual(self.host.opened, before_opened)
        self.assertEqual(self.host.killed, before_killed); self.assertNotIn(60, self.host.killed); self.assertNotIn(61, self.host.killed)
        self.assertIsNone(state.cleanup_thread)

    def _clock_fixture(self):
        self.agent.close_apps = ["TranslucentTB.exe"]
        now = {"t": 0.0}
        sleeps = []
        def mono(): return now["t"]
        def sleep(seconds):
            sleeps.append(seconds); now["t"] += seconds
        return now, sleeps, mono, sleep

    def _run_secured_clock(self, now, mono, sleep, *, process_iter=None, process_cls=None, interval=2.0, duration=180.0):
        state = guard.arm_startup_cleanup(self.agent)
        with patch.object(guard, "_wait_tick", lambda _exit, _stop, seconds: sleep(seconds)), \
             patch.object(guard, "_default_in_child_session", lambda: True), \
             patch.object(guard, "_default_session_of", self.host.session), \
             patch.object(guard, "_default_current_session_id", lambda: 16), \
             patch.object(guard, "_default_console_session_id", lambda: 1):
            closed = guard.run_startup_cleanup(self.agent, monotonic=mono,
                process_iter=process_iter or self.host.process_iter, process_cls=process_cls or self.host.Process,
                session_of=self.host.session, interval=interval, duration=duration)
        return state, closed

    def test_slow_enumeration_crossing_deadline_opens_and_kills_nothing(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        now, sleeps, mono, sleep = self._clock_fixture()
        started = []
        def slow_iter():
            started.append(now["t"])
            rows = self.host.process_iter()
            now["t"] = 181.0  # the snapshot call returns only after the 180 s budget
            return rows
        state, closed = self._run_secured_clock(now, mono, sleep, process_iter=slow_iter)
        self.assertEqual(started, [0.0])
        self.assertEqual(now["t"], 181.0)
        self.assertEqual(self.host.opened, [])
        self.assertEqual(self.host.killed, [])
        self.assertEqual(sleeps, [])
        self.assertEqual(closed, 0)
        self.assertIsNone(state.cleanup_thread)

    def test_slow_process_identity_crossing_deadline_does_not_kill(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        now, sleeps, mono, sleep = self._clock_fixture()
        def slow_open(pid):
            if pid == 10:
                now["t"] = 181.0  # Process construction/name read crosses the budget before any kill
        self.host.on_open = slow_open
        state, closed = self._run_secured_clock(now, mono, sleep)
        self.assertEqual(self.host.opened, [10])
        self.assertEqual(self.host.killed, [])
        self.assertEqual(sleeps, [])
        self.assertEqual(closed, 0)
        self.assertIsNone(state.cleanup_thread)

    def test_slow_kill_crossing_deadline_leaves_other_candidates_untouched_and_stops(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        self.host.add(11, "clash-verge.exe", 11.0, 16)
        now, sleeps, mono, sleep = self._clock_fixture()
        self.agent.close_apps = ["TranslucentTB.exe", "clash-verge.exe"]
        real_process = self.host.Process
        def slow_kill_process(pid):
            proc = real_process(pid)
            original_kill = proc.kill
            def slow_kill():
                original_kill()
                now["t"] = 181.0  # the already-started synchronous kill returns after expiry
            proc.kill = slow_kill
            return proc
        state, closed = self._run_secured_clock(now, mono, sleep, process_cls=slow_kill_process)
        self.assertEqual(self.host.killed, [10])
        # Both qualify during snapshot; only the first reaches final verification.
        self.assertEqual(self.host.opened, [10, 11, 10])
        self.assertEqual(self.host.rows[11]["alive"], True)
        self.assertEqual(len(sleeps), 0)
        self.assertEqual(closed, 1)
        self.assertEqual(now["t"], 181.0)
        self.assertIsNone(state.cleanup_thread)

    def test_final_wait_is_capped_to_remaining_absolute_budget(self):
        self.host.add(10, "TranslucentTB.exe", 10.0, 16)
        now, sleeps, mono, sleep = self._clock_fixture()
        ticks = []
        def counted_iter():
            ticks.append(now["t"])
            return self.host.process_iter()
        state, closed = self._run_secured_clock(now, mono, sleep, process_iter=counted_iter, interval=2.0, duration=5.0)
        self.assertEqual(ticks, [0.0, 2.0, 4.0])
        self.assertEqual(sleeps, [2.0, 2.0, 1.0])
        self.assertEqual(now["t"], 5.0)
        self.assertEqual(closed, 1)
        self.assertIsNone(state.cleanup_thread)

    def test_stop_startup_cleanup_cancels_only_cleanup_and_is_idempotent(self):
        guard.arm_startup_cleanup(self.agent)
        with patch.object(guard, "_runtime_psutil", return_value=self.host.api()), \
             patch.object(guard, "_default_in_child_session", lambda: True), \
             patch.object(guard, "_default_session_of", self.host.session), \
             patch.object(guard, "_default_current_session_id", lambda: 16), \
             patch.object(guard, "_default_console_session_id", lambda: 1):
            t = threading.Thread(target=guard.run_startup_cleanup, args=(self.agent,), kwargs=dict(interval=0.05, duration=5.0), name="cleanup-only", daemon=True)
            t.start(); self.assertTrue(t.is_alive())
            start=time.monotonic()
            self.assertTrue(guard.stop_startup_cleanup(self.agent, timeout=1.0))
            self.assertLess(time.monotonic()-start, 1.0)
            self.assertFalse(t.is_alive())
            self.assertTrue(guard.stop_startup_cleanup(self.agent, timeout=1.0))
            self.assertIsNone(self.agent._ok_guard_state.cleanup_thread)


class SafetyRuleTests(Base):
    TARGET = "TranslucentTB.exe"

    def test_name_match_ignores_case_but_not_spaces_paths_or_suffixes(self):
        self.host.add(10, "TRANSLUCENTTB.EXE", 10.0)
        for pid, name in enumerate((self.TARGET + " ", " " + self.TARGET, "C:\\x\\" + self.TARGET,
                                    "TranslucentTB", self.TARGET + ".exe"), 20):
            self.host.add(pid, name, 20.0)
        closed, ok = self.close(names=[" translucentTB.exe "])
        self.assertTrue(ok)
        self.assertEqual(closed, [(10, "TRANSLUCENTTB.EXE")])
        self.assertEqual(self.close(names=["C:\\x\\" + self.TARGET])[0], [(22, "C:\\x\\" + self.TARGET)])

    def test_own_ancestors_and_descendants_survive_even_when_listed(self):
        self.host.add(10, self.TARGET, 1.0)                 # grandparent
        self.host.add(11, "pythonw.exe", 2.0, parent=10)    # parent
        self.host.rows[SELF_PID]["parent"] = 11
        self.host.add(12, self.TARGET, 3.0, parent=SELF_PID)
        self.host.add(13, self.TARGET, 4.0, parent=12)      # grandchild
        self.host.add(14, self.TARGET, 5.0, parent=11)      # sibling, not our tree
        closed, _ = self.close(names=[self.TARGET, "pythonw.exe"])
        self.assertEqual(closed, [(14, self.TARGET)])

    def run_window(self, child=lambda: True, duration=0.05):
        return guard.run_startup_cleanup(
            self.agent, process_iter=self.host.process_iter, process_cls=self.host.Process,
            session_of=self.host.session, in_child_session=child, current_session=lambda: 16,
            console_session=lambda: 1, interval=0.01, duration=duration)

    def test_own_process_must_really_be_in_the_session(self):
        self.host.add(10, self.TARGET, 10.0)
        self.host.rows[SELF_PID]["session"] = 1
        self.assertEqual(self.close(names=[self.TARGET]), ([], False))
        self.assertEqual(self.host.enum_threads, [])

    def test_a_second_cleanup_for_the_same_agent_does_nothing(self):
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        self.host.add(10, self.TARGET, 10.0)
        self.assertEqual(self.run_window(), 1)
        self.host.add(11, self.TARGET, 11.0)
        self.assertEqual(self.run_window(), 0)
        self.assertEqual(self.host.killed, [10])

    def test_cleanup_does_not_resume_when_lost_trust_comes_back(self):
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        self.host.add(10, self.TARGET, 10.0)
        verdicts = iter([False])
        self.assertEqual(self.run_window(child=lambda: next(verdicts, True)), 0)
        self.assertEqual(self.host.killed, [])

    def test_unreadable_process_tree_means_no_kill(self):
        self.host.add(10, self.TARGET, 10.0)
        with patch.object(guard, "_in_own_tree", side_effect=OSError("denied")):
            self.assertEqual(self.close(names=[self.TARGET]), ([], True))
        self.assertEqual((self.host.killed, self.host.pins), ([], []))
        self.assertIn("denied", self.logs[-1])

    def test_console_session_that_cannot_be_read_is_not_trusted(self):
        self.host.add(10, self.TARGET, 10.0)
        def broken():
            raise OSError("no console")
        for console in (lambda: -1, lambda: 0xFFFFFFFF, lambda: None, lambda: 16, broken):
            self.assertEqual(self.close(names=[self.TARGET], console=console), ([], False))
        self.assertEqual((self.host.opened, self.host.enum_threads), ([], []))

    def test_access_denied_skips_only_that_process_is_logged_and_releases_the_handle(self):
        for pid in (10, 11, 12):
            self.host.add(pid, self.TARGET, float(pid))
        self.host.pin_errors[10] = PermissionError("open denied")
        self.host.kill_errors[11] = PermissionError("kill denied")
        self.assertEqual(self.close(names=[self.TARGET]), ([(12, self.TARGET)], True))
        self.assertEqual(self.host.killed, [12])
        self.assertEqual(self.host.pins, [])
        self.assertIn("could not close TranslucentTB.exe pid=10: open denied", self.logs)
        self.assertIn("could not close TranslucentTB.exe pid=11: kill denied", self.logs)

    def test_pid_reused_just_before_the_handle_is_opened_is_not_killed(self):
        for attr, value in (("created", 99.0), ("name", "Notepad.exe"), ("session", 1)):
            with self.subTest(attr=attr):
                self.host.add(10, self.TARGET, 10.0)
                @contextmanager
                def late(pid):
                    self.host.rows[10][attr] = value
                    with self.host.pin(pid):
                        yield
                with patch.object(guard, "_pinned", late):
                    self.assertEqual(self.close(names=[self.TARGET]), ([], True))
        self.assertEqual(self.host.killed, [])

    def test_deadline_or_stop_after_the_handle_is_opened_prevents_the_kill(self):
        # The request arrives as the handle opens, or later, during the last trust check.
        for request in ("deadline", "stop", "exit"):
            for moment in ("handle", "trust"):
                with self.subTest(request=request, moment=moment):
                    self.host.add(10, self.TARGET, 10.0)
                    self.agent.close_apps = [self.TARGET]
                    self.agent.exit_event = threading.Event()
                    state = guard.arm_startup_cleanup(self.agent)
                    now, arrived = [0.0], []
                    def arrive():
                        arrived.append(True)
                        if request == "deadline":
                            now[0] = 180.0
                        else:
                            (state.stop_event if request == "stop" else self.agent.exit_event).set()
                    @contextmanager
                    def pin(pid):
                        with self.host.pin(pid):
                            if moment == "handle":
                                arrive()
                            yield
                    def child():
                        if moment == "trust" and self.host.pins and not arrived:
                            arrive()
                        return True
                    def wait(_exit, _stop, seconds):
                        now[0] += seconds
                    with patch.object(guard, "_pinned", pin), patch.object(guard, "_wait_tick", wait):
                        closed = guard.run_startup_cleanup(
                            self.agent, monotonic=lambda: now[0], process_iter=self.host.process_iter,
                            process_cls=self.host.Process, session_of=self.host.session, in_child_session=child,
                            current_session=lambda: 16, console_session=lambda: 1)
                    self.assertEqual((closed, self.host.killed, arrived), (0, [], [True]))

    def test_exit_event_set_beforehand_means_no_listing(self):
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        self.host.add(10, self.TARGET, 10.0)
        self.agent.exit_event.set()
        self.assertEqual(self.run_window(), 0)
        self.assertEqual((self.host.enum_threads, self.host.killed), ([], []))

    def test_run_uses_the_snapshot_not_the_live_list(self):
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        self.agent.close_apps[:] = ["QQ.exe"]
        self.host.add(10, self.TARGET, 10.0)
        self.host.add(11, "QQ.exe", 11.0)
        self.assertEqual(self.run_window(), 1)
        self.assertEqual(self.host.killed, [10])

    def _run_ticks(self, count, process_iter):
        """count checks on a virtual clock."""
        now = [0.0]
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        def wait(_exit, _stop, seconds):
            now[0] += seconds
        with patch.object(guard, "_wait_tick", wait):
            return guard.run_startup_cleanup(
                self.agent, monotonic=lambda: now[0], process_iter=process_iter, process_cls=self.host.Process,
                session_of=self.host.session, in_child_session=lambda: True, current_session=lambda: 16,
                console_session=lambda: 1, interval=1.0, duration=float(count))

    def test_failed_listing_is_reported_once_and_in_the_final_line(self):
        self.host.add(10, self.TARGET, 10.0)
        def broken():
            raise OSError("listing denied")
        self.assertEqual(self._run_ticks(3, broken), 0)
        self.assertEqual(self.logs, [
            "could not list processes: listing denied",
            "startup app cleanup finished, closed 0; processes could not be listed in 3 of 3 checks"])
        self.assertEqual(self.host.killed, [])

    def test_listing_that_recovers_still_reports_the_failed_check(self):
        self.host.add(10, self.TARGET, 10.0)
        fail = [True]
        def flaky():
            if fail and fail.pop():
                raise OSError("listing denied")
            return self.host.process_iter()
        self.assertEqual(self._run_ticks(3, flaky), 1)
        self.assertIn("closed 1; processes could not be listed in 1 of 3 checks", self.logs[-1])

    def test_one_unreadable_process_does_not_hide_the_others(self):
        self.host.add(9, self.TARGET, 9.0)
        self.host.add(10, self.TARGET, 10.0)
        self.host.name_errors[9] = OSError("unreadable")
        self.assertEqual(self._run_ticks(2, self.host.process_iter), 1)
        self.assertEqual(self.host.killed, [10])
        self.assertEqual(self.logs[-1], "startup app cleanup finished, closed 1")

    def test_a_process_that_cannot_be_closed_is_retried_but_logged_once(self):
        self.host.add(10, self.TARGET, 10.0)
        self.host.kill_errors[10] = PermissionError("kill denied")
        self.assertEqual(self._run_ticks(5, self.host.process_iter), 0)
        self.assertEqual(self.host.opened.count(10), 10)  # five checks, two reads each
        self.assertEqual(len([line for line in self.logs if "kill denied" in line]), 1)

    def test_wall_clock_is_never_read(self):
        self.host.add(10, self.TARGET, 10.0)
        def wall():
            raise AssertionError("a clock change must not move the deadline")
        self.agent.close_apps = [self.TARGET]
        guard.arm_startup_cleanup(self.agent)
        with patch.object(guard, "time", types.SimpleNamespace(monotonic=time.monotonic, time=wall)):
            closed = self.run_window()
        self.assertEqual(closed, 1)
        self.assertFalse(any("failed" in line for line in self.logs), self.logs)

    def test_protected_names_in_the_user_list_are_refused_and_reported(self):
        names = ["svchost.exe", "ChsIME.exe", "Explorer.exe", "rdpclip.exe", "Launcher.exe", "SilverPalaceX.exe", "ok-sp.exe"]
        self.agent.close_apps = names + [self.TARGET]
        for pid, name in enumerate(names, 10):
            self.host.add(pid, name, float(pid))
        state = guard.arm_startup_cleanup(self.agent)
        self.assertEqual(state.close_names, {self.TARGET.lower()})
        self.assertTrue(all(name in self.logs[-1] for name in names))
        self.assertNotIn(self.TARGET, self.logs[-1])
        self.assertEqual(self.close()[0], [])

    def test_empty_list_returns_at_once(self):
        self.agent.close_apps = []
        guard.arm_startup_cleanup(self.agent)
        def clock():
            raise AssertionError("no cleanup window is needed")
        self.assertEqual(guard.run_startup_cleanup(self.agent, monotonic=clock), 0)

    def test_every_upstream_default_name_is_still_closed(self):
        defaults = ["QQ.exe", "QQMusic.exe", "WeChat.exe", "Weixin.exe", "OneDrive.exe", "Discord.exe",
                    "Telegram.exe"]
        self.assertEqual(guard._clean_close_names(defaults), {name.lower() for name in defaults})
        if sys.platform == "win32":
            try:
                from ok.child_session.host import DEFAULT_CLOSE_APPS
            except ImportError:
                self.skipTest("需要 ok-script")
            self.assertEqual(DEFAULT_CLOSE_APPS, defaults)


@unittest.skipUnless(importlib.util.find_spec("psutil"), "需要 psutil")
class RealProcessTests(unittest.TestCase):
    """The real psutil, only ever offered one child process started by the test itself."""
    def setUp(self):
        import psutil
        self.child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(self.child.wait)
        self.addCleanup(self.child.kill)
        self.proc = psutil.Process(self.child.pid)
        self.name = self.proc.name()
        self.agent = types.SimpleNamespace(session=16, close_apps=[self.name], log=lambda message: None)
        if sys.platform != "win32":
            patcher = patch.object(guard, "_pinned", lambda pid: nullcontext())
            patcher.start()
            self.addCleanup(patcher.stop)

    def close(self):
        return guard._close_exact_snapshot(
            self.agent, self.agent.close_apps, process_iter=lambda: [self.proc], session_of=lambda pid: 16,
            in_child_session=lambda: True, current_session=lambda: 16, console_session=lambda: 1)

    def test_own_child_is_spared_and_the_same_process_outside_the_tree_is_closed(self):
        self.assertEqual(self.close(), ([], True))
        self.assertIsNone(self.child.poll())
        with patch.object(guard, "_in_own_tree", return_value=False):
            self.assertEqual(self.close(), ([(self.child.pid, self.name)], True))
        self.child.wait(10)

    @unittest.skipUnless(sys.platform == "win32", "需要 Windows 进程句柄")
    def test_windows_handle_is_released_and_a_dead_pid_is_refused(self):
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetProcessHandleCount.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        def handles():
            count = wintypes.DWORD()
            self.assertTrue(kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count)))
            return count.value
        with guard._pinned(self.child.pid):
            pass
        before = handles()
        for _ in range(500):
            with guard._pinned(self.child.pid):
                pass
            with self.assertRaises(RuntimeError), guard._pinned(self.child.pid):
                raise RuntimeError
        self.assertLess(handles() - before, 100)
        with self.assertRaises(OSError), guard._pinned(0xFFFFFFF0):
            self.fail("a PID that does not exist must not be pinned")


class UpstreamContractTests(unittest.TestCase):
    """The installed ok-script must still start its cleanup through the method we replace.

    If a later version renames it, the unverified upstream loop would silently run again.
    """
    NAME = "contract-test-no-such-program.exe"

    def test_real_run_reaches_the_guard_through_the_agent_instance(self):
        try:
            from ok.child_session import agent_input, agent_server
        except (ImportError, OSError) as exc:
            self.skipTest(f"需要能导入 ok-script 子会话模块：{exc}")
        self.assertIn("close_startup_apps", vars(agent_server.Agent))
        use_this_guard(self)
        reached = threading.Event()
        agents, logs = [], []

        class Agent(agent_server.Agent):
            def __init__(self, *args):
                super().__init__(*args)
                wrapper._install_guard_on_agent(self)
                agents.append(self)
            def serve(self):
                reached.wait(5)
            def dismiss_system_app_errors(self):
                pass  # would look at real windows

        # No real session, process, window, file or input device is used. Even an unreplaced
        # upstream loop could close nothing: NAME does not exist and no session matches.
        win_api = types.SimpleNamespace(
            in_child_session=lambda: (True, "test"), current_session_id=lambda: 16, is_elevated=lambda: True,
            process_session_id=lambda pid: None)
        kernel32 = types.SimpleNamespace(CloseHandle=lambda handle: 1)
        for patcher in (
                patch.object(agent_server, "Agent", Agent),
                patch.object(agent_server, "AgentLog", lambda project: lambda *parts: logs.append(parts)),
                patch.object(agent_server, "win_api", win_api),
                patch.object(agent_server, "_single_instance", lambda project: 1),
                patch.object(agent_server, "ctypes", types.SimpleNamespace(
                    windll=types.SimpleNamespace(kernel32=kernel32))),
                patch.object(agent_server.protocol, "read_json", lambda path: {"close_apps": [self.NAME]}),
                patch.object(agent_input, "Input", lambda log: None),
                patch.object(guard, "trusted_child_session", lambda agent: 16),
                patch.object(guard, "run_startup_cleanup", lambda agent: reached.set())):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertEqual(agent_server.run("project"), 0, logs)
        self.assertTrue(reached.is_set(), "run() no longer calls agent.close_startup_apps")
        self.assertEqual(agents[0]._ok_guard_state.close_names, {self.NAME})


class FakeOKFixture:
    """Create disposable fake ok.child_session modules and a minimal Agent."""
    def __init__(self, host):
        self.host = host
        self.saves = {}
        self.module_names = ["ok", "ok.child_session", "ok.child_session.agent_input",
                             "ok.child_session.agent_server", "ok.child_session.host"]
        self.popen = []
        fixture = self
        class InputBase:
            def __init__(self): pass
            def key_down(self,*a,**k): return True
            def key_up(self,*a,**k): return True
            def mouse_down(self,*a,**k): return True
            def mouse_up(self,*a,**k): return True
            def click(self,*a,**k): return True
            def send_key(self,*a,**k): return True
            def move(self,*a,**k): return True
            def move_relative(self,*a,**k): return True
            def scroll(self,*a,**k): return True
            def swipe(self,*a,**k): return True
            def input_text(self,*a,**k): return True
        class MainAgent:
            def __init__(self, project_dir, log):
                self.project_dir=project_dir; self.log=log
                self.exit_event=threading.Event(); self.session=16; self.elevated=True
                self.close_apps=list(fixture.initial_close_apps)
                self.input=InputBase(); self.serve_started=threading.Event(); self.serve_release=threading.Event()
                self.thread_name=threading.current_thread().name
            def close_startup_apps(self): raise AssertionError("upstream cleanup must never run")
            def frame(self): return None
            def handle(self, cmd, req):
                if cmd=="restart": self.restart(); return {"ok":True},None
                if cmd=="quit": self.exit_event.set(); return {"ok":True},None
                return {"orig":cmd},None
            def serve(self):
                self.serve_started.set(); self.serve_release.wait(2.0); return "served"
            def restart(self): raise AssertionError("original restart should not run")
        self.InputBase=InputBase
        self.MainAgent=MainAgent
        self.initial_close_apps=["TranslucentTB.exe","clash-verge.exe"]
        self.modules={}
        for name in self.module_names:
            mod=types.ModuleType(name); mod.__path__=[]
            self.modules[name]=mod
        okmod=self.modules["ok"]; cs=self.modules["ok.child_session"]
        okmod.child_session=cs
        cs.agent_input=self.modules["ok.child_session.agent_input"]
        cs.agent_server=self.modules["ok.child_session.agent_server"]
        cs.host=self.modules["ok.child_session.host"]
        ai=cs.agent_input; ai.Input=InputBase; ai.NotInFront=type("NotInFront",(Exception,),{})
        asvr=cs.agent_server; asvr.Agent=MainAgent; asvr.GameWindow=type("GameWindow",(),{"_matches":lambda self,hwnd: True}); asvr._relaunch_elevated=None
        cs.host.agent_script=lambda:"orig"
        self.saved_patched=wrapper._PATCHED
    def __enter__(self):
        for name in self.module_names:
            self.saves[name]=sys.modules.get(name)
            sys.modules[name]=self.modules[name]
        wrapper._PATCHED=False
        return self
    def __exit__(self,*exc):
        wrapper._PATCHED=self.saved_patched
        for name,val in self.saves.items():
            if val is None: sys.modules.pop(name,None)
            else: sys.modules[name]=val


class WrapperWiringTests(unittest.TestCase):
    def setUp(self):
        self.host=FakeHost(); self.self_pid=SELF_PID
        isolate(self, self.host)
        self.host.add(self.self_pid,"python.exe",1.0,16)
        self.host.add(10,"TranslucentTB.exe",10.0,16)
        self.host.add(11,"clash-verge.exe",11.0,1)  # host same-name, never kill
        self.host.add(12,"PowerToys.exe",12.0,16) # unlisted by snapshot
        self.host.add(13,"msedge.exe",13.0,16)    # unlisted by snapshot
        self.fixture=FakeOKFixture(self.host)
        self.fixture.initial_close_apps=["TranslucentTB.exe","clash-verge.exe"]
        self.patches=None

    def _setup_modules(self, trusted=True):
        fx=self.fixture
        fx.__enter__()
        self.addCleanup(fx.__exit__,None,None,None)
        self.patches = [
            patch("src.child_session_paths.configure", lambda p: "<isolated-state>"),
            patch.object(guard, "_runtime_psutil", return_value=self.host.api()),
            patch.object(guard, "_default_in_child_session", lambda: (trusted,"fake")),
            patch.object(guard, "_default_session_of", self.host.session),
            patch.object(guard, "_default_current_session_id", lambda: 16),
            patch.object(guard, "_default_console_session_id", lambda: 1),
            patch.object(guard, "STARTUP_CLEANUP_SECONDS", 30.0),
            patch.object(guard, "STARTUP_CLEANUP_INTERVAL", 0.005),
            patch.object(wrapper.subprocess, "Popen", side_effect=lambda *a, **k: fx.popen.append((a,k)) or None),
        ]
        use_this_guard(self)
        for p in self.patches: p.start()
        for p in self.patches: self.addCleanup(p.stop)
        wrapper._install()
        return fx

    def test_actual_install_agent_init_untrusted_disables_upstream_and_starts_nothing(self):
        fx=self._setup_modules(trusted=False)
        logs=[]
        a=fx.MainAgent("project", logs.append)
        self.assertEqual(a.close_startup_apps(),0)
        self.assertEqual(len(logs),1); self.assertIn("disabled",logs[0])
        self.assertIsNone(getattr(a,"_ok_guard_state",None))
        a.serve_release.set()
        self.assertEqual(a.serve(),"served")
        self.assertEqual(self.host.enum_threads,[]); self.assertEqual(self.host.opened,[]); self.assertEqual(self.host.killed,[])

    def test_agent_in_the_console_session_starts_nothing(self):
        fx=self._setup_modules(trusted=True)
        with patch.object(guard, "_default_console_session_id", lambda: 16):
            a=fx.MainAgent("project", lambda *a:None)
            self.assertEqual(a.close_startup_apps(),0)
        self.assertEqual(self.host.enum_threads,[]); self.assertEqual(self.host.killed,[])

    def test_guard_failure_never_falls_back_or_breaks_the_agent(self):
        fx=self._setup_modules(trusted=True)
        with patch.object(guard, "arm_startup_cleanup", side_effect=RuntimeError("bad list")):
            a=fx.MainAgent("project", lambda *a:None)
        self.assertEqual(a.close_startup_apps(),0)
        self.assertEqual(self.host.enum_threads,[]); self.assertEqual(self.host.killed,[])

    def _run_serve_lifecycle(self, ending):
        fx=self._setup_modules(trusted=True)
        a=fx.MainAgent("project", lambda *a:None)
        self.assertEqual(a.close_apps,["TranslucentTB.exe","clash-verge.exe"])
        # Upstream run() schedules this bounded target exactly once before serve().
        cleanup=threading.Thread(target=a.close_startup_apps,name="OkSpChildSessionExactCleanup",daemon=True)
        cleanup.start()
        serve=threading.Thread(target=a.serve,name="FakeServeEntry",daemon=True)
        serve.start()
        self.assertTrue(a.serve_started.wait(1.0))
        state=a._ok_guard_state
        self.assertTrue(cleanup.is_alive())
        deadline=time.monotonic()+1.0
        while time.monotonic()<deadline and 10 not in self.host.killed: time.sleep(0.005)
        self.assertEqual(self.host.killed,[10])
        if ending=="quit":
            reply,payload=a.handle("quit",{})
            self.assertEqual(reply,{"ok":True}); self.assertTrue(a.exit_event.is_set())
            a.serve_release.set()
        elif ending=="restart":
            # CREATE_NO_WINDOW 只在 Windows 的 subprocess 中存在；Popen 已由 fixture 替换。
            with patch.object(subprocess, "CREATE_NO_WINDOW", 0, create=True):
                reply,payload=a.handle("restart",{})
            self.assertEqual(reply,{"ok":True}); self.assertTrue(a.exit_event.is_set())
            self.assertEqual(len(fx.popen),1)
            cmd=fx.popen[0][0][0]
            self.assertIn("child_session_agent.py",cmd); self.assertIn("--elevated",cmd)
            a.serve_release.set()
        else:  # serve unexpectedly returning still cleans guard in finally
            a.serve_release.set()
        serve.join(2.0); cleanup.join(2.0)
        self.assertFalse(serve.is_alive()); self.assertFalse(cleanup.is_alive())
        self.assertTrue(state.stop_event.is_set())
        self.assertIsNone(state.cleanup_thread)
        self.assertEqual(self.host.killed,[10])
        self.assertNotIn(11,self.host.killed); self.assertNotIn(12,self.host.killed); self.assertNotIn(13,self.host.killed)
        self.assertEqual(len([t for t in threading.enumerate() if t.name=="OkSpChildSessionExactCleanup"]),0)
        # No persistent inspection can occur after the bounded cleanup/service had ended.
        self.host.add(60,"clash-verge.exe",60.0,16)
        enum_before=len(self.host.enum_threads); killed_before=list(self.host.killed)
        time.sleep(0.05)
        self.assertEqual(len(self.host.enum_threads),enum_before)
        self.assertEqual(self.host.killed,killed_before)

    def test_install_wires_real_trusted_agent_init_cleanup_for_quit(self):
        self._run_serve_lifecycle("quit")

    def test_install_wires_restart_to_stop_guard_and_launch_wrapper_again(self):
        self._run_serve_lifecycle("restart")

    def test_install_serve_return_finally_stops_guard_without_explicit_exit_event(self):
        self._run_serve_lifecycle("return")


if __name__=="__main__":
    unittest.main()
