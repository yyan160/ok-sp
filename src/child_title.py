"""子会话任务开始前的标题进入。

标题画面最多点两次，每次对同一个游戏进程只发送一次：画面静止、没有「CLICK TO START」时点一次空白处唤醒，
提示出现后点一次提示确认。连续两张新画面都是大世界或都是主菜单，才算已进入并开始任务。
点击前先登记进程号，结果不明也算已点击；记录由先后各个适配器共用（TITLE_RECORD），切换截图方式后仍有效。

普通桌面启动使用 src/launcher.py 的 enter_game，两边只共用画面识别。
"""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import re
import time

from src import child_session_transport as transport
from src.daily_flow.failure import Failure, Kind, error_cause
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow import reconnect
from src.launcher_readonly import global_install
from src.title_readonly import (
    TITLE_BUTTON_TEXT, TITLE_ENTRY_CENTER, YOUNG_PROCESS, global_title_target, task_start_page, title_screen,
)

LOAD_TIMEOUT = 300.0     # 开始等待、每次点击后，等到下一步的上限
START_TIMEOUT = 600.0    # 从窗口出现、开始自动进入算起，这么久以内都按「刚启动」处理：首次启动可能要编译着色器
AWAY_TIMEOUT = 120.0     # 从未点击过的进程离开标题后，等大世界或主菜单的上限，与本机启动的载入时限相同
GAME_TIMEOUT = 10.0      # 已认出是游戏内画面、但不是大世界或主菜单时的上限；加载画面不会认成这一类
ENTERED_TIMEOUT = 60.0   # 同上，但这个进程已点击过：刚进入时可能有奖励或公告弹窗，留时间让玩家关闭
FAILED_TIMEOUT = 10.0    # 识别连续出错的上限
FRAME_TIMEOUT = 6.0      # OK 读一张画面的时限；超出的部分是暂停
TITLE_TIMEOUT = 8.0      # 标题一直可见、又没有可以点击的目标时的上限
PROMPT_TIMEOUT = 30.0    # 同上，但已看到过提示、还没有点：提示可能在闪烁
MIN_FRAMES = 3           # 以上几种较短的上限都至少要有这么多张画面
POLL = .4
PAUSE_GAP = .4           # 等待比预定多出这么久才当成暂停；系统计时本身会多出十几毫秒
MAX_PAUSES = 3           # 连续这么多次等待都超时，之后的算电脑太慢，不再当成暂停
MAX_FRAME_AGE = 3.0      # 点击前复核的画面取得后，超过这个时间才轮到点击时重新识别
PROMPT_DRIFT = 8         # 两张画面中提示中心的最大偏差

