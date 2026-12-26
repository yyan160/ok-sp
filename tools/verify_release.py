"""校验正式发布目录和本地便携测试包。不读取、不改写玩家配置。

正式发布（CI）：  python tools/verify_release.py pyappify_dist
发布前源码检查：  python tools/verify_release.py --preflight --version v0.0.34
只读复核发布目录：python tools/verify_release.py --check-only pyappify_dist --version v0.0.34
本地便携测试包：  python tools/verify_release.py --portable 包.zip或解压目录 --version v0.0.34-beta.1

只有不带选项的 CI 用法会改动 pyappify_dist（移除两个上游脚本、重写索引和 SHA256SUMS），
其余用法只读。返回码 0 通过，1 校验失败，2 参数或环境错误。说明见 docs/release-check.md。
"""
import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zlib
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile


TEMPLATE_MANIFEST = '2768781b1c6f26f9a1d35eaf9e4c9cd47ed818be8382cf4a5d9386b5329f508b'

ROOT = Path(__file__).resolve().parents[1]
APP = 'ok-sp'
INDEX_NAME = 'ok-sp-win32-Windows-update.json'
TOP = 'ok-sp/'
BASE = TOP + 'data/apps/ok-sp/'
WORKING = BASE + 'working/'
LAUNCHER = TOP + 'ok-sp.exe'
SCRIPTS = {TOP + 'ok-sp.cmd', TOP + 'ok-sp-updater.cmd'}
REQUIRED = (LAUNCHER, BASE + 'pyappify-launcher.exe', BASE + 'python/pythonw.exe', BASE + 'app.json',
            BASE + 'pyappify-package.json', WORKING + 'main.py', WORKING + 'licenses/ok-script.txt',
            WORKING + 'src/config.py', WORKING + 'pyappify.yml', WORKING + 'assets/templates.sha256')
# 包里存在但不进受管清单的启动器状态文件。PyAppify 升级时从不写入或删除它们。
UNMANAGED = {'app.json', 'pyappify-package.json'}
# 升级保留用户设置：受管清单不能接管这些路径，否则升级会覆盖或删除玩家数据。
PROTECTED = ('app.json', 'update-settings.json', '.update/', 'repo/', 'working/configs/',
             'working/logs/', 'working/screenshots/', 'working/reports/')
VERSION_RE = re.compile(r'v\d+\.\d+\.\d+(?:-beta\.\d+)?')
# 包名里的版本标记：只用 ASCII 字母数字判断边界（中文、下划线都算分隔），不分大小写，
# beta 与序号之间可用 . _ - 或不分隔。不带 v 的数字须有三段，ISO 日期先剔除。
LABEL_RE = re.compile(r'''(?<![A-Za-z0-9.])(?:
      (?:v(?P<tagged>\d+(?:\.\d+)+)|(?P<bare>\d+(?:\.\d+){2,}))(?:[._-]?beta[._-]?(?P<beta>\d+))?
    | beta[._-]?(?P<lone>\d+)
    )(?![A-Za-z0-9]|\.\d)''', re.I | re.X)
DATE_RE = re.compile(r'(?<![0-9])(?:19|20)\d\d([._-])\d{1,2}\1\d{1,2}(?![0-9])')
# 通用模板和旅馆角色图另按清单核对；其余随包图片只允许下列已审核文件。
IMAGES = {'assets/ok-sp.png', 'docs/daily-ui.png'}
IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.jfif', '.bmp', '.webp', '.gif', '.tif', '.tiff', '.heic', '.heif', '.avif')
ARCHIVE_EXT = ('.zip', '.7z', '.rar', '.tar', '.gz', '.tgz', '.bz2', '.xz')
MEDIA_EXT = ('.mp4', '.mkv', '.avi', '.mov', '.webm', '.flv', '.dmp')
LOG_RE = re.compile(r'\.log(\.\d+)?$')
SECRET_NAMES = {'.env', 'id_rsa', 'id_ed25519', '.git-credentials', '.netrc', '.pypirc',
                'update-settings.json', 'official_launcher.txt'}
SECRET_EXT = ('.pem', '.key', '.pfx', '.p12', '.kdbx', '.ppk')
PRIVATE_NAMES = {'configs', 'logs', 'reports', 'screenshots', 'cache', 'recordings'}
# 包内只允许这些位置。python/ 根目录按公开 v0.0.33 包中 PyAppify 内置解释器的实际内容列出。
TOP_DIRS = {TOP, TOP + 'data/', TOP + 'data/apps/', BASE}
BASE_FILES = {'app.json', 'pyappify-package.json', 'pyappify-launcher.exe'}
PYTHON_ROOT = re.compile(r'(DLLs|Lib|Scripts|tcl|libs|include)/|python[0-9w]*\.(exe|dll)|vcruntime\d+(_\d+)?\.dll'
                         r'|LICENSE\.txt|__install__\.json|python\d+\._pth|python\d+\.zip')
RESERVED = re.compile(r'(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?', re.I)
MAGIC = (('未授权原始素材或截图', (b'\x89PNG', b'\xff\xd8\xff', b'GIF87a', b'GIF89a', b'II*\0', b'MM\0*')),
         ('压缩包', (b'PK\x03\x04', b'7z\xbc\xaf', b'Rar!', b'\x1f\x8b')))


