"""红藤牌桌的倍速按钮。只在手牌已稳定、准备选牌时操作。"""
from functools import lru_cache

from src.daily_flow.modules.vine_recog import _full_frame, template_image


OPTION = '两倍速出牌'
BUTTON = (206, 57)


@lru_cache(maxsize=1)
def _digits():
    return tuple(template_image(f'speed{n}', (195, 53), (12, 17, 3)) for n in (1, 2))


def read_speed(frame):
    """只比框内的 1.0 和 2.0，避开转动的箭头。"""
    import cv2

    if not _full_frame(frame) or any(t is None for t in _digits()):
        return None
    area = frame[52:66, 194:213, :3]
    # 半透明遮挡时相关度仍可能很高。实图数字的绿色通道标准差为 60～78。
    if area[:, :, 1].std() < 45:
        return None
    one, two = (cv2.matchTemplate(area, t, cv2.TM_CCOEFF_NORMED).max() for t in _digits())
    # 实图：4K 1.0，1080p .94，2K .91，另一档低 .13 以上；没有按钮时不到 .35。
    if max(one, two) >= .85 and abs(one-two) >= .10:
        return 1 if one > two else 2


class _ButtonChanged(Exception):
    """悬停后牌桌或倍速已变，回到选牌流程。"""


class TableSpeed:
    def __init__(self):
        self.clicks = self.misses = 0
        self.done = False

    def _slow(self, task, frame):
        if self.done or task.config.get(OPTION, True) is not True:
            return False
        speed = read_speed(frame)
        if speed == 2:
            self.done = True
            if self.clicks:
                task.info_set('红藤倍速', '已切换到两倍速')
        elif speed is None:
            self.misses += 1
            if self.misses == 2:
                self.done = True
                task.info_set('红藤倍速', '两次没看清倍速，按当前速度继续出牌')
        elif self.clicks < 2:
            return True
        else:
            self.done = True
        return False

    def __call__(self, task, native, frame, guard, read_hand):
        """返回 True 时本帧不选牌。点击后由下一次选牌前的新画面确认。"""
        if not self._slow(task, frame):
            return False

        def still_slow():
            guard()
            if getattr(native, 'point', None) is not None:
                fresh = read_hand()
                guard()
                if fresh is None or not self._slow(task, fresh):
                    raise _ButtonChanged

        try:
            native.click_client('vine_speed', BUTTON, still_slow)
        except _ButtonChanged:
            return True
        self.clicks += 1
        return True
