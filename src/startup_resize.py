"""启动阶段的调窗判断（#144）。不导入 Windows 或 OK，调窗与取帧由 src.windows 执行。

顺序：核实身份 → 等窗口和游戏画面稳定 → 调窗 → 句柄、客户区和连续新帧尺寸一致 → 才允许开始任务。
尺寸不受支持（如 1920×1200）时改成屏幕放得下的标准尺寸。「高级」里关掉后只说明。
游戏接受后又改回时，重新核实并只再调一次；游戏拒绝时不重复调整，只告诉玩家怎么改并等尺寸变好。
"""
from typing import NamedTuple

from src import log_overlay
from src.daily_flow.frame_gate import FrameGate, _same_capture
from src.log_overlay import BAD, GOOD, INFO, WARN
from src.resolution import BASE, MIN_SIZE, RESIZE_TO, size_problem, supported_size, unsupported_reason
from src.title_readonly import title_screen

CONFIRM_FRAMES = 2      # 调窗后须连续取得的新帧数
CONFIRM_SECONDS = 10.0  # 等待客户区与截图一致的时限，另加窗口稳定时间
STARTUP_SECONDS = 30.0  # 进程启动不足此时长时，窗口可能仍是会被替换的临时窗口
LOAD_SECONDS = 300.0
LOADING = '游戏还在加载，等加载完再改分辨率'
MAX_RESIZES = 2         # 首次调整，加改回后的一次；实时辅助等待时沿用同一个计数

READY, RESIZE, BLOCKED = 'ready', 'resize', 'blocked'
WHERE = '请在游戏里改：按 Esc → 齿轮 → 图像'
AGAIN = '改好后再点一次开始'
SWITCH = '分辨率不对时自动改'  # 「高级」里的开关，默认开；关掉后只说明，不动窗口（#144）


def requested_size(og):
    """--resize 指定的客户区尺寸；未指定时为 None。"""
    args = getattr(getattr(og, 'ok', None), 'args', None) or {}
    return args.get('resize') or None


def switched_on(og):
    return og.global_config.get_config('高级').get(SWITCH, True)


def release_enforced_size(window):
    """取消 OK 的尺寸保持。启动阶段不使用它：后台线程不核实窗口身份。

    OK 3.0.26 的 HwndWindow.enforce_size 没有对应的取消接口，只能清空它的字段。"""
    if getattr(window, '_enforced_size', None) is not None:
        window._enforced_size = None


def _text(size):
    return f'{size[0]}×{size[1]}'


class Room(NamedTuple):
    """游戏窗口能放多大。edges 是外框四边比客户区多出的像素，work 是屏幕去掉任务栏后的区域；顺序都是左、上、右、下。"""
    edges: tuple
    monitor: tuple
    work: tuple

    def fit(self):
        """放得下的最大标准客户区，和外框应摆的 (x, y, 宽, 高)；都放不下时为 None。

        有标题栏的窗口要避开任务栏，两侧和底部的边框是看不见的拖动边，可以伸出屏幕。无边框窗口可以占用整块屏幕。"""
        left, top, right, bottom = self.edges
        for width, height in RESIZE_TO:
            for x0, y0, x1, y1 in (self.work,) if top else (self.work, self.monitor):
                x, y = x0+(x1-x0-width)//2, y0+(y1-y0-top-height)//2
                if x >= x0 and y >= y0:
                    return (width, height), (x-left, y, width+left+right, height+top+bottom)
        return None

    def advice(self):
        """没能自动改好时，玩家自己改的两步。"""
        size = self.monitor[2]-self.monitor[0], self.monitor[3]-self.monitor[1]
        if size[0] < MIN_SIZE[0] or size[1] < MIN_SIZE[1]:
            return f'屏幕太小，放不下最低的 {_text(MIN_SIZE)}', '请先调高 Windows 的显示分辨率'
        fit = self.fit()
        if fit is None or supported_size(size):
            return WHERE, '「显示模式」选「全屏」'
        return WHERE, f'「显示模式」选「窗口」，「分辨率」选 {_text(min(fit[0], (1920, 1080)))}'


# 游戏画面上方的提醒，每行是 (等级, 文字)，由 log_overlay.alert 显示。

def wrong(size):
    return ((BAD, size_problem(size)),)


def fixing(size, goal):
    return *wrong(size), (WARN, f'正在帮你改成 {_text(goal)}…')


