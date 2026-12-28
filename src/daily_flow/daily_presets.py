"""一键日常的本地方案。只保存清单、顺序和明确列出的参数。"""
import json
import os
from pathlib import Path
import re
import tempfile

from src.daily_flow import consumption_plan as cp, daily_order, roam_topup as top
from src.daily_flow.modules import training_options, training_run as training
from src.task_registry import ADVANCED

SCHEMA = 1
TIMEOUT, REPORT = '总超时（秒）', '保存执行报告'
RATES = {1: training.SINGLE, 2: training.DOUBLE, 3: cp.RATE_AUTO}
IDS = {label: key for key, label in daily_order.KEYS.items()}
OPTIONS = {'budget', 'reserve', 'rate', 'timeout', 'report', 'group', 'target'}
TOPUP = {'topup': top.ENABLED_KEY, 'wolf': top.WOLF, 'hotel': top.HOTEL, 'idle': top.IDLE, 'energy': top.ENERGY}
MAX_SIZE = 512 * 1024


def validate(data):
    """校验工坊 data 或本地值。允许预览其他版本的任务编号，应用前再查本机。"""
    if (not isinstance(data, dict) or set(data) != {'schema', 'order', 'enabled', 'options'}
            or type(data['schema']) is not int or data['schema'] != SCHEMA):
        raise ValueError('不支持的方案版本或字段')
    for key in ('order', 'enabled'):
        ids = data[key]
        if (type(ids) is not list or len(ids) > 100
                or any(not isinstance(i, str) or not re.fullmatch('[a-z][a-z0-9_]{0,40}', i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise ValueError('任务编号无效或重复')
    if not data['order'] or not set(data['enabled']).issubset(data['order']):
        raise ValueError('方案的执行顺序不完整')
    opts = data['options']
    # 培养选项各自可省略，补满选项必须整组保存或整组缺省。
    if (not isinstance(opts, dict)
            or set(opts) - {'goal', 'only'} not in (OPTIONS, OPTIONS | TOPUP.keys())
            or any(type(opts[k]) is not bool for k in ('report', 'goal', 'only', *TOPUP) if k in opts)):
        raise ValueError('方案设置不完整或含有不支持的字段')
    for name, low, high in (('budget', 0, 480), ('reserve', 0, training.RESERVE_MAX),
                            ('rate', 1, 3), ('timeout', 60, 3600)):
        if type(opts[name]) is not int or not low <= opts[name] <= high:
            raise ValueError(f'方案参数 {name} 超出范围（{low}～{high}）')
    group, target = opts['group'], opts['target']
    if (not isinstance(group, str) or group not in training_options.GROUPS
            or target not in (training_options.CHOOSE, *training_options.GROUPS[group])):
        raise ValueError('无法识别方案的历练分类或副本')
    return data


def capture(config):
    """读取任务完成旧配置迁移后的值，不序列化任务配置或单独任务。"""
    order = [IDS[k] for k in daily_order.stored_order(config)]
    group = config.get(training.TARGET, training_options.DEFAULT_GROUP)
    if not isinstance(group, str) or group not in training_options.GROUPS:
        raise ValueError('请先检查历练分类')
    return validate({
        'schema': SCHEMA, 'order': order,
        'enabled': [i for i in order if config.get(daily_order.KEYS[i]) is True],
        'options': {**({k: config.get(key, top.DEFAULTS[key]) for k, key in TOPUP.items()}
                       if top.ENABLED_KEY in config else {}),
                    'budget': config.get(training.BUDGET, 180), 'reserve': config.get(training.RESERVE, 0),
                    'rate': next((n for n, v in RATES.items() if v == config.get(training.RATE, training.SINGLE)), None),
                    'timeout': config.get(TIMEOUT, 600), 'report': config.get(REPORT, True),
                    'group': group, 'target': config.get(group, training_options.CHOOSE),
                    **{name: config[key] for name, key in (('goal', cp.GOAL), ('only', cp.ONLY)) if key in config}},
    })


def _order(data):
    return daily_order.stored_order({daily_order.KEY: [daily_order.KEYS[i] for i in data['order']
                                                      if i in daily_order.KEYS]})


def selected(data):
    return [name for name in _order(data) if IDS[name] in data['enabled']]


def missing(data, available):
    return [daily_order.KEYS.get(i, i) for i in data['order']
            if i not in daily_order.KEYS or i in data['enabled'] and i not in available]


def changes(config, data, available):
    """与当前日常配置比较，只返回白名单内的改动。"""
    validate(data)
    absent = missing(data, available)
    if absent:
        raise ValueError('本机缺少任务，不能应用：' + '、'.join(absent))
    opts = data['options']
    order = _order(data)
    expected = {label: i in data['enabled'] for i, label in daily_order.KEYS.items() if label in config}
    for k, key in TOPUP.items():
        if key in config:
            value = opts.get(k, top.DEFAULTS[key])
            # 方案可收紧本机授权，不能替玩家开通消费。
            expected[key] = value and (key not in (top.IDLE, top.ENERGY) or config[key] is True)
    expected.update({
        daily_order.KEY: [] if tuple(order) == daily_order.DEFAULT else order,
        training.RATE: RATES[opts['rate']], training.BUDGET: opts['budget'], training.RESERVE: opts['reserve'],
        training.TARGET: opts['group'], opts['group']: opts['target'],
        TIMEOUT: opts['timeout'], REPORT: opts['report'],
    })
    if cp.GOAL in config or 'goal' in opts:
        expected[cp.GOAL] = _goal(opts, config)
    if cp.ONLY in config or 'only' in opts:
        expected[cp.ONLY] = opts.get('only', True)
    return {k: v for k, v in expected.items() if config.get(k) != v}


def _goal(opts, config):
    """旧方案没存培养目标开关。方案里选好了副本，或者本机列过清单的，仍照原来的打。"""
    return opts.get('goal', opts['target'] == training_options.CHOOSE and not cp.listed(config))


def target_text(data, config=None):
    """给了本机配置就写应用后真正会打什么。清单只存在本机，不随方案走。"""
    opts = data['options']
    if _goal(opts, config or {}):
        text = '按培养目标' + ('（仅当前危情等级）' if opts.get('only', True) else '（全部材料）')
        return text if config is not None or 'goal' in opts else text + '，本机列过清单的仍按清单'
    mode = cp.listed(config or {})
    return f'按本机的{mode}清单' if mode else f"{opts['group']} / {opts['target']}"


def parameters(data):
    o = data['options']
    budget = str(o['budget']) if o['budget'] else '0（仅单场，仍可能消耗精力）'
    return (f"{target_text(data)} · {RATES[o['rate']]} · 预算 {budget} · 预留 {o['reserve']}",
            f"超时 {o['timeout']} 秒 · {'保存' if o['report'] else '不保存'}执行报告")


def preview(data):
    """供工坊预览，纯文本，不读本机授权，不落盘。"""
    validate(data)
    absent = missing(data, daily_order.KEYS)
    rows = [' → '.join(selected(data)) or '未勾选任务', *parameters(data)]
    opts = data['options']
    if opts.get('topup') and 'roam' in data['enabled']:
        ways = [key for k, key in TOPUP.items() if k != 'topup' and opts[k]]
        rows.append('足迹自动补满：' + ('、'.join(ways) or '没有允许的补法'))
        if opts['idle'] or opts['energy']:
            config = {**{key: opts[k] for k, key in TOPUP.items()}, '城中漫游/足迹': True,
                      '速清空闲行程': 'extra_idle' in data['enabled'], training.ALLOW: True,
                      training.RATE: RATES[opts['rate']], training.BUDGET: opts['budget']}
            rows.append(top.preview_text(config) + '，需本机允许。')
    if absent:
        rows.append('无法识别：' + '、'.join(absent))
    rows.append('不含消费授权。追加任务使用本机设置，速清可能用完空闲行程。')
    return '\n'.join(rows)


def write_json(path, data, check=None):
    """临时文件与目标同目录，失败时不覆盖原文件。"""
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2).encode('utf-8')
    if len(raw) > MAX_SIZE:
        raise ValueError('文件过大，请先减少方案数量')
    path.parent.mkdir(parents=True, exist_ok=True)
    f = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(f.name)
    try:
        with f:
            f.write(raw)
        if check:
            check()
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('方案中有重复字段')
    return result


def check_current_file(path, expected):
    """拒绝其他窗口写入的配置和坏文件。整数 1 不能和布尔授权 true 混用。"""
    try:
        actual = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique)
        if not isinstance(actual, dict):
            raise ValueError
        actual.pop(ADVANCED, None)
        same = json.dumps(actual, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)
    except (ValueError, RecursionError) as exc:
        raise ValueError('当前日常配置无法读取，已保留原文件') from exc
    if not same:
        raise ValueError('磁盘上的日常设置已变化，请重新加载后再切换')


def _name(value):
    if (not isinstance(value, str) or not value.strip() or len(value.strip()) > 32
            or not value.isprintable() or '<' in value or '>' in value):
        raise ValueError('名称需为 1～32 个可见字符，不能含尖括号')
    return value.strip()


class Store:
    """名字只作索引，不用作路径。读取损坏文件时始终拒绝写回。"""

    def __init__(self, path):
        self.path = Path(path)

    def load(self):
        try:
            with self.path.open('rb') as f:
                raw = f.read(MAX_SIZE + 1)
        except FileNotFoundError:
            return {}
        try:
            if len(raw) > MAX_SIZE:
                raise ValueError
            items = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique)
            if not isinstance(items, dict) or len({n.casefold() for n in items}) != len(items):
                raise ValueError
            for name, data in items.items():
                if _name(name) != name:
                    raise ValueError
                validate(data)
        except (ValueError, RecursionError) as e:
            raise ValueError('日常方案文件损坏或版本不兼容，已保留原文件') from e
        return items

    def save_copy(self, name, data):
        name = _name(name)
        items = self.load()
        if any(n.casefold() == name.casefold() for n in items):
            raise ValueError('已有同名方案，请换一个名字')
        self._save(items, {**items, name: validate(data)})
        return name

    def _save(self, before, after):
        def check():
            if self.load() != before:
                raise ValueError('方案列表已经变化，请重新打开')
        write_json(self.path, after, check)

    def edit(self, name, *, new_name=None, data=None, expected=None, delete=False):
        if sum((new_name is not None, data is not None, delete is True)) != 1:
            raise ValueError('请选择一种编辑操作')
        original = self.load()
        items = dict(original)
        if name not in items or expected is not None and expected != items[name]:
            raise ValueError('方案已经变化，请重新打开')
        if new_name is not None:
            new_name = _name(new_name)
            if any(n != name and n.casefold() == new_name.casefold() for n in items):
                raise ValueError('已有同名方案，请换一个名字')
            items = {new_name if n == name else n: v for n, v in items.items()}
        elif data is not None:
            items[name] = validate(data)
        else:
            del items[name]
        self._save(original, items)
        return new_name or name

    def rename(self, old, new):
        return self.edit(old, new_name=new)

    def delete(self, name, *, expected=None):
        self.edit(name, delete=True, expected=expected)
