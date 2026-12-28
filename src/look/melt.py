"""页面里的内容换掉、多出来、收回去时的过渡。真的内容马上就位、随时能用，动的只是盖在上面的照片。"""
from math import floor

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QPainter, QPixmap, QRegion
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget
from shiboken6 import isValid

from ok.ui.qt.kit import theme
from src.look.motion import LIGHT, Spring, animations, clock, cut, mix

FOLD, END = (.42, 1.), '底'
_inside = []  # 一次改动里套着另一次时，只做最外面那次的过渡


def seen(widget):
    """看得见、不在换页的当口、系统没关动画。"""
    return (hasattr(widget.window(), 'look_paint') and widget.isVisible() and widget.updatesEnabled()
            and not clock.still and animations())


def alone(change):
    _inside.append(change)
    try:
        return change()
    finally:
        _inside.pop()


class Strips:
    """一长条内容分成几条照，用到哪条照哪条；照片一直贴着 base 往上往下排，挪的时候落在整像素上。"""
    HIGH = 160

    def __init__(self, body, base):
        self.body, self.base, self.all = body, base, {}

    def take(self, top, bottom):
        """这一段要用到的先照好，走远了的扔掉。"""
        used = self.add(top, bottom)
        self.all = {k: self.all[k] for k in used}

    def add(self, top, bottom):
        """展开时留住照过的那几条，折返时控件已经收起，不能再照。"""
        first, last = (floor((y - self.base) / self.HIGH) for y in (top, bottom))
        used = range(first, last + 1)
        for k in used:
            if k not in self.all:
                self.all[k] = shoot(self.body, QRect(0, self.base + k * self.HIGH, self.body.width(), self.HIGH))
        return used

    def draw(self, p, y):
        """y 是内容最上面画在哪。"""
        for k, image in self.all.items():
            p.drawPixmap(QPointF(0, y + self.base + k * self.HIGH), image)


def shoot(body, rect):
    """把控件的这一块连同里面的东西照下来，透明底；超出它的地方空着。"""
    d = body.devicePixelRatioF()
    image = QPixmap(rect.size() * d)
    image.setDevicePixelRatio(d)
    image.fill(Qt.transparent)
    part = rect & body.rect()
    if not part.isEmpty():
        body.render(image, part.topLeft() - rect.topLeft(), QRegion(part), QWidget.DrawChildren)
    return image


class Film(QWidget):
    """盖着的一层。鼠标直接穿过去；换页、换颜色就撤掉。"""

    def __init__(self, parent, rect, feel, start):
        super().__init__(parent)
        self.s = Spring(start, feel, .004, [self.step])
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setGeometry(rect)
        theme.changed.connect(self.stop)
        parent.installEventFilter(self)
        self.show()
        self.raise_()

    def eventFilter(self, _, event):
        if event.type() == QEvent.Hide:
            self.stop()
        return False

    def step(self):
        self.update() if self.s in clock.moving else self.stop()

    def stop(self, *_):
        clock.moving.pop(self.s, None)
        self.s.heard = []
        self.parentWidget().removeEventFilter(self)
        self.hide()
        self.deleteLater()


class Melt(Film):
    """原来的样子盖在新的上面，很快淡掉。"""

    def __init__(self, widget, before):
        super().__init__(widget.parentWidget(), widget.geometry(), LIGHT, 1)
        self.before, self.widget = before, widget
        widget.melting = self
        self.s.aim(0)

    def stop(self, *_):
        if vars(self.widget).get('melting') is self:
            del self.widget.melting
        super().stop()

    def paintEvent(self, _):
        with QPainter(self) as p:
            p.setOpacity(cut(self.s.x))
            p.drawPixmap(0, 0, self.before)


def melt(widgets, change):
    """换内容：旧的淡掉，底下已经是新的。"""
    if _inside:
        return change()
    shown = [w for w in widgets if seen(w)]
    before = [w.window().grab(QRect(w.mapTo(w.window(), QPoint()), w.size())) for w in shown]
    for widget in widgets:  # 连点时照片里已经有上一次的画面
        if film := vars(widget).get('melting'):
            film.stop()
    result = alone(change) if shown else change()
    for widget, picture in zip(shown, before):
        if isValid(widget) and widget.isVisible():
            Melt(widget, picture)
    return result


