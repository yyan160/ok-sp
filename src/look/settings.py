"""设置页：左边的亮块滑到点的那一行，右边的内容也滑到那一段。"""
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSizeF, Qt
from PySide6.QtGui import QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from ok.ui.qt.kit import theme
from src.look import glass, style
from src.look.controls import LEFT, Ink, blend, font, short, solid, tone
from src.look.motion import LEAD, LIGHT, OUT, POP, TRAIL, Spring, animations, clock, cut
from src.look.melt import Strips
from src.look.shell import SMOOTH, restore, spread, watch


class Mark:
    """竖着一列里选中的亮块。和左边的导航一样用两根弹簧，走在前面的一边快、后面的一边慢。"""

    def __init__(self, update):
        self.top, self.bottom = (Spring(0, LEAD, .05, [update]) for _ in 'ab')

    def aim(self, spot):
        down = spot.top() > self.top.to
        self.top.aim(spot.top(), TRAIL if down else LEAD)
        self.bottom.aim(spot.bottom(), LEAD if down else TRAIL)

    def rect(self, spot):
        """现在在哪。没在动时照着选中的那一行 spot 放，排版变了也对得上。"""
        if self.top not in clock.moving and self.bottom not in clock.moving:
            self.top.x, self.bottom.x = self.top.to, self.bottom.to = spot.top(), spot.bottom()
        elif (self.top.to, self.bottom.to) != (spot.top(), spot.bottom()):
            self.aim(spot)
        long = self.bottom.x - self.top.x
        thin = min(5., abs(long - spot.height()) * .05)
        return QRectF(spot.left() + thin / 2, self.top.x, spot.width() - thin, max(8., long))


