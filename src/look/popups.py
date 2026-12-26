"""弹出来的东西怎么动：连接面板、任务说明、对话框从点的地方长出来，再收回去；上边的提示条落下来，淡出去。

真的那个控件一开始就在最后的位置上，鼠标键盘马上能用。动的时候它先看不见，由替身照着它的样子画，停稳了再换回来。
"""
from time import perf_counter

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QRegion, QTransform
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QMenu, QScrollArea,
                               QVBoxLayout, QWidget)
from shiboken6 import isValid

from ok.ui.qt.kit import Button, Label, theme
from ok.ui.qt.kit.popover import Popover
from ok.ui.qt.kit.theme import set_style_property
from src.look import glass
from src.look.controls import VEIL, Ink, Menu, tone
from src.look.motion import CLOSE, LIGHT, OUT, PAGE, WINDOW, Spring, animations, clock, cut, mix

SMOOTH = QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform
LATE = (.40, 1.)


def unseen(widget, on):
    """先看不见，但是还在原处，还能点。"""
    if not on:
        widget.setGraphicsEffect(None)
    elif widget.graphicsEffect() is None:
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(0)
        widget.setGraphicsEffect(effect)


def growing(win, me):
    """除了 me，窗口里还有没有别的弹出来的东西正在动：小菜单、小窗和这里的几种都有 grow。"""
    return any(getattr(child, 'grow', None) in clock.moving for child in win.children() if child is not me)


def photo(widget):
    """透明底的照片，看不见的也拍得到。"""
    effect, d = widget.graphicsEffect(), widget.devicePixelRatioF()
    if effect:
        effect.setEnabled(False)
    image = QPixmap(widget.size() * d)
    image.setDevicePixelRatio(d)
    image.fill(Qt.transparent)
    widget.render(image, QPoint(), QRegion(), QWidget.DrawChildren)
    if effect:
        effect.setEnabled(True)
    return image


def pieces(card):
    """卡片里的一块块东西各自在哪里，从上到下；一组选项按里面的每一张算。"""
    image, d = photo(card), card.devicePixelRatioF()
    found = [each for child in card.children() if isinstance(child, QWidget) and child.isVisibleTo(card)
             for each in getattr(child, 'cards', None) or (child,)]
    boxes = {each: QRectF(QRect(each.mapTo(card, QPoint()), each.size())) for each in found}
    return {each: (box, image, QRectF(box.topLeft() * d, box.size() * d))
            for each, box in sorted(boxes.items(), key=lambda item: item[1].y())}


class Part:
    """替身身上的一块：照片，自己的高低和浓淡。late 的等别人让开了才浮出来。"""
    __slots__ = 'box', 'image', 'source', 'y', 'seen', 'late'

    def __init__(self, y, seen, late, heard):
        self.y, self.seen, self.late = Spring(y, PAGE, .05, heard), Spring(seen, LIGHT, .004, heard), late

    def shade(self):
        return cut((self.seen.x - .45) / .55) if self.late else cut(self.seen.x)


