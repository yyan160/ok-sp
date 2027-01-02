"""Reversible, explicitly selected current-user startup entries."""
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid
from xml.etree import ElementTree as ET

if __name__ == '__main__' and not __package__:
    # 便携版隔离解释器不搜索工作目录。仅在独立恢复进程中加入脚本所属的项目。
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import child_msix_lab as guard, child_startup_isolation as isolation
from src import child_startup_preview as inventory
from src.child_startup_plan import eligible, load_plan

ROOT = Path(__file__).resolve().parents[1] / '.child_session_state' / 'takeover'
RUN = r'Software\Microsoft\Windows\CurrentVersion\Run'


def selected():
    rows = load_plan(ROOT/'selection.json')
    if not all(eligible(row) for row in rows):
        raise ValueError('存在未确认或受保护的入口，请重新保存')
    return sorted(rows)


def link(row):
    from ok.child_session import host
    name = row[1]
    if Path(name).name != name or ':' in name or not name.lower().endswith('.lnk'):
        raise ValueError('非法快捷方式路径')
    return Path(host.startup_folder()) / name


def check_link(path, row):
    import pythoncom
    from win32com.shell import shell
    fingerprint = guard.fingerprint(path)
    shortcut = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                          shell.IID_IShellLink)
    shortcut.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path), 0)
    target = Path(shortcut.GetPath(shell.SLGP_RAWPATH)[0])
    if not target.is_absolute() or target.name.casefold() != row[2].casefold() or not target.is_file():
        raise ValueError('快捷方式目标已变化')
    return fingerprint


def package(family):
    import ctypes as c
    from ctypes import wintypes as w
    get = c.WinDLL('kernel32').GetPackagesByPackageFamily
    get.argtypes = [w.LPCWSTR, c.POINTER(w.UINT), c.POINTER(w.LPWSTR), c.POINTER(w.UINT), w.LPWSTR]
    count, size = w.UINT(), w.UINT()
    if get(family,c.byref(count),None,c.byref(size),None) != 122 or count.value != 1:
        raise ValueError('无法唯一确认应用包')
    names = (w.LPWSTR * count.value)()
    buf = c.create_unicode_buffer(size.value)
    if get(family,c.byref(count),names,c.byref(size),buf) or not names[0]:
        raise ValueError('无法核对包版本')
    return names[0]


def key(entry, write=False):
    import winreg
    path = RUN
    if entry['row'][0] == 'MSIX':
        family, task = entry['family'], entry['task']
        if any(not x or '\\' in x or '/' in x for x in (family,task)) or package(family) != entry['package']:
            raise ValueError('应用包身份已变化')
        path = guard.PREFIX + '\\' + family + '\\' + task
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0,
                          winreg.KEY_QUERY_VALUE | (winreg.KEY_SET_VALUE if write else 0))


def task_for(row):
    import win32com.client
    sid, accounts = inventory.task_accounts()
    path = row[1].replace('当前用户',sid)
    if not path.startswith('\\') or path.casefold().startswith('\\microsoft\\') or '..' in path:
        raise ValueError('不支持系统任务')
    folder, name = path.rsplit('\\',1)
    service = win32com.client.dynamic.Dispatch('Schedule.Service')
    service.Connect()
    task = service.GetFolder(folder or '\\').GetTask(name)
    d = task.Definition
    if (task.Path != path or d.Triggers.Count != 1 or d.Triggers.Item(1).Type != 9
            or not d.Triggers.Item(1).Enabled or (d.Triggers.Item(1).UserId or '').casefold() not in accounts
            or (d.Principal.UserId or '').casefold() not in accounts or d.Actions.Count != 1
            or d.Actions.Item(1).Type != 0 or inventory._exe(d.Actions.Item(1).Path) != row[2]):
        raise ValueError('任务身份或触发条件已变化')
    return task