def verify_admin_launcher(data):
    """读取 Windows 原生启动器的 UAC 清单，不执行启动器。"""
    if sys.platform != 'win32':
        raise ValueError('启动器权限清单须在 Windows 校验')
    import ctypes
    import xml.etree.ElementTree as ET
    from ctypes import wintypes
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.LoadLibraryExW.argtypes = (wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD)
    api.LoadLibraryExW.restype = wintypes.HMODULE
    api.FindResourceW.argtypes = (wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p)
    api.FindResourceW.restype = ctypes.c_void_p
    api.LoadResource.argtypes = (wintypes.HMODULE, ctypes.c_void_p)
    api.LoadResource.restype = ctypes.c_void_p
    api.LockResource.argtypes = (ctypes.c_void_p,)
    api.LockResource.restype = ctypes.c_void_p
    api.SizeofResource.argtypes = (wintypes.HMODULE, ctypes.c_void_p)
    api.SizeofResource.restype = wintypes.DWORD
    api.FreeLibrary.argtypes = (wintypes.HMODULE,)
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/'verify-launcher.exe'
        path.write_bytes(data)
        handle = api.LoadLibraryExW(str(path), None, 2)
        if not handle:
            raise ValueError('无法以数据方式读取原生 EXE')
        try:
            resource = api.FindResourceW(handle, 1, 24)
            if not resource:
                raise ValueError('缺少 Windows 应用清单')
            size = api.SizeofResource(handle, resource)
            pointer = api.LockResource(api.LoadResource(handle, resource))
            if not size or not pointer:
                raise ValueError('无法读取 Windows 应用清单')
            manifest = ET.fromstring(ctypes.string_at(pointer, size))
            level = manifest.find('.//{urn:schemas-microsoft-com:asm.v3}requestedExecutionLevel')
            if level is None or level.get('level') != 'requireAdministrator' or level.get('uiAccess') != 'false':
                raise ValueError('启动器未声明管理员权限')
        finally:
            api.FreeLibrary(handle)


def approved_templates(manifest):
    """从已核对摘要的清单读取所有模板，按识别名去重。"""
    if hashlib.sha256(manifest).hexdigest() != TEMPLATE_MANIFEST:
        raise ValueError('模板清单与审核版本不符')
    approved = {}
    keys = set()
    for row in manifest.decode('ascii').splitlines():
        if not row.strip():
            continue
        digest, name = row.split('  ')
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('非法模板摘要')
        match = re.fullmatch(r'(sp_auto_[a-zA-Z0-9_]+)_1920x1080_\d+_\d+\.png', name)
        if not match:
            raise ValueError('非法模板名')
        key = match[1].casefold()
        if key in keys:
            raise ValueError('模板识别名重复')
        keys.add(key)
        approved[name] = digest
    if not approved:
        raise ValueError('模板清单为空')
    return approved


def _few(items, limit=5):
    items = sorted(items)
    return '、'.join(items[:limit]) + (f' 等 {len(items)} 项' if len(items) > limit else '')


def verify_templates(bundle, base):
    """只允许逐张复核、获准随包分发的识别裁图。返回模板数。"""
    prefix = base + 'working/assets/templates/'
    manifest = bundle.read(base + 'working/assets/templates.sha256')
    approved = {prefix + name: digest for name, digest in approved_templates(manifest).items()}
    present = [name for name in bundle.namelist()
               if name.replace(chr(92), '/').lower().startswith(prefix) and not name.endswith('/')]
    if len(present) != len(set(present)):
        raise ValueError('发布包识别模板重复')
    if set(present) != set(approved):
        missing = [n[len(prefix):] for n in set(approved) - set(present)]
        extra = [n[len(prefix):] for n in set(present) - set(approved)]
        raise ValueError('发布包识别模板缺失或混入未授权文件'
                         + (f'；缺 {_few(missing)}' if missing else '') + (f'；多 {_few(extra)}' if extra else ''))
    changed = [name[len(prefix):] for name, digest in approved.items()
               if hashlib.sha256(bundle.read(name)).hexdigest() != digest]
    if changed:
        raise ValueError(f'模板内容与审核版本不符：{_few(changed)}')
    managed = json.loads(bundle.read(base+'pyappify-package.json'))['files']
    stale = [name[len(prefix):] for name, digest in approved.items()
             if managed.get(name[len(base):], {}).get('sha256') != digest]
    if stale:
        raise ValueError(f'自动更新清单未完整收录授权模板：{_few(stale)}')
    return len(approved)


def git_blob(data):
    return hashlib.sha1(b'blob %d\0' % len(data) + data).hexdigest()


def source_tree(root=ROOT, ref='HEAD'):
    """{路径: git blob 摘要}，取自发布提交而不是工作区，未提交的改动不算源码。"""
    try:
        out = subprocess.run(['git', '-C', str(root), 'ls-tree', '-r', '-z', '--full-tree', ref],
                             check=True, capture_output=True).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise RuntimeError(f'无法读取源码提交 {ref}') from error
    tree = {}
    for row in out.split(b'\0'):
        if not row:
            continue
        meta, path = row.split(b'\t', 1)
        mode, kind, digest = meta.decode().split()
        if kind != 'blob' or mode == '120000':
            raise RuntimeError(f'源码含子模块或链接，无法核对：{path.decode()}')
        tree[path.decode()] = digest
    if not tree:
        raise RuntimeError(f'源码提交 {ref} 为空')
    return tree


def channel_of(version):
    if not re.fullmatch(VERSION_RE, version or ''):
        raise ValueError(f'目标版本须为 vX.Y.Z 或 vX.Y.Z-beta.N：{version}')
    return 'beta' if '-beta.' in version else 'stable'


def check_channel(version, channel):
    kind = channel_of(version)
    if channel not in ('stable', 'beta'):
        raise ValueError(f'未知发布通道 {channel}')
    if kind == 'beta' and channel == 'stable':
        raise ValueError(f'测试版 {version} 不能进入稳定通道')
    if kind == 'stable' and channel == 'beta':
        raise ValueError(f'正式版本号 {version} 不能按测试通道发布，测试版请用 -beta.N')
    return channel


