"""抽卡总结页里自己画的几块：总览、卡池列表、出金记录、导入进度、空页面。内容由 page 给，这里只管画和认点击。"""
import math
import re

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPen, QRadialGradient
from PySide6.QtWidgets import QApplication, QHBoxLayout, QSizePolicy, QToolTip, QVBoxLayout, QWidget

from ok.ui.qt.kit import Label
from ok.ui.qt.kit.popover import Popover
from ok.ui.qt.kit.theme import theme
from src.gacha.paint import (
    BARS, BLACK, BOLD, CENTER, DIGITS, FIVE, LEFT, RIGHT, SPENT, TRACK, Painted, bar, begin, block, chosen, day,
    filled_bar, fresh, lettering, paint, portrait, ring, soft, stamp, star, up_mark, write)
from src.gacha.stats import Pool, PoolStats, short, tone
from src.look import glass
from src.look.controls import VEIL, Roll, ripple, squeeze
from src.look.icons import icon
from src.look.motion import CLOSE, LEAD, LIGHT, PAGE, POP, TRAIL, WINDOW, Spring, clock, cut, mix

GAP = 14
HAND, ARROW = Qt.CursorShape.PointingHandCursor, Qt.CursorShape.ArrowCursor
PLAIN = QFont.Weight.Normal
LEAST = '更早的没读到，抽数只多不少'


def emblem(painter, center, size, parts=None):
    """一颗星和几圈轨道。parts 是五个卡池各读了多少，导入时最里面一圈分成五段跟着满起来。"""
    glow = QRadialGradient(center, size*2.6)
    for at, share in ((0, .30), (.45, .10), (1, 0)):
        glow.setColorAt(at, soft('go_end', share))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(glow)
    painter.drawEllipse(center, size*2.6, size*2.6)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for reach, share in ((1.5, .34), (2.04, .20), (2.62, .11)):
        if parts is None or reach > 1.5:
            painter.setPen(QPen(soft('text_secondary', share), 1.2))
            painter.drawEllipse(center, size*reach, size*reach)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(paint('go_end'))
    for reach, angle, dot in ((1.5, -48, .055), (2.04, 152, .075), (2.62, 26, .05)):
        if parts is None or reach > 1.5:
            turn = math.radians(angle)
            painter.drawEllipse(center+QPointF(math.cos(turn), math.sin(turn))*size*reach, size*dot, size*dot)
    if parts is not None:
        box = QRectF(center.x()-size*1.5, center.y()-size*1.5, size*3, size*3)
        for i, share in enumerate(parts):
            for part, color in ((1., TRACK), (share, 'track_on')):
                if part > .01:
                    pen = QPen(paint(color), size*.13)
                    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                    painter.setPen(pen)
                    painter.drawArc(box, round((90-72*i-8)*16), -round(56*cut(part)*16))
    shine = QLinearGradient(center.x()-size*.6, center.y()-size*.8, center.x()+size*.6, center.y()+size*.8)
    shine.setColorAt(0, paint('go'))
    shine.setColorAt(1, paint('go_end'))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(shine)
    painter.drawPath(star(center, size))


def counted(number, shown):
    """数到一半时该显示的数：'73%'、'56.4' 都行；不是数字的原样返回。"""
    found = re.match(r'\d+(\.\d+)?', number)
    if not found or shown >= 1:
        return number
    return f'{float(found[0])*shown:.{len(found[1] or ".")-1}f}{number[found.end():]}'