# 以下位置和文字来自真实标题画面的识别结果，坐标为 1920×1080。
PROMPT = 'CLICKTOSTART'
PROMPT_CONFIDENCE = .9
PROMPT_REGION = (320, 580, 1600, 940)
DIALOG_REGION = (360, 280, 1440, 940)  # 弹窗出现的位置：这里有不认识的文字时不点击
MENU_TEXT = frozenset(TITLE_BUTTON_TEXT)
TITLE_TEXT = frozenset(('白银之城', '白钱之城', '银之城', '白银城', '钱之城', '银城', 'I之城'))  # 含已见过的识别误差
_VERSION_TEXT = re.compile(r'版本号:?\d+(?:\.\d+){1,4}').fullmatch
# (类别, 所在区域, 最小宽高, 最大宽高, 完整文字)
KNOWN_TEXT = (
    ('menu', (1760, 0, 1920, 1080), (24, 18), (120, 80), MENU_TEXT.__contains__),
    ('title', (600, 360, 1320, 640), (120, 50), (650, 280), TITLE_TEXT.__contains__),
    ('age', (1400, 0, 1920, 260), (20, 14), (200, 120), re.compile(r'适龄提示|(?:12|16|18)[+-]').fullmatch),
    ('legal', (480, 970, 1440, 1080), (200, 15), (1000, 70), re.compile(
        r'批准文号:国新出审\(2025\)2489号出版物号:ISBN978-7-498-16063-8'
        r'|著作权人:上海乐元素世界科技有限公司出版单位:?上海双盟网络科技有限公司').fullmatch),
    ('version', (500, 900, 1900, 1080), (100, 15), (700, 80), _VERSION_TEXT),
    # TapTap 国服 1.0.0.46 窗口版的版本号位于左下角，不能把中部弹窗当作版本信息。
    ('version', (12, 984, 400, 1060), (100, 15), (350, 48), _VERSION_TEXT),
)
RETURN_FIRST = '先回到大世界或主菜单（仍在加载时等加载完成），再启动任务'
# (原因, 建议)。give_up 在原因后补上本进程是否点击过。
NO_GAME = '子会话里没有看到游戏窗口，没有发送输入', '用顶部的「开始」启动游戏，窗口最小化时先恢复，再启动任务'
UNKNOWN_PROCESS = '无法确认子会话中的游戏进程，没有发送点击', '稍后重新启动任务'
RETURNED = '进入游戏时又回到了标题画面', '查看是否需要重新登录或更新，在子会话中手动进入游戏后再启动任务'
PAGE_ON_TITLE = '标题画面与大世界或主菜单先后出现，无法确认当前画面', '看清子会话停留的画面，进入游戏后再启动任务'
CLICKED = '进入点击已发送过一次，画面仍停在标题', '在子会话中手动进入游戏后再启动任务'
WOKEN = '标题画面已唤醒过一次，仍没有可以安全点击的提示', '在子会话中手动进入游戏后再启动任务'
NOT_CLICKED = '标题画面没有可以安全点击的位置', '处理子会话中的公告、登录或更新提示，进入游戏后再启动任务'
AWAY = '当前不在标题画面，也未确认大世界或主菜单', RETURN_FIRST
OTHER_PAGE = '进入游戏后停在其他页面，未确认大世界或主菜单', '关闭奖励或公告弹窗，回到大世界或主菜单后再启动任务'
NO_PICTURE = '画面一直是黑屏或读取不到', '看清子会话中的游戏是否正常显示，再启动任务'
FAILED = '画面识别连续出错，文字识别或模板不可用', '重启助手后再启动任务；仍出现时检查安装是否完整'
F10_STOP = '按下 F10，停止进入游戏。'
UNCLEAR_ACTION = '先看清子会话停留的画面，再决定是否重新启动任务'
CONFIRM_UNCLEAR_ACTION = '看清子会话是否已进入游戏后再启动任务；同一个游戏进程不会再次点击'  # 只有「CLICK TO START」保证不重复


class TitleStop(RuntimeError):
    """标题进入按规则停止，任务不开始。"""

    def __init__(self, message, kind):
        self.reason, self.action = message
        self.kind = kind
        super().__init__(f'{self.reason}，任务未开始。请{self.action}。')


class _Again(RuntimeError):
    """点击前暂停过、画面变了或已过期。没有点击，重新识别。"""


def _rect(box):
    try:
        x, y, width, height = (float(getattr(box, name)) for name in ('x', 'y', 'width', 'height'))
    except (AttributeError, TypeError, ValueError):
        return None
    return (x, y, x + width, y + height) if width > 0 and height > 0 else None


def _inside(rect, region):
    return rect[0] >= region[0] and rect[1] >= region[1] and rect[2] <= region[2] and rect[3] <= region[3]


def _overlaps(rect, region, margin=0):
    return (rect[0] < region[2] + margin and rect[2] > region[0] - margin
            and rect[1] < region[3] + margin and rect[3] > region[1] - margin)


def _known(text, rect):
    size = rect[2] - rect[0], rect[3] - rect[1]
    for kind, region, least, most, matches in KNOWN_TEXT:
        if (_inside(rect, region) and all(low <= n <= high for low, n, high in zip(least, size, most))
                and matches(text)):
            return kind
    return None


def _split_prompt(parts):
    """只拼接标题下方同一行的英文提示。OCR 检测框的外扩可能造成少量重叠。"""
    parts.sort(key=lambda part: part[2][0])
    if ''.join(text for text, _, _ in parts) != PROMPT:
        return None
    for _, box, rect in parts:
        if not (12 <= rect[3] - rect[1] <= 52 and
                float(getattr(box, 'confidence', None) or 0) >= PROMPT_CONFIDENCE):
            return None
    left, top, right, bottom = zip(*(rect for _, _, rect in parts))
    if (not 300 <= max(right) - left[0] <= 560 or max(top) - min(top) > 12
            or max(bottom) - min(bottom) > 12
            or any(not -20 <= x - end <= 80 for x, end in zip(left[1:], right))):
        return None
    return left[0], min(top), max(right), max(bottom)


