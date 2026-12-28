"""一键日常各项的先后和运行进度，任务页和编排共用。不在顶层导入 OK 或 Qt。

先后只存在一处：配置里的隐藏键 ``_执行顺序``，空列表表示沿用默认顺序。编排器按模块的 ``order`` 排序，
交接（留在主菜单还是回大世界）、恢复和待核验锁都按排好的列表现算，各项也都能从大世界或主菜单开始，
所以换先后不改变任何一项的做法。唯一有讲究的是足迹里有「向任意角色送出1份礼物」：
默认先送礼再领足迹；用户把足迹拖到送礼前面，那一格要等下次再领。
"""
from contextlib import contextmanager
from time import monotonic

from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.daily_catalog import DAILY, DEFAULT, EXTRAS, KEYS, MODULES

KEY = '_执行顺序'
shown = False  # 新界面的任务页接上时才为真。原版界面没有地方看和改先后，一律按默认的做，存下的留着不动

# 正在做的那一项显示的话。历练导航里多是诊断句子，只挑看得懂的两句。
_WALKING = ('走向历练入口', '走向奖励')
_DOING = {'城市地产': '正在收取地产收益', '地产协助': '正在查看协助报告', '邮件': '正在领取邮件附件',
          '声望奖励': '正在领取声望奖励', '成就奖励': '正在领取成就奖励',
          '自动历练': '正在历练', '每日送礼': '正在送礼', '城中漫游/足迹': '正在领取足迹奖励', '侦探行令': '正在领取行令奖励'}


def arranged(config):
    """完整的先后：用户排过的在前，漏掉的按默认位置补回，不认识的和重复的不算。"""
    return stored_order(config) if shown else list(DEFAULT)


def stored_order(config):
    """读取保存的顺序，供方案编辑使用。原版界面的执行顺序仍由 arranged 决定。"""
    saved = config.get(KEY) if config else None
    order = []
    for key in saved if isinstance(saved, (list, tuple)) else ():
        if isinstance(key, str) and key in DEFAULT and key not in order:
            order.append(key)
    if not order:
        return list(DEFAULT)
    for index, key in enumerate(DEFAULT):
        if key not in order:  # 以后新增的项目，跟在默认顺序里它前面那一项后面
            before = next((k for k in reversed(DEFAULT[:index]) if k in order), None)
            order.insert(order.index(before) + 1 if before else 0, key)
    return grouped(order)


def grouped(order):
    """接着跑的任务总在日常项目后面，两边各自的先后不变。"""
    return sorted(order, key=lambda key: key not in DAILY)


def save(config, order):
    """记下新的先后。和默认一样时存空列表，以后默认顺序调整了也跟着走。"""
    wanted = arranged({KEY: list(order)})
    config[KEY] = [] if tuple(wanted) == DEFAULT else wanted
    return wanted


def place(key, config, default):
    """这一项的序号；没有自己排过时用模块原来的。"""
    order = arranged(config)
    return default if tuple(order) == DEFAULT or key not in order else (order.index(key) + 1) * 10


def apply(modules, config):
    """把先后写到模块实例上。默认顺序时什么都不改。"""
    for module in modules:
        module.order = place(MODULES.get(module.module_id), config, module.order)
    return modules


# ---- 运行进度：编排器写，任务页读 ----
# task.daily_report 本轮报告；task.daily_now =（正在做的开关, 开始时刻）；task.daily_round 其余几样见下。

class Round:
    """一轮的旁注：要做哪几项、各用了几秒、这一项开始前的任务信息、正在等窗口的原因。"""
    def __init__(self, plan=()):
        self.plan, self.times, self.before, self.waiting = list(plan), {}, {}, ''


def _shown(task):
    return getattr(task, 'manual_daily', False) is True and not getattr(task, 'daily_aside', False)


@contextmanager
def aside(task):
    """里面跑的不算进这一轮的进度：最后补领足迹和行令时，清单仍显示刚才的结果。"""
    task.daily_aside = True
    try:
        yield
    finally:
        task.daily_aside = False


