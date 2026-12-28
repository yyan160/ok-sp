"""简中 PC 咖啡工坊地图与到店导航。仅返回当前画面的动作，交互由原 Player 接管。"""

from src.daily_flow.key_vision import key_inside
from src.daily_flow.modules import activity_marker

NEEDS = tuple('coffee_nav_' + key for key in (
    'map', 'location', 'pin', 'travel', 'cup', 'counter', 'cup_near', 'counter_near',
))
AREAS = {'travel': (1370, 930, 1850, 1050)}
# 基准画面中正对柜台时杯子的横坐标范围。
CENTER = (807, 855)
# 以下为 AI 默认值，实际步长与镜头偏移待维护者实机补测：宽范围找柜台的区域（以正前方为中心左右各约 400 像素）、
# 横移后至少靠近的像素数、连续无进展次数、纠偏总次数与总秒数。
WIDE = (431, 0, 1231, 488)
STALL_PX, STALL_CAP, ALIGN_CAP, ALIGN_SECONDS = 6, 2, 6, 30
# 静止画面中同一柜台的识别抖动（像素）：连续两帧在此范围内且方向相同即视为稳定。AI 默认值。
STEADY_PX = 4
KEY_BOX, HINT_BOX = (903, 529, 982, 600), (986, 526, 1170, 602)


def enter_prompt(frame, task, hit):
    """柜台前的「F 咖啡工坊」，返回 F 键的位置。导航停步和进店按 F 共用，免得一边认得、一边认不得。

    整块模板带着透出来的背景，字的大小和笔画也随窗口变：4K、2K 有 0.91～0.95，真实的 720p 窗口只有 0.86。
    F 键不到 0.90 时再比键帽内部。读到别的名字时，即使整块提示匹配也不进店。"""
    key = hit('coffee_enter_key', *KEY_BOX, threshold=.90)
    if not key:
        features = getattr(getattr(task, 'executor', None), 'feature_set', None)
        feature = getattr(features, 'feature_dict', {}).get('sp_auto_coffee_enter_key')
        if feature is not None and key_inside(frame, feature.mat, KEY_BOX, slice(4, 30), slice(8, 34)):
            key = hit('coffee_enter_key', *KEY_BOX, threshold=.78)
    if not key:
        return None
    x, y = key
    hint = hit('coffee_enter_hint', *HINT_BOX, threshold=.90)
    if hint and (abs(y-hint[1]) > 5 or not 128 <= hint[0]-x <= 141):
        return None
    words = activity_marker.prompt_words(frame, task, key, 175)
    if words == ('咖啡工坊',) or (words == () and hint):
        return key
    return None


def step(frame, task, hit):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None

    title = hit('coffee_nav_map', 1314, 10, 1625, 106)
    pin = hit('coffee_nav_pin', 43, 213, 264, 305)
    from src.daily_flow.modules.pc_ui import activity_hud
    hud = activity_hud(frame, task, hit, .84)
    if title or pin or not hud:
        # 720p 左右两处店名可能同时没过线。先确认亮着的快速移动按钮，再补读缺的字。
        from src.daily_flow.ocr import PLACE_LINE, region_is
        if hud or (frame[962:1018, 1520:1710, :3].min(axis=2) > 177).sum() < 300:
            return None
        travel = hit('coffee_nav_travel', *AREAS['travel'])
        if (travel and (title or region_is(frame, task, (1415, 35, 1565, 88), '咖啡工坊'))
                and (pin or region_is(frame, task, (112, 250, 250, 292), '咖啡工坊'))
                and (hit('coffee_nav_location', 1341, 106, 1630, 160)
                     or region_is(frame, task, PLACE_LINE, '爵区莫戈街临河区'))):
            return 'travel', travel
        return None

    if (hit('coffee_enter_key', *KEY_BOX, threshold=.78)
            or hit('coffee_enter_hint', *HINT_BOX, threshold=.85)):
        # 提示出现即停止移动。实际按 F 仍由 Player 连续两帧复核，导航层不按键。
        return ('ready', None) if enter_prompt(frame, task, hit) else None

    found = activity_marker.signs(frame, task, 'coffee_nav_cup', WIDE, .85)
    if found:
        cup = activity_marker.named_icon(frame, task, found, 58, '咖啡工坊')
        if not cup:
            return None
        x = cup[0]
    else:
        x = _counter_x(hit)
        if x is None:
            return None
    if CENTER[0] <= x <= CENTER[1]:
        return 'approach', 'w'
    # 柜台在正前方左侧时向左横移，右侧时向右横移，画面中的柜台随之移回正前方。
    return 'align', ('a' if x < CENTER[0] else 'd', x)


