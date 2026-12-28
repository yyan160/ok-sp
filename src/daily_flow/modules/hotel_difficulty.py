"""旅馆的三个层级，每个层级五个难度槽。档位与房间数量无关。"""

import numpy as np

LEVEL = '旅馆层级'
LEVELS = '辉煌岁月', '窃语与秘辛', '摩登时代'
MODE = '旅馆难度'
OFFSET = 'X（降低档数）'
TIERS = ('I', 'II', 'III', 'IV', 'V')
FIXED = {'难度 ' + tier: tier for tier in TIERS}
OPTIONS = ('最低', *FIXED, '最高', '最高-X')
CENTERS = (99, 383, 666, 949, 1232)


def configure(task):
    task.default_config.update({LEVEL: LEVELS[0], MODE: OPTIONS[0], OFFSET: 1})
    task.config_type[LEVEL] = {'type': 'drop_down', 'options': list(LEVELS)}
    task.config_type[MODE] = {'type': 'drop_down', 'options': list(OPTIONS),
                              'sub_configs': {'最高-X': [OFFSET]}}
    task.config_type[OFFSET] = {'min': 1, 'max': len(TIERS)-1}
    task.config_description[LEVEL] = '从大世界或旅馆大厅启动时打哪个层级。'
    task.config_description[MODE] = '可直接选难度 I～V。还没解锁时改打已解锁的最高难度。'


def level_in(text):
    """这段文字里写的是哪个层级，没写时返回 None。"""
    return next((name for name in LEVELS if name + '层级' in text), None)


def target(config, highest):
    mode = config.get(MODE, OPTIONS[0])
    if mode == OPTIONS[0]:
        return 'I'
    chosen = FIXED.get(mode)
    if chosen and highest is None:
        return chosen  # 从房间启动时，按所选难度核对。
    if highest not in TIERS:
        return None
    if chosen:
        return TIERS[min(TIERS.index(chosen), TIERS.index(highest))]
    if mode == '最高':
        return highest
    offset = config.get(OFFSET, 1)
    if mode == '最高-X' and type(offset) is int and 1 <= offset < len(TIERS):
        return TIERS[max(0, TIERS.index(highest)-offset)]
    return None


def levels(frame):
    # 用整排难度档的暗底和白字作参照，避开零星亮点。
    dark, white = np.percentile(frame[940:996, 73:1350, :3].min(axis=2), (10, 99.25))
    return dark, white - dark


def _stripe(frame, x):
    # 红底和蓝底的档位都有光带，按每个像素最亮的通道比较。
    return frame[1001:1009, x-25:x+139, :3].max(axis=2)


def _slot(frame, x, dark, span):
    badge = frame[940:994, x-26:x+26, :3].min(axis=2)
    name = frame[969:996, x+28:x+115, :3].min(axis=2)
    if (badge > dark + .70*span).sum() >= 165 and (name > dark + .65*span).sum() >= 160:
        # 底边光带与下方光晕都要比其他解锁档亮。
        stripe = _stripe(frame, x)
        glow = frame[1009:1017, x-25:x+125, :3].max(axis=2)
        return (stripe.mean()-dark)/span, (glow.mean()-dark)/span
    # 手动点开辉煌岁月后，光标会停在第五档徽章下半部，锁标本身仍须完整。
    if (badge[:34] > dark + .50*span).sum() > 30 or (name > dark + .80*span).sum() > 40:
        return None
    lock = frame[958:989, x+57:x+86, :3].min(axis=2)
    base, edge = np.percentile(lock, (50, 95))
    if edge - base < .12*span:
        return None
    bright = lock > (base + edge)/2
    if (100 <= bright.sum() <= 340 and bright[:12].sum() >= 20
            and bright[12:, :8].sum() >= 16 and bright[12:, -8:].sum() >= 16
            and bright[12:23, 8:21].sum() < 60):
        return 'locked'
    return None


def read_slots(frame):
    """仅接受连续解锁、唯一选中的布局。漏读不能当作锁定来推算最高档。"""
    dark, span = levels(frame)
    if span < 90:
        return None
    states = [_slot(frame, x, dark, span) for x in CENTERS]
    count = len(states) - states.count('locked')
    if not count or None in states or 'locked' in states[:count]:
        return None
    lights = states[:count]
    selected = lights.index(max(lights))
    stripe, glow = lights[selected]
    if stripe < .24 or glow < .12:
        return None
    if (_stripe(frame, CENTERS[selected]) > dark + .48*span).sum() < 65:
        return None
    # 其余档应同样暗，不能把两条亮度不同的选中光带当成一条。
    others = lights[:selected] + lights[selected+1:]
    if others and (np.ptp(others, axis=0) > (.09, .08)).any():
        return None
    if count == 2:
        # 只有一个对照档，没法比较其余档的亮度差。若它也有亮边和明显高于背景的光晕，就停手。
        x = CENTERS[1-selected]
        below = frame[1017:1025, x-25:x+125, :3].max(axis=2).mean()
        if others[0][1] - (below-dark)/span >= .12 and (_stripe(frame, x) > dark + .48*span).sum() >= 65:
            return None
    for line, halo in others:
        if stripe - line < .08 or glow - halo < .07:
            return None
    return TIERS[selected], TIERS[count-1]


def two_bars(bright):
    """按每列亮点数找两条竖线，周围和中间都要干净。"""
    import numpy as np
    columns = np.flatnonzero(bright >= 11)
    if not len(columns):
        return False
    bars = np.split(columns, np.flatnonzero(np.diff(columns) > 1)+1)
    clear = np.ones(len(bright), bool)
    for bar in bars:
        clear[max(0, bar[0]-1):bar[-1]+2] = False
    return bool(len(bars) == 2 and max(map(len, bars)) <= 4 and (bright[clear] < 5).all()
                and 5 <= bars[1].mean()-bars[0].mean() <= 9)


def title_matches(frame, text, selected):
    if text != '难度' + selected:
        return False
    if selected in ('I', 'II', 'III'):
        # OCR 偶尔把 III 截成 II 或 I。核对标题中各条竖线及紧随其后的空白。
        ink = frame[142:168, 1487:1524, :3].min(axis=2) > 105
        bars = [ink[:, i:i+9].sum(axis=0).max() >= 10 for i in (0, 9, 18, 27)]
        return bars == [i < len(selected) for i in range(4)]
    return True
