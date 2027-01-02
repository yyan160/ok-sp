"""只从已核验的官方入口启动。不直接执行游戏客户端或读取进程命令行。"""
from dataclasses import dataclass, replace
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import time
from unicodedata import normalize

from src.launcher_readonly import (
    EPIC_GAME_DIR, EPIC_ROOT, GLOBAL_GAMES, GLOBAL_ROOT, LAUNCHER_EXES, LAUNCHER_TITLE,
    global_install as _global_install, launcher_button_center, launcher_button_status,
)
from src.config import GAME_EXE

logger = logging.getLogger(__name__)

TAPTAP_URL = ('taptap://taptap.com/app?app_id=754910&auto_launch=true'
              '&ch_src=desktop---&game_type=pc&platform=pc')
EPIC_APP_ID = '2a4ea9858dfc4c838604d7539c0f468a'
EPIC_UNINSTALL_KEY = 'EpicGames-' + EPIC_APP_ID
EPIC_URL = ('com.epicgames.launcher://apps/'
            '4d49afde9c7542fbb755b3747005bcdc%3A30c1a830cd2f4f3398bb4d4649f09267%3A'
            + EPIC_APP_ID + '?action=launch&silent=true')

PLAY_LABEL, PLAY_CLASS = '开始游戏', 'GameStatusButton'
# 显卡驱动过旧时，启动器在点「开始游戏」之后弹出「设备配置提示」，两个按钮就是这两个名称（#1000）。
IGNORE_LABEL, UPDATE_LABEL = '忽略', '前往更新'
DRIVER_WORDS = '设备配置提示', '驱动'  # 别的提示可能也有这两个按钮，同一个弹窗里还要看得见带其中一个词的文字
NOTICE_LEVELS = 12  # 从按钮往上最多找这么多级
GLOBAL_EXE = GLOBAL_ROOT + '.exe'
GLOBAL_TITLE = '白银之城Global'
CLOSE_LAUNCHER_SWITCH = '游戏关闭后关闭启动器'
_NO_LAUNCHER = '未找到可核验的官方启动入口。请先从官方启动器进入游戏一次，助手会连接现有窗口。'
_CN_ROOT = 'silverpalacelaunchercn'
_CN_EXE = _CN_ROOT + '.exe'
_CN_MONITOR_EXE = 'silverpalacemonitorcn.exe'
_GLOBAL_MONITOR_EXE = 'silverpalacemonitorglobal.exe'
_LAUNCHER_WEB_HELPER_EXE = 'epicwebhelper.exe'
_LAUNCHER_MAIN_EXES = frozenset({_CN_EXE, GLOBAL_EXE, 'launcher.exe'})
_LAUNCHER_HELPER_EXES = frozenset({_CN_MONITOR_EXE, _GLOBAL_MONITOR_EXE, _LAUNCHER_WEB_HELPER_EXE})
_CREATE_TIME_TOLERANCE = 1e-4
# Qt 主窗口类名含 Qt 版本号，独立版实测为 Qt693QWindowOwnDCIcon。菜单、提示等小窗口不带 Icon。
LAUNCHER_CLASS_RE = re.compile(r'Qt\d+QWindow\w*Icon')
_LAUNCHER_MIN_SIZE = (400, 250)
_OCR_MIN_SCORE = 0.75
_OCR_BOTTOM_RATIO = 0.50
_MAX_ACTIVATE_ATTEMPTS = 4
_ACTIVATE_WAIT = 0.25
_CURSOR_TOLERANCE_PX = 8
_OCR_FALLBACK_STATES = frozenset({'no_button', 'no_invoke', 'unread_ui'})
# 启动器下半区其他文字含这些词或进度时，说明还不能开始游戏，OCR 兜底不点「开始游戏」。
_OCR_BLOCKING_TOKENS = (
    '更新', '下载', '修复', '校验', '安装', '解压', '登录', '登陆', '维护', '暂停', '重试',
    '运行中', '启动中', '认证', '协议', '获取资源',
    'update', 'download', 'repair', 'login', 'install', 'verify', 'pause',
)
_OCR_PROGRESS_RE = re.compile(r'%|\d+(?:\.\d+)?[mg]b')
_OCR_ALLOWED_TEXTS = frozenset({'更新日志'})
_PLAY_OCR_RE = re.compile('[▶►▷▸▹]?' + PLAY_LABEL)


def _norm_launcher_label(text):
    """NFKC、去零宽字符和空白，只用于精确比较。"""
    return ''.join(re.sub(r'[\u200b-\u200d\ufeff]', '', normalize('NFKC', str(text or ''))).split())


def _is_ocr_blocking_action(norm):
    low = norm.casefold()
    return low not in _OCR_ALLOWED_TEXTS and (
        any(token in low for token in _OCR_BLOCKING_TOKENS) or _OCR_PROGRESS_RE.search(low) is not None)


