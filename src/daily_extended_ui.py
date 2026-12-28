"""官方 v0.0.38 新任务页的消耗设置适配：历练与重案回顾小结。

只给新任务页提供：自动历练卡片的小结、展开后的可显示键列表、卡片宽度，以及
是否需要「全部设置」。真正的设置读写由官方新界面 Field/Sheet 与
``consumption_ui`` 的控件完成。本模块不访问游戏。
"""
from __future__ import annotations

from src.daily_flow import consumption_plan as cp

AUTO_TRAINING = '自动历练'
AUTO_WEEKLY = '自动重案回顾'


def _daily(task):
    return type(task).__name__ == 'DailyUnifiedTask'


def training_summary(task, *_args) -> str:
    """给一键日常的自动历练卡一行能看懂的状态，不再出现 None。"""
    from src.daily_flow.modules import training_run as run

    config = task.config
    if config.get(run.training_options.AUTO) is not True:
        return '未开启'
    mode = config.get(cp.TRAIN_MODE_KEY, cp.MODE_NONE)
    if mode == cp.MODE_NONE:
        return '已开启 · 还没选消耗方式'
    if config.get(cp.GOAL) is True:
        plan = cp.training_plan(config)
        return plan.title if plan.ok else f'按培养目标 · {plan.error}'
    if mode == cp.MODE_COUNT:
        entries = cp.training_count_entries_from_config(config)
        if entries and all(energy > 0 for _, energy in entries):
            return f'次数消耗 · {len(entries)} 个副本 · 共 {sum(energy for _, energy in entries)} 精力'
        return '次数消耗 · 还没选副本'
    if mode == cp.MODE_ALL:
        targets = cp.training_all_targets_from_config(config)
        if targets:
            return f'全部消耗 · {len(targets)} 个副本 · 余额决定场数'
        return '全部消耗 · 还没选副本'
    if mode == cp.MODE_LEGACY:
        plan = cp.training_plan(config)
        return plan.title if plan.ok else '旧版预算 · 暂不执行'
    return '消耗方式设置待调整'


def sheet_field_keys(task, keys):
    """新界面 Sheet 要显示的键：普通字段走原生 Field，内嵌清单编辑器由 Sheet 自己放进卡片。"""
    result = list(keys)
    if not _daily(task):
        return result
    mode = task.config.get(cp.TRAIN_MODE_KEY)
    if cp.TRAIN_MODE_KEY in result:
        if mode in (cp.MODE_COUNT, cp.MODE_ALL):
            if cp.EDIT_TRAIN_PLAN_KEY not in result:
                at = result.index(cp.TRAIN_MODE_KEY) + 1
                result.insert(at, cp.EDIT_TRAIN_PLAN_KEY)
        else:
            # 「设置历练目标」只属于两种新方式；旧版仍沿用原 TARGET/分级子项。
            result = [key for key in result if key != cp.EDIT_TRAIN_PLAN_KEY]
        if mode == cp.MODE_LEGACY:
            # 旧版预算打的是手选的那个副本：分类和副本紧跟在消耗方式后面，和单独的自动历练一样。
            from src.daily_flow.modules.training_options import TARGET
            at = result.index(cp.TRAIN_MODE_KEY) + 1
            result[at:at] = [key for key in (TARGET, task.config.get(TARGET)) if key in task.config and key not in result]
        else:
            from src.daily_flow.modules import training_run as run
            # 这两项是旧版预算专属。新方式已有数量清单/全部消耗，不再把旧预算和预留摆在页面上。
            legacy = {run.BUDGET, run.RESERVE}
            result = [key for key in result if key not in legacy]
    return result


def weekly_summary(task, *_args) -> str:
    """给新增的重案回顾卡一行状态；只读取配置，不访问游戏。"""
    config = task.config
    if config.get(AUTO_WEEKLY) is not True:
        return '未开启'
    mode = config.get(cp.WEEK_MODE_KEY, cp.MODE_NONE)
    if mode == cp.MODE_NONE:
        return '已开启 · 还没选消耗方式'
    plan = cp.weekly_plan(config)
    if plan.ok:
        return plan.text.splitlines()[0]
    return '已开启 · 次数或方式还要调整'


def sheet_width(task, tile) -> int:
    """初始宽度；清单行建好后会按实际控件宽度再收紧或加宽。"""
    if _daily(task) and getattr(tile, 'key', None) == AUTO_TRAINING:
        return 430 if task.config.get(cp.TRAIN_MODE_KEY) == cp.MODE_COUNT else 316
    return 316


def has_full_settings(task, tile) -> bool:
    """自动历练也有「全部设置」：展开后的整页包含原生字段和同一份清单编辑器。"""
    return _daily(task) and getattr(tile, 'key', None) == AUTO_TRAINING
