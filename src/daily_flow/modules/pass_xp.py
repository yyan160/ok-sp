"""国服 PC 侦探行令的等级、当前经验与本周经验，无输入。"""
import re
from unicodedata import normalize

from src.daily_flow.daily_catalog import WEEKLY_FULL

WEEKLY_LIMIT = 12000


def read_pass_xp(frame, task, is_record):
    """行录 is_record=True，纪事 False。纪事周经验已满时，允许等级或当前经验缺失。"""
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    import cv2

    def number(x, y, r, b, pattern):
        crop = cv2.copyMakeBorder(frame[y:b, x:r, :3], 4, 4, 6, 6, cv2.BORDER_REPLICATE)
        crop = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        boxes = list(task.ocr(frame=crop, threshold=.75, log=False, screenshot=False) or ())
        if len(boxes) != 1:
            return None
        text = ''.join(normalize('NFKC', boxes[0].name).split())
        match = re.fullmatch(pattern, text)
        return int(match[1]) if match else None

    # 周经验整行含“本周经验上限”，避免把行录右侧的购买控件或其他数字当作进度。
    right = 1270 if is_record else 1650
    weekly = number(right-248, 246, right+4, 279, rf'本周经验上限:([0-9]{{1,5}})/{WEEKLY_LIMIT}')
    if weekly is None or weekly > WEEKLY_LIMIT:
        return None
    level = number(50, 226, 116, 280, r'([1-9][0-9]{0,2})')
    xp = number(127, 249, 225, 279, r'([0-9]{1,3})/1000')
    if not is_record and weekly == WEEKLY_LIMIT:
        return level, xp, weekly
    if level is None or xp is None:
        return None
    if is_record and number(213, 343, 316, 401, r'([1-9][0-9]{0,2})') != level:
        # 行录横向滑动时，左侧第一档未必是当前等级。
        return None
    return level, xp, weekly