def task_identity(xml):
    doc = ET.fromstring(xml)
    settings = doc.find('{*}Settings')
    enabled = settings.find('{*}Enabled')
    if enabled is not None:
        settings.remove(enabled)
    return ET.tostring(doc,encoding='unicode')


def run_value(k, name):
    import winreg
    try:
        return list(winreg.QueryValueEx(k,name))
    except FileNotFoundError:
        return None


class ShortcutVolumeError(ValueError):
    def __init__(self, message, *, entry=None):
        super().__init__(message)
        self.entry = list(entry) if entry is not None else None


def prepare(rows):
    import winreg
    if not rows or not all(eligible(r) for r in rows):
        raise ValueError('无效启动项')
    packages = list(isolation.package_records()) if any(r[0]=='MSIX' for r in rows) else []
    entries = []
    for row in rows:
        kind, name, exe = row
        entry = dict(row=list(row))
        if kind == '启动文件夹':
            path = link(row)
            entry.update(path=str(path), fingerprint=check_link(path,row))
            if entry['fingerprint']['volume'] != ROOT.stat().st_dev:
                # 保持同卷重命名，避免跨卷复制改变文件身份。日志仍在原位置。
                entry['local_hold'] = uuid.uuid4().hex
                try:
                    parked, volume = _new_local_hold(entry)
                except ShortcutVolumeError as exc:
                    raise ShortcutVolumeError(str(exc), entry=entry['row']) from exc
                # 实际暂存路径与卷身份写入加密日志；恢复和归档不再重新解析当前用户目录。
                entry.update(hold_path=str(parked), hold_volume=volume)
        elif kind == 'Run':
            with key(entry) as k:
                data = run_value(k,name)
            if (not data or data[1] not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ)
                    or inventory._run_exe(data[0]) != exe):
                raise ValueError('Run 内容已变更')
            entry['original'] = data
        elif kind == '登录任务':
            task = task_for(row)
            if not task.Enabled:
                raise ValueError('任务已停用，请刷新')
            entry['xml'] = task.Xml
        elif kind == 'MSIX':
            pkg, = [p for p in packages if (p['package']+' / '+p['id'],p['exe']) == (name,exe)]
            entry.update(family=pkg['family'], package=pkg['full'], task=pkg['id'])
            with key(entry) as k:
                state = guard.read(k)
            if state['values'].get('State') not in ([2,4],[0,4],[1,4]):
                raise ValueError('未知或策略管理的启动状态')
            entry['original'] = state
        entries.append(entry)
    return entries


def journal_path():
    return ROOT/'pending.json'


def backup(entries):
    import win32crypt
    data = json.dumps(entries,ensure_ascii=False).encode()
    protected = win32crypt.CryptProtectData(data,'ok-sp startup',None,None,None,1)
    guard.save(journal_path(),dict(version=2, data=base64.b64encode(protected).decode()))
    if read_backup()!=entries:
        raise ValueError('备份校验失败')


def read_backup():
    from ok.child_session import protocol
    import win32crypt
    saved = protocol.read_json(journal_path())
    if not saved or saved.get('version') not in (1, 2):
        raise ValueError('备份不可读')
    description, data = win32crypt.CryptUnprotectData(base64.b64decode(saved['data'],validate=True),None,None,None,1)
    entries = json.loads(data)
    if description!='ok-sp startup' or not entries or not all(eligible(e['row']) for e in entries):
        raise ValueError('备份身份不匹配')
    if saved['version'] == 1:
        # 旧日志的 started 也可能只是写入前的意图，不能据此重建 Run 或启用任务。
        for entry in entries:
            if entry.get('started') and not entry.get('done'):
                entry['intent'] = entry.pop('started')
    return entries


def unfinished(entry):
    return (entry.get('intent') or entry.get('started')) and not entry.get('done')


def _local_folder():
    from win32com.shell import shell, shellcon
    return Path(shell.SHGetFolderPath(0, shellcon.CSIDL_LOCAL_APPDATA, None, 0))


