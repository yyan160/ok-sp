"""国服 1920×1080 历练详情左侧六行。仅返回已确认的当前档与最高可用档。"""

NECESSARY = NEEDS = (
    'training_level_selected', 'training_level_row', 'training_level_lock', 'training_level_tier',
    'training_level_edge', 'training_level_lock_selected', 'training_level_tier_inverse',
)


def level_point(level):
    if type(level) is not int or not 1 <= level <= 6:
        raise ValueError('历练难度必须为一阶至六阶')
    return 210, 145 + 81*(level-1)


def _read_row(frame, hit, y, named=None):
    def mark(name, left, right, margin, threshold):
        return hit('training_level_'+name, left, y-margin, right, y+margin, threshold=threshold)

    tier = mark('tier', 184, 271, 22, .80)
    inverse = not tier and mark('tier_inverse', 184, 271, 22, .87)
    place = tier or inverse
    if place and abs(place[1]-y) > 5:
        return None
    selected = mark('selected', 12, 68, 36, .86)
    row = mark('row', 21, 64, 36, .87)
    if not selected and not row:
        # 选中标记的花瓣会旋转。金边位置固定，但序号周围仍须有完整可见的花饰。
        edge = mark('edge', 12, 52, 36, .88)
        flower = frame[y-19:y+20, 44:98, :3].min(axis=2)
        if (not edge or abs(edge[0]-30) > 3 or (flower > 99).mean() < .72
                or (flower > 231).mean() > .08 or (flower < 45).mean() > .22):
            return None
        selected = edge
    if bool(row) == bool(selected) or abs((row or selected)[1]-y) > 4:
        return None
    # 选中行是白字压白底。副本名较长时「阶」落在纹理上，实机只有 0.788 分。这时要把整行读成「副本名·几阶」才算。
    if not place and not (selected and named and named()):
        return None
    lock = mark('lock', 306, 355, 24, .86)
    # 忽略右上角「新」。同时验证左侧序号、名称亮字、行底色以及右侧锁孔区域。
    name = frame[y-15:y+14, 102:181, :3].min(axis=2)
    roman = frame[y-18:y+18, 52:76, :3].min(axis=2)
    fill = frame[y-15:y+19, 263:296, :3].min(axis=2)
    badge = frame[y-12:y+17, 317:342, :3].min(axis=2)
    if selected:
        if lock or (fill > 132).mean() < .95:
            return None
        # 预览锁档也有高亮花饰，但「阶」字和锁形同时反色，不代表可以进入。
        locked_selection = mark('lock_selected', 306, 355, 24, .90)
        if inverse:
            if (not locked_selection or abs(locked_selection[1]-y) > 5
                    or (badge < 112).sum() < 190 or (badge > 172).sum() < 220
                    or (name < 139).sum() < 135 or (roman < 122).sum() < 32):
                return None
            return 'selected_locked'
        if (locked_selection or (badge > 128).mean() < .9
                or (name > 193).sum() < 75 or (roman < 92).sum() < 20):
            return None
        return 'selected'
    if inverse or not 8 <= fill.mean() <= 42:
        return None
    if lock:
        if (abs(lock[1]-y) > 5 or (badge > 48).sum() < 160 or (name > 70).sum() > 30
                or (name > 31).sum() < 190 or (roman > 32).sum() < 18):
            return None
        return 'locked'
    if ((name > 80).sum() < 220 or (roman > 76).sum() < 28
            or not 8 <= badge.mean() <= 42 or (badge > 50).sum() > 25):
        return None
    return 'unlocked'


def read_levels(frame, hit, named=None):
    """named(第几档) 读那一行的字，和副本名、阶数完全一致才返回真。只在选中行的「阶」没认出时才读。"""
    if frame is None or len(frame.shape) != 3 or frame.shape[:2] != (1080, 1920) or frame.shape[2] < 3:
        return None
    selected, first_locked = None, 7
    for level in range(1, 7):
        state = _read_row(frame, hit, level_point(level)[1], named and (lambda: named(level)))
        if state is None:
            return None
        if state in ('selected', 'selected_locked'):
            if selected is not None:
                return None
            selected = level
        if state in ('locked', 'selected_locked'):
            first_locked = min(first_locked, level)
        elif first_locked <= level:
            return None  # 锁档下方出现可用行，证据冲突。
    if selected is None or first_locked == 1:
        return None
    return selected, first_locked-1