def parse_labels(label):
    """包名或目录名中的版本标记：(规范化后的版本或 beta.N, 无法解析的标记)。"""
    found, unreadable = [], []
    for match in LABEL_RE.finditer(DATE_RE.sub(' ', label)):
        if match['lone']:
            found.append(f'beta.{match["lone"]}')
            continue
        numbers = match['tagged'] or match['bare']
        if numbers.count('.') != 2:
            unreadable.append(match[0])
            continue
        found.append('v' + numbers + (f'-beta.{match["beta"]}' if match['beta'] else ''))
    return found, unreadable


def label_versions(label):
    return parse_labels(label)[0]


def label_matches(found, version):
    return found == version if found.startswith('v') else version.endswith('-' + found)


def config_facts(text):
    """从 src/config.py 读出源码版本、界面显示版本和 MCP 开关，不执行代码。"""
    tree = ast.parse(text)
    version = None
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id == 'VERSION'
                and isinstance(node.value, ast.Constant)):
            version = node.value.value
    shown, mcp = [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values):
            if not isinstance(key, ast.Constant):
                continue
            if key.value == 'version':
                shown.append(version if isinstance(value, ast.Name) and value.id == 'VERSION'
                             else getattr(value, 'value', '?'))
            if key.value == 'mcp':
                enabled = [v for k, v in zip(getattr(value, 'keys', []), getattr(value, 'values', []))
                           if isinstance(k, ast.Constant) and k.value == 'enabled']
                mcp.append(len(enabled) == 1 and isinstance(enabled[0], ast.Constant)
                           and enabled[0].value is False)
    return version, shown, mcp


def config_version_errors(text, version, where):
    source, shown, _ = config_facts(text)
    errors = []
    if source != version:
        errors.append(f'{where} VERSION 为 {source}')
    if not shown or any(v != version for v in shown):
        errors.append(f'{where} 界面显示版本为 {"、".join(map(str, shown)) or "未设置"}')
    return errors


def config_mcp_errors(text, where):
    return [] if config_facts(text)[2] == [True] else [f'{where} 未在配置中关闭 MCP']


def check_admin_yaml(text, where):
    text = text.replace('\r\n', '\n')
    if not re.search(r'(?m)^uac: true$', text) or not re.search(r'(?m)^    admin: true$', text):
        return [f'{where} 未启用管理员运行']
    return []


def path_problem(name):
    """Windows 上会改名、合并或越界的路径。目录条目以 / 结尾。"""
    if '\\' in name:
        return '含反斜杠'
    if name.startswith('/'):
        return '绝对路径'
    for part in (name[:-1] if name.endswith('/') else name).split('/'):
        if part in ('', '.', '..'):
            return '含空、. 或 .. 路径段'
        if part[-1] in '. ':
            return '路径段以点或空格结尾'
        if re.search(r'[:<>"|?*\x00-\x1f]', part):
            return '含 Windows 不允许的字符'
        if RESERVED.fullmatch(part):
            return '含 Windows 保留名'
    return None


def allowed_entry(name, allow_scripts):
    """包内条目只能是启动器、受管应用目录下的已知根条目，大小写须完全一致。"""
    if name in TOP_DIRS or name == LAUNCHER or (allow_scripts and name in SCRIPTS):
        return True
    if not name.startswith(BASE):
        return False
    rel = name[len(BASE):]
    if rel in BASE_FILES or rel in ('working/', 'python/') or rel.startswith('working/'):
        return True
    if rel.startswith('python/'):
        sub = rel[len('python/'):]
        return bool(PYTHON_ROOT.fullmatch(sub.split('/')[0] + ('/' if '/' in sub else '')))
    return False


class ZipBundle:
    def __init__(self, path):
        self.zip = ZipFile(path)
        self.label = Path(path).name
        self.siblings = []

    def namelist(self):
        return self.zip.namelist()

    def entries(self, raw=False):
        """[(名称, file|dir|link)]。raw=True 时给出条目原名：Windows 上 zipfile 会把反斜杠换成 /、
        在 NUL 处截断，只有 orig_filename 保留原样。"""
        return [(i.orig_filename if raw else i.filename,
                 'link' if stat.S_ISLNK(i.external_attr >> 16) else 'dir' if i.filename.endswith('/') else 'file')
                for i in self.zip.infolist()]

    def read(self, name):
        return self.zip.read(name)

    def size(self, name):
        return self.zip.getinfo(name).file_size

    def integrity(self):
        names = self.zip.namelist()
        errors = ['压缩包含重复条目'] if len(names) != len(set(names)) else []
        broken = {}
        for info in self.zip.infolist():
            if info.filename.endswith('/'):
                continue
            try:
                with self.zip.open(info) as stream:
                    while stream.read(1 << 20):
                        pass
            except Exception as error:  # 损坏、加密或不支持的压缩方式都按失败报告
                broken[info.filename] = f'{type(error).__name__}: {error}'
        if broken:
            first = min(broken)
            errors.append(f'条目无法读取 {_few(broken)}（{first}：{broken[first]}）')
        return errors

    def close(self):
        self.zip.close()


