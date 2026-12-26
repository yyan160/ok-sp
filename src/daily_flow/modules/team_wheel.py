"""左下角的队伍轮盘：1 上、2 左、3 下、4 右，位置固定。

在场的那个没有数字角标，其余三个都有；中间的圆盘攒满后变成金色。角标是不透明的深色小牌，
模板只取牌面，不含会变的背景。"""
from functools import lru_cache
from pathlib import Path

import numpy as np

TAGS = {1: (172, 816), 2: (94, 924), 3: (198, 999), 4: (270, 899)}  # 角标左上角，1080p 坐标
SIZE, DRIFT = 28, 8     # 战斗中整块界面会左右晃几像素
SEEN, GONE = .75, .60   # 实测 4K、2K、1K 和战斗录像：有角标 0.88 以上，没有的最高 0.44
DISC = (209, 894, 27)   # 中间圆盘
SURE = .85              # 头像认人：实测是本人 0.88～0.97，长得最像的别人 0.74
_FILE = Path(__file__).resolve().parents[3]/'assets/templates/sp_auto_wheel_tags_1920x1080_0_0.png'


@lru_cache(maxsize=1)
def _tags():
    import cv2
    sheet = cv2.imdecode(np.fromfile(_FILE, np.uint8), cv2.IMREAD_UNCHANGED) if _FILE.is_file() else None
    if sheet is None or sheet.shape != (SIZE, SIZE*4, 4):
        raise RuntimeError('缺少队伍角标模板 wheel_tags')
    return {slot: (sheet[:, (slot-1)*SIZE:slot*SIZE, 0].copy(), sheet[:, (slot-1)*SIZE:slot*SIZE, 3].copy())
            for slot in TAGS}


def score(frame, slot):
    """这个位置有数字角标的相似度。"""
    import cv2
    x, y = TAGS[slot]
    tag, mask = _tags()[slot]
    area = cv2.cvtColor(frame[y-DRIFT:y+SIZE+DRIFT, x-DRIFT:x+SIZE+DRIFT, :3], cv2.COLOR_BGR2GRAY)
    found = cv2.matchTemplate(area, tag, cv2.TM_CCOEFF_NORMED, mask=mask)
    return float(np.where(np.isfinite(found), found, -1).max())


def active(frame, members=4):
    """现在谁在场（1～4）。看不清、正在切换或演出时为 None。"""
    scores = {slot: score(frame, slot) for slot in range(1, members+1)}
    gone = [slot for slot, value in scores.items() if value < GONE]
    if len(gone) != 1 or members < 2 or any(value < SEEN for slot, value in scores.items() if slot != gone[0]):
        return None
    return gone[0]


@lru_cache(maxsize=1)
def _people():
    from src.daily_flow.char_recog import CharacterRecognizer
    return CharacterRecognizer()


def mismatch(frame, team):
    """有人和 team 里写的不一样时，说明是几号位；没有就返回空。只有少数角色有轮盘头像，认不出的不管。"""
    from src.daily_flow.char_catalog import resolve_character, zh_name
    state = _people().recognize_wheel(frame, min_score=SURE)
    for n, (slug, name) in enumerate(zip(state.members if state else (), team), 1):
        wanted = resolve_character(name)
        if slug and (wanted is None or wanted.slug != slug):
            return f'{n} 号位是{zh_name(slug)}，轴里写的是{name}'
    return ''


def charged(frame):
    """中间圆盘是否已攒满（金色）。只在轮盘看得见时才有意义。"""
    x, y, r = DISC
    patch = frame[y-r:y+r+1, x-r:x+r+1, :3].astype(np.float32)
    yy, xx = np.ogrid[-r:r+1, -r:r+1]
    blue, green, red = (float(patch[..., i][yy*yy+xx*xx <= r*r].mean()) for i in range(3))
    return red-blue >= 35 and .6 <= green/max(red, 1.) <= .93  # 实测：满 47～117，没满最多 14
