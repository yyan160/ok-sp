"""只在页面未识别或等待超时时检查画面：颜色有没有被改过，角上有没有叠着别的软件的字。"""
import re

import cv2
import numpy as np
from src.daily_flow.failure import Kind

_MARKS = (('settings_close', 1808, 14, .95), ('menu_anchor', 266, 279, .94), ('hud_alt', 1804, 84, .90),
          ('hud_esc', 1804, 84, .90), ('hud_h', 314, 33, .92), ('hud_esc', 40, 75, .78))
# 帧数和温度显示叠在左上角或右上角，会挡住标题、房号和叉号。游戏自己在这两处不写这些词。
_OVERLAY = re.compile(r'(?<![A-Za-z])(?:FPS|GPU|CPU|RAM)(?![A-Za-z])|MHz|℃|°C|D3D1[12]', re.I)


def _gray(image):
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def _colors(image, bright):
    gray = _gray(image)
    low, high = np.percentile(gray, (40, bright))
    return np.median(image[gray <= low], 0), np.median(image[gray >= high], 0)


def measure(frame, features):
    """按灰度形状定位，再返回各通道增益、偏移、明暗两端的偏差和分数。"""
    for name, x, y, limit in _MARKS:
        if (feature := features.get_feature_by_name(frame, 'sp_auto_' + name)) is None:
            continue
        ref = feature.mat[3:-3, 3:-3] if x == 40 else feature.mat  # 左上角 Esc 的外框会透出场景
        h, w = ref.shape[:2]
        area = frame[y:y+h+24, x:x+w+16, :3]
        _, score, _, (i, j) = cv2.minMaxLoc(cv2.matchTemplate(_gray(area), _gray(ref), cv2.TM_CCOEFF_NORMED))
        patch = area[j:j+h, i:i+w]
        if name == 'settings_close' and .88 <= score < limit:
            # 悬停时叉号会变白。只在左侧有对称的小房子时借同色的房子比。
            patch = frame[y+j:y+j+h, x+i-75:x+i-75+w, :3]
            g = _gray(patch)
            if cv2.matchTemplate(g, g[:, ::-1], cv2.TM_CCOEFF_NORMED).item() < .88:
                continue
        elif score < limit:
            continue
        bright = 92 if name == 'menu_anchor' else 97
        (low, high), (dark, light) = _colors(ref, bright), _colors(patch, bright)
        d, b = dark-low, light-high
        # 淡出时控件可能单独变暗，别处仍有白字。
        if (light-dark).mean() < 100 or b.mean() < -31 and np.ptp(b) < 27 and frame[::8, ::8, :3].min(2).max() > 235:
            return None
        gain = (light-dark)/(high-low)
        score = max(abs(d.mean())/11, b.mean()/11, -b.mean()/31, np.ptp(b)/27)
        return gain, dark-gain*low, np.r_[d.mean(), b], score


def overlaid(frame, task):
    from src.daily_flow.ocr import read_region_words
    try:
        return any(_OVERLAY.search(' '.join(read_region_words(frame, task, x, 0, x+640, 260))) for x in (0, 1280))
    except Exception:  # 读不了字就只看颜色
        return False


def hint(task, result):
    frames = getattr(task, '_result_frames', None)
    if (result.kind not in (Kind.UNRECOGNIZED, Kind.TIMEOUT) or result.pending  # 认不出按钮时常常是等到超时
            or not frames or len(frames) != 2):
        return ''
    try:
        if overlaid(frames[1][1], task):  # 先查它：盖在图标上的字也会让颜色对不上
            task._result_frames = None
            return '。画面角上叠着帧数或温度显示（小飞机、显卡浮窗这类），会挡住程序要认的字，关掉再试'
        if frames[0][0] is frames[1][0]:  # 同一个取帧检查才排除了重复截图
            u, v = (measure(frame, task.executor.feature_set) for _, frame in frames)
            if u and v and min(u[3], v[3]) > 1 and abs(u[2]-v[2]).max() <= 9:
                task._result_frames = None
                return '。画面颜色和游戏原来的不一样，多半开了 HDR 或显卡滤镜，关掉再试'
    except Exception:  # 诊断失败仍显示原建议
        pass
    return ''
