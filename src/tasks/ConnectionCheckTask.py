"""连接自检（只读，#67）：在 OK 已连接时补测取帧和尺寸一致性，不发送任何输入。"""
from ok import BaseTask, og
from ok.task.exceptions import FinishedException, TaskDisabledException
from ok.ui.qt.kit import icon

from src.connection_check import capture_target, run_check


class ConnectionCheckTask(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '连接自检（只读）'
        self.description = '检查游戏窗口、权限、取帧、尺寸和识别模板，给出处理建议。不发送键鼠，不切换窗口。'

    def check_exit_policy(self):
        # 与 DailyUnifiedTask.check_exit_policy 相同：诊断完成后不能触发 OK 的「完成后退出」关闭游戏。
        if self.executor.exit_event.is_set():
            raise FinishedException()
        if (getattr(self, 'exit_after_task', False) or getattr(self.executor, 'exit_after_task', False)
                or getattr(self, 'config', {}).get('Exit After Task')):
            self.log_warning('连接自检不允许完成后退出游戏，请先关闭该设置。', screenshot=False)
            raise TaskDisabledException()

    def run(self):
        self.check_exit_policy()
        method = getattr(self.executor, 'method', None)
        before = capture_target(method)
        name = type(method).__name__ if method is not None else None
        # 先在任务线程取帧：停止任务或退出程序的异常照常抛出，其余截图错误只记为「截图出错」。
        try:
            frame = self.next_frame()
        except (TaskDisabledException, FinishedException):
            raise
        except Exception:  # noqa: BLE001
            frame = None
            status = 'error'
        else:
            status = 'ok' if frame is not None and getattr(frame, 'size', 0) else 'empty'
        # 取帧前后截图目标须是同一窗口，否则交给判定显示「未确认绑定」。
        after = capture_target(getattr(self.executor, 'method', None))
        target = before if before is not None and before == after else None
        size = (int(frame.shape[1]), int(frame.shape[0])) if status == 'ok' else None
        result = (status, name, size, target)
        report, body, brief = run_check(frame_probe=lambda: result)
        self.check_exit_policy()
        self.info_set('异常项', len(report.failures))
        og.my_app.ready.emit(None, body + '\n\n可复制摘要：\n' + brief)
        self.log_info(f'连接自检完成：{report.overall}')