class Sheet(QWidget):
    """点开的那一块自己长大：上面还是它本身，下面多出说明。再点就收回，半路上点也是原路折返。"""
    EDGE, ROUND = 110, 26  # 四周留给影子

    def __init__(self, owner, key, spot, face, lines, more, wide=0, pad=0):
        """spot() 是它原来的位置，face(painter, rect) 画它本身，lines 是下面几行各自的画法，more 是下面多高。"""
        self.host = owner.window()
        super().__init__(self.host)
        self.owner, self.key, self.spot, self.face, self.lines = owner, key, spot, face, lines
        self.more, self.wide, self.pad, self.on = more, wide, pad, False
        self.grow, self.ink = Spring(0, WINDOW, .002, [self.follow]), ripple(self)
        self.setCursor(HAND)
        owner.sheets[key] = self
        area = self.small().united(self.big()).toAlignedRect().adjusted(-30, -30, 30, 30).intersected(self.host.rect())
        self.shot, self.corner = self.host.grab(area), QPointF(area.topLeft())
        QApplication.instance().installEventFilter(self)
        self.turn(True)
        self.follow()
        self.show()
        self.raise_()
        owner.refresh()

    def small(self):
        return self.spot().translated(QPointF(self.owner.mapTo(self.host, QPoint())))

    def big(self):
        a, w, h = self.small(), self.host.width(), self.host.height()
        wide, high = max(self.wide, a.width()+2*self.pad), a.height()+self.more+self.pad
        return QRectF(cut(a.center().x()-wide/2, 14, max(14, w-wide-14)),
                      cut(a.y()-self.pad*.5, 14, max(14, h-high-14)), wide, high)

    def turn(self, on=None):
        on = not self.on if on is None else on
        if on != self.on:
            self.on = on
            self.grow.aim(on, WINDOW if on else CLOSE)

    def close_now(self):
        QApplication.instance().removeEventFilter(self)
        clock.moving.pop(self.grow, None)
        self.grow.heard = []
        if self.owner.sheets.get(self.key) is self:
            del self.owner.sheets[self.key]
        self.owner.refresh()
        self.hide()
        self.deleteLater()

    def follow(self):
        x = self.grow.x
        if not self.on and x < .012:
            return self.close_now()
        a, b, pad = self.small(), self.big(), self.pad
        self.plate = QRectF(*(mix(p, q, x) for p, q in zip(a.getRect(), b.getRect())))
        self.head = QRectF(mix(a.x(), b.x()+pad, x), mix(a.y(), b.y()+pad*.5, x), self.plate.width()-2*pad*x, a.height())
        area = self.plate.united(b).toAlignedRect().adjusted(-self.EDGE, -self.EDGE, self.EDGE, self.EDGE)
        if self.geometry() != area:
            self.setGeometry(area)
        self.update()

    def _under(self, painter):
        painter.fillRect(self.plate.adjusted(-40, -40, 40, 40), paint('window'))
        painter.drawPixmap(self.corner, self.shot)

    def paintEvent(self, _event):
        dpr, x = self.devicePixelRatioF(), self.grow.x
        with begin(self) as painter:
            painter.translate(-QPointF(self.pos()))
            rect = QRectF(round(self.plate.x()*dpr)/dpr, round(self.plate.y()*dpr)/dpr, self.plate.width(), self.plate.height())
            path = glass.shape(rect, min(self.ROUND, rect.height()/2))
            painter.setOpacity(cut(x*4) if self.pad else 1)  # 列表里的一行平时没有自己的玻璃
            image, source = glass.frost(self._under, rect, dpr)
            painter.save()
            painter.setClipPath(path)
            painter.drawImage(rect, image, source)
            veil = QColor(*VEIL[glass.state['set'], glass.dark()])
            veil.setAlphaF(veil.alphaF()*cut(x))
            painter.fillRect(rect, veil)
            painter.restore()
            glass.plate(painter, rect, 'card', dpr, up=cut(x))
            painter.setOpacity(1)
            self.ink.draw(painter, path, paint('text'), .08)
            self.face(painter, self.head)
            painter.setClipPath(path)
            inset = max(self.pad, 20)
            y = self.head.bottom()+(0 if self.pad else 2)
            for i, (high, line) in enumerate(self.lines):
                seen = cut((x-.26-i*.05)*2.4)
                if seen > 0:
                    painter.setOpacity(seen)
                    line(painter, QRectF(rect.x()+inset, y-(1-cut(x))*(12+7*i), rect.width()-2*inset, high))
                y += high

    def mousePressEvent(self, event):
        inside = self.plate.contains(event.position()+QPointF(self.pos()))
        if inside:
            self.ink.start(event.position()+QPointF(self.pos()), self.plate)
        self.turn(None if inside else False)

    def mouseReleaseEvent(self, _event):
        self.ink.end()

    def wheelEvent(self, event):
        self.turn(False)
        event.ignore()

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget) and obj is not self:
            if obj.window() is self.host:
                self.turn(False)
        elif kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape and isinstance(obj, QWidget) and self.on:
            self.turn(False)
            return True
        elif kind == QEvent.Type.Resize and obj is self.host or kind == QEvent.Type.Hide and obj is self.owner:
            self.close_now()
        return False


