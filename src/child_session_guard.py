"""Bounded startup-app cleanup inside a trusted Windows child session.

ok-script already closes the user's configured ``close_apps`` for 180 s after its
child-session agent starts, matching by name and session only. This module replaces
that loop for the project agent and adds no names of its own:

1. it acts only for an agent provably inside its own trusted, non-console child
   session; failed trust means no enumeration and no fallback to the upstream loop;
2. it closes only exact names from ``close_apps``, captured once per agent. No
   prefixes, families or descendants are added;
3. protected names, this process, its ancestors and its descendants are skipped.
   Every target is matched by PID, name, creation time and session when found and
   again right before the kill, while an open handle keeps the PID from being reused;
4. one absolute 180 s monotonic deadline covers enumeration, checks and waits.
   Nothing runs after it: there is no persistent watcher.
"""
from __future__ import annotations

import math
import os
import threading
import time
from contextlib import contextmanager

# Never terminate these even if the user puts them in close_apps: Windows core,
# session shell, security/input stacks, drivers/GPU containers and the
# game/launcher/ok-sp itself. Case-insensitive exact names and prefixes.
PROTECTED_NAMES = frozenset(name.lower() for name in (
    # Windows core / session / shell
    "system", "system idle process", "registry", "memory compression", "secure system",
    "smss.exe", "csrss.exe", "wininit.exe", "services.exe", "lsass.exe", "lsaiso.exe",
    "winlogon.exe", "dwm.exe", "fontdrvhost.exe", "sihost.exe", "shellhost.exe",
    "explorer.exe", "ctfmon.exe", "taskhostw.exe", "runtimebroker.exe",
    "startmenuexperiencehost.exe", "searchhost.exe", "searchapp.exe", "searchui.exe",
    "textinputhost.exe", "applicationframehost.exe", "shellexperiencehost.exe",
    "lockapp.exe", "smartscreen.exe", "wmiprvse.exe", "audiodg.exe", "spoolsv.exe",
    "svchost.exe", "userinit.exe", "logonui.exe", "rdpclip.exe", "rdpinput.exe",
    # security software / HIPS
    "securityhealthsystray.exe", "securityhealthservice.exe", "securityhealthhost.exe",
    "msmpeng.exe", "nissrv.exe", "mpdefendercoreservice.exe", "windefend.exe",
    "mssense.exe", "sgrmbroker.exe", "hipsdaemon.exe", "hipstray.exe", "hips.exe",
    "wsctrl.exe", "usysdiag.exe", "360tray.exe", "360safe.exe", "zhudongfangyu.exe",
    # input methods
    "sogouimebroker.exe", "sgtool.exe", "sogoucloud.exe", "tabtip.exe", "chsf.exe", "chsime.exe",
    "qqpctray.exe", "qmpersonal.exe", "baidupinyin.exe",
    # drivers / GPU containers / session helpers
    "rtkauduservice64.exe", "rtkauduservice.exe", "nvdisplay.container.exe",
    "nvcontainer.exe", "nvsphelper64.exe", "conhost.exe", "dllhost.exe",
    # game / launcher / ok-sp itself
    "silverpalaceclient-win64-shipping.exe", "silverpalacelaunchercn.exe",
    "silverpalaceclient.exe", "silverpalacemonitorcn.exe", "epicwebhelper.exe",
    "launcher.exe", "ok-sp.exe",
))
PROTECTED_PREFIXES = ("silverpalace", "ok-sp")

# Keep in step with ok.child_session.agent_server.STARTUP_CLEANUP_SECONDS.
STARTUP_CLEANUP_SECONDS = 180
STARTUP_CLEANUP_INTERVAL = 2.0
_CLEANUP_LOCK = threading.RLock()
_CREATE_TIME_TOLERANCE = 1e-4


def is_protected_name(name):
    """True for processes the guard must never terminate."""
    lowered = str(name or "").strip().lower()
    if not lowered:
        return False
    return lowered in PROTECTED_NAMES or any(lowered.startswith(prefix) for prefix in PROTECTED_PREFIXES)