def waiting(size):
    return *wrong(size), (WARN, '有任务正在操作游戏，等它让开就帮你改')


def fixed(size):
    return ((GOOD, f'已改成 {_text(size)}，继续'),)


def resize_page(frame, task):
    """只读整幅客户区。编译进度条在底部居中，尚未填满的部分也比上下两侧亮。"""
    import cv2
    import numpy as np
    h, w = frame.shape[:2]
    if h < 32 or w < 32:
        return 'other'
    band = frame[int(.78*h):int(.98*h), int(.41*w):int(.59*w), :3]
    gap = max(2, round(.009*h))
    gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
    line = cv2.subtract(gray[gap:-gap], np.maximum(gray[:-2*gap], gray[2*gap:]))
    if ((line > 30).mean(axis=1) > .9).any():
        return 'loading'
    if frame[::8, ::8, :3].mean() < 12:
        return 'dark'
    if task is None:
        return 'other'
    # 这里只看画面，不通过输入用的尺寸检查，也不改变坐标映射。
    state, boxes = title_screen(cv2.resize(frame, BASE), task)
    prompt = False
    for box in boxes:
        text = ''.join(box.name.split()).upper()
        if any(word in text for word in ('编译着色器', '检查资源', '更新')):
            return 'loading'
        if ('%' in text or '％' in text) and box.y > .75 * BASE[1] and .3 * BASE[0] < box.x < .7 * BASE[0]:
            return 'loading'
        if text in ('点击进入', '点击进入游戏', 'CLICKTOSTART', '登录'):
            prompt = True
    return 'title' if prompt else state


