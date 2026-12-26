"""「抽卡总结」页的「一键导入」。不在任务列表里，只由那一页启动。"""
from src.tasks.BaseSPTask import BaseSPTask

from src.daily_flow import stop_outcome
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.failure import redact
from src.daily_flow.journal import ActionJournal
from src.gacha import PROBLEMS, importer
from src.gacha.records import Store


class GachaTask(stop_outcome.StopReport, BaseSPTask):
    order = None  # 页面交来的一次导入

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '导入抽卡记录'
        self.description = '打开游戏里的「破幕记录」逐页读取，存在本机。不破幕，不花任何东西。'
        self.visible = False

    def describe(self, outcome, info, run):
        return stop_outcome.gacha_result(self.name, outcome, info, run)

    def show_outcome(self, outcome, text=None):
        """停下的原因和建议写在「抽卡总结」页上，不另开结果窗口。原因里冒号后面的是细节，和建议放在一起。"""
        found = self.describe(outcome, self.info, self._stop_run)
        if type(outcome).__name__ != 'TaskDisabledException':
            what, _, why = redact(found.reason).partition('：')
            self.order.result.problem = () if found.quiet else (what, (why and why+'。')+found.suggestion().rstrip('。')+'。')
        self.info_set('结果', found.headline())
        self.log_info(found.headline())

    def run(self):
        order = self.order = self.order or importer.Order(Store())
        order.result.problem = PROBLEMS['stopped']  # 读完才清掉；中途停下的换成停下的原因
        order.begun.set()
        try:
            self.read()
        finally:
            self.order = None
            order.over.set()

    @stop_outcome.reported
    def read(self):
        with acquire_window_lease() as lease:
            self.note_start(ActionJournal())
            native = self.executor.interaction.foreground_input()
            try:
                self.show_outcome(importer.GachaRun(self, native, lease, self.order).run())
            finally:
                monitors = native.hwnd_window.visible_monitors
                if native in monitors:
                    monitors.remove(native)
