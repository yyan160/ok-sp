"""咖啡工坊日常营业，国服 PC 1920×1080。只返回当前帧建议，不直接发键或领奖。"""
import cv2
import numpy as np
from time import monotonic

from src.daily_flow.modules.coffee_business import LAST, STAGES, levels
from src.daily_flow.modules.coffee_nav import enter_prompt
from src.daily_flow.modules.coffee_reward import COSTS, error_dialog, price, result_view
from src.daily_flow.modules.coffee_order import (
    BEANS as _BEANS, CUPS as _CUPS, BASE_ADDINS as _BASE_ADDINS, NAMES as _NAMES, SYRUPS as _SYRUPS, recover_addin,
)
from src.daily_flow.ocr import read_region_words, region_is

_EXTRAS = (*_BASE_ADDINS, *_SYRUPS)
# 配料面板第一排是按钮布局，不表示只能选一个。冰块可与牛奶同时出现。
_LIQUIDS = ('milk', 'water')
_MARKS = {'fruit': (0, 0), 'wine': (1, 0), 'wood': (2, 0),
          'small': (0, 1), 'medium': (1, 1), 'large': (2, 1),
          'milk': (0, 0), 'water': (2, 0), 'vanilla': (0, 1),
          'nut': (1, 1), 'sugar': (2, 1), 'cream': (0, 2), 'ice': None}
_PAGES = ('beans', 'cups', 'extras', 'syrup', 'next', 'heat', 'powder', 'foam',
          'daily', 'active', 'stage', 'start', 'complete', 'stars', 'paid', 'skip', 'again', 'exit', 'claim')
_ENTRY = ('daily_tab', 'peak_tab', 'peak_title', 'enter_hint', 'enter_key')
_LOADING = 30, 918, 190, 966   # 载入画面左下角的标题


def templates(*, required_only=False):
    keys = (*_MARKS, *_PAGES) if required_only else (*_MARKS, *_PAGES, *_ENTRY)
    return ['sp_auto_coffee_' + key for key in keys]


def _stage(frame, task):
    if not callable(getattr(task, 'ocr', None)):
        return None
    names = read_region_words(frame, task, 526, 192, 1100, 286)
    stages = [STAGES.index(name) for name in names if name in STAGES]
    return stages[0] if len(stages) == 1 else None


def _daily_tab_text(frame, task):
    return (callable(getattr(task, 'ocr', None))
            and read_region_words(frame, task, 64, 90, 296, 156) == ('日常营业',))


def _list_title(frame, find, task):
    # 720p 窗口里每个字都落在整像素上，和整块识别图错开约一个像素，只有 0.87。有营业标签亮着时，直接读出「咖啡工坊」也算。
    lit = max(frame[101:142, 113:234, :3].mean(), frame[105:138, 368:468, :3].mean()) > 165
    return find('daily', 41, 24, 284, 102) or (
        lit and callable(getattr(task, 'ocr', None))
        and read_region_words(frame, task, 104, 40, 214, 90) == ('咖啡工坊',))


def _business(frame, find, task, *, expected=None):
    # 两个营业页共享标题和底部操作区。峰值营业只允许切到日常页。
    lit = frame[101:142, 113:234, :3].mean() > 165
    # 4K、2K 缩小后笔画比识别图细，整块差一点不到 0.90。白底标签上完整读出「日常营业」同样算选中。
    daily = lit and (find('active', 64, 74, 296, 169) or _daily_tab_text(frame, task))
    peak = find('peak_tab', 311, 79, 518, 164, .87)
    theory = find('stage', 526, 192, 841, 314)
    peak_title = find('peak_title', 1232, 185, 1532, 305)
    if daily and not (peak or peak_title):
        current = LAST if theory else _stage(frame, task)
        if expected is not None and current != expected:
            # 下一关只能是列表中确实亮起、名称相符的紧邻关卡。
            listing = levels(frame, require_selected=False)
            y = round(248 + expected*106.67)
            if (listing and expected < len(listing[0])
                    and read_region_words(frame, task, 73, y-42, 365, y+9) == (STAGES[expected],)):
                return {'page': 'select', 'click': (230, y), 'label': '选择' + STAGES[expected]}
            return {'page': 'transition', 'why': f'列表里「{STAGES[expected]}」没有亮起或没认出来'}
        start = find('start', 1523, 881, 1810, 980, .85)
        words = '开始制作' if start else _button(frame, task)    # 鼠标停在按钮上时整块会变样，字照样读得出
        if (current is not None and words == '开始制作'
                and (frame[912:952, 1613:1725, :3].min(axis=2) > 175).sum() >= 125):
            return {'page': 'list', 'click': start or (1667, 932), 'label': STAGES[current] + ' · 开始制作',
                    'level': current}
        return {'page': 'unknown', 'why': _why_not(current, words)}
    if peak and peak_title and not (daily or theory) and expected is None:
        # 720p 窗口里变暗的「日常营业」整块只有 0.88，字照样读得出；点标签正中。
        tab = find('daily_tab', 95, 84, 274, 159) or _daily_tab_text(frame, task) and (178, 123)
        if (tab and frame[105:138, 368:468, :3].mean() > 165
                and frame[101:142, 113:234, :3].mean() < 70):
            return {'page': 'stage', 'click': tab, 'label': '切换至日常营业'}
    return {'page': 'unknown'}


