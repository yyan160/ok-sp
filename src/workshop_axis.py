"""工坊里的战斗轴（#378）：纯数据，只校验、预览和另存，不执行投稿内容，也不开始战斗。

作品格式（kind=axis，schema=1 或 2）：

    {"kind": "axis", "schema": 1, "data": {"text": "<打轴页「导出」得到的文字>"}}

data 只有 text 一项，文字格式同 src/daily_flow/axis.py，必须是完整、能开打的轴。
另存时按预览里的内容重新写一份，原文里的注释等预览看不到的内容不会存下来。
"""
from dataclasses import replace
import json
import re
from tempfile import TemporaryDirectory
from uuid import uuid4

from src import axis_local, workshop_installed as installed
from src.daily_flow import axis as data

KIND, SCHEMA, EXTENDED = 'axis', 1, 2
SCHEMAS = SCHEMA, EXTENDED
MAX_TEXT = 8000    # 字符数。一条轴通常几百字
MAX_LINES = 120
MAX_STEPS = 200
MAX_NAME = data.Store.LONGEST  # 打轴页存文件时也只取前这么多字；重名加序号时会先截短
MAX_MEMBER = 16
INSTALL_NOTICE = '安装只添加副本，不会切换正在使用的轴，也不会开始战斗。'


def read(payload):
    """校验 data，返回能开打的轴。有任何不对就抛 ValueError，不猜测、不补全。"""
    if not isinstance(payload, dict) or set(payload) != {'text'}:
        raise ValueError('战斗轴只能有 text 一项')
    text = payload['text']
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        raise ValueError('战斗轴文字为空或太长')
    lines = text.split('\n')
    # 回车、制表符、零宽字符等控制字符一律拒绝，避免预览看不出来的内容。
    if len(lines) > MAX_LINES or not all(line.isprintable() for line in lines):
        raise ValueError('战斗轴行数太多或含有控制字符')
    try:
        axis = data.parse(text)
    except data.AxisError as error:
        raise ValueError('这条轴不能用：' + '；'.join(error.problems[:3])) from None
    name = ' '.join(axis.name.split())
    # 只有空格和点的名字存成文件时会变成空名字。
    if (not name.strip(' .') or len(name) > MAX_NAME or len(axis.steps) > MAX_STEPS
            or any(len(member) > MAX_MEMBER for member in axis.team)):
        raise ValueError('战斗轴的名称、队伍或步骤数超出限制')
    return replace(axis, name=name)


def line(axis, index):
    step = axis.steps[index]
    marks = '（没亮就跳过）' * step.optional + '（紧跟上一步）' * step.joined
    return data.how(step, axis.team, holding=axis.holding(index)) + marks + ('  备注：' + step.note if step.note else '')


def empty_section(start):
    return '没有循环，只打启动' if start else '没有开场动作，直接进入循环'


def describe(axis):
    team = '  '.join(f'{i}号 {name}' for i, name in enumerate(axis.team, 1))
    lines = [f'战斗轴「{axis.name}」', f'队伍：{team}']
    for title, steps, start in (('启动（只打一遍）', axis.opening, 0), ('循环', axis.loop, len(axis.opening))):
        lines += ['', f'{title} · {len(steps)} 步' if steps else empty_section(start)]
        lines += [f'{i+1}. {line(axis, start+i)}' for i in range(len(steps))]
    return '\n'.join(lines)


def preview(payload):
    return describe(read(payload)) + '\n\n' + INSTALL_NOTICE


def public_notice(axis):
    notice = '投稿后，名称、队伍、每一步动作和备注都会公开。\n目前网页只收插件，可以先保存战斗轴文件。'
    if any(re.search(r'账号|帐号|微信|电话|邮箱|QQ|UID|@|\d{5,}|[\\/]', s.note, re.I)
           for s in axis.steps):
        notice += '\n备注里可能有账号、号码或文件路径，请先检查，删掉私人信息。'
    return notice


def public_text(axis):
    return public_notice(axis) + '\n\n' + describe(axis)


