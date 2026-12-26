"""普通桌面启动控制器连接成功后，由 OK 在所选任务之前执行登录。"""
from src.tasks.BaseSPTask import BaseSPTask
from ok.task.exceptions import TaskDisabledException

from src.launcher import enter_game
from src.windows import _start_game_device


class LauncherTask(BaseSPTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '启动白银之城'
        self.visible = False
        self.enable_after_start = True

    def run(self):
        try:
            if not _start_game_device(self._app.start_controller, task=self):
                raise TaskDisabledException('游戏启动已取消或超时')
            # 冷启动时，框架首次调用 on_run 后才会绑定游戏的交互对象。
            interaction = self.executor.interaction
            interaction.on_run()
            window = interaction.capture.hwnd_window
            if not window.is_foreground():
                window.bring_to_front()
            enter_game(interaction, self, already_running=self.already_running)
        except Exception:
            # OK 默认在单项失败后继续取队列，登录失败时不能继续运行日常。
            self.executor.pause()
            for task in self.executor.onetime_tasks:
                if task is not self and task.enabled:
                    task.disable()
            raise
