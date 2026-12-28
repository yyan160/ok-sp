"""共享的键帽视觉判断。只判定 H、Tab、F 等图案，不识别玩法或决定是否交互。"""
from functools import lru_cache
from pathlib import Path

from src.resolution import BASE, source_size

# 沿用已审核的 F 键模板及文件名，旅馆的灰度粗筛与这里的彩色复核各自缓存。
F_TEMPLATE = 'sp_auto_training_reward_f_1920x1080_928_548.png'


def key_inside(frame, template, area=(310, 25, 365, 88), rows=slice(3, -3), cols=slice(3, -3), size=1.):
    """键帽模板外圈带着原来的背景色，换了背景就对不上。只比不透明的键帽内部，门槛反而提高。默认找左上角 H 键。
    size：画面上的键帽是模板的几倍大。"""
    import cv2
    if source_size()[0] < BASE[0]:
        # 小窗口的画面是放大来的，字边发虚：模板也柔化一下再比，门槛不变。真实 720p 窗口里 F 键的得分升 0.02 以上。
        template = cv2.GaussianBlur(template, (0, 0), .65)
    # 键帽只有二十多像素，差半个像素就掉分：两边都放大 4 倍再对齐。实机 18 帧在强光内外都是 0.97。
    x, y, r, b = area
    crop = cv2.resize(frame[y:b, x:r, :3], None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    inner = template[rows, cols, :3]
    return any(cv2.matchTemplate(crop, cv2.resize(inner, None, fx=4*size*s, fy=4*size*s, interpolation=cv2.INTER_CUBIC),
                                 cv2.TM_CCOEFF_NORMED).max() >= KEY_INSIDE for s in (1., 1.02, .98))


KEY_INSIDE = .93


def hud_key(frame, features, name='hud_h'):
    """整块 H 或 Tab 模板没过线时的补充判断：键帽底板半透明，多云天空或强光会拉低整块得分。"""
    feature = getattr(features, 'feature_dict', {}).get('sp_auto_'+name)
    if name == 'hud_tab' and feature is not None:
        # Tab 外框更宽，只比中间的字。720p 整块 0.737，去掉四边后 0.957。骑着马时高一格。
        return any(key_inside(frame, feature.mat, (1812, y, 1873, y+40), slice(4, -4), slice(4, -4)) for y in (1018, 976))
    return feature is not None and key_inside(frame, feature.mat)


def prompt_key(frame, template):
    """画面中间的交互 F 键：退出历练后白色沙漏底座正好在键帽后面，整块模板只有 0.74。
    只比中间 22 像素，外沿会透进后面的颜色。旅馆录像里停稳的 F：4K、2K 0.98，1080p 0.94 以上，720p 0.96 以上；
    照样子改成 E 的最高 0.91，没有提示的最高 0.75。"""
    return key_inside(frame, template, (896, 504, 986, 628), slice(5, 27), slice(6, 28))


@lru_cache(maxsize=1)
def _f_key():
    import cv2
    import numpy as np
    path = Path(__file__).resolve().parents[2]/'assets/templates'/F_TEMPLATE
    image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError('缺少按键模板 training_reward_f')
    return image


def f_prompt(frame):
    """交互提示的按键是不是 F，给靠文字认提示的地方用：孤立的一个 F，文字识别常常漏掉（旅馆红毯上只有 0.68 分）。"""
    return getattr(frame, 'shape', ())[:2] == (1080, 1920) and prompt_key(frame, _f_key())


def button_key(frame):
    """旅馆选牌、重塑页右下角「F 确认」的按键是不是 F：和交互提示是同一个图案，小一成。
    录像里 4K、2K 0.98，1080p、720p 0.97；照样子改成 E 的最高 0.90，没有键的最高 0.71。"""
    return key_inside(frame, _f_key(), (1670, 969, 1712, 1009), slice(5, 27), slice(6, 28), .9)