class StartupResize:
    """一次开始点击中的调窗状态。requested 为 --resize 尺寸；没有时只调不受支持的尺寸，目标见 fit。

    launched 为 True 表示游戏由本次启动打开：没有调窗也须取得连续新帧（#211）。
    allowed 每次要调之前问一遍玩家的开关，等待中关掉也立刻生效；--resize 是明确的要求，不问。"""

    def __init__(self, requested=None, launched=False, allowed=lambda: True):
        if requested is not None:
            requested = tuple(requested)
            reason = unsupported_reason(requested)
            if reason:
                raise RuntimeError(f'--resize 指定的尺寸不受支持：{reason}。未改动游戏窗口，未运行任务。')
        self.requested = requested
        self.launched = launched
        self.allowed = allowed
        self.resizes = 0
        self.reason = ''
        self.fit = None  # 没有 --resize 时，下一次调窗的目标和外框（Room.fit）
        self.off = False  # 本来能改，只是玩家关了开关
        self._reached = False  # 最近一次调窗后，客户区达到过目标
        self._deadline = None
        # 连续新帧数，只对 _counted 这一个窗口和客户区有效。_gate 始终保留上一帧，拒绝重复画面。
        self._gate, self._fresh, self._counted = FrameGate(), 0, None
        self._announced = False
        self.reset_load()

    def reset_load(self):
        self.load_until = self._page = self._picture = None
        self._since = 0.

    def _not_confirmed(self, reason):
        self._fresh = 0
        self.reason = reason
        return False

    def interrupted(self, reason='窗口或客户区仍在变化'):
        """窗口、客户区或截图状态有变化，或取帧中断：已计的帧作废，须重新连续取得。"""
        self._page = None
        if self.resizes or self.launched:
            self._not_confirmed(reason)

    def wait_for_load(self, target, frame, task, now):
        """新启动或见过加载页，须在同一窗口连续看到同一可用页面至少三秒。"""
        page = 'other'
        if frame is not None and frame.shape[:2][::-1] == target.size:
            page = resize_page(frame, task)
            if page in ('title', 'game') and _same_capture(frame, self._picture):
                page = 'other'
            self._picture = frame
        if self.load_until is None:
            if not self.launched and page not in ('loading', 'dark'):
                self._picture = None
                return False
            self.load_until = now + LOAD_SECONDS
            self._deadline = None
            if not self._announced:
                log_overlay.push(LOADING)
                self._announced = True
        if page in ('title', 'game'):
            if self._page == (target, page):
                return now - self._since < 3.
            self._page, self._since = (target, page), now
            return True
        self._page = None
        if page == 'loading' and now >= self.load_until:
            raise RuntimeError('游戏还在加载，未改分辨率。等加载完再点开始')
        return now < self.load_until

    def accepts(self, size):
        """--resize 只接受指定尺寸；其余情况接受任何受支持的尺寸。"""
        return size == self.requested if self.requested is not None else supported_size(size)

    def _start_deadline(self, now, stable_for):
        if self.resizes and self._deadline is None:
            self._deadline = now + stable_for + CONFIRM_SECONDS

    def plan(self, size, now, stable_for, room=None):
        """按已核实窗口的客户区决定下一步；BLOCKED 时原因见 reason。没有 --resize 且尺寸不受支持时要给出 room。"""
        if self.accepts(size):
            if self.requested is not None and not self.resizes:
                return RESIZE  # 尺寸已符合时原生接口不动窗口，只开启尺寸保持
            self._start_deadline(now, stable_for)
            return READY
        if self.requested is None:
            return self.correct(size, room)
        if self.may_resize():
            return RESIZE
        self._not_confirmed(f'调窗后客户区仍为 {_text(size)}，目标 {_text(self.requested)}。'
                            '可能是屏幕放不下或游戏拒绝，请在游戏内调整分辨率')
        self._start_deadline(now, stable_for)
        return BLOCKED

    def may_resize(self):
        """还能不能再调：调成过又被改回时只再调一次，游戏拒绝过就不再试。"""
        return not self.resizes or self._reached and self.resizes < MAX_RESIZES

    def correct(self, size, room):
        """没有 --resize 而尺寸不受支持时：改成 Room.fit，次数见 may_resize；不改时 reason 是给玩家的话。"""
        self.fit = room.fit() if self.may_resize() else None
        self.off = self.fit is not None and not self.allowed()
        self._deadline = None  # 在正常启动时限内等别的任务让开，或等玩家改好；调窗后重新计时
        if self.fit and not self.off:
            return RESIZE
        what, *steps = (text for _, text in self.stuck(size, room, AGAIN))
        self._not_confirmed(f'{what}。{"，".join(steps)}。')
        return BLOCKED

    def stuck(self, size, room, then='改好会自动继续'):
        """correct 决定不改之后给玩家看的几行：自己怎么改；只是开关关着的话，也写明在哪里打开。"""
        where, choice = room.advice()
        lines = *wrong(size), (INFO, where), (INFO, f'{choice}，{then}')
        return (*lines, (INFO, f'想让助手帮你改，打开「高级」里的「{SWITCH}」')) if self.off else lines

    def unsettled(self, size, stable, settle, age):
        """首次调整或提示前，窗口须稳定 settle 秒且进程已过启动初期。系统时钟异常时只看稳定时间。"""
        if self.resizes or self.accepts(size):
            return False
        return stable < settle or 0 <= age < STARTUP_SECONDS

    def window_agrees(self, window, target):
        """OK 记录的句柄和客户区与刚核实的窗口一致。不一致时原生调窗会按旧尺寸判断。"""
        if (window.hwnd, window.width, window.height) == (target.hwnd, *target.size):
            return True
        return self._not_confirmed('窗口信息尚未更新，请保持游戏窗口完整显示在主屏幕上')

    def resized(self, size, now, stable_for):
        """记录一次调窗后重新核实的客户区。不采用原生返回值：它只比较外框，不看客户区。"""
        self.reset_load()
        self.resizes += 1
        self._reached = self.accepts(size)
        self._fresh = 0
        self._deadline = now + stable_for + CONFIRM_SECONDS

    def confirm(self, window, target, grab):
        """调过窗或由本次启动打开游戏时，每次取一张新帧核对，连续 CONFIRM_FRAMES 张一致才返回 True。"""
        if not self.resizes and not self.launched:
            return True
        if target != self._counted:
            self._fresh, self._counted = 0, target
        if not self.window_agrees(window, target):
            return False
        try:
            frame = grab()
        except Exception:  # OK 的 CaptureException 直接继承 Exception；与取不到画面同样处理
            frame = None
        try:
            self._gate.accept(frame, client_size=target.size)
        except RuntimeError as exc:
            return self._not_confirmed(str(exc))
        self._fresh += 1
        self.reason = '等待调窗后的画面稳定' if self.resizes else '等待游戏画面稳定'
        if self._fresh < CONFIRM_FRAMES:
            return False
        self._deadline = None  # 已确认；若之后又中断，重新计时
        return True

    def check_deadline(self, now):
        """超过时限仍未确认时停止，不带着旧尺寸继续。"""
        if self._deadline is not None and now >= self._deadline:
            raise RuntimeError(f'调窗后未能确认窗口与截图尺寸一致，未运行任务。{self.reason}')
