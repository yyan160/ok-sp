"""只从已核验的官方入口启动。不直接执行游戏客户端或读取进程命令行。"""
from dataclasses import dataclass
import logging
import os
from pathlib import Path
import re
import subprocess
import time

from src.child_session_agent import LAUNCHER_EXES, LAUNCHER_TITLE
from src.config import GAME_EXE

TAPTAP_URL = ('taptap://taptap.com/app?app_id=754910&auto_launch=true'
              '&ch_src=desktop---&game_type=pc&platform=pc')

PLAY_LABEL, PLAY_CLASS = '开始游戏', 'GameStatusButton'
# 国服自定义 GameStatusButton 的触发方式：'invoke' 用 UI Automation 调用，'click' 用与国际服相同的受保护鼠标点击。
# 由维护者按实机日志决定（#227），改这一处即可。标准按钮总是用 invoke，国际服自定义控件总是用 click。
CN_CUSTOM_WAY = 'invoke'
GLOBAL_ROOT = 'silverpalacelauncherglobal'
GLOBAL_EXE = GLOBAL_ROOT + '.exe'
GLOBAL_TITLE = '白银之城Global'
# Qt 主窗口类名含 Qt 版本号，独立版实测为 Qt693QWindowOwnDCIcon。菜单、提示等小窗口不带 Icon。
QT_TOOLTIP_RE = re.compile(r'Qt\d+QWindowToolTip')
LAUNCHER_CLASS_RE = re.compile(r'Qt\d+QWindow\w*Icon')


