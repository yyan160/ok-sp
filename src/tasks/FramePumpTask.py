"""常驻取帧任务：开启「启用模糊」后让 executor 持续取帧，使 blur_area 的模糊叠加保持刷新。

ok-script 的 blur 叠加依赖 executor 取帧来刷新；本任务持续取帧、
不识别、不输入，默认启用但不在任务列表显示，避免打扰用户。
"""
from ok import TriggerTask

POLL = .02  # 关闭模糊时，多久看一次是否又开启了


class FramePumpTask(TriggerTask):
    requires_foreground = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '模糊保持'
        self.description = '持续取帧以刷新 UID 模糊叠加（无识别、无输入）。'
        self.visible = False
        self.default_config['_enabled'] = True

    def should_trigger(self):
        blur = self.executor.blur_overlay_processor
        if blur is None:
            return False
        if blur.enabled():
            self.trigger_interval = 0  # 一直取帧：打开遮挡、切回游戏时都要尽快盖住 UID
            return True
        self.trigger_interval = POLL
        super().should_trigger()  # 记录这次检查的时间，执行器空闲时按它决定等多久
        return blur.overlay_active  # 刚关闭模糊：再取一张画面，让框架清除遮挡

    def run(self):
        self.next_frame()  # 驱动 executor 取帧，刷新 blur overlay
        return False  # 保持轮转，不结束