class Hero(Painted):
    """总览：称号和五个总数。换数据时数字滚过去。点一下，这张卡自己展开，说明这些数是怎么算的。"""
    clicked = Signal()
    WIDE = 860  # 再窄就把总数排到称号下面

    def __init__(self, parent=None):
        super().__init__(parent)
        self.summary, self.sheets, self.point = None, {}, QPointF()
        self.title, self.note = Roll(self), Roll(self)
        self.numbers = [Roll(self) for _ in range(5)]
        self.over = Spring(0, LIGHT, .004, [self.update])
        self.setCursor(HAND)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def fill(self, summary):
        self.summary, still = summary, not self.isVisible()
        for roll, text in zip((self.title, self.note, *self.numbers),
                              (summary.title, summary.note, *(number for number, _, _ in summary.scores))):
            roll.put(text, animate=not still)
        self.update()

    def fit(self, width):
        self.setFixedHeight(132 if width >= self.WIDE else 200)

    def play(self, first=0):
        super().play(first)
        for i, roll in enumerate(self.numbers):  # 数字跟着卡片一个接一个滚进来
            roll.old = ''
            roll.s.jump(self.come[0].x)
            if roll.s.x < 1:
                clock.after((first+1+i)*self.LATE, lambda s=roll.s, turn=self.turn: turn == self.turn and s.aim(1))

    def plates(self):
        if self.sheets:
            return []
        light = dict(near=(self.point.x(), self.point.y(), self.over.x)) if self.over.x > .002 and fresh() else {}
        area, less = QRectF(self.rect()), self.held.x*.015
        return [(area.adjusted(area.width()*less, area.height()*less, -area.width()*less, -area.height()*less), 0, light)]

    def paintEvent(self, _event):
        if not self.summary or self.sheets:
            return
        with begin(self) as painter:
            far, strength = self.glide(0)
            painter.translate(0, far)
            painter.setOpacity(strength)
            squeeze(painter, self.rect(), self.held)
            self.ink.draw(painter, glass.shape(QRectF(self.rect()), 26), paint('text'), .07)
            self.face(painter, QRectF(self.rect()))

    def face(self, painter, rect):
        painter.save()
        painter.translate(rect.topLeft())
        wide, beside = rect.width(), rect.width() >= self.WIDE
        emblem(painter, QPointF(72, 66), 21)
        used = write(painter, QRectF(140, 21, 200, 18), '抽卡总览', 12, 'text_secondary')
        turn = max((sheet.grow.x for sheet in self.sheets.values()), default=0)
        arrow = icon('next', paint('text_secondary').name(), 11, painter.device().devicePixelRatioF())
        painter.save()
        painter.translate(140+used+10+2*self.over.x, 30)
        painter.rotate(90*cut(turn))
        painter.drawPixmap(QPointF(-5.5, -5.5), arrow)
        painter.restore()
        font = painter.font()
        painter.setFont(lettering(font, 32, BLACK, True))
        self.title.draw(painter, QRectF(139, 40, 300, 46), LEFT, paint('live'), 14)
        painter.setFont(lettering(font, 12))
        self.note.draw(painter, QRectF(140, 90, (wide if not beside else 430)-160, 20), LEFT, paint('text_secondary'))
        painter.setFont(font)
        if beside:
            area = QRectF(430, 0, wide-430-14, 132)
        else:
            area = QRectF(14, 124, wide-28, 66)
            painter.fillRect(QRectF(26, 122, wide-52, 1), paint('hair'))
        self._scores(painter, area, beside)
        painter.restore()

    def _scores(self, painter, area, line_first):
        """五个数各占多宽按字算，多出来的空平分。"""
        font = painter.font()
        painter.setFont(lettering(font, 12))
        names = [painter.fontMetrics().horizontalAdvance(name) for _, _, name in self.summary.scores]
        big = lettering(font, 27, BOLD)
        painter.setFont(big)
        numbers = [painter.fontMetrics().horizontalAdvance(number) for number, _, _ in self.summary.scores]
        units = [18*bool(unit and number != '—') for number, unit, _ in self.summary.scores]
        cells = [max(name, number+unit) for name, number, unit in zip(names, numbers, units)]
        room = max(10., (area.width()-sum(cells))/len(cells))
        left, top = area.x(), area.center().y()
        for i, (number, unit, name) in enumerate(self.summary.scores):
            if i or line_first:
                painter.fillRect(QRectF(round(left), top-20, 1, 42), paint('hair'))
            x = left+room/2
            painter.setFont(big)
            self.numbers[i].draw(painter, QRectF(x, top-30, cells[i]+room/2, 36), LEFT, paint('live' if unit else 'text'), 16)
            painter.setFont(font)
            if units[i]:
                write(painter, QRectF(x+numbers[i]+4, top-21, 20, 26), unit, 12, 'text_secondary')
            write(painter, QRectF(x, top+9, cells[i]+room/2, 18), name, 12, 'text_secondary')
            left += cells[i]+room

    def open(self, note, table, total):
        """展开：左边是算法，右边是每个卡池平均多少抽。"""
        sheet = self.sheets.get('all')
        if sheet:
            return sheet.turn()

        def words(painter, rect):
            painter.fillRect(QRectF(rect.x(), rect.y(), rect.width(), 1), paint('hair'))
            painter.setFont(lettering(self.font(), 13))
            painter.setPen(paint('text_secondary'))
            painter.drawText(rect.adjusted(4, 14, -4, 0), int(Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap), note)

        def row(name, count, each):
            def draw(painter, rect):
                rect = rect.adjusted(4, 0, -4, 0)
                write(painter, rect, name)
                write(painter, rect.adjusted(0, 0, -130, 0), count, weight=BOLD, align=RIGHT)
                write(painter, rect, each, 13, 'text_secondary', align=RIGHT)
            return draw
        lines = [(78 if self.width() < 700 else 60, words), *((28, row(*line)) for line in table),
                 (30, lambda painter, rect: write(painter, rect.adjusted(4, 0, -4, 0), total, 13, 'text_secondary'))]
        Sheet(self, 'all', lambda: QRectF(self.rect()), self.face, lines, sum(high for high, _ in lines)+18)

    def enterEvent(self, event):
        self.point = event.position()
        self.over.aim(1)

    def leaveEvent(self, _event):
        self.over.aim(0)

    def mouseMoveEvent(self, event):
        self.point = event.position()
        self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.held.aim(1)
            self.ink.start(event.position())
            self.clicked.emit()

    def mouseReleaseEvent(self, _event):
        self.held.aim(0, POP)
        self.ink.end()