class DirBundle:
    """已解压的本地便携包，路径按 ZIP 内的 ok-sp/ 前缀呈现。只读。"""

    def __init__(self, path):
        path = Path(path)
        nested = not (path/'ok-sp.exe').is_file() and (path/'ok-sp').is_dir()
        self.root = path/'ok-sp' if nested else path
        # 解压目录常为「包名/ok-sp」，此时取上一级目录名作为包名，并报告与 ok-sp/ 并列的其他文件。
        self.label = path.name if nested or path.name != 'ok-sp' else f'{path.parent.name}/{path.name}'
        self.siblings = sorted(p.name + ('/' if p.is_dir() and not p.is_symlink() else '')
                               for p in path.iterdir() if p.name != 'ok-sp') if nested else []

    def entries(self, raw=False):
        out = []
        for folder, dirs, files in os.walk(self.root, followlinks=False):
            base = Path(folder)
            for name in sorted(dirs):
                rel = TOP + (base/name).relative_to(self.root).as_posix()
                out.append((rel, 'link') if (base/name).is_symlink() else (rel + '/', 'dir'))
            for name in sorted(files):
                rel = TOP + (base/name).relative_to(self.root).as_posix()
                out.append((rel, 'link' if (base/name).is_symlink() else 'file'))
        return out

    def namelist(self):
        return [name for name, kind in self.entries() if kind == 'file']

    def _path(self, name):
        if not name.startswith(TOP) or '..' in name.split('/'):
            raise KeyError(name)
        return self.root/name[len(TOP):]

    def read(self, name):
        return self._path(name).read_bytes()

    def size(self, name):
        return self._path(name).stat().st_size

    def integrity(self):
        return []

    def close(self):
        pass


class Report:
    """逐项记录，单项失败不影响后续检查，最后汇总。"""

    def __init__(self, title):
        self.title, self.rows = title, []

    def run(self, name, fn, *args):
        try:
            detail = fn(*args)
        except ValueError as error:
            self.rows.append((name, '失败', str(error) or type(error).__name__))
            return None
        except Exception as error:  # 损坏的包（zlib、加密、读写错误、结构不符）也只记为本项失败
            self.rows.append((name, '失败', f'{type(error).__name__}: {error}'))
            return None
        if isinstance(detail, list):
            if detail:
                self.rows.append((name, '失败', '；'.join(detail)))
                return None
            detail = ''
        self.rows.append((name, '通过', detail or ''))
        return detail

    def skip(self, name, reason):
        self.rows.append((name, '跳过', reason))

    @property
    def failures(self):
        return [row for row in self.rows if row[1] == '失败']

    @property
    def ok(self):
        return not self.failures

    def text(self):
        lines = [self.title]
        lines += [f'- [{status}] {name}' + (f'：{detail}' if detail else '') for name, status, detail in self.rows]
        lines.append(f'结果：{"通过" if self.ok else "失败"}（{len(self.failures)} 项失败）')
        return '\n'.join(lines)

    def raise_if_failed(self):
        if not self.ok:
            raise ValueError('；'.join(f'{name}：{detail}' for name, _, detail in self.failures))


def _object(value, what):
    if not isinstance(value, dict):
        raise ValueError(f'{what} 不是 JSON 对象')
    return value


def _json(bundle, name):
    return _object(json.loads(bundle.read(name).decode('utf-8-sig')), name.rsplit('/', 1)[-1])


def check_layout(bundle, allow_scripts):
    """路径必须唯一、合法且位于已知位置，否则 Working/、working./ 等别名会绕过源码比对。"""
    errors = bundle.integrity()
    entries = bundle.entries()
    problems = {}
    for name, kind in bundle.entries(raw=True):
        reason = path_problem(name) or ('符号链接' if kind == 'link' else None)
        if reason:
            problems.setdefault(reason, []).append(name.replace('\x00', '\\x00'))
    errors += [f'{reason} {_few(names)}' for reason, names in problems.items()]
    folded = {}
    for name, _ in entries:
        folded.setdefault(name.rstrip('/').casefold(), []).append(name)
    clashes = [name for names in folded.values() if len(names) > 1 for name in names]
    if clashes:
        errors.append(f'大小写不同或重复的同名条目 {_few(set(clashes))}')
    files = {name for name, kind in entries if kind == 'file'}
    missing = [p for p in REQUIRED if p not in files]
    if missing:
        errors.append(f'缺少 {_few(missing)}')
    stray = [name for name, _ in entries if not allowed_entry(name, allow_scripts)]
    if stray:
        errors.append(f'未知位置的条目 {_few(stray)}')
    if bundle.siblings:
        errors.append(f'测试包目录中 ok-sp/ 以外还有 {_few(bundle.siblings)}')
    return errors or f'{len(entries)} 个条目'


def check_versions(bundle, version, label, channel):
    """统一比较目标版本与包内每一处版本。"""
    errors = []
    meta = _json(bundle, BASE + 'pyappify-package.json')
    app = _json(bundle, BASE + 'app.json')
    if meta.get('version') != version:
        errors.append(f'pyappify-package.json 为 {meta.get("version")}')
    if app.get('current_version') != version:
        errors.append(f'启动器 app.json 为 {app.get("current_version")}')
    for key in ('app_starting_version', 'update_target_version'):
        if app.get(key) not in (None, version):
            errors.append(f'启动器 app.json {key} 为 {app.get(key)}')
    errors += config_version_errors(bundle.read(WORKING + 'src/config.py').decode('utf8'), version, '打包源码')
    found, unreadable = parse_labels(label)
    for item in found:
        if not label_matches(item, version):
            errors.append(f'包名 {label} 标为 {item}')
    if unreadable:
        errors.append(f'包名 {label} 含无法识别的版本 {"、".join(unreadable)}')
    method = app.get('update_method', 'AUTO_UPDATE')
    if channel == 'stable' and method == 'AUTO_UPDATE_PRE_RELEASE':
        errors.append('正式包的启动器默认跟随测试版更新')
    elif method not in ('MANUAL_UPDATE', 'AUTO_UPDATE', 'AUTO_UPDATE_PRE_RELEASE'):
        errors.append(f'启动器 app.json update_method 为 {method!r}，PyAppify 无法识别')
    if errors:
        return [f'目标 {version}，但 ' + '；'.join(errors)]
    return f'{version}（{channel}）'