def _new_local_hold(entry):
    """Resolve the actual cross-volume staging path and volume before pinning them in the journal."""
    try:
        folder = _local_folder()
        name = f'ok-sp-{uuid.UUID(str(entry["local_hold"])).hex}.lnk.bak'
        if (not folder.is_absolute() or folder.is_symlink() or folder.is_junction()
                or not folder.is_dir()):
            raise ShortcutVolumeError('启动文件夹所在卷没有可用的安全暂存位置')
        volume = folder.stat().st_dev
        if (volume != entry['fingerprint']['volume']
                or folder.resolve().is_relative_to(Path(entry['path']).parent.resolve())):
            raise ShortcutVolumeError('启动文件夹所在卷没有可用的安全暂存位置')
    except ShortcutVolumeError:
        raise
    except Exception as exc:
        raise ShortcutVolumeError('无法读取本地应用数据目录') from exc
    return folder / name, int(volume)


def _stored_hold(entry):
    """Read the structurally valid staging path and volume pinned in the encrypted journal."""
    try:
        hold = uuid.UUID(str(entry['local_hold'])).hex
        path = Path(entry['hold_path'])
        volume = entry['hold_volume']
        if (not path.is_absolute() or path.name != f'ok-sp-{hold}.lnk.bak'
                or type(volume) is not int or volume != entry['fingerprint']['volume']):
            raise ShortcutVolumeError('启动项暂存记录无效')
    except ShortcutVolumeError:
        raise
    except Exception as exc:
        raise ShortcutVolumeError('启动项暂存记录无效') from exc
    return path, volume


def held(index, entry=None):
    if entry is None or 'local_hold' not in entry:
        return ROOT/f'held-{index}.lnk'
    path, volume = _stored_hold(entry)
    try:
        folder = path.parent
        if (not folder.is_absolute() or folder.is_symlink() or folder.is_junction()
                or not folder.is_dir() or folder.stat().st_dev != volume
                or folder.resolve().is_relative_to(Path(entry['path']).parent.resolve())):
            raise ShortcutVolumeError('启动文件夹所在卷的暂存位置已变化或不可用')
    except ShortcutVolumeError:
        raise
    except Exception as exc:
        raise ShortcutVolumeError('无法读取已记录的暂存目录') from exc
    return path


def transition(e, i, restore=False):
    import winreg
    row = e['row']
    kind, name, _ = row
    if kind == '启动文件夹':
        path = link(row)
        if str(path)!=e['path']:
            raise ValueError('启动目录变化')
        parked = held(i, e)
        src, dst = (parked, path) if restore else (path, parked)
        if restore and not os.path.lexists(src) and guard.fingerprint(dst)==e['fingerprint']:
            return
        if os.path.lexists(dst) or guard.fingerprint(src)!=e['fingerprint']:
            raise ValueError('快捷方式发生变化')
        src.rename(dst)
        e['started'] = True
        if guard.fingerprint(dst)!=e['fingerprint']:
            raise ValueError('快捷方式校验失败')
    elif kind == 'Run':
        with key(e,True) as k:
            value = run_value(k,name)
            if restore:
                if value==e['original']:
                    return
                if value is not None:
                    raise ValueError('已存在同名 Run 项')
                if not e.get('started'):
                    raise ValueError('无法确认 Run 项由本次接管删除')
                text, typ = e['original']
                winreg.SetValueEx(k,name,0,typ,text)
                if run_value(k,name)!=e['original']:
                    raise ValueError('Run 恢复失败')
            else:
                if value!=e['original']:
                    raise ValueError('Run 已变化')
                e['intent'] = True
                winreg.DeleteValue(k,name)
                e['started'] = True
    elif kind == '登录任务':
        task = task_for(row)
        if task_identity(task.Xml)!=task_identity(e['xml']):
            raise ValueError('任务已修改')
        if bool(task.Enabled) == restore:
            if restore:
                return
            raise ValueError('任务状态变化')
        if restore and not e.get('started'):
            raise ValueError('无法确认任务由本次接管禁用')
        e['intent'] = True
        task.Enabled = restore
        if bool(task.Enabled)!=restore:
            raise ValueError('未能切换任务')
        e['started'] = True
    elif kind == 'MSIX':
        original = e['original']
        if original['values']['State'] != [2,4]:
            return
        with key(e,True) as k:
            current = guard.read(k)
            # 只接管 State。若用户已自行恢复，不覆盖登录后变化的通知等字段。
            if restore and current['values'].get('State') == original['values']['State']:
                return
            if restore and not e.get('applied'):
                raise ValueError('缺少 MSIX 写入后的快照，保留当前配置待核对')
            if current != (e.get('applied') if restore else original):
                raise ValueError('应用包启动配置已变化')
            e['intent'] = True
            winreg.SetValueEx(k,'State',0,winreg.REG_DWORD,2 if restore else 0)
            result = guard.read(k)
            expected = dict(original['values'],State=[2 if restore else 0,4])
            if result['values']!=expected:
                raise ValueError('应用包写入验证失败')
            if not restore:
                e['applied'] = result
                e['started'] = True


