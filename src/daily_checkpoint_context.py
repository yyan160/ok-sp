"""普通桌面一键日常的只读取图适配。未连接时不启动客户端、不重连、不切换截图方式。"""
from dataclasses import dataclass
from pathlib import Path

from src.config import GAME_CLASS, GAME_TITLE_RE, host_input_ready
from src.daily_flow.checkpoint_identity import CheckpointIdentity, observe_identity
from src.daily_flow.window_lease import LeaseBusy, acquire_window_lease


@dataclass(frozen=True)
class _Window:
    hwnd: int
    pid: int
    started: float
    size: tuple
    switch: int


def _binding(task, capture):
    import win32api
    import win32gui
    from ok import og
    from src.windows import _capture_bound_game_info, _capture_ready

    dm = getattr(og, 'device_manager', None)
    if (not dm or task.executor.method is not capture or not host_input_ready(dm)
            or not _capture_ready(capture, dm.hwnd_window) or win32api.GetAsyncKeyState(0x79) & 0x8000):
        return None
    hwnd = dm.hwnd_window.hwnd
    if (capture.capture_hwnd != hwnd or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)
            or win32gui.GetClassName(hwnd) != GAME_CLASS or not GAME_TITLE_RE.fullmatch(win32gui.GetWindowText(hwnd))):
        return None
    info = _capture_bound_game_info()
    if not info or Path(info['launcher_root']).name.casefold() != 'silverpalacelaunchercn':
        return None
    return _Window(hwnd, info['pid'], info['create_time'], win32gui.GetClientRect(hwnd)[2:],
                   getattr(dm, '_ok_switch_seq', 0))


def read_bound_identity(task, path, *, create=False, cancelled=None):
    """须在已有租约内调用。只取绑定窗口的新画面，不走会点击模式弹窗的 task.next_frame。"""
    try:
        capture = task.executor.method
        if type(getattr(capture, 'capture_hwnd', None)) is not int or not capture.capture_hwnd:
            return CheckpointIdentity()
    except (AttributeError, RuntimeError):
        return CheckpointIdentity()

    from ok.task.exceptions import FinishedException, TaskDisabledException

    try:
        # 与抽卡记录共用不生成诊断框的 UID 读取接口。#428、#455 均保留这个入口。
        from src.gacha.record_ui import uid

        def binding():
            if cancelled is not None and cancelled():
                return None
            return _binding(task, capture)

        def fresh_frame():
            before = capture.last_frame_time
            frame = capture.get_frame()
            stamp = capture.last_frame_time
            if not stamp > before:
                return None, None
            return frame, stamp

        return observe_identity(
            path, binding=binding, capture=fresh_frame,
            read_uid=lambda frame: uid(frame, task), create=create,
        )
    except (FinishedException, TaskDisabledException):
        raise
    except Exception:
        # 截图、OCR 或本机密钥不可用时仍保存本轮进度。异常原文可能含账号或本机路径。
        return CheckpointIdentity()


def preview_identity(task, path, cancelled):
    """预览不借用其他任务的窗口，不创建密钥，也不触发游戏输入。"""
    try:
        with acquire_window_lease():
            return read_bound_identity(task, path, cancelled=cancelled)
    except LeaseBusy:
        return CheckpointIdentity()