def validate_shortcut(path):
    # 仅借桌面快捷方式确认用户使用该渠道，绝不执行文件中读取到的路径或参数。
    try:
        if not path.is_file() or path.stat().st_size > 4096:
            return False
        data = path.read_bytes()
    except OSError:  # 文件在检查与读取之间被删或被占用
        return False
    try:
        text = data.decode('utf-16' if data[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig')
    except UnicodeDecodeError:
        return False
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    sections = [s for s in lines if s.startswith('[')]
    urls = [s for s in lines if s.partition('=')[0].strip().lower() == 'url']
    return (lines[:1] == sections == ['[InternetShortcut]']
            and urls == ['URL=' + TAPTAP_URL])


def _game_folder(game_path):
    if not game_path:
        return None
    try:
        game = Path(game_path).resolve(strict=True)
        tail = ('silverpalace', 'binaries', 'win64', GAME_EXE.casefold())
        parts = tuple(p.casefold() for p in game.parts[-(len(tail) + 1):])
        if (not game.is_file() or len(parts) != len(tail) + 1
                or parts[0] not in ('silver palace', EPIC_GAME_DIR) or parts[1:] != tail):
            return None
        return game.parents[len(tail) - 1]
    except (OSError, RuntimeError, ValueError):
        return None


def _launcher_at(root):
    try:
        launcher = root / 'Launcher.exe'
        if launcher.is_file() and launcher.resolve(strict=True) == launcher:
            return launcher
    except (OSError, RuntimeError, ValueError):
        return None


def native_launcher(game_path):
    """只接受已保存的官方独立版或 Epic 版客户端标准目录旁的 Launcher.exe。"""
    folder = _game_folder(game_path)
    if not folder:
        return None
    if (folder.name.casefold() == EPIC_GAME_DIR
            and folder.parent.name.casefold() == 'game'
            and folder.parent.parent.name.casefold() == 'epic'
            and folder.parent.parent.parent.name.casefold() == EPIC_ROOT):
        return _launcher_at(folder.parent.parent)
    if folder.name.casefold() == 'silver palace' and folder.parent.name.casefold() == (
            GLOBAL_ROOT if _global_install(game_path) else _CN_ROOT):
        return _launcher_at(folder.parent)
    return None


def _monitors_game(launcher, folder):
    """只用最近一次记录的扫描目录判断归属，不输出文件内容。"""
    try:
        files = launcher.parent.glob('[0-9]*/hesdk_monitor_meta.json')
        latest = max(files, key=lambda p: p.stat().st_mtime_ns)
        limit = 64 * 1024
        with latest.open('rb') as stream:
            data = stream.read(limit + 1)
        scan = json.loads(data)['scan_dir'] if len(data) <= limit else None
        return isinstance(scan, str) and _path_in_root(scan, folder)
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return False


def _registered_launcher(game_path):
    folder = _game_folder(game_path)
    if game_path and (not folder or '754910' in folder.parts or '754910' in Path(game_path).parts):
        return None
    try:
        import winreg
    except ImportError:
        return None

    uninstall = r'Software\Microsoft\Windows\CurrentVersion\Uninstall'
    candidates = set()
    registered = set()
    parts = {p.casefold() for p in (*folder.parts, *Path(game_path).parts)} if folder else set()
    if folder is None:
        entries = (
            ('SilverPalaceLauncherCN', _CN_ROOT, '', (GLOBAL_ROOT, EPIC_ROOT)),
            ('SilverPalaceLauncherGlobal', GLOBAL_ROOT, '', (_CN_ROOT, EPIC_ROOT)),
            (EPIC_UNINSTALL_KEY, EPIC_ROOT, 'epic', (_CN_ROOT, GLOBAL_ROOT)),
        )
    else:
        is_epic = folder.name.casefold() == EPIC_GAME_DIR or EPIC_ROOT in parts
        entries = (
            ((EPIC_UNINSTALL_KEY, EPIC_ROOT, 'epic', (_CN_ROOT, GLOBAL_ROOT)),)
            if is_epic else (
                ('SilverPalaceLauncherCN', _CN_ROOT, '', (GLOBAL_ROOT, GLOBAL_GAMES, EPIC_ROOT)),
                ('SilverPalaceLauncherGlobal', GLOBAL_ROOT, '', (_CN_ROOT, EPIC_ROOT)),
            )
        )
    for key_name, root_name, subdir, others in entries:
        if any(other in parts for other in others):
            continue
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
                try:
                    with winreg.OpenKey(hive, uninstall + '\\' + key_name, 0, winreg.KEY_READ | view) as key:
                        root = Path(winreg.QueryValueEx(key, 'InstallLocation')[0])
                    launcher_dir = root / subdir if subdir else root
                    if root.name.casefold() != root_name or not (launcher := _launcher_at(launcher_dir)):
                        continue
                    if not folder:
                        # 游戏可以单独装在别处。不能因为另一服用了自选目录，就默认启动标准目录的服。
                        registered.add(launcher)
                        # 首次连接只认同目录的完整标准安装，仍由 request_start 验证签名。
                        if subdir == 'epic':
                            game = (root / 'epic' / 'Game' / EPIC_GAME_DIR / 'SilverPalace'
                                    / 'Binaries' / 'Win64' / GAME_EXE)
                        else:
                            game = (root / 'Silver Palace' / 'SilverPalace'
                                    / 'Binaries' / 'Win64' / GAME_EXE)
                        if native_launcher(game) != launcher:
                            continue
                    candidates.add(launcher)
                except (OSError, TypeError, ValueError):
                    continue
    if not folder and len(registered) > 1:
        raise RuntimeError('发现多个官方安装，请先打开要玩的区服，进入游戏后再点运行。')
    if len(candidates) > 1:
        candidates = {path for path in candidates if _monitors_game(path, folder)}
        if len(candidates) != 1:
            raise RuntimeError(_NO_LAUNCHER)
    return next(iter(candidates), None)


def check_launch_install(saved, actual, *, exact=False):
    """冷启动期间 OK 会刷新设备路径，用启动前的记录防止串服。"""
    if saved and (exact or _global_install(saved) or _global_install(actual)):
        if not actual or os.path.normpath(saved).casefold() != os.path.normpath(actual).casefold():
            raise RuntimeError('游戏窗口与启动前的安装目录不符，已取消启动。请确认客户端后重新连接。')


def _epic_install(game_path):
    if not game_path:
        return False
    parts = {p.casefold() for p in Path(game_path).parts}
    if EPIC_ROOT in parts or EPIC_GAME_DIR in parts:
        return True
    folder = _game_folder(game_path)
    return bool(folder and (folder.name.casefold() == EPIC_GAME_DIR
                            or EPIC_ROOT in {p.casefold() for p in folder.parts}))


def _in_global_games(game_path):
    return GLOBAL_GAMES in {p.casefold() for p in Path(game_path).parts}


def _epic_launcher(path):
    if path.name.casefold() == GLOBAL_EXE:
        return (path.parent.parent.name.casefold() == 'epic'
                and path.parent.parent.parent.name.casefold() == EPIC_ROOT
                and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', path.parent.name) is not None)
    return (path.name.casefold() == 'launcher.exe'
            and path.parent.name.casefold() == 'epic'
            and path.parent.parent.name.casefold() == EPIC_ROOT)


def _global_launcher(path):
    if _epic_launcher(path):
        return True
    if path.name.casefold() == GLOBAL_EXE:
        return (path.parent.parent.name.casefold() == GLOBAL_ROOT
                and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', path.parent.name) is not None)
    return path.name.casefold() == 'launcher.exe' and path.parent.name.casefold() == GLOBAL_ROOT


def trusted_native_launcher(launcher):
    """让 Windows 校验 Authenticode，并核对已确认的发行者。没能完成核验（超时、命令出错）时返回 None。"""
    if _epic_launcher(launcher):
        identity = (
            r"$s.SignerCertificate.Subject -match '^CN=ELEMENTA GAMES PTE\. LTD\.,.* SERIALNUMBER=202027011D(,|$)' "
            " -and $file.VersionInfo.ProductName -eq 'SilverPalaceEpic Launcher' "
            "-and $file.VersionInfo.OriginalFilename -eq $file.Name"
        )
    elif _global_launcher(launcher):
        identity = (
            r"$s.SignerCertificate.Subject -match '^CN=ELEMENTA GAMES PTE\. LTD\.,.* SERIALNUMBER=202027011D(,|$)' "
            " -and $file.VersionInfo.ProductName -eq 'SilverPalaceGlobal Launcher' "
            "-and $file.VersionInfo.OriginalFilename -eq $file.Name"
        )
    elif launcher.name.casefold() == GLOBAL_EXE:
        return False
    else:
        identity = "$s.SignerCertificate.Subject -match '^CN=上海乐元素世界科技有限公司(,|$)'"
    script = (
        "try { $file = Get-Item -LiteralPath $env:OKSP_LAUNCHER_TO_VERIFY -ErrorAction Stop; "
        "$s = Get-AuthenticodeSignature -LiteralPath $file.FullName -ErrorAction Stop; "
        f"if ($s.Status -eq 'Valid' -and {identity}) {{ exit 0 }}; exit 1 }} catch {{ exit 2 }}"
    )
    powershell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    # 仅清理子进程的模块搜索路径；PowerShell 7 的模块不能交给系统 Windows PowerShell。
    environment = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
    environment['OKSP_LAUNCHER_TO_VERIFY'] = str(launcher)
    try:
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
            env=environment,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=8, check=False,
        )
        return {0: True, 1: False}.get(result.returncode)
    except (OSError, subprocess.TimeoutExpired):
        return None


def request_start(desktop, processes, open_url, *, game_path=None, open_launcher=None, play=None):
    """仅请求一次正常启动。已有客户端或启动器时，不再启动第二个。"""
    for proc in processes:
        name = (proc.info.get('name') or '').casefold()
        if name == GAME_EXE.casefold():
            return '检测到游戏进程，等待游戏窗口。'
        if name in ('silverpalacelaunchercn.exe', GLOBAL_EXE):
            return '官方启动器已在运行。请在启动器完成启动、登录或更新。'
        if name == 'launcher.exe':
            try:
                path = (proc.exe() or '').replace('\\', '/').casefold()
            except Exception:
                # psutil.NoSuchProcess / AccessDenied 都可能发生；不依赖 psutil 类型，无法核对时按启动器已运行处理。
                path = ''
            if not path or path.endswith(('/pc games/754910/taptap/launcher.exe',
                                          '/silverpalacelaunchercn/launcher.exe',
                                          f'/{GLOBAL_ROOT}/launcher.exe',
                                          f'/{EPIC_ROOT}/epic/launcher.exe')):
                return '启动器已在运行。请在启动器完成启动、登录或更新。'
    launcher = native_launcher(game_path) if open_launcher else None
    if open_launcher and launcher is None and (game_path or not desktop
            or not validate_shortcut(Path(desktop) / '白银之城.url')):
        launcher = _registered_launcher(game_path)
        if play:
            play.registered_launcher = launcher
    if launcher is not None:
        trusted = trusted_native_launcher(launcher)
        if trusted is None:
            raise RuntimeError('没能完成白银之城官方启动器的签名核验，未启动。请稍后重试，或从官方入口打开游戏。')
        if not trusted:
            raise RuntimeError('无法核验白银之城官方启动器的签名，未启动。请从官方入口打开游戏后重试。')
        if _epic_launcher(launcher):
            if not open_url(EPIC_URL):
                raise RuntimeError('Epic 客户端未接受启动请求，请从官方入口打开游戏后重试。')
            return '已向 Epic 客户端发送启动请求。登录或更新请在官方窗口完成。'
        if not open_launcher(launcher):
            raise RuntimeError('Windows 未接受启动器请求，请从官方入口打开游戏后重试。')
        return '已请求打开白银之城官方启动器。登录或更新请在启动器处理。'
    if _global_install(game_path):
        raise RuntimeError('无法核对国际服安装目录，未启动。请从国际服官方启动器打开游戏后重试。')
    if not desktop or not validate_shortcut(Path(desktop) / '白银之城.url'):
        raise RuntimeError(_NO_LAUNCHER)
    if not open_url(TAPTAP_URL):
        raise RuntimeError('TapTap 未接受启动请求，请从官方入口打开游戏后重试。')
    return '已向 TapTap 发送启动请求。登录或更新请在官方窗口完成。'


@dataclass(frozen=True)
class LauncherWindow:
    hwnd: int
    pid: int
    started: float
    exe: Path
    stamp: tuple[int, int, int]
    owned: bool = False  # 有所有者的窗口是弹窗，不能当主窗口
    titled: bool = True  # 标题含「白银之城」。同一发行者的其他游戏签名和文件名都可能相同


def _launcher_windows(*, include_hidden=False):
    """枚举启动器窗口，不依赖保存的路径。只核对窗口类和进程文件名，标题和签名由调用方判断。

    返回 (窗口列表, 是否有标题相符但读不到进程的窗口)。无标题的窗口是阴影、托盘等辅助窗口，不计。"""
    import psutil
    import pywintypes
    import win32gui
    import win32process

    found, unreadable = [], []

    def collect(hwnd, _):
        title = ''
        try:
            visible = bool(win32gui.IsWindowVisible(hwnd))
            if not visible and not include_hidden:
                return True
            if not LAUNCHER_CLASS_RE.fullmatch(win32gui.GetClassName(hwnd)):
                return True
            if not visible:
                left, top, right, bottom = win32gui.GetWindowRect(hwnd)
                if (right - left) < _LAUNCHER_MIN_SIZE[0] or (bottom - top) < _LAUNCHER_MIN_SIZE[1]:
                    return True
            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            process = psutil.Process(pid)
            exe = Path(process.exe()).resolve(strict=True)
            if exe.name.casefold() not in LAUNCHER_EXES:
                return True
            titled = (title == GLOBAL_TITLE if exe.name.casefold() == GLOBAL_EXE or _global_launcher(exe)
                      else LAUNCHER_TITLE in title)
            stat = exe.stat()
            found.append(LauncherWindow(hwnd, pid, process.create_time(), exe,
                                        (stat.st_ino, stat.st_size, stat.st_mtime_ns),
                                        bool(win32gui.GetWindow(hwnd, 4)), titled))
        except (OSError, ValueError, RuntimeError, AttributeError, psutil.Error, pywintypes.error):
            if LAUNCHER_TITLE in title:
                unreadable.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    return found, bool(unreadable)


def foreground_process():
    """现在在最前面的是哪个程序，只取文件名，用来查是谁抢了焦点。不读窗口标题。读不出时返回 None。"""
    try:
        import psutil
        import win32gui
        import win32process
        return psutil.Process(win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]).name() or None
    except Exception:
        return None


def focus_window(hwnd, *, restore=False):
    """尝试将指定窗口置顶并切到前台；遇 Windows 前台锁时以 AttachThreadInput 回退一次。"""
    import pywintypes
    import win32api
    import win32con
    import win32gui
    import win32process

    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except pywintypes.error:
        fg = win32gui.GetForegroundWindow()
        cur_tid = win32api.GetCurrentThreadId()
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        tgt_tid = win32process.GetWindowThreadProcessId(hwnd)[0]
        attached_fg = False
        attached_tgt = False
        try:
            if fg_tid and fg_tid != cur_tid:
                win32process.AttachThreadInput(cur_tid, fg_tid, True)
                attached_fg = True
            if tgt_tid and tgt_tid != cur_tid:
                win32process.AttachThreadInput(cur_tid, tgt_tid, True)
                attached_tgt = True
            win32gui.BringWindowToTop(hwnd)
            if restore:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE if win32gui.IsIconic(hwnd) else win32con.SW_SHOW)
            win32gui.SetForegroundWindow(hwnd)
        except pywintypes.error:
            pass
        finally:
            if attached_tgt:
                try:
                    win32process.AttachThreadInput(cur_tid, tgt_tid, False)
                except pywintypes.error:
                    pass
            if attached_fg:
                try:
                    win32process.AttachThreadInput(cur_tid, fg_tid, False)
                except pywintypes.error:
                    pass
    return win32gui.GetForegroundWindow() == hwnd


def _activate_launcher_window(target):
    """尝试还原并前置已核验的官方启动器窗口。返回 'foreground' / 'shown' / 'reopen' / None。"""
    import pywintypes
    import win32con
    import win32gui

    hwnd = target.hwnd
    try:
        if not hasattr(win32gui, 'ShowWindow') or not hasattr(win32gui, 'SetForegroundWindow'):
            return None
        if not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        else:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        if not win32gui.IsWindowVisible(hwnd):
            return 'reopen'
        if win32gui.GetForegroundWindow() == hwnd:
            return 'foreground'
        return 'foreground' if focus_window(hwnd, restore=True) else 'shown'
    except (AttributeError, OSError, pywintypes.error):
        return None


def _capture_launcher_rect(hwnd):
    """截取前台启动器窗口画面（BGR ndarray）和屏幕外框。"""
    import numpy as np
    from PIL import ImageGrab
    import pywintypes
    import win32gui

    try:
        if (not hwnd or not win32gui.IsWindow(hwnd)
                or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd)):
            return None
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if (right - left) < _LAUNCHER_MIN_SIZE[0] or (bottom - top) < _LAUNCHER_MIN_SIZE[1]:
            return None
        image = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
        rgb = np.asarray(image)
        if rgb.ndim != 3 or rgb.shape[2] < 3:
            return None
        bgr = rgb[:, :, :3][:, :, ::-1].copy()
        return bgr, (left, top, right, bottom)
    except (AttributeError, OSError, ValueError, RuntimeError, pywintypes.error):
        return None


