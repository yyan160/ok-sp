"""历练导航和执行共用的单场费用、授权检查和入场前跳过信号。"""

ALLOW = '允许消耗精力领奖'
RATE = '领取倍率'
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'


class TrainingSkip(RuntimeError):
    """尚未进入战斗。仅在已确认的页面允许有界返回。"""


def _new_plan_active(config):
    from src.daily_flow import consumption_plan as consumption
    from src.daily_flow.modules import training_options
    from src.daily_flow.modules.training_targets import TARGETS
    if config.get(training_options.AUTO) is not True or consumption.TRAIN_MODE_KEY not in config:
        return False
    mode = config.get(consumption.TRAIN_MODE_KEY)
    if mode not in (consumption.MODE_COUNT, consumption.MODE_ALL, consumption.MODE_NONE):
        return False
    if mode == consumption.MODE_ALL:
        for key in (consumption.TRAIN_COUNT_PLAN_KEY, consumption.TRAIN_ALL_PLAN_KEY):
            raw = consumption._read_list(config.get(key, '[]'))
            if raw is None or raw:
                return True
        # 两种新清单都空且仍能回退到旧版单目标时，沿用旧倍率。
        return training_options.selected(config, daily=True) not in TARGETS
    return True


def cost(task):
    """单场最低入场门槛（新计划）或官方旧倍率费用；无效返回 None。"""
    from src.daily_flow import consumption_plan as consumption
    if _new_plan_active(task.config):
        mode = task.config.get(consumption.TRAIN_MODE_KEY)
        rate = task.config.get(RATE)
        if mode == consumption.MODE_ALL:
            return 30  # 自动倍率的最低门槛；逐场实读余额再定 60/30
        if mode == consumption.MODE_COUNT:
            if rate in (SINGLE, DOUBLE, consumption.RATE_AUTO):
                return 30 if rate != DOUBLE else 60
        return None
    rate = task.config.get(RATE)
    return 30 if rate == SINGLE else 60 if rate == DOUBLE else None


def authorized(task):
    """授权是所有历练路径必需项；新计划还要求清单有效。"""
    if cost(task) is None or task.config.get(ALLOW) is not True:
        return False
    from src.daily_flow import consumption_plan as consumption
    if _new_plan_active(task.config):
        if task.config.get(consumption.TRAIN_MODE_KEY) not in (consumption.MODE_COUNT, consumption.MODE_ALL):
            return False
        return consumption.training_plan(task.config).ok
    return True