def _read_prompt_line(frame, task, boxes):
    """大字距时整帧检测会漏字。只对可按序匹配的残片复读，不丢弃弹窗或其他文字。"""
    import cv2
    from copy import copy

    parts, rest = [], []
    for box in boxes:
        rect = _rect(box)
        if rect and _inside(rect, (675, 715, 1245, 815)):
            parts.append((rect, ''.join(box.name.split()).upper()))
        else:
            rest.append(box)
    if not parts or title_target(rest)[0] != 'wake':
        return None, None
    offset = 0
    for rect, text in sorted(parts):
        pos = PROMPT.find(text, offset)
        if pos < 0 or not text or text == PROMPT:
            return None, None
        offset = pos + len(text)
    # 拉高文字以缩小相对字距，仍使用同一帧和框架 OCR。
    strip = cv2.resize(frame[704:824, 640:1280], (640, 210))
    line = task.ocr(frame=strip, threshold=.8, log=False, screenshot=False)
    if len(line) != 1:
        return None, None
    hit = copy(line[0])
    if not (300 <= hit.width <= 560 and 21 <= hit.height <= 91):
        return None, None
    hit.x += 640
    hit.y = 704 + round(hit.y / 1.75)
    hit.height = round(hit.height / 1.75)
    rect = _rect(hit)
    if not _inside(rect, (675, 715, 1245, 815)) or any(
            not _inside(r, (hit.x - 20, hit.y - 12, rect[2] + 20, rect[3] + 12)) for r, _ in parts):
        return None, None
    return title_target([*rest, hit])


def title_target(boxes):
    """已识别为标题的画面上可以点击的位置：('confirm', 提示中心)、('wake', 空白处) 或 (None, None)。

    中间的「白银之城」必须读得到：弹窗淡入或文字读不清时，两侧菜单和底部文字仍在，只有中间被挡住。
    确认只认一个完整清晰的提示，且它周围和弹窗区域没有别的文字。唤醒时只容忍固定边角的少量小字。
    """
    kinds, prompts, others, unknown, dialog = Counter(), [], [], False, False
    parts = []
    footer = badge = 0
    for box in boxes:
        name = getattr(box, 'name', None)
        text = ''.join(name.split()).upper() if isinstance(name, str) else ''
        if not text:
            continue
        rect = _rect(box)
        if (text in ('CLICK', 'TO', 'START', 'CLICKTO', 'TOSTART') and rect
                and _inside(rect, (675, 715, 1245, 815))):
            parts.append((text, box, rect))
            continue
        if PROMPT in text or '点击开始' in text:
            prompts.append((text, box, rect))
            continue
        kind = rect and _known(text.replace('：', ':').replace('（', '(').replace('）', ')'), rect)
        others.append(rect)
        kinds[kind] += 1
        # 边角小字不作为标题证据。版本号可在左右任一侧，适龄标识缩放后容易漏字。
        if not kind and not text.startswith('版本号') and rect and rect[3] - rect[1] <= 50:
            if _inside(rect, (0, 980, 320, 1080)) or _inside(rect, (1520, 1020, 1920, 1080)):
                footer += 1
                continue
            if _inside(rect, (1780, 40, 1910, 140)):
                badge += 1
                continue
        if not kind:
            unknown = True
            dialog = dialog or rect is None or _overlaps(rect, DIALOG_REGION)
    if not kinds['title']:
        return None, None
    if parts:
        combined = _split_prompt(parts)
        if prompts or combined is None:
            return None, None
        prompts.append((PROMPT, parts[0][1], combined))
    if prompts:
        text, box, rect = prompts[0]
        if (len(prompts) != 1 or text != PROMPT or dialog or rect is None or not _inside(rect, PROMPT_REGION)
                or rect[2] - rect[0] < 32 or rect[3] - rect[1] < 12
                or not float(getattr(box, 'confidence', None) or 0) >= PROMPT_CONFIDENCE
                or any(_overlaps(rect, other, 4) for other in others)):
            return None, None
        return 'confirm', (round((rect[0] + rect[2]) / 2), round((rect[1] + rect[3]) / 2))
    if unknown or footer > 1 or badge > 2 or kinds['menu'] < 2 or not kinds['legal']:
        return None, None
    return 'wake', TITLE_ENTRY_CENTER


ON_TITLE = ('confirm', 'wake', 'title')


def same_view(before, after):
    """两张画面是否同一类别、同一目标；提示中心允许少量偏差。"""
    return before[0] == after[0] and (before[1] == after[1] or before[0] == 'confirm' and max(
        abs(a - b) for a, b in zip(before[1], after[1])) <= PROMPT_DRIFT)


TITLE_ENTRY_TASKS = ('src.tasks.DailyUnifiedTask', 'src.tasks.ActivityTask',
                     'src.tasks.CombatTask', 'src.tasks.TrainingTask',
                     'src.tasks.HotelTask', 'src.tasks.BountyTask', 'src.tasks.StreetHuntTask',
                     'src.tasks.HerdTask',
                     'src.tasks.AutoEstateTask', 'src.tasks.WeeklyReviewTask', 'src.tasks.GachaTask')