def check_identity(bundle):
    meta = _json(bundle, BASE + 'pyappify-package.json')
    errors = []
    for key, value in (('app', APP), ('platform', 'win32'), ('profile', 'Windows'), ('index_name', INDEX_NAME)):
        if meta.get(key) != value:
            errors.append(f'pyappify-package.json {key} 为 {meta.get(key)}')
    sources = _object(meta.get('update'), 'pyappify-package.json update').get('sources')
    if not isinstance(sources, list) or {'type': 'github', 'repo': 'Xicheng-Z/ok-sp'} not in sources:
        errors.append('未启用项目 GitHub 源')
    return errors


def check_managed(bundle):
    """受管文件清单与包内文件一一对应，大小和摘要一致，且不接管玩家数据。"""
    meta = _json(bundle, BASE + 'pyappify-package.json')
    managed = meta.get('files')
    if not isinstance(managed, dict) or not managed:
        raise ValueError('pyappify-package.json 缺少受管文件清单')
    present = {n[len(BASE):] for n in bundle.namelist() if n.startswith(BASE) and not n.endswith('/')}
    errors = []
    bad = [p for p in managed if PurePosixPath(p).is_absolute() or '..' in p.split('/') or '\\' in p]
    protected = [p for p in managed if p in UNMANAGED or p.lower().startswith(PROTECTED)]
    if bad:
        errors.append(f'受管清单含越界路径 {_few(bad)}')
    if protected:
        errors.append(f'受管清单接管了玩家数据或启动器状态 {_few(protected)}，升级会覆盖用户设置')
    missing = set(managed) - present
    extra = present - set(managed) - UNMANAGED
    if missing:
        errors.append(f'清单有、包内缺 {_few(missing)}')
    if extra:
        errors.append(f'包内有、清单未登记 {_few(extra)}')
    changed, incomplete = [], []
    for path in sorted(set(managed) & present):
        record = managed[path]
        name = BASE + path
        if (not isinstance(record, dict) or not isinstance(record.get('size'), int)
                or not isinstance(record.get('sha256'), str)):
            incomplete.append(path)
        elif record['size'] != bundle.size(name) or record['sha256'] != hashlib.sha256(bundle.read(name)).hexdigest():
            changed.append(path)
    if incomplete:
        errors.append(f'清单记录缺少大小或摘要 {_few(incomplete)}')
    if changed:
        errors.append(f'大小或摘要与清单不符 {_few(changed)}')
    return errors or f'{len(managed)} 个受管文件'


def check_source(bundle, source):
    """working/ 须与发布提交逐文件一致（允许 Windows 检出的 CRLF），旧文件和漏文件都会失败。"""
    present = {n[len(WORKING):] for n in bundle.namelist() if n.startswith(WORKING) and not n.endswith('/')}
    errors = []
    extra, missing = present - set(source), set(source) - present
    if extra:
        errors.append(f'混入发布提交以外的文件 {_few(extra)}')
    if missing:
        errors.append(f'缺少发布提交中的文件 {_few(missing)}')
    changed = []
    for path in sorted(present & set(source)):
        data = bundle.read(WORKING + path)
        if source[path] not in (git_blob(data), git_blob(data.replace(b'\r\n', b'\n'))):
            changed.append(path)
    if changed:
        errors.append(f'与发布提交内容不同 {_few(changed)}')
    return errors or f'{len(present)} 个源码文件'


def check_templates(bundle):
    return f'{verify_templates(bundle, BASE)} 张，按审核清单逐个核对名称、内容和摘要'


def check_characters(bundle, source):
    """旅馆角色图与发布提交逐张一致，自动更新清单收录同一内容。"""
    prefix = 'assets/chars/'
    expected = {p for p in source if p.startswith(prefix) and p.lower().endswith('.png')}
    if not expected:
        raise ValueError('发布提交缺少旅馆角色识别图')
    present = {n[len(WORKING):] for n in bundle.namelist()
               if n.startswith(WORKING + prefix) and not n.endswith('/')}
    managed = _object(_json(bundle, BASE + 'pyappify-package.json').get('files'), 'pyappify-package.json files')
    errors = []
    if present - expected:
        errors.append(f'混入未登记的角色图 {_few(present - expected)}')
    if expected - present:
        errors.append(f'缺少角色图 {_few(expected - present)}')
    wrong = []
    for path in sorted(expected & present):
        data = bundle.read(WORKING + path)
        if (git_blob(data) != source[path]
                or (managed.get('working/' + path) or {}).get('sha256') != hashlib.sha256(data).hexdigest()):
            wrong.append(path)
    if wrong:
        errors.append(f'旅馆角色图或更新清单不符 {_few(wrong)}')
    return errors or f'{len(expected)} 张'