def validate_shortcut(path):
    # 仅借桌面快捷方式确认用户使用该渠道，绝不执行文件中读取到的路径或参数。
    if not path.is_file() or path.stat().st_size > 4096:
        return False
    data = path.read_bytes()
    try:
        text = data.decode('utf-16' if data[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig')
    except UnicodeDecodeError:
        return False
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    sections = [s for s in lines if s.startswith('[')]
    urls = [s for s in lines if s.partition('=')[0].strip().lower() == 'url']
    return (lines[:1] == sections == ['[InternetShortcut]']
            and urls == ['URL=' + TAPTAP_URL])


def native_launcher(game_path):
    """只接受已保存的官方独立版客户端标准目录旁的 Launcher.exe。"""
    if not game_path:
        return None
    try:
        game = Path(game_path).resolve(strict=True)
        suffix = ('silver palace', 'silverpalace', 'binaries', 'win64', GAME_EXE.casefold())
        if not game.is_file() or tuple(p.casefold() for p in game.parts[-len(suffix):]) != suffix:
            return None
        root = game.parents[len(suffix) - 1]
        if root.name.casefold() not in ('silverpalacelaunchercn', GLOBAL_ROOT):
            return None
        if _global_install(game_path) != (root.name.casefold() == GLOBAL_ROOT):
            return None
        launcher = root / 'Launcher.exe'
        if launcher.is_file() and launcher.resolve(strict=True) == launcher:
            return launcher
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _global_install(game_path):
    return bool(game_path) and GLOBAL_ROOT in str(game_path).replace('\\', '/').casefold().split('/')


def check_launch_install(saved, actual):
    """冷启动期间 OK 会刷新设备路径，用启动前的记录防止串服。"""
    if saved and (_global_install(saved) or _global_install(actual)):
        if not actual or os.path.normcase(os.path.normpath(saved)) != os.path.normcase(os.path.normpath(actual)):
            raise StartError('游戏窗口与启动前的安装目录不符，已取消启动。请确认客户端后重新连接。', '游戏窗口与安装目录不符')


def _global_launcher(path):
    if path.name.casefold() == GLOBAL_EXE:
        return (path.parent.parent.name.casefold() == GLOBAL_ROOT
                and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', path.parent.name) is not None)
    return path.name.casefold() == 'launcher.exe' and path.parent.name.casefold() == GLOBAL_ROOT


def launcher_name(exe):
    return exe.name.casefold() in LAUNCHER_EXES or exe.name.casefold() == GLOBAL_EXE


def launcher_title(exe, title):
    """标题是否属于这个启动器。国际服须完全一致，国服只要含游戏名。"""
    if exe.name.casefold() == GLOBAL_EXE or _global_launcher(exe):
        return title.strip() == GLOBAL_TITLE
    return LAUNCHER_TITLE in title


def trusted_native_launcher(launcher):
    """让 Windows 校验 Authenticode，并核对已确认的发行者。没能完成核验（超时、命令出错）时返回 None。"""
    if _global_launcher(launcher):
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


class StartError(RuntimeError):
    """启动不能继续。why 是写进日志的固定原因，界面文字仍是异常本身。"""

    def __init__(self, message, why):
        super().__init__(message)
        self.why = why


def request_start(desktop, processes, open_url, *, game_path=None, open_launcher=None):
    """仅请求一次正常启动。已有客户端或启动器时，不再启动第二个。

    processes 可以是函数，在签名核验之后才查询进程。"""
    # 签名核验可能要几秒，先做；期间游戏或启动器自己启动的，由后面的进程检查发现。
    launcher = native_launcher(game_path) if open_launcher else None
    trusted = trusted_native_launcher(launcher) if launcher is not None else None
    for proc in processes() if callable(processes) else processes:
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
                                          f'/{GLOBAL_ROOT}/launcher.exe')):
                return '启动器已在运行。请在启动器完成启动、登录或更新。'
    if launcher is not None:
        if trusted is None:
            raise StartError('没能完成白银之城官方启动器的签名核验，未启动。请稍后重试，或从官方入口打开游戏。',
                             '没能完成启动器签名核验')
        if not trusted:
            raise StartError('无法核验白银之城官方启动器的签名，未启动。请从官方入口打开游戏后重试。', '启动器签名未通过')
        if not open_launcher(launcher):
            raise StartError('Windows 未接受启动器请求，请从官方入口打开游戏后重试。', '打开启动器的请求未被接受')
        return '已请求打开白银之城官方启动器。登录或更新请在启动器处理。'
    if _global_install(game_path):
        raise StartError('无法核对国际服安装目录，未启动。请从国际服官方启动器打开游戏后重试。', '无法核对国际服安装目录')
    if not desktop or not validate_shortcut(Path(desktop) / '白银之城.url'):
        raise StartError('未找到可核验的官方启动入口。请先从官方启动器进入游戏一次，助手会连接现有窗口。',
                         '没有可用的 TapTap 桌面快捷方式')
    if not open_url(TAPTAP_URL):
        raise StartError('TapTap 未接受启动请求，请从官方入口打开游戏后重试。', 'TapTap 未接受启动请求')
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


def _launcher_windows():
    """枚举可见的启动器窗口，不依赖保存的路径。只核对窗口类和进程文件名，标题和签名由调用方判断。

    返回 (窗口列表, 是否有标题相符但读不到进程的窗口)。无标题的窗口是阴影、托盘等辅助窗口，不计。"""
    import psutil
    import pywintypes
    import win32gui
    import win32process

    found, unreadable = [], []

    def collect(hwnd, _):
        title = ''
        try:
            if (not win32gui.IsWindowVisible(hwnd)
                    or not LAUNCHER_CLASS_RE.fullmatch(win32gui.GetClassName(hwnd))):
                return True
            title = win32gui.GetWindowText(hwnd).strip()
            if not title:
                return True
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            process = psutil.Process(pid)
            exe = Path(process.exe()).resolve(strict=True)
            if not launcher_name(exe):
                return True
            stat = exe.stat()
            found.append(LauncherWindow(hwnd, pid, process.create_time(), exe,
                                        (stat.st_ino, stat.st_size, stat.st_mtime_ns),
                                        bool(win32gui.GetWindow(hwnd, 4)), launcher_title(exe, title)))
        except (OSError, ValueError, RuntimeError, psutil.Error, pywintypes.error):
            if LAUNCHER_TITLE in title:
                unreadable.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    return found, bool(unreadable)


def _visible_windows():
    """所有可见顶层窗口的 (句柄, 进程号)。只读。"""
    import win32gui
    import win32process

    found = set()

    def collect(hwnd, _):
        try:
            if win32gui.IsWindowVisible(hwnd):
                found.add((hwnd, win32process.GetWindowThreadProcessId(hwnd)[1]))
        except Exception:  # 窗口在枚举期间关闭
            pass
        return True

    win32gui.EnumWindows(collect, None)
    return found


def _install_folder(exe):
    """启动器的安装目录。主程序在版本号目录里时取上一级。直接放在磁盘根目录时返回 None，不能把整个磁盘都算进去。"""
    folder = exe.parent
    if re.fullmatch(r'\d+(?:\.\d+)+', folder.name) and folder.parent != folder.parent.parent:
        folder = folder.parent
    return folder if folder != folder.parent else None


def _children(pid):
    """启动器的子进程号；查询失败时返回 None。"""
    import psutil
    try:
        return {child.pid for child in psutil.Process(pid).children()}
    except Exception:
        return None


def _game_process_present():
    import psutil
    return any((p.info.get('name') or '').casefold() == GAME_EXE.casefold()
               for p in psutil.process_iter(['name']))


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
        failure = _error_name(exc)
    return None, failure


def _error_name(exc):
    """错误类型和系统错误码。不含原文，原文可能带路径。"""
    if isinstance(exc, UiaError):
        return str(exc)
    code = getattr(exc, 'winerror', None) or (exc.args[0] if exc.args else None)
    return type(exc).__name__ + (f' 0x{code & 0xFFFFFFFF:08X}' if type(code) is int else '')


def _with_uia_client(client, inspect):
    path = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/UIAutomationCore.dll'
    api = client.GetModule(str(path))
    automation = client.CreateObject(api.CUIAutomation8, interface=api.IUIAutomation2)
    automation.ConnectionTimeout = 1500
    automation.TransactionTimeout = 1500
    return inspect(automation, api)


def _owner(hwnd, target):
    """窗口属于谁。只分几类，不给出标题、路径或具体程序名。"""
    import psutil
    import win32process

    if not hwnd:
        return '没有窗口'
    try:
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        if pid == target.pid:
            return '启动器的其他窗口'
        if pid == os.getpid():
            return '助手'
        return 'TapTap' if Path(psutil.Process(pid).exe()).name.casefold() == 'taptap.exe' else '其他程序'
    except Exception:
        return '读不到来源的程序'


def _cover(button, target):
    """按钮包围框内多点命中测试都属于官方启动器窗口时返回空文字，否则返回原因。"""
    import win32gui
    import win32process

    try:
        rect = button.CurrentBoundingRectangle
        left, top, right, bottom = int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
        if right - left < 5 or bottom - top < 5:
            return '按钮没有有效的位置'
        # 以不超过 8 像素的间距覆盖整个内框，避免只测中心时漏掉局部覆盖按钮的浮层。
        xs = list(range(left + 1, right - 1, 8))
        ys = list(range(top + 1, bottom - 1, 8))
        if xs[-1] != right - 2:
            xs.append(right - 2)
        if ys[-1] != bottom - 2:
            ys.append(bottom - 2)
        for y in ys:
            for x in xs:
                hit = win32gui.WindowFromPoint((x, y))
                if not hit or win32gui.GetAncestor(hit, 2) != target.hwnd:
                    return f'被{_owner(hit, target)}挡住' if hit else '按钮有一部分在屏幕外'
                if win32process.GetWindowThreadProcessId(hit)[1] != target.pid:
                    return '按钮上有其他进程的子窗口'
        return ''
    except Exception as exc:
        return f'遮挡检查出错 {_error_name(exc)}'


def _exposed(button, target):
    return not _cover(button, target)


def play_controls(root, automation, api):
    """启动器里与「开始游戏」有关的控件：名称就是「开始游戏」的，或类名为 GameStatusButton 的。

    后者见于子会话的实机记录：按钮自身没有名称，文字在子元素上。"""
    found = root.FindAll(api.TreeScope_Descendants, automation.CreateOrCondition(
        automation.CreatePropertyCondition(api.UIA_NamePropertyId, PLAY_LABEL),
        automation.CreatePropertyCondition(api.UIA_ClassNamePropertyId, PLAY_CLASS)))
    return [found.GetElement(i) for i in range(found.Length)] if found else []


def is_play_control(control, api):
    """可以调用的控件：标准按钮，或 TapTap 实机核实的自定义控件（类名恰为 GameStatusButton）。

    筛选候选和调用前复核共用这一条。"""
    kind = control.CurrentControlType
    return (kind == api.UIA_ButtonControlTypeId
            or kind == api.UIA_CustomControlTypeId and control.CurrentClassName == PLAY_CLASS)


def distinct_controls(controls, automation, api):
    """一层套一层的控件是同一操作，只留一个：有标准按钮时取按钮，否则取最外层。有分开的控件时全部保留。"""
    inside = {}  # (i, j)：第 i 个在第 j 个里面
    count = range(len(controls))
    for j in count:
        inner = play_controls(controls[j], automation, api)
        for i in count:
            inside[i, j] = i != j and any(automation.CompareElements(controls[i], found) for found in inner)
    if any(i < j and not inside[i, j] and not inside[j, i] for i in count for j in count):
        return controls
    kept = [i for i in count if controls[i].CurrentControlType == api.UIA_ButtonControlTypeId] or count
    return [controls[i] for i in kept if not any(inside[i, j] for j in kept)]


def control_labels(control, automation, api):
    """返回 (自身名称, 子元素文字列表)，只含非空文字。"""
    inner = control.FindAll(api.TreeScope_Descendants, automation.CreateTrueCondition())
    names = [inner.GetElement(i).CurrentName for i in range(inner.Length)] if inner else []
    return (control.CurrentName or '').strip(), [n.strip() for n in names if n and n.strip()]


def label_visible(control, automation, api):
    """「开始游戏」文字至少有一处可见。Qt 对隐藏控件给出空的位置，不一定报告在屏幕外。"""
    inner = control.FindAll(api.TreeScope_Descendants, automation.CreateTrueCondition())
    for part in [control, *([inner.GetElement(i) for i in range(inner.Length)] if inner else [])]:
        if (part.CurrentName or '').strip() == PLAY_LABEL and not part.CurrentIsOffscreen:
            rect = part.CurrentBoundingRectangle
            if rect.right > rect.left and rect.bottom > rect.top:
                return True
    return False


# 等待期间的状态与说明。{} 处填按钮当前文字。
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
    'changed': '启动器窗口刚有变化，正在重新检查。',
    'click_refused': '没能点击「开始游戏」：鼠标被移动、有按键或按钮被挡住。请先不要动键鼠，或手动点击。',
    'interrupted': '检查启动器时已到时限或被取消，没有点击「开始游戏」。',
    'covered': '启动器的「开始游戏」按钮被遮挡或不在屏幕内。请移开挡住它的窗口。',
    'no_invoke': '启动器的「开始游戏」按钮不支持自动点击。请手动点击。',
    'unread_ui': '暂时读不到启动器界面。请手动点击「开始游戏」。',
    'recent': '刚才已经点击过「开始游戏」，稍后再检查启动器。',
    'running': '游戏进程已启动，但还没有出现可用的游戏窗口。若游戏已最小化，请还原。',
    'closed': '游戏启动后又关闭了。没有重复点击，请查看启动器的提示，处理后重新点击开始。',
    'invoked': '已点击「开始游戏」，但没有出现游戏窗口。没有重复点击，请查看启动器的提示。',
    'no_effect': '已点击「开始游戏」，但按钮文字没有变化，也没有出现游戏进程。没有重复点击，请手动点击「开始游戏」。',
    'reverted': '已点击「开始游戏」，启动器有过变化但又恢复，没有出现游戏窗口。没有重复点击，请查看启动器的提示。',
    'after_popup': '已点击「开始游戏」，启动器出现了弹窗或其他窗口。没有重复点击，请在启动器处理。',
    'after_background': '已点击「开始游戏」，启动器已不在前台，也没有出现游戏窗口。没有重复点击，请切到启动器查看。',
    'after_covered': '已点击「开始游戏」，按钮被挡住或不可见，也没有出现游戏窗口。没有重复点击，请查看启动器。',
    'after_closed': '已点击「开始游戏」，启动器窗口已关闭或隐藏，但没有出现游戏窗口。没有重复点击。',
    'after_none': '已点击「开始游戏」，启动器上已没有这个按钮，但没有出现游戏窗口。没有重复点击，请查看启动器。',
    'after_unknown': '已点击「开始游戏」，没有出现游戏窗口，有些情况读不到。没有重复点击，请查看启动器。',
    'after_unread': '已点击「开始游戏」，之后读不到启动器界面，也没有出现游戏窗口。没有重复点击，请查看启动器。',
    'uncertain': '已尝试点击「开始游戏」，但无法确认结果，也没有出现游戏窗口。没有重复点击，请查看启动器。',
}
NOT_A_PROBLEM = {'recent', 'invoked', 'uncertain', 'after_closed', 'after_none', 'after_unread', 'after_unknown'}  # 正常等待，或点击时已另行提示