def _task_needs_title_entry(task):
    """Only foreground game tasks; read-only preview/diagnostic tasks never click."""
    cls = type(task)
    if cls.__name__ == 'AutoEstateTask':
        return False
    return getattr(cls, '__module__', '') in TITLE_ENTRY_TASKS


def launch(seconds):
    """(启动记录, launched)：刚由本程序启动、还没有认领给游戏进程的那次启动。"""
    from ok import og
    record = getattr(getattr(og, 'device_manager', None), '_ok_game_start', None)
    launched = record and record.launched
    if launched and time.monotonic() - launched[1] >= seconds:
        launched = record.launched = None
    return record, launched


class TitleEntry:
    """一次任务启动前的标题进入。先读画面，看到标题或读不出画面时才创建输入驱动。"""

    def __init__(self, adapter, task, f10):
        """f10 是这次开始的 F10 记录（child_start.F10Watch），由调用方占用和归还。"""
        from src.monthly_card import MonthlyCard
        self.adapter, self.task, self.f10 = adapter, task, f10
        self.gate = FrameGate()
        self.card = MonthlyCard(task)
        self.driver = None
        self.confirm_unclear = False    # 「CLICK TO START」已发出，但不知道有没有点到
        self.global_title = False   # 国际服须连续认出相同目标，不能用区服栏画面代替确认提示
        self.prompt = None          # 上一次看到的提示位置；标题上没有其他变化时，提示闪烁不清空
        self.last = None            # 上一张可用画面 (类别, 数据)；中间有读不出的画面时清空
        self.streak = None, 0., 0   # 连续处于同一种情形：(情形, 开始时间, 张数)
        self.overruns = 0           # 连续多少次等待都比预定长很多
        self.away_since = None
        self.page_seen = False
        self.frame_at = 0.
        self.loading_probe = False
        self.launcher_recovered = False
        self.deadline = time.monotonic() + LOAD_TIMEOUT

    def run(self):
        """返回 True 表示已确认进入游戏；False 表示没有遇到标题，任务照常开始。"""
        try:
            # 已确认进入的进程也先看一眼：过了每日刷新，月卡弹窗可能挡着大世界。
            if self.known_process() and not self.card.waiting():
                return False
            while True:
                result = self.step()
                if result is not None:
                    return result
                self.wait()
        finally:
            self.close()

    def known_process(self):
        """认出刚启动或出现过标题的进程并绑定。返回 True 表示这个进程已确认进入，任务可以开始。"""
        started_at = self.adapter._ok_title_started_at
        if started_at is not None and time.monotonic() - started_at >= START_TIMEOUT:
            self.adapter._ok_title_started_pid = self.adapter._ok_title_started_at = None  # 早已加载完
        record, launched = launch(START_TIMEOUT)
        if not (launched or self.adapter._ok_title_started_pid or self.adapter._ok_title_seen_pid):
            return False
        pid, owner = self.current_process()
        if launched and launched[0] == owner[0]:
            # 启动与能否自动进入无关：即使当时玩家在操作，这个进程也要先确认进入。
            self.mark_started(pid, launched[1])
            record.launched = None
        # agent、子会话或窗口更换后，新的游戏进程可能恰好用了相同的 PID，需要重新确认。
        if (pid, owner) == (self.adapter._ok_title_entered_pid, self.adapter._ok_title_entered_by):
            return True
        if pid in (self.adapter._ok_title_started_pid, self.adapter._ok_title_seen_pid):
            self.open()
        return False

    def check_f10(self):
        if self.f10.pressed:
            raise RuntimeError(F10_STOP)

    # ---- 记录 ----
    def record(self, name):
        """本游戏进程是否有这项记录。"""
        return self.driver is not None and getattr(self.adapter, name) == self.driver.identity.pid

    def current_process(self):
        """(游戏 PID, (子会话, agent PID, 窗口))。只读，不要求窗口在前台。"""
        try:
            probe = self.adapter.client.call('ok_probe')
            pid, owner = int(probe['game_pid']), tuple(int(probe[key]) for key in ('session', 'agent_pid', 'hwnd'))
        except Exception:
            pid, owner = 0, ()
        if pid <= 0 or min(owner) <= 0:
            self.check_window()
            raise TitleStop(UNKNOWN_PROCESS, Kind.STOPPED)
        return pid, owner

    def confirm_entered(self):
        identity = self.driver.identity
        self.adapter._ok_title_entered_by = identity.session, identity.agent_pid, identity.hwnd
        self.adapter._ok_title_entered_pid = identity.pid

    @contextmanager
    def reserve(self, name):
        """最后一次核验之后、发送之前登记。只有确定没有发出时才撤销。"""
        # 发送期间适配器可能被替换；各适配器共用这份记录，撤销仍写在同一处。
        record, pid = self.adapter._title_record, self.driver.identity.pid
        with transport._ready_connection(self.adapter.client, self.driver.identity, 'click'):
            self.fresh()  # 等连接时也可能按下 F10、停止或过期，连上后再核对
            with self.adapter._lock:
                if not self.may_click(name):
                    raise transport.InputNotSent('同一个游戏进程的标题点击已发送过，没有重复点击。')
                previous, record[name] = record.get(name), pid
            try:
                yield
            except transport.InputNotSent:
                if record[name] == pid:  # 不清除之后新进程的登记
                    record[name] = previous
                raise
            except transport.InputUnclear:
                self.confirm_unclear = name == '_ok_title_clicked_pid'
                raise

    def may_click(self, name):
        if self.record('_ok_title_clicked_pid'):
            return False
        # 提示出现过就不再唤醒：提示会闪烁，点空白处可能同样进入游戏。
        return name == '_ok_title_clicked_pid' or not (self.record('_ok_title_wake_pid')
                                                       or self.record('_ok_title_prompt_pid'))

    # ---- 画面 ----
    def is_global(self):
        """优先核对实际进程。仅旧 agent 没有路径时回退到宿主的游戏配置。"""
        from ok import og
        if self.driver is not None:
            probe = self.driver._probe()
            self.driver._require_front(probe, check_blocked=False)
        else:
            probe = self.adapter.client.try_call('ok_probe')
        if not probe or probe.get('error'):
            return False
        path = probe.get('game_path')
        if not path:
            dm = getattr(og, 'device_manager', None)
            try:
                path = getattr(dm, 'config', {}).get('pc_full_path') or dm.get_exe_path(dm.get_preferred_device())
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
                return False
        return global_install(path)

    def look(self):
        """读一张新画面，返回 (类别, 数据)。重复、过期、黑屏或识别出错的画面不计入任何连续判断。"""
        from ok.task.exceptions import FinishedException, TaskDisabledException
        self.global_title = False
        started = time.monotonic()
        try:
            raw = self.task.next_frame()
            self.skip_pause(time.monotonic() - started - FRAME_TIMEOUT)
            frame = self.gate.accept(raw, self.task.executor, client_size=self.driver and self.driver.size)
        except (FinishedException, TaskDisabledException):
            raise
        except Exception:
            return 'unreadable', None
        if reconnect.is_reconnecting(frame, self.task):
            self.open()
            self.restart()

            def check():
                self.check_f10()
                self.driver._require_front(self.driver._probe(), check_blocked=False)

            def capture():
                return self.gate.accept(self.task.next_frame(), self.task.executor, client_size=self.driver.size)

            since = time.monotonic()
            frame = reconnect.wait_for_frame(self.task, capture, check, clock=time.monotonic)
            raw = None
            self.deadline += time.monotonic() - since
        self.frame_at = time.monotonic()
        # 720p 标题的细笔画在通用三次插值后会间歇漏读。只对已通过帧校验的标题识别使用线性插值。
        title_frame = frame
        if getattr(raw, 'shape', ())[:2] == (720, 1280):
            import cv2
            title_frame = cv2.resize(raw, (1920, 1080), interpolation=cv2.INTER_LINEAR)
        state, boxes = title_screen(title_frame, self.task)
        if state == 'title':
            kind, point = title_target(boxes)
            if not kind:
                kind, point = _read_prompt_line(title_frame, self.task, boxes)
            if kind == 'confirm':
                from ok.util.logger import Logger
                Logger.get_logger(__name__).debug(f'标题确认提示中心={point}')
            if not kind or time.monotonic() - self.frame_at > MAX_FRAME_AGE:
                from ok.util.logger import Logger
                Logger.get_logger(__name__).info(
                    f'标题复核 目标={kind} 文字框={len(boxes)} 耗时={time.monotonic()-self.frame_at:.2f}s')
            return kind or 'title', point
        if state in ('game', 'other') and (target := self.card.target(frame, boxes)):
            return 'card', target
        # 先用纯内存规则筛出疑似国际服标题，命中时再探测进程路径，避免非标题帧额外发 RPC。
        candidate = None
        if state == 'other' and len(boxes) >= 6:
            kind, point = global_title_target(boxes)
            if kind and self.is_global():
                candidate = kind, point
        if state in ('game', 'other') and (self.must_confirm() or candidate):
            page = task_start_page(frame, self.task)
            if page:
                return 'page', page
            if page := self.own_page(frame):
                return 'own', page
            if state == 'other' and self.in_battle(frame):
                state = 'game'
            elif candidate:
                self.global_title = True
                return candidate
        return state, None

    def own_page(self, frame):
        """这个任务自己还能从哪些页面开始；只有它自己认，读不清时按没有认出处理。"""
        from ok.task.exceptions import FinishedException, TaskDisabledException
        find = getattr(self.task, 'entered_page', None)
        try:
            return find and find(frame)
        except (FinishedException, TaskDisabledException):
            raise
        except Exception:
            return None

    def in_battle(self, frame):
        from src.daily_flow.modules.combat import frame_hit, training_visible
        features = getattr(self.task.executor, 'feature_set', None)
        try:
            return features is not None and training_visible(frame, frame_hit(frame, features))
        except Exception:  # 只用来提前停止，读不清时按其他画面处理
            return False

    def observe(self, kind):
        """登记本进程出现过的画面。每张读到的画面都要经过这里，点击前最后一张也不例外。"""
        if kind in ON_TITLE:
            self.adapter._ok_title_seen_pid = self.driver.identity.pid
        if kind == 'confirm':
            self.adapter._ok_title_prompt_pid = self.driver.identity.pid
        self.page_seen = self.page_seen or kind in ('page', 'own')

    def loading_interrupted(self):
        """仅自动进入、已绑定的新进程在载入阶段可等焦点；丢弃失焦时的所有候选。"""
        if (not self.loading_probe or not self.record('_ok_title_started_pid')
                or self.record('_ok_title_seen_pid') or self.sent() or self.card.sent):
            self.check()
            return False
        self.check_f10()
        if time.monotonic() >= self.deadline:
            self.give_up(Kind.TIMEOUT)
        probe = self.driver._call('ok_size_probe', loading=True)
        self.driver._validate_probe(probe)
        self.driver._forbid_manual(probe)
        if probe.get('safety_stop') or probe.get('foreground'):
            self.driver._require_front(probe)
            return False
        self.restart()
        self.note('载入时暂时失焦，暂停输入并等待窗口恢复')
        until = min(self.deadline, time.monotonic() + 8)
        while time.monotonic() < until:
            self.task.sleep(.3)
            self.check_f10()
            probe = self.driver._call('ok_size_probe', loading=True)
            self.driver._validate_probe(probe)
            self.driver._forbid_manual(probe)
            if probe.get('safety_stop') or probe.get('foreground'):
                self.driver._require_front(probe)
                self.note('游戏已回到前台，重新识别')
                return True
            if probe.get('launcher_in_front') and not self.launcher_recovered:
                self.launcher_recovered = True
                self.adapter.hwnd_window.bring_to_front()
        raise RuntimeError('载入时游戏持续失焦，已停止自动进入。')

    def step(self):
        previous_global = self.global_title
        view = kind, value = self.look()
        on_title = kind in ON_TITLE
        if self.driver is None and kind not in ('game', 'other'):
            self.open()  # 之前的画面没有绑定窗口，不作为点击依据
            self.observe(kind)
            return None
        if self.driver is not None:
            if self.loading_interrupted():
                return None
        before, self.last = self.last, None if kind in ('unreadable', 'failed') else view
        if self.driver is not None:
            self.observe(kind)
        same = before is not None and previous_global == self.global_title and same_view(before, view)
        if kind == 'confirm' and not self.global_title:
            same = self.prompt is not None and same_view(('confirm', self.prompt), view)
            self.prompt = value
        elif kind != 'wake':
            self.prompt = None
        if not (kind == 'page' and same) and self.card.after_esc():
            return None
        if kind == 'card':
            if same and self.card.ready(value):
                self.claim_card(view)
            return None
        if kind == 'own':
            if same:    # 不登记为已进入：其他任务仍要确认大世界或主菜单
                self.note(f'已在{value}，直接开始')
                return False
            return None
        if kind == 'page':
            if same:
                self.confirm_entered()
                self.note(f'已确认进入游戏（{value}）')
                return True
        elif not self.must_confirm() and self.last and before is not None:
            # 连续两张可用画面都不是标题，且这个进程没有出现过标题。
            if 'other' not in (kind, before[0]) or not self.just_launched():
                return False
            self.open()
            self.mark_started(self.driver.identity.pid)
            self.extend()
            return None
        if on_title and self.page_seen:
            if before is not None and before[0] in ON_TITLE:
                self.give_up(Kind.STOPPED, RETURNED if self.sent() else PAGE_ON_TITLE)
            return None
        name = {'confirm': '_ok_title_clicked_pid', 'wake': '_ok_title_wake_pid'}.get(kind)
        if name and same and not self.card.sent and self.may_click(name):
            self.click(view, name)
        else:
            self.limit('title' if on_title else kind)
        return None

    def limit(self, situation):
        """同一种情形持续太久时提前停止，不必等到总时限。"""
        now = time.monotonic()
        if situation in ('title', 'page', 'own'):
            self.away_since = None
        elif self.away_since is None:
            self.away_since = now
        last, since, frames = self.streak
        since, frames = (since, frames + 1) if last == situation else (now, 1)
        self.streak = situation, since, frames
        blinking = self.record('_ok_title_prompt_pid') and not self.record('_ok_title_clicked_pid')
        seconds = {'title': PROMPT_TIMEOUT if blinking else TITLE_TIMEOUT,
                   'game': ENTERED_TIMEOUT if self.sent() else GAME_TIMEOUT, 'failed': FAILED_TIMEOUT}.get(situation)
        if seconds and frames >= MIN_FRAMES and now - since >= seconds:
            self.give_up(Kind.UNRECOGNIZED)
        # 加载画面和认不出的游戏画面分不开：点击过的进程按载入时限等，没点击过的用较短的时限。
        if (situation == 'other' and self.record('_ok_title_seen_pid') and not self.sent()
                and now - self.away_since >= AWAY_TIMEOUT):
            self.give_up(Kind.UNRECOGNIZED)

    # ---- 输入 ----
    def click(self, view, name):
        # 点击前再读一张新画面：弹窗可能刚刚出现。在移动鼠标之前读，免得指针或悬停效果盖住提示。
        international = self.global_title
        latest = self.look()
        self.observe(latest[0])  # 这张不再经过 step()
        # 国服提示正好闪灭时画面是没有其他文字的静止标题，仍可点原来的位置。国际服必须再次读到提示。
        dimmed = not international and view[0] == 'confirm' and latest[0] == 'wake'
        if self.last is None or international != self.global_title or not (dimmed or same_view(view, latest)):
            self.last = self.prompt = None
            return
        kind, point = view if dimmed else latest
        try:
            self.driver.click_client('title_' + kind, point, self.fresh, once=self.reserve(name))
        except _Again:
            self.last = self.prompt = None
            return
        self.restart()
        self.deadline = time.monotonic() + LOAD_TIMEOUT
        self.note('已点击「CLICK TO START」，等待大世界或主菜单' if kind == 'confirm' else '已唤醒标题画面，等待提示')

    def claim_card(self, view):
        """月卡弹窗：点击前同样再读一张新画面，还在才点。之后要确认回到大世界或主菜单，任务才开始。"""
        latest = self.look()
        self.observe(latest[0])
        if self.last is None or latest != view:
            self.last = None
            return
        try:
            note = self.card.press(self.driver, view[1], self.fresh)
        except _Again:
            self.last = None
            return
        self.adapter._ok_title_seen_pid = self.driver.identity.pid
        self.restart()
        self.deadline = max(self.deadline, time.monotonic() + AWAY_TIMEOUT)
        self.note(note)

    def fresh(self):
        """点击前后各步之间：任务已停止时抛出，暂停或画面过期时放弃这次点击。"""
        self.check_f10()
        executor = self.task.executor
        executor.check_enabled(check_pause=False)
        # OK 暂停单个任务时只标记任务，不标记执行器。
        if (self.task.paused or executor.blocked_by_pause()
                or time.monotonic() - self.frame_at > MAX_FRAME_AGE):
            raise _Again

    def open(self):
        if self.driver is None:
            try:
                self.driver = self.adapter._new(False)
            except RuntimeError:
                self.check_window()
                raise
            self.last = None
            self.extend()
            self.note('等待标题画面或大世界、主菜单')

    def check_window(self):
        """创建驱动失败时：没有游戏窗口就直接告诉玩家怎么启动。"""
        window = self.adapter.client.try_call('window_info')
        if window and not window.get('exists'):
            raise TitleStop(NO_GAME, Kind.STOPPED)

    def mark_started(self, pid, at=None):
        self.adapter._ok_title_started_pid = pid
        self.adapter._ok_title_started_at = time.monotonic() if at is None else at

    def must_confirm(self):
        """这个进程刚启动或出现过标题：确认大世界或主菜单后才能开始任务。"""
        return self.record('_ok_title_started_pid') or self.record('_ok_title_seen_pid')

    def just_launched(self):
        """游戏进程是否刚启动，例如玩家自己点了启动器。旧 agent 不提供时间时按不是处理。"""
        try:
            age = self.adapter.client.call('ok_probe').get('game_age')
        except Exception:
            return False
        return isinstance(age, int) and 0 <= age < YOUNG_PROCESS  # 负数说明系统时间改过

    def extend(self):
        """刚启动、还没有出现过标题的进程用较长的上限。"""
        if self.record('_ok_title_started_pid') and not self.record('_ok_title_seen_pid'):
            self.deadline = max(time.monotonic() + AWAY_TIMEOUT, self.adapter._ok_title_started_at + START_TIMEOUT)

    def check(self):
        """只读核验窗口、agent、前台、F10 和时限。"""
        self.check_f10()
        if time.monotonic() >= self.deadline:
            self.give_up(Kind.TIMEOUT)
        self.driver._require_front(self.driver._probe(), check_blocked=False)

    def wait(self):
        started = time.monotonic()
        seconds = POLL * (1 + self.streak[2] % 4 / 3)  # 间隔略有变化，避免每次都碰上提示闪灭的时候
        self.task.sleep(seconds)
        extra = time.monotonic() - started - seconds
        self.overruns = self.overruns + 1 if extra > PAUSE_GAP else 0
        if self.overruns <= MAX_PAUSES:
            self.skip_pause(extra)

    def skip_pause(self, extra):
        """暂停期间不计时，恢复后重新识别。"""
        if extra > PAUSE_GAP:
            self.deadline += extra
            self.restart()

    def restart(self):
        self.last = self.prompt = self.away_since = None
        self.streak = None, 0., 0

    def sent(self):
        return self.record('_ok_title_clicked_pid') or self.record('_ok_title_wake_pid')

    def give_up(self, kind, message=None):
        situation = self.streak[0]
        reason, action = message or {
            'title': CLICKED if self.record('_ok_title_clicked_pid') else WOKEN if self.sent() else NOT_CLICKED,
            'game': OTHER_PAGE if self.sent() else AWAY, 'failed': FAILED, 'unreadable': NO_PICTURE}.get(situation, AWAY)
        sent = '，月卡弹窗已经点过' if self.card.sent else '，没有重复点击' if self.sent() else '，没有发送点击'
        raise TitleStop((reason + sent, action), kind)

    def note(self, text):
        self.task.info_set('进入游戏', text)
        from ok.util.logger import Logger
        Logger.get_logger(__name__).info(f'子会话标题进入：{text}')

    def close(self):
        driver = self.driver
        if driver is None:
            return
        driver.on_destroy()
        monitors = driver.hwnd_window.visible_monitors
        if driver in monitors:
            monitors.remove(driver)
        with self.adapter._lock:
            # 仍有未松开的键时留着，下一个驱动创建前再处理。
            if driver in self.adapter._drivers and not driver.held_names():
                self.adapter._drivers.remove(driver)