def verify(entries):
    if not guard.idle():
        raise RuntimeError('会话已变化')
    for i,e in enumerate(entries):
        kind,name,_=e['row']
        if kind=='启动文件夹':
            valid = not os.path.lexists(link(e['row'])) and guard.fingerprint(held(i, e))==e['fingerprint']
        elif kind=='登录任务':
            task = task_for(e['row'])
            valid = not task.Enabled and task_identity(task.Xml)==task_identity(e['xml'])
        elif kind=='Run':
            with key(e) as k:
                valid = run_value(k,name) is None
        else:
            with key(e) as k:
                current = guard.read(k)
            valid = current == e.get('applied',e['original']) and current['values']['State'] in ([0,4],[1,4])
        if not valid:
            raise RuntimeError('启动入口复核失败')


def apply(entries):
    if journal_path().exists() or not guard.idle() or any(ROOT.glob('held-*.lnk')):
        raise RuntimeError('存在未恢复记录或其他会话')
    backup(entries)
    for i,e in enumerate(entries):
        if not guard.idle():
            raise RuntimeError('会话已变化')
        # 先落盘写入意图以便进程崩溃后恢复。内存只在通过预检并执行写入时标记，
        # 避免把预检失败（如用户刚删除 Run 项）当成本程序已修改。
        intent = entries.copy()
        intent[i] = dict(e, intent=True)
        backup(intent)
        try:
            transition(e, i)
        except Exception:
            backup(entries)
            guard.save(ROOT/'failed.json', {'name': e['row'][1], 'type': e['row'][0]})
            raise
        e.pop('intent', None)
        backup(entries)
    verify(entries)


def restore():
    if not guard.idle():
        return False
    entries=read_backup()
    conflicts=[]
    for i,e in reversed(list(enumerate(entries))):
        if not unfinished(e):
            continue
        try:
            transition(e,i,True)
        except Exception as exc:
            print('conflict',i,type(exc).__name__,flush=True)
            conflicts.append(e['row'][1])
        else:
            e['done']=True
            backup(entries)
    guard.save(ROOT/'result.json',dict(conflicts=conflicts))
    print('restore conflicts',len(conflicts),flush=True)
    if not conflicts:
        journal_path().unlink()
    return not conflicts


def restore_all():
    from src import child_game_settings
    try:
        if journal_path().exists():
            restore()
    finally:
        try:
            child_game_settings.restore(ROOT)
        except Exception as exc:
            print('game settings pending', type(exc).__name__, flush=True)


