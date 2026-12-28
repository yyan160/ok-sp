"""子会话的启动记录、命令去重、等待窗口和 F10 交接。

宿主适配器在 child_session_runtime.py 核对窗口和会话，并安排标题进入任务。
"""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from src import child_session_transport as transport
# launch 保留原导入路径，启动记录的读取和认领由标题流程负责。
from src.child_title import launch, refuse_f10

F10_VK = 0x79

WINDOW_TIMEOUT = 600.0   # 发出启动后等游戏窗口的总上限，与本机启动相同
LAUNCH_CHECK = 60.0      # 过了这么久还没有窗口时，开始看启动器是否又回到「开始游戏」
STABLE_SECONDS = 5.0     # 窗口尺寸保持这么久才算就绪，与 OK 相同
RESEND_AFTER = 30.0      # 刚点过「开始游戏」时，新的请求先等它生效，不再点一次
REOPEN_AFTER = 60.0      # 刚打开过启动器时，新的请求先等它出现；超过后才再打开，因为玩家可能关掉了它
ENTRY_JOB = 'child-title-entry'


def _f10_pressed():
    """Host-side emergency stop, also covering RDP view-only input."""
    try:
        import win32api
        return bool(int(win32api.GetAsyncKeyState(F10_VK)) & 0x8000)
    except Exception:
        # If host key state cannot be read, never fake a stop key that is not there.
        return False


class F10Watch:
    """一次开始的 F10 记录：从点「开始」到进入游戏、任务可以运行，中间每一步都由它记住，短按也不会漏掉。

    每个环节用 hold() 占用、release() 归还，后一环节先占用，前一环节才归还，中间没有空档。
    都归还后，只要还有这次开始的任务没轮到，就继续监听，由任务的准备步骤接手；没有任务时关闭。
    """

    def __init__(self, record):
        self.record, self.holders = record, 1
        self._event = threading.Event()
        self._listener, self._closed = _listen_f10(self._event.set), False

    @property
    def pressed(self):
        if not self._closed and _f10_pressed():  # 监听开始前就按住，或监听不可用
            self._event.set()
        return self._event.is_set()

    def hold(self):
        with self.record.guard:
            self.holders += 1
        return self

    def release(self):
        with self.record.guard:
            self.holders -= 1
            self.settle()

    def settle(self):
        """没有环节占用、也没有任务在等时关闭。"""
        with self.record.guard:
            if self.holders or self._closed or self.record.watch is self and _waiting_tasks():
                return
            self._closed = True
            if self.record.watch is self:
                self.record.watch = None
            if self._listener is not None:
                self._listener.stop()

    def stop(self):
        """按过 F10：这次开始要运行的任务都取消，与本机启动相同。

        已经重新点过「开始」时，旧的记录不再影响新的任务。
        """
        from ok import og
        with self.record.guard:
            if self.record.watch is not self:
                return
            controller = getattr(getattr(og, 'app', None), 'start_controller', None)
            if controller is not None:
                controller.cancel_start()  # OK 还没启用的任务
            tab = getattr(getattr(og, 'device_manager', None), '_ok_child_tab', None)
            if tab is not None:  # 连接好以后也不再自动启动游戏
                tab._ok_explicit_task_start = tab._ok_user_connect = False
            for task in _waiting_tasks():
                task.disable()
                if task.paused:
                    task.unpause()  # 否则暂停标记会留到下次开始


def begin(dm):
    """用户点了「开始」。正在进行的开始共用一份记录；已经按过 F10 的先取消，再从头记录。"""
    record = GameStart.of(dm)
    with record.guard:
        old = record.watch
        if old is not None and old.pressed:
            old.stop()
            record.watch = None
            old.settle()
        return join(dm)


def join(dm):
    """占用正在使用的记录，按过 F10 的也一样；没有时新建。用完必须 release()。"""
    record = GameStart.of(dm)
    with record.guard:
        if record.watch is not None:
            return record.watch.hold()
        record.watch = F10Watch(record)
        return record.watch


class RunHandover:
    """任务准备好之后，由它记住 F10，直到任务自己第一次检查停止（第一次取得子会话输入驱动）。

    OK 准备好任务后还可能取一张画面才调用 run()。run() 开始之前按下，由这里取消它和排队的任务；开始之后由任务自己的检查和小窗的快捷键处理。
    任务一直没有取得驱动时，由 OK 收尾时归还。
    """

    def __init__(self, executor, task, f10):
        self.executor, self.task, self.f10 = executor, task, f10.hold()
        self.watching, self.pressed, self.replaced = True, False, task.__dict__.get('run')
        self.started = False
        self.run, task.run = task.run, self.start

    def restore(self):
        if self.task.__dict__.get('run') == self.start:
            if self.replaced is None:
                del self.task.run
            else:
                self.task.run = self.replaced

    def start(self):
        self.restore()
        refuse_f10(self.task, self.f10)
        self.started = True
        self.executor._ok_ready_task = self.task, getattr(self.task, 'start_time', None)
        return self.run()

    def stopped(self):
        """每次取得输入驱动时调用。只看到第一次为止有没有按过，按过就一直算停止；之后由任务自己检查。"""
        if self.watching:
            self.close()
            self.pressed = self.f10.pressed
        return self.pressed

    def close(self):
        self.restore()
        if self.watching:
            self.watching = False
            record = self.f10.record
            with record.guard:
                # 任务运行后的 F10 归它自己：没有别的开始在用时，这份记录不留给排在后面的任务。
                if self.started and self.f10.holders == 1 and record.watch is self.f10:
                    record.watch = None
                self.f10.release()


