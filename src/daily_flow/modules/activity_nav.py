"""从大世界、主菜单或活动现场开始。每次只接受当前帧确认的下一步。"""
from collections.abc import Mapping
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.reconnect import monotonic, recoveries

from src.daily_flow.activity_catalog import ACTIVITIES
from src.daily_flow.modules.pc_ui import HOME, MENU, activity_hud


class _Routes(Mapping):
    """保留 ROUTES[mode] 及回放工具的映射接口，取值时才加载对应的导航。"""

    def __getitem__(self, mode):
        return ACTIVITIES[mode].load_navigation()

    def __iter__(self):
        return iter(ACTIVITIES)

    def __len__(self):
        return len(ACTIVITIES)


ROUTES = _Routes()
# 菜单中间的骑术标签仍用于核对相邻列。它没有导航、点击图案或领奖入口。
_LABEL_BOXES = {mode: activity.card for mode, activity in ACTIVITIES.items()}
_LABEL_BOXES['riding'] = (380, 723, 598, 850)
CARDS = dict(sorted(_LABEL_BOXES.items(), key=lambda item: item[1][0]))
CARD_ART = {mode: activity.art for mode, activity in ACTIVITIES.items()}
AREAS = {'city': (370, 544, 534, 646), 'hub': (850, 324, 1066, 491)}
LABELS = {'menu': '打开主菜单', 'city': '城中动向', 'hub': '万能事务',
          **{mode: activity.label for mode, activity in ACTIVITIES.items()},
          'travel': '快速移动', 'approach': '靠近活动',
          'align': '对正咖啡柜台', 'interact': '进入红藤秘弈'}


def observe(mode, frame, task, hit, local_only=False):
    # F 交互/近距离标志优先。传送后再看到大世界时，绝不重开菜单。
    local = ROUTES[mode].step(frame, task, hit)
    if local or local_only:
        return local
    if activity_hud(frame, task, hit, .80) or hit('menu_anchor', 250, 255, 475, 355, .80):
        page = task.main_page(frame)
        if page == HOME:
            return 'menu', 'esc'
        if page == MENU:
            city = hit('activity_city', *AREAS['city'], .80)
            if city:
                return 'city', city
        return None
    hub = hit('activity_hub', *AREAS['hub'], .75) or hit('activity_hover', *AREAS['hub'], .78)
    if hub and hit('activity_income', 425, 491, 617, 687, .83) and hit(
            'activity_insights', 1256, 491, 1510, 687, .83):
        return 'hub', hub
    label = hit('activity_'+mode, *CARDS[mode], threshold=.72)
    if not label or not any(hit('activity_'+name, *box, threshold=.72) for name, box in CARDS.items() if name != mode):
        return None
    art = hit('activity_'+mode+'_art', *CARD_ART[mode], threshold=.85)
    if not art or abs(art[0]-label[0]) > 38 or not 215 <= label[1]-art[1] <= 280:
        return None
    # 点击后图案先变暗，标签和归一化匹配分数仍可能很高。
    x, y = art
    if (frame[y-75:y+75, x-75:x+75, :3].min(axis=2) > 126).sum() >= 500:
        return mode, art
    return None


def navigate(mode, first, task, native, journal, guard, read_frame, matcher):
    if not first or first[0] == 'ready':
        return
    activity = ACTIVITIES[mode]
    route = ROUTES[mode]
    if first[0] in ('menu', 'city', 'hub', mode):
        needed = (*route.NEEDS, 'activity_'+mode, 'activity_'+mode+'_art',
                  'activity_hub', 'activity_city', 'hud_h', *activity.extra_templates)
        if not all(task.executor.feature_set.feature_exists('sp_auto_'+k) for k in needed):
            return '活动导航模板不完整，请从活动现场启动'
    # 支持从链路中途接手。第一次操作之后不能跳过必要的页面确认。
    following = {'menu': ('city',), 'city': ('hub',), 'hub': (mode,),
                 mode: ('travel',), 'travel': ('approach', 'interact', 'ready'),
                 'approach': ('approach', 'interact', 'ready'), 'interact': ('ready',)}
    align = None
    if activity.align:
        # 咖啡工坊落地后可能未正对柜台：先按同一柜台的位置横移纠偏，对正后再前进。
        following.update(travel=following['travel']+('align',),
                         approach=following['approach']+('align',),
                         align=('align', 'approach', 'ready'))
        align = route.Aligner()
    last, previous, moved = None, first, 0
    loader = Loading(task, monotonic)
    start = monotonic()
    while True:
        # 入场动画还未结束时标签和图案也可能命中。先等动画，再用新帧复核。
        if previous and previous[0] == mode:
            task.sleep(.70)
            guard()
        elif loader.since is None:
            task.sleep(.07)
        before = recoveries()
        frame = read_frame()
        if before != recoveries():
            previous = None
        if loader.wait(loading_percent(frame, task)):
            previous = None
            continue
        current = observe(mode, frame, task, matcher(frame),
                          local_only=last in (mode, 'travel', 'approach', 'align', 'interact'))
        if loader.now()-start >= (35 if last == 'travel' else 14):
            name = LABELS[last] if last else '活动入口'
            return f'{name}后未确认下一步，已停止导航'
        if not current or (last and current[0] not in following[last]):
            previous = None
            continue
        key, target = current
        if key == 'ready':
            return
        # 动画时位置可能微移。只在连续两帧一致后派发一次，移动每段都需新证据。
        # 咖啡纠偏容许同一柜台 1–几像素的识别抖动；判断进展用最新一帧的位置。
        if not (current == previous or align and route.steady(previous, current)):
            previous = current
            continue
        problem = align and align.check(key, target, monotonic())
        if problem:
            return problem
        journal.assert_clear()
        guard()
        if key == 'menu' and target == 'esc':
            native.send_reward_esc(guard)
        elif key == 'approach' and target == 'w':
            if moved >= activity.forward_limit:
                return '未找到活动交互提示，已停止前进'
            native.activity_keys(('w',), .12, lambda: guard(holding=True))
            moved += 1
        elif key == 'align' and align and target[0] in ('a', 'd'):
            # 驱动只接受 0.12 秒单键 A/D。
            native.activity_keys((target[0],), .12, lambda: guard(holding=True))
            align.moved(target, monotonic())
        elif key == 'interact' and target == 'f':
            native.activity_keys(('f',), .06, lambda: guard(holding=True))
        else:
            l, t, r, b = {**AREAS, mode: CARD_ART[mode], **route.AREAS}[key]
            if not (l <= target[0] < r and t <= target[1] < b):
                return '活动导航按钮位置异常'
            native.click_client('activity_'+key, target, guard)
        if last != key:
            task.info_set('活动导航', LABELS[key])
        last, previous, start = key, None, monotonic()
        loader.reset()
