"""倒计时下面的打轴提示条：现在该按什么、后面几步是什么。只显示，不发送任何输入。

鼠标可穿透、不抢焦点，写法同日志小窗（log_overlay）。现在这步固定在屏幕正中、最大最亮，下面一行字说怎么按；
按对一步，后面的格子往左移一格。连着按的几步（合轴）放在同一个深色框里。自己打和程序打都显示；
画格子的部分「打轴」页也在用。任何出错都只收起提示条，不影响任务。"""
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from src.daily_flow.axis import KINDS, how, number
from src.resolution import supported_size

COLORS = {1: '#FFB65C', 2: '#6EC8FF', 3: '#86E08F', 4: '#D7A2FF'}  # 四个位置各一种颜色，同一个人的步骤连成一段
DULL = '#8A93A6'          # 提醒不准时整条换成灰色
AHEAD, KEEP = 7, 2        # 现在这步往后画几格、往前留几格
HERE = 1.6                # 现在这步的左边在提示条里的位置；这里和下面的大小都以提示条高度为 1
BIG, SMALL = .68, .53     # 现在这步和其余各步的边长
MIDDLE, LINE = .435, .79  # 格子排在哪条中线上；说明文字从哪里开始
GAP, LINK, PAD = .09, .025, .03  # 两步之间、合轴的两步之间、合轴的框比格子大出多少
NOTE_LINE = .24           # 说明下方给当前格备注留的一行
SLIDE = .12               # 往左移一格用的秒数
SHAKE, RED = .35, .7      # 按错键：抖多久、红多久
AVATARS = Path(__file__).resolve().parents[1]/'assets'/'chars'/'avatars'

_source = None


@dataclass(frozen=True)
class View:
    axis: object                # None：没有可用的轴，只显示 words
    n: int = 0                  # 正在第几步，数法见 Axis
    share: float = 0.           # 要按一段时间的步骤，已完成的比例
    waiting: bool = False       # 技能还没亮，先打着
    words: str = ''             # 一句话：按错了、漏了哪步，或现在为什么不准
    wrong: float | None = None  # 按错键的时刻（monotonic）：当前这格变红并抖一下
    missed: int | None = None   # 刚漏掉的那步，打叉
    off: bool = False           # 现在不准：整条变灰


def show(source):
    """source.view() 返回 View 或 None。"""
    global _source
    _source = source


def hide():
    global _source
    _source = None


def current():
    source = _source
    return source.view() if source is not None else None


def places(axis, n, height, missed=None):
    """每一格画在哪：{第几步: (x, y, 边长)}。第 n 步总在同一个地方；漏掉的那步太靠前时也留在最左边。"""
    def space(i):  # 第 i 步和它前一步之间
        return (LINK if axis.at(i).joined else GAP)*height
    big, small, y = BIG*height, SMALL*height, (MIDDLE-SMALL/2)*height
    x = HERE*height
    spots = {n: (x, (MIDDLE-BIG/2)*height, big)}
    for i in range(n+1, n+AHEAD+1):
        if axis.at(i) is None:
            break
        x += (big if i == n+1 else small)+space(i)
        spots[i] = x, y, small
    x, before = HERE*height, list(range(n-1, max(-1, n-1-KEEP), -1))
    if missed is not None and missed < n-KEEP:
        before[-1] = missed
    for i in before:
        x -= space(i+1)+small
        spots[i] = x, y, small
    return spots


@lru_cache(maxsize=None)
def avatar(name):
    """角色头像；没有时返回 None，用名字第一个字代替。"""
    from PySide6.QtGui import QPixmap

    from src.daily_flow.char_catalog import is_huginn, resolve_character
    info = resolve_character(name)
    if not info:
        return None
    slug = 'detective-huginn' if is_huginn(name) else info.slug
    path = AVATARS/f'{slug}.png'
    picture = QPixmap(str(path)) if path.is_file() else None
    return None if picture is None or picture.isNull() else picture


