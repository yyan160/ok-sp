"""启动器只读诊断（#211）：python -m src.launcher_check

打开官方启动器、先不进入游戏，运行后在倒计时内把启动器切到前台。
先走一遍启动时实际使用的筛选和调用前复核，写明停在哪一步，再逐个窗口列出控件结构。
只读取，不点击、不切换窗口。显示全部通过只说明助手会去调用，不代表启动器对调用有反应。
输出不含路径、账号和完整标题；「开始游戏」按钮上若是其他文字，会显示前 20 个字。

便携包没有 py 命令，在解压后的 ok-sp 目录打开终端运行（写法与 release.yml 用内置解释器跑测试相同）：
  cd data\\apps\\ok-sp\\working
  ..\\python\\python.exe -B -X utf8 -c "import sys;sys.path.insert(0,'.');from src.launcher_check import main;main()"
"""
import ctypes
import os
from pathlib import Path
import time

from src import game_start
from src.child_session_agent import LAUNCHER_TITLE
from src.config import VERSION

WAIT_SECONDS = 8
CONTROL_TYPES = {50000: '按钮', 50006: '图片', 50020: '文字', 50025: '自定义', 50026: '分组',
                 50030: '文档', 50032: '窗口', 50033: '窗格'}


class LauncherCheck(game_start.LauncherGate):
    """与启动流程相同的检查。通过后只记下结果：这里没有触发按钮的代码。"""

    passed = False

    def _act(self, prepared, confirm, again):
        self.passed = True
        return True


def run_steps():
    """逐步说明启动流程的检查结果。"""
    gate, error = LauncherCheck(), ''
    try:
        if game_start._game_process_present():
            return ['启动流程检查：游戏进程已在运行，启动时不会检查或点击启动器']
        gate.check(lambda: False)
    except Exception as exc:
        error = game_start._error_name(exc)
    lines = ['启动流程检查（与点击开始时相同）：']
    lines += [f'  通过：{step}' for step in (gate.steps if gate.passed else gate.steps[:-1])]
    if gate.passed:
        way = '用鼠标点击' if gate.way == 'click' else '调用（Invoke）'
        return lines + [f'  结论：全部通过，启动时会{way}一次「开始游戏」。本次没有触发']
    if not gate.steps:
        return ['启动流程检查：没有进行', f'  停在：查询游戏进程（{error}）']
    why = '，'.join(part for part in (error or gate.state, gate.detail) if part)
    return lines + [f'  停在：{gate.steps[-1]}（{why}）', '  后面的检查没有进行',
                    f'  说明：{"读取启动器界面出错" if error else gate.reason}']


def _mark(value):
    return '是' if value else '否'


def _kind(control):
    number = control.CurrentControlType
    return f'{CONTROL_TYPES.get(number, "其他类型")}({number})，类名 {control.CurrentClassName or "无"}'


def candidates():
    """可见的顶层窗口中，进程文件名相符的，或标题与窗口类相符的。"""
    import psutil
    import win32gui
    import win32process

    rows = []

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title, cls = win32gui.GetWindowText(hwnd), win32gui.GetClassName(hwnd)
        except Exception:  # 窗口在枚举期间关闭
            return True
        try:
            exe = Path(psutil.Process(win32process.GetWindowThreadProcessId(hwnd)[1]).exe())
        except Exception:
            exe = None
        named = exe is not None and game_start.launcher_name(exe)
        titled = LAUNCHER_TITLE in title and bool(game_start.LAUNCHER_CLASS_RE.fullmatch(cls))
        if named or titled:
            rows.append((hwnd, title, cls, exe, named))
        return True

    win32gui.EnumWindows(collect, None)
    return rows