def supervise(parent, token):
    from ok.child_session import protocol, win_api
    import msvcrt
    import win32api
    import win32event
    if (isolation.LAB and not isolation.TAKEOVER) or uuid.UUID(token).hex != token:
        raise ValueError('不支持的启动项接管请求')
    with (ROOT/'worker.lock').open('a+b') as lock:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        def pending():
            return journal_path().exists() or (ROOT/'game-size.json').exists()
        if not parent:
            if pending():
                while not guard.idle():
                    time.sleep(2)
                restore_all()
            return
        owner = win32api.OpenProcess(0x100000,False,parent)
        if pending():
            raise RuntimeError('pending recovery')
        try:
            names = selected()
            if _request(names) != protocol.read_json(ROOT/(token+'.request')):
                raise ValueError('selection changed')
            (ROOT/'failed.json').unlink(missing_ok=True)
            try:
                prepared = prepare(names) if names else []
            except ShortcutVolumeError as exc:
                failed = {'reason': 'shortcut_volume'}
                if exc.entry:
                    failed.update(type=exc.entry[0], name=exc.entry[1])
                guard.save(ROOT/'failed.json', failed)
                raise
            if (ROOT/(token+'.end')).exists() or win32event.WaitForSingleObject(owner,0)!=258:
                return
            (ROOT/'result.json').unlink(missing_ok=True)
            if prepared:
                apply(prepared)
            else:
                verify([])
            (ROOT/(token+'.ready')).touch(exist_ok=False)
            print('disabled',len(names),flush=True)
            observed = False
            while win32event.WaitForSingleObject(owner,200)==258:
                if win_api.child_session_id() is not None:
                    observed = True
                # 登录尚未完成时，WTS 会话短暂出现又消失不能代表 RDP 连接已结束。
                if (ROOT/(token+'.end')).exists() or (observed and (ROOT/(token+'.connected')).exists() and guard.idle()):
                    break
        finally:
            owner.Close()
            if pending():
                # Never restore during a transient disconnect or WTS teardown.
                while True:
                    if guard.idle():
                        time.sleep(1)
                        if guard.idle():
                            break
                    time.sleep(.5)
                restore_all()
            for suffix in ('.request','.ready','.connected','.end'):
                (ROOT/(token+suffix)).unlink(missing_ok=True)


def launch(parent, token):
    ROOT.mkdir(parents=True,exist_ok=True)
    with (ROOT/'worker.log').open('ab') as log:
        return subprocess.Popen([sys.executable,'-I','-B','-X','utf8',str(Path(__file__).resolve()),
                                 str(parent),token],cwd=Path(__file__).resolve().parents[1],
                                stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                creationflags=subprocess.CREATE_NO_WINDOW)


def archive_conflicts():
    from ok.child_session import protocol
    import msvcrt
    with (ROOT/'worker.lock').open('a+b') as lock:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        result = protocol.read_json(ROOT/'result.json')
        if not guard.idle() or not result or not result.get('conflicts'):
            raise ValueError('没有可归档的冲突')
        entries = read_backup()
        remaining = [e['row'][1] for e in entries if unfinished(e)]
        if sorted(remaining)!=sorted(result['conflicts']):
            raise ValueError('恢复状态已变化')
        # 先记录归档位置，中断重试时继续使用同一目录。
        if 'archive' not in entries[0]:
            entries[0]['archive'] = uuid.uuid4().hex
            backup(entries)
        dest = ROOT / ('conflict-' + uuid.UUID(entries[0]['archive']).hex)
        dest.mkdir(exist_ok=True)
        if dest.is_symlink() or dest.is_junction():
            raise ValueError('归档目录不能是链接')
        for i,entry in enumerate(entries):
            if entry['row'][0] != '启动文件夹' or not unfinished(entry):
                continue
            if 'local_hold' in entry:
                # 保留跨盘冲突原件；即使暂存目录不可用也记录加密日志里的实际路径和核验状态。
                parked, volume = _stored_hold(entry)
                state = 'unavailable'
                try:
                    verified = held(i, entry)
                    if os.path.lexists(verified):
                        state = 'changed'
                        if verified.is_file() and guard.fingerprint(verified) == entry['fingerprint']:
                            state = 'verified'
                except (OSError, ValueError):
                    pass
                guard.save(dest/f'held-{i}.json', {'backup': str(parked), 'original': entry['path'],
                                                    'backup_volume': volume, 'backup_state': state})
            else:
                parked = held(i, entry)
                if parked.is_file():
                    parked.rename(dest/parked.name)
        journal_path().rename(dest/'pending.json')
        return dest