def forget(task):
    task.daily_report, task.daily_now, task.daily_round = None, None, Round()


def follow(task, report, modules):
    if _shown(task):
        task.daily_report, task.daily_now = report, None
        config = getattr(task, 'config', None) or {}
        task.daily_round = Round([*(KEYS.get(module.module_id) for module in modules),
                                  *(key for key in arranged(config) if key not in DAILY and config.get(key) is True)])


def begin(task, module):
    """module 是日常模块，或者接着跑的任务的编号。"""
    if _shown(task):
        task.daily_round.before = dict(getattr(task, 'info', None) or {})
        task.daily_now = (KEYS.get(getattr(module, 'module_id', module)), monotonic())


def waiting(task, reason=''):
    if _shown(task):
        task.daily_round.waiting = reason


def finish(task):
    """这一项有结果了。任务被中途停止时走不到这里，daily_now 会留着，进度据此写「中途停止」。"""
    if _shown(task) and task.daily_now:
        key, start = task.daily_now
        task.daily_round.times[key], task.daily_now = monotonic() - start, None


def _news(key, info, note):
    """正在做的那一项说什么。"""
    def fresh(name):  # 只认这一项开始以后才变的，上一项或上一轮留下的不算
        value = info.get(name)
        return str(value) if value and value != note.before.get(name) else ''

    if note.waiting:
        return f'{note.waiting}，等待窗口恢复'
    if key == '自动历练' and fresh('历练导航') in _WALKING:
        return fresh('历练导航')
    if key == '每日送礼' and fresh('送礼进度'):
        return fresh('送礼进度').split('，')[0]
    return _DOING.get(key, '正在进行')


def progress(task):
    """{开关: (状态, 一句话, 用时秒)}，只含本轮启用的项目；还没跑过时为空。

    状态：now 正在做，done 做完，skip 跳过或没轮到，fail 没做完或要人工核对，wait 等着。
    任务没在跑时给出上一轮的结果。说法和「本次进度」里的逐项结果一致。
    """
    from src.daily_flow import report as words
    config = getattr(task, 'config', None) or {}
    order, running = arranged(config), getattr(task, 'running', False) is True
    report = getattr(task, 'daily_report', None)
    if report is None:  # 刚按下开始，编排器还没接手
        return {key: ('wait', '', 0.) for key in order if config.get(key) is True} if running else {}
    note, now = task.daily_round, task.daily_now
    out = {key: ('wait', '', 0.) for key in note.plan} if running else {}
    blocked = words.blocked_by_previous(report)
    states = {words.DONE_GROUP: 'done', words.SKIPPED: 'skip', words.NOT_STARTED: 'skip'}
    skips = getattr(task, '_build_skips', None)  # 没选副本或没授权的历练，开跑前就已经跳过
    for result in words.final_modules([*(skips if isinstance(skips, list) else ()), *list(report.modules)]):
        if blocked and result.status is ModuleStatus.UNCERTAIN:
            group, label, reason = words.NOT_STARTED, '未开始', ''
        else:
            group, label = words.status_label(result)
            reason = words.display_reason(result) if words.show_reason(result) else ''
        key = KEYS.get(result.module_id)
        text = f'{label}：{reason}' if reason else label
        if result.module_id in EXTRAS and result.status is ModuleStatus.COMPLETED:
            text = reason  # 「没有可接的悬赏」比「已完成」有用
        out[key] = (states.get(group, 'fail'), text, note.times.get(key, 0.))
    if now:
        info = dict(getattr(task, 'info', None) or {})
        out[now[0]] = (('now', _news(now[0], info, note), monotonic() - now[1]) if running
                       else ('fail', '中途停止', 0.))
    for module in getattr(task, '_planned_modules', ()):
        key = KEYS[module.module_id]
        if key in out:
            state, text, seconds = out[key]
            if state != 'wait':
                out[key] = (state, f'{module.detail} · {text}', seconds)
    return {key: out[key] for key in order if key in out}
