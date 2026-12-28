"""自动采集的前台入口。"""
from pathlib import Path

from src import task_settings
from src.daily_flow import minimap_lock, stop_outcome
from src.daily_flow.modules import combat, gather, gather_routes, street_hunt
from src.daily_flow.player_input import PlayerInput
from src.tasks.CombatTask import TIMEOUT, CombatTask

HELP = ('先在战斗设置里开启简化模式，从大世界或主菜单开始。'
        '选起点，打开「录一条新路线」，等小窗提示再自己走，翻越时按空格，走完按 F10 保存。'
        '旧路线仍能用。要记住空格位置和录制用时，请重新录制。'
        '关掉录制，勾选路线后再运行。走过材料就会捡起，不按 F、不开箱，不主动找怪。遇袭会自动应战。'
        '自动走路时按 F10 或持续操作键鼠会停下。只能在前台运行。')


class GatherTask(CombatTask):
    evidence = ((gather.PROGRESS, '最后进度'), *CombatTask.evidence)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '自动采集（实验）'
        self.description = '自己录一条路，以后照着走。按 F10 保存录制或停止走路。'
        self.instructions = HELP
        self.default_config.pop(combat.SINGLE)
        fighting = list(self.default_config)
        common = {gather.START: next(iter(gather_routes.SPOT)), gather.RECORD: False, gather.ROADS: [],
                  gather.ROUNDS: 1, minimap_lock.ALLOW: False}
        self.default_config.update(common)
        self.config_type.update({gather.START: {'options': sorted(gather_routes.SPOT)},
                                 gather.ROADS: {'type': 'multi_selection', 'options': []},
                                 gather.ROUNDS: {'min': 1}})
        task_settings.arrange(self, common, fighting, descriptions={
            **combat.DESCRIPTIONS, TIMEOUT: '遇袭时一场战斗最多打多久。',
            gather.START: '录制时从这里出发。回走时按各自的起点传送。',
            gather.RECORD: '打开后只录一条。等小窗提示再走，按 F10 保存。',
            gather.ROADS: '可多选。在任务说明里看每条路线的上次走完时间。',
            gather.ROUNDS: '每轮按顺序走完勾选的路线。',
            minimap_lock.ALLOW: minimap_lock.DESCRIPTION},
            tips={**combat.TIPS, minimap_lock.ALLOW: minimap_lock.TIP})

    def load_config(self):
        super().load_config()
        self.route_file = Path(self.config.config_file).with_name(gather_routes.FILE)
        self.show_routes()

    def show_routes(self):
        try:
            routes = gather_routes.Routes(self.route_file)
        except RuntimeError as error:
            self.instructions = f'{HELP}\n{error}'
            names = []
        else:
            names = list(routes.all)
            self.instructions = '\n'.join([HELP, *map(routes.description, names)])
        if self.config_type[gather.ROADS]['options'] != names:
            self.config_type = {**self.config_type, gather.ROADS: {'type': 'multi_selection', 'options': names}}

    def describe(self, outcome, info, run):
        return stop_outcome.progress_result(self.name, outcome, info, run, gather.PROGRESS)

    def run_flow(self, native, lease, journal):
        if getattr(native, 'is_child_session', False):
            raise RuntimeError('自动采集只能在前台运行，不支持子会话')
        routes = gather_routes.Routes(self.route_file)
        with PlayerInput() as person:
            run = gather.GatherRun(self, native, lease, journal, street_hunt.settings({}), person=person)
            run.check_settings(routes)
            minimap_lock.prepare(run, change_mode=False)
            try:
                return run.run(routes)
            finally:
                self.show_routes()