class Twin(QWidget):
    """替身。底下垫一张照片，动的时候底下的东西不用陪着重画；鼠标直接穿过去。"""

    def __init__(self, win):
        super().__init__(win)
        self.win, self.on, self.moving = win, False, False
        self.parts, self.back = {}, None
        self.grow = Spring(0, WINDOW, .002, [self.follow])
        self.place = [Spring(0, PAGE, .05, [self.follow]) for _ in 'xywh']
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_NoSystemBackground)
        self.hide()

    def others(self):
        """压着同一块地方、也在动的别的替身。"""
        return [twin for twin in self.win.findChildren(Twin, options=Qt.FindDirectChildrenOnly)
                if twin is not self and twin.moving and twin.geometry().intersects(self.geometry())]

    def shoot(self, area):
        """area 往外凑到 4 的倍数：放大 125%～175% 时边界也落在整像素上，不会多出一条缝。"""
        left, top = area.left() // 4 * 4, area.top() // 4 * 4
        right, bottom = -(-(area.right() + 1) // 4) * 4, -(-(area.bottom() + 1) // 4) * 4
        self.hide()
        self.setGeometry(QRect(left, top, right - left, bottom - top).intersected(self.win.rect()))
        self.back = self.win.grab(self.geometry())
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        for twin in self.others():
            twin.live()  # 两张照片叠着，会把对方停在半路

    def live(self, *_):
        """不垫照片了，底下照实画。"""
        self.back = None
        self.setAttribute(Qt.WA_OpaquePaintEvent, False)
        self.update()

    def busy(self):
        """底下正在换页、换任务，或者别的弹出来的东西还在动：拍下来会停在半路。"""
        page = getattr(self.win.stack.currentWidget(), 'desk', None)
        return bool(getattr(self.win.stack, 'flow', None) or page and page.stage.isVisible() or growing(self.win, self))

    def look(self, found, drop=0):
        """换成现在的样子：原来就有的从眼下的位置滑过去，新来的淡进来，没了的淡出去。"""
        first = not self.parts and not drop
        for key, (box, image, source) in found.items():
            part = self.parts.get(key)
            if part is None:
                part = self.parts[key] = Part(box.y() - drop, first, not first and not drop, [self.follow])
            part.box, part.image, part.source = box, image, source
            part.y.aim(box.y())
            part.seen.aim(1, LATE if part.late else LIGHT)
        for key in self.parts.keys() - found.keys():
            part = self.parts[key]
            if part.seen.to:
                part.seen.aim(0, OUT)
                part.y.aim(part.y.to - drop)

    def seat(self, rect, now):
        for spring, to in zip(self.place, rect.getRect()):
            spring.jump(to) if now else spring.aim(to)

    def springs(self):
        return self.grow, *self.place, *(s for part in self.parts.values() for s in (part.y, part.seen))

    def follow(self):
        if self.isHidden():
            return
        if not self.on and self.grow.x < .012:
            return self.done()
        if self.on and self.moving and not any(s in clock.moving for s in self.springs()):
            self.moving = False
            self.parts = {key: part for key, part in self.parts.items() if part.seen.to}
            self.live()
            return self.rest()
        self.update()

    def finish(self):
        """不等了，直接到位。"""
        for spring in self.springs():
            clock.moving.pop(spring, None)
            spring.x, spring.v = spring.to, 0.
        self.follow()

    def begin(self):
        p = QPainter(self)
        p.setRenderHints(SMOOTH)
        if self.back is not None:
            p.drawPixmap(0, 0, self.back)
        p.translate(-self.pos())
        return p, self.devicePixelRatioF()

    @staticmethod
    def put(p, d, part, at, seen):
        if seen > .004:
            p.setOpacity(seen)
            p.drawPixmap(QPointF(round(at.x() * d) / d, round(at.y() * d) / d), part.image, part.source)


class Card(Twin):
    """长成一张卡片的：grow 是长了多少，place 是长成以后占哪里，source() 是从哪里来。"""
    ROUND, lean = 26, (.5, .5)

    def shape(self, d):
        x, a, b = self.grow.x, self.source(), QRectF(*(s.x for s in self.place))
        rect = QRectF(*(round(mix(p, q, x) * d) / d for p, q in zip(a.getRect(), b.getRect())))
        return rect, max(1, int(min(self.ROUND, rect.width() / 2, rect.height() / 2))), b

    def words(self, p, d, rect, b):
        """内容跟着卡片浮出来，下面的比上面的晚一点点。"""
        x, (across, down) = self.grow.x, self.lean
        p.setClipRect(rect.adjusted(8, 8, -8, -8), Qt.IntersectClip)  # 往里 8 像素，碰不到圆角
        at = rect.topLeft() + QPointF((rect.width() - b.width()) * across, (rect.height() - b.height()) * down)
        for i, part in enumerate(self.parts.values()):
            i = min(i, 10)
            self.put(p, d, part, at + QPointF(part.box.x(), part.y.x - (1 - cut(x)) * (10 + 3 * i)),
                     cut((x - .26 - .02 * i) * 2.4) * part.shade())


class Bed(Card):
    """连接面板、任务说明：从按钮底下钻出来，停稳以后留在底下当玻璃。按钮那一块一直空着，它的水波和箭头照常动。"""
    EDGE = 56

    def __init__(self, card):
        super().__init__(card.window())
        self.card, self.pane, self.size_ = card, None, None
        self.grow.heard += getattr(card, 'heard', [])
        self.wait = QTimer(self, singleShot=True, interval=120)
        self.wait.timeout.connect(self.again)
        for target in (self.win, card):
            target.installEventFilter(self)
        self.win.stack.currentChanged.connect(self.live)
        theme.changed.connect(self.wait.start)

    def anchor(self):
        a = self.card._anchor
        return QRectF(QRect(a.mapTo(self.win, QPoint()), a.size()))

    def source(self):
        a, h = self.anchor(), self.anchor().height()
        return QRectF(a.x() + h * .3, a.y() + h * .4 * (1 - self.lean[1]), a.width() - h * .6, h * .6)

    def goal(self):
        return QRectF(*(s.to for s in self.place))

    def apart(self):
        """要不要给按钮留空：它还在，长成以后也没有压住它（窗口太矮时会压住）。"""
        return self.card._anchor.isVisible() and not self.goal().intersects(self.anchor())

    def open(self):
        """面板已经放好了，从按钮里长出来；正收着的就从眼下折返。"""
        card, now, a, goal = self.card, self.isHidden(), self.anchor(), self.card.geometry()
        self.lean = float(a.center().x() > goal.center().x()), float(goal.y() < a.y())
        set_style_property(card, 'glass', True)
        card._anchor.installEventFilter(self)
        self.on, self.moving, self.size_ = True, True, self.win.size()
        unseen(card, True)
        self.seat(goal, now)
        if now:
            self.take()
        self.appear()
        self.grow.aim(1, WINDOW)

    def room(self):
        now, e = QRectF(*(s.x for s in self.place)), self.EDGE
        return self.anchor().united(self.goal()).united(now).toAlignedRect().adjusted(-e, -e, e, e)

    def take(self):
        """底下现在的样子，一张垫着，一张抹成毛玻璃。"""
        self.shoot(self.room())
        area, d, shot = QRectF(self.geometry()), self.win.devicePixelRatioF(), self.back

        def under(p):
            p.fillRect(area.adjusted(-60, -60, 60, 60), QColor(glass.FLAT[glass.dark()]))
            p.drawPixmap(area.topLeft(), shot)

        image, source = glass.frost(under, area, d)
        pane = QImage(shot.size(), QImage.Format_RGB32)
        with QPainter(pane) as p:
            p.setRenderHints(SMOOTH)
            p.drawImage(QRectF(pane.rect()), image, source)
            p.fillRect(pane.rect(), QColor(*VEIL[glass.state['set'], glass.dark()]))
        self.pane = QBrush(pane)
        self.pane.setTransform(QTransform.fromTranslate(area.x(), area.y()).scale(1 / d, 1 / d))
        if self.busy():
            self.live()

    def appear(self):
        self.look(pieces(self.card))
        self.show()
        self.stackUnder(self.card)
        a = self.anchor().translated(-QPointF(self.pos())).adjusted(2, 2, -2, -2)
        side, hole = round(a.height()), QRegion()
        if self.apart():
            hole += a.adjusted(side / 2, 0, -side / 2, 0).toRect()
            for x in (a.x(), a.right() - side):
                hole += QRegion(round(x), round(a.y()), side, side, QRegion.Ellipse)
        self.setMask(QRegion(self.rect()) - hole)

    def moved(self):
        """内容变高变矮，或者按钮挪了地方：跟着滑过去。"""
        goal = QRectF(self.card.geometry())
        if not self.on or not self.moving and self.goal() == goal:
            return
        fresh, self.moving = not self.moving, True
        unseen(self.card, True)
        self.seat(goal, False)
        if fresh or not QRectF(self.geometry()).contains(goal):
            self.take()
        self.appear()

    def shut(self):
        if self.on:
            fresh, self.on, self.moving = not self.moving, False, True
            if fresh:
                self.take()
                self.appear()
            self.grow.aim(0, CLOSE)

    def rest(self):
        self.clearMask()
        unseen(self.card, False)

    def done(self):
        self.hide()
        self.moving, self.parts, self.back, self.pane = False, {}, None, None
        unseen(self.card, False)

    def resized(self):
        """窗口变了大小：卡片马上跟过去，毛玻璃等停手了再重新铺。"""
        self.on, self.size_ = False, self.win.size()  # 这一下不用滑
        self.card.reposition()
        self.on = True
        self.seat(self.card.geometry(), True)
        self.finish()
        self.setGeometry(self.room())
        self.wait.start()

    def again(self):
        """窗口停手了，或者换了颜色：重新铺底。"""
        if self.on and not self.moving:
            unseen(self.card, True)
            self.take()
            self.live()
            self.show()
            unseen(self.card, False)

    def eventFilter(self, obj, event):
        kind, card = event.type(), self.card
        if not isValid(self.win):  # 整个窗口正在关掉
            return False
        if obj is self.win and kind == QEvent.Resize and self.isVisible():
            self.resized() if self.on else self.done()
        elif obj is card._anchor and kind == QEvent.Hide:
            self.clearMask()
            card.close_popover()
        elif not self.on or self.win.size() != self.size_:  # 窗口正在变大小：等它排好，上面那一支再跟过去
            return False
        elif obj is card and kind == QEvent.LayoutRequest or obj is card._anchor and kind in (QEvent.Move, QEvent.Resize):
            card.reposition()
        elif obj is card and kind == QEvent.Hide:
            now = QApplication.focusWidget()
            if now is not None and (now is card or card.isAncestorOf(now)):
                card._anchor.setFocus(Qt.OtherFocusReason)  # 不然 Qt 会把焦点交给下一个按钮，还给它画上圈
        return False

    def paintEvent(self, _):
        p, d = self.begin()
        with p:
            rect, r, b = self.shape(d)
            button, under = glass.shape(self.anchor(), self.anchor().height() / 2), self.moving and self.apart()
            if under and self.back is None:
                around = QPainterPath()
                around.addRect(QRectF(self.geometry()))
                p.setClipPath(around - button)
            p.setPen(Qt.NoPen)
            p.setBrush(self.pane)
            p.drawPath(glass.shape(rect, r))
            if not self.moving:
                return glass.plate(p, rect, 'window', d, radius=r)
            glass.moving(p, rect, 'window', d, r)
            p.save()
            self.words(p, d, rect, b)
            p.restore()
            if under and self.back is not None:  # 按钮一直在上面
                p.setClipPath(button)
                p.drawPixmap(self.pos(), self.back)


class Rise(Card):
    """对话框：从刚点的按钮长到正中，后面跟着暗下来。只在动的时候露面，停稳了就是真的那个。"""

    def __init__(self, dialog):
        super().__init__(dialog.parentWidget())
        self.panel, self.button = dialog.panel, pressed(self.win)
        self.shoot(self.win.rect())

    def source(self):
        button, goal = self.button, QRectF(*(s.x for s in self.place))
        if button and isValid(button[0]) and button[0].isVisible():
            return button[1].translated(QPointF(button[0].mapTo(self.win, QPoint())))
        w, h = goal.width() * .03, goal.height() * .03
        return goal.adjusted(w, h, -w, -h)

    def appear(self):
        self.moving = True
        self.seat(QRect(self.panel.mapTo(self.win, QPoint()), self.panel.size()), True)
        self.look(pieces(self.panel))
        self.show()
        self.raise_()

    def open(self):
        self.on = True
        self.appear()
        self.grow.aim(1, WINDOW)

    def shut(self):
        self.on = False
        if not self.moving:
            self.shoot(self.win.rect())
            self.appear()
        self.grow.aim(0, CLOSE)

    def rest(self):
        self.hide()
        self.parts = {}

    def done(self):
        self.hide()
        self.deleteLater()

    def paintEvent(self, _):
        p, d = self.begin()
        with p:
            x, (rect, r, b) = cut(self.grow.x), self.shape(d)
            p.setOpacity(x)
            p.fillRect(self.rect(), tone('scrim'))
            p.setOpacity(cut(x * (4 if self.button else 1.6)))
            p.setPen(QPen(tone('edge'), 1))
            p.setBrush(tone('surface_alt'))
            p.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), r, r)
            self.words(p, d, rect, b)


