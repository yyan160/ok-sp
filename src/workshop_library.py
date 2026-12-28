"""已安装的战斗轴。只按原服务和分享码检查，不把本地文件发给工坊。"""
from dataclasses import asdict, dataclass, replace
from difflib import SequenceMatcher
import json

from src import axis_local, workshop_axis as wa, workshop_installed as installed
from src.daily_flow import axis
from src.workshop import version
from src.workshop_installed import RecordError

LIMIT = 3
WAIT = '打轴正在用这套轴，请等本场结束后再试。'
STALE = '作品或本地副本有变化，请刷新后再试。'


@dataclass(frozen=True)
class Release:
    version: str
    revision: int
    schema: int
    digest: str
    minimum: str
    size: int
    compatible: bool

    @classmethod
    def of(cls, item):
        return cls(item.version, item.revision, item.schema, item.sha256, item.minimum, item.size, item.compatible)

    def matches(self, row):
        return (self.version, self.revision, self.schema, self.digest) == (
            row.version, row.revision, row.schema, row.digest)


@dataclass(frozen=True)
class Entry:
    row: installed.Record
    name: str
    digest: str | None
    differences: str
    latest: Release | None
    previous: installed.Record | None
    withdrawn: bool
    notice: str
    original: str

    @property
    def update(self):
        return bool(self.name and self.latest and version(self.latest.version) > version(self.row.version))

    @property
    def state(self):
        parts = []
        if not self.name:
            parts.append('找不到本地副本')
        elif self.differences:
            parts.append('本地改过')
        if self.withdrawn:
            parts.append('本地版本已下架')
        if self.update:
            parts.append('有更新')
        if not parts:
            parts.append('已是最新版' if self.latest else '暂时没有可用版本')
        if self.notice:
            parts.append(self.notice)
        return ' · '.join(parts)


def differences(original, content):
    if not original:
        return '旧记录没有保留原文，无法逐格对照。'
    try:
        before = axis.parse(original)
        after = axis.parse(content.decode(), draft=True)
    except ValueError:
        return '本地文件读不全，无法逐格对照。'
    lines = []
    if before.name != after.name:
        lines.append(f'名称从「{before.name}」改成「{after.name}」')
    if before.team != after.team:
        lines.append('队伍从「'+'、'.join(before.team)+'」改成「'+'、'.join(after.team)+'」')
    for section, key in [('启动', 'opening'), ('循环', 'loop')]:
        def cells(found):
            start = len(found.opening) if key == 'loop' else 0
            return [wa.line(found, start+i) for i in range(len(getattr(found, key)))]
        a, b = cells(before), cells(after)
        for tag, i, end, j, stop in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag == 'equal':
                continue
            while i < end and j < stop:
                lines.append(f'{section}第 {j+1} 格从「{a[i]}」改成「{b[j]}」')
                i, j = i+1, j+1
            lines.extend(f'{section}删掉了原来第 {n+1} 格「{a[n]}」' for n in range(i, end))
            lines.extend(f'{section}新增第 {n+1} 格「{b[n]}」' for n in range(j, stop))
    return '\n'.join(lines) or '文件内容改过，动作格子没有变化。'


def published(client, row):
    """同一分享码的版本需同源、同作品、同类型，且版本号和编号各自唯一。"""
    if client.origin != row.origin:
        raise RecordError('请切回原工坊检查版本')
    items = client.versions(row.code.removeprefix('SP-'))
    if (any((p.id, p.code, p.kind) != (row.work, row.code, row.kind) for p in items)
            or len({p.revision for p in items}) != len(items)
            or len({version(p.version) for p in items}) != len(items)):
        raise RecordError('工坊版本信息有冲突，请核对分享码。')
    return {Release.of(p): p for p in items if p.schema in wa.SCHEMAS}


def versions(client, row, path):
    try:
        releases = list(published(client, row))
        content = json.dumps([asdict(p) for p in releases]).encode()
        if axis_local.contents(path) != content:
            installed.write(path, content)
        return releases, ''
    except RecordError as error:
        notice = str(error)
    except (OSError, ValueError, KeyError, TypeError):
        notice = '未能联网核对'
    try:
        releases = [Release(**item) for item in json.loads(path.read_bytes())]
        return releases, notice+'，显示上次结果'
    except (OSError, ValueError, TypeError):
        return None, notice


def valid_backup(row):
    """只用安装时的原件回退，不把玩家的改动当成发布版。"""
    if (not row.original or row.original.splitlines()[0] != '# ok-sp '+row.local_id
            or axis_local.digest(row.original.encode()) != row.local_digest):
        return False
    try:
        axis.parse(row.original)
    except ValueError:
        return False
    return True