def settle(dm):
    """有任务被取消或结束：不再有任务在等时关闭监听。"""
    record = getattr(dm, '__dict__', {}).get('_ok_game_start')
    watch = record and record.watch
    if watch:
        watch.settle()


def _waiting_tasks():
    """已启用、还没有准备好运行的普通任务。前一个任务已经在运行时，F10 归它自己处理，排在后面的不算。"""
    from ok import og
    executor = getattr(og, 'executor', None)
    current, ready = getattr(executor, 'current_task', None), getattr(executor, '_ok_ready_task', None)
    if current is not None and ready == (current, getattr(current, 'start_time', None)):
        return []
    return [task for task in getattr(executor, 'onetime_tasks', ()) if task.enabled]


def _listen_f10(pressed):
    """与本机启动相同：只记录 F10 按下，不拦截按键。监听不可用时返回 None，只剩逐次读取。"""
    def watch(message, key):
        if message in (0x100, 0x104) and key.vkCode == F10_VK:
            pressed()
        return False
    try:
        from pynput import keyboard
        listener = keyboard.Listener(win32_event_filter=watch)
        listener.start()
        listener.wait()
        return listener
    except Exception as error:
        _log(f'无法监听 F10，改为逐次读取：{type(error).__name__}')
        return None


class StartStopped(transport.InputNotSent):
    """发送前已经取消、按过 F10 或断开。没有发送。"""


class GameStart:
    """一个设备管理器的启动记录，不随适配器重建丢失。lock 保证手动开始和连接后自动启动不同时进行。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.session, self.sent = None, {}  # 命令 -> 发送时间，只对这个子会话有效
        self.launched = None                # (子会话, 窗口就绪的时间)，等标题进入认领给游戏进程
        self.guard, self.watch = threading.RLock(), None  # 正在使用的 F10 记录

    @classmethod
    def of(cls, dm):
        return cls() if dm is None else dm.__dict__.setdefault('_ok_game_start', cls())

    def remaining(self, session, cmd, seconds):
        """这条命令发出后还要等多久，不用等时为 0。"""
        if self.session != session or cmd not in self.sent:
            return 0
        return max(0, self.sent[cmd] + seconds - time.monotonic())

    def note(self, session, cmd):
        if self.session != session:
            self.session, self.sent = session, {}
        self.sent[cmd] = time.monotonic()

    def forget(self, cmd):
        """确定没有执行。"""
        self.sent.pop(cmd, None)


class StartRequest:
    """一次启动请求。同一条命令最多发送一次；没有收到结果也算已发送。"""

    def __init__(self, record, client, stopped=lambda: False):
        info = client.agent_info() or {}
        self.record, self.client, self.stopped, self.sent = record, client, stopped, set()
        self.identity = SimpleNamespace(agent_pid=info.get('pid'), session=info.get('session'))

    def send(self, cmd, **kwargs):
        """返回 agent 的应答；结果不明时返回 None。确定没有发出时抛出 InputNotSent。"""
        if cmd in self.sent:
            raise transport.InputNotSent('这次启动已经发送过同一条命令，没有重复发送。')
        self.sent.add(cmd)
        try:
            with transport._ready_connection(self.client, self.identity, cmd):  # 等连接时也可能取消，连上后再核对
                if self.stopped():
                    raise StartStopped('启动已停止，没有发送。')
                self.record.note(self.identity.session, cmd)
                reply = transport._send_once(self.client, self.identity, cmd, kwargs)
        except transport.InputUnclear as error:
            _log(f'{cmd} 结果不明，只等待，不重发：{error}')
            return None
        except transport.InputNotSent:
            self.record.forget(cmd)
            raise
        return reply if isinstance(reply, dict) else None


def wait_for_window(client, stopped, timeout=WINDOW_TIMEOUT):
    """等游戏窗口出现并稳定。返回 (是否就绪, 原因)；stopped 为真时原因为空，由它自己提示。

    不按固定的短时限放弃：只要启动器没有回到「开始游戏」，就等到总时限。
    """
    started = checked = time.monotonic()
    size = since = None
    while not stopped():
        now = time.monotonic()
        info = client.try_call('window_info') or {}
        current = (int(info.get('width') or 0), int(info.get('height') or 0))
        if not info.get('exists') or min(current) < 100:
            size = since = None
        elif current != size:
            size, since = current, now
        elif now - since >= STABLE_SECONDS:
            return True, None
        if now - started >= timeout:
            return False, f'已等待 {timeout / 60:.0f} 分钟，仍没有看到游戏窗口'
        if size is None and now - started >= LAUNCH_CHECK and now - checked >= STABLE_SECONDS:
            checked = now
            if (client.try_call('launcher_info') or {}).get('startable'):
                return False, '游戏没有启动成功，启动器又回到了「开始游戏」'
        time.sleep(.5)
    return False, None


def _log(text):
    from ok.util.logger import Logger
    Logger.get_logger(__name__).info(f'子会话启动游戏：{text}')
