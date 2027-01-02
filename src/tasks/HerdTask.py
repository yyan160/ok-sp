"""从角色培养页单独启动，沿用街道任务的前台和接管检查。"""
from math import dist

from src import task_settings
from pathlib import Path
from src.tasks import route_actions as page
from src.daily_flow import minimap_lock, stop_outcome
from src.daily_flow.modules import herd, herd_goal, herd_routes, street_hunt
from src.daily_flow.modules.herd import RoundOver
from src.daily_flow.player_input import PlayerInput
from src.daily_flow.reconnect import monotonic
from src.tasks.CombatTask import TIMEOUT, CombatTask


class _NoHostPlayerInput:
    """子会话与宿主键鼠隔离，非录路挂机不监听宿主原始输入，防止宿主机正常使用误停任务。"""

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def acting(self):
        return False

    def take_click(self):
        return False


def area_of(road):
    at = herd_routes.where(road['地名'])
    areas = {name: xy for name, xy in herd_routes.PLACES.items() if name.endswith('区')}
    return min(areas, key=lambda name: dist(at, areas[name])) if at else '未知区'


class VisibleRoutes(herd_routes.Routes):
    """只筛随包的路。沿用原有培养目标顺序和每轮上限。"""

    def __init__(self, path, hidden):
        super().__init__(path)
        self.hidden = hidden

    def every(self, kind=None):
        return [r for r in super().every(kind) if r in self.saved or area_of(r) not in self.hidden]


class HerdTask(page.RouteActions, CombatTask):
    route_file = Path('configs') / herd_routes.FILE

    def hidden_areas(self):
        return set(self.route_option('隐藏').split())

    def hide_area(self, area=None):
        self._idle_routes()
        hidden = self.hidden_areas() | {area} if area else set()
        self.set_route_option('隐藏', ' '.join(sorted(hidden)))

    def route_rows(self):
        routes = VisibleRoutes(self.route_file, self.hidden_areas())
        rows = []
        for road in routes.every():
            area = area_of(road)
            source = page.OWN if road in routes.saved else page.BUILTIN
            kind = road['怪物']
            rows.append(page.Row(page.identity(road), f'{kind} · {area}', area, source, road, kind))
        return self._labels(rows)

    def _remove(self, row):
        routes = herd_routes.Routes(self.route_file)
        routes.saved.remove(row.data)
        routes.save(routes.saved, routes.skipped)

    def record_one(self, parent=None):
        self._launch(page.Request(record=True), parent)

    def run(self):
        return self._run_request(super().run, herd.RECORD, herd.PROGRESS)

    evidence = ((herd.COUNT, '本轮收获'), (herd.PROGRESS, '最后进度'), *CombatTask.evidence)
    deadline = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '自动刷怪物材料（实验）'
        self.description = '照录好的路去聚集区打怪，统计掉落。按住 F10 停止。'
        self.instructions = ('先开简化模式，在历练里设好培养目标，从大世界或主菜单启动。'
                             f'狼人自带 {len(herd_routes.BUILTIN)} 处的路。别的怪要先自己录：打开「录一条去聚集区的路」再运行，'
                             '传送落地后自己走到怪跟前按 F10，打起来也算录好。'
                             '想换一处，落地后离落点不到 3 米时短按 F10，下次录路就会跳过这里。'
                             '刷的时候从同一个落点照着走，打完换下一处，每处一轮打一次。打过的地方要过很久才会再有怪。'
                             '只统计右侧看清的掉落，不花精力和空闲行程。支持前台和子会话自动刷怪（录路仍需前台），前台持续操作键鼠或按住 F10 会停止。')
        common = {herd.MATERIAL: herd_goal.AUTO, herd.LIMIT: 5, herd.RECORD: False,
                  TIMEOUT: 900}
        self.default_config[herd.STOP_EXHAUSTED] = False
        self.default_config.update(common)
        self.config_type[herd.LIMIT] = {'min': 1}
        self.config_type[TIMEOUT] = {'min': 10}
        task_settings.arrange(self, common, [herd.STOP_EXHAUSTED], descriptions={
            herd.MATERIAL: '按培养目标从上往下打，或填列表里的怪物名，如狼人。',
            herd.LIMIT: '打完这么多处就停，走不到或没人不算。',
            herd.RECORD: '传送到还没录过的一处，走到怪跟前按 F10，打起来也算。',
            herd.STOP_EXHAUSTED: '换点前两人都力竭或看不清就停，保留掉落统计，不用道具。',
            TIMEOUT: '看目标、赶路和战斗合计的最长时间。'})

    def check_exit_policy(self):
        super().check_exit_policy()
        if self.deadline is not None and monotonic() >= self.deadline:
            raise RoundOver('自动刷怪物材料达到总超时')

    def describe(self, outcome, info, run):
        return stop_outcome.progress_result(self.name, outcome, info, run, herd.PROGRESS)

    def run_flow(self, native, lease, journal):
        child = bool(getattr(native, 'is_child_session', False))
        recording = bool(self._request.record) if self._request else self.config.get(herd.RECORD) is True
        if child and recording:
            raise RuntimeError('自动刷怪物材料只能在前台运行，不支持子会话')
        watcher = _NoHostPlayerInput() if child else PlayerInput()
        with watcher as person:
            run = herd.HerdRun(self, native, lease, journal, street_hunt.settings({}), person=person)
            if hidden := self.hidden_areas():
                run.routes = VisibleRoutes(journal.path.with_name(herd_routes.FILE), hidden)
            if self._request:
                run.record_once = self._request.record
                if not run.record_once:
                    run.only = [r.data for r in page.resolve(self.route_rows(), self._request.keys)]
            self.deadline = monotonic()+self.config[TIMEOUT]
            try:
                minimap_lock.prepare(run, change_mode=False)
                return run.run()
            except RoundOver as error:
                run.say(str(error))
                result = f'{error}，{run.summary()}'
                self.info_set(herd.COUNT, result)
                return result
            finally:
                self._saved = run.recorded
                self.deadline = None