def _get_ocr_lib(*, allow_init=False):
    try:
        from ok import og
        executor = getattr(og, 'executor', None)
        if executor is None:
            return None
        loaded = getattr(executor, '_ocr_lib', None)
        if isinstance(loaded, dict) and 'default' in loaded:
            return loaded['default']
        if allow_init:
            return executor.ocr_lib('default')
        return None
    except Exception:
        return None


def _extract_play_box(detections, width, height, *, y_offset=0):
    """从 OCR 检测框中定位下半区唯一的「开始游戏」按钮中心（图像坐标）。

    返回 (中心, 未定位的原因)。原因会写进日志，只含数量和置信度，不带读到的其他文字（可能有账号信息）。"""
    matches = []
    scores = []
    blocked_action = False
    for item in detections or ():
        if not item or len(item) < 2:
            continue
        points, rec = item[0], item[1]
        if not points or not rec or len(rec) < 2:
            continue
        text, score = rec[0], rec[1]
        if not isinstance(text, str):
            continue
        try:
            score = float(score)
            if any(len(pt) < 2 for pt in points):
                continue
            xs = [float(pt[0]) for pt in points]
            ys = [float(pt[1]) + y_offset for pt in points]
        except (TypeError, ValueError):
            continue
        cx = sum(xs) / len(xs)
        cy = sum(ys) / len(ys)
        if not (0 <= cx < width and height * _OCR_BOTTOM_RATIO <= cy < height):
            continue
        norm = _norm_launcher_label(text)
        if _PLAY_OCR_RE.fullmatch(norm):
            scores.append(round(score, 2))
            if score >= _OCR_MIN_SCORE:
                matches.append((cx, cy))
        elif _is_ocr_blocking_action(norm):
            blocked_action = True
    if blocked_action:
        return None, '检测到非启动状态按钮'
    if len(matches) != 1:
        return None, f'读到 {len(scores)} 处，置信度 {scores}' if scores else '没有读到'
    return matches[0], None