def paint_link(painter, left, right, faint=1., color='#F2F5FA'):
    """两格之间的连接：这两步连着按。left、right 为 QRectF。"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor
    u = min(left.width(), right.width())/100
    middle = max(left.top(), right.top())+34*u
    painter.save()
    painter.setOpacity(faint)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawRoundedRect(QRectF(left.right()-7*u, middle-6*u, right.left()-left.right()+14*u, 12*u), 6*u, 6*u)
    painter.restore()


def paint_tile(painter, rect, step, slot, team, *, now=False, faint=1., share=0., waiting=False, wrong=False,
               missed=False, done=False, dull=False, solid=False):
    """画一格：上面是按键或头像，下面是动作和时长。rect 为 QRectF。

    wrong 刚按错；missed 漏掉了，打叉；done 合轴里已经按过的，打勾；dull 整条不准时的灰色。"""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainterPath, QPen
    u = rect.width()/100
    accent = QColor(DULL if dull else COLORS.get(slot, '#C9D2E0'))
    painter.save()
    painter.setOpacity(faint)
    body = QPainterPath()
    body.addRoundedRect(rect, 14*u, 14*u)
    painter.fillPath(body, QColor(120, 22, 30, 215) if wrong else QColor(28, 33, 48) if solid
                     else QColor(16, 20, 32, 170 if now else 120))
    if share > 0:  # 按住或连打的进度从左往右填
        painter.save()
        painter.setClipPath(body)
        painter.fillRect(QRectF(rect.left(), rect.top(), rect.width()*share, rect.height()),
                         QColor(accent.red(), accent.green(), accent.blue(), 90))
        painter.restore()
    border = QColor('#FF5A5F') if wrong else accent if now else QColor(255, 255, 255, 46)
    painter.setPen(QPen(border, (5 if now or wrong else 1.6)*u))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(body)
    painter.setPen(Qt.PenStyle.NoPen)  # 底边一条颜色：同一个人的几步连着看
    painter.setBrush(accent)
    painter.drawRoundedRect(QRectF(rect.left()+18*u, rect.bottom()-9*u, 64*u, 4*u), 2*u, 2*u)

    def text(box, words, size, color='#FFFFFF', bold=False):
        font = QFont('Microsoft YaHei UI')
        font.setPixelSize(max(7, round(size*u)))
        font.setBold(bold)
        painter.setFont(font)
        painter.setPen(QColor(color))
        width = QFontMetricsF(font, painter.device()).horizontalAdvance(words)
        if width <= box.width():
            painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), words)
            return
        painter.save()  # 放不下就横着压窄。字体自带的拉伸有时不起作用
        painter.translate(box.center())
        painter.scale(box.width()/width, 1)
        painter.drawText(QRectF(-width/2, -box.height()/2, width, box.height()), int(Qt.AlignmentFlag.AlignCenter), words)
        painter.restore()

    top = QRectF(rect.left(), rect.top()+8*u, rect.width(), 54*u)
    foot = QRectF(rect.left()+2*u, rect.top()+63*u, rect.width()-4*u, 25*u)
    if waiting:
        painter.setOpacity(faint*.5)
    if step.switches:
        name = team[step.slot-1] if 0 < step.slot <= len(team) else ''
        spot = QRectF(rect.center().x()-27*u, rect.top()+8*u, 54*u, 54*u)
        picture = avatar(name) if name else None
        if picture is not None:
            clip = QPainterPath()
            clip.addEllipse(spot)
            painter.save()
            painter.setClipPath(clip)
            painter.drawPixmap(spot, picture, QRectF(picture.rect()))
            painter.restore()
            painter.setPen(QPen(accent, 3*u))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(spot)
        else:
            text(spot, name[:1] or '?', 34, accent.name(), True)
        cap = QRectF(rect.left()+5*u, rect.top()+5*u, 27*u, 27*u)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        painter.drawRoundedRect(cap, 6*u, 6*u)
        text(cap, str(step.slot), 21, '#10141F', True)
        if step.kind == 'ambush':
            text(foot, KINDS[step.kind].name, 19, accent.name(), True)
        else:
            text(foot, short(name) or '切人', 19)
    else:
        info = KINDS[step.kind]
        if info.key == 'lmb':
            mouse = QRectF(rect.center().x()-17*u, rect.top()+12*u, 34*u, 47*u)
            path = QPainterPath()
            path.addRoundedRect(mouse, 17*u, 17*u)
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(QRectF(mouse.left(), mouse.top(), mouse.width()/2, 22*u), accent)
            painter.restore()
            painter.setPen(QPen(QColor('#F2F5FA'), 3*u))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
            painter.drawLine(QPointF(mouse.left(), mouse.top()+22*u), QPointF(mouse.right(), mouse.top()+22*u))
            painter.drawLine(QPointF(mouse.center().x(), mouse.top()), QPointF(mouse.center().x(), mouse.top()+22*u))
        elif step.kind == 'wait':
            clock = QRectF(rect.center().x()-20*u, rect.top()+14*u, 40*u, 40*u)
            painter.setPen(QPen(QColor('#F2F5FA'), 3*u))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(clock)
            painter.drawLine(clock.center(), QPointF(clock.center().x(), clock.top()+8*u))
            painter.drawLine(clock.center(), QPointF(clock.right()-10*u, clock.center().y()))
        else:
            wide = 74 if len(info.label) > 1 else 46
            cap = QRectF(rect.center().x()-wide/2*u, rect.top()+13*u, wide*u, 44*u)
            painter.setPen(QPen(QColor(255, 255, 255, 150), 2*u))
            painter.setBrush(QColor(242, 245, 250, 235))
            painter.drawRoundedRect(cap, 9*u, 9*u)
            text(cap, info.label, 24 if len(info.label) > 1 else 32, '#10141F', True)
        words = info.name
        if step.taps:
            words = f'{step.taps}下 '
        if step.seconds and step.kind != 'gauge':
            words += f'{number(step.seconds)}秒'
        text(foot, words, 19 if len(words) < 6 else min(17, 140//len(words)))
        if step.optional and not done:  # 没亮就跳过
            text(QRectF(rect.right()-27*u, rect.top()+4*u, 24*u, 26*u), '?', 22, '#FFD479', True)
    if solid and step.note:
        x = rect.right()-12*u if step.switches else rect.left()+12*u
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#FFD479'))
        painter.drawEllipse(QPointF(x, rect.top()+12*u), 6*u, 6*u)
    marks = {'done': ('#7BE495', ((72, 18), (81, 27), (95, 8))), 'missed': ('#FF4D52', ((18, 18), (82, 82), None, (82, 18), (18, 82)))}
    for name, on in (('done', done), ('missed', missed)):
        if on:
            color, points = marks[name]
            painter.setOpacity(1.)
            painter.setPen(QPen(QColor(color), (7 if name == 'done' else 11)*u, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            spots = [p and QPointF(rect.left()+p[0]*u, rect.top()+p[1]*u) for p in points]
            for a, b in zip(spots, spots[1:]):
                if a and b:
                    painter.drawLine(a, b)
    painter.restore()


def _words_font(height):
    from PySide6.QtGui import QFont
    font = QFont('Microsoft YaHei UI')
    font.setPixelSize(max(9, round(height*.155)))
    font.setBold(True)
    return font


def _words_room(words, height, font=None):
    from PySide6.QtGui import QFontMetricsF
    return QFontMetricsF(font or _words_font(height)).horizontalAdvance(words)+height*.18


def paint_words(painter, words, x, height, color, *, centred=True, limit=None):
    """格子下面写一句话，x 是正中或左端；返回这句话占到哪里。"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFontMetricsF
    font = _words_font(height)
    pad = height*.18
    metrics = QFontMetricsF(font)
    room = metrics.horizontalAdvance(words)+pad
    if limit is not None and room > limit:
        words = metrics.elidedText(words, Qt.TextElideMode.ElideRight, max(0., limit-pad))
        room = min(limit, metrics.horizontalAdvance(words)+pad)
    left = max(0., x-room/2) if centred else x
    if limit is not None and left+room > limit:
        left = max(0., limit-room)
    box = QRectF(left, height*LINE, room, height*(1-LINE))
    painter.save()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(16, 20, 32, 170))
    painter.drawRoundedRect(box, height*.06, height*.06)
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), words)
    painter.restore()
    return box.right()