def private_reason(name):
    """分发包不能带的文件或目录，返回原因；None 表示允许。目录条目以 / 结尾。"""
    path = name.replace(chr(92), '/')
    is_dir = path.endswith('/')
    low = path.lower().rstrip('/')
    parts = low.split('/')
    leaf = parts[-1]
    python = (BASE + 'python/').lower()
    in_python = low.startswith(python)
    if '.git' in parts:
        return '仓库元数据'
    if 'pending-archive' in parts or re.fullmatch(r'daily-pending[^/]*\.json|estate-pending[^/]*\.txt', leaf):
        return '待核验或归档记录'
    if leaf in SECRET_NAMES or leaf.startswith('.env.'):
        return '凭据或本机设置'
    if not is_dir and leaf.endswith(SECRET_EXT) and not (in_python and leaf == 'cacert.pem'):
        return '凭据'
    if not is_dir and (LOG_RE.search(leaf) or leaf.endswith(MEDIA_EXT) or (not in_python and leaf.endswith('.ts'))):
        return '日志或录像'
    # 包根、应用根、解释器根和 working 根下的个人目录；解释器更深处是第三方包，不按目录名判断。
    for prefix in (TOP, BASE, BASE + 'python/', WORKING):
        prefix = prefix.lower()
        if low.startswith(prefix) and low[len(prefix):].split('/')[0] in PRIVATE_NAMES:
            return '个人配置、日志、截图或报告'
    if is_dir:
        return None
    parent = low.rsplit('/', 1)[0] + '/'
    if parent in {p.lower() for p in (TOP, BASE, BASE + 'python/')}:
        if leaf.endswith(IMAGE_EXT):
            return '未授权原始素材或截图'
        if leaf.endswith(ARCHIVE_EXT) and not re.fullmatch(r'python\d+\.zip', leaf):
            return '压缩包'
    if not low.startswith(WORKING.lower()):
        return None
    rel = path[len(WORKING):]
    if re.match(r'tasks/[^/]+/(log\.md$|local/)', rel.lower()):
        return '本地任务日志或私人素材'
    if leaf.endswith(ARCHIVE_EXT):
        return '压缩包'
    if leaf.endswith(IMAGE_EXT) and not exempt_image(rel):
        return '未授权原始素材或截图'
    return None


def exempt_image(rel):
    return rel.startswith(('assets/templates/', 'assets/chars/')) or rel in IMAGES


def magic_reason(data):
    """按文件头识别图片、录像和压缩包，扩展名改了也能发现。"""
    for reason, heads in MAGIC:
        if data.startswith(heads):
            return reason
    if data[:4] == b'RIFF' and data[8:12] in (b'WEBP', b'AVI '):
        return '未授权原始素材或截图'
    if data[4:8] == b'ftyp':
        return '日志或录像'
    return None


def check_private(bundle):
    """按路径检查所有条目，并按文件头检查 working/ 中除已审核图片以外的文件。不扫描文件正文中的凭据。"""
    found = {}
    for name, kind in bundle.entries():
        reason = private_reason(name)
        if not reason and kind == 'file' and name.startswith(WORKING) and not exempt_image(name[len(WORKING):]):
            reason = magic_reason(bundle.read(name)[:16])
        if reason:
            found.setdefault(reason, []).append(name)
    return [f'{reason}：{_few(names)}' for reason, names in found.items()]


def check_runtime(bundle, exe_manifest):
    """保留现有要求：正式包关闭 MCP，启动器和配置以管理员运行，原生启动器与受管副本一致。"""
    errors = config_mcp_errors(bundle.read(WORKING + 'src/config.py').decode('utf8'), '打包源码')
    errors += check_admin_yaml(bundle.read(WORKING + 'pyappify.yml').decode('utf8'), 'pyappify.yml')
    app = _json(bundle, BASE + 'app.json')
    profile = [p for p in app.get('profiles', []) if p.get('name') == app.get('current_profile', 'Windows')]
    if len(profile) != 1 or profile[0].get('admin') is not True:
        errors.append('启动器 app.json 当前配置未以管理员运行')
    launcher = bundle.read(LAUNCHER)
    managed = _object(_json(bundle, BASE + 'pyappify-package.json').get('files'), 'pyappify-package.json files')
    if (not launcher.startswith(b'MZ') or launcher != bundle.read(BASE + 'pyappify-launcher.exe')
            or hashlib.sha256(launcher).hexdigest() != (managed.get('pyappify-launcher.exe') or {}).get('sha256')):
        errors.append('原生启动器和受管副本不匹配')
    if errors:
        return errors
    if exe_manifest:
        verify_admin_launcher(launcher)
        return 'MCP 关闭，管理员运行，EXE 清单已核对'
    return 'MCP 关闭，管理员运行；EXE 清单需在 Windows 核对'


def inspect_bundle(report, bundle, version, channel, source, *, allow_scripts, exe_manifest):
    report.run('包结构', check_layout, bundle, allow_scripts)
    report.run('版本一致', check_versions, bundle, version, bundle.label, channel)
    report.run('包标识与更新源', check_identity, bundle)
    report.run('受管文件清单', check_managed, bundle)
    report.run('源码与发布提交一致', check_source, bundle, source)
    report.run('通用模板', check_templates, bundle)
    report.run('旅馆角色图', check_characters, bundle, source)
    report.run('拒绝个人数据', check_private, bundle)
    report.run('运行要求', check_runtime, bundle, exe_manifest)
    if not exe_manifest:
        report.skip('EXE 管理员清单', '非 Windows 环境，未读取 PE 资源')


def _digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def installer_names(version):
    plain = version.removeprefix('v')
    return [f'ok-sp-win32-Windows-setup-{plain}.exe', f'ok-sp-win32-Windows-setup-{plain}-http-update.exe']


