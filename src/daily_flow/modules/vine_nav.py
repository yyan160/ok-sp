"""红藤秘弈 · 临河区。仅返回当前帧有据可查的导航目标。"""

NEEDS = tuple('vine_nav_' + key for key in (
    'map', 'location', 'pin', 'travel', 'cards', 'title', 'bridge', 'mid_cards',
    'mid', 'close', 'close_cards', 'near_cards', 'near', 'key', 'prompt',
))
AREAS = {'travel': (1420, 936, 1818, 1031)}


def _marker(hit):
    # 同一块牌桌标志从远到近会放大。只接受位于正前方的牌形图案和下方同名文字。
    for icon, names in (('cards', ('title', 'bridge')), ('mid_cards', ('bridge', 'mid', 'close')),
                        ('close_cards', ('close',)), ('near_cards', ('close', 'near'))):
        top = hit('vine_nav_'+icon, 787, 80, 1050, 300, threshold=.75)
        if not top or not 843 <= top[0] <= 990:
            continue
        for name in names:
            text = hit('vine_nav_'+name, 746, 143, 1080, 352, threshold=.76)
            if text and abs(top[0]-text[0]) <= 10 and 42 <= text[1]-top[1] <= 70:
                return text
    return None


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

    marker = _marker(hit)
    if not marker:
        return None
    key = hit('vine_nav_key', 911, 527, 989, 604, threshold=.80)
    prompt = hit('vine_nav_prompt', 992, 521, 1186, 611, threshold=.79)
    if key or prompt:
        # 半透明提示出现即停步，在卡片图标、文字和 F 同时稳定时才交给执行层。
        if (key and prompt and abs(key[1]-prompt[1]) <= 5 and 122 <= prompt[0]-key[0] <= 143
                and (frame[544:587, 1012:1147, :3].min(axis=2) > 175).sum() >= 200):
            return 'interact', 'f'
        return None
    # 触发 F 后提示先消失，头顶标志会保留一段时间，不能继续向前。
    if marker[1] >= 202:
        return 'approach', 'w'
    return None