def _button(frame, task):
    return callable(getattr(task, 'ocr', None)) and ''.join(read_region_words(frame, task, 1560, 900, 1780, 964))


def _why_not(current, words):
    """营业列表开着却开不了局，给玩家看的原因。没解锁的关，按钮上写的不是「开始制作」。"""
    if current is None:
        return '没认出选中的是哪一关'
    return f'「{STAGES[current]}」开始不了，' + (
        '「开始制作」没有亮' if words == '开始制作' else
        f'按钮上写着「{words[:20]}」' if words else '没看到「开始制作」')


def campaign_enabled(task):
    config = getattr(task, 'config', {})
    return (config.get('通关后进入下一关') is True and not config.get('领取次数', 0)
            and config.get('当前关为末关') is not True)


def _skip_result(frame, task, find):
    # 三按钮版紧框避开按钮右端菱形装饰(x≈764)，防止悬停高亮后被 OCR 误读成杂字；
    # 两按钮版紧框覆盖左键「退出」文字，绝不触及中间「重新挑战」或右侧「领取奖励」。
    if not callable(getattr(task, 'ocr', None)):
        return None
    skip = find('skip', 520, 945, 752, 1040, .85)
    if skip:
        words = read_region_words(frame, task, 490, 956, 745, 1022)
        if words == ('跳过并退出',):
            return skip
        return None
    exit_pt = find('exit', 616, 945, 795, 1040, .85)
    if exit_pt:
        words = (read_region_words(frame, task, 610, 956, 795, 1022)
                 or read_region_words(frame, task, 490, 956, 795, 1022))
        if words == ('退出',):
            return exit_pt
    return first_skip(frame, task, find)


def first_skip(frame, task, find):
    """还有首通奖励没拿的关：左边是正中的「跳过」，右边是「领取奖励」，没有「重新挑战」。返回「跳过」的位置。"""
    claim = find('claim', 1110, 945, 1310, 1040, .84)
    if claim and 1180 <= claim[0] <= 1240 and read_region_words(frame, task, 560, 956, 820, 1022) == ('跳过',):
        return 705, 989


def first_gift(frame, task, find):
    """点过「跳过」之后的首通奖励页。标题外，左边「退出」、右边「重新挑战」都要认出来，才返回「退出」的位置。"""
    leave = find('exit', 616, 945, 795, 1040, .85)
    if (leave and find('again', 1110, 946, 1310, 1039, .84) and callable(getattr(task, 'ocr', None))
            and read_region_words(frame, task, 610, 956, 795, 1022) == ('退出',)
            and read_region_words(frame, task, 1130, 956, 1296, 1022) == ('重新挑战',)):
        return leave