def _counter_x(hit):
    # 角色和镜头高度会让整块标记上下移动，店名跟随杯子找。远近两套标记都在同一宽范围里找，
    # 先核对全部可见候选，再决定前进或纠偏：只有一个可靠柜台时才移动。
    reliable, loose = [], []
    for suffix in ('', '_near'):
        cup = hit('coffee_nav_cup'+suffix, *WIDE, threshold=.85)
        if cup:
            (reliable if _counter(hit, suffix, cup) else loose).append(cup[0])
    # 另一套模板指向别处（无论店名是否对得上）都视为第二个目标，停止。
    # 同列但店名对不上的杯子是同一柜台换了比例，沿用原来的容忍。
    if not reliable or any(abs(x-reliable[0]) > 8 for x in reliable+loose):
        return None
    return reliable[0]


def _counter(hit, suffix, cup):
    x, y = cup
    text = hit('coffee_nav_counter'+suffix, x-58, y+30, x+58, y+92, threshold=.82)
    return bool(text and abs(x-text[0]) <= 8 and 53 <= text[1]-y <= 69)


def steady(previous, current):
    """纠偏时连续两帧是否指向同一柜台：方向相同、横坐标相差不超过 STEADY_PX。其余情况仍要求完全一致。"""
    if current == previous:
        return True
    if not (previous and current and previous[0] == current[0] == 'align'):
        return False
    (side0, x0), (side1, x1) = previous[1], current[1]
    return side0 == side1 and abs(x0-x1) <= STEADY_PX


def offset(x):
    """杯子横坐标距正前方范围的像素数；左负右正，范围内为 0。"""
    return x-CENTER[0] if x < CENTER[0] else x-CENTER[1] if x > CENTER[1] else 0


class Aligner:
    """记录咖啡柜台的横向纠偏。每次横移后，用下一次稳定的新画面核对效果。

    跨到另一侧、偏差增大或连续无进展即停止，不来回横移；次数和总耗时都有上限。"""

    def __init__(self):
        self.pending = None
        self.count = self.stalls = 0
        self.began = None

    def check(self, key, target, now):
        if self.pending and key in ('align', 'approach'):
            side, before = self.pending
            self.pending = None
            if key == 'approach':
                self.stalls = 0
            else:
                was, now_off = abs(offset(before)), abs(offset(target[1]))
                if target[0] != side:
                    return f'纠偏后咖啡柜台越过正前方（{before}→{target[1]}），已停止以免来回横移'
                if now_off > was+STALL_PX:
                    return f'纠偏后咖啡柜台偏差增大（{before}→{target[1]}），已停止'
                self.stalls = self.stalls+1 if was-now_off < STALL_PX else 0
                if self.stalls >= STALL_CAP:
                    return f'纠偏连续 {self.stalls} 次无进展（{before}→{target[1]}），已停止'
        if key == 'align':
            if self.count >= ALIGN_CAP:
                return f'咖啡柜台纠偏已达 {ALIGN_CAP} 次，仍未对正，已停止'
            if self.began is not None and now-self.began >= ALIGN_SECONDS:
                return f'咖啡柜台纠偏超过 {ALIGN_SECONDS} 秒，仍未对正，已停止'
        return None

    def moved(self, target, now):
        self.pending = target
        self.count += 1
        if self.began is None:
            self.began = now