class Stack(Twin):
    """上边的提示条：新来的落下来，关掉的淡出去，剩下的滑上去补位。"""

    def __init__(self, host):
        super().__init__(host.window)
        self.goals, self.on = {}, True
        self.grow.x = self.grow.to = 1.
        self.win.stack.currentChanged.connect(self.live)

    def settle(self, toasts):
        """真的那几条已经排好了，从眼下的样子动过去。窗口变大变小时不动，直接到位。"""
        old, self.goals = self.goals, {toast: toast.geometry() for toast in toasts}
        if self.goals == old:
            return
        if not animations() or not self.win.isVisible() or self.win.isMinimized() or any(
                t in old and (g.x(), g.size()) != (old[t].x(), old[t].size()) for t, g in self.goals.items()):
            return self.finish()
        for toast in toasts:
            unseen(toast, True)
        area = QRect()
        for rect in (*self.goals.values(), *old.values()):
            area |= rect
        area = area.adjusted(-4, -24, 4, 4)
        if not self.moving or not self.geometry().contains(area.intersected(self.win.rect())):
            self.shoot(area)
            if self.busy():
                self.live()
        self.moving = True
        self.look({toast: (QRectF(rect), photo(toast), QRectF(QPointF(), rect.size() * toast.devicePixelRatioF()))
                   for toast, rect in self.goals.items()}, 18)
        self.show()
        self.raise_()

    def rest(self):
        self.hide()
        for toast in self.goals:
            if isValid(toast):
                unseen(toast, False)

    def paintEvent(self, _):
        p, d = self.begin()
        with p:
            for part in self.parts.values():
                self.put(p, d, part, QPointF(part.box.x(), part.y.x), cut(part.seen.x * 2))