@contextmanager
def _pinned(pid):
    """Hold a process handle: Windows cannot reuse the PID until it is closed."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield
    finally:
        kernel32.CloseHandle(handle)


def _in_own_tree(proc, process_cls, self_pid):
    """True when proc is this process, one of its ancestors or one of its descendants."""
    return (proc.pid == self_pid
            or any(parent.pid == self_pid for parent in proc.parents())
            or any(parent.pid == proc.pid for parent in process_cls(self_pid).parents()))


def _valid_create_time(value):
    if value is None or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except Exception:
        return False


def _same_create_time(left, right):
    if not _valid_create_time(left) or not _valid_create_time(right):
        return False
    return abs(float(left) - float(right)) <= _CREATE_TIME_TOLERANCE


def _log_safe(agent, message):
    try:
        logger = getattr(agent, "log", None)
        if logger is not None:
            logger(message)
    except Exception:
        pass


def _default_session_of(pid):
    from ok.child_session import win_api
    return win_api.process_session_id(int(pid))


def _default_in_child_session():
    from ok.child_session import win_api
    return win_api.in_child_session()


def _default_current_session_id():
    from ok.child_session import win_api
    return win_api.current_session_id()


def _default_console_session_id():
    import ctypes
    return int(ctypes.windll.kernel32.WTSGetActiveConsoleSessionId())


def trusted_child_session(agent, *, in_child_session=None, current_session=None, session_of=None,
                          console_session=None, current_pid=None):
    """Return the agent's session id only when it is proven to be a child session.

    Requires: agent.session is an integer >= 2 (session 0/1 are never child
    sessions); win_api.in_child_session() says True for this process; the
    process' current session equals agent.session; it is not the active console
    session; and this process' PID really lives in that session. Any missing,
    mismatching or unreadable value returns None, which callers treat as
    "do not touch anything".
    """
    try:
        session = getattr(agent, "session", None)
        if isinstance(session, bool) or not isinstance(session, int) or session < 2:
            return None
        in_child_session = in_child_session or _default_in_child_session
        current_session = current_session or _default_current_session_id
        session_of = session_of or _default_session_of
        console_session = console_session or _default_console_session_id
        verdict = in_child_session()
        if isinstance(verdict, tuple):
            is_child = verdict[0] if verdict else False
        else:
            is_child = verdict
        if is_child is not True:
            return None
        if current_session() != session:
            return None
        console = console_session()
        # -1 / 0xFFFFFFFF: no console session is attached right now, so nothing is proven.
        if console is None or int(console) in (-1, 0xFFFFFFFF, session):
            return None
        self_pid = os.getpid() if current_pid is None else int(current_pid)
        if session_of(self_pid) != session:
            return None
        return session
    except Exception:
        return None


def _snapshot_fields(proc):
    """Read (pid, name, create_time) of one listed process; None if unreadable.

    Read one process at a time, so a single failure skips only that process.
    """
    try:
        pid, name, created = int(proc.pid), proc.name(), proc.create_time()
    except Exception:
        return None
    if pid <= 4 or not isinstance(name, str) or not name.strip():
        return None
    return pid, name, created


def _identity_from_snapshot(process_cls, pid, snap_name, snap_created, trusted_session, session_of):
    """Re-open pid and prove it is still the same process; return (pid, name, ct) or None."""
    if not _valid_create_time(snap_created):
        return None
    try:
        proc = process_cls(pid)
        fresh_name = proc.name()
        fresh_created = proc.create_time()
    except Exception:
        return None
    if not isinstance(fresh_name, str) or not fresh_name.strip():
        return None
    if is_protected_name(fresh_name) or is_protected_name(snap_name):
        return None
    if fresh_name.lower() != snap_name.lower():
        return None
    if not _same_create_time(snap_created, fresh_created):
        return None
    try:
        if session_of(pid) != trusted_session:
            return None
    except Exception:
        return None
    return pid, fresh_name, float(fresh_created)


def _reverify_and_kill(record, trusted_session, process_cls, session_of, self_pid, verify, log):
    """Pin pid, prove tree+name+creation time+session still match, then kill it.

    Returns the process name when killed, or None when it vanished, changed
    identity (PID reuse), became protected, or anything could not be read.
    """
    pid, name, recorded_created = record
    if pid <= 4 or is_protected_name(name):
        return None
    try:
        with _pinned(pid):
            proc = process_cls(pid)
            if _in_own_tree(proc, process_cls, self_pid):
                return None
            fresh_name = proc.name()
            if not isinstance(fresh_name, str) or is_protected_name(fresh_name):
                return None
            if fresh_name.lower() != name.lower():
                return None
            if not _same_create_time(recorded_created, proc.create_time()):
                return None
            if session_of(pid) != trusted_session:
                return None
            if not verify():
                return None
            proc.kill()
            return fresh_name
    except Exception as exc:
        log("could not close %s pid=%s: %s" % (name, pid, exc))
        return None


def _clean_close_names(close_names):
    names = set()
    for raw in close_names or []:
        name = str(raw).strip().lower()
        if not name or is_protected_name(name):
            continue
        names.add(name)
    return names


def _runtime_psutil():
    """Imported on first use, so the module loads without psutil."""
    import psutil
    return psutil


def _close_exact_snapshot(agent, close_names, *, process_iter=None, session_of=None, process_cls=None,
                          in_child_session=None, current_session=None, console_session=None,
                          current_pid=None, cancel=None, deadline=None, monotonic=None,
                          log=None, listing_failed=None):
    """Close only exact names from the immutable snapshot in the agent's own child session.

    Returns (closed, trusted). trusted is False when identity or trust cannot be
    proved; callers must stop that bounded cleanup cycle, with no legacy fallback.
    No descendants or prefix families are discovered. Protection and self-PID
    are excluded before opening a process; each target is re-opened and checked
    again for exact name, creation time and session immediately before kill.
    With a deadline, the same absolute monotonic cutoff is checked after slow
    enumeration, before each candidate open, and again immediately before kill.
    Expiry stops further cleanup without marking trust lost. log receives messages
    and listing_failed receives the error when processes cannot be listed at all.
    """
    proc_api = _runtime_psutil() if (process_iter is None or process_cls is None) else None
    process_iter = process_iter or proc_api.process_iter
    process_cls = process_cls or proc_api.Process
    session_of = session_of or _default_session_of
    self_pid = os.getpid() if current_pid is None else int(current_pid)
    names = _clean_close_names(close_names)
    current_session = current_session or _default_current_session_id
    console_session = console_session or _default_console_session_id
    in_child_session = in_child_session or _default_in_child_session
    clock = monotonic or time.monotonic
    log = log or (lambda message: _log_safe(agent, message))
    listing_failed = listing_failed or (lambda exc: log("could not list processes: %s" % (exc,)))

    def out_of_time():
        return deadline is not None and clock() >= deadline

    def stopped():
        return out_of_time() or (cancel is not None and cancel())

    def still_trusted():
        return trusted_child_session(agent, in_child_session=in_child_session, current_session=current_session,
                                     session_of=session_of, console_session=console_session, current_pid=self_pid)
    trusted = still_trusted()
    if trusted is None or stopped():
        return [], trusted is not None
    # An empty configured snapshot is valid; it must neither enumerate nor fall back.
    if not names:
        return [], True

    exact = []
    with _CLEANUP_LOCK:
        try:
            snapshot = list(process_iter())
        except Exception as exc:
            listing_failed(exc)
            return [], True
        if stopped():
            return [], True
        for raw in snapshot:
            if stopped():
                return [], True
            fields = _snapshot_fields(raw)
            if fields is None:
                continue
            pid, name, created = fields
            if pid == self_pid or is_protected_name(name) or name.lower() not in names:
                continue
            if still_trusted() != trusted:
                return [], False
            if stopped():
                return [], True
            try:
                if session_of(pid) != trusted:
                    continue
            except Exception:
                continue
            if stopped():
                return [], True
            record = _identity_from_snapshot(process_cls, pid, name, created, trusted, session_of)
            if stopped():
                return [], True
            if record is not None:
                exact.append(record)
        closed = []
        seen = set()
        for record in exact:
            if stopped():
                return closed, True
            pid, name, _created = record
            if pid in seen:
                continue
            if still_trusted() != trusted:
                return closed, False
            if stopped():
                return closed, True
            trust_lost = False
            def can_kill():
                nonlocal trust_lost
                trust_lost = still_trusted() != trusted
                return not trust_lost and not stopped()
            closed_name = _reverify_and_kill(record, trusted, process_cls, session_of, self_pid, can_kill, log)
            if trust_lost:
                return closed, False
            if closed_name is None:
                continue
            seen.add(pid)
            closed.append((pid, closed_name))
            log("closed startup app %s pid=%s" % (closed_name, pid))
        return closed, True


class _GuardState:
    """Per-agent state for the one bounded startup cleanup window only."""

    __slots__ = ("lock", "stop_event", "cleanup_claimed", "cleanup_thread", "close_names")

    def __init__(self, close_names):
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.cleanup_claimed = False
        self.cleanup_thread = None
        self.close_names = frozenset(close_names)


def arm_startup_cleanup(agent):
    """Arm one trusted Agent and snapshot its already-loaded close_apps.

    A new Agent gets new state; later list mutations do not change the snapshot.
    """
    state = _GuardState(_clean_close_names(agent.close_apps))
    agent._ok_guard_state = state
    refused = sorted({str(name).strip() for name in agent.close_apps if is_protected_name(name)})
    if refused:
        _log_safe(agent, "protected names in close_apps are never closed: %s" % ", ".join(refused))
    return state


def _wait_tick(exit_event, stop_event, timeout):
    """Wait up to timeout (already capped to remaining budget), waking on exit/stop."""
    deadline = time.monotonic() + timeout
    while not exit_event.is_set() and not stop_event.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        stop_event.wait(min(remaining, 0.1))


def stop_startup_cleanup(agent, timeout=2.0):
    """Stop and join only the bounded startup cleanup thread; no watcher exists."""
    state = getattr(agent, "_ok_guard_state", None)
    if not isinstance(state, _GuardState):
        return True
    state.stop_event.set()
    with state.lock:
        cleanup = state.cleanup_thread
    if cleanup is None:
        return True
    if cleanup is threading.current_thread():
        return False
    remaining = max(0.0, float(timeout))
    try:
        cleanup.join(remaining)
    except Exception:
        return False
    return not cleanup.is_alive()


def run_startup_cleanup(agent, *, monotonic=None, process_iter=None, process_cls=None,
                        session_of=None, interval=None, duration=None,
                        in_child_session=None, current_session=None, console_session=None):
    """One bounded startup-window exact-name cleanup; replaces upstream's 180 s loop.

    Uses only the armed agent's immutable name snapshot. Trust loss, exit or stop
    ends it promptly. The same absolute monotonic deadline bounds enumeration,
    identity checks, kills and waits. A second call for the same agent is refused.
    """
    monotonic = monotonic or time.monotonic
    interval = STARTUP_CLEANUP_INTERVAL if interval is None else interval
    duration = STARTUP_CLEANUP_SECONDS if duration is None else duration
    state = getattr(agent, "_ok_guard_state", None)
    if not isinstance(state, _GuardState) or not state.close_names:
        return 0
    with state.lock:
        if state.cleanup_claimed:
            return 0
        state.cleanup_claimed = True
        state.cleanup_thread = threading.current_thread()

    def cancelled():
        return agent.exit_event.is_set() or state.stop_event.is_set()

    logged = set()

    def log_once(message):
        # A process that cannot be closed is retried every tick but reported once.
        if message not in logged:
            logged.add(message)
            _log_safe(agent, message)

    listing_errors = []

    def listing_failed(exc):
        if not listing_errors:
            _log_safe(agent, "could not list processes: %s" % (exc,))
        listing_errors.append(exc)

    closed = checks = 0
    try:
        deadline = monotonic() + duration
        while monotonic() < deadline and not cancelled():
            checks += 1
            result, trusted = _close_exact_snapshot(
                agent, state.close_names, process_iter=process_iter, process_cls=process_cls,
                session_of=session_of, in_child_session=in_child_session,
                current_session=current_session, console_session=console_session,
                cancel=cancelled, deadline=deadline, monotonic=monotonic,
                log=log_once, listing_failed=listing_failed)
            closed += len(result)
            if not trusted:
                _log_safe(agent, "startup cleanup stopped: child-session trust lost or unavailable")
                return closed
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            _wait_tick(agent.exit_event, state.stop_event, min(interval, remaining))
        summary = "startup app cleanup finished, closed %d" % closed
        if listing_errors:
            summary += "; processes could not be listed in %d of %d checks" % (len(listing_errors), checks)
        _log_safe(agent, summary)
    except Exception as exc:
        _log_safe(agent, "startup cleanup failed: %s" % (exc,))
    finally:
        with state.lock:
            state.cleanup_thread = None
    return closed
