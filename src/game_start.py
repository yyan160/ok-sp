"""只从已核验的官方入口启动。不直接执行游戏客户端或读取进程命令行。"""
from dataclasses import dataclass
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
GLOBAL_ROOT = 'silverpalacelauncherglobal'
GLOBAL_EXE = GLOBAL_ROOT + '.exe'
GLOBAL_TITLE = '白银之城Global'
# Qt 主窗口类名含 Qt 版本号，独立版实测为 Qt693QWindowOwnDCIcon。菜单、提示等小窗口不带 Icon。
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
            raise RuntimeError('游戏窗口与启动前的安装目录不符，已取消启动。请确认客户端后重新连接。')


def _global_launcher(path):
    if path.name.casefold() == GLOBAL_EXE:
        return (path.parent.parent.name.casefold() == GLOBAL_ROOT
                and re.fullmatch(r'[0-9]+(?:\.[0-9]+){3}', path.parent.name) is not None)
    return path.name.casefold() == 'launcher.exe' and path.parent.name.casefold() == GLOBAL_ROOT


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


def request_start(desktop, processes, open_url, *, game_path=None, open_launcher=None):
    """仅请求一次正常启动。已有客户端或启动器时，不再启动第二个。

    processes 可以是函数，在签名核验之后才查询进程。"""
    # 签名核验可能要几秒，先做；期间自己启动的游戏或启动器由后面的进程检查发现。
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
            raise RuntimeError('没能完成白银之城官方启动器的签名核验，未启动。请稍后重试，或从官方入口打开游戏。')
        if not trusted:
            raise RuntimeError('无法核验白银之城官方启动器的签名，未启动。请从官方入口打开游戏后重试。')
        if not open_launcher(launcher):
            raise RuntimeError('Windows 未接受启动器请求，请从官方入口打开游戏后重试。')
        return '已请求打开白银之城官方启动器。登录或更新请在启动器处理。'
    if _global_install(game_path):
        raise RuntimeError('无法核对国际服安装目录，未启动。请从国际服官方启动器打开游戏后重试。')
    if not desktop or not validate_shortcut(Path(desktop) / '白银之城.url'):
        raise RuntimeError('未找到可核验的官方启动入口。请先从官方启动器进入游戏一次，助手会连接现有窗口。')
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
            if exe.name.casefold() not in LAUNCHER_EXES and exe.name.casefold() != GLOBAL_EXE:
                return True
            titled = (title == GLOBAL_TITLE if exe.name.casefold() == GLOBAL_EXE or _global_launcher(exe)
                      else LAUNCHER_TITLE in title)
            stat = exe.stat()
            found.append(LauncherWindow(hwnd, pid, process.create_time(), exe,
                                        (stat.st_ino, stat.st_size, stat.st_mtime_ns),
                                        bool(win32gui.GetWindow(hwnd, 4)), titled))
        except (OSError, ValueError, RuntimeError, psutil.Error, pywintypes.error):
            if LAUNCHER_TITLE in title:
                unreadable.append(hwnd)
        return True

    win32gui.EnumWindows(collect, None)
    return found, bool(unreadable)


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
    'covered': '启动器的「开始游戏」按钮被遮挡或不在屏幕内。请移开挡住它的窗口。',
    'no_invoke': '启动器的「开始游戏」按钮不支持自动点击。请手动点击。',
    'unread_ui': '暂时读不到启动器界面。请手动点击「开始游戏」。',
    'recent': '刚才已经点击过「开始游戏」，稍后再检查启动器。',
    'running': '游戏进程已启动，但还没有出现可用的游戏窗口。若游戏已最小化，请还原。',
    'closed': '游戏启动后又关闭了。没有重复点击，请查看启动器的提示，处理后重新点击开始。',
    'invoked': '已点击「开始游戏」，但没有出现游戏窗口。没有重复点击，请查看启动器的提示。',
    'uncertain': '已尝试点击「开始游戏」，但无法确认结果，也没有出现游戏窗口。没有重复点击，请查看启动器。',
}
NOT_A_PROBLEM = {'recent', 'invoked', 'uncertain'}  # 正常等待，或点击时已另行提示