class Help(Popover):
    """任务的说明，从「i」里长出来。文字和链接还是框架原来那一份，太长就滚动。"""
    WIDE = 440

    def __init__(self, parent):
        super().__init__(parent)
        self.title, self.text, self.area = Label('', 'subtitle'), Label(word_wrap=True), QScrollArea()
        self.text.setTextFormat(Qt.RichText)
        self.text.setOpenExternalLinks(True)
        self.text.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.text.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.area.setFrameShape(QFrame.NoFrame)
        self.area.setWidgetResizable(True)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.area.setWidget(self.text)
        self.text.setAutoFillBackground(False)
        shut = Button(icon='x', variant='subtle', size='small')
        shut.clicked.connect(self.close_popover)
        head = QHBoxLayout()
        head.addWidget(self.title, 1)
        head.addWidget(shut)
        body = QVBoxLayout(self)
        body.setContentsMargins(20, 14, 16, 18)
        body.setSpacing(8)
        body.addLayout(head)
        body.addWidget(self.area)

    def tell(self, task):
        from ok.ui.qt.tasks import tasks_page as base
        self.title.setText(base._app_tr(task.name))
        link = theme.palette().link().color().name()
        self.text.setText(f'<style>a {{ color: {link}; }}</style><div style="line-height: 145%">'
                          f'{base._instruction_html(task.instructions)}</div>')
        self.area.verticalScrollBar().setValue(0)

    def reposition(self):
        """右边和按钮对齐；文字多长就多高，窗口放不下的在里面滚。"""
        win, a, body = self.parentWidget(), self._anchor, self.layout()
        spot, edge = QRect(a.mapTo(win, QPoint()), a.size()), body.contentsMargins()
        top, chrome = spot.bottom() + 1 + self._gap, edge.top() + edge.bottom() + body.spacing() + 32
        text = self.text.heightForWidth(self.WIDE - edge.left() - edge.right() - 2)
        high = max(60, min(text, win.height() - top - chrome - 14))
        self.area.setFixedHeight(high)
        self.setGeometry(max(12, spot.right() + 1 - self.WIDE), top, self.WIDE, high + chrome)
        body.activate()
        moved(self)


