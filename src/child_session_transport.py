"""子会话的连接与单次命令。持锁核对 agent 身份，只有松开允许重试。"""
from contextlib import contextmanager


class InputNotSent(RuntimeError):
    """确定没有产生输入：发送前失败，或 agent 以 ``not sent:`` 拒绝。"""


class InputUnclear(RuntimeError):
    """命令已发出，但不知道是否生效。不得重发。"""


class AgentChanged(RuntimeError):
    """当前 agent 不是驱动创建时核验的那一个。session_changed 表示连子会话也换了。"""

    def __init__(self, session_changed):
        super().__init__("子会话已更换，不再操作原来的子会话。" if session_changed
                         else "子会话 agent 已更换，不再操作。")
        self.session_changed = session_changed


_CLIENT_MEMBERS = ("_lock", "_connect", "_sock", "_reader", "_agent", "agent_info", "close")


def _connect_same_agent(client, identity):
    """连接并确认对端仍是 identity 中的 agent 和子会话。须持有 client._lock，随后在同一连接上发送。"""
    client._connect()
    info = client.agent_info() or {}
    pid, session = info.get("pid"), info.get("session")
    if pid is None or session is None or client._agent != (pid, info.get("port")):
        raise RuntimeError("无法确认子会话 agent 身份。")
    if (pid, session) != (identity.agent_pid, identity.session):
        raise AgentChanged(session != identity.session)


def _exchange(client, cmd, kwargs):
    from ok.child_session import protocol
    protocol.send_message(client._sock, dict(kwargs, cmd=cmd))
    return protocol.read_message(client._reader)[0]


def _disconnect(client):
    # 必须断开：迟到的应答不能被当成下一条命令的应答。
    # 先关读取端，否则异常引用着它，套接字要等异常释放后才真正关闭。
    if client._reader is not None:
        client._reader.close()
    client.close()


def _send_once(client, identity, cmd, kwargs):
    """向 identity 对应的 agent 发送一次输入命令并返回应答。

    AgentClient.call 在断线或 15 秒超时后会重发同一命令，而 agent 可能已经执行过；重连时也可能换成另一个
    agent。ok-script 3.0.26 没有不重发的公开接口，这里直接用它的连接；成员缺失时拒绝发送。
    """
    if not all(hasattr(client, name) for name in _CLIENT_MEMBERS):
        raise InputNotSent(f"子会话命令 {cmd} 未发送：当前 ok-script 版本的连接接口不兼容。")
    with client._lock:
        try:
            _connect_same_agent(client, identity)
        except Exception as exc:
            _disconnect(client)
            raise InputNotSent(f"子会话命令 {cmd} 未发送，无法连接 agent: {exc}") from exc
        try:
            return _exchange(client, cmd, kwargs)
        except BaseException as exc:
            _disconnect(client)
            if not isinstance(exc, Exception):
                raise
            raise InputUnclear(f"子会话命令 {cmd} 结果不明，未重发，已停止: {exc}") from exc


@contextmanager
def _ready_connection(client, identity, cmd):
    """占住到 identity 对应 agent 的连接。先等到其他命令结束并连上，调用方再做发送前的最后核对。"""
    if not all(hasattr(client, name) for name in _CLIENT_MEMBERS):
        raise InputNotSent(f"子会话命令 {cmd} 未发送：当前 ok-script 版本的连接接口不兼容。")
    with client._lock:
        try:
            _connect_same_agent(client, identity)
        except Exception as exc:
            _disconnect(client)
            raise InputNotSent(f"子会话命令 {cmd} 未发送，无法连接 agent: {exc}") from exc
        yield


def _send_release(client, identity, cmd, kwargs):
    """松开可以重复发送，断线后重试一次；每次重连都重新确认仍是按下时的 agent。"""
    with client._lock:
        for attempt in (1, 2):
            try:
                _connect_same_agent(client, identity)
                return _exchange(client, cmd, kwargs)
            except BaseException as exc:
                _disconnect(client)
                if attempt == 2 or not isinstance(exc, (OSError, ValueError)):
                    raise
