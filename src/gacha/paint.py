"""抽卡总结的画法：颜色、文字、玻璃、保底条、字头像、UP 标签和歪满印章。页面和保存的图片都用这一套。"""
import math
import time

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget

from ok.ui.qt.kit.theme import theme
from src.look import glass
from src.look.controls import press, ripple
from src.look.motion import PAGE, Spring, animations, clock, cut

# 前一个用在浅色主题，后一个用在深色主题
BARS = {'low': ('#2aa36c', '#63d79c'), 'mid': ('#d8932b', '#f7bd5f'), 'high': ('#de6459', '#ff8f80'),
        'full': ('#a01f31', '#e0455a')}
DIGITS = {'low': ('#0a6e45', '#7fe0ae'), 'mid': ('#8f5400', '#f9c877'), 'high': ('#b43e37', '#ffa497'),
          'full': ('#8a1822', '#ff8593')}
STAMPS = {'歪': ('#c0473f', '#ffa195'), '满': ('#942b3e', '#ffa3b0')}
TRACK = ('#1a28305a', '#1fffffff')  # 半透明，压在选中和悬停的底色上也看得见
SPENT = ('#a4abba', '#7d8499')  # 超级保底里，前面歪掉的那些抽数
FIVE = ('#8a5a08', '#f6d9a0')  # 五星的金色，名字和 UP 标签都用它
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter
BOLD, BLACK = QFont.Weight.DemiBold, QFont.Weight.Black
TEXT = ['Segoe UI Variable Text', 'Segoe UI', 'Microsoft YaHei UI']
TITLES = ['Noto Serif SC', 'Source Han Serif SC', 'Microsoft YaHei UI']
SMOOTH = (QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing
          | QPainter.RenderHint.SmoothPixmapTransform)
# 新界面多出来的颜色名；没装上新界面时，用框架原来的哪个颜色代替
PLAIN = dict(live='accent', track_on='accent', go='accent', go_end='accent', pill='text', pill_end='text', ink='surface',
             high='control_hover', tile='control', hair='separator', edge='border_strong', well='surface_alt',
             bad_soft='control')


def fresh():
    """新界面装上了没有。它会在框架的颜色表里多加几个名字。"""
    return 'track_on' in theme.tokens()


def paint(name):
    """主题里的颜色名、一对浅深颜色或 QColor，都换成现在该用的颜色。"""
    if isinstance(name, tuple):
        return QColor(name[theme.is_dark()])
    if not isinstance(name, str):
        return name
    return theme.color(PLAIN[name] if name in PLAIN and name not in theme.tokens() else name)


def soft(name, alpha):
    color = QColor(paint(name))
    color.setAlphaF(color.alphaF()*alpha)
    return color


def day(text):
    """2026-12-18 10:00:00 → 12 月 18 日；不是今年的写上年份。"""
    year, month, number = text[:10].split('-')
    text = f'{int(month)} 月 {int(number)} 日'
    return text if year == time.strftime('%Y') else f'{year} 年 {text}'


def lettering(font, pixels, weight=QFont.Weight.Normal, title=False):
    font = QFont(font)
    if title:
        font.setFamilies(TITLES)
    font.setPixelSize(pixels)
    font.setWeight(weight)
    return font


def write(painter, rect, text, pixels=13, color='text', weight=QFont.Weight.Normal, align=LEFT, title=False):
    """写一行字，放不下就省略结尾；返回写了多宽。"""
    before = painter.font()
    painter.setFont(lettering(before, pixels, weight, title))
    painter.setPen(paint(color))
    metrics = painter.fontMetrics()
    wide = metrics.horizontalAdvance(text)
    if wide > rect.width()+1:
        text = metrics.elidedText(text, Qt.TextElideMode.ElideRight, math.ceil(rect.width())+1)
        wide = metrics.horizontalAdvance(text)
    painter.drawText(rect, int(align | Qt.TextFlag.TextSingleLine), text)
    painter.setFont(before)
    return wide


# 玻璃和小块 ----------------------------------------------------------------
def pane(painter, rect, dpr, kind='card', radius=None, **light):
    """一张卡片：装上新界面时是玻璃，没有时是原来带细边的底色块。"""
    if fresh():
        glass.plate(painter, rect, kind, dpr, radius=radius, **light)
        return
    painter.setPen(QPen(paint('border'), 1))
    painter.setBrush(paint('surface'))
    painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), radius or 16, radius or 16)