# ---- 接到框架上 ----

def pressed(win):
    """刚才在这个窗口里按的是哪一块。程序自己弹的没有，就从正中浮出来。"""
    widget, rect, at = Ink.last
    if widget is not None and perf_counter() - at < 1.5 and isValid(widget) and widget.window() is win:
        return widget, rect


def ready(card):
    """鼠标移上来就先把面板备好，第一次点开不用等。"""
    if not hasattr(card, 'bed'):
        card.setParent(card.window())
        photo(card)
        card.bed = Bed(card)


def opened(card):
    try:
        if not hasattr(card, 'bed'):
            card.bed = Bed(card)
        card.bed.open()
    except Exception:  # 替身画不出来，真的那个照原来的样子亮出来，不能一直看不见
        set_style_property(card, 'glass', False)
        unseen(card, False)
        raise


def moved(card):
    if hasattr(card, 'bed'):
        card.bed.moved()


def closing(original):
    def close(card, *_):  # 直接接在关闭按钮上，会多带一个参数
        original(card)
        if hasattr(card, 'bed') and card.isHidden():
            quietly(card.bed.shut)
    return close


def own(original):
    """面板里的按钮打开的小菜单也算面板自己的，点它不收面板。"""
    def check(card, widget):
        return original(card, widget) or isinstance(widget, Menu) and card.isAncestorOf(widget.anchor)
    return check