def check_index(folder, version):
    """更新索引与 ZIP 的文件名、大小、摘要一致。"""
    index_path, archive = folder/INDEX_NAME, folder/f'ok-sp-win32-Windows-full-{version}.zip'
    if not index_path.is_file() or not archive.is_file():
        raise ValueError(f'缺少 {INDEX_NAME} 或 {archive.name}')
    index = _object(json.loads(index_path.read_text(encoding='utf8')), INDEX_NAME)
    errors = []
    for key, value in (('app', APP), ('platform', 'win32'), ('profile', 'Windows'), ('version', version)):
        if index.get(key) != value:
            errors.append(f'更新索引 {key} 为 {index.get(key)}，应为 {value}')
    full = _object(index.get('full'), f'{INDEX_NAME} full')
    if full.get('file') != archive.name:
        errors.append(f'更新索引指向 {full.get("file")}，应为 {archive.name}')
    if full.get('size') != archive.stat().st_size:
        errors.append(f'更新索引大小 {full.get("size")} 与 ZIP {archive.stat().st_size} 不符')
    if full.get('sha256') != _digest(archive):
        errors.append('更新索引摘要与 ZIP 不符')
    others = [p.name for p in folder.glob('ok-sp-win32-Windows-full-*.zip') if p != archive]
    if others:
        errors.append(f'目录中混有其他版本的 ZIP {_few(others)}')
    return errors or f'{archive.name} {archive.stat().st_size} 字节'


def check_installers(folder, version, channel):
    """正式版须有两个可区分的 PE 安装包，测试版不能带安装包。"""
    found = sorted(p.name for p in folder.glob('ok-sp-win32-Windows-setup-*.exe'))
    expected = installer_names(version) if channel == 'stable' else []
    if found != sorted(expected):
        if channel == 'beta':
            return [f'测试版不应生成安装包 {_few(found)}']
        return [f'安装包应为 {_few(expected)}，实际 {_few(found) or "无"}']
    hashes = set()
    for name in expected:
        with (folder/name).open('rb') as stream:
            if stream.read(2) != b'MZ':
                return [f'安装程序格式错误 {name}']
            stream.seek(0x3c)
            stream.seek(int.from_bytes(stream.read(4), 'little'))
            if stream.read(4) != b'PE\0\0':
                return [f'缺少 PE 文件头 {name}']
        hashes.add(_digest(folder/name))
    if len(hashes) != len(expected):
        return ['两个安装包内容相同，无法区分更新方式']
    return f'{len(expected)} 个安装包' if expected else '测试版无安装包'


def sum_names(version, channel):
    return (installer_names(version) if channel == 'stable' else []) + [
        f'ok-sp-win32-Windows-full-{version}.zip', INDEX_NAME]


def expected_sums(folder, version, channel):
    return ''.join(f'{_digest(folder/name)}  {name}\n' for name in sum_names(version, channel))


def check_sums(folder, version, channel):
    path = folder/'SHA256SUMS.txt'
    if not path.is_file():
        return ['缺少 SHA256SUMS.txt']
    missing = [name for name in sum_names(version, channel) if not (folder/name).is_file()]
    if missing:
        return [f'缺少附件，无法核对校验和 {_few(missing)}']
    if path.read_text(encoding='ascii') != expected_sums(folder, version, channel):
        return ['SHA256SUMS.txt 与附件不符']
    return f'{len(path.read_text(encoding="ascii").splitlines())} 个附件'


def inspect_release(folder, version, channel=None, *, source=None, exe_manifest=None, allow_scripts=False):
    """只读核对正式发布目录：附件、索引、校验和与完整 ZIP 内容。"""
    folder = Path(folder)
    channel = channel or os.getenv('RELEASE_CHANNEL') or channel_of(version)
    report = Report(f'正式发布目录 {version}（{channel}）')
    if report.run('发布通道', check_channel, version, channel) is None:
        return report
    source = source_tree() if source is None else source
    exe_manifest = sys.platform == 'win32' if exe_manifest is None else exe_manifest
    report.run('更新索引与 ZIP', check_index, folder, version)
    report.run('安装包', check_installers, folder, version, channel)
    if not allow_scripts:
        report.run('校验和文件', check_sums, folder, version, channel)
    archive = folder/f'ok-sp-win32-Windows-full-{version}.zip'
    try:
        bundle = ZipBundle(archive)
    except (BadZipFile, OSError) as error:
        report.rows.append(('包结构', '失败', f'{archive.name} 无法打开（{type(error).__name__}）'))
        return report
    try:
        inspect_bundle(report, bundle, version, channel, source, allow_scripts=allow_scripts, exe_manifest=exe_manifest)
    finally:
        bundle.close()
    return report


def inspect_portable(path, version, channel=None, *, source=None, exe_manifest=None):
    """只读核对本地便携测试包（ZIP 或解压目录），不要求安装包、更新索引和校验和。"""
    path = Path(path)
    channel = channel or os.getenv('RELEASE_CHANNEL') or channel_of(version)
    report = Report(f'本地便携测试包 {version}（{channel}）')
    if report.run('发布通道', check_channel, version, channel) is None:
        return report
    source = source_tree() if source is None else source
    exe_manifest = sys.platform == 'win32' if exe_manifest is None else exe_manifest
    if not path.exists():
        report.rows.append(('包结构', '失败', '找不到测试包'))
        return report
    try:
        bundle = DirBundle(path) if path.is_dir() else ZipBundle(path)
    except (BadZipFile, OSError) as error:
        report.rows.append(('包结构', '失败', f'测试包无法打开（{type(error).__name__}）'))
        return report
    try:
        inspect_bundle(report, bundle, version, channel, source, allow_scripts=True, exe_manifest=exe_manifest)
    finally:
        bundle.close()
    return report