def paint_strip(painter, width, height, view, now=0., old=None, slid=1.):
    """画整条。old 是换步前各格的位置，slid 从 0 到 1 滑到新位置。"""
    from math import pi, sin

    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QColor, QPen, QPolygonF
    middle, tone = (HERE+BIG/2)*height, '#FF9A9D' if view.wrong is not None or view.missed is not None else '#FFD479'
    if view.axis is None:
        paint_words(painter, view.words, middle, height, tone)
        return
    axis, n = view.axis, view.n
    spots = places(axis, n, height, view.missed)
    if old and slid < 1:
        spots = {i: tuple(a+(b-a)*slid for a, b in zip(old.get(i, spot), spot)) for i, spot in spots.items()}
    since = now-view.wrong if view.wrong is not None else 9.
    tiles = {}
    for i, (x, y, size) in spots.items():
        if i == n and since < SHAKE:
            x += sin(since*2*pi*9)*.05*size*(1-since/SHAKE)
        tiles[i] = QRectF(x, y, size, size)
    dim, pad = .42 if view.off else 1., PAD*height
    for i in sorted(tiles):  # 合轴的几步一个框
        if axis.at(i).joined and i-1 in tiles or not (i+1 in tiles and axis.at(i+1).joined):
            continue
        last = i
        while last+1 in tiles and axis.at(last+1).joined:
            last += 1
        painter.setOpacity(dim*(1. if i <= n <= last else .55))
        painter.setPen(QPen(QColor(255, 255, 255, 120), height*.012))
        painter.setBrush(QColor(10, 13, 22, 130))
        painter.drawRoundedRect(QRectF(tiles[i].left()-pad, (MIDDLE-SMALL/2)*height-pad,
                                       tiles[last].right()-tiles[i].left()+2*pad, SMALL*height+2*pad), pad*3, pad*3)
    painter.setOpacity(1.)
    first, last = axis.group(n)
    for i, rect in tiles.items():
        together = first <= i <= last  # 和现在这步连着按
        faint = 1. if i in (n, view.missed) else .45 if i < n else max(.45, 1-.09*(i-n)) if not together else .95
        paint_tile(painter, rect, axis.at(i), axis.slot(i), axis.team, now=i == n, faint=dim*faint,
                   share=view.share if i == n else 0., waiting=i == n and view.waiting, wrong=i == n and since < RED,
                   missed=i == view.missed, done=i < n and i != view.missed, dull=view.off)
        if i > n and i >= len(axis.opening) and (i-len(axis.opening)) % len(axis.loop) == 0:
            paint_words_small(painter, '循环', rect, height)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(DULL if view.off else COLORS.get(axis.slot(n), '#FFFFFF')))
    wing, tip = height*.085, (MIDDLE-BIG/2)*height-height*.012
    painter.drawPolygon(QPolygonF([QPointF(middle-wing, tip-wing), QPointF(middle+wing, tip-wing), QPointF(middle, tip)]))
    if view.off:
        paint_words(painter, view.words, middle, height, tone)
        return
    action = how(axis.at(n), axis.team, holding=axis.holding(n))
    right = paint_words(painter, action+(' · 还没亮，先普攻' if view.waiting else ''), middle, height, '#FFFFFF')
    note, note_color = axis.at(n).note, '#FFD479'
    if view.words:
        gap = height*.06
        if right+gap+_words_room(view.words, height) <= width:
            paint_words(painter, view.words, right+gap, height, tone, centred=False)
        elif not note:
            note, note_color = view.words, tone
        else:
            note, note_color = f'{view.words} · {note}', tone
    if note:
        painter.save()
        painter.translate(0, NOTE_LINE*height)
        paint_words(painter, note, middle, height, note_color, limit=width)
        painter.restore()