def _ocr_find_play_point(target, *, allow_init=False):
    """返回 (屏幕坐标, 截图时的窗口矩形, 未定位的原因)。坐标只在窗口仍是这个矩形时有效。"""
    captured = _capture_launcher_rect(target.hwnd)
    if captured is None:
        return None, None, None
    frame, rect = captured
    left, top, right, bottom = rect
    ocr_lib = _get_ocr_lib(allow_init=allow_init)
    if ocr_lib is None:
        return None, rect, 'ocr_not_ready'
    img_h, img_w = frame.shape[:2]
    y_offset = int(img_h * _OCR_BOTTOM_RATIO)
    crop = frame[y_offset:, :]
    result = ocr_lib.ocr(crop)
    detections = result[0] if result else []
    center, reason = _extract_play_box(detections, img_w, img_h, y_offset=y_offset)
    if center is None:
        return None, rect, reason
    rect_w, rect_h = right - left, bottom - top
    sx = left + round(center[0] * rect_w / img_w)
    sy = top + round(center[1] * rect_h / img_h)
    return (sx, sy), rect, None


def _window_rect(hwnd):
    import pywintypes
    import win32gui

    try:
        return win32gui.GetWindowRect(hwnd)
    except (AttributeError, OSError, pywintypes.error):
        return None


def _point_belongs_to_window(hwnd, point, pid=None):
    import pywintypes
    import win32gui
    import win32process

    try:
        hit = win32gui.WindowFromPoint(point)
        if not hit or win32gui.GetAncestor(hit, 2) != hwnd:
            return False
        if pid is not None and win32process.GetWindowThreadProcessId(hit)[1] != pid:
            return False
        return True
    except (AttributeError, OSError, pywintypes.error):
        return False


def _user_input_busy():
    try:
        import win32api
        # 鼠标按下或 Esc / F10 按下时不抢焦点或鼠标
        return any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (1, 2, 4, 27, 0x79))
    except Exception:
        return True  # 无法确认玩家是否正在操作，暂不抢焦点或点击。


def _click_screen_point(hwnd, point, *, rect, pid=None):
    """在识别出的位置点一次。rect 是识别时的窗口矩形，移动光标前和按下前都要与现在相同，否则返回 False 重新识别。"""
    import win32api
    import win32con
    import win32gui

    if _user_input_busy():
        logger.info('跳过点击: 鼠标按键或 Esc/F10 按下，或无法读取按键状态')
        return False
    if win32gui.GetForegroundWindow() != hwnd:
        logger.info('跳过点击: 启动器不在前台')
        return False
    if not _point_belongs_to_window(hwnd, point, pid):
        logger.info(f'跳过点击: 目标点 {point} 被其他窗口遮挡')
        return False
    if _window_rect(hwnd) != rect:
        logger.info('跳过点击: 识别期间启动器移动或改变了大小')
        return False
    win32api.SetCursorPos(point)
    time.sleep(0.02)
    if _user_input_busy():
        logger.info('跳过点击: 移动后鼠标按键或 Esc/F10 按下，或无法读取按键状态')
        return False
    if win32gui.GetForegroundWindow() != hwnd:
        logger.info('跳过点击: 移动后启动器失去前台焦点')
        return False
    cur = win32gui.GetCursorPos()
    if (abs(cur[0] - point[0]) > _CURSOR_TOLERANCE_PX
            or abs(cur[1] - point[1]) > _CURSOR_TOLERANCE_PX):
        logger.info(f'跳过点击: 光标偏移 cur={cur} target={point}')
        return False
    if not _point_belongs_to_window(hwnd, cur, pid):
        logger.info(f'跳过点击: 落点 {cur} 被其他窗口遮挡')
        return False
    if _window_rect(hwnd) != rect:
        logger.info('跳过点击: 按下前启动器移动或改变了大小')
        return False
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    try:
        time.sleep(0.03)
    finally:
        win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    return True


def _game_process_present():
    import psutil
    return any((p.info.get('name') or '').casefold() == GAME_EXE.casefold()
               for p in psutil.process_iter(['name']))


def close_launcher_enabled(og=None):
    """读取「高级 → 游戏关闭后关闭启动器」，默认关闭。"""
    if og is None:
        return False
    global_config = getattr(og, 'global_config', None)
    if global_config is None:
        return False
    return global_config.get_config('高级').get(CLOSE_LAUNCHER_SWITCH, False) is True


def _norm_path(path):
    """规范化 Windows/POSIX 路径用于目录边界核对；空或相对路径返回空串。"""
    import posixpath
    if not path:
        return ''
    text = str(path).strip().replace('\\', '/')
    if not text:
        return ''
    # 拒绝相对路径，防止用 .. 或相对路径绕过根目录核对
    if not (text.startswith('//') or text.startswith('/') or (len(text) >= 3 and text[1:3] == ':/')):
        return ''
    prefix = '//' if text.startswith('//') else ''
    body = text[2:] if prefix else text
    norm = posixpath.normpath(body)
    if norm in ('.', '..', ''):
        return ''
    return (prefix + norm).rstrip('/').casefold()


def _path_in_root(exe_path, launcher_root):
    norm_exe = _norm_path(exe_path)
    norm_root = _norm_path(launcher_root)
    if not norm_exe or not norm_root:
        return False
    return norm_exe.startswith(norm_root + '/')


def _launcher_root_from_game(game_path):
    launcher = native_launcher(game_path)
    if launcher is None:
        return ''
    return _norm_path(launcher.parent)


def _valid_session_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_create_time(value):
    import math
    if value is None or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError):
        return False


def _same_create_time(left, right):
    if not _valid_create_time(left) or not _valid_create_time(right):
        return False
    return abs(float(left) - float(right)) <= _CREATE_TIME_TOLERANCE


def _default_session_of(pid):
    try:
        from src.child_session_guard import _default_session_of as query_session
        session = query_session(int(pid))
        return session if _valid_session_id(session) else None
    except Exception:
        return None


def _read_proc_exe(proc, info=None):
    exe_path = (info or {}).get('exe') or ''
    if exe_path:
        return exe_path
    try:
        return proc.exe() or ''
    except Exception:
        return ''


def _read_proc_create_time(proc, info=None):
    value = (info or {}).get('create_time')
    if value is not None:
        return float(value) if _valid_create_time(value) else None
    try:
        value = proc.create_time()
        return float(value) if _valid_create_time(value) else None
    except Exception:
        return None


def _in_own_process_tree(proc, self_pid, error_types):
    if self_pid is None:
        return False
    try:
        pid = (getattr(proc, 'info', None) or {}).get('pid', getattr(proc, 'pid', None))
        if pid == self_pid:
            return True
        parents_fn = getattr(proc, 'parents', None)
        if not callable(parents_fn):
            return False
        if any(getattr(parent, 'pid', None) == self_pid for parent in parents_fn()):
            return True
        return False
    except error_types:
        # 无法确认不属于自身进程树时按跳过处理
        return True


def _is_official_launcher_process(name, exe_path='', *, launcher_root=''):
    """仅按已绑定的安装根目录识别启动器进程：1 主进程，2 辅助进程，0 不匹配。"""
    low_name = (name or '').strip().casefold()
    if not launcher_root or not exe_path or not _path_in_root(exe_path, launcher_root):
        return 0
    if low_name in _LAUNCHER_MAIN_EXES:
        return 1
    if low_name in _LAUNCHER_HELPER_EXES:
        return 2
    return 0


def inspect_game_processes(*, game_path=None, target_session=None, bound_game=None,
                           process_iter=None, session_of=None):
    """检查同会话、同安装目录下是否有游戏进程。

    返回 (has_dying_bound, has_other_or_unknown)。无法确认归属时置 has_other_or_unknown=True。
    """
    if process_iter is None:
        import psutil
        process_iter = lambda: psutil.process_iter(['pid', 'name', 'exe', 'create_time'])
        error_types = (psutil.Error, OSError)
    else:
        error_types = (OSError, RuntimeError)
    if session_of is None:
        session_of = _default_session_of
    norm_game = _norm_path(game_path)
    bound_pid = (bound_game or {}).get('pid')
    bound_ctime = (bound_game or {}).get('create_time')
    has_bound_identity = (isinstance(bound_pid, int) and not isinstance(bound_pid, bool)
                          and _valid_create_time(bound_ctime))
    has_dying = False
    has_other = False
    for proc in process_iter():
        try:
            info = getattr(proc, 'info', None) or {}
            name = (info.get('name') or '').strip().casefold()
            if name != GAME_EXE.casefold():
                continue
            pid = info.get('pid', getattr(proc, 'pid', None))
            if not isinstance(pid, int) or isinstance(pid, bool):
                has_other = True
                continue
            proc_session = session_of(pid)
            if not _valid_session_id(proc_session):
                # 无法确认会话归属：保守视为可能冲突
                has_other = True
                continue
            if _valid_session_id(target_session) and proc_session != target_session:
                continue
            exe_path = _norm_path(_read_proc_exe(proc, info))
            if not exe_path:
                # 同会话但读不到路径：无法排除同安装新局
                has_other = True
                continue
            if norm_game and exe_path != norm_game:
                continue
            proc_ctime = _read_proc_create_time(proc, info)
            if has_bound_identity and pid == bound_pid and _same_create_time(proc_ctime, bound_ctime):
                has_dying = True
                continue
            has_other = True
        except error_types:
            has_other = True
    return has_dying, has_other