def save(payload, store=None):
    """另存为一条新的轴，返回存下的名字。重名时自动加序号，不覆盖已有的轴，也不切换正在使用的轴。

    哪一步失败都不留下改动（#431）：
    - 没有「正在使用」记录时，打轴页按名字排序取第一条，新轴可能排到前面。所以先把原来那条记下来，记不下就不存新轴。
    - 新轴写到一半失败时，删掉这次新建的文件。"""
    axis = read(payload)
    store = store or data.Store()
    before = store.using()
    name = store.free(axis.name)
    if before:
        store.use(before)
    try:
        return store.save(replace(axis, name=name))
    except BaseException:
        try:
            store.delete(name)  # free 保证这个文件原来不存在，删掉的只会是这次写的
        except OSError:
            pass  # 删不掉也照常报原来的错
        raise


def export(axis):
    """打包成工坊作品内容（UTF-8 JSON）。导出前同样校验，坏轴不导出。只含轴本身，不带账号、路径或设置。"""
    payload = {'text': data.dump(axis)}
    if read(payload) != axis:
        raise ValueError('导出的内容和原轴不一致，请检查名称和动作。')
    extended = any(step.counts or step.taps or step.note or step.kind in ('finish', 'ambush', 'hold', 'release')
                   or step.seconds != round(step.seconds, 1) for step in axis.steps)
    doc = {'kind': KIND, 'schema': EXTENDED if extended or not axis.loop else SCHEMA, 'data': payload}
    return json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode('utf8')


def locate(store, local_id):
    names = [name for name in store.names() if axis_local.identity(store.folder / (name+'.axis')) == local_id]
    if len(names) > 1:
        raise installed.RecordError('找到多份相同编号的轴，请先在打轴里核对。')
    return names[0] if names else ''


def install(payload, origin, item, store=None):
    """只接收客户端刚核验的版本。先在同一磁盘试存，确认能读回再放进打轴。"""
    if item.kind != KIND or item.schema not in SCHEMAS or not item.compatible or item.status != 'published':
        raise ValueError('该版本不可下载')
    axis = read(payload)
    store = store or data.Store()
    with axis_local.lock:
        axis_local.recover(store)
        return _install(axis, origin, item, store)


def _install(axis, origin, item, store):
    path = store.folder.parent / 'workshop' / 'installed.json'
    records = installed.load(path)
    previous = [r for r in records if (r.origin, r.code) == (origin, item.code)]
    for row in previous:
        if (row.kind, row.work) != (item.kind, item.id):
            raise installed.RecordError('分享码对应的作品变了，请重新核对。')
        if row.version == item.version:
            if (row.revision, row.schema, row.digest) != (item.revision, item.schema, item.sha256):
                raise installed.RecordError('同一版本的内容变了，请联系作者。')
            name = locate(store, row.local_id)
            if name:
                return name, row.local_id
            records.remove(row)
    suffix = ' v'+item.version.lstrip('v') if any(r.version != item.version for r in previous) else ''
    name = store.free(axis.name[:MAX_NAME-len(suffix)] + suffix)
    local_id = uuid4().hex
    store.folder.mkdir(parents=True, exist_ok=True)
    content = prepared(store, axis, name, local_id)
    name = store._file(name).stem
    records.append(installed.Record.create(origin, item, local_id, content))
    changes = choice_change(store, axis_local.selected(store))
    changes.append((name+'.axis', None, content))
    axis_local.commit(store, records, changes)
    return name, local_id


def prepared(store, axis, name, local_id):
    with TemporaryDirectory(dir=store.folder, ignore_cleanup_errors=True) as folder:
        stage = type(store)(folder)
        saved = save({'text': data.dump(replace(axis, name=name))}, stage)
        if stage.load(saved) != replace(axis, name=saved):
            raise ValueError('保存的动作和预览不一致')
        source = stage.folder / (saved+'.axis')
        axis_local.mark(source, local_id)
        return source.read_bytes()


def choice_change(store, name):
    old = axis_local.contents(store.folder / store.USING)
    if old is not None and old.decode('utf-8').strip() == name:
        return []
    with TemporaryDirectory(dir=store.folder, ignore_cleanup_errors=True) as folder:
        stage = type(store)(folder)
        stage.use(name)
        return [(store.USING, old, (stage.folder / store.USING).read_bytes())]