# 日志中的阶段说明。其余状态都表示还没有调用。
AFTER_CALL = {
    'running': '已出现游戏进程，等待游戏窗口', 'closed': '游戏进程出现后又消失',
    'no_effect': '调用已返回，按钮文字未变化，没有游戏进程', 'reverted': '调用后有过变化，现在又恢复',
    'after_background': '调用已返回，启动器不在前台', 'after_covered': '调用已返回，按钮被挡住或不可见',
    'after_popup': '调用已返回，启动器有弹窗或其他窗口', 'after_closed': '调用已返回，启动器窗口已关闭或隐藏',
    'after_none': '调用已返回，启动器上没有相关按钮', 'after_unread': '调用已返回，但读不到启动器界面',
    'after_unknown': '调用已返回，有情况读不到，不能判断有没有效果',
    'invoked': '调用已返回，启动器有变化，等待游戏进程', 'uncertain': '调用结果不明，等待游戏进程',
}
# 共用点击函数按下前拒绝的原因。
CLICK_REFUSED = {
    'launcher window is not in front': '点击前启动器不在前台', 'launcher start button is covered': '点击前按钮被挡住',
    'F10 pressed, launcher click cancelled': '点击前按下 F10', 'manual key/button pressed': '点击前有手动按键',
    'cursor did not land on launcher start button': '鼠标没有停在按钮上',
}
CLICK_RETRY = 5.0  # 没有按下时隔几秒再试，不与玩家争抢鼠标
SIGNATURE_CHECKS, SIGNATURE_RETRY = 4, 10.0  # 核验没能完成时，隔 10 秒再查，一次启动最多查 4 次


