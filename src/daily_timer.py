"""一键日常的 Windows 计划。只认当前用户、固定入口和本助手的标记。"""
from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

FLAG = '--daily-timer'
TASK = 'DailyUnifiedTask'
LOG = Path('logs/daily-timer.log')
ARGS = f'{FLAG} -t {TASK}'
SOURCE = 'Xicheng-Z/ok-sp/daily'
NS = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
MISSING = '找不到或无法核对顶层 ok-sp.exe。请检查安装版或便携版是否完整。'
FOREIGN = 'Windows 里已有同名的其他任务，助手不会改动它。'
DENIED = '权限不足，请用当前用户以管理员身份打开助手。'
TIMEOUT = 'Windows 任务计划程序没有及时响应，请刷新核对。'
FAILED = '无法核对定时任务，请检查 Windows 任务计划程序是否正常运行。'


@dataclass(frozen=True)
class State:
    text: str
    at: str = ''
    repair: bool = False
    error: bool = False
    due: str = ''


def last_message():
    try:
        return LOG.read_text(encoding='utf-8').splitlines()[-1]
    except (OSError, UnicodeError, IndexError):
        return ''


def plain(path):
    r"""启动器用「\\?\」开头的长路径打开助手。登记到计划里的、拿来比对的都要是普通路径。"""
    text = str(path)
    return Path(text[4:]) if re.match(r'\\\\\?\\[A-Za-z]:', text) else path


def installation(working):
    working = plain(working)
    # 正式包没有 .cmd，不能用以 .cmd 为判断条件的旧版 launcher_path。
    app = working.parent
    if [s.lower() for s in working.parts[-4:]] != ['data', 'apps', 'ok-sp', 'working']:
        return None
    exe = app.parents[2] / 'ok-sp.exe'
    try:
        with exe.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        package = json.loads((app / 'pyappify-package.json').read_text(encoding='utf-8-sig'))
        if exe.is_symlink() or digest != package['files']['pyappify-launcher.exe']['sha256']:
            return None
        return exe
    except (KeyError, OSError, ValueError, TypeError):
        return None


def definition(sid, exe, at):
    # 上一次启动的界面可能还开着。允许第二天的进程转交请求，不让 Windows 结束旧进程。
    start = datetime.now().date().isoformat() + 'T' + at + ':00'
    return f"""<Task version="1.2" xmlns="{NS}">
  <RegistrationInfo><Source>{SOURCE}</Source>
    <Description>白银之城助手每天开始一键日常</Description></RegistrationInfo>
  <Triggers><CalendarTrigger><StartBoundary>{start}</StartBoundary>
    <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay></CalendarTrigger></Triggers>
  <Principals><Principal id="Owner"><UserId>{sid}</UserId>
    <LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals>
  <Settings><MultipleInstancesPolicy>Parallel</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>false</StartWhenAvailable><WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit></Settings>
  <Actions Context="Owner"><Exec><Command>{escape(str(exe))}</Command>
    <Arguments>{ARGS}</Arguments><WorkingDirectory>{escape(str(exe.parent))}</WorkingDirectory>
  </Exec></Actions>
</Task>"""


def read_task(task, sid, exe):
    root = ET.fromstring(task.Xml)
    for node in root.iter():
        node.tag = node.tag.removeprefix('{' + NS + '}')
    get = root.findtext
    if (get('RegistrationInfo/Source') != SOURCE or get('Principals/Principal/UserId') != sid
            or len(root.findall('Actions/*')) != 1 or get('Actions/Exec/Arguments') != ARGS
            or Path(get('Actions/Exec/Command', '')).name.lower() != 'ok-sp.exe'):
        return State(FOREIGN, error=True)
    trigger = 'Triggers/CalendarTrigger/'
    start = get(trigger + 'StartBoundary', '')
    at = start[11:16]
    if (len(root.findall('Triggers/*')) != 1 or get(trigger + 'ScheduleByDay/DaysInterval') != '1'
            or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:00', start)
            or root.find(trigger + 'Repetition') is not None or root.find(trigger + 'EndBoundary') is not None
            or get(trigger + 'Enabled', 'true') != 'true' or not task.Enabled
            or get('Principals/Principal/LogonType') != 'InteractiveToken'
            or get('Principals/Principal/RunLevel') != 'HighestAvailable'
            or get('Settings/WakeToRun', 'false') != 'false'
            or get('Settings/StartWhenAvailable', 'false') != 'false'):
        return State('Windows 中的定时任务已停用或设置有变，请重新设置。', at or '05:30', True)
    if not exe:
        return State(MISSING, at, True)
    if Path(get('Actions/Exec/Command')) != exe or Path(get('Actions/Exec/WorkingDirectory', '')) != exe.parent:
        return State('助手目录已移动，请重新设置。', at, True)
    next_run = task.NextRunTime
    if not next_run or next_run.year < 2000:
        return State('Windows 没有给出下次开始时间，请重新设置。', at, True)
    text = f'每天 {at} 开始，下次 {next_run.month} 月 {next_run.day} 日 {next_run:%H:%M}'
    return State(text, at)