SIGNATURE_CHECKS, SIGNATURE_RETRY = 4, 10.0  # 核验没能完成时，隔 10 秒再查，一次启动最多查 4 次


class LauncherPlay:
    """找到唯一可信的官方启动器，每次点击助手的开始最多调用一次「开始游戏」。"""

    def __init__(self, not_before=0.0, *, game_path=None):
        self.game_path = game_path
        self.attempted = False
        self.state, self.label = 'missing', ''
        self._outcome = ''
        self._signed = {}
        self._ran = False  # 点击后出现过游戏进程
        self._seen = None
        self._next_poll = not_before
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
            return self._wait('popup')
        if self.game_path and (_global_install(self.game_path) or _global_launcher(target.exe)):
            expected = native_launcher(self.game_path)
            if not expected or not _global_launcher(expected) or not _global_launcher(target.exe):
                return self._wait('region')
            root = target.exe.parent.parent if target.exe.name.casefold() == GLOBAL_EXE else target.exe.parent
            if root != expected.parent:
                return self._wait('region')
        return target

    def already_open(self):
        """已有启动器窗口（包括无法核对来源的）时不再拉起第二个。"""
        try:
            if _game_process_present():
                return False  # 交给 request_start 说明游戏已在运行，它不会再拉起
            return self.find() is not None or self.state not in ('missing', 'untrusted')
        except Exception:
            return False  # request_start 仍会按进程检查

    def poll(self, stop, *, expected=None):
        """未就绪时可以反复调用。只有真正调用过按钮才返回 'invoked' 或 'uncertain'。"""
        now = time.monotonic()
        if now < self._next_poll:
            return None
        self._next_poll = now + 1.0
        try:
            if _game_process_present():
                self._ran = self.attempted
                return self._wait('running')
            if self.attempted:
                return self._wait('closed' if self._ran else self._outcome)
            target = self.find()
            if expected is not None and target != expected:
                return self._wait('region')
            if target is None or not self._in_front(target) or stop():
                return None
            _run_uia(lambda automation, api: self._inspect(automation, api, target, stop))
            if not self.attempted:
                return None
            self._outcome = 'invoked'
        except Exception:
            if not self.attempted:
                return self._wait('unread_ui')  # 启动器正在关闭或重建界面，下次重新读取
            if self._outcome:
                return None  # 点击结果早已记下，这次只是查询进程失败
            self._outcome = 'uncertain'  # 报错时也可能已送达，绝不再点第二次
        self._wait(self._outcome)
        return self._outcome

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

    def _inspect(self, automation, api, target, stop):
        root = automation.ElementFromHandle(target.hwnd)
        if not root or root.CurrentProcessId != target.pid:
            return self._wait('unread_ui')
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
        from src.child_session_agent import _click_launcher_button, _launcher_button_center, _launcher_button_status

        def position():
            controls = play_controls(root, automation, api)
            buttons = [c for c in controls if c.CurrentClassName == PLAY_CLASS]
            if len(buttons) != 1 or sum(c.CurrentName == PLAY_LABEL for c in controls) > 1:
                return self._wait('no_button')
            button = buttons[0]
            if not self._ready(root, button, automation, api, target, custom=True):
                return None
            status, rect = _launcher_button_status(button, automation, api)
            if status != PLAY_LABEL:
                return self._wait('no_button')
            return _launcher_button_center(rect)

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
        own, inner = control_labels(control, automation, api)
        labels = {own, *inner} - {''}
        if labels == {PLAY_LABEL}:
            return True
        other = ' '.join(sorted(labels - {PLAY_LABEL}))
        if other:
            self._wait('label', ' '.join(other.split())[:20])
        else:
            self._wait('no_button')
        return False

    def _ready(self, root, button, automation, api, target, *, custom=False):
        modal = automation.CreatePropertyCondition(api.UIA_WindowIsModalPropertyId, True)
        if not self._says_play(button, automation, api):
            pass
        elif root.FindFirst(api.TreeScope_Descendants, modal):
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