SAME_STAGE_LINES, STAGE_LINES = 3, 60  # 同一阶段最多写几行；总行数到多少后不再写重复的阶段。没写的只计数


def _steady(text):
    """去掉进度数字和动态省略号，它们变化不算新的阶段或原因。"""
    return re.sub(r'[\d.。…·\s]+', '', text)


def is_admin():
    """助手是否以管理员身份运行。"""
    import ctypes
    try:
        return '是' if ctypes.windll.shell32.IsUserAnAdmin() else '否'
    except Exception:
        return '未知'


def _idle():
    """距上次键盘或鼠标操作的时间，用来区分玩家手动点击和启动器自己变化。只读。"""
    import win32api
    try:
        last = win32api.GetLastInputInfo()  # 先读它：反过来时，两次读取之间的操作会算出极大的数
        return f'距上次键鼠操作 {((win32api.GetTickCount() - last) & 0xFFFFFFFF) // 1000} 秒'
    except Exception:
        return '键鼠操作时间未知'


class StartLog:
    """一次启动的阶段记录：阶段有变化才写一行日志。只写固定文字，不含账号、路径、窗口标题或启动参数。"""

    def __init__(self):
        self.began = time.monotonic()
        self.last = ''
        self.skipped = 0
        self._key = None
        self._counts = {}

    @property
    def elapsed(self):
        return time.monotonic() - self.began

    def write(self, text):
        logging.getLogger('ok').info(f'game_start:启动 {self.elapsed:.1f} 秒：{text}')

    def __call__(self, text, important=False):
        """第一次出现的阶段总会写入，只限制重复的。important 用于调用按钮的几步，之后重新计数。"""
        self.last = text
        key = _steady(text)
        if important:
            self._counts = {}
        elif key == self._key:
            return
        self._key = key
        written = self._counts.get(key, 0)
        if important or not written or written < SAME_STAGE_LINES and sum(self._counts.values()) < STAGE_LINES:
            self._counts[key] = written + 1
            self.write(text)
        else:
            self.skipped += 1