def _make_process_provider(process_iter):
    if process_iter is None:
        import psutil
        return lambda: psutil.process_iter(['pid', 'name', 'exe', 'create_time']), (psutil.Error, OSError)
    return process_iter, (OSError, RuntimeError)


def kill_official_launchers(*, game_path=None, launcher_root=None, target_session=None, bound_game=None,
                            process_iter=None, session_of=None, self_pid=None, cancelled=None,
                            include_started=False):
    """仅强制结束与已绑定安装路径及会话归属一致的官方启动器进程；归属不明则跳过。"""
    is_cancelled = (lambda: False) if cancelled is None else cancelled
    if is_cancelled():
        return []
    provider, error_types = _make_process_provider(process_iter)
    if session_of is None:
        session_of = _default_session_of
    if self_pid is None:
        self_pid = os.getpid()
    if bound_game:
        game_path = game_path or bound_game.get('game_path')
        launcher_root = launcher_root or bound_game.get('launcher_root')
        if target_session is None:
            target_session = bound_game.get('session_id')
    root = _norm_path(launcher_root) if launcher_root else _launcher_root_from_game(game_path)
    if not root:
        return []
    if target_session is None:
        target_session = session_of(self_pid)
    if not _valid_session_id(target_session):
        return []
    if not _norm_path(game_path):
        return []
    try:
        snapshot = list(provider())
    except error_types:
        return []
    _, has_other = inspect_game_processes(
        game_path=game_path,
        target_session=target_session,
        bound_game=bound_game,
        process_iter=lambda: snapshot,
        session_of=session_of,
    )
    if has_other or is_cancelled():
        return []
    targets = []
    for proc in snapshot:
        try:
            info = getattr(proc, 'info', None) or {}
            pid = info.get('pid', getattr(proc, 'pid', None))
            if not isinstance(pid, int) or isinstance(pid, bool) or pid == self_pid:
                continue
            name = info.get('name') or ''
            low_name = name.strip().casefold()
            if low_name not in _LAUNCHER_MAIN_EXES and low_name not in _LAUNCHER_HELPER_EXES:
                continue
            if not include_started and _in_own_process_tree(proc, self_pid, error_types):
                continue
            proc_session = session_of(pid)
            if not _valid_session_id(proc_session) or proc_session != target_session:
                continue
            exe_path = _read_proc_exe(proc, info)
            norm_exe = _norm_path(exe_path)
            if not norm_exe:
                continue
            priority = _is_official_launcher_process(name, norm_exe, launcher_root=root)
            if not priority:
                continue
            ctime = _read_proc_create_time(proc, info)
            if ctime is None:
                continue
            targets.append((priority, pid, name, proc, norm_exe, proc_session, ctime))
        except error_types:
            continue
    targets.sort(key=lambda item: (item[0], item[1]))
    killed = []
    for _, pid, name, proc, norm_exe, proc_session, ctime in targets:
        if is_cancelled():
            break
        try:
            # 强杀前复核会话、路径和创建时间，避免 PID 复用或新局切换误杀
            cur_session = session_of(pid)
            cur_exe = _norm_path(_read_proc_exe(proc))
            cur_ctime = _read_proc_create_time(proc)
            if (cur_session != proc_session or cur_exe != norm_exe
                    or not _same_create_time(cur_ctime, ctime)):
                continue
            if is_cancelled():
                break
            proc.kill()
            killed.append((pid, name))
            logger.info(f'已强制关闭官方启动器进程: {name} (pid={pid})')
        except error_types as exc:
            logger.warning(f'强制关闭官方启动器进程失败: {name} (pid={pid}): {exc}')
    return killed


class _NewGameDetected(Exception):
    """等待旧游戏退出期间检测到新游戏或归属不明的游戏进程。"""


def wait_and_kill_launchers(*, timeout=30.0, poll_interval=0.25, game_path=None, launcher_root=None,
                            target_session=None, bound_game=None, should_run=None, cancelled=None,
                            sleep=time.sleep, clock=time.monotonic, game_present=None, killer=None,
                            process_iter=None, session_of=None):
    """等待已绑定游戏进程退出后再强杀对应启动器；新局启动、取消、超时或开关关闭时跳过。"""
    check = (lambda: True) if should_run is None else should_run
    is_cancelled = (lambda: False) if cancelled is None else cancelled
    if killer is None:
        killer = lambda: kill_official_launchers(
            game_path=game_path,
            launcher_root=launcher_root,
            target_session=target_session,
            bound_game=bound_game,
            process_iter=process_iter,
            session_of=session_of,
            cancelled=is_cancelled,
        )
    if game_present is None:
        def game_present():
            has_dying, has_other = inspect_game_processes(
                game_path=game_path,
                target_session=target_session,
                bound_game=bound_game,
                process_iter=process_iter,
                session_of=session_of,
            )
            if has_other:
                raise _NewGameDetected()
            return has_dying
    deadline = clock() + max(0.0, float(timeout))
    while True:
        if is_cancelled() or not check():
            return False
        try:
            still_running = game_present()
        except _NewGameDetected:
            return False
        if not still_running:
            break
        if clock() >= deadline:
            return False
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        sleep(min(poll_interval, remaining))
    if is_cancelled() or not check():
        return False
    killer()
    return True


class UiaError(RuntimeError):
    """读取启动器界面失败。只带错误类型，不引用 COM 对象。"""


def _run_uia(inspect):
    # UIA 在 OK 的启动工作线程上运行，不在 Qt 主线程操作。供方失联时限时退回手动。
    import comtypes
    from comtypes import client

    initialized = False
    try:
        try:
            comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
            initialized = True
        except OSError as exc:
            if getattr(exc, 'winerror', None) not in (-2147417850, 0x80010106):
                raise
            # 工作线程已由其他 Windows 组件初始化，可以沿用其 COM apartment。
        result, failure = _released(client, inspect)
    finally:
        if initialized:
            comtypes.CoUninitialize()
    if failure:
        raise UiaError(failure)
    return result


def _released(client, inspect):
    """返回 (结果, 错误类型名)。返回时 UIA 对象都已释放。

    异常的回溯会一直引用各层局部变量里的 COM 指针。若让它穿过 CoUninitialize，指针会在反初始化之后才释放，
    可能使进程崩溃，因此在这里丢弃原异常，只留类型名。"""
    try:
        return _with_uia_client(client, inspect), ''
    except Exception as exc:
        failure = type(exc).__name__
    return None, failure


def _with_uia_client(client, inspect):
    path = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/UIAutomationCore.dll'
    api = client.GetModule(str(path))
    automation = client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
    automation.ConnectionTimeout = 1500
    automation.TransactionTimeout = 1500
    return inspect(automation, api)


def _exposed(button, target):
    """按钮包围框内多点命中测试都属于官方启动器窗口；被任何其他窗口遮挡时不激活。"""
    import win32gui
    import win32process

    try:
        rect = button.CurrentBoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if right - left < 5 or bottom - top < 5:
            return False
        # 以不超过 8 像素的间距覆盖整个内框，避免只测中心时漏掉局部覆盖按钮的浮层。
        xs = list(range(left + 1, right - 1, 8))
        ys = list(range(top + 1, bottom - 1, 8))
        if xs[-1] != right - 2:
            xs.append(right - 2)
        if ys[-1] != bottom - 2:
            ys.append(bottom - 2)
        for y in ys:
            for x in xs:
                point = (x, y)
                hit = win32gui.WindowFromPoint(point)
                if not hit or win32gui.GetAncestor(hit, 2) != target.hwnd:
                    return False
                if win32process.GetWindowThreadProcessId(hit)[1] != target.pid:
                    return False
        return True
    except Exception:
        return False