def describe_controls(automation, api, hwnd, pid):
    from types import SimpleNamespace
    root = automation.ElementFromHandle(hwnd)
    if not root:
        return ['UI Automation 读不到这个窗口']
    everything = root.FindAll(api.TreeScope_Descendants, automation.CreateTrueCondition())
    total = everything.Length if everything else 0
    kinds = {}
    for i in range(total):
        kind = _kind(everything.GetElement(i))
        kinds[kind] = kinds.get(kind, 0) + 1
    modal = root.FindFirst(api.TreeScope_Descendants,
                           automation.CreatePropertyCondition(api.UIA_WindowIsModalPropertyId, True))
    lines = [f'UI Automation 读到 {total} 个控件，模态弹窗：{_mark(modal)}']
    controls = game_start.play_controls(root, automation, api)
    if not controls:
        lines.append('没有与「开始游戏」有关的控件。读到的控件类型：')
        lines += [f'  {kind} × {count}' for kind, count in sorted(kinds.items())[:20]]
    for number, control in enumerate(controls, 1):
        own, inner = game_start.control_labels(control, automation, api)
        exposed = not control.CurrentIsOffscreen and game_start._exposed(
            control, SimpleNamespace(hwnd=hwnd, pid=pid))
        parent = automation.RawViewWalker.GetParentElement(control)
        lines += [
            f'控件 {number}：{_kind(control)}',
            f'  上级：{_kind(parent) if parent else "无"}',
            f'  自身名称是「开始游戏」：{_mark(own == game_start.PLAY_LABEL)}；'
            f'子元素文字是「开始游戏」：{_mark(game_start.PLAY_LABEL in inner)}',
            f'  可用：{_mark(control.CurrentIsEnabled)}；'
            f'支持调用：{_mark(control.GetCurrentPattern(api.UIA_InvokePatternId))}；'
            f'完整可见且未被遮挡：{_mark(exposed)}',
        ]
        other = [text for text in (own, *inner) if text and text != game_start.PLAY_LABEL]
        if other and control.CurrentClassName == game_start.PLAY_CLASS:
            lines.append(f'  按钮上的其他文字：{" ".join(" ".join(other).split())[:20]}')
    return lines


def report():
    import win32gui
    import win32process

    front = win32gui.GetForegroundWindow()
    rows = candidates()
    try:
        running = _mark(game_start._game_process_present())
    except Exception:
        running = '未知'
    lines = [f'ok-sp 启动器诊断（只读）；助手 {VERSION}；以管理员身份运行：{game_start.is_admin()}；'
             f'游戏进程在运行：{running}；候选窗口：{len(rows)} 个',
             *run_steps()]
    for number, (hwnd, title, cls, exe, named) in enumerate(rows, 1):
        checked = game_start.trusted_native_launcher(exe) if named else False
        signed = checked is True
        titled = game_start.launcher_title(exe, title) if exe else LAUNCHER_TITLE in title
        qt = game_start.LAUNCHER_CLASS_RE.fullmatch(cls)
        lines.append(f'窗口 {number}')
        try:
            owned = win32gui.GetWindow(hwnd, 4)
            state = '通过' if signed else '未完成核验' if checked is None else '未通过' if named else '未检查'
            lines += [
                f'  助手会使用这个窗口：{_mark(signed and titled and qt and not owned)}（须签名、窗口类、标题相符）',
                f'  签名：{state}；'
                f'进程文件名：{exe.name if named else "读不到" if exe is None else "不符"}；'
                f'窗口类：{f"相符（{cls}）" if qt else f"不符（{cls}）" if signed else "不符"}',
                f'  前台：{_mark(hwnd == front)}；'
                f'独立主窗口：{_mark(not owned)}；'
                f'最小化：{_mark(win32gui.IsIconic(hwnd))}；可操作：{_mark(win32gui.IsWindowEnabled(hwnd))}；'
                f'标题：{"含「白银之城」" if titled else "其他" if title.strip() else "无"}',
            ]
            if signed:
                pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                lines += ['  ' + line for line in game_start._run_uia(
                    lambda automation, api: describe_controls(automation, api, hwnd, pid))]
        except Exception as exc:  # 只写类型，原文可能含路径
            lines.append(f"  读取失败：{exc if isinstance(exc, game_start.UiaError) else type(exc).__name__}")
    if not rows:
        lines.append('没有找到启动器窗口。请先打开官方启动器，保持窗口可见。')
    return '\n'.join(lines)


def main(wait=time.sleep):
    if os.name == 'nt':
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # 与助手使用相同的物理像素坐标
    print(f'请在 {WAIT_SECONDS} 秒内点一下官方启动器窗口，使它位于前台。本命令不会点击任何按钮。', flush=True)
    wait(WAIT_SECONDS)
    print(report())


if __name__ == '__main__':
    main()