class LauncherGate:
    """找到唯一可信的官方启动器，逐步核验「开始游戏」。本类只读，全部通过后交给子类的 _act。

    steps 是本轮已开始的检查，最后一项就是停下的地方。启动流程和只读诊断共用这里的筛选与复核。"""

    def __init__(self, game_path=None):
        self.game_path = game_path  # 启动前保存的客户端路径，用来防止串服
        self.way = 'invoke'         # 本轮的触发方式：'invoke' 或 'click'
        self.state, self.label, self.detail = 'missing', '', ''
        self.steps = []
        self.target = None  # 最近一轮核验的启动器窗口
        self.control = ''   # 最近一轮选中的控件
        self._signed = {}
        self._seen = None

    def _prepare(self, means, api):
        """最后复核之前要做的慢操作，结果交给 _act。means 是通用接口或点击位置。只读诊断没有。"""

    def _act(self, prepared, confirm, again):
        """全部通过后执行，返回是否已执行。

        confirm 是紧挨着执行的最后核对，只用很快的查询。again 重新读取按钮，用于移动鼠标之后、按下之前。"""
        raise NotImplementedError

    def _way(self, button, target, api):
        """标准按钮用 Invoke。自定义控件：国际服用实机验证过的鼠标点击，国服由 CN_CUSTOM_WAY 决定。"""
        if button.CurrentControlType == api.UIA_ButtonControlTypeId:
            return 'invoke'
        return 'click' if _global_launcher(target.exe) else CN_CUSTOM_WAY

    @property
    def reason(self):
        return STATES[self.state].format(self.label)

    def _wait(self, state, label='', detail=''):
        self.state, self.label, self.detail = state, label, detail

    def _at(self, step):
        self.steps.append(step)

    def _trusted(self, window):
        """每个程序文件得出结果后不再核验；None 表示还没能完成。"""
        key = window.exe, window.stamp
        result, count, retry_at = self._signed.get(key, (None, 0, 0.0))
        if result is None and count < SIGNATURE_CHECKS and (not count or time.monotonic() >= retry_at):
            result = trusted_native_launcher(window.exe)
            self._signed[key] = result, count + 1, time.monotonic() + SIGNATURE_RETRY
        return result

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
            return self._wait('popup', detail='启动器还有其他窗口')
        if self.game_path and (_global_install(self.game_path) or _global_launcher(target.exe)):
            expected = native_launcher(self.game_path)
            if (not expected or not _global_launcher(expected) or not _global_launcher(target.exe)
                    or _install_folder(target.exe) != expected.parent):
                return self._wait('region')
        return target

    def _in_front(self, target):
        import win32gui
        if win32gui.IsIconic(target.hwnd):
            self._wait('minimized')
        elif not win32gui.IsWindowEnabled(target.hwnd):
            self._wait('popup', detail='主窗口被禁用')  # 模态弹窗会禁用主窗口
        elif (front := win32gui.GetForegroundWindow()) != target.hwnd:
            self._wait('background', detail=f'前台是{_owner(front, target)}')
        else:
            return True
        return False

    def check(self, stop, expected=None):
        """核验一轮。返回 True 表示全部通过并已执行 _act。expected 为命令行已选定的启动器，换了就停。"""
        self.steps = []
        self._at('启动器签名和窗口身份')
        target = self.find()
        if target is None:
            return False
        if expected is not None and target != expected:
            return self._wait('region')
        self.target = target
        self._at('前台')
        if not self._in_front(target):
            return False
        if stop():
            return self._wait('interrupted')
        return _run_uia(lambda automation, api: self._inspect(automation, api, target, stop))

    def _inspect(self, automation, api, target, stop):
        self._at('读取界面')
        root = automation.ElementFromHandle(target.hwnd)
        if not root or root.CurrentProcessId != target.pid:
            return self._wait('unread_ui', detail='窗口与进程不符')
        button = self._select(root, automation, api)
        if button is None or not self._ready(root, button, automation, api, target, self._at):
            return False
        self.control = f'控件类型 {button.CurrentControlType}，类名 {(button.CurrentClassName or "无")[:40]}'
        self.way = self._way(button, target, api)
        if self.way == 'click':
            self._at('点击位置')
            means = self._point(root, button, automation, api)
            if not means:
                return False
        else:
            self._at('Invoke 接口')
            means = button.GetCurrentPattern(api.UIA_InvokePatternId)
            if not means or not means.QueryInterface(api.IUIAutomationInvokePattern):
                return self._wait('no_invoke')
        prepared = self._prepare(means, api)
        # 以下到 _act 之间不能再加慢操作：期间的 F10、取消或失焦会漏掉。
        # 调用前全部重查：按钮文字未变、没有弹窗、未被遮挡，启动器窗口没有增减或变化，游戏未启动，仍在前台。
        self._at('调用前复核')
        if not self._ready(root, button, automation, api, target):
            return False
        if _launcher_windows() != self._seen:
            return self._wait('changed')
        if not self._confirm(target, stop):
            return False

        def again():
            if _launcher_windows() != self._seen:
                return self._wait('changed')
            if not self._ready(root, button, automation, api, target):
                return False
            point = self._point(root, button, automation, api)  # 最后读文字和位置，之后只剩很快的查询
            if point and point != means:
                return self._wait('changed', detail='按钮位置有变化')
            return bool(point)
        return self._act(prepared, lambda point=None: self._confirm(target, stop, point), again)

    def _point(self, root, button, automation, api):
        """鼠标点击的位置。比 Invoke 更严：只能有一个 GameStatusButton 和一处「开始游戏」文字。"""
        from src.child_session_agent import _launcher_button_center, _launcher_button_status
        related = play_controls(root, automation, api)
        if (sum(control.CurrentClassName == PLAY_CLASS for control in related) != 1
                or sum((control.CurrentName or '').strip() == PLAY_LABEL for control in related) > 1):
            return self._wait('no_button', detail='「开始游戏」控件或文字不唯一')
        status, rect = _launcher_button_status(button, automation, api)
        if status != PLAY_LABEL:
            return self._wait('no_button', detail='按钮直属文字不是「开始游戏」')
        return _launcher_button_center(rect)

    def _confirm(self, target, stop, point=None):
        """游戏未启动，仍是同一个窗口和进程，鼠标在位，位于前台，没有停止请求。越快变化的越靠后查。"""
        import win32gui
        import win32process
        if _game_process_present():
            return self._wait('running')
        if win32process.GetWindowThreadProcessId(target.hwnd)[1] != target.pid:
            return self._wait('changed')
        if point and tuple(win32gui.GetCursorPos()) != point:
            return self._wait('click_refused', detail='点击前鼠标被移开')
        if not self._in_front(target):
            return False
        if stop():
            return self._wait('interrupted')
        return True

    def _select(self, root, automation, api):
        """唯一的「开始游戏」控件。相关控件的文字有任何一处不是「开始游戏」都不算就绪。"""
        self._at('按钮文字')
        related = play_controls(root, automation, api)
        usable = []
        for control in related:
            if is_play_control(control, api):
                usable.append(control)
            elif control.CurrentClassName != PLAY_CLASS:
                continue  # 按钮里的文字元素、普通自定义控件等
            if not self._says_play(control, automation, api):
                return None
        self._at('控件类型和候选数')
        found = distinct_controls(usable, automation, api)
        if len(found) != 1:
            kinds = '、'.join(sorted({str(control.CurrentControlType) for control in related})) or '无'
            return self._wait('no_button', detail=f'可调用的候选 {len(found)} 个，相关控件类型 {kinds}')
        return found[0]

    def _says_play(self, control, automation, api):
        own, inner = control_labels(control, automation, api)
        labels = {own, *inner} - {''}
        if labels == {PLAY_LABEL}:
            return True
        other = ' '.join(sorted(labels - {PLAY_LABEL}))
        if other:
            self._wait('label', ' '.join(other.split())[:20])
        else:
            self._wait('no_button', detail='按钮没有文字')
        return False

    def _ready(self, root, button, automation, api, target, at=lambda step: None):
        modal = automation.CreatePropertyCondition(api.UIA_WindowIsModalPropertyId, True)
        if not self._says_play(button, automation, api):
            return False
        at('弹窗')
        if root.FindFirst(api.TreeScope_Descendants, modal):
            return self._wait('popup', detail='界面内有模态弹窗')
        at('进程和控件类型')
        if button.CurrentProcessId != target.pid or not is_play_control(button, api):
            return self._wait('no_button', detail='控件的进程或类型不符')
        at('可用')
        if not root.CurrentIsEnabled or not button.CurrentIsEnabled:
            return self._wait('disabled')
        at('可见且未被遮挡')
        cover = self._hidden(button, automation, api, target, at)
        return True if not cover else self._wait('covered', detail=cover)

    @staticmethod
    def _hidden(button, automation, api, target, at=lambda step: None):
        """按钮和文字完整可见时返回空文字，否则返回原因。"""
        cover = '控件报告不在屏幕内' if button.CurrentIsOffscreen else _cover(button, target)
        if cover:
            return cover
        at('文字可见')
        return '' if label_visible(button, automation, api) else '按钮上的文字不可见'


