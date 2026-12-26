from time import monotonic

from ok import BaseTask, og
from ok.ui.qt.kit import icon

from src.estate import EstateSession, GUIDE, UNKNOWN, ESTATE, pair
from src.estate_reader import read_estate


class EstateTask(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '城市地产（只读核验）'
        self.description = '手动切页，每页等待读数稳定。普通收益领取前后请停留，看到核验结果再离开。'
        self.default_config.update({'观察秒数': 60, '最低置信度（%）': 70})
        self.config_type['观察秒数'] = {'min': 10, 'max': 180}
        self.config_type['最低置信度（%）'] = {'min': 1, 'max': 100}

    def run(self):
        session = EstateSession()
        until = monotonic() + min(180, max(10, self.config['观察秒数']))
        threshold = self.config['最低置信度（%）'] / 100
        result = None
        while monotonic() < until:
            frame = self.next_frame()
            if frame is None or not frame.size:
                self.log_error('截图中断，结束地产观察。')
                return
            view, _, _ = read_estate(self, frame, threshold)
            result = session.feed(view, monotonic())
            self.info_set('当前页面', result.page)
            self.info_set('剩余秒数', max(0, round(until - monotonic())))
            estate = result.page == ESTATE
            self.info_set('普通收益', pair(view.amount) if estate else '—')
            self.info_set('余额', pair(view.balance) if estate else '—')
            self.info_set('状态', result.items[0].evidence if estate else '—')
            self.info_set('提示', GUIDE.get(result.page, result.note))
            if estate and session.verified:
                break
            self.sleep(.15)
        if result is not None:
            if result.page == UNKNOWN:
                self.log_info('结束时没有稳定的地产画面。')
            og.my_app.ready.emit(None, result)