class Fold(Film):
    """一张卡片里多了几行或少了几行：下面的滑开或合拢，露出多出来的，盖住少掉的。
    两边都有东西的地方是换了内容，旧的淡成新的。"""

    def __init__(self, area, runs, keys, old, at):
        was, now, long, _ = runs[0]
        if was != now:  # 整页都在挪，开关也在照片里：让它先到位再照
            for switch in area.widget().findChildren(QAbstractButton):
                slide = getattr(switch, 'slide', None)
                if slide in clock.moving:
                    slide.jump(slide.to)
        self.runs, self.old, self.new = runs, old, Strips(area.widget(), area.verticalScrollBar().value())
        top = now + long if was == now else 0
        view = area.viewport()
        super().__init__(view, view.rect().adjusted(0, max(0, round(top)), 0, 0), FOLD, 0)
        self.area, self.bar, self.keys = area, area.verticalScrollBar(), keys
        self.at, self.to = at, self.bar.value()
        self.size_before = area.size()
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.bar.valueChanged.connect(self.stop)
        area.slip = self
        self.s.aim(1)
        self.film()

    def eventFilter(self, view, event):
        if event.type() == QEvent.Resize:
            if self.area.size() != self.size_before:
                self.stop()
            else:  # 刚出现或消失的滚动条
                self.resize(view.width(), self.height())
                if self.s.to:
                    self.new.all.clear()
                    self.film()
        return super().eventFilter(view, event)

    def turn(self):
        self.keys.reverse()
        self.bar.valueChanged.disconnect(self.stop)
        self.bar.setValue(self.at if self.s.to else self.to)
        self.bar.valueChanged.connect(self.stop)
        self.s.aim(0 if self.s.to else 1)

    def stop(self, *_):
        if vars(self.area).get('slip') is self:
            del self.area.slip
        super().stop()

    def paintEvent(self, _):
        win = self.window()
        with QPainter(self) as p:
            at = self.mapTo(win, QPoint())
            p.translate(-at)
            win.look_paint(p)
            p.translate(at.x(), at.y() - self.y())  # 往下按滚动区的坐标画
            self.draw(p)

    def step(self):
        if self.s in clock.moving:
            self.film()
        super().step()

    def film(self):
        """这一帧要画的几块：照片、画在哪、露出哪一截、多浓。新的照片按滚动内容的坐标，旧的按原来看到的样子。"""
        x, d, low, foot, self.pieces = self.s.x, self.devicePixelRatioF(), 0., self.y() + self.height(), []

        def piece(image, y, top, bottom, strength=1.):
            top, bottom = max(top, self.y()), min(bottom, foot)
            if bottom > top and strength > 0:
                self.pieces.append((image, y, top, bottom, strength))
                if image is self.new:
                    self.new.add(top - y, bottom - y)

        for i, (was, now, long, key) in enumerate(self.runs):
            top = now + round((mix(was, now, x) - now) * d) / d
            if i:
                a, b, high, _ = self.runs[i - 1]
                gone, come = (gap if gap > 2 else 0 for gap in (was - a - high, now - b - high))  # 卡片的边线不算
                # 卡片最底下的那条边跟着走，里面的几行只挪一点点
                stuck = key == END and not (gone and come)
                slip = 0 if gone and come else min(36, max(gone, come) * .25)
                if gone and self.old is not None:
                    piece(self.old, top - was if stuck else low - a - high - slip * x, low, top, 1 - 1.6 * x if come else 1)
                if come:
                    y = top - now if stuck else low - b - high - slip * (1 - x)
                    piece(self.new, y - self.to, low, top, 1.6 * x - .6 if gone else 1)
            piece(self.new, top - now - self.to, top if i else 0, foot if i == len(self.runs) - 1 else top + long)
            low = top + long

    def draw(self, p):
        for image, y, top, bottom, strength in self.pieces:
            p.setOpacity(cut(strength))
            p.setClipRect(QRectF(0, top, self.width(), bottom - top))
            image.draw(p, y) if image is self.new else p.drawPixmap(QPointF(0, y), image)


def runs(old, new):
    """前后都有、高矮没变的几块，挨着一起挪的并成一段：[原来的顶, 现在的顶, 多高, 开头那块的名字]。"""
    was, out, joined = {key: (top, bottom) for key, top, bottom in old}, [], False
    for key, top, bottom in new:
        before = was.get(key)
        if before is None or before[1] - before[0] != bottom - top:
            joined = False
        elif joined and before[0] - out[-1][0] == top - out[-1][1]:
            out[-1][2] = bottom - out[-1][1]
        else:
            out.append([before[0], top, bottom - top, key])
            joined = True
    return out


def unfold(area, parts, change, *, removing=True):
    """按名字找到前后都在的几行，挪开它们，露出新行。再次点回去就让原来的弹簧折返。"""
    view, body, bar = area.viewport(), area.widget(), area.verticalScrollBar()
    if _inside:
        return change()
    slip = vars(area).get('slip')
    if not seen(view):
        if slip:
            slip.stop()
        return change()
    old, at = [('', 0, 0), *parts()], bar.value()
    before = view.grab() if slip else None
    if not slip and removing:
        before = shoot(body, view.rect().translated(0, at))
    alone(change)
    for _ in range(12):  # 子控件的高度变化要一层层传到滚动区
        QApplication.sendPostedEvents(None, QEvent.LayoutRequest)
    new, to = [('', 0, 0), *parts()], bar.value()
    if old == new and at == to:
        return
    keys = [[key for key, _, _ in some] for some in (old, new)]
    slip = vars(area).get('slip')
    if slip:
        if keys[::-1] == slip.keys:
            return slip.turn()
        slip.stop()
        Melt(view, before)
        return
    made = [[a - at, b - to, long, key] for a, b, long, key in runs(old, new)]
    if len(made) > 1 or made[0][0] != made[0][1]:
        Fold(area, made, keys, before, at)