def _order(frame, find, *, features=None, report=None):
    # 在首行整条搜索各图标。杯型、配料和雪顶都可以省略；
    # 图标位置只用于排除重叠和检查漏认，不决定它是什么。
    groups = (_BEANS, _CUPS, _LIQUIDS, ('ice',), _SYRUPS, ('cream',))
    items, positions = [], []
    for group in groups:
        found = []
        for key in group:
            threshold = .92 if key in ('milk', 'ice') else .95 if key in _EXTRAS else .85
            point = find(key, 155, 208, 553, 340, threshold)
            if point:
                found.append((key, point[0]))
        if len(found) > 1 or (group is _BEANS and not found):
            if report:
                report('同类图标冲突：' + '、'.join(_NAMES[k] for k, _ in found) if found else '未匹配咖啡豆')
            return None
        if found:
            key, x = found[0]
            if any(abs(x - used) < 46 for used in positions):
                if report:
                    report('两种图标认在同一格')
                return None
            items.append(key)
            positions.append(x)
    # 对未被任何匹配解释的图标区做空白检查。未知配料不能当成没选配料。
    # 热水和糖浆在 1080p、720p 窗口里都到不了上面的门槛，同一杯两样都要时也得逐格复核。
    notes = []
    for x in (204, 304, 404, 504):
        if any(abs(at - x) <= 39 for at in positions) or frame[244:306, x-31:x+31, :3].std() <= 15:
            continue
        if x == 204 or any(abs(at - x) < 46 for at in positions):
            key, detail = None, '图标没有落在格子正中'
        else:
            key, detail = recover_addin(frame, features, x)
        if key == 'water':
            # 热水与牛奶同组。补认时保持与常规识别相同的顺序。
            if any(k in _LIQUIDS for k in items) or any(
                    (at < x) != (k in _BEANS or k in _CUPS) for k, at in zip(items, positions)):
                key, detail = None, '热水与已有配料或订单顺序冲突'
        elif key and any(k in (*_SYRUPS, '?') for k in items):
            key, detail = None, detail + '，但这一杯已有别的糖浆'
        notes.append(f"第{(x-204)//100+1}格 · {detail}" + (f" · {_NAMES[key]}" if key in _EXTRAS else ""))
        if key is None:
            if report:
                report(notes[-1])
            return None
        # 与常规匹配返回相同顺序，避免点击前复核因识别路径切换而中止。
        following = ('ice', *_SYRUPS, 'cream') if key == 'water' else ('cream',)
        i = next((i for i, k in enumerate(items) if k in following), len(items))
        items.insert(i, key)
        positions.insert(i, x)
    if notes and report:
        report('；'.join(notes))
    return tuple(items)


def _selections(frame, slots):
    selected = set()
    for c, r in slots:
        x, y = 1549+145*c, 225+226*r
        # 圆形选中环、方形勾选框都比空白框亮，动画中间态不操作。
        # 金色反光一明一暗，蓝色分量常掉到 142 以下；绿色分量选中时一直有 350 点以上，没选中不到 60 点。
        count = (frame[y-14:y+14, x-14:x+14, 1] > 142).sum()
        if count >= 205:
            selected.add((c, r))
        elif count > 50:
            return None
    return selected


def _foam_offset(frame):
    # 金色目标带纵向位置随订单变化。箭头尖端靠近目标时会发光，用左侧菱形定位。
    rail = frame[280:792, 1282:1292, :3]
    band = cv2.inRange(rail, (74, 111, 136), (187, 232, 255))
    rows = np.flatnonzero((band > 0).sum(axis=1) >= 6)
    if len(rows) < 87 or not 98 <= rows[-1]-rows[0] <= 110:
        return None
    center = (rows[0]+rows[-1])//2 + 280
    arrow = cv2.inRange(frame[271:804, 1220:1250, :3], (129, 216, 241), (226, 255, 255))
    width = (arrow > 0).sum(axis=1)
    scores = width[15:-15] - .5*(width[:-30]+width[30:])
    if scores.max() < 16:
        return None
    return int(scores.argmax()+286-center)


def _heat_target(frame, label_y):
    # 空槽的灰色准线与“精确火候”同高。只在观察到的布粉控件内定位。
    if not 400 <= label_y <= 495:
        return None
    center = int(label_y)
    rows = frame[center-12:center+13, 1269:1286, :3].mean(axis=(1, 2))
    best = int(rows.argmax())
    if not 100 < rows[best] < 180 or (rows > 100).sum() > 5:
        return None
    return center-12+best


def _heat_top(strip):
    # 1920×1080 客户区的火候条，y=320..789。
    rows = strip.mean(axis=1)
    if rows[:25].mean() > 55:
        return None
    filled = (rows[:, 2] > 155) & (rows[:, 1] > 125) & (rows[:, 0] > 60)
    indices = np.flatnonzero(filled)
    if len(indices) < 5:
        return 790 if (rows[:, 2] < 70).mean() > .94 else None
    if indices[-1] < len(rows)-10 or int(indices[-1]-indices[0]+1) > len(indices)+8:
        return None
    return int(indices[0])+320


