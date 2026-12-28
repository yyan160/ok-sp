"""领奖页面共用的返回目标和红点判断。"""
from src.daily_flow.modules.reward_types import ESC, Snapshot, Target


def page(name, targets=(), payload=()):
    return Snapshot(name, (Target(ESC, None), *targets), payload)


def _red(frame, x, y):
    import cv2
    return cv2.countNonZero(cv2.inRange(frame[y-13:y+13, x-13:x+13, :3],
                                        (0, 0, 165), (115, 120, 255))) >= 65