class LauncherPlay(LauncherGate):
    """每次点击助手的开始最多调用一次「开始游戏」。"""

    def __init__(self, not_before=0.0, *, game_path=None, log=lambda text, important=False: None):
        super().__init__(game_path)
        self.attempted = False
        self.log = log
        self._outcome = ''
        self._called_at = 0.0
        self._reactions = []  # 调用后见过的变化。之后恢复原样也要写明，不能当作没有效果
        self._misses = 0      # 调用后有几次没能读全
        self._before = set(), set()  # 调用前就有的窗口和启动器子进程，不能解释调用后的情况
        self._ran = False  # 点击后出现过游戏进程
        self._next_poll = not_before
        if time.monotonic() < not_before:
            self.state = 'recent'
            self.log('20 秒内点击过「开始游戏」，稍后再检查启动器')

    @property
    def hint(self):
        """需要玩家处理的原因及其标识。"""
        if self.state in NOT_A_PROBLEM:
            return None
        return self.state, _steady(self.label)

    def already_open(self):
        """已有启动器窗口（包括无法核对来源的）时不再拉起第二个。"""
        try:
            if _game_process_present():
                return False  # 交给 request_start 说明游戏已在运行，它不会再拉起
            return self.find() is not None or self.state not in ('missing', 'untrusted')
        except Exception:
            return False  # request_start 仍会按进程检查

    @property
    def verb(self):
        return '点击' if self.way == 'click' else '调用'

    def poll(self, stop, *, expected=None):
        """未就绪时可以反复调用。只有真正调用过按钮才返回 'invoked' 或 'uncertain'。"""
        now = time.monotonic()
        if now < self._next_poll:
            return None
        self._next_poll = now + 1.0
        result = self._poll(stop, expected)
        if not result:  # 调用的几步在发生时已写入
            self._report()
        return result

    def _poll(self, stop, expected=None):
        error = ''
        try:
            present = _game_process_present()
        except Exception as exc:
            if not self.attempted:
                return self._wait('unread_ui', detail=f'进程查询出错 {_error_name(exc)}')
            return self._unread(f'进程查询出错 {_error_name(exc)}')
        try:
            if present:
                self._ran = self.attempted
                return self._wait('running')
            if self.attempted:
                return self._after()
            if not self.check(stop, expected):
                return None
            self._outcome = 'invoked'
        except Exception as exc:
            error = _error_name(exc)
            if not self.attempted:
                return self._wait('unread_ui', detail=error)  # 启动器正在关闭或重建界面，下次重新读取
            if self._outcome:
                return self._unread(f'检查出错 {error}')  # 点击结果早已记下，这次只是查看失败
            self._outcome = 'uncertain'  # 报错时也可能已送达，绝不再点第二次
        took = f'用时 {time.monotonic() - self._called_at:.2f} 秒'
        done = '点击已发出' if self.way == 'click' else '调用已正常返回'
        self.log(f'「开始游戏」{done}（{took}）' if self._outcome == 'invoked'
                 else f'「开始游戏」{self.verb}报错，结果不明，不再{self.verb}：{error}（{took}）', True)
        self._wait(self._outcome)
        return self._outcome

    def _prepare(self, means, api):
        self._before = _visible_windows(), _children(self.target.pid)
        return means if self.way == 'click' else means.QueryInterface(api.IUIAutomationInvokePattern)

    def _act(self, prepared, confirm, again):
        self.log(f'检查全部通过，进入「开始游戏」{"鼠标点击" if self.way == "click" else "调用"}（{self.control}）', True)
        # 写日志期间也可能按下 F10、取消或失焦
        if not confirm() or self.way == 'click' and not self._click(prepared, confirm, again):
            self.log(f'最后核对未通过，没有{self.verb}「开始游戏」', True)
            return False
        if self.way == 'click':
            return True
        self._record()
        prepared.Invoke()
        return True

    def _record(self):
        """紧挨着触发之前记下：之后无论结果如何都不再触发。"""
        self.attempted = True
        self._called_at = time.monotonic()
        return True

    def _click(self, point, confirm, again):
        """与国际服、子会话共用的鼠标点击。移动后重新读取按钮，按下前最后核对，按下后总会松开。"""
        from src.child_session_agent import _click_launcher_button
        try:
            _click_launcher_button(self.target.hwnd, point, before_down=again,
                                   confirm=lambda: confirm(point) and self._record())
        except RuntimeError as exc:
            if self.attempted:
                raise
            self._wait('click_refused', detail=CLICK_REFUSED.get(str(exc), '点击前检查未通过'))
        if not self.attempted:
            self._next_poll = time.monotonic() + CLICK_RETRY
        return self.attempted

    def _unread(self, detail):
        self._misses += 1
        self._settle('after_unread', '', [detail])

    def _react(self, text):
        if _steady(text) not in map(_steady, self._reactions):
            self._reactions.append(text)
            self._reactions[5:] = ['等'] if len(self._reactions) > 5 else []

    def _settle(self, state, label, facts):
        """按调用后见过的所有情况决定阶段，不只看当前这一次。"""
        if self._ran:
            state = 'closed'
        elif self._outcome == 'uncertain':
            state = 'uncertain'
        elif state == 'no_effect' and self._reactions:
            state = 'reverted'
        if self._reactions and state in ('after_background', 'after_covered', 'after_unread', 'after_unknown', 'uncertain'):
            facts = [*facts, f'调用后有过变化：{"、".join(self._reactions)}']
        if self._misses and state not in ('after_unread', 'after_unknown'):
            facts = [*facts, f'期间有 {self._misses} 次读不全']
        self._wait(state, label, '，'.join(facts))

    def _after(self):
        """调用之后只读地看启动器有什么变化。不再调用。"""
        state, label, facts = self._look()
        if state in ('after_unread', 'after_unknown'):
            self._misses += 1
        self._settle(state, label, facts)

    def _look(self):
        """返回 (状态, 按钮文字, 其他情况)。

        只有启动器在前台、没有新的相关窗口和子程序、按钮可用且完整可见，并且这些都读得到时，
        才能写「按钮文字未变化」。读不到的情况写明，不当作没有发生。"""
        import win32gui
        target = self.target
        windows, _ = _launcher_windows()
        identified = any((w.hwnd, w.pid, w.started) == (target.hwnd, target.pid, target.started) for w in windows)
        gone = self._gone()
        present = not gone
        belongs = [self._belongs(hwnd, pid) for hwnd, pid in _visible_windows() - self._before[0]
                   if hwnd != target.hwnd]
        others, unknown = belongs.count(True), belongs.count(None)
        children = _children(target.pid) if present else set()
        front = win32gui.GetForegroundWindow()
        in_front = present and front == target.hwnd
        facts = ['前台是启动器' if in_front else f'前台是{_owner(front, target)}']
        popup = others > 0
        if others:
            facts.append(f'启动器新出现 {others} 个窗口')
            self._react('出现弹窗或其他窗口')
        if unknown:
            facts.append(f'有 {unknown} 个新窗口读不到来源')
        if gone:
            self._react('窗口关闭或隐藏')
            return 'after_popup' if popup else 'after_closed', '', [*facts, gone]
        started = 0
        if children is None or self._before[1] is None:
            unknown += 1
            facts.append('启动器的子程序查询出错')
        else:
            started = len(children - self._before[1])
        if started:
            facts.append(f'启动器启动了 {started} 个新程序')
            self._react('启动新程序')
        if not identified:  # 窗口还在，只是进程或路径读不到，不能说已关闭
            facts.append('启动器进程读不到或核对不上')
            return 'after_popup' if popup else 'after_unread', '', facts
        minimized = win32gui.IsIconic(target.hwnd)
        if minimized:
            facts.append('启动器已最小化')
            self._react('窗口最小化')
        if not win32gui.IsWindowEnabled(target.hwnd):
            popup = True
            facts.append('主窗口被禁用')
            self._react('主窗口被禁用')
        try:
            modal, labels, enabled, cover = _run_uia(self._read_after)
        except Exception as exc:
            facts.append(f'界面读取出错 {_error_name(exc)}')
            return 'after_popup' if popup else 'after_unread', '', facts
        if modal:
            popup = True
            facts.append('界面内有模态弹窗')
            self._react('出现弹窗或其他窗口')
        if labels and not enabled:
            facts.append('按钮不可用')
            self._react('按钮不可用')
        label = ' '.join(' '.join(sorted(labels)).split())[:20]
        if labels != {PLAY_LABEL}:
            self._react(f'按钮显示「{label}」' if labels else '按钮消失')
        if popup:
            return 'after_popup', label, facts
        if not labels:
            return 'after_none', '', facts
        if labels != {PLAY_LABEL} or not enabled or minimized or started:
            return 'invoked', label, facts
        if cover:
            facts.append(cover)
        return ('after_background' if not in_front else 'after_covered' if cover
                else 'after_unknown' if unknown else 'no_effect'), label, facts

    def _gone(self):
        """原来的窗口已关闭或隐藏时返回说明，仍在时返回空文字。直接查句柄，不受读不到进程影响。"""
        import win32gui
        import win32process
        target = self.target
        if not win32gui.IsWindow(target.hwnd):
            return '原来的窗口已关闭'
        if win32process.GetWindowThreadProcessId(target.hwnd)[1] != target.pid:
            return '原来的窗口已关闭'  # 句柄已给了别的进程
        return '' if win32gui.IsWindowVisible(target.hwnd) else '原来的窗口已隐藏'

    def _belongs(self, hwnd, pid):
        """新窗口是否与这个启动器有关：同一进程、安装目录内、它启动的程序，或另一个已核验的白银之城启动器。

        只有文件名相同不算。读不到来源时返回 None。"""
        import psutil
        import win32gui
        target = self.target
        if pid == target.pid:
            try:  # Qt 6.9.3 的提示气泡用单独的窗口类，鼠标停在启动器上就会出现，不算变化
                return not QT_TOOLTIP_RE.match(win32gui.GetClassName(hwnd))
            except Exception:
                return bool(win32gui.IsWindowVisible(hwnd))
        folder = _install_folder(target.exe)
        titled = False
        try:
            titled = LAUNCHER_TITLE in win32gui.GetWindowText(hwnd)
            process = psutil.Process(pid)
            exe, started = Path(process.exe()).resolve(), process.create_time()
            if folder and folder in exe.parents or process.ppid() == target.pid and started >= target.started:
                return True
            if not titled or not launcher_name(exe):
                return False
            stat = exe.stat()
            return self._trusted(LauncherWindow(
                hwnd, pid, started, exe, (stat.st_ino, stat.st_size, stat.st_mtime_ns)))
        except Exception:
            if not win32gui.IsWindowVisible(hwnd):
                return False  # 刚关闭
            return True if titled else None

    def _read_after(self, automation, api):
        root = automation.ElementFromHandle(self.target.hwnd)
        modal = root.FindFirst(api.TreeScope_Descendants,
                               automation.CreatePropertyCondition(api.UIA_WindowIsModalPropertyId, True))
        labels, enabled, cover = set(), True, ''
        for control in play_controls(root, automation, api):
            if control.CurrentClassName == PLAY_CLASS or is_play_control(control, api):
                own, inner = control_labels(control, automation, api)
                labels |= {own, *inner} - {''}
                enabled = enabled and bool(control.CurrentIsEnabled)
                cover = cover or self._hidden(control, automation, api, self.target)
        return bool(modal), labels, enabled, cover

    def _report(self):
        """写明本轮停在哪一步，或调用之后看到了什么。"""
        text = AFTER_CALL.get(self.state) or (
            f'尚未调用，停在「{self.steps[-1] if self.steps else "启动器签名和窗口身份"}」：{self.state}')
        if self.state == 'reverted':
            text = f'调用后有过变化（{"、".join(self._reactions)}），现在又恢复'
        if self.attempted and self.way == 'click':
            text = text.replace('调用已返回', '点击已发出').replace('调用', '点击')
        extra = '，'.join(part for part in (
            self.label and f'按钮显示「{self.label}」', self.detail, self.attempted and _idle()) if part)
        self.log(text + (f'（{extra}）' if extra else ''))