def play_controls(root, automation, api):
    """启动器里与「开始游戏」有关的控件：名称就是「开始游戏」的，或类名为 GameStatusButton 的。

    后者见于子会话的实机记录：按钮自身没有名称，文字在子元素上。"""
    found = root.FindAll(api.TreeScope_Descendants, automation.CreateOrCondition(
        automation.CreatePropertyCondition(api.UIA_NamePropertyId, PLAY_LABEL),
        automation.CreatePropertyCondition(api.UIA_ClassNamePropertyId, PLAY_CLASS)))
    return [found.GetElement(i) for i in range(found.Length)] if found else []


def control_labels(control, automation, api):
    """返回 (自身名称, 子元素文字列表)，只含非空文字。"""
    inner = control.FindAll(api.TreeScope_Descendants, automation.CreateTrueCondition())
    names = [inner.GetElement(i).CurrentName for i in range(inner.Length)] if inner else []
    return (control.CurrentName or '').strip(), [n.strip() for n in names if n and n.strip()]


CHECK_WINDOW = '若窗口已可见，请运行 ok-sp.exe --tools，点「连接自检（只读）」检查窗口和权限。'

# 等待期间的状态与说明。{} 处填按钮当前文字。
GAME_EXITED = '游戏自己退出了。先不开助手单独进一次游戏，进去后把分辨率改成 16:9，再开助手'
STATES = {
    'region': '当前启动器与保存的游戏安装目录不符。请手动打开目标客户端后重新连接。',
    'missing': '没有发现白银之城官方启动器。请确认 TapTap 已登录并打开了启动器，或手动打开启动器。',
    'untrusted': '启动器的签名未通过核验，没有操作。请从官方入口打开启动器，手动点击「开始游戏」。',
    'unchecked': '没能完成启动器的签名核验，没有操作。助手会再检查几次，也可以手动点击「开始游戏」。',
    'unreadable': '有一个「白银之城」窗口无法核对来源，没有操作。请关闭它，或以管理员身份运行助手。',
    'several': '同时打开了多个官方启动器，没有操作。请只保留一个。',
    'popup': '启动器有弹窗，没有操作。请先在启动器处理登录、更新等提示。',
    'minimized': '启动器已最小化。请还原启动器窗口。',
    'background': '启动器不在前台。请点一下启动器窗口，助手会在它位于前台时点击「开始游戏」。',
    'no_button': '启动器已打开，但没有读到唯一的「开始游戏」按钮。请在启动器处理登录、更新或修复，或手动点击。',
    'label': '启动器已打开，但还不能开始游戏，按钮当前显示「{}」。请在启动器处理。',
    'disabled': '启动器已打开，但「开始游戏」按钮暂时不可用。请查看启动器的提示。',
    'covered': '启动器的「开始游戏」按钮被遮挡或不在屏幕内。请移开挡住它的窗口，或把启动器移回屏幕内。',
    'no_invoke': '启动器的「开始游戏」按钮不支持自动点击。请手动点击。',
    'unread_ui': '暂时读不到启动器界面。请手动点击「开始游戏」。',
    'recent': '刚才已经点击过「开始游戏」，稍后再检查启动器。',
    'running': '游戏进程已启动，但还没有出现可用的游戏窗口。若游戏已最小化，请还原。' + CHECK_WINDOW,
    'closed': GAME_EXITED,
    'invoked': '已点击「开始游戏」，但没有出现游戏窗口。没有重复点击，请查看启动器的提示。',
    'uncertain': '已尝试点击「开始游戏」，但无法确认结果，也没有出现游戏窗口。没有重复点击，请查看启动器。',
    'driver': '启动器提示显卡驱动过旧，助手没能点掉。请在启动器点「忽略」，游戏才会继续打开。',
}
NOT_A_PROBLEM = {'recent', 'invoked', 'uncertain'}  # 正常等待，或点击时已另行提示


SIGNATURE_CHECKS, SIGNATURE_RETRY = 4, 10.0  # 核验没能完成时，隔 10 秒再查，一次启动最多查 4 次


