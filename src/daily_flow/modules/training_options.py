"""一键日常和独立历练共用 OK 原生的分类与副本联动下拉框。"""
from src.daily_flow.modules.training_catalog import GROUPS
from src.daily_flow.modules.training_targets import EXERCISE, OFF, TARGET

GOAL = '按培养目标选副本'
ONLY = '仅显示当前危情等级所需材料'
DEFAULT_GROUP = '日常筹备'
CHOOSE = '请选择副本'
AUTO = '自动历练'  # 仅一键日常：关闭时隐藏目标和精力授权


def configure(task, *, daily=False):
    task.default_config[TARGET] = DEFAULT_GROUP
    task.config_type[TARGET] = {
        'type': 'drop_down',
        'options': list(GROUPS),
        'sub_configs': {group: [group] for group in GROUPS},
    }
    for group, choices in GROUPS.items():
        task.default_config[group] = EXERCISE if not daily and group == DEFAULT_GROUP else CHOOSE
        task.config_type[group] = {'type': 'drop_down', 'options': [CHOOSE, *choices]}
    if hasattr(task, 'config_description'):
        task.config_description[TARGET] = '先选分类，再在下方选具体副本。'
        task.config_description['重案回顾'] = '需编队，本版不自动开战。'


def selected(config, *, daily=False):
    """只读取当前组。未配置分类的独立回放沿用原默认，显式错误值不回退。

    一键日常：「自动历练」显式关闭即不刷；旧版「不刷」仍视为关闭。"""
    if daily and AUTO in config and config[AUTO] is not True:
        return OFF
    if TARGET not in config:
        return OFF if daily else EXERCISE
    group = config[TARGET]
    if daily and group == OFF:
        return OFF
    if not isinstance(group, str) or group not in GROUPS:
        return None
    value = config.get(group)
    return value if isinstance(value, str) and value in GROUPS[group] else None


def migrate_daily(raw, config):
    """旧版一键日常用「历练目标 = 不刷」表示关闭。新版改由「自动历练」开关控制，原选择保持不变。"""
    if AUTO in raw:
        return []
    target = raw.get(TARGET)
    enabled = isinstance(target, str) and target != OFF
    dict.__setitem__(config, AUTO, enabled)
    notes = [f'按旧版历练目标「{target}」设置「{AUTO}」为{"开启" if enabled else "关闭"}']
    if config.get(TARGET) not in GROUPS:
        if not enabled:
            dict.__setitem__(config, TARGET, DEFAULT_GROUP)
    return notes
