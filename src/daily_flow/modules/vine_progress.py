"""已确认的红蔷薇关卡页左栏，核对当前选中首个未通关且解锁的关卡。"""
import numpy as np


ROWS = (180, 290, 400, 510, 620, 731, 842, 952)


def _lock(cell):
    """锁是一两个像素宽的浅色细线，4K、2K 缩小后变淡：和本格底色比，不看固定亮度。"""
    low = cell.min(axis=2)
    neutral = cell.max(axis=2) - low < 40
    base, top = int(np.median(low)), int(low[neutral].max(initial=0))
    return top - base > 80 and int((neutral & (low > base + .45*(top-base))).sum()) >= 80


def _observe(frame, count=8):
    """只读左栏，返回选中项和各行证据，不产生点击。"""
    if (type(count) is not int or not 1 <= count <= len(ROWS) or not isinstance(frame, np.ndarray) or frame.shape != (1080, 1920, 3)
            or frame.dtype != np.uint8):
        return (), ()
    area = frame[130:1000, 70:250, :3].astype(np.int16)
    b, g, r = (area[:, :, i] for i in range(3))
    green = (g > 95) & (g-r > 10) & (g-b > 35) & (r > 65)
    gold = (r > 140) & (g > 120) & (b < 180) & (r-b > 30) & (g-b > 15)
    states = []
    selected = []
    for i, center in enumerate(ROWS[:count]):
        y = center-130
        cleared = int(green[y-23:y+23, 10:55].sum()) >= 160
        locked = _lock(area[y-23:y+23, 10:55])
        # 数金线盖住了多少列（共 180），不数像素总数：线粗一点细一点结果一样。
        highlight = (int(gold[y-45:y-35].any(axis=0).sum()) >= 120
                     and int(gold[y+35:y+45].any(axis=0).sum()) >= 140)
        if highlight:
            selected.append(i)
        states.append((cleared, locked))
    return tuple(selected), tuple(states)


def _next_index(states, *, allow_first=False):
    if not 1 <= len(states) <= len(ROWS):
        return None
    i = next((j for j, s in enumerate(states) if s != (True, False)), len(ROWS))
    # 左栏必须显示连续已通过的关卡，紧邻的下一关无勾无锁，其后的关卡全部锁住。
    # 刚切换到新角色（0/N）时允许首个未通关关为第 1 关；同角色切关仍须 i > 0。
    low = 0 if allow_first else 1
    if (low <= i < len(states) and states[i] == (False, False)
            and all(s == (False, True) for s in states[i+1:])):
        return i
    return None


def next_stage_ready(frame, count=8, *, allow_first=False) -> bool:
    selected, states = _observe(frame, count)
    return len(selected) == 1 and selected[0] == _next_index(states, allow_first=allow_first)


def next_stage_selection(frame, count=8, *, allow_first=False):
    selected, states = _observe(frame, count)
    i = _next_index(states, allow_first=allow_first)
    if i is not None and len(selected) == 1 and selected[0] < i:
        return 180, ROWS[i]
    return None


def no_next_stage(frame, count=8) -> bool:
    """每一关不是打过了就是还锁着。"""
    _, states = _observe(frame, count)
    return bool(states) and all(cleared != locked for cleared, locked in states)


def stage_evidence(frame, count=8):
    selected, states = _observe(frame, count)
    labels = {(True,False):'已通关',(False,True):'锁定',(False,False):'无勾锁',(True,True):'冲突'}
    return f'选中={tuple(i+1 for i in selected)}，关卡状态={tuple(labels[s] for s in states)}'