def heat_release(frame, target_y=449):
    """按住期间每个新帧调用。True 松开，False 继续，None 无可靠读数，外层须设硬超时。"""
    if frame is None or frame.shape[:2] != (1080, 1920) or not target_y or not 400 <= target_y <= 495:
        return None
    top = _heat_top(frame[320:790, 1269:1286, :3])
    if top == 790 and _heat_target(frame, target_y) is None:
        return None
    # 30 fps 样本中每帧约上升 12 px，预留一帧给截图和松键。
    return None if top is None else top <= target_y+14


class Player:
    def __init__(self):
        self.heated = False
        self.foam_armed = True
        self.order = None
        self.order_until = 0.
        self.order_note = ''
        self.unread = None      # 订单认不出来：从什么时候起，说过没有
        self.machine = None
        self.entered = False
        self.level = self.opening = None    # 点过「开始制作」的关；还没见到制作画面时，最近看到列表或载入画面的时刻
        self.blocked = None, 0.
        self.campaign_level = self.next_level = None
        self.campaign_played = self.campaign_won = self.next_was_locked = False
        self.or_next = False    # 只知道是同价的两关之一：campaign_level 或它的后一关

    def resume_after_pause(self, seconds):
        if self.order:
            self.order_until += seconds
        if self.opening is not None:
            self.opening += seconds
        if self.unread:
            self.unread = self.unread[0] + seconds, self.unread[1]
        why, since = self.blocked
        self.blocked = why, since + seconds

    def after_click(self, state, task):
        if state['page'] == 'list' and 'level' in state:
            level = self.level = state['level']
            self.opening = monotonic()
            if self.next_level is not None or (level < LAST and campaign_enabled(task)):
                self.campaign_level, self.next_level, self.or_next = level, None, False
                self.campaign_played = False
                self.next_was_locked = state.get('next_locked', False)
        elif state['page'] == 'campaign_exit':
            self.next_level = self.campaign_level + 1
            self.campaign_played = False
            self.campaign_won = state['won']

    def _tell(self, task, key, detail):
        if detail != self.order_note and callable(getattr(task, 'info_set', None)):
            task.info_set(key, detail)
        self.order_note = detail

    def _wait_or_stop(self, state, seconds):
        """刚翻页时说不清是正常的；同一个原因一直不变就停下，告诉玩家是哪一关、为什么。"""
        why, now = state.get('why'), monotonic()
        if why != self.blocked[0]:
            self.blocked = why, now
        if why and now - self.blocked[1] >= seconds:
            return {'page': 'stuck', 'label': why + '，已停止'}
        return state

    def _unread(self, task, why):
        """两位客人之间空着不到 3.5 秒。再久就是真的认不出，当场说出哪一格、像什么，不等停下时才说。"""
        name = f'「{STAGES[self.level]}」的' if self.level is not None else ''
        text, now = f'{name}订单没认全：{why}', monotonic()
        since, told = self.was_unread or (now, False)
        if now - since > 4 and not told:
            self._tell(task, '咖啡订单', text)
            told = True
        self.unread = since, told
        return {'page': 'unknown', 'unread': text}

    def step(self, frame, task, hit):
        previous_machine, self.machine = self.machine, None
        self.was_unread, self.unread = self.unread, None
        if frame is None or frame.shape[:2] != (1080, 1920):
            return {'page': 'unknown'}

        def find(key, x, y, r, b, threshold=.90):
            return hit('coffee_'+key, x, y, r, b, threshold=threshold)

        if error_dialog(frame):
            return {'page': 'unknown'}

        if self.campaign_level is not None and not campaign_enabled(task):
            return {'page': 'stuck', 'label': '已关闭下一关或调整领奖设置，停止自动连关'}
        if find('complete', 839, 151, 1080, 244):
            self.order = None
            if self.campaign_level is None and self.campaign_played and campaign_enabled(task):
                # 从制作中接手的：画面上没有关名，按价格认。4、6、15 点各有两关，20 点是末关。
                cost = price(frame, task, hit)
                if cost:
                    self.campaign_level, self.or_next = 2*COSTS.index(cost), cost != COSTS[-1]
                else:
                    state = self._wait_or_stop({'page': 'transition', 'why': '没读清结算页的价格'}, 8)
                    if state['page'] == 'transition':
                        return state
            if self.campaign_level is not None:
                if self.next_level is not None:
                    # 点过一次了：有首通奖励时会再出一页，要点「退出」。旧结算可能还在，不重发。
                    leave = first_gift(frame, task, find)
                    return ({'page': 'campaign_exit', 'click': leave, 'label': '看过首通奖励，返回列表',
                             'won': self.campaign_won} if leave else {'page': 'transition'})
                if not self.campaign_played:
                    return {'page': 'transition'}
                won = bool(find('stars', 960, 216, 1138, 300, .83))
                if self.campaign_level == LAST:
                    result = result_view(frame, task, hit)
                    if result or _skip_result(frame, task, find):
                        status = '已到末关「理论与实践」结算，未领奖'
                        if not won:
                            status += '，成绩未确认'
                        return {'page': 'stuck', 'label': status}
                elif won or self.next_was_locked:
                    skip = _skip_result(frame, task, find)
                    if skip:
                        return {'page': 'campaign_exit', 'click': skip, 'label': '不领奖并返回列表', 'won': won}
                else:
                    return {'page': 'stuck', 'label': '未确认本关通关，不自动进入下一关'}
                return {'page': 'transition'}
            return result_view(frame, task, hit) or (
                {'page': 'result', 'won': True} if first_gift(frame, task, find) else {'page': 'transition'})

        if _list_title(frame, find, task):
            self.entered = True
            self.order = None
            opened = self.campaign_level is not None and self.next_level is None
            if opened and self.campaign_played:
                return {'page': 'transition'}
            if self.campaign_level is not None and not opened and not self.campaign_won:
                listing = levels(frame, require_selected=False)
                if not (listing and self.next_level < len(listing[0])
                        and listing[0][self.campaign_level] > 0):
                    # 等待此前未解锁的紧邻关真正解锁
                    return self._wait_or_stop({
                        'page': 'transition', 'why': f'「{STAGES[self.campaign_level]}」没有通关，下一关还没解锁'}, 8)
            ahead = self.next_level
            if ahead is not None and self.or_next:
                # 列表打开时选中的是最后一个解锁的关，不是刚打完的。后一关已经有星，就从它后面接着打。
                listing = levels(frame, require_selected=False)
                ahead += bool(listing and len(listing[0]) > ahead and listing[0][ahead])
            action = _business(frame, find, task, expected=ahead)
            level = action.get('level')
            if opened and level != self.campaign_level:
                return {'page': 'transition'}  # 开局已派发，等制作画面。同一个按钮还亮着就交给执行层补点
            if self.opening is not None:
                self.opening = monotonic()
            if level is not None and level < LAST and campaign_enabled(task):
                listing = levels(frame, require_selected=False)
                action['next_locked'] = bool(listing and len(listing[0]) == level+1)
            return self._wait_or_stop(action, 5 if self.next_level is None else 8)

        beans = find('beans', 1426, 135, 1613, 200, .86)
        extras = find('extras', 1426, 135, 1613, 200, .86)
        if beans or extras:
            self.entered, self.opening = True, None
            self.campaign_played |= self.next_level is None
            if (beans and extras) or not find('cups' if beans else 'syrup', 1427, 355, 1544, 423, .86):
                return {'page': 'transition'}
            # 切页时已选标志会先消失，等卡片的白色底栏恢复，防止把动画当作未选。
            if frame[337:352, 1446:1471, :3].mean() < 182:
                return {'page': 'transition'}
            # 只缓存第一步已勾选完、可以按“下一步”的那杯，确保第二步不跟随队列上移。
            # 直接从配料页启动则每帧复读首单，由执行层以 cards 连续核对，不复用未确认配方。
            if beans:
                self.order = None
            if extras and self.order and monotonic() > self.order_until:
                return {'page': 'stuck', 'label': '当前订单已超时，停止配料'}

            def report(detail):
                self._tell(task, '咖啡订单复核', detail)

            features = getattr(getattr(task, 'executor', None), 'feature_set', None)
            order = self.order or _order(frame, find, features=features, report=report)
            # 确认是瓶子但口味待定时，仅允许选择明确的豆和杯，不缓存、不翻页。
            if not order or ('?' in order and (not beans or not any(k in _CUPS for k in order))):
                why = self.order_note
                if why == '未匹配咖啡豆' and frame[244:306, 173:235, :3].std() > 15:
                    why = '第1格 · ' + recover_addin(frame, features, 204)[1]
                return self._unread(task, why)
            self.heated = False
            self.foam_armed = True
            panel = 'beans' if beans else 'extras'
            wanted = tuple(key for key in order if (key in (*_BEANS, *_CUPS)) == bool(beans))
            slots = [(i, j) for j in (0, 1) for i in range(3)]
            if extras:
                slots.append((0, 2))
            targets = {key: _MARKS[key] for key in wanted}
            if 'ice' in targets:
                # 冰块是新增原料，只对配料面板上确实读到的「冰块」按钮派发。
                candidates = [c for c in range(3) if read_region_words(
                    frame, task, 1444 + 145*c, 329, 1564 + 145*c, 361) == ('冰块',)]
                if len(candidates) != 1:
                    report('未能唯一定位冰块按钮')
                    return self._unread(task, self.order_note)
                targets['ice'] = (candidates[0], 0)
            if len(set(targets.values())) != len(targets):
                report('不同配料匹配到同一按钮，等待复核')
                return self._unread(task, self.order_note)
            selected = _selections(frame, slots)
            if selected is None or selected - set(targets.values()):
                return self._unread(task, '勾选状态看不清' if selected is None else '选中的配料和订单对不上')
            for key in wanted:
                c, r = targets[key]
                if (c, r) not in selected:
                    return {'page': panel, 'click': (1506+145*c, 277+226*r), 'label': _NAMES[key],
                            'cards': order}
            if '?' in order:
                return self._unread(task, self.order_note)
            if (find('next', 1590, 953, 1742, 1023, .80) and
                    (frame[974:1003, 1644:1721, :3].min(axis=2) > 155).sum() >= 90):
                if beans:
                    self.order, self.order_until = order, monotonic()+10
                return {'page': panel, 'click': (1648, 989), 'label': '下一步', 'cards': order}
            return {'page': 'transition'}

        heat = find('heat', 1305, 396, 1464, 497, .85)
        if heat and find('powder', 1640, 800, 1810, 955, .81):
            self.order = self.opening = None
            self.campaign_played |= self.next_level is None
            # 刚出现的按钮是暗的。空槽、亮按钮和精确火候同时成立才允许单次按住。
            empty = (frame[516:777, 1271:1287, 2] < 70).mean() > .97
            bright = frame[899:909, 1661:1671, 1].mean() > 210
            if empty and bright and not self.heated:
                self.heated = True
                return {'page': 'brew', 'keys': ('space',), 'seconds': .95, 'label': '火候控制',
                        'target_y': _heat_target(frame, heat[1])}
            return {'page': 'brew'}

        if find('foam', 1640, 800, 1810, 955, .81):
            self.order = None
            offset = _foam_offset(frame)
            if offset is not None:
                if abs(offset) > 40:
                    self.foam_armed = True
                elif abs(offset) <= 21 and self.foam_armed:
                    self.foam_armed = False
                    return {'page': 'foam', 'keys': ('space',), 'seconds': .07, 'label': '牛奶打发'}
            return {'page': 'foam'}
        # 到店后仅响应同一行的 F 键与咖啡工坊图标、文字，不对其他交互提示按键。
        if not self.entered:
            self.machine = enter_prompt(frame, task, hit)
            if self.machine:
                if self.machine == previous_machine:
                    self.entered = True
                    return {'page': 'enter', 'keys': ('f',), 'seconds': .06, 'label': '进入咖啡工坊'}
                return {'page': 'transition'}
        if self.opening is not None:
            # 载入慢的电脑上不止 18 秒。认不出的画面多半是说明页，请玩家关掉。
            if region_is(frame, task, _LOADING, '咖啡工坊'):
                self.opening = monotonic()
                return {'page': 'loading'}
            if monotonic() - self.opening > 4:
                self._tell(task, '等待制作画面', f'「{STAGES[self.level]}」开始后的画面没认出来，有说明页请先关掉，会接着做')
        return {'page': 'unknown'}