class Pools(Painted):
    """卡池列表，点一个就只看那个卡池；选中的底色滑过去，前面的边快、后面的边慢。窄的时候排成三列。"""
    picked = Signal(str)
    HEAD, ROW, SPACE = 48, 78, 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.summary, self.current, self.columns = None, '', 1
        self.over, self.down, self.hot = None, None, {}  # 全部卡池的 id 是空的，所以没指着时用 None
        self.edges = [Spring(0, TRAIL, .05, [self.update]) for _ in range(4)]  # 左、上、右、下
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setAccessibleName('卡池')

    def fill(self, summary):
        self.summary = summary
        self._slide(False)
        self.update()

    def pick(self, key):
        if key == self.current:
            return
        self.current = key
        self._slide()
        self.picked.emit(key)

    def set_columns(self, columns):
        self.columns = columns
        lines = math.ceil(6/columns)
        self.setFixedHeight(self.HEAD+5*(self.ROW+self.SPACE) if columns == 1 else lines*(self.ROW+self.SPACE)-self.SPACE)

    def resizeEvent(self, _event):
        self._slide(False)

    def cells(self):
        """[(卡池 id，空的是全部, 位置, 统计)]"""
        found = []
        for i, stats in enumerate([None, *self.summary.pools]):
            if self.columns == 1:
                top = i and self.HEAD+self.SPACE+(i-1)*(self.ROW+self.SPACE)
                rect = QRectF(0, top, self.width(), self.ROW if i else self.HEAD)
            else:
                wide = (self.width()-self.SPACE*(self.columns-1))//self.columns
                rect = QRectF(i % self.columns*(wide+self.SPACE), i//self.columns*(self.ROW+self.SPACE), wide, self.ROW)
            found.append((stats.pool.id if stats else '', rect, stats))
        return found

    def _slide(self, animate=True):
        """选中的底色去新的那一格。"""
        if not self.summary:
            return
        rect = next(rect for key, rect, _ in self.cells() if key == self.current)
        for i, (spring, to) in enumerate(zip(self.edges, (rect.left(), rect.top(), rect.right(), rect.bottom()))):
            if animate and self.isVisible():
                spring.aim(to, LEAD if (to > spring.to) == (i > 1) else TRAIL)
            else:
                spring.jump(to)

    def paintEvent(self, _event):
        if not self.summary:
            return
        with begin(self) as painter:
            left, top, right, bottom = (spring.x for spring in self.edges)
            place = QRectF(left, top, max(12., right-left), max(12., bottom-top))
            chosen(painter, place, min(20, place.height()/2))
            if self.hasFocus():
                painter.setPen(QPen(paint('track_on'), 2))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(place.adjusted(1, 1, -1, -1), 19, 19)
            for i, (key, rect, stats) in enumerate(self.cells()):
                far, strength = self.glide(i)
                painter.save()
                painter.translate(0, far)
                painter.setOpacity(strength)
                hot = self.hot.get(key)
                if hot and hot.x > .003 and key != self.current:
                    block(painter, rect, 20, 'tile', hot.x*.7)
                if self.ink.drops and self.ink.drops[-1][4] == rect:
                    self.ink.draw(painter, glass.shape(rect, 20), paint('text'), .10)
                if key == self.down:
                    squeeze(painter, rect, self.held)
                inner = rect.adjusted(16, 0, -16, 0)
                self._pool(painter, inner, stats, self.grown(i)) if stats else self._all(painter, inner)
                painter.restore()

    def _all(self, painter, rect):
        line = QRectF(rect.x(), rect.center().y()-12, rect.width(), 24)
        if self.columns > 1:  # 这时格子和其他卡池一样高，写成两行
            line.translate(0, -11)
            write(painter, line.translated(0, 22), f'共 {self.summary.total} 抽', 12, 'text_secondary')
        write(painter, line, '全部卡池', 14, weight=BOLD)
        write(painter, line, f'{len(self.summary.golds)} 个五星', 12, 'text_secondary', align=RIGHT)

    def _pool(self, painter, rect, stats, grown):
        at = stats.total if stats.ended else stats.pity
        line = QRectF(rect.x(), rect.y()+10, rect.width(), 22)
        write(painter, line, stats.pool.name, 14, weight=BOLD)
        cap = write(painter, line, f' / {stats.pool.hard}', 12, 'text_tertiary', align=RIGHT)
        shown = counted(f'{at}{"+"*stats.least}', cut(grown))
        write(painter, line.adjusted(0, -1, -cap, -1), shown, 18, weight=BOLD, align=RIGHT)
        color = SPENT if stats.ended else BARS[tone(at, stats.pool.hard)]
        bar(painter, QRectF(rect.x(), rect.y()+38, rect.width(), 7), at/stats.pool.hard, color, grown)
        color = DIGITS['mid'] if stats.gap else 'text_secondary'
        write(painter, QRectF(rect.x(), rect.y()+50, rect.width(), 18), stats.status, 12, color)

    def _at(self, point):
        return next((key for key, rect, _ in self.cells() if rect.contains(point)), None) if self.summary else None

    def event(self, event):
        if event.type() == QEvent.Type.ToolTip and self.summary:
            stats = next((one for _, rect, one in self.cells() if rect.contains(QPointF(event.pos()))), None)
            QToolTip.showText(event.globalPos(), progress(stats) if stats and stats.total else '', self)
            return True
        return super().event(event)

    def mouseMoveEvent(self, event):
        self._point_at(self._at(event.position()))

    def leaveEvent(self, _event):
        self._point_at(None)

    def _point_at(self, key):
        if key != self.over:
            for which in (self.over, key):
                if which is not None:
                    self.hot.setdefault(which, Spring(0, LIGHT, .004, [self.update])).aim(which == key)
            self.over = key
            self.setCursor(ARROW if key is None else HAND)

    def mousePressEvent(self, event):
        key = self._at(event.position())
        if event.button() == Qt.MouseButton.LeftButton and key is not None:
            self.down = key
            self.held.aim(1)
            self.ink.start(event.position(), next(rect for one, rect, _ in self.cells() if one == key))
            self.pick(key)

    def mouseReleaseEvent(self, _event):
        self.held.aim(0, POP)
        self.ink.end()

    def keyPressEvent(self, event):
        step = {Qt.Key.Key_Up: -1, Qt.Key.Key_Left: -1, Qt.Key.Key_Down: 1, Qt.Key.Key_Right: 1}.get(event.key())
        if step is None or not self.summary:
            return super().keyPressEvent(event)
        keys = [key for key, _, _ in self.cells()]
        self.pick(keys[max(0, min(len(keys)-1, keys.index(self.current)+step))])


def progress(stats):
    """本池抽了多少，离上次五星多远。"""
    if stats.aside == 1:
        return '暂存的记录未计入统计'
    words = [f'本池 {stats.total} 抽', f'距上次五星 {stats.since} 抽']
    if stats.gap:
        words = [f'第 {stats.gap["page"]} 页{stats.gap["why"]}']
        if stats.aside:
            words.append(f'分 {stats.aside} 段保存，未计入统计')
        elif stats.staged:
            words.append(f'暂存 {stats.staged} 条')
    return ' · '.join(words+['歪了仍累计 UP 保底']*(stats.since != stats.pity))


class Records(Painted):
    """每个卡池一张卡片，里面是它的五星，从新到旧；也可以不分卡池，全部按时间排。角色画彩色长条，武器只写抽数。"""
    HEAD, SIDE = 54, 20
    CELL, TALL = 112, 140  # 卡片那种排法，每一格多大

    def __init__(self, parent=None):
        super().__init__(parent)
        self.summary, self.only, self.cards, self.by_time = None, '', False, False
        self._placed, self._bands, self.first = (0, [], 0), {}, 0
        self.over, self.down, self.hot, self.sheets, self.detail = None, None, {}, {}, None
        self.point, self.lamp = QPointF(), Spring(0, LIGHT, .004, [self._light])
        self._anchor = QWidget(self)  # 不显示，只用来告诉详情该弹在哪
        self._anchor.hide()
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setMouseTracking(True)

    def fill(self, summary=None, only=None, cards=None, by_time=None):
        self.summary = summary or self.summary
        self.only = self.only if only is None else only
        self.cards = self.cards if cards is None else cards
        self.by_time = self.by_time if by_time is None else by_time
        self._placed, self.over, self.down, self.hot = (0, [], 0), None, None, {}
        self.close_detail()
        self.updateGeometry()
        self.update()

    def play(self, first=0):
        """从现在看得见的第一行开始依次进场。"""
        tops, seen = sorted(set(self._tops().values())), self.visibleRegion().boundingRect().y()
        self.first = next((i for i, top in enumerate(tops) if top >= seen-20), 0)
        super().play(first)

    # 排位置 --------------------------------------------------------------
    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(width)[2]

    def sizeHint(self):
        return QSize(420, self.heightForWidth(420))

    def minimumSizeHint(self):
        return QSize(300, 60)

    def _arrange(self, width):
        """(宽, [(卡片, 统计, [(位置, 五星)])], 总高)。几张卡片并排时，下一张接在最短的那列。"""
        if self._placed[0] == width or not self.summary:
            return self._placed
        pools = [stats for stats in self.summary.pools if (stats.pool.id == self.only if self.only else stats.golds)]
        if self.by_time and pools and not self.only:
            pools = [PoolStats(Pool('', '最近出金', 0), 0, self.summary.golds, 0, 0, 0)]
        columns = max(1, min(len(pools), 3, (width+GAP)//(400+GAP)))
        wide, bottoms, found = (width-GAP*(columns-1))//columns, [0.]*columns, []
        head = self.HEAD+22*bool(self.only)  # 只看一个卡池时多写一行保底情况
        for stats in pools:
            column = bottoms.index(min(bottoms))
            left, top = column*(wide+GAP), bottoms[column]
            items, bottom = self._items(stats, QRectF(left+self.SIDE, top+head, wide-2*self.SIDE, 0))
            found.append((QRectF(left, top, wide, round(bottom-top+14)), stats, items))
            bottoms[column] = round(bottom+14)+GAP
        self._placed = width, found, math.ceil(max(bottoms)-GAP+1) if found else 76
        self._bands = {}
        return self._placed

    def _items(self, stats, area):
        """一张卡片里每个五星的位置，和最下面的边。"""
        if not stats.golds:
            return [], area.y()+30*bool(stats.total)
        if self.cards:
            across = max(1, int((area.width()+10)//(self.CELL+10)))
            wide = (area.width()+10)//across
            return ([(QRectF(area.x()+i % across*wide, area.y()+i//across*(self.TALL+10), wide-10, self.TALL), gold)
                     for i, gold in enumerate(stats.golds)], area.y()+math.ceil(len(stats.golds)/across)*(self.TALL+10)-4)
        across = max(1, int((area.width()+28)//(360+28)))
        wide, top, items = (area.width()+28)//across-28, area.y(), []
        for i in range(0, len(stats.golds), across):
            line = stats.golds[i:i+across]
            tall = max(self._tall(gold)+22*(len(gold.cycle) > 1) for gold in line)
            items += [(QRectF(area.x()+k*(wide+28), top, wide, tall), gold) for k, gold in enumerate(line)]
            top += tall+4
        return items, top

    def _tall(self, gold):
        """一行多高：武器没有长条，矮一点；和角色混排时一样高，才对得齐。"""
        return 46 if gold.pool.weapon and (self.only or not self.by_time) else 58

    def _tops(self):
        """每一行、每张卡片的标题各在多高。"""
        tops = {}
        for i, (card, _, items) in enumerate(self._arrange(self.width())[1]):
            tops[i, None] = card.y()
            tops.update(((i, id(gold)), rect.y()) for rect, gold in items)
        return tops

    def _band(self, card, gold=None):
        """这一行第几个进场：从看得见的第一行数起。"""
        if not self._bands:
            tops = self._tops()
            order = {top: i for i, top in enumerate(sorted(set(tops.values())))}
            self._bands = {key: order[top] for key, top in tops.items()}
        return max(0, self._bands.get((card, id(gold) if gold else None), 0)-self.first)

    # 画 ------------------------------------------------------------------
    def plates(self):
        cards = self._arrange(self.width())[1]
        if not cards:
            return [(QRectF(self.rect()), 0, {})]
        lit = self.lamp.x > .002 and fresh()
        return [(card, self._band(i), dict(near=(self.point.x(), self.point.y(), self.lamp.x))
                 if lit and card.contains(self.point) else {}) for i, (card, _, _) in enumerate(cards)]

    def paintEvent(self, event):
        seen = QRectF(event.rect()).adjusted(0, -24, 0, 24)
        cards = self._arrange(self.width())[1]
        with begin(self) as painter:
            if not cards:
                write(painter, QRectF(self.rect()).adjusted(self.SIDE, 0, 0, 0), '还没有五星记录', color='text_secondary')
            for i, (card, stats, items) in enumerate(cards):
                if card.intersects(seen):
                    self._step(painter, self._band(i), lambda: self._head(painter, card, stats))
                for rect, gold in items:
                    if rect.intersects(seen) and id(gold) not in self.sheets:
                        self._step(painter, self._band(i, gold), lambda: self._gold(painter, rect, gold, self._band(i, gold)))

    def _step(self, painter, band, draw):
        far, strength = self.glide(band)
        if strength > .003:
            painter.save()
            painter.translate(0, far)
            painter.setOpacity(strength)
            draw()
            painter.restore()

    def _head(self, painter, card, stats):
        line = QRectF(card.x()+self.SIDE, card.y()+15, card.width()-2*self.SIDE, 26)
        used = write(painter, line, stats.pool.name, 16, weight=BOLD)
        words = [f'{stats.total} 抽'] if stats.total and not self.only else []
        if stats.golds:
            words.append(f'五星 {len(stats.golds)} 个')
            if stats.total:
                words.append(f'平均 {short(stats.average)} 抽出金')
        words += ['没读全']*bool(stats.gap and not self.only)
        write(painter, line.adjusted(used+12, 1, 0, 1), ' · '.join(words), 12, 'text_secondary')
        if self.only:
            words = stats.status+(f' · {progress(stats)}' if stats.total or stats.gap else '')
            write(painter, line.translated(0, 23), words, 12, 'text_secondary')
        if stats.total and not stats.golds:
            write(painter, line.translated(0, 52), '这个池还没有五星记录', color='text_secondary')

    def _gold(self, painter, rect, gold, band):
        """一个五星：指着时微亮，按下去缩一点，水波从点的地方散开。"""
        room, radius = (rect, 20) if self.cards else (rect.adjusted(-10, 0, 10, 0), 18)
        if gold is self.down:
            squeeze(painter, rect, self.held)
        if self.cards:
            self._cell(painter, rect)
        hot = self.hot.get(id(gold))
        if hot and hot.x > .003:
            block(painter, room, radius, 'tile', hot.x*.7)
        if self.ink.drops and self.ink.drops[-1][4] == rect:
            self.ink.draw(painter, glass.shape(room, radius), paint('text'), .10)
        (self._as_card if self.cards else self._as_row)(painter, rect, gold, self.grown(band))

    def _as_row(self, painter, rect, gold, grown=1.):
        weapon = gold.pool.weapon
        line = QRectF(rect.x(), rect.y(), rect.width(), self._tall(gold))
        side = 34 if line.height() < 50 else 40
        portrait(painter, QRectF(line.x(), line.center().y()-side/2, side, side), gold)
        stamp(painter, QPointF(line.right()-12, line.center().y()), gold)
        number = line.adjusted(0, 0, -34, 0)
        unit = write(painter, number.translated(0, 1), ' 抽', 12, 'text_secondary', align=RIGHT)
        color = DIGITS['full'] if gold.full else 'text' if weapon else DIGITS[gold.tone]
        write(painter, number.adjusted(0, 0, -unit, 0), counted(gold.count, cut(grown)), 18, color, BOLD, RIGHT)
        left = line.x()+side+13
        text = QRectF(left, line.center().y()-(10 if weapon else 22), number.right()-left-64, 20)
        used = write(painter, text, gold.name, 14, FIVE, BOLD)+8
        if gold.up:
            used += up_mark(painter, text.x()+used, text.center().y())+8
        write(painter, text.adjusted(used, 0, 0, 0), day(gold.time), 12, 'text_secondary')
        if not weapon:
            slot = QRectF(text.x(), line.center().y()+7, text.width(), 9)
            if gold.full:
                filled_bar(painter, slot, gold, grown)
            else:
                bar(painter, slot, gold.pulls/gold.pool.hard, BARS[gold.tone], grown)
        if len(gold.cycle) > 1:
            self._full(painter, QRectF(text.x(), line.bottom()-2, rect.right()-text.x(), 18), gold)

    def _full(self, painter, rect, gold):
        """超级保底：一个小标签，后面写是哪几个五星凑满的。"""
        chip = QRectF(rect.x(), rect.y(), 60, 18)
        block(painter, chip, 9, soft(DIGITS['full'], .18 if theme.is_dark() else .1))
        write(painter, chip, '超级保底', 11, DIGITS['full'], BOLD, CENTER)
        write(painter, rect.adjusted(68, 0, 0, 0), composed(gold), 12, 'text_secondary')

    def _cell(self, painter, rect):
        painter.setPen(QPen(paint('hair'), 1))
        painter.setBrush(paint('well'))
        painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), 20, 20)

    def _as_card(self, painter, rect, gold, grown=1.):
        """一格：头像外面绕一圈，颜色和转了多少跟长条是一个意思。"""
        middle = rect.center().x()
        center = QPointF(middle, rect.y()+43)
        ring(painter, center, 29, 4.5, gold, grown)
        portrait(painter, QRectF(center.x()-22, center.y()-22, 44, 44), gold)
        line = QRectF(rect.x()+6, rect.y()+82, rect.width()-12, 20)
        write(painter, line, gold.name, 13, FIVE, BOLD, CENTER)
        if gold.up:
            up_mark(painter, middle-13, center.y()+29)
        color = DIGITS['full' if gold.full else gold.tone]
        write(painter, line.translated(0, 19), f'{counted(gold.count, cut(grown))} 抽', 14, color, BOLD, CENTER)
        write(painter, line.translated(0, 37), day(gold.time), 11, 'text_secondary', align=CENTER)
        stamp(painter, QPointF(rect.right()-17, rect.y()+18), gold, 9)

    # 鼠标 ----------------------------------------------------------------
    def _at(self, point):
        return next(((rect, gold) for _, _, items in self._placed[1] for rect, gold in items if rect.contains(point)),
                    (None, None))

    def _light(self):
        self.update(QRect(self.point.toPoint()-QPoint(215, 215), QSize(430, 430)))

    def mouseMoveEvent(self, event):
        self._light()
        self.point = event.position()
        self.lamp.aim(1)
        self._light()
        self._point_at(self._at(event.position())[1])

    def leaveEvent(self, _event):
        self.lamp.aim(0)
        self._point_at(None)

    def _point_at(self, gold):
        if gold is not self.over:
            for which in (self.over, gold):
                if which is not None:
                    self.hot.setdefault(id(which), Spring(0, LIGHT, .004, [self.update])).aim(which is gold)
            self.over = gold
            self.setCursor(HAND if gold else ARROW)

    def mousePressEvent(self, event):
        rect, gold = self._at(event.position())
        if gold and event.button() == Qt.MouseButton.LeftButton:
            self.down = gold
            self.held.aim(1)
            self.ink.start(event.position(), rect)
            self.open(rect, gold)

    def mouseReleaseEvent(self, _event):
        self.held.aim(0, POP)
        self.ink.end()

    def open(self, rect, gold):
        """这一行（格）自己展开成详情。没装上新界面时在旁边弹出，在窗口下半边就往上弹。"""
        if fresh():
            sheet = self.sheets.get(id(gold))
            if sheet:
                return sheet.turn()
            lines = details(gold)
            face = self._as_card if self.cards else self._as_row
            Sheet(self, id(gold), lambda: rect, lambda painter, area: face(painter, area, gold), lines,
                  sum(high for high, _ in lines)+16, 300 if self.cards else 0, 0 if self.cards else 14)
            return
        self.close_detail()
        self._anchor.setGeometry(rect.toRect())
        self.detail = Detail(self, gold)
        middle = self._anchor.mapTo(self.window(), self._anchor.rect().center()).y()
        self.detail.popup(self._anchor, above=middle > self.window().height()*.55, gap=4)

    def close_detail(self, slowly=False):
        for sheet in list(self.sheets.values()):
            sheet.turn(False) if slowly else sheet.close_now()
        if self.detail:
            self.detail.close_popover()
            self.detail.deleteLater()
            self.detail = None


def details(gold):
    """展开后多出来的几行：[(多高, 怎么画)]。吃满保底的写上是哪几个五星凑满的。"""
    def line(left, right='', dot=None, bold=False, color='text_secondary'):
        def draw(painter, rect):
            if dot:
                block(painter, QRectF(rect.x(), rect.center().y()-4, 8, 8), 4, dot)
            write(painter, rect.adjusted(16*bool(dot), 0, 0, 0), left, 13, color, BOLD if bold else PLAIN)
            write(painter, rect, right, 13, 'text' if dot else 'text_secondary', BOLD if dot else PLAIN, RIGHT)
        return draw

    def rule(painter, rect):
        painter.fillRect(QRectF(rect.x(), rect.center().y(), rect.width(), 1), paint('hair'))
    found = [(16, rule), (25, line(gold.pool.name+' · UP'*gold.up, f'{day(gold.time)} {gold.time[11:16]}'))]
    if gold.full:
        found.append((25, line(f'超级保底 · 累计 {gold.pool.hard} 抽', bold=True, color=DIGITS['full'])))
        if len(gold.cycle) > 1:
            found += [(23, line(name+'（歪）'*off, f'{pulls} 抽', SPENT if off else BARS['full']))
                      for name, pulls, off in gold.cycle]
    if gold.off:
        found.append((25, line('UP 保底继续累计', color='text')))
    if gold.least:
        found.append((25, line(LEAST)))
    return found


class Detail(Popover):
    """没装上新界面时用的详情：哪个卡池、什么时候、是不是 UP；吃满保底的写上是哪几个五星凑满的。"""

    def __init__(self, parent, gold):
        super().__init__(parent)
        self.setFixedWidth(330)
        words = QVBoxLayout(self)
        words.setContentsMargins(18, 14, 18, 16)
        words.setSpacing(3)
        first = QHBoxLayout()
        first.setSpacing(8)
        name = Label(gold.name, 'subtitle')
        name.setStyleSheet(f'color: {paint(FIVE).name()}')
        first.addWidget(name, 1)
        number = Label(f'{gold.count} 抽', 'subtitle')
        tone = 'full' if gold.full else gold.tone
        color = 'text' if gold.pool.weapon and not gold.full else DIGITS[tone]
        number.setStyleSheet(f'color: {paint(color).name()}')
        first.addWidget(number)
        if gold.off or gold.full:
            first.addWidget(Mark(gold))
        words.addLayout(first)
        words.addWidget(Label(gold.pool.name+' · UP'*gold.up, 'secondary'))
        words.addWidget(Label(f'{day(gold.time)} {gold.time[11:16]}', 'secondary'))
        if gold.full:
            words.addSpacing(6)
            full = Label(f'超级保底 · 累计 {gold.pool.hard} 抽', 'strong')
            full.setStyleSheet(f'color: {paint(DIGITS["full"]).name()}')
            words.addWidget(full)
            if len(gold.cycle) > 1:
                words.addWidget(Label(composed(gold), 'secondary', word_wrap=True))
        if gold.off:
            words.addSpacing(6)
            words.addWidget(Label('UP 保底继续累计'))
        if gold.least:
            words.addWidget(Label(LEAST, 'secondary'))


class Mark(Painted):
    """详情里抽数右边的歪满印章。"""

    def __init__(self, gold):
        super().__init__()
        self.gold = gold
        self.setFixedSize(26, 26)

    def paintEvent(self, _event):
        with begin(self) as painter:
            stamp(painter, QPointF(13, 13), self.gold)


def composed(gold):
    """海基 62 抽（歪）+ 红蔷薇 38 抽"""
    text = ' + '.join(f'{name} {pulls} 抽{"（歪）" if off else ""}' for name, pulls, off in gold.cycle)
    return text.replace('） +', '）+')  # 全角括号右边本来就空半格


class Steps(Painted):
    """导入进度：五段对应五个卡池，读完一段满一段；正在读的一段随条数往前走。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.done = -1  # 读完了几个卡池，-1 是没在导入
        self.parts = [Spring(0, PAGE, .004, [self.update]) for _ in range(5)]
        self.seen = Spring(0, LIGHT, .004, [self.update])
        self.setFixedHeight(6)

    def set(self, done, count=0):
        if done < 0 or self.done < 0:  # 刚开始：从空的走起。结束：连着满的样子一起淡掉
            for part in self.parts if done >= 0 else ():
                part.jump(0)
        self.done = done
        self.seen.aim(done >= 0) if self.isVisible() else self.seen.jump(done >= 0)
        if done >= 0:
            for i, part in enumerate(self.parts):
                part.aim(1. if i < done else 1-math.exp(-count/150) if i == done else 0.)

    def paintEvent(self, _event):
        if self.seen.x < .01:
            return
        with begin(self) as painter:
            painter.setOpacity(cut(self.seen.x))
            wide = (self.width()-4*6)/5
            for i, part in enumerate(self.parts):
                bar(painter, QRectF(i*(wide+6), 0, wide, 6), part.x if part.x > .01 else 0, 'track_on')


class Empty(Steps):
    """还没有记录时的一页：一颗星、一句话和导入按钮。导入时绕着星的一圈分成五段，跟着满起来。"""

    def __init__(self, title, text, button):
        super().__init__()
        self.button, self.space = button, QWidget()
        self.space.setFixedHeight(236)  # 留给星和轨道
        self.setMinimumHeight(430)
        self.setMaximumHeight(16777215)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 34)
        column.setSpacing(0)
        column.addStretch(1)
        for widget, gap in ((self.space, 2), (title, 8), (text, 20), (button, 0)):
            column.addWidget(widget, 0, Qt.AlignmentFlag.AlignHCenter)
            column.addSpacing(gap)
        column.addStretch(1)

    def paintEvent(self, _event):
        with begin(self) as painter:
            far, strength = self.glide(0)
            painter.translate(0, far)
            painter.setOpacity(strength)
            center = QPointF(self.width()/2, self.space.geometry().center().y())
            emblem(painter, center, 40)
            if self.seen.x > .01:
                painter.setOpacity(strength*cut(self.seen.x))
                emblem(painter, center, 40, [part.x for part in self.parts])
            painter.setOpacity(1)
            painter.translate(0, -far)
            if hasattr(self.button, 'halo'):
                self.button.halo(painter)