def preflight(root, version, channel=None):
    """构建前只读检查源码检出：版本、通道、MCP、管理员配置、模板与角色图。"""
    root = Path(root)
    channel = channel or os.getenv('RELEASE_CHANNEL') or channel_of(version)
    report = Report(f'发布前源码检查 {version}（{channel}）')
    report.run('发布通道', check_channel, version, channel)
    config = (root/'src/config.py').read_text(encoding='utf8')

    def versions():
        errors = config_version_errors(config, version, 'src/config.py')
        return [f'目标 {version}，但 ' + '；'.join(errors)] if errors else version
    report.run('源码版本', versions)
    report.run('MCP 关闭', lambda: config_mcp_errors(config, 'src/config.py'))
    report.run('管理员运行', lambda: check_admin_yaml(
        (root/'pyappify.yml').read_text(encoding='utf8'), 'pyappify.yml') or 'uac/admin')

    def templates():
        approved = approved_templates((root/'assets/templates.sha256').read_bytes())
        folder = root/'assets/templates'
        present = {p.name for p in folder.iterdir() if p.is_file()} if folder.is_dir() else set()
        errors = []
        if present != set(approved):
            errors.append(f'模板目录与清单不符；缺 {_few(set(approved) - present) or "无"}；'
                          f'多 {_few(present - set(approved)) or "无"}')
        changed = [n for n in set(approved) & present
                   if hashlib.sha256((folder/n).read_bytes()).hexdigest() != approved[n]]
        if changed:
            errors.append(f'模板内容与审核版本不符 {_few(changed)}')
        return errors or f'{len(approved)} 张'
    report.run('通用模板', templates)
    report.run('旅馆角色图', lambda: f'{len(list((root/"assets/chars").rglob("*.png")))} 张'
               if any((root/'assets/chars').rglob('*.png')) else ['缺少旅馆角色识别图'])
    return report


def check(folder, version, channel=None, *, source=None):
    """CI 与 build_portable 用：校验后移除上游多生成的两个脚本，重写索引与校验和，再只读复核。"""
    folder = Path(folder)
    channel = check_channel(version, channel or os.getenv('RELEASE_CHANNEL') or channel_of(version))
    source = source_tree() if source is None else source
    exe_manifest = True  # 正式发布必须在 Windows 读取 EXE 清单；非 Windows 会以失败告终
    inspect_release(folder, version, channel, source=source, exe_manifest=exe_manifest,
                    allow_scripts=True).raise_if_failed()
    index_path, archive = folder/INDEX_NAME, folder/f'ok-sp-win32-Windows-full-{version}.zip'
    with ZipFile(archive) as bundle:
        names = set(bundle.namelist())
    # 只移除上游在受管目录以外额外生成的两个脚本。原始清单与数据目录保持不变。
    if names & SCRIPTS:
        temporary = archive.with_suffix('.tmp')
        with ZipFile(archive) as original, ZipFile(temporary, 'w') as clean:
            for item in original.infolist():
                if item.filename not in SCRIPTS:
                    with original.open(item) as src, clean.open(item, 'w') as dst:
                        shutil.copyfileobj(src, dst, 1024*1024)
        with ZipFile(temporary) as final:
            if set(final.namelist()) != names-SCRIPTS or final.testzip():
                raise ValueError('EXE 便携包完整性校验失败')
        temporary.replace(archive)
        index = json.loads(index_path.read_text(encoding='utf8'))
        index['full'].update(size=archive.stat().st_size, sha256=_digest(archive))
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding='utf8')
    (folder/'SHA256SUMS.txt').write_text(expected_sums(folder, version, channel), encoding='ascii')
    report = inspect_release(folder, version, channel, source=source, exe_manifest=exe_manifest)
    report.raise_if_failed()
    return report


def utf8_output():
    """Windows 控制台默认代码页无法输出中文摘要。"""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def publish_summary(report):
    target = os.getenv('GITHUB_STEP_SUMMARY')
    if target:
        with open(target, 'a', encoding='utf8') as summary:
            summary.write('```\n' + report.text() + '\n```\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description='校验 ok-sp 正式发布目录或本地便携测试包')
    parser.add_argument('path', nargs='?', help='发布目录（pyappify_dist）、测试包 ZIP 或解压目录')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check-only', action='store_true', help='只读复核正式发布目录')
    mode.add_argument('--portable', action='store_true', help='只读核对本地便携测试包')
    mode.add_argument('--preflight', action='store_true', help='构建前只读检查源码检出')
    parser.add_argument('--version', help='目标版本，默认取 GITHUB_REF_NAME 或源码 VERSION')
    parser.add_argument('--channel', choices=('stable', 'beta'), help='发布通道，默认取 RELEASE_CHANNEL 或按版本判断')
    parser.add_argument('--source-ref', default='HEAD', help='与包内源码比对的提交，默认 HEAD')
    args = parser.parse_args(argv)
    utf8_output()
    version = args.version or os.getenv('GITHUB_REF_NAME')
    if not version:
        version, _, _ = config_facts((ROOT/'src/config.py').read_text(encoding='utf8'))
    try:
        if args.preflight:
            report = preflight(ROOT, version, args.channel)
        elif not args.path:
            parser.error('缺少发布目录或测试包路径')
        elif args.portable:
            report = inspect_portable(args.path, version, args.channel, source=source_tree(ROOT, args.source_ref))
        elif args.check_only:
            report = inspect_release(args.path, version, args.channel, source=source_tree(ROOT, args.source_ref))
        else:
            report = check(Path(args.path), version, args.channel, source=source_tree(ROOT, args.source_ref))
    except RuntimeError as error:
        print(f'无法校验：{error}', file=sys.stderr)
        return 2
    except (ValueError, OSError, BadZipFile, zlib.error) as error:
        print(f'校验失败：{type(error).__name__}: {error}', file=sys.stderr)
        return 1
    print(report.text())
    publish_summary(report)
    return 0 if report.ok else 1


if __name__ == '__main__':
    sys.exit(main())