def block(painter, rect, radius, brush, strength=1.):
    before = painter.opacity()
    painter.setOpacity(before*cut(strength))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(brush if isinstance(brush, (QBrush, QLinearGradient)) else paint(brush))
    painter.drawRoundedRect(rect, radius, radius)
    painter.setOpacity(before)


def chosen(painter, rect, radius):
    """选中的那一格：亮一点的底，上沿有一道光。"""
    rect = rect.adjusted(.5, .5, -.5, -.5)
    shine, edge = QLinearGradient(0, rect.top(), 0, rect.bottom()), paint('edge')
    for at, share in ((0, 1), (.18, .28), (1, .16)):
        shine.setColorAt(at, soft(edge, share))
    painter.setPen(QPen(QBrush(shine), 1))
    painter.setBrush(paint('high'))
    painter.drawRoundedRect(rect, radius, radius)


def slope(rect, top='pill', bottom='pill_end'):
    brush = QLinearGradient(0, rect.top(), 0, rect.bottom())
    brush.setColorAt(0, paint(top))
    brush.setColorAt(1, paint(bottom))
    return brush


def portrait(painter, rect, gold, lit=('pill', 'pill_end', 'ink'), dim=('tile', 'tile', 'text_secondary')):
    """自己画的头像：名字的第一个字。角色是圆的，武器是方的；歪了的不亮。lit、dim 是亮和不亮时底色的上下两头和字色。"""
    top, bottom, ink = dim if gold.off else lit
    block(painter, rect, rect.width()*(.3 if gold.pool.weapon else .5), slope(rect, top, bottom))
    write(painter, rect.adjusted(-4, -1, 4, -1), gold.name[:1], round(rect.width()*.46), ink, BLACK, CENTER, title=True)


def star(center, size):
    """四角星的轮廓，四条边往里弯。"""
    path = QPainterPath(center+QPointF(0, -size))
    for i in range(1, 5):
        turn = math.pi/2*i
        path.quadTo(center+QPointF(math.sin(turn-math.pi/4), -math.cos(turn-math.pi/4))*size*.12,
                    center+QPointF(math.sin(turn), -math.cos(turn))*size)
    return path


# 保底条 --------------------------------------------------------------------
def bar(painter, rect, share, color, grown=1., track=TRACK):
    """圆头的进度条：底槽加一段颜色。"""
    radius = rect.height()/2
    block(painter, rect, radius, track)
    if share > 0 and grown > 0:
        length = max(rect.height(), rect.width()*cut(share*grown))
        block(painter, QRectF(rect.x(), rect.y(), length, rect.height()), radius, color)


def filled_bar(painter, rect, gold, grown=1., color=BARS['full'], spent=SPENT, track=TRACK):
    """超级保底的条：前面歪掉的抽数是灰的，这一次接着画深红，合起来正好满格。"""
    shape = QPainterPath()
    shape.addRoundedRect(rect, rect.height()/2, rect.height()/2)
    painter.save()
    painter.setClipPath(shape, Qt.ClipOperation.IntersectClip)
    painter.fillRect(rect, paint(track))
    left = rect.x()
    for i, (_, pulls, _) in enumerate(gold.cycle, 1):
        last = i == len(gold.cycle)
        wide = rect.width()*pulls/gold.pool.hard*min(1., grown)
        painter.fillRect(QRectF(left, rect.y(), wide-(0 if last else 2), rect.height()), paint(color if last else spent))
        left += wide
    painter.restore()


def ring(painter, center, radius, thick, gold, grown=1.):
    """卡片里绕着头像的一圈，和长条是一个意思：转多少就是抽了多少。"""
    box = QRectF(center.x()-radius, center.y()-radius, 2*radius, 2*radius)
    pen = QPen(paint(TRACK), thick)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setPen(pen)
    painter.drawEllipse(box)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    parts = [(pulls, SPENT) for _, pulls, _ in gold.cycle[:-1]] if gold.full else []
    parts.append((gold.pulls, BARS['full' if gold.full else gold.tone]))
    gap = math.degrees(thick*1.5/radius) if len(parts) > 1 or gold.pulls >= gold.pool.hard else 0
    start = 0.
    for pulls, color in parts:
        span = 360*min(1., pulls/gold.pool.hard)*cut(grown)
        pen.setColor(paint(color))
        painter.setPen(pen)
        painter.drawArc(box, round((90-start-gap/2)*16), -round(max(1., span-gap)*16))
        start += span


