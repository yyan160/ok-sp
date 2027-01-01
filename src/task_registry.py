"""内置任务，按原版界面登记顺序排列。不加载任务或界面。"""
from typing import NamedTuple

MAP_ACCESS = '允许自动修改小地图锁定'
MAP_TASKS = {
    'StreetHuntTask': '刷狼人', 'BountyTask': '悬赏', 'HerdTask': '刷怪物材料',
    'GatherTask': '采集', 'WorkshopRouteTask': '跑图',
}

MANUAL, PAGE, ASSIST = '手动', '专页', '常驻'
TOOL, BACKGROUND, LAUNCH = '诊断', '后台', '启动'
DAILY, GROW, COINS, REST, LIVE = '日常', '角色培养', '古董币获取', '其他任务', '实时辅助'
STOP_TIP = '按 F10 停止'
ADVANCED = '高级设置'  # 任务共用的折叠开关，配置读写时忽略。


class Task(NamedTuple):
    name: str
    kind: str
    group: str = ''
    icon: str = 'dots'
    summary: str = ''
    module: str = ''  # 默认和类同名
    mode: str = ''
    number: int = 0  # 普通入口需要换成类名的旧编号
    old_name: str = ''
    activity_number: int = 0
    rank: int = 0  # 新界面组内顺序，同序沿用登记顺序
    advanced_for: str = ''  # 在哪个任务的高级设置里启动

    @property
    def entry(self):
        return 'src.tasks.' + (self.module or self.name), self.name


def index(tasks):
    by_name = {}
    seen = {}
    for task in tasks:
        name = task.name
        if not name.isidentifier() or not (task.module or name).isidentifier():
            raise ValueError(f'任务路径无效：{task.entry}')
        if task.kind not in (MANUAL, PAGE, ASSIST, TOOL, BACKGROUND, LAUNCH):
            raise ValueError(f'{name} 的入口无效：{task.kind}')
        if task.mode not in ('', 'combat', 'activities') or (
                task.kind != MANUAL and (task.mode or task.number or task.old_name)):
            raise ValueError(f'{name} 的专项或旧入口无效')
        if task.number and task.number not in (3, 4, 6, 7, 8):
            raise ValueError(f'{name} 不能使用编号 {task.number}')
        if task.activity_number and (task.mode != 'activities' or task.activity_number not in (1, 2)):
            raise ValueError(f'{name} 不能使用活动编号 {task.activity_number}')
        for key in (name.lower(), task.number, task.old_name.lower(), task.activity_number and f'活动 {task.activity_number}'):
            if not key:
                continue
            if key in seen:
                raise ValueError(f'{name} 和 {seen[key]} 重复使用了 {key}')
            seen[key] = name
        by_name[name] = task
    return by_name


TASKS = index((
    Task('DailyUnifiedTask', MANUAL, DAILY, 'check', f'勾上的按顺序做完 · {STOP_TIP}'),
    Task('CombatTask', MANUAL, icon='bolt', summary=f'打完这一场就停 · {STOP_TIP}', mode='combat', number=6, old_name='自动战斗（单场测试）', advanced_for='CombatAssist'),
    Task('WeeklyReviewTask', MANUAL, GROW, 'case', f'检查并挑战重案回顾 · {STOP_TIP}'),
    Task('TrainingTask', MANUAL, GROW, 'sword', f'按目标刷材料 · {STOP_TIP}', number=7, old_name='自动历练（最高已解锁）'),
    Task('CoffeeTask', MANUAL, COINS, 'cup', f'自动制作咖啡 · {STOP_TIP}', 'ActivityTask', 'activities', number=3, activity_number=1),
    Task('CoffeeIdleTask', MANUAL, COINS, 'fast', f'20 点行程换 20000 古董币 · {STOP_TIP}', 'ActivityTask', 'activities'),
    Task('VineTask', MANUAL, COINS, 'cards', f'自动出牌和购物 · {STOP_TIP}', 'ActivityTask', 'activities', number=4, activity_number=2),
    Task('HotelTask', MANUAL, GROW, 'key', f'自动登记、选卡、战斗和退房 · {STOP_TIP}', number=8),
    Task('BountyTask', MANUAL, COINS, 'poster', f'接取并完成告示板悬赏 · {STOP_TIP}', rank=1),
    Task('StreetHuntTask', MANUAL, COINS, 'wolf', f'在街上寻找伪装者 · {STOP_TIP}'),
    Task('GatherTask', MANUAL, GROW, 'pin', '材料路线 F7 保存 · 巡逻点录制 F10 保存'),
    Task('HerdTask', MANUAL, GROW, 'claw', f'按培养目标逐处打怪，统计掉落 · {STOP_TIP}'),
    Task('GachaTask', PAGE),
    Task('WorkshopRouteTask', MANUAL, GROW, 'route', f'回放自己录制或工坊下载的路线 · {STOP_TIP}'),
    Task('ExploreTask', MANUAL, GROW, 'pin', f'沿已核实的短线巡查普通宝箱 · {STOP_TIP}'),
    Task('CombatAssist', ASSIST, LIVE, 'bolt', '进了战斗自动接管，你一动手它就让开', 'AssistTask'),
    Task('AxisTask', ASSIST, LIVE, 'bars', '照你选的轴来打，打开后自动战斗会关掉', 'AssistTask'),
    Task('StoryAssist', ASSIST, LIVE, 'chat', '看到剧情就替你点', 'AssistTask'),
    Task('TravelAssist', ASSIST, LIVE, 'pin', '点一下地图上的图标，直接传过去', 'AssistTask'),
    Task('NearbyAssist', ASSIST, LIVE, 'search', '停在宝箱旁就提醒你，先点进来勾选', 'AssistTask'),
    Task('FramePumpTask', BACKGROUND),
    Task('LauncherTask', LAUNCH),
    Task('ConnectionCheckTask', TOOL),
    Task('PreviewTask', TOOL),
    Task('ScreenReadTask', TOOL),
    Task('DailyReadTask', TOOL),
    Task('DailyRoundTask', TOOL),
    Task('SignInTask', TOOL),
    Task('MailReadTask', TOOL),
    Task('TrainingReadTask', TOOL),
    Task('DailyInspectionTask', TOOL),
    Task('EstateTask', TOOL),
))


def entries(kind, mode=''):
    return tuple(t.entry for t in TASKS.values() if t.kind == kind and (not mode or t.mode == mode))


def manual(name):
    item = TASKS.get(name)
    if not item or item.kind != MANUAL:
        raise ValueError(f'没有登记这个手动任务：{name}')
    return item


def definition(task):
    return TASKS.get(type(task).__name__)


def advanced_task(host):
    """从执行器取已加载设置的手动任务。"""
    for item in TASKS.values():
        if item.advanced_for == type(host).__name__:
            return next((task for task in host.executor.onetime_tasks if definition(task) == item), None)


def grouped(onetime, triggers):
    """只排列 OK 已筛选的可见任务。未登记的插件也保留。"""
    bags = {title: [] for title in (DAILY, GROW, COINS, REST, LIVE)}
    for live, tasks, fallback in ((False, onetime, REST), (True, triggers, LIVE)):
        for task in tasks:
            item = definition(task)
            group = item.group if item and item.group else fallback
            bags.setdefault(group, []).append((task, live))

    def rank(row):
        item = definition(row[0])
        return item.rank if item else 0

    return [(title, sorted(rows, key=rank)) for title, rows in bags.items() if rows]
