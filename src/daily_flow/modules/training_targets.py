"""按所选历练定位目标。地图只接受直达入口。"""
from src.daily_flow.modules.training_catalog import GROUPS, category, list_target
from src.daily_flow.modules.training_vision import Scene, _balance, _read

TARGET = '历练目标'
OFF = '不刷'
EXERCISE = '实战锻炼'

# 不按某个账号的传送状态筛选。周本的 60 精力编队页不套用普通副本结算。
TARGETS = tuple(name for group, names in GROUPS.items() if group != '重案回顾' for name in names)
_MAP_TEMPLATES = {EXERCISE:'map', '燃烧实验':'flame_map', '重力实验':'gravity_map',
                  '狼王的狩猎':'wolf_map', '乱党的骚动':'riot_map'}


def indirect(hit):
    return bool((hit('training_notice', 878, 360, 1046, 476, .86)
                 and hit('training_indirect', 655, 463, 1265, 591, .86))
                or (hit('training_track', 1664, 940, 1842, 1032, .85)
                    and hit('training_nearby', 1396, 940, 1595, 1032, .85)))


def _button(frame, hit):
    import cv2
    import numpy as np
    # 两个短按钮即使只露出一个，也不能当成长按钮。只有两者都在才由 indirect 判为不可直达。
    if (hit('training_track', 1664, 940, 1842, 1032, .85)
            or hit('training_nearby', 1396, 940, 1595, 1032, .85)):
        return None, '看到了前往或追踪'
    button = hit('training_travel', 1490, 932, 1793, 1035, .84)
    if not button:
        return None, '看到了标价，没认出快速移动'
    if not hit('training_direct_left', 1385, 943, 1496, 1040, .78):
        return None, '没认出按钮左端'
    if not hit('training_direct_right', 1755, 942, 1888, 1040, .78):
        return None, '没认出按钮右端'

    # 用同帧标价白字和下方暗底作参照。金色流光会压低蓝色，取绿色比亮度。
    price = frame[887:938, 1538:1716, :3]
    dark = np.median(frame[940:955, 1460:1790, 1])
    span = np.percentile(price[:, :, 1], 99) - dark
    if span < 112:  # 录像调暗三成后仍有 131，提高两成对比度再对半混合最多 111
        return None, '标价和底色太接近'
    # 右边流光较暗。两侧都要有八成以上的亮底，字与底也不能一起淡掉。
    for x, level in ((1460, .83), (1710, .64)):
        lit = (frame[975:1000, x:x+80, 1] > dark + level*span).mean()
        if lit <= .80:
            return None, f'快速移动按钮亮区只有{lit:.0%}'
    # 画面过亮时两侧都可能过线。用中值去掉小窗口放大后字边的亮点，再与按钮高亮处比。
    peak = np.percentile(cv2.medianBlur(price[:, :, 1], 3), 99.9)
    if np.percentile(frame[975:1000, 1425:1820, 1], 99) < .99*peak:
        return None, '快速移动按钮变暗'
    label = frame[971:1003, 1578:1678, :3]
    ink, fill = np.percentile(label[:, :, 1], (10, 75))
    if fill - ink < .46*span:
        return None, '快速移动的字太淡'
    # 灰按钮加上全屏暖色后也会偏黄，但字与底的红蓝比例几乎不变。整页去色时两处都为零。
    def color_spread(area):
        blue, green, red = area.astype(np.float32).T
        return np.std((red-blue)/(green+1))

    if color_spread(label) < .1*color_spread(price):
        return None, '快速移动按钮发灰'
    return button, ''


def direct(frame, hit):
    if not indirect(hit):
        return _button(frame, hit)[0]


def recognize(frame, task, hit, target, *, bright_key=None):
    if target not in TARGETS or indirect(hit):
        return Scene()

    def words(box):
        if not callable(getattr(task, 'ocr', None)):
            return ()
        return tuple(w.text.strip().replace(' ', '') for w in _read(task,frame,box))

    if hit('training_heading', 560,182,784,290,.90):
        step = list_target(frame, hit, target, read=lambda box: [
            (w.text.strip().replace(' ', ''), round(w.x*1920), round(w.y*1080)) for w in _read(task, frame, box)]
            if callable(getattr(task, 'ocr', None)) else [])
        if step:
            energy, cap = _balance(task,frame,1571)
            return Scene(*step, energy, energy_cap=cap)
        return Scene(detail='没认出历练分类或副本卡片')

    if hit('training_travel_cost', 1482,851,1779,962,.86):
        point, detail = _button(frame, hit)
        if not point:
            return Scene(detail=detail)
        marker = _MAP_TEMPLATES.get(target)
        if not (marker and hit('training_'+marker,1362,14,1646,114,.90)):
            names = words((1412,33,1614,92))
            if names != (target,):
                # 只显示目标名中读到的片段，不把无关画面里的文字写进日志。
                part = f'，只读到「{names[0]}」' if len(names) == 1 and names[0] in target else ''
                return Scene(detail='没认出副本名'+part)
        return Scene('travel',point)

    # H 键底板半透明，亮色天空下整块模板会不过线，改比键帽内部。
    if hit('hud_h',310,25,365,88,.84) or bright_key and bright_key():
        # 传送后只允许朝正前方的同名、同分类标记短距离接近。
        if target == EXERCISE and any(
                hit('training_'+key,641,221,1055,473,.76)
                for key in ('gate','gate_med','gate_mid','gate_walk','gate_near','portal1','portal2')):
            return Scene('gate_walk')
        if words((641,214,1056,464)) == (target, category(target)):
            return Scene('gate_walk')
        return Scene(detail='没认出入口的副本名或分类')
    if hit('training_travel', 1490, 932, 1793, 1035, .84):
        return Scene(detail='没认出快速移动的标价')
    return Scene()
