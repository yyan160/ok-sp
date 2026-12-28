"""创意工坊目录。只读数据，浏览时不下载或导入插件代码。"""
from dataclasses import dataclass, field, fields
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from src.config import VERSION

ROOT = Path(__file__).resolve().parents[1] / 'workshop'
CATALOG_URL = 'https://raw.githubusercontent.com/Xicheng-Z/ok-sp/main/workshop/catalog.json'
LIMIT = 256 * 1024
REPO = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}')
NUMBER = re.compile(r'v?(\d{1,6})\.(\d{1,6})\.(\d{1,6})')


def version(value):
    m = NUMBER.fullmatch(value)
    if not m:
        raise ValueError('版本应为三段数字')
    return tuple(map(int, m.groups()))


@dataclass(frozen=True)
class WorkInfo:
    id: str
    name: str
    description: str
    category: str
    version: str
    minimum: str = field(default='0.0.0', kw_only=True)

    @property
    def compatible(self):
        return version(VERSION.partition('-')[0]) >= version(self.minimum)


@dataclass(frozen=True)
class Plugin(WorkInfo):
    repo: str = ''
    asset: str = ''
    sha256: str = ''

    @property
    def release(self):
        return f'https://github.com/{self.repo}/releases/tag/{self.version}'

    def matches(self, query, category=''):
        fields = (self.id, self.name, self.description, self.category, self.repo or 'OK-SP 随包示例')
        haystack = ' '.join(fields).casefold()
        return (not category or self.category == category) and all(
            word in haystack for word in query.casefold().split())


# 示例代码随主程序审核、分发。远程目录不可指定本地路径或覆盖这些 ID。
EXAMPLES = (
    Plugin('oksp-energy', '历练精力计算器', '输入当前精力和预留量，查看单倍、双倍各能领几场。', '日常工具', '1.0.0'),
    Plugin('oksp-coordinates', '窗口坐标换算', '将 1920×1080 基准点换算到指定窗口，方便核对识别位置。', '开发工具', '1.0.0'),
)


def parse_catalog(data):
    if len(data) > LIMIT:
        raise ValueError('目录过大')
    doc = json.loads(data.decode('utf-8-sig'))
    if (not isinstance(doc, dict) or doc.get('schema') != 1 or not isinstance(doc.get('plugins'), list)
            or len(doc['plugins']) > 150):
        raise ValueError('目录格式不支持')
    seen = {p.id for p in EXAMPLES}
    items = []
    for row in doc['plugins']:
        if not isinstance(row, dict) or set(row) != {f.name for f in fields(Plugin)}:
            raise ValueError('目录字段不完整')
        if not all(isinstance(x, str) and x.strip() == x and x and x.isprintable()
                   and not any(c in x for c in '<>') for x in row.values()):
            raise ValueError('无效的目录文字')
        p = Plugin(**row)
        if (not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', p.id) or p.id in seen
                or re.fullmatch(r'con|prn|aux|nul|com[1-9]|lpt[1-9]', p.id)
                or not REPO.fullmatch(p.repo) or not re.fullmatch(r'[\w.-]{1,120}\.(?:okscript|zip)', p.asset, re.ASCII)
                or not re.fullmatch(r'[0-9a-f]{64}', p.sha256)
                or len(p.name) > 36 or len(p.description) > 160 or len(p.category) > 12):
            raise ValueError('目录条目无效或重复')
        version(p.minimum)
        version(p.version)
        seen.add(p.id)
        items.append(p)
    return tuple(items)


def refresh_catalog():
    import requests
    with requests.get(CATALOG_URL, timeout=(5, 10), stream=True, allow_redirects=False) as res:
        if res.status_code != 200:
            raise ValueError('未能获取社区目录')
        data = bytearray()
        for chunk in res.iter_content(16384):
            data.extend(chunk)
            if len(data) > LIMIT:
                raise ValueError('目录过大')
    return parse_catalog(data)


def _example(p):
    from ok.core.plugins import PreparedPlugin
    from ok.core.script_packager import inspect_script_archive
    if p not in EXAMPLES:
        raise ValueError('未知示例')
    tmp = TemporaryDirectory(prefix='oksp-example-')
    path = Path(tmp.name) / 'plugin.zip'
    try:
        with ZipFile(path, 'w') as archive:
            archive.writestr('manifest.json', json.dumps({
                'file_name': p.id, 'script_name': p.name, 'version': p.version,
                'tasks': [], 'custom_tabs': [['page', 'Page']],
            }))
            archive.write(ROOT / (p.id + '.py'), 'page.py')
        return PreparedPlugin(str(path), inspect_script_archive(path), tmp)
    except Exception:
        tmp.cleanup()
        raise


def prepare(p):
    """仅用户确认后调用。目标由仓库、版本、附件构造，不接受目录提供的任意 URL。"""
    if not isinstance(p, Plugin):
        raise ValueError('仅支持本地目录插件')
    from ok.core.plugins import download_plugin
    if not p.compatible:
        raise ValueError('请先升级 OK-SP')
    if not p.repo:
        return _example(p)
    package = download_plugin({
        'repository': p.repo, 'tag': p.version, 'name': p.asset,
        'url': f'https://github.com/{p.repo}/releases/download/{p.version}/{p.asset}',
    })
    try:
        manifest = package.manifest
        with open(package.path, 'rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if (digest != p.sha256 or manifest['file_name'] != p.id
                or version(manifest['version']) != version(p.version)
                or not (manifest.get('tasks') or manifest.get('custom_tabs'))):
            raise ValueError('插件内容与目录不一致')
        return package
    except Exception:
        package.close()
        raise