def up_mark(painter, left, middle, color=FIVE):
    """UP 小标签，middle 是它正中的高度；返回多宽。"""
    chip = QRectF(left, middle-8, 26, 16)
    block(painter, chip, 8, soft(color, .18))
    write(painter, chip, 'UP', 10, color, BOLD, CENTER)
    return chip.width()


def stamp(painter, center, gold, radius=11, color=None):
    """歪、满：斜着的红圈小章。"""
    mark = '满' if gold.full else '歪' if gold.off else ''
    if not mark:
        return
    color = color or paint(STAMPS[mark])
    painter.save()
    painter.translate(center)
    painter.rotate(-11)
    painter.setPen(QPen(color, radius/8))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(QPointF(0, 0), radius, radius)
    write(painter, QRectF(-radius, -radius, 2*radius, 2*radius-1), mark, round(radius*1.1), color, BOLD, CENTER)
    painter.restore()


# 会动的一块 ----------------------------------------------------------------
def begin(widget):
    painter = QPainter(widget)
    painter.setRenderHints(SMOOTH)
    return painter


class Painted(QWidget):
    """自己画的一块。play() 时内容分成几条，依次滑上来，条形跟着长出来；停稳以后不再重画，也不占处理器。"""
    BANDS, LATE = 7, .024  # 分几条，每条晚几秒

    def __init__(self, parent=None):
        super().__init__(parent)
        self.come = [Spring(1, PAGE, .004, [self.refresh]) for _ in range(self.BANDS)]
        self.grow = [Spring(1, PAGE, .004, [self.refresh]) for _ in range(self.BANDS)]
        self.turn, self.ink, self.held = 0, ripple(self), press(self)
        if fresh():
            font = self.font()
            font.setFamilies(TEXT)
            self.setFont(font)
        theme.changed.connect(self.update)

    def refresh(self):
        """连影子一起重画。影子和玻璃画在外面那层 Floor 上。"""
        floor = self.parentWidget()
        while floor is not None and not isinstance(floor, Floor):
            floor = floor.parentWidget()
        if floor is None:
            self.update()
        else:
            floor.update(QRect(self.mapTo(floor, QPoint()), self.size()).adjusted(-52, -52, 52, 64))

    def play(self, first=0):
        """从头进一次场。first 是前面已经有几条在动。半路再来一次就重新开始。"""
        self.turn += 1
        moving = self.isVisible() and not clock.still and animations()
        for springs, wait in ((self.come, 0), (self.grow, .05)):
            for i, spring in enumerate(springs):
                spring.jump(not moving)
                if moving:
                    late = wait+min(first+i, self.BANDS)*self.LATE
                    clock.after(late, lambda s=spring, turn=self.turn: turn == self.turn and s.aim(1))

    def glide(self, band):
        """第几条现在离原位多远、有多清楚。"""
        band = min(band, self.BANDS-1)
        x = self.come[band].x
        return (16+min(band, 4))*(1-x), 1. if x == 1 else cut(x*1.5-.22)

    def grown(self, band):
        """第几条里的长条长了多少。"""
        return self.grow[min(band, self.BANDS-1)].x

    def plates(self):
        """要画在底层的玻璃：[(位置, 跟着第几条动, 怎么画)]。"""
        return []

    def hideEvent(self, event):
        for spring in (*self.come, *self.grow):
            spring.jump(1)
        self.held.jump(0)
        self.ink.drops = []
        super().hideEvent(event)


class Floor(QWidget):
    """滚动区里的底层。玻璃和影子都画在这里，影子才不会被每一块自己的边裁断。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parts, self.halos = (), ()
        theme.changed.connect(self.update)

    def paintEvent(self, event):
        dpr, seen = self.devicePixelRatioF(), QRectF(event.rect())
        with begin(self) as painter:
            for part in self.parts:
                if not part.isVisibleTo(self):
                    continue
                at = QPointF(part.mapTo(self, QPoint()))
                for rect, band, look in part.plates():
                    rect = rect.translated(at)
                    far, strength = part.glide(band)
                    if strength > .003 and rect.adjusted(-52, -52, 52, 64).intersects(seen):
                        painter.setOpacity(strength)
                        painter.translate(at.x(), at.y()+far)
                        pane(painter, rect.translated(-at), dpr, **look)
                        painter.translate(-at.x(), -at.y()-far)
            painter.setOpacity(1)
            for button in self.halos:
                area = button.isVisibleTo(self) and button.reach(event.region())
                if area:
                    painter.drawPixmap(area.topLeft(), button._shadow(area))