def entry(store, row, releases, notice):
    name = wa.locate(store, row.local_id)
    content = (store.folder / (name+'.axis')).read_bytes() if name else None
    digest = axis_local.digest(content)
    original = content.decode() if digest == row.local_digest else row.original
    diff = differences(original, content) if name and digest != row.local_digest else ''
    valid = [p for p in releases or () if p.compatible]
    latest = max(valid, key=lambda p: version(p.version), default=None)
    withdrawn = releases is not None and not any(p.matches(row) for p in releases)
    previous = next((old for old in row.history if any(p.matches(old) for p in valid)
                     and valid_backup(old)), None)
    return Entry(row, name, digest, diff, latest, previous, withdrawn, notice, original)


def check(client, store=None):
    store = store or axis.Store()
    root = store.folder.parent / 'workshop'
    with axis_local.lock:
        axis_local.recover(store)
        records = installed.load(root / 'installed.json')
    results, checked = [], {}
    for row in records:
        if row.kind != wa.KIND or row.schema not in wa.SCHEMAS:
            continue
        key = axis_local.digest(f'{row.origin} {row.code} {row.work}'.encode())
        if key not in checked:
            checked[key] = versions(client, row, root / 'versions' / (key+'.json'))
        results.append(entry(store, row, *checked[key]))
    return sorted(results, key=lambda e: not e.update)


def compare(client, item, store=None):
    """旧记录只有摘要。玩家点了操作按钮才向原工坊取回同一版，供确认前对照。"""
    row = item.row
    store = store or axis.Store()
    try:
        for release, source in published(client, row).items():
            if release.compatible and release.matches(row):
                found = wa.read(client.data(source))
                original = wa.prepared(store, found, item.name, row.local_id).decode()
                content = (store.folder / (item.name+'.axis')).read_bytes()
                return replace(item, original=original, differences=differences(original, content))
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return item


def prepare(client, item, action, store=None, *, keep=False):
    """确认后在后台核对版本，下载期间不占打轴的锁。"""
    store = store or axis.Store()
    row = item.row
    if action not in ('更新', '回退', '卸载'):
        raise ValueError('未知操作')
    if row.local_id == axis_local.playing:
        raise RecordError(WAIT)
    if item.differences and not keep:
        raise RecordError('本地改过，请先留一份副本或取消。')
    current = None
    if action != '卸载':
        if not item.name or item.notice:
            raise RecordError('请先回到原工坊刷新，核对可用版本。')
        offers = published(client, row)
        if action == '更新':
            offer = offers.get(item.latest)
            if not item.update or not offer:
                raise RecordError(STALE)
            target = wa.read(client.data(offer))
            if item.latest not in published(client, row):
                raise RecordError(STALE)
            new = wa.prepared(store, target, item.name, row.local_id)
            current = installed.Record.create(row.origin, offer, row.local_id, new)
            backup = replace(row, history=(), original=item.original)
            if not row.original and item.original:
                backup = replace(backup, local_digest=axis_local.digest(item.original.encode()))
            history = ((backup,) if valid_backup(backup) else ()) + row.history
            current = replace(current, history=history[:LIMIT])
        else:
            old = item.previous
            if not old or not any(p.compatible and p.matches(old) for p in offers):
                raise RecordError(STALE)
            if not valid_backup(old):
                raise RecordError('旧版备份已损坏，不能回退。')
            current = replace(old, history=row.history[row.history.index(old)+1:])
    return lambda: _apply(store, item, action, current, keep)


def _apply(store, item, action, current, keep):
    """和打轴页编辑在同一线程落盘，重新核对编号及玩家确认过的内容。"""
    row = item.row
    with axis_local.lock:
        axis_local.recover(store)
        records = installed.load(store.folder.parent / 'workshop' / 'installed.json')
        if row.local_id == axis_local.playing:
            raise RecordError(WAIT)
        if row not in records or wa.locate(store, row.local_id) != item.name:
            raise RecordError(STALE)
        name = item.name
        content = (store.folder / (name+'.axis')).read_bytes() if name else None
        if axis_local.digest(content) != item.digest:
            raise RecordError(STALE)
        changes = []
        note = ''
        if content and item.digest != row.local_digest:
            if not keep:
                raise RecordError(STALE)
            copy = store.free(name[:wa.MAX_NAME-3]+' 副本')
            changes.append((copy+'.axis', None, content.split(b'\n', 1)[1]))
            note = f'本地改动已留在「{copy}」。'
        if name:
            selected = axis_local.selected(store)
            if action == '卸载' and selected == name:
                selected = axis_local.first_local(store, store.names())
                note += f'已选用本地轴「{selected}」。' if selected else '现在没有选用战斗轴，请到打轴页重新选择。'
            changes[:0] = wa.choice_change(store, selected)
        if action == '卸载':
            records.remove(row)
            if name:
                changes.append((name+'.axis', content, None))
        else:
            changes.append((name+'.axis', content, current.original.encode()))
            records[records.index(row)] = current
        axis_local.commit(store, records, changes)
        return f'已{action}「{name or row.title}」。'+note
