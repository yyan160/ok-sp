"""地产专用：目标按钮解析、旧提交记录和回执。"""
import os
import time

import win32gui

from src.estate_live import LiveInput, LOCK
from src.estate_run import BONUS, ESC, INCOME, button


class EstateInput(LiveInput):
    journal = None

    def send(self, action, boxes):
        self.check()
        self.point = None
        if action == ESC:
            self.send_key('esc', down_time=.06)
            return
        point = button(action, boxes)
        if point is None:
            raise RuntimeError('缺少唯一的目标按钮，未点击。')
        x, y = point
        w, h = self.size
        client = round(x*w/1920), round(y*h/1080)
        self._settle_cursor(client, .09)
        if action in (BONUS, INCOME) and self.journal:
            self.token = self.journal.begin_estate(action)
            self.pending = action
        elif action in (BONUS, INCOME):
            # 必须先取得独占记录。中断、超时、输入失败或异常退出均保留待核验状态。
            LOCK.parent.mkdir(exist_ok=True)
            with LOCK.open('x', encoding='utf8') as f:
                self.pending = action
                f.write(time.strftime('%Y-%m-%d %H:%M:%S ') + action)
                f.flush()
                os.fsync(f.fileno())
        self._click_tol = self._cursor_tol()
        try:
            self.click(name=action, down_time=.06)
        finally:
            self._click_tol = 0

    def confirmed(self, action):
        if self.pending != action:
            raise RuntimeError('提交与回执不匹配。')
        if self.journal:
            self.journal.confirm(self.token, action)
        else:
            LOCK.unlink()
        self.pending = None