def quietly(call, *args):
    """过渡做不成就算了，东西照样打开、照样关上。"""
    try:
        return call(*args)
    except Exception as error:
        from src.look import _log
        _log('弹出的过渡没有做成', error)


def opening(original):
    def show(dialog):
        win = dialog.parentWidget()
        if animations() and win.isVisible() and not win.isMinimized():
            dialog.twin = quietly(Rise, dialog)
        original(dialog)
        if dialog.__dict__.get('twin'):
            quietly(dialog.twin.open)
    return show


def finished(dialog):
    twin = dialog.__dict__.pop('twin', None)
    if twin and dialog.isHidden():
        twin.shut()


def fitted(dialog):
    """窗口变了大小，对话框自己已经重新居中。"""
    twin = dialog.__dict__.get('twin')
    if twin and twin.moving:
        twin.finish()


def stacked(host):
    if not hasattr(host, 'twin') and hasattr(host.window, 'stack'):
        host.twin = Stack(host)
    if hasattr(host, 'twin'):
        try:
            host.twin.settle(host.toasts)
        except Exception:
            for toast in host.toasts:
                unseen(toast, False)
            raise


def folders(card):
    """「打开文件夹」的小菜单换成从按钮里长出来的那种。"""
    old = card.findChild(QMenu)
    button, card.menu = old.parentWidget(), None

    def forget(*_):
        card.menu = None

    def show():
        if card.menu is not None and card.menu.opened:
            return card.menu.close()
        items = old.actions()
        card.menu = Menu(button, [item.text() for item in items], picked=lambda i: items[i].trigger())
        card.menu.destroyed.connect(forget)
        card.menu.popup()

    button.clicked.disconnect()
    button.clicked.connect(show)


def patches():
    from ok.ui.qt.kit.dialogs import Dialog
    from ok.ui.qt.kit.feedback import _ToastHost
    from ok.ui.qt.shell.connection import ConnectionPopover
    return [(Dialog, 'open', opening), (Popover, 'close_popover', closing), (Popover, '_is_own_popup', own)], [
        (Popover, 'popup', opened), (Popover, 'reposition', moved), (Dialog, '_finish', finished),
        (Dialog, '_fit', fitted), (_ToastHost, 'layout', stacked), (ConnectionPopover, '__init__', folders)]