class Rail:
    """左边那一列。亮块画在页面上、垫在几行字底下；按下、水波和字色都和窗口最左边的导航一样。"""

    def __init__(self, page):
        self.page, self.items, self.reel = page, page.anchors, Reel(page.scroll)
        self.now, self.under, self.ring = page.anchor_group.checkedButton(), None, False
        self.lit = Mark(self.update)
        self.hover = {item: Spring(0, LIGHT, .004, [item.update]) for item in self.items}
        self.size = {item: Spring(1, POP, .0005, [item.update]) for item in self.items}
        self.ink = {item: Ink(page, self.update) for item in self.items}
        self.eyes = {item: watch(item, self.event) for item in self.items}
        for item in self.items:
            item.rail = self
        page.anchor_group.buttonToggled.connect(self.follow)

    def update(self):
        self.page.update(self.now.parentWidget().geometry())

    def box(self, item):
        return QRectF(QPointF(item.mapTo(self.page, QPoint())), QSizeF(item.size()))

    def mark(self):
        """亮块现在的位置和圆角。"""
        mark = self.lit.rect(self.box(self.now))
        return mark, min(17., mark.height() / 2)

    def follow(self, item, on):
        if not on or item is self.now:
            return
        self.now = item
        if self.page.isVisible():
            self.lit.aim(self.box(item))
        self.update()

    def go(self, widget):
        """滑到这一段。页面滚不了那么远时，亮块也留在点的那一行。"""
        item = next((item for item in self.items if item.target is widget), None)
        if item is not None:
            item.setChecked(True)
        self.reel.go(widget.y() - 8)

    def point(self, item):
        if item is not self.under:
            for which in (self.under, item):
                if which is not None:
                    self.hover[which].aim(which is item)
            self.under = item

    def event(self, item, event):
        kind = event.type()
        if kind == QEvent.Enter:
            self.point(item)
        elif kind == QEvent.Leave:
            self.point(None)
        elif kind == QEvent.MouseMove:  # 按着滑过别的行，指到哪一行哪一行亮
            under = self.page.childAt(item.mapTo(self.page, event.position().toPoint()))
            self.point(under if under in self.hover else None)
        elif kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick) and event.button() == Qt.LeftButton:
            box = self.box(item)
            self.size[item].aim(.96, OUT)
            self.ink[item].start(box.topLeft() + event.position(), box)
        elif kind == QEvent.MouseButtonRelease:
            self.size[item].aim(1, POP)
            self.ink[item].end()
        elif kind == QEvent.FocusIn:
            self.ring = event.reason() in (Qt.TabFocusReason, Qt.BacktabFocusReason)
        elif kind == QEvent.KeyPress and event.key() in (Qt.Key_Up, Qt.Key_Down):
            step = 1 if event.key() == Qt.Key_Down else -1
            to = self.items[(self.items.index(self.now) + step) % len(self.items)]
            to.setFocus(Qt.TabFocusReason)
            to.click()
            return True

    def draw(self):
        mark, r = self.mark()
        with QPainter(self.page) as p:
            p.setRenderHints(SMOOTH)
            solid(p, mark, r, tone('tile'))
            for ink in self.ink.values():
                if ink.drops:
                    ink.draw(p, glass.shape(ink.drops[-1][4], 17), tone('text'))

    def entry(self, item):
        """一行字：亮块盖到的地方是一种颜色，外面是另一种。"""
        box, (mark, r) = self.box(item), self.mark()
        rect, lit = QRectF(item.rect()), glass.shape(mark.translated(-box.topLeft()), r)
        dim = QPainterPath()
        dim.addRect(rect)
        dim, k = dim.subtracted(lit), self.size[item].x
        with QPainter(item) as p:
            p.setRenderHints(SMOOTH)
            for path, color, weight in ((dim, blend(tone('text_secondary'), tone('text'), self.hover[item].x), 400),
                                        (lit, tone('text'), 600)):
                p.save()
                p.setClipPath(path)
                p.translate(rect.center())
                p.scale(k, k)
                p.translate(-rect.center())
                p.setFont(font(13, weight))
                p.setPen(color)
                p.drawText(rect.adjusted(16, 0, -16, 0), LEFT, short(item.text(), 13, weight, rect.width() - 32))
                p.restore()
            if self.ring and item.hasFocus():
                p.setPen(QPen(tone('track_on'), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 16, 16)


class Reel(QWidget):
    """滑动时盖在内容上的一层：内容一条一条照下来，之后只挪照片，不用每一帧重画整页，缩放 175% 时字和边线也不会跟着抖。
    底下真的内容一起走，点到的就是看到的；半路上自己去滚，就停在那里交给手。"""
    FEEL = .50, .92

    def __init__(self, area):
        super().__init__(area.viewport())
        self.area, self.bar = area, area.verticalScrollBar()
        self.y, self.strips, self.own = Spring(0, self.FEEL, .2, [self.step]), None, False
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.hide()
        self.bar.valueChanged.connect(self.moved)
        theme.changed.connect(self.finish)
        area.viewport().installEventFilter(self)

    def go(self, to):
        """滑到这个位置。已经在滑的，从当时的位置和速度接着走。"""
        view, to = self.parentWidget(), int(cut(to, 0, self.bar.maximum()))
        if not view.isVisible() or not hasattr(self.window(), 'look_paint') or clock.still or not animations():
            return self.put(to)
        if self.isHidden():
            self.y.x, self.y.v, self.strips = float(self.bar.value()), 0., Strips(self.area.widget(), to)
        self.y.aim(to)
        if self.y in clock.moving:
            self.setGeometry(view.rect())
            self.strips.take(self.y.x, self.y.x + self.height())
            self.show()
            self.raise_()

    def put(self, value):
        self.own = True
        self.bar.setValue(round(value))
        self.own = False

    def step(self):
        self.put(self.y.x)
        if self.y in clock.moving:
            self.strips.take(self.y.x, self.y.x + self.height())
            self.update()
        else:
            self.stop()

    def moved(self, _):
        if not self.own:
            self.stop()

    def finish(self):
        if self.y in clock.moving:
            self.put(self.y.to)
            self.stop()

    def stop(self):
        clock.moving.pop(self.y, None)
        self.strips = None
        self.hide()

    def hideEvent(self, _):
        self.finish()

    def eventFilter(self, _, event):
        if event.type() == QEvent.Resize:
            self.finish()
        return False

    def paintEvent(self, _):
        win, d = self.window(), self.devicePixelRatioF()
        with QPainter(self) as p:
            at = self.mapTo(win, QPoint())
            p.translate(-at)
            win.look_paint(p)
            p.translate(at)
            base = self.strips.base
            self.strips.draw(p, round((base - self.y.x) * d) / d - base)  # 离终点总是整像素，字才不糊


# ---- 换框架的这几处 ----

def dress(page):
    if page.anchors:
        rail = page.rail = Rail(page)

        def undo():
            rail.reel.finish()
            rail.reel.deleteLater()
            page.anchor_group.buttonToggled.disconnect(rail.follow)
            for item, eye in rail.eyes.items():
                item.removeEventFilter(eye)
                del item.rail
            del page.rail

        restore(page, undo)


def page_paint(original):
    def paint(page, event):
        original(page, event)
        if 'rail' in vars(page):
            page.rail.draw()
    return paint


def entry_paint(original):
    def paint(item, event):
        item.rail.entry(item) if 'rail' in vars(item) else original(item, event)
    return paint


def scroll_to(original):
    def run(page, widget):
        page.rail.go(widget) if 'rail' in vars(page) else original(page, widget)
    return run


def follow(original):
    """自己滚到哪一段，亮块就跟到哪一行。点了滑过去的时候不算，那次听点的那一行。"""
    def run(page, value):
        if 'rail' in vars(page) and page.rail.reel.own:
            return
        original(page, value)
        if page.anchors and value < page.anchors[0].target.y() - 24:
            page.anchors[0].setChecked(True)  # 框架滚回最上面时不会再选第一行
    return run


def recolor(original):
    """「浅色」「深色」也像右上角的「外观」那样，从点的地方铺开。"""
    def run(page, key):
        from ok.ui.qt.common.config import cfg
        win, tabs = page.window(), page.theme_tabs
        if key == cfg.theme_mode or not hasattr(win, 'look_paint'):
            return original(page, key)
        change = (lambda: original(page, key)) if key == 'auto' else lambda: style.choose(glass.state['set'], key == 'dark')
        spread(win, change, tabs.mapTo(win, tabs.item(key).geometry().center()))
    return run


def patches():
    from ok.ui.qt.settings.settings_page import AnchorItem, SettingsPage
    change = [(SettingsPage, 'paintEvent', page_paint), (AnchorItem, 'paintEvent', entry_paint),
              (SettingsPage, 'scroll_to', scroll_to), (SettingsPage, '_sync_anchor', follow),
              (SettingsPage, '_set_theme', recolor)]
    return change, [(SettingsPage, '__init__', dress)]