def _code(exc):
    info = getattr(exc, 'excepinfo', None)
    return ((info and info[5]) or getattr(exc, 'hresult', 0) or getattr(exc, 'winerror', 0) or 0) & 0xffff


def schedule(folder, sid, exe, action, at=''):
    name = 'ok-sp 白银之城 每日一键日常 ' + sid

    def read():
        try:
            task = folder.GetTask(name)
        except Exception as exc:
            if _code(exc) != 2:  # Windows 找不到这个任务
                raise
            return None, State('未开启每天定时开始。' if exe else MISSING, error=not exe)
        return task, read_task(task, sid, exe)

    task, state = read()
    if state.error or action == 'read':
        return state
    if action == 'due':
        if not task or state.repair:
            return state
        last = task.LastRunTime.replace(tzinfo=None)
        if last.strftime('%H:%M') != state.at or not 0 <= (datetime.now() - last).total_seconds() < 90:
            return State('没有到 Windows 登记的开始时间。', error=True)
        return State(state.text, state.at, due=last.strftime('%Y-%m-%d %H:%M'))
    if action == 'remove':
        if task:
            folder.DeleteTask(name, 0)
    else:
        if not exe:
            return State(MISSING, error=True)
        if not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', at):
            return State('请设置 00:00 到 23:59 之间的时间。', error=True)
        if action != ('create' if not task else 'repair' if state.repair else 'change'):
            return State('Windows 中的任务已改变，请刷新核对。', error=True)
        # TASK_CREATE / TASK_UPDATE 分开，刚出现的同名任务不能覆盖。3 表示只用已登录的会话。
        # 密码要给 None。给空文字，Windows 会当成密码不对而拒绝。
        folder.RegisterTask(name, definition(sid, exe, at), 4 if task else 2, sid, None, 3)
    _, actual = read()
    if not actual.error and not actual.repair and actual.at != ('' if action == 'remove' else at):
        return State('Windows 没有按要求保存。' + actual.text, actual.at)
    return actual


def _worker(action, at):
    try:
        import win32api
        import win32security
        from win32com.client import Dispatch

        token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), 8)
        sid = win32security.GetTokenInformation(token, win32security.TokenUser)[0]
        user = win32security.ConvertSidToStringSid(sid)
        service = Dispatch('Schedule.Service')
        service.Connect()
        working = Path(__file__).resolve().parents[1]
        return schedule(service.GetFolder('\\'), user, installation(working), action, at)
    except Exception as exc:
        if isinstance(exc, PermissionError) or _code(exc) == 5:
            return State(DENIED, error=True)
        return State(FAILED, error=True)


def request(action='read', at=''):
    """COM 可能一直不返回。单独运行，超时终止，不能留线程在稍后修改计划。"""
    if os.name != 'nt':
        return State('每天定时开始需要 Windows。', error=True)
    try:
        python = Path(sys.executable).with_name('python.exe')
        result = subprocess.run([str(python), '-B', str(Path(__file__).resolve()), action, at],
                                capture_output=True, timeout=6, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        return State(**json.loads(result.stdout))
    except subprocess.TimeoutExpired:
        return State(TIMEOUT, error=True)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return State(FAILED, error=True)


def run_request(parent, action, at, receive):
    import threading
    from PySide6.QtCore import QTimer

    def run():
        state = request(action, at)
        try:
            QTimer.singleShot(0, parent, lambda: receive(state))
        except RuntimeError:
            pass  # 读取期间窗口已关闭

    threading.Thread(target=run, daemon=True).start()


if __name__ == '__main__':
    print(json.dumps(asdict(_worker(*sys.argv[1:]))))