class LauncherPlay:
    """找到唯一可信的官方启动器，每次点击助手的开始最多调用一次「开始游戏」。"""

    def __init__(self, not_before=0.0, *, game_path=None):
        self.game_path = game_path
        self.registered_launcher = None
        self._registered_checked = False
        self._registered_candidate = None
        self.attempted = False
        self.state, self.label = 'missing', ''
        self._outcome = ''
        self._target = None    # 点「开始游戏」的那个启动器窗口
        self._ignored = False  # 驱动提示上的「忽略」已按下，或可能已按下，不再点
        self._refusals = set()  # 没点驱动提示的原因，已写进日志的
        self._signed = {}
        self._ran = False  # 等待窗口时出现过游戏进程
        self._seen = None
        self._next_poll = not_before
        self._activate_attempts = 0
        self._reopen_attempted = False
        self._ocr_polls = 0
        self._last_ocr_log = None
        if time.monotonic() < not_before:
            self.state = 'recent'

    @property
    def reason(self):
        return STATES[self.state].format(self.label)

    @property
    def hint(self):
        """需要玩家处理的原因及其标识。下载进度等数字变化不算新的原因。"""
        if self.state in NOT_A_PROBLEM:
            return None
        return self.state, re.sub(r'\d+', '', self.label)

    def _wait(self, state, label=''):
        self.state, self.label = state, label

    def _trusted_exe(self, exe, stamp=None):
        """每个程序文件得出结果后不再核验；None 表示还没能完成。"""
        if stamp is None:
            try:
                stat = exe.stat()
            except OSError:
                return False
            stamp = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        key = exe, stamp
        result, count, retry_at = self._signed.get(key, (None, 0, 0.0))
        if result is None and count < SIGNATURE_CHECKS and (not count or time.monotonic() >= retry_at):
            result = trusted_native_launcher(exe)
            self._signed[key] = result, count + 1, time.monotonic() + SIGNATURE_RETRY
        return result

    def _trusted(self, window):
        return self._trusted_exe(window.exe, window.stamp)

    def _ensure_registered_launcher(self):
        """启动器已打开而跳过 request_start 时，也在首次复用前解析并核验注册表绑定。

        只用于游戏不在启动器目录里的 Epic 版和国际服独立版。"""
        if self.registered_launcher is not None:
            return 'ok', self.registered_launcher
        if not self.game_path or not (_epic_install(self.game_path) or _in_global_games(self.game_path)):
            return 'none', None
        if not self._registered_checked:
            self._registered_checked = True
            if native_launcher(self.game_path) is None:
                try:
                    self._registered_candidate = _registered_launcher(self.game_path)
                except RuntimeError:
                    self._registered_candidate = None
        candidate = self._registered_candidate
        if candidate is None:
            return 'none', None
        trusted = self._trusted_exe(candidate)
        if trusted is None:
            return 'unchecked', None
        if not trusted:
            return 'untrusted', None
        self.registered_launcher = candidate
        return 'ok', candidate

    def _region_state(self, target):
        """返回 'ok' 或拒绝原因（'region' / 'unchecked' / 'untrusted'）。"""
        status, registered = self._ensure_registered_launcher()
        if status in ('unchecked', 'untrusted'):
            return status
        if registered:
            root = registered.parent
            expected_exe = GLOBAL_EXE if _epic_launcher(registered) else root.name.casefold() + '.exe'
            matched = target.exe == registered or (
                target.exe.parent.parent == root and target.exe.name.casefold() == expected_exe
                and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', target.exe.parent.name) is not None)
            return 'ok' if matched else 'region'
        if not self.game_path or not (_global_install(self.game_path) or _global_launcher(target.exe)):
            return 'ok'
        expected = native_launcher(self.game_path)
        if not expected or not _global_launcher(expected) or not _global_launcher(target.exe):
            return 'region'
        root = target.exe.parent.parent if target.exe.name.casefold() == GLOBAL_EXE else target.exe.parent
        return 'ok' if root == expected.parent else 'region'

    def _region_matches(self, target):
        """保存过安装路径时，只接受与它同一区服、同一安装目录的启动器。"""
        return self._region_state(target) == 'ok'

    def find(self):
        """返回唯一可信启动器的主窗口。没有、有多个或有弹窗时返回 None，并记下原因。"""
        windows, unreadable = self._seen = _launcher_windows()
        checks = [(window, self._trusted(window)) for window in windows if window.titled]
        trusted = [window for window, result in checks if result]
        if unreadable:
            return self._wait('unreadable')
        if any(result is None for _, result in checks):
            return self._wait('unchecked')
        if not trusted:
            return self._wait('untrusted' if checks else 'missing')
        target = trusted[0]
        if any((window.pid, window.started) != (target.pid, target.started) for window in trusted):
            return self._wait('several')
        # 同一进程的其他窗口（登录、更新等）标题不一定含游戏名，也算弹窗。
        if target.owned or sum((window.pid, window.started) == (target.pid, target.started) for window in windows) > 1:
            return self._wait('popup')
        region = self._region_state(target)
        if region != 'ok':
            return self._wait(region)
        return target

    def already_open(self):
        """已有启动器窗口（包括无法核对来源的）时不再拉起第二个。"""
        try:
            if _game_process_present():
                return False  # 交给 request_start 说明游戏已在运行，它不会再拉起
            return self.find() is not None or self.state not in ('missing', 'untrusted')
        except Exception:
            return False  # request_start 仍会按进程检查

    def _try_activate_target(self, target, stop):
        if self._activate_attempts >= _MAX_ACTIVATE_ATTEMPTS or stop() or _user_input_busy():
            return None
        if _game_process_present():
            return None
        state = _activate_launcher_window(target)
        if state is None:
            return None
        self._activate_attempts += 1
        logger.info(
            f'尝试唤起官方启动器窗口 hwnd={target.hwnd} pid={target.pid} '
            f'state={state} ({self._activate_attempts}/{_MAX_ACTIVATE_ATTEMPTS})'
        )
        if state == 'reopen' and not self._reopen_attempted:
            self._reopen_attempted = True
            if self._trusted(target) is True:
                try:
                    os.startfile(str(target.exe), cwd=str(target.exe.parent))
                    logger.info(f'官方启动器处于隐藏托盘，已再次请求单实例唤起: {target.exe}')
                except OSError as exc:
                    logger.warning(f'单实例唤起官方启动器失败: {exc}')
        self._next_poll = time.monotonic() + _ACTIVATE_WAIT
        return None

    def _try_activate_hidden(self, stop):
        if self._activate_attempts >= _MAX_ACTIVATE_ATTEMPTS or stop() or _user_input_busy():
            return None
        windows, unreadable = _launcher_windows(include_hidden=True)
        if unreadable:
            return None
        checks = [(window, self._trusted(window)) for window in windows if window.titled and not window.owned]
        if any(result is None for _, result in checks):
            return None
        trusted = [window for window, result in checks if result]
        if not trusted:
            return None
        target = trusted[0]
        if any((window.pid, window.started) != (target.pid, target.started) for window in trusted):
            return None
        if not self._region_matches(target):
            return None
        return self._try_activate_target(target, stop)

    def _try_ocr_click(self, target, stop):
        if _game_process_present():
            return self._wait('running')
        if stop() or not self._in_front(target) or _launcher_windows() != self._seen:
            return None
        self._ocr_polls += 1
        point, rect, info = _ocr_find_play_point(target, allow_init=self._ocr_polls >= 4)
        if point is None:
            if info and info != self._last_ocr_log:
                self._last_ocr_log = info
                logger.info(f'启动器 OCR 暂未定位唯一「开始游戏」: {info}')
            return None
        if _game_process_present():
            return self._wait('running')
        if stop() or not self._in_front(target) or _launcher_windows() != self._seen:
            return None
        if not _point_belongs_to_window(target.hwnd, point, target.pid):
            logger.info(f'启动器「开始游戏」坐标 {point} 被其他窗口遮挡，本次跳过')
            return None
        self.attempted = True
        try:
            clicked = _click_screen_point(target.hwnd, point, rect=rect, pid=target.pid)
        except Exception as exc:
            logger.warning(f'点击启动器「开始游戏」失败 {point}: {exc}')
            self._outcome = 'uncertain'
            self._wait(self._outcome)
            return self._outcome
        if not clicked:
            # 尚未执行鼠标按下，允许下轮再检
            self.attempted = False
            logger.info('点击前检测到窗口移动、焦点变化或键鼠占用，取消本次点击')
            return None
        logger.info(f'已通过 OCR 点击官方启动器「开始游戏」 hwnd={target.hwnd} point={point}')
        self._outcome = 'invoked'
        self._wait(self._outcome)
        return self._outcome

    def poll(self, stop, *, expected=None):
        """未就绪时可以反复调用。只有真正调用过按钮才返回 'invoked' 或 'uncertain'，点掉驱动提示时返回 'ignored'。"""
        now = time.monotonic()
        if now < self._next_poll:
            return None
        self._next_poll = now + 1.0
        try:
            if _game_process_present():
                self._ran = True
                return self._wait('running')
            if self._ran or self.attempted:
                notice = None if self._ran or self._ignored else self._ignore_driver_notice(stop)
                self._wait('closed' if self._ran else 'driver' if notice == 'driver' else self._outcome)
                return 'ignored' if notice == 'ignored' else None
            target = self.find()
            if expected is not None and target != expected:
                return self._wait('region')
            if target is None:
                if self.state == 'missing':
                    self._try_activate_hidden(stop)
                return None
            if not self._in_front(target):
                if self.state in ('minimized', 'background'):
                    self._try_activate_target(target, stop)
                return None
            if stop():
                return None
            self._target = target
            try:
                _run_uia(lambda automation, api: self._inspect(automation, api, target, stop))
            except Exception as exc:
                if self.attempted:
                    if self._outcome:
                        return None
                    self._outcome = 'uncertain'
                    self._wait(self._outcome)
                    return self._outcome
                logger.warning(f'启动器 UIA 查询失败，尝试 OCR 回退: {exc}')
                self._wait('unread_ui')
            if self.attempted:
                self._outcome = 'invoked'
                self._wait(self._outcome)
                return self._outcome
            if self.state in _OCR_FALLBACK_STATES and not stop():
                return self._try_ocr_click(target, stop)
            return None
        except Exception:
            if not self.attempted:
                return self._wait('unread_ui')  # 启动器正在关闭或重建界面，下次重新读取
            if self._outcome:
                return None  # 点击结果早已记下，这次只是查询进程失败
            self._outcome = 'uncertain'  # 报错时也可能已送达，绝不再点第二次
        self._wait(self._outcome)
        return self._outcome

    def _ignore_driver_notice(self, stop):
        """启动器弹出驱动过旧的提示时，不点掉就不会打开游戏。只点「忽略」，一次启动最多点一次。

        点了返回 'ignored'，认出了但没点返回 'driver'，没有提示或读不到时返回 None。"""
        if self._target not in _launcher_windows()[0]:
            return None
        try:
            return _run_uia(lambda automation, api: self._click_ignore(automation, api, stop))
        except Exception as exc:
            return self._refuse(f'读取界面时出错（{exc if isinstance(exc, UiaError) else type(exc).__name__}）')

    def _refuse(self, why):
        """把没点的原因写进日志，每种只写一次。只写固定的话，启动器里的其他文字可能带账号。"""
        if why not in self._refusals:
            self._refusals.add(why)
            logger.info(f'查看启动器的驱动提示，没有点击: {why}')

    def _click_ignore(self, automation, api, stop):
        from src.child_session_agent import _click_launcher_button
        import win32gui

        buttons = self._driver_notice(automation, api)
        if not buttons:
            return None
        found, pressed = self._ignore_position(*buttons), []
        if found is None or stop():
            return 'driver'

        def before_down():
            """光标已经移过去，按下之前从头再认一遍。"""
            again = self._driver_notice(automation, api)
            if (again and self._ignore_position(*again) == found and tuple(win32gui.GetCursorPos()) == found[1]
                    and not _game_process_present() and not stop()):
                pressed.append(found)
            return bool(pressed)

        try:
            _click_launcher_button(*found, before_down=before_down)
        except Exception as exc:
            if pressed:     # 核对通过后就可能已经按下，说不准也不再点第二次
                self._ignored = True
                self._refuse(f'点「忽略」时出错（{type(exc).__name__}），不确定有没有点到，不再点')
            elif isinstance(exc, RuntimeError):     # 还没有按下，下次再看
                self._refuse(str(exc))
            else:
                raise
            return 'driver'
        if not pressed:
            self._refuse('按下之前鼠标、窗口、提示或游戏进程有变化，或按了 F10')
            return 'driver'
        self._ignored = True
        logger.info('已在启动器的驱动提示上点了「忽略」')
        return 'ignored'

    def _driver_notice(self, automation, api):
        """驱动提示上的「忽略」和「前往更新」，各是一组同名的控件。没有这个提示时返回 None。"""
        root = automation.ElementFromHandle(self._target.hwnd)
        if not root or root.CurrentProcessId != self._target.pid:
            return None

        def read(condition):
            found = root.FindAll(api.TreeScope_Descendants, condition)
            return [found.GetElement(i) for i in range(found.Length)] if found else []
        every = read(automation.CreateOrCondition(
            automation.CreatePropertyCondition(api.UIA_NamePropertyId, IGNORE_LABEL),
            automation.CreatePropertyCondition(api.UIA_NamePropertyId, UPDATE_LABEL)))
        shown = [button for button in every if not button.CurrentIsOffscreen]
        ignore = [button for button in shown if button.CurrentName == IGNORE_LABEL]
        update = [button for button in shown if button.CurrentName == UPDATE_LABEL]
        if not ignore or not update:
            return self._refuse(f'显示着 {len(ignore)} 个「忽略」、{len(update)} 个「前往更新」，'
                                f'没显示的共 {len(every)-len(shown)} 个') if every else None
        if not self._same_notice(automation, api, root, ignore[0]):
            return self._refuse('有「忽略」和「前往更新」，但同一个弹窗里没看到「设备配置提示」或「驱动」')
        return ignore, update

    @staticmethod
    def _same_notice(automation, api, root, ignore):
        """从「忽略」逐级往上，第一个带驱动文字的上级就是弹窗，里面还要有「前往更新」。

        一直找到整个启动器窗口，或者带「开始游戏」的那一页，说明文字在弹窗外面，不算。"""
        level = ignore
        for _ in range(NOTICE_LEVELS):
            level = automation.RawViewWalker.GetParentElement(level)
            if not level or automation.CompareElements(level, root) or play_controls(level, automation, api):
                return False
            found = level.FindAll(api.TreeScope_Subtree, automation.CreateTrueCondition())
            items = [found.GetElement(i) for i in range(found.Length)] if found else []
            names = [item.CurrentName or '' for item in items if not item.CurrentIsOffscreen]
            if any(word in name for name in names for word in DRIVER_WORDS):
                return UPDATE_LABEL in names
        return False

    def _ignore_position(self, ignore, update):
        """「忽略」所在的窗口和中心。现在不能点时返回 None。"""
        import win32gui

        for name, buttons in ((UPDATE_LABEL, update), (IGNORE_LABEL, ignore)):
            x, y = point = launcher_button_center(buttons[0].CurrentBoundingRectangle)
            for button in buttons:
                rect = button.CurrentBoundingRectangle
                if button.CurrentProcessId != self._target.pid or not button.CurrentIsEnabled:
                    return self._refuse(f'「{name}」不可用，或不属于启动器')
                if not (rect.left <= x < rect.right and rect.top <= y < rect.bottom):
                    return self._refuse(f'有两处「{name}」')      # 按钮和里面的文字同名，那样会叠在一起
        # 提示可能画在启动器窗口里，也可能是它的另一个窗口，以鼠标会点到的那个为准。
        top = win32gui.GetAncestor(win32gui.WindowFromPoint(point), 2)
        if win32gui.GetForegroundWindow() != top or not _exposed(ignore[0], replace(self._target, hwnd=top)):
            return self._refuse('启动器不在前台，或「忽略」被挡住')
        return top, point

    def _in_front(self, target):
        import win32gui
        if win32gui.IsIconic(target.hwnd):
            self._wait('minimized')
        elif not win32gui.IsWindowEnabled(target.hwnd):
            self._wait('popup')  # 模态弹窗会禁用主窗口
        elif win32gui.GetForegroundWindow() != target.hwnd:
            self._wait('background')
        else:
            return True
        return False

    def _has_modal(self, root, automation, api):
        modal = automation.CreatePropertyCondition(api.UIA_WindowIsModalPropertyId, True)
        return bool(root.FindFirst(api.TreeScope_Descendants, modal))

    def _inspect(self, automation, api, target, stop):
        root = automation.ElementFromHandle(target.hwnd)
        if not root or root.CurrentProcessId != target.pid:
            return self._wait('unread_ui')
        if self._has_modal(root, automation, api):
            return self._wait('popup')
        controls = play_controls(root, automation, api)
        if _global_launcher(target.exe) and not any(
                c.CurrentControlType == api.UIA_ButtonControlTypeId for c in controls):
            return self._global_button(root, automation, api, target, stop)
        button = self._button(root, automation, api, target, controls)
        if button is None:
            return None
        pattern = button.GetCurrentPattern(api.UIA_InvokePatternId)
        if not pattern:
            return self._wait('no_invoke')
        invoke = pattern.QueryInterface(api.IUIAutomationInvokePattern)
        # 调用前全部重查：按钮文字未变、没有弹窗、未被遮挡，启动器窗口没有增减或变化，游戏未启动，仍在前台。
        if not self._ready(root, button, automation, api, target) or _launcher_windows() != self._seen:
            return None
        if _game_process_present():
            return self._wait('running')
        if not self._in_front(target) or stop():
            return None
        self.attempted = True
        invoke.Invoke()

    def _global_button(self, root, automation, api, target, stop):
        """国际服 Qt 暴露自定义状态控件，沿用国服的 UIA 标签读取和受保护点击。"""
        from src.child_session_agent import _click_launcher_button

        def position():
            controls = play_controls(root, automation, api)
            buttons = [c for c in controls if c.CurrentClassName == PLAY_CLASS]
            if len(buttons) != 1 or sum(c.CurrentName == PLAY_LABEL for c in controls) > 1:
                return self._wait('no_button')
            button = buttons[0]
            if not self._ready(root, button, automation, api, target, custom=True):
                return None
            status, rect = launcher_button_status(button, automation, api)
            if _norm_launcher_label(status) != PLAY_LABEL:
                # 「更新」「下载 45%」等状态按 label 等待，不落入 OCR 兜底
                return self._wait('label', ' '.join(status.split())[:20]) if status.strip() else self._wait('no_button')
            return launcher_button_center(rect)

        point = position()
        if not point or not self._in_front(target) or stop():
            return

        def before_down():
            if (position() != point or _launcher_windows() != self._seen or _game_process_present()
                    or not self._in_front(target) or stop()):
                return False
            self.attempted = True
            return True

        _click_launcher_button(target.hwnd, point, before_down=before_down)

    def _button(self, root, automation, api, target, controls):
        """唯一的「开始游戏」按钮。相关控件的文字有任何一处不是「开始游戏」都不算就绪。"""
        buttons = []
        for control in controls:
            is_button = control.CurrentControlType == api.UIA_ButtonControlTypeId
            if not is_button and control.CurrentClassName != PLAY_CLASS:
                continue  # 按钮里的文字元素等
            if not self._says_play(control, automation, api):
                return None
            if is_button:
                buttons.append(control)
        if len(buttons) != 1:
            return self._wait('no_button')
        return buttons[0] if self._ready(root, buttons[0], automation, api, target) else None

    def _says_play(self, control, automation, api):
        """全部文字规范化（NFKC、去空白和零宽字符）后都是「开始游戏」才算就绪；任何其他文字都按 label 等待。"""
        own, inner = control_labels(control, automation, api)
        labels = [s for s in (own, *inner) if _norm_launcher_label(s)]
        if labels and {_norm_launcher_label(s) for s in labels} == {PLAY_LABEL}:
            return True
        other = ' '.join(sorted({s for s in labels if _norm_launcher_label(s) != PLAY_LABEL}))
        if other:
            self._wait('label', ' '.join(other.split())[:20])
        else:
            self._wait('no_button')
        return False

    def _ready(self, root, button, automation, api, target, *, custom=False):
        if not self._says_play(button, automation, api):
            pass
        elif self._has_modal(root, automation, api):
            self._wait('popup')
        elif (button.CurrentProcessId != target.pid
              or (not custom and button.CurrentControlType != api.UIA_ButtonControlTypeId)):
            self._wait('no_button')
        elif not root.CurrentIsEnabled or not button.CurrentIsEnabled:
            self._wait('disabled')
        elif button.CurrentIsOffscreen or not _exposed(button, target):
            self._wait('covered')
        else:
            return True
        return False