def ensure_title_entered(adapter, task, f10):
    """标题画面处理完并确认进入后返回；不能确认时抛出异常，任务不会开始。"""
    if not _task_needs_title_entry(task):
        return False
    entry = TitleEntry(adapter, task, f10)
    try:
        return entry.run()
    except RuntimeError as error:
        try:    # 先写明原因，再停用任务：一键导入看到任务停用就会去读
            report(task, error, f10, CONFIRM_UNCLEAR_ACTION if entry.confirm_unclear else UNCLEAR_ACTION)
        finally:
            if f10.pressed:
                f10.stop()
        raise


def refuse_f10(task, f10):
    """任务运行前的准备步骤里按过 F10：不开始。"""
    if f10.pressed:
        error = RuntimeError(F10_STOP)
        try:
            report(task, error, f10)
        finally:
            f10.stop()
        raise error


def report(task, error, f10, unclear=UNCLEAR_ACTION):
    """任务的 run() 还没开始，这里补上与其他停止相同的一行说明；原异常照常抛出。"""
    if isinstance(error, TitleStop):
        kind, reason, action = error.kind, error.reason, error.action
    else:
        cause = error_cause(error)
        kind, reason, action = cause.kind, cause.reason, cause.action
        if kind is Kind.UNCLEAR:
            action = unclear
    if f10.pressed and kind is not Kind.UNCLEAR:  # 点击结果不明更需要说明
        kind, reason, action = Kind.TAKEOVER, '按下 F10，任务没有开始', ''
    failure = Failure(getattr(task, 'name', ''), '进入游戏', kind, reason, action)
    task.info_set('结果', failure.headline())
    if refused := getattr(task, 'show_refused', None):
        refused(failure)