def paint_words_small(painter, words, rect, height):
    """小格子头顶的小字。"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont
    font = QFont('Microsoft YaHei UI')
    font.setPixelSize(max(7, round(height*.12)))
    painter.setFont(font)
    painter.setPen(QColor('#C9D2E0'))
    painter.drawText(QRectF(rect.left(), rect.top()-height*.16, rect.width(), height*.15),
                     int(Qt.AlignmentFlag.AlignCenter), words)


def short(name):
    """格子里放得下的名字。"""
    return name if len(name) <= 4 else name[:3]+'…'


def _build_widget(hwnd_of_game):
    import win32con
    import win32gui
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtGui import QPainter
    from PySide6.QtWidgets import QWidget

    class AxisOverlay(QWidget):
        def __init__(self):
            super().__init__(None, Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool
                             | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowTransparentForInput
                             | Qt.WindowType.WindowDoesNotAcceptFocus | Qt.WindowType.NoDropShadowWindowHint)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.setWindowTitle('ok-sp 打轴提示')
            self.seen, self.rect_now, self.checked = None, None, 0.
            self.moved, self.old = 0., None  # 最近一次换步的时刻，和换步前各格的位置
            self.timer = QTimer(self)
            self.timer.setTimerType(Qt.TimerType.PreciseTimer)
            self.timer.timeout.connect(self.follow)
            self.timer.start(100)

        def follow(self):
            try:
                seen = current()
                now = time.monotonic()
                if seen is None:
                    self._away()
                    return
                if now-self.checked >= .25 or not self.isVisible():
                    self.checked = now
                    place = self._place()
                    if place is None:
                        self._away()
                        return
                    self._put(place)
                if self.timer.interval() != 16:
                    self.timer.start(16)
                before, self.seen = self.seen, seen
                if before is None or before.axis is not seen.axis:
                    self.moved = 0.
                elif before.n != seen.n:
                    self.moved = now
                    self.old = places(before.axis, before.n, self.strip_height(), before.missed)
                if seen != before or now-self.moved <= SLIDE+.05 or seen.wrong is not None and now-seen.wrong <= RED+.05:
                    self.update()
            except Exception:
                self.timer.stop()
                self.hide()

        def _away(self):
            self.seen = None
            if self.isVisible():
                self.hide()
                self.rect_now = None
            if self.timer.interval() != 100:
                self.timer.start(100)

        def _put(self, place):
            if not self.isVisible():
                self.show()
            hwnd = int(self.winId())
            if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):  # 同日志小窗：被一起最小化时重建
                self.hide()
                win32gui.ShowWindow(hwnd, win32con.SW_SHOWNOACTIVATE)
                self.setWindowState(Qt.WindowState.WindowNoState)
                self.show()
                self.rect_now = None
            if place != self.rect_now or win32gui.GetWindowRect(hwnd) != place:
                x, y, r, b = place
                win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, x, y, r-x, b-y,
                                      win32con.SWP_NOACTIVATE | win32con.SWP_NOOWNERZORDER)
                self.rect_now = place

        def _place(self):
            """屏幕物理像素位置：首领血条和倒计时下面，现在这步在正中。游戏没开、最小化或被别的窗口盖住时不显示。"""
            game = hwnd_of_game()
            if not game or not win32gui.IsWindow(game) or win32gui.IsIconic(game) or not win32gui.IsWindowVisible(game):
                return None
            _, _, w, h = win32gui.GetClientRect(game)
            if not supported_size((w, h)):
                return None
            x, y = win32gui.ClientToScreen(game, (0, 0))
            wide, high = round(w*.44), round(w*.0625)
            left, top = x+w//2-round((HERE+BIG/2)*high), y+round(h*.199)
            spot = win32gui.GetAncestor(win32gui.WindowFromPoint((left+wide//2, top+high//2)), win32con.GA_ROOT)
            return (left, top, left+wide, top+high+round(high*NOTE_LINE)) if spot == game else None

        def strip_height(self):
            return round(self.height()/(1+NOTE_LINE))

        def paintEvent(self, _event):
            if self.seen is not None:
                painter = QPainter(self)
                painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
                now = time.monotonic()
                paint_strip(painter, self.width(), self.strip_height(), self.seen, now, self.old, (now-self.moved)/SLIDE)
                painter.end()

    return AxisOverlay()


_widget = None


def install():
    """主窗口显示后在 Qt 主线程调用一次。"""
    global _widget
    if _widget is None:
        from ok import og

        def game():
            window = getattr(getattr(og, 'device_manager', None), 'hwnd_window', None)
            return getattr(window, 'hwnd', 0)
        _widget = _build_widget(game)
    return _widget
