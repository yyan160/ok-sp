"""工坊纯数据作品的安装记录。副本由各功能页保存，记录不保存路径或登录信息。"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from uuid import uuid4


class RecordError(ValueError):
    """只含本地提示，不显示文件内容。"""


@dataclass(frozen=True)
class Record:
    origin: str
    work: str
    code: str
    version: str
    revision: int
    kind: str
    schema: int
    digest: str
    author: str
    title: str
    local_id: str
    local_digest: str
    original: str = ''
    history: tuple = ()

    @classmethod
    def create(cls, origin, item, local_id, content):
        return cls(origin, item.id, item.code, item.version, item.revision, item.kind, item.schema,
                   item.sha256, item.author, item.name, local_id, sha256(content).hexdigest(), content.decode('utf-8'))

    def __post_init__(self):
        if not isinstance(self.original, str):
            raise ValueError
        for key, value in vars(self).items():
            if key in ('original', 'history'):
                continue
            if key in ('revision', 'schema'):
                if type(value) is not int or value <= 0:
                    raise ValueError
            elif not isinstance(value, str) or not value.strip():
                raise ValueError
        if not all(re.fullmatch('[0-9a-f]{64}', d) for d in (self.digest, self.local_digest)):
            raise ValueError


def load(path):
    try:
        rows = json.loads(path.read_text('utf-8'))
        if not isinstance(rows, list):
            raise ValueError
        records = []
        for row in rows:
            history = []
            for old in row.pop('history', ()):
                if old.pop('history', ()):
                    raise ValueError
                if any(old[key] != row[key] for key in ('origin', 'code', 'work', 'kind', 'local_id')):
                    raise ValueError
                history.append(Record(**old))
            records.append(Record(**row, history=tuple(history)))
        if len({r.local_id for r in records}) != len(records):
            raise ValueError
        return records
    except FileNotFoundError:
        return []
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        try:
            path.rename(path.with_suffix(f'.{uuid4().hex}.bak'))
        except OSError:
            raise RecordError('工坊安装记录损坏，原文件无法移走，请检查文件权限。') from None
        raise RecordError('工坊安装记录损坏，已在原目录保留 .bak 备份。请先核对本地副本。') from None


def write(path, content):
    """临时文件和目标在同一目录，写完再替换。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def save(path, records):
    write(path, json.dumps([asdict(row) for row in records], ensure_ascii=False, indent=2).encode('utf-8'))


def download(client, item):
    """确认时按分享码重查发布版本。点赞、下载次数等变化不影响安装。"""
    current = client.by_code(item.number)
    for field in ('id', 'number', 'version', 'revision', 'kind', 'schema', 'minimum', 'size', 'sha256'):
        if getattr(current, field) != getattr(item, field):
            raise RecordError('作品版本或内容已变化，请刷新工坊后重新预览。')
    return client.data(item)