def recover():
    if journal_path().exists() or (ROOT/'game-size.json').exists():
        return launch(0,uuid.uuid4().hex)


def wait_for_ready(process, token, tab):
    from ok.child_session import protocol
    timeout = time.monotonic()+35

    def done():
        return ((ROOT/(token+'.ready')).exists() or process.poll() is not None
                or time.monotonic() >= timeout)

    if tab is None:
        while not done():
            time.sleep(.05)
    else:
        from ok.ui.qt.kit.dialogs import Dialog
        from PySide6.QtCore import QTimer
        progress = Dialog(tab,'正在接管启动项','正在核对身份、加密备份并临时禁用。取消后会自动回滚。',cancel_text='取消')
        progress.ok_button.hide()
        timer = QTimer(progress)
        timer.timeout.connect(lambda: progress.accept() if done() else None)
        timer.start(100)
        try:
            if not progress.exec() or tab._disposed:
                raise RuntimeError('已取消，正在回滚')
        finally:
            timer.stop()
            progress.deleteLater()
    if not (ROOT/(token+'.ready')).exists() or process.poll() is not None:
        failed = protocol.read_json(ROOT/'failed.json')
        if isinstance(failed, dict) and failed.get('reason') == 'shortcut_volume':
            if failed.get('name'):
                raise RuntimeError(f"{failed.get('type', '启动文件夹')} · {failed['name']} 无法安全暂存："
                                   '启动文件夹所在卷没有可用的可写本地应用数据目录。请检查目录权限或链接，'
                                   '或在管理启动项中取消勾选该快捷方式。')
            raise RuntimeError('启动文件夹所在盘无法安全暂存快捷方式。请检查本地应用数据目录，或在管理启动项中取消勾选启动文件夹项。')
        if isinstance(failed,dict):
            raise RuntimeError(f"{failed['type']} · {failed['name']}，请核对权限或文件占用")
        raise RuntimeError('准备失败，请检查入口权限和备份')


def _request(names):
    rows = [list(r) for r in names]
    if isolation.TAKEOVER:
        return rows
    if not rows or isolation.LAB:
        raise ValueError('未选择启动项或当前仅支持预览')
    return {'approved': rows}


def begin(names, tab=None):
    if journal_path().exists() or (ROOT/'game-size.json').exists():
        raise RuntimeError('仍有备份未恢复，请先在管理启动项中检查')
    if selected() != names:
        raise RuntimeError('选择已变化，请重新启动')
    if not names and not getattr(tab, 'settings', {}).get('backup_resolution'):
        return None
    if not isolation.TAKEOVER and getattr(tab, 'settings', {}).get('startup_isolation') is not True:
        raise ValueError('启动前隔离未开启')
    token = uuid.uuid4().hex
    guard.save(ROOT/(token+'.request'), _request(names))
    process = launch(os.getpid(), token)
    try:
        wait_for_ready(process, token, tab)
        verify(read_backup() if names else [])
        if process.poll() is not None:
            raise RuntimeError('恢复进程已退出')
        return token
    except BaseException:
        release(token)
        raise


def connected(token):
    (ROOT/(token+'.connected')).touch(exist_ok=True)


def release(token):
    if token:
        (ROOT/(token+'.end')).touch(exist_ok=True)


if __name__ == '__main__':
    supervise(int(sys.argv[1]),sys.argv[2])
