"""红藤秘弈 · 临河区。仅返回当前帧有据可查的导航目标。"""

from src.daily_flow.key_vision import key_inside
from src.daily_flow.modules import activity_marker

NEEDS = tuple('vine_nav_' + key for key in (
    'map', 'location', 'pin', 'travel', 'cards', 'title', 'bridge', 'mid_cards',
    'mid', 'close', 'close_cards', 'near_cards', 'near', 'key', 'prompt',
))
AREAS = {'travel': (1420, 936, 1818, 1031)}


def _marker(hit):
    # 没有读字结果时，沿用原来的图标和同名文字配对。不同大小指向两处时停手。
    marker = None
    for icon, names in (('cards', ('title', 'bridge')), ('mid_cards', ('bridge', 'mid', 'close')),
                        ('close_cards', ('close',)), ('near_cards', ('close', 'near'))):
        top = hit('vine_nav_'+icon, 787, 0, 1050, 488, threshold=.75)
        if not top or not 843 <= top[0] <= 990:
            continue
        x, y = top
        if marker and (abs(x-marker[1]) > 8 or abs(y-marker[2]) > 8):
            return None
        for name in names:
            text = hit('vine_nav_'+name, x-90, y+20, x+90, y+94, threshold=.76)
            if text and abs(top[0]-text[0]) <= 10 and 42 <= text[1]-top[1] <= 70:
                marker = icon, x, y
                break
    return marker and marker[0]


def step(frame, task, hit):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None
    from src.daily_flow.modules.vine import tutorial_title
    if tutorial_title(frame, task):
        return 'ready', None
    from src.daily_flow.modules.pc_ui import activity_hud
    hud = activity_hud(frame, task, hit, .80)
    map_title = hit('vine_nav_map', 1320, 17, 1630, 110, threshold=.84)
    pin = hit('vine_nav_pin', 44, 215, 262, 305, threshold=.76)
    challenge = hit('vine_title', 56, 24, 318, 111, threshold=.82)
    if map_title or pin:
        from src.daily_flow.ocr import PLACE_LINE, region_is
        if hud or challenge or not map_title or not pin or not (
                hit('vine_nav_location', 1340, 107, 1664, 165)
                or region_is(frame, task, PLACE_LINE, '爵区莫戈街临河区')):
            return None
        point = hit('vine_nav_travel', *AREAS['travel'], threshold=.82)
        if (point and 1580 <= point[0] <= 1650 and 973 <= point[1] <= 1003
                and (frame[962:1018, 1520:1710, :3].min(axis=2) > 177).sum() >= 300):
            return 'travel', point
        return None
    if challenge:
        # 玩家模块独立复核按钮，导航层不启动挑战。
        if not hud and hit('vine_challenge', 1535, 871, 1810, 1012, threshold=.84):
            # 角色、进度、亮按钮由 Player 复核。这里不派发输入。
            return 'ready', None
        return None
    if not hud:
        return None

    key = hit('vine_nav_key', 911, 527, 989, 604, threshold=.80)
    prompt = hit('vine_nav_prompt', 992, 521, 1186, 611, threshold=.79)
    if prompt and not key:
        # 亮背景会透过键帽外沿。只在提示左侧同一行比对 F 内部，还要读对全名。
        features = getattr(getattr(task, 'executor', None), 'feature_set', None)
        feature = getattr(features, 'feature_dict', {}).get('sp_auto_vine_nav_key')
        x, y = prompt
        area = x-158, y-18, x-112, y+18
        if (feature is not None and key_inside(frame, feature.mat, area, slice(5, 31), slice(7, 31))
                and activity_marker.prompt_words(frame, task, (x-130, y), 200) == ('红藤秘弈',)):
            return 'interact', 'f'
        return None
    if key:
        x, y = key
        if prompt and (abs(y-prompt[1]) > 5 or not 122 <= prompt[0]-x <= 143):
            return None
        # 近处牌图可能已经出屏。只读 F 右边同一行，读到别的名字就停。
        words = activity_marker.prompt_words(frame, task, key, 200)
        if words == ('红藤秘弈',) or (words == () and prompt and _marker(hit)):
            return 'interact', 'f'
        return None

    # 发出 F 后 navigate 只接受 ready，不再按招牌高度猜测是否已交互。
    found = activity_marker.signs(frame, task, 'vine_nav_mid_cards', (787, 0, 1050, 488), .75)
    if found:
        point = activity_marker.named_icon(frame, task, found, 53, '红藤秘弈')
        if point and 843 <= point[0] <= 990:
            return 'approach', 'w'
        return None
    # 最靠近牌桌的那套图只用来核对提示。
    if _marker(hit) in ('cards', 'mid_cards', 'close_cards'):
        return 'approach', 'w'
    return None
