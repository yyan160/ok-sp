"""创意工坊的新界面。只摆控件和画作品，目录、账号和操作交给原页面。"""
from dataclasses import replace
from functools import lru_cache
from math import ceil
import re
from time import monotonic

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from ok.ui.qt.kit import Label, icon, theme
from src import workshop_axis
from src.look import axis_preview, glass, style
from src.look.controls import (CENTER, LEFT, SWITCH, Drawn, Menu, Pill, Segments, Select, blend, font, gradient, press,
                               short, solid, squeeze, symbol, tone, wide)
from src.look.motion import LIGHT, PAGE, POP, Spring, clock, cut
from src.look.patching import restore
from src.look.shell import SMOOTH
from src.workshop_cloud import Work
from src.workshop_page import AXES, SORT, STATUS, TITLE, VIEWS, VOTES, WARNING, format_description

EDGE, GAP = 30, 16
RADIUS = glass.KIND['card'][0]


def button(kind, title, run, mark=None):
    b = Pill(kind, title, mark)
    b.clicked.connect(run)
    return b


def words(text, role='secondary'):
    label = Label('', role, word_wrap=True)
    label.setTextFormat(Qt.PlainText)
    label.setText(text)
    label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return label


def description(text):
    label = words('', 'body')
    label.setTextFormat(Qt.RichText)
    label.setText(format_description(text))
    label.setStyleSheet('font-size: 14px')
    return label


def first_sentence(text):
    text = text.strip()
    end = re.search(r'[。！？!?]+[」』”’"]*|(?<!\d)\.(?=\s|$)|[\r\n　]|(?<=\S)(?=【)', text)
    return text[:end.end()].rstrip() if end else text


def scroll(body):
    area = QScrollArea()
    area.setFrameShape(QFrame.NoFrame)
    area.setWidgetResizable(True)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    area.setFocusPolicy(Qt.NoFocus)
    body.setObjectName('scrollContents')
    area.setWidget(body)
    return area


def cover(p, rect, item, images):
    """没上传图片的作品，用类别选远景，用作品标识定日月和山脊的位置。"""
    p.save()
    p.setClipPath(glass.shape(rect, 18))
    picture = images.get(item.revision) if isinstance(item, Work) else None
    if picture:
        source = QRectF(picture.rect())
        # 完整显示原图，宽高比不同的地方留底色。高分屏最多用两个屏幕像素画一个原图像素。
        scale = min(rect.width()/source.width(), rect.height()/source.height(), 2/p.device().devicePixelRatioF())
        target = QRectF(QPointF(), source.size()*scale)
        target.moveCenter(rect.center())
        p.fillRect(rect, tone('well'))
        p.drawPixmap(target, picture, source)
    else:
        p.drawPixmap(rect.topLeft(), landscape(item.id, item.category, getattr(item, 'kind', 'plugin'),
                                             rect.size().toSize(), p.device().devicePixelRatioF(), style.current()))
    p.restore()


@lru_cache(maxsize=32)
def landscape(slug, category, kind, size, dpr, colors):
    picture = QPixmap(size*dpr)
    picture.setDevicePixelRatio(dpr)
    with QPainter(picture) as painter:
        painter.setRenderHints(SMOOTH)
        hills(painter, QRectF(0, 0, size.width(), size.height()), slug, category, kind)
    return picture


def hills(p, rect, slug, category, kind):
    seed = sum((i+1)*ord(c) for i, c in enumerate(slug))*37
    axis = kind == 'axis'
    sky, ink = tone('surface_alt'), tone('text_secondary')
    tint = tone('live' if axis else ('success', 'accent_fixed', 'danger')[(seed+sum(map(ord, category))) % 3])
    wash = QLinearGradient(rect.topLeft(), rect.bottomRight())
    wash.setColorAt(0, blend(sky, tint, .27))
    wash.setColorAt(1, blend(sky, tint, .06))
    p.fillRect(rect, wash)
    p.translate(rect.topLeft())
    h, w = rect.height(), rect.width()
    p.setPen(Qt.NoPen)
    x = (.58 + seed % 22 / 100)*w
    p.setBrush(blend(tone('pill' if glass.dark() else 'window'), tint, .10))
    p.drawEllipse(QPointF(x, .30*h), .15*h, .15*h)
    for j in range(8):
        p.drawEllipse(QPointF(w*((seed+43*j) % 100)/100, h*(.08+(seed*j+7*j) % 26/100)), 1., 1.)
    for i in range(3):
        y = h*(.48 + i*.14)
        peak = w*(.18 + (seed // (i+1)) % 65 / 100)
        path = QPainterPath(QPointF(0, h))
        path.lineTo(0, y)
        if axis:
            path.lineTo(peak, y-h*.32)
            path.lineTo(peak+w*.16, y)
            path.lineTo(w, y-h*.25)
        else:
            path.cubicTo(peak*.5, y+h*.55, peak, y-h*.38, w, y-h*.07)
        path.lineTo(w, h)
        p.fillPath(path, blend(blend(sky, tint, .38), ink, .12+i*.19))
    # 山口的松林，或远处的尖塔。
    p.setBrush(blend(ink, tint, .25))
    if axis or seed % 5 < 2:
        for i in range(8):
            x = ((.06 if seed % 2 else .59) + i*.05)*w
            height = h*(.15+((seed+i*31)**2 % 37)/100)
            tree = QPainterPath()
            tree.setFillRule(Qt.WindingFill)
            for j in range(3):
                y = h-height*(1-j*.24)
                tree.moveTo(x, y)
                tree.lineTo(x+w*(.02+j*.008), y+height*.58)
                tree.lineTo(x-w*(.02+j*.008), y+height*.58)
            p.drawPath(tree)
        return
    p.translate(w*(.24 + seed % 15 / 100), h)
    p.scale(h/120, h/120)
    for i in range(-3, 5):
        x = i*11
        y = -66 if not i else -20-(seed*(i+5)) % 21
        p.drawRect(QRectF(x, y, 10, -y))
        roof = QPainterPath(QPointF(x-1, y))
        roof.lineTo(x+5, y-(20 if not i else 8))
        roof.lineTo(x+11, y)
        p.drawPath(roof)
        for j in (2, 6):
            p.fillRect(QRectF(x+j, y+5, 2, 4), sky)


class Tile(Drawn, QAbstractButton):
    """作品卡和小标签都能单独用键盘点。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.over, self.held = Spring(0, LIGHT, heard=[self.update]), press(self)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.pressed.connect(lambda: self.held.aim(1))
        self.released.connect(lambda: self.held.aim(0, POP))

    def enterEvent(self, event):
        self.over.aim(1)

    def leaveEvent(self, event):
        self.over.aim(0)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            return self.click()
        super().keyPressEvent(event)


class Chip(Tile):
    def __init__(self, text, run, parent=None):
        super().__init__(parent)
        self.setText(text)
        self.setAccessibleName(text)
        self.clicked.connect(run)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def sizeHint(self):
        return QSize(ceil(wide(self.text(), 13, 600))+26, 30)

    def paintEvent(self, event):
        rect = QRectF(self.rect())
        with self.start() as p:
            squeeze(p, rect, self.held)
            fill = tone('tile' if style.current() == (glass.PLAIN, False) else 'control')
            solid(p, rect, 15, gradient(rect) if self.isChecked() else fill)
            if self.over.x:
                p.setOpacity(cut(self.over.x))
                solid(p, rect, 15, tone('tile'))
                p.setOpacity(1)
            p.setFont(font(13, 600 if self.isChecked() else 400))
            p.setPen(tone('ink' if self.isChecked() else 'text'))
            p.drawText(rect, CENTER, self.text())
            self.ring(p, rect, 15)


class Views(Segments):
    def set_current(self, i, animate=True):
        super().set_current(i, animate)
        self.setAccessibleName('浏览范围，'+self.options[i]+'，用左右键选择')


class Sort(Select):
    def currentData(self):
        return SORT[self.index][1]


class Search(QLineEdit):
    def __init__(self):
        super().__init__()
        self.setTextMargins(22, 0, 0, 0)
        self.setPlaceholderText('作品名、作者、标签或分享码 SP-123')
        self.setAccessibleName('搜索作品')
        clear = self.addAction(icon('x', 'text_secondary'), QLineEdit.TrailingPosition)
        clear.setText('清空搜索')
        clear.setVisible(False)
        clear.triggered.connect(self.clear)
        self.textChanged.connect(lambda text: clear.setVisible(bool(text)))
        self.setFixedHeight(40)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as p:
            icon('search', 'text_secondary').paint(p, 14, 12, 16, 16)


class Types(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page, self.value, self.names, self.chips = page, '', None, []
        self.setFixedHeight(30)
        self.more = Chip('更多类型', self.open, self)

    def currentData(self):
        return self.value

    def fill(self, names):
        if names == self.names:
            return
        for chip in self.chips:
            chip.hide()
            chip.deleteLater()
        self.names, self.chips = names, []
        if self.value not in names:
            self.value = ''
        previous = self.page.gallery.clear
        for value in ['', *names]:
            chip = Chip(value or '全部类型', lambda _=False, v=value: self.pick(v), self)
            chip.setCheckable(True)
            chip.resize(chip.sizeHint())
            self.chips.append(chip)
            QWidget.setTabOrder(previous, chip)
            previous = chip
        QWidget.setTabOrder(previous, self.more)
        self.place()

    def place(self):
        x, full, selected = 0, False, False
        self.more.resize(82, 30)
        for i, chip in enumerate(self.chips):
            chip.setChecked(self.value == (self.names[i-1] if i else ''))
            limit = self.width() - (self.more.width()+8 if i < len(self.names) else 0)
            full = full or x+chip.width() > limit
            chip.setVisible(not full)
            if not full:
                chip.move(x, 0)
                x += chip.width()+8
            elif chip.isChecked():
                selected = True
        self.more.move(x, 0)
        self.more.setVisible(full)
        self.more.setText(short(self.value, 13, 400, 54) if selected else '更多类型')
        self.more.setAccessibleName('更多类型，当前选择 '+(self.value or '全部类型'))

    def resizeEvent(self, event):
        self.place()

    def open(self):
        current = self.names.index(self.value)+1 if self.value else 0
        menu = Menu(self.more, ['全部类型', *self.names], current, lambda i: self.pick(self.names[i-1] if i else ''))
        menu.setAccessibleName('作品类型')
        menu.popup()

    def pick(self, value):
        self.value = value
        self.place()
        self.page.filter()


def author(item):
    return '@'+item.author if isinstance(item, Work) else item.repo or '随包示例'


def number(n):
    if n < 10000:
        return str(n)
    value, unit = (n/10**8, '亿') if n >= 10**8 else (n/10000, '万')
    return f'{value:.1f}{unit}' if value < 100 else f'{value:.0f}{unit}'


@lru_cache(maxsize=16)
def metric_icon(mark, color, dpr):
    return icon(mark, color).pixmap(QSize(14, 14), dpr)


def card_cover(width):
    w = min(320, width-18)
    return QRectF((width-w)/2, 9, w, w*3/5)


class Card(Tile):
    def __init__(self, page):
        super().__init__(page.content)
        self.page, self.item = page, None
        self.clicked.connect(self.open)
        self.tag = Chip('', lambda: page.gallery.filter_tag(self.item.tags[0]), self)
        self.tag.hide()
        self.action = Chip('', lambda: self.run(), self)
        self.action.setMinimumWidth(66)
        self.rise = Spring(1, PAGE, heard=[self.update])

    def open(self):
        self.setFocus()
        self.page.details(self.item)

    def bind(self, item):
        if item != self.item:
            self.item = item
            self.summary = first_sentence(item.description)
            self.setAccessibleName('作品详情 '+item.name+' '+author(item))
            text = item.description
            if isinstance(item, Work):
                text += f'，下载 {item.downloads}，赞 {item.likes}，评分 {item.rating or "暂无"}'
            self.setAccessibleDescription(text)
            self.rise.jump(0)
            self.rise.aim(1)
            tags = getattr(item, 'tags', ())
            self.tag.setVisible(bool(tags))
            if tags:
                self.tag.setAccessibleName('按标签筛选 '+tags[0])
        actions = self.page.gallery.actions_by_work
        if item not in actions:
            actions[item] = self.page.action(item)
        label, self.run, tip = actions[item]
        self.action.setText('安装中' if item == self.page.gallery.installing else label)
        self.action.setEnabled(bool(self.run))
        self.action.setToolTip(tip)
        self.action.setAccessibleName(self.action.text()+' '+item.name)
        self.place()
        self.show()
        self.update()

    def place(self):
        self.action.resize(self.action.sizeHint())
        self.action.move(self.width()-18-self.action.width(), self.height()-45)
        if not self.tag.isHidden():
            self.tag.setText(short('#'+self.item.tags[0], 13, 600, self.width()//3-26))
            self.tag.resize(self.tag.sizeHint())
            self.tag.move(self.width()-14-self.tag.width(), self.height()-114)

    def resizeEvent(self, event):
        self.place()

    def paintEvent(self, event):
        item, w, h, d = self.item, self.width(), self.height(), self.devicePixelRatioF()
        with self.start() as p:
            rect = QRectF(self.rect())
            squeeze(p, rect, self.held, .016)
            p.translate(0, (1-self.rise.x)*10)
            if self.over.x:
                p.setOpacity(.55*cut(self.over.x))
                solid(p, rect, RADIUS, tone('tile'))
                p.setOpacity(1)
            cover(p, card_cover(w), item, self.page.images)
            if event.rect().bottom() < h-135:
                self.ring(p, rect, RADIUS)
                return
            author_width = w-36 if self.tag.isHidden() else self.tag.x()-24
            for y, text, px, weight, color, room in (
                    (h-137, item.name, 17, 600, 'text', w-36),
                    (h-111, author(item)+' · '+item.category, 13, 400, 'text_secondary', author_width),
                    (h-83, self.summary, 13, 400, 'text', w-36)):
                p.setPen(tone(color))
                p.setFont(font(px, weight))
                p.drawText(QRectF(18, y, room, 23), LEFT, short(text, px, weight, room))
            if isinstance(item, Work):
                x = 18
                metrics = [('download', number(item.downloads)), ('heart', number(item.likes)),
                           ('star', f'{item.rating:.1f}' if item.rating else '—')]
                space = (self.action.x()-26-sum(18+wide(value, 12) for _, value in metrics))/2
                for mark, value in metrics:
                    color = tone('text_secondary')
                    if mark == 'star':
                        symbol(p, mark, color, 15, x+7, h-30, d)
                    else:
                        p.drawPixmap(QPointF(x, h-37), metric_icon(mark, color.name(), d))
                    p.setPen(color)
                    p.setFont(font(12))
                    p.drawText(QRectF(x+18, h-42, 56, 24), LEFT, value)
                    x += 18+min(12, max(3, space))+wide(value, 12)
            else:
                p.setFont(font(13))
                p.setPen(tone('text_secondary'))
                p.drawText(QRectF(18, h-42, w-120, 24), LEFT, 'v'+item.version.lstrip('v'))
            self.ring(p, rect, RADIUS)


class Grid(QWidget):
    def __init__(self):
        super().__init__()
        self.cards, self.loading, self.count = [], False, 0
        self.warm = None

    def place(self):
        self.columns = min(4, max(2, (self.width()-2*EDGE+GAP)//310))
        self.widths = (self.width()-2*EDGE+GAP)/self.columns
        self.high = round(card_cover(self.widths-GAP).height())+154
        self.setMinimumHeight(ceil(self.count/self.columns)*(self.high+GAP)+GAP)
        for i, card in enumerate(self.cards):
            card.setVisible(i < self.count and not self.loading)
            if i < self.count:
                card.setGeometry(self.box(i).toRect())
        self.update()

    def box(self, i):
        row, col = divmod(i, self.columns)
        return QRectF(EDGE+col*self.widths, GAP+row*(self.high+GAP), self.widths-GAP, self.high)

    def resizeEvent(self, event):
        self.place()

    def paintEvent(self, event):
        if self.warm:
            clock.work(self.warm)
            self.warm = None
        with QPainter(self) as p:
            p.setRenderHints(SMOOTH)
            for i in range(self.count):
                rect = self.box(i)
                if not rect.adjusted(-24, -24, 24, 24).intersects(QRectF(event.rect())):
                    continue
                if self.loading:
                    solid(p, rect, RADIUS, tone('well'))
                    solid(p, card_cover(rect.width()).translated(rect.topLeft()), 18, tone('tile'))
                    for y, w in [(132, 140), (105, 90), (77, rect.width()-54), (36, 115)]:
                        solid(p, QRectF(rect.x()+18, rect.bottom()-y, w, 12), 6, tone('tile'))
                else:
                    glass.plate(p, rect, 'card', self.devicePixelRatioF())


class Fade(QWidget):
    """把窗口或详情的底图渐渐铺回列表末端。滚到最后一行就让开。"""

    def __init__(self, area, panel=None):
        super().__init__(area)
        self.panel = panel
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.bar = area.verticalScrollBar()
        self.bar.valueChanged.connect(self.place)
        self.bar.rangeChanged.connect(self.place)
        area.viewport().installEventFilter(self)
        self.key = None
        self.place()

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Resize:
            self.place()
        return False

    def place(self):
        view = self.parentWidget().viewport()
        self.setGeometry(0, view.height()-36, view.width(), 36)
        self.setVisible(self.bar.value() < self.bar.maximum())

    def paintEvent(self, event):
        d, win = self.devicePixelRatioF(), self.panel or self.window()
        key = self.size(), d, self.mapTo(win, QPoint()), win.size(), style.current()
        if key != self.key:
            self.key = key
            self.strip = self.make_strip(win, d)
        with QPainter(self) as p:
            p.drawPixmap(0, 0, self.strip)

    def make_strip(self, win, d):
        strip = QPixmap(self.size()*d)
        strip.setDevicePixelRatio(d)
        strip.fill(Qt.transparent)
        with QPainter(strip) as p:
            if self.panel:
                box = QRectF(win.rect()).translated(-self.mapTo(win, QPoint()))
                p.fillRect(self.rect(), tone('surface'))
                glass.plate(p, box, 'panel', d)
            elif hasattr(win, 'look_paint'):
                p.translate(-self.mapTo(win, QPoint()))
                win.look_paint(p)
                p.resetTransform()
            else:
                p.fillRect(self.rect(), tone('window'))
            p.setCompositionMode(QPainter.CompositionMode_DestinationIn)
            fade = QLinearGradient(0, 0, 0, self.height())
            fade.setColorAt(0, Qt.transparent)
            fade.setColorAt(1, Qt.black)
            p.fillRect(self.rect(), fade)
        return strip


class Notice(Label):
    changed = Signal(str)

    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))
        self.changed.emit(text)


def pairing_code():
    label = Notice('', 'mono')
    label.setTextFormat(Qt.PlainText)
    label.setStyleSheet('font-family: Consolas, Menlo, "DejaVu Sans Mono", monospace; '
                        'font-size: 32px; font-weight: 700; letter-spacing: 3px')
    return label


class Message(QWidget):
    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(SMOOTH)
            box = QRectF(0, 0, min(self.width()-60, 480), 152)
            box.moveCenter(QRectF(self.rect()).center())
            glass.plate(p, box, 'panel', self.devicePixelRatioF())


class LocalCard(QWidget):
    def __init__(self, row):
        super().__init__()
        self.row = row

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(SMOOTH)
            p.setClipPath(glass.shape(QRectF(self.rect()), RADIUS))
            glass.plate(p, QRectF(self.rect()), 'card', self.devicePixelRatioF())
            box = QRectF(16, 16, 128, self.height()-32)
            p.setClipPath(glass.shape(box, 18))
            hills(p, box, self.row.work, '战斗轴', self.row.kind)


class Gallery:
    size = 12
    local_card = LocalCard

    @staticmethod
    def local_button(label, primary):
        return Pill('go' if primary else 'glass', label)

    def __init__(self, page, manage, website):
        self.page, self.sheet, self.installing, self.tag = page, None, None, ''
        self.actions_by_work = {}
        self.body = QWidget(page)
        self.resize()
        outer = QVBoxLayout(self.body)
        outer.setContentsMargins(0, 20, 0, 14)
        outer.setSpacing(0)

        def row(bottom=0):
            box = QHBoxLayout()
            box.setContentsMargins(EDGE, 0, EDGE, bottom)
            box.setSpacing(10)
            outer.addLayout(box)
            return box

        head = row(18)
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(Label(TITLE, 'display'))
        titles.addWidget(words(WARNING))
        head.addLayout(titles, 1)
        page.account = button('glass', '登录', page.login)
        head.addWidget(page.account)
        self.actions = (page.local_import, manage, website)
        self.more = button('round', '', self.menu, 'dots')
        self.more.setAccessibleName('更多操作')
        self.more.setToolTip('更多操作')
        head.addWidget(self.more)
        page.share = button('go', '分享作品', lambda: website('?share=1'), 'plus')
        head.addWidget(page.share)
        self.tools = tools = row(12)
        page.view = Views([text for text, _ in VIEWS], height=42)
        page.view.set_current(0, False)
        page.view.picked.connect(page.fetch)
        tools.addWidget(page.view)
        page.search = Search()
        page.search.textChanged.connect(page.filter)
        page.search.returnPressed.connect(page.find)
        tools.addWidget(page.search, 1)
        self.filters = filters = row()
        self.clear = Chip('', lambda: self.filter_tag(''))
        self.clear.hide()
        filters.addWidget(self.clear)
        page.category = Types(page)
        filters.addWidget(page.category, 1)
        page.sort = Sort([title for title, _ in SORT])
        page.sort.setAccessibleName('排序')
        page.sort.picked.connect(page.rebuild)
        filters.addWidget(page.sort)
        page.refresh = button('soft', '刷新', page.fetch, 'reset')
        filters.addWidget(page.refresh)

        note = row()
        page.info = Notice('', 'secondary', word_wrap=True)
        page.info.setTextFormat(Qt.PlainText)
        page.info.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.retry = button('soft', '重试', page.fetch, 'reset')
        note.addWidget(page.info, 1)
        note.addWidget(self.retry)
        self.message = Message()
        center = QVBoxLayout(self.message)
        center.setSpacing(14)
        center.addStretch()
        self.heading = Label('', 'title')
        self.code = pairing_code()
        self.hint = Label('', 'subtitle')
        self.login = button('glass', '使用 GitHub 登录', page.login)
        for widget in (self.heading, self.code, self.hint, self.login):
            center.addWidget(widget, 0, Qt.AlignHCenter)
        center.addStretch()
        outer.addWidget(self.message, 1)
        page.content = Grid()
        page.scroll = scroll(page.content)
        outer.addWidget(page.scroll, 1)
        page.library_area(outer)
        self.footer = QWidget()
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(EDGE, 10, EDGE, 0)
        self.position = Label('', 'body')
        footer.addWidget(self.position)
        footer.setSpacing(12)
        page.count = words('')
        footer.addWidget(page.count, 1)
        page.prev = button('soft', '上一页', lambda: page.filter(offset=page.offset-self.size), 'back')
        page.next = button('soft', '下一页', lambda: page.filter(offset=page.offset+self.size), 'next')
        footer.addWidget(page.prev)
        footer.addWidget(page.next)
        outer.addWidget(self.footer)
        page.content.warm = self.warm = self.prepare()
        self.timer = QTimer(self.body, interval=1000)
        self.timer.timeout.connect(self.tick)
        restore(page, self.undo)

    def library_mode(self, visible):
        self.loaded()
        self.message.hide()
        self.footer.setVisible(not visible)
        self.clear.setVisible(not visible and bool(self.tag))
        self.tools.setAlignment(self.page.view, Qt.AlignLeft if visible else Qt.Alignment())
        (self.tools if visible else self.filters).addWidget(self.page.refresh, 0, Qt.AlignRight)

    def add_card(self):
        cards = self.page.content.cards
        card = Card(self.page)
        card.hide()
        QWidget.setTabOrder(cards[-1].action if cards else self.page.refresh, card)
        QWidget.setTabOrder(card, card.tag)
        QWidget.setTabOrder(card.tag, card.action)
        cards.append(card)

    def prepare(self):
        # 先出首屏，等目录时再补阴影和余下的卡片。
        page = self.page
        self.fade = Fade(page.scroll)
        for widget in (page.account, self.more, page.share, page.view, self.login):
            widget.cast()
            widget.around()
            yield
        while len(page.content.cards) < self.size:
            self.add_card()
            yield

    def undo(self):
        page = self.page
        page.content.warm = None
        clock.drop(self.warm)
        if self.sheet:
            self.sheet.detach()
            self.sheet.hide()
            self.sheet.deleteLater()
        self.timer.stop()
        self.body.hide()
        self.body.deleteLater()
        page.gallery = None
        page.original()
        page.reset_tab()
        page.count_updates(page.entries)
        page.categories()
        page.info.setText(WARNING)
        page.rebuild()

    def resize(self):
        self.body.setGeometry(self.page.rect())

    def header(self, count):
        self.installed = count
        title = '@'+self.page.user if self.page.user else '登录'
        self.page.account.set(short(title, 13, 400, 160))
        self.page.account.setAccessibleName(title)
        self.page.account.setToolTip(title if self.page.user else '使用 GitHub 登录')

    def menu(self):
        names = ['导入 ZIP', f'管理已安装 ({self.installed})', '工坊网站']
        menu = Menu(self.more, names, picked=lambda i: self.actions[i]())
        menu.setAccessibleName('、'.join(names))
        menu.popup()

    def filter_tag(self, tag):
        self.tag = tag
        self.clear.setText('#'+tag+'  ×')
        self.clear.setAccessibleName('移除标签 '+tag)
        self.clear.setVisible(bool(tag))
        self.page.filter()
        (self.clear if tag else self.page.search).setFocus(Qt.TabFocusReason)

    def show(self, text='', login=False, heading=''):
        self.message.setVisible(bool(text))
        self.heading.setText(heading)
        self.heading.setVisible(bool(heading))
        self.hint.setText(text)
        self.login.setVisible(login)
        for widget in (self.page.search, self.clear, self.page.category, self.page.sort):
            widget.setEnabled(not (login or self.page.login_key or self.page.content.loading))
        self.page.scroll.setVisible(not text)
        self.footer.setVisible(not text and not self.page.content.loading)

    def display(self, current, total):
        page, grid = self.page, self.page.content
        if grid.loading or page.login_key or not self.login.isHidden():
            return
        if self.sheet:
            self.sheet.refresh()
        self.position.setText(f'第 {page.offset//self.size+1} 页')
        page.count.setText(f'共 {total} 件作品')
        while len(grid.cards) < len(current):
            self.add_card()
        page.rows = list(zip(current, grid.cards))
        for item, card in page.rows:
            card.bind(item)
        grid.count = len(current)
        grid.place()
        if page.tab != 'all' and not page.user:
            self.request_login()
        elif current:
            self.show()
        elif page.items:
            self.show('换个关键词或类型试试。', heading='没有匹配的作品')
        else:
            heading, tip = {'mine': ('还没有投稿', '点右上角的「分享作品」发布第一件吧。'),
                            'saved': ('还没有收藏', '喜欢的作品可以在详情里收藏。'),
                            'follow': ('还没有订阅', '在作品详情里点「订阅」就能在这里找到它。')}[page.tab]
            self.show(tip, heading=heading)

    def loaded(self):
        self.page.content.loading = False
        self.retry.hide()
        self.code.hide()
        self.login.hide()
        self.page.info.setText('')

    def loading(self):
        self.loaded()
        grid = self.page.content
        grid.loading, grid.count = True, self.size
        grid.place()
        self.show()

    def offline(self):
        self.loaded()
        self.page.info.setText('连不上工坊，下面只是助手里已有的作品。有的网络打不开工坊，换个网络或开代理后再点「重试」。')
        self.retry.show()
        self.page.content.count = len(self.page.rows)
        self.page.content.place()
        if self.page.rows:
            self.show()
        else:
            self.display([], 0)

    def request_login(self):
        self.retry.hide()
        self.page.info.setText('')
        self.show('登录后就能查看你的'+self.page.view.options[self.page.view.current][2:]+'。', True)

    def pair(self, code):
        self.code.setText(code)
        if self.sheet:
            self.sheet.busy(bool(code))
            self.sheet.code.setText(code)
            if self.sheet.login_target:
                self.sheet.login.setVisible(not code)
                if code:
                    self.sheet.reveal(self.sheet.login_target)
        for widget in (self.page.view, self.page.refresh):
            widget.setEnabled(not code)
        if code:
            self.retry.hide()
            self.page.info.setText('')
            self.timer.start()
            self.tick()
        else:
            self.timer.stop()
            if self.page.tab == 'installed':
                self.page.library_mode(True)
            elif self.page.view.current:
                self.request_login()
            else:
                if self.page.rows:
                    self.show()
                else:
                    self.display([], 0)

    def tick(self):
        left = max(0, ceil(self.page.deadline-monotonic()))
        self.show(f'请在浏览器中核对配对码，剩余 {left//60}:{left%60:02d}。')
        if self.sheet:
            self.sheet.note.setText(self.hint.text())

    def busy(self, value):
        if self.sheet:
            self.sheet.busy(value)
        if not value:
            self.installing = None
        for item, card in self.page.rows:
            if self.installing == item or card.action.text() == '安装中':
                card.bind(item)

    def cover_ready(self, revision):
        for item, card in self.page.rows:
            if getattr(item, 'revision', None) == revision:
                card.update()
        if self.sheet:
            self.sheet.banner.update()

    def details(self, item):
        self.sheet = Details(self, item)
        self.sheet.open()
        if isinstance(item, Work) and item.cover and item.revision not in self.page.images:
            self.page.load_covers([item])


class Banner(QWidget):
    def __init__(self, item, images):
        super().__init__()
        self.item, self.images = item, images

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(SMOOTH)
            cover(p, QRectF(self.rect()), self.item, self.images)


class Stars(Tile):
    """移动只预览，点下或按回车才提交。"""

    def __init__(self, rate):
        super().__init__()
        self.current = self.value = 0
        self.pending = None
        self.setFixedSize(150, 34)
        self.setMouseTracking(True)
        self.setAccessibleDescription('方向键选星，回车评分，再选当前星数可撤回')
        self.clicked.connect(lambda: rate(0 if self.value == self.current and self.current else self.value or 1))

    def show_value(self, value):
        self.value = value
        self.setAccessibleName(f'评分 {value} 星' if value else '尚未评分')
        self.update()

    def mouseMoveEvent(self, event):
        self.show_value(min(5, max(1, 1+int(event.position().x()//30))))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        self.show_value(1+int(event.position().x()//30))
        super().mousePressEvent(event)

    def leaveEvent(self, event):
        self.show_value(self.pending or self.current)
        super().leaveEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Left, Qt.Key_Down, Qt.Key_Right, Qt.Key_Up):
            step = 1 if event.key() in (Qt.Key_Right, Qt.Key_Up) else -1
            return self.show_value(min(5, max(1, self.value+step)))
        super().keyPressEvent(event)

    def paintEvent(self, event):
        with self.start() as p:
            rect = QRectF(self.rect())
            squeeze(p, rect, self.held)
            for i in range(5):
                color = tone('accent_fixed' if i < self.value else 'switch_off')
                symbol(p, 'star', color, 26, 15+i*30, 17, self.devicePixelRatioF())
            self.ring(p, rect, 12)


class Vote(Tile):
    def __init__(self, key, title, choose):
        super().__init__()
        self.key, self.title = key, title
        self.on = Spring(0, SWITCH, heard=[self.update])
        self.clicked.connect(lambda: choose(key))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def bind(self, item):
        on = getattr(item, self.key)
        self.on.aim(on) if self.isVisible() else self.on.jump(on)
        title = ('已赞' if self.key == 'liked' else '已'+self.title) if on else self.title
        count = '  '+number(item.likes) if self.key == 'liked' else ''
        self.setText(title+count)
        self.setAccessibleName(('取消' if on else '')+self.title+count)
        self.updateGeometry()
        self.update()

    def sizeHint(self):
        return QSize(ceil(wide(self.text(), 13, 600))+52, 34)

    def paintEvent(self, event):
        k, rect = cut(self.on.x), QRectF(self.rect())
        color = blend(tone('text'), tone('live'), k)
        with self.start() as p:
            squeeze(p, rect, self.held)
            solid(p, rect, 17, blend(tone('tile'), tone('live_soft'), k))
            if self.over.x:
                p.setOpacity(cut(self.over.x))
                solid(p, rect, 17, tone('tile'))
                p.setOpacity(1)
            p.save()
            p.translate(21, 17)
            p.scale(1+self.on.x*.12, 1+self.on.x*.12)
            path = QPainterPath()
            if self.key == 'liked':
                path.moveTo(0, 6)
                path.cubicTo(-14, -3, -5, -10, 0, -5)
                path.cubicTo(5, -10, 14, -3, 0, 6)
            elif self.key == 'saved':
                path.moveTo(0, 3)
                for x, y in [(-5, 7), (-5, -7), (5, -7), (5, 7)]:
                    path.lineTo(x, y)
            else:
                path.moveTo(-7, 4)
                path.cubicTo(-3, 0, -8, -6, 0, -7)
                path.cubicTo(8, -6, 3, 0, 7, 4)
                p.setPen(QPen(color, 2, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(-1, 7, 1, 7)
            path.closeSubpath()
            p.setPen(QPen(color, 1.5, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            p.setOpacity(k)
            p.fillPath(path, color)
            p.restore()
            p.setFont(font(13, 600 if k > .5 else 400))
            p.setPen(color)
            p.drawText(rect.adjusted(36, 0, 0, 0), LEFT, self.text())
            self.ring(p, rect, 17)


class Primary(Pill):
    """不可点击时保留字的对比度，关掉光晕。"""

    def halo(self, p):
        if self.isEnabled():
            super().halo(p)

    def mood(self):
        return self.isEnabled(), super().mood()

    def paintEvent(self, event):
        if self.isEnabled():
            return super().paintEvent(event)
        with self.start() as p:
            rect = QRectF(self.rect())
            solid(p, rect, rect.height()/2, tone('live_soft'))
            self._words(p, rect, tone('live'), self.devicePixelRatioF())


class Details(QWidget):
    """详情只盖住工坊。收起时把焦点还给打开它的作品。"""

    def __init__(self, gallery, item):
        page = gallery.page
        super().__init__(page)
        self.gallery, self.item, self.stats = gallery, item, item
        self.running = False
        self.source = next((card for work, card in page.rows if work == item), page.search)
        self.grow = Spring(0, PAGE, heard=[self.place])
        self.panel = QWidget(self)
        self.setAccessibleName('作品详情 '+item.name)
        outer = QVBoxLayout(self.panel)
        outer.setContentsMargins(24, 18, 24, 20)
        outer.setSpacing(12)
        line = QHBoxLayout()
        self.back = button('soft', '返回', self.dismiss, 'back')
        line.addWidget(self.back)
        line.addStretch()
        cloud = isinstance(item, Work)
        if cloud:
            line.addWidget(Label(item.code, 'strong'))
            line.addWidget(button('soft', '复制分享码', lambda: self.choose('copy')))
        outer.addLayout(line)
        content = QWidget()
        self.scroll = scroll(content)
        self.fade = Fade(self.scroll, self.panel)
        self.scroll.setFocusPolicy(Qt.TabFocus)
        self.scroll.setAccessibleName('作品说明')
        outer.addWidget(self.scroll, 1)
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(10)
        self.head = QHBoxLayout()
        body.addLayout(self.head)
        self.banner = Banner(item, page.images)
        self.head.addWidget(self.banner, 0, Qt.AlignCenter)
        info = QVBoxLayout()
        info.setSpacing(6)
        info.setAlignment(Qt.AlignVCenter)
        self.head.addLayout(info)
        title = words(item.name, 'display')
        title.setStyleSheet('font-size: 22px; font-weight: 700')
        info.addWidget(title)
        kind = '插件' if not cloud or item.is_plugin else '数据作品'
        meta = dict.fromkeys([author(item), item.category, kind])
        info.addWidget(words(' · '.join(meta)+' v'+item.version.lstrip('v')))
        self.buttons = {}
        if cloud and item.status == 'published':
            self.votes(info, body)
        body.addWidget(description(item.description))
        self.preview_content = None
        self.preview_box = QVBoxLayout()
        body.addLayout(self.preview_box)
        if cloud and item.tags:
            line, used = None, 0
            for tag in dict.fromkeys(item.tags):
                chip = Chip('#'+tag, lambda _=False, t=tag: self.filter_tag(t))
                chip.setAccessibleName('按标签筛选 '+tag)
                if not line or used+chip.sizeHint().width() > 500:
                    line, used = QHBoxLayout(), 0
                    line.setAlignment(Qt.AlignLeft)
                    body.addLayout(line)
                line.addWidget(chip)
                used += chip.sizeHint().width()+10
        if cloud and item.notes:
            body.addWidget(Label('更新说明', 'strong'))
            body.addWidget(description(item.notes))
        if cloud and item.reason:
            body.addWidget(Label('审核说明', 'strong'))
            body.addWidget(words(item.reason))
        unsupported = cloud and not item.is_plugin and item.status == 'published' and not page.preview_action(item)[1]
        if not item.compatible or unsupported:
            body.addWidget(words('请升级助手，作者要求的最低版本为 '+item.minimum, 'strong'))
        self.more = button('soft', '更多信息', self.expand, 'next')
        self.more.setCheckable(True)
        body.addWidget(self.more, 0, Qt.AlignLeft)
        details = ['最低版本 '+item.minimum]
        if cloud:
            details.append(STATUS[item.status])
            if not item.is_plugin:
                details.append(f'格式 {item.kind} v{item.schema}')
        self.extra = words('   ·   '.join(details))
        if item.sha256:
            self.extra.setText(self.extra.text()+'\nSHA-256\n'+item.sha256)
        self.extra.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.extra.hide()
        body.addWidget(self.extra)
        body.addStretch()
        self.login_target = None
        self.login = button('soft', '使用 GitHub 登录', page.login)
        self.login.hide()
        outer.addWidget(self.login, 0, Qt.AlignLeft)
        line = QHBoxLayout()
        self.code = pairing_code()
        line.addWidget(self.code)
        axis = cloud and (item.kind, item.schema) in AXES
        self.note = Notice('', 'caption' if axis else 'secondary', word_wrap=True)
        self.note.setTextFormat(Qt.PlainText)
        self.note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        page.info.changed.connect(self.note.setText)
        if not axis:
            line.addWidget(self.note, 1)
        outer.addLayout(line)
        line = QHBoxLayout()
        self.link = None
        if cloud or item.repo:
            self.link = button('soft', '版本与评论' if cloud else '查看来源', lambda: self.choose('web'))
            line.addWidget(self.link)
        if axis:
            self.install_notice = words(workshop_axis.INSTALL_NOTICE, 'caption')
            self.install_notice.hide()
            messages = QVBoxLayout()
            for label in (self.note, self.install_notice):
                label.setMaximumWidth(234)
                label.setAlignment(Qt.AlignCenter)
                messages.addWidget(label)
            line.addStretch()
            line.addLayout(messages, 4)
        line.addStretch()
        if not cloud or item.is_plugin:
            line.addWidget(Label(WARNING, 'secondary'))
        self.action = Primary('go')
        self.action.clicked.connect(self.activate)
        line.addWidget(self.action)
        outer.addLayout(line)
        self.action.cast()
        self.refresh()
        for widget in (self.back, self.scroll, self.action, self.more, self.link):
            if widget:
                widget.installEventFilter(self)
        self.panel.installEventFilter(self)
        page.installEventFilter(self)

    def eventFilter(self, obj, event):
        # 收起时工坊已交还给玩家，遮罩仍要跟着页面一起变大变小。
        if event.type() == QEvent.Resize and obj is self.gallery.page:
            self.setGeometry(obj.rect())
        if event.type() == QEvent.LayoutRequest and obj is self.panel:
            self.place()
        if event.type() in (QEvent.FocusIn, QEvent.FocusOut):
            self.update()
        if event.type() == QEvent.KeyPress:
            last = self.action if self.action.isEnabled() else self.link or self.more
            if obj is last and event.key() == Qt.Key_Tab:
                self.back.setFocus(Qt.TabFocusReason)
                return True
            if obj is self.back and event.key() == Qt.Key_Backtab:
                last.setFocus(Qt.BacktabFocusReason)
                return True
            if obj is self.action and event.key() in (Qt.Key_Return, Qt.Key_Enter):
                self.action.click()
                return True
        return False

    def votes(self, info, body):
        line = QHBoxLayout()
        self.stars = Stars(lambda n: self.choose('stars', n))
        line.addWidget(self.stars)
        self.average = Label('', 'strong')
        line.addWidget(self.average)
        line.addStretch()
        info.addLayout(line)
        line = QHBoxLayout()
        line.setSpacing(16)
        self.downloads = Label('', 'secondary')
        line.addWidget(self.downloads)
        self.count = Label('', 'secondary')
        line.addWidget(self.count)
        line.addStretch()
        info.addLayout(line)
        line = QHBoxLayout()
        line.setSpacing(8)
        for key, title in VOTES:
            self.buttons[key] = Vote(key, title, self.choose)
            line.addWidget(self.buttons[key])
        line.addStretch()
        body.addLayout(line)

    def refresh(self):
        page = self.gallery.page
        if self.buttons:
            # 分享码作品可能不在目录中。只更新互动信息，安装仍用打开时的版本。
            if self.gallery.sheet is self:
                self.stats = next((p for p in page.items if isinstance(p, Work) and p.revision == self.item.revision
                                   and p.number == self.item.number), self.stats)
            self.show_votes()
            if page.user and not self.login.isHidden():
                self.login.hide()
                self.login_target.setFocus(Qt.TabFocusReason)
        if self.preview_content is None:
            self.label, self.run, tip = page.action(self.item)
            if isinstance(self.item, Work) and self.item.status != 'published' and not self.run:
                self.label, tip = '暂不可用', ''
            self.action.setToolTip(tip)
        self.busy(page.running)

    def show_votes(self):
        item = self.stats
        for button in self.buttons.values():
            button.bind(item)
        self.stars.current = item.stars
        self.stars.show_value(self.stars.pending or item.stars)
        self.average.setText(f'{item.rating:.1f}' if item.ratings else '暂无评分')
        self.count.setText(f'{number(item.ratings)} 人评分' if item.ratings else '')
        self.downloads.setText(f'{number(item.downloads)} 次下载')

    def voted(self, key, value):
        changes = {key: value if key == 'stars' else bool(value)}
        if key == 'liked':
            changes['likes'] = max(0, self.stats.likes+value-int(self.stats.liked))
        self.stats = replace(self.stats, **changes)
        self.show_votes()

    def choose(self, choice, rating=None):
        page = self.gallery.page
        if (choice == 'stars' or choice in self.buttons) and not page.user:
            if choice == 'stars':
                self.stars.pending = rating
                self.login_target = self.stars
                title = f'评 {rating} 星' if rating else '撤回评分'
            else:
                self.login_target = self.buttons[choice]
                title = self.login_target.title
            self.login.set('使用 GitHub 登录后可'+title)
            self.login.show()
            self.login.setFocus(Qt.TabFocusReason)
            self.reveal(self.login_target)
            return
        if choice == 'stars':
            self.stars.pending = None
        page.choose(self.stats, choice, rating)

    def busy(self, value):
        if not value:
            self.running = False
        for widget in (self.login, *self.buttons.values()):
            widget.setEnabled(not value)
        if self.buttons:
            self.stars.setEnabled(not value)
            if not value:
                self.stars.show_value(self.stars.pending or self.stars.current)
        label = self.label
        if self.running:
            label = '安装中' if self.preview_content else label+'中'
            mark = 'clock'
        elif label in ('已安装', '待重启', '已预览'):
            mark = 'tick'
        else:
            mark = 'next' if self.run else 'bang'
        self.action.set(label, mark)
        self.action.setEnabled(bool(self.run) and not value)

    def activate(self):
        self.running = True
        self.run()
        self.running = self.gallery.page.running

    def preview(self, value, saver):
        if (self.item.kind, self.item.schema) in AXES:
            self.preview_content = axis_preview.build(value, self.scroll, self.item.name)
            self.preview_box.addWidget(self.preview_content)
            axis_preview.tab_after(self.buttons['follow'], self.preview_content.cells)
            self.install_notice.show()
            self.preview_content.show()
            self.place()
        else:
            self.preview_content = words(value, 'body')
            self.preview_box.addWidget(self.preview_content)
            self.reveal(self.preview_content)
        if saver:
            self.action.setToolTip('只添加副本，稍后可在打轴里选用')
            self.label, self.run = saver[0], lambda: self.gallery.page.save_data(self.item, saver)
        else:
            self.label, self.run = '已预览', None
        self.busy(False)

    def saved(self, go, visit):
        self.install_notice.hide()
        self.action.setToolTip('查看刚安装的副本')
        self.label, self.run = go, visit
        self.busy(False)

    def expand(self):
        opened = self.more.isChecked()
        self.more.set('更多信息', 'down' if opened else 'next')
        if opened:
            self.reveal(self.extra)
        else:
            self.extra.hide()
            self.place()

    def reveal(self, widget):
        widget.show()
        self.place()
        # 短文字和作者一起显示，长文字从预览第一行看起。
        def scroll_to_start():
            fits = widget is self.preview_content and widget.geometry().bottom() < self.scroll.viewport().height()
            self.scroll.verticalScrollBar().setValue(0 if fits else widget.y())
        QTimer.singleShot(0, self, scroll_to_start)

    def filter_tag(self, tag):
        self.dismiss()
        self.gallery.filter_tag(tag)

    def open(self):
        self.saved_scroll = self.gallery.page.scroll.verticalScrollBar().value()
        self.setGeometry(self.gallery.page.rect())
        self.frost()
        theme.changed.connect(self.frost)
        self.gallery.body.setEnabled(False)
        self.show()
        self.raise_()
        self.back.setFocus(Qt.TabFocusReason)
        self.grow.aim(1)

    def frost(self):
        body = self.gallery.body

        def paint(p):
            p.fillRect(self.rect().adjusted(-50, -50, 50, 50), tone('surface'))
            win = self.window()
            if hasattr(win, 'look_paint'):
                p.save()
                p.translate(-body.mapTo(win, QPoint()))
                win.look_paint(p)
                p.restore()
            body.render(p, QPoint(), renderFlags=QWidget.DrawChildren)

        self.background = glass.frost(paint, QRectF(self.rect()), self.devicePixelRatioF(), 20)
        self.update()

    def detach(self):
        """关掉以后，页面上的新提示不再写到这里。"""
        self.gallery.page.info.changed.disconnect(self.note.setText)

    def dismiss(self):
        if self.gallery.sheet is self:
            self.detach()
        self.setEnabled(False)
        self.gallery.body.setEnabled(True)
        self.source.setFocus(Qt.TabFocusReason)
        self.gallery.page.scroll.verticalScrollBar().setValue(self.saved_scroll)
        self.gallery.sheet = None
        self.grow.aim(0) if self.grow.x else self.grow.jump(0)

    def resizeEvent(self, event):
        narrow = self.width() < 900
        self.head.setDirection(QHBoxLayout.TopToBottom if narrow else QHBoxLayout.LeftToRight)
        self.head.setSpacing(10 if narrow else 18)
        self.banner.setFixedSize(QSize(320, 192) if narrow else QSize(240, 144))
        self.place()

    def place(self):
        if not self.grow.to and not self.grow.x and self.gallery.sheet is not self:
            self.hide()
            self.deleteLater()
            return
        box = self.rect().adjusted(20, 18, -20, -18)
        width = min(612, box.width())  # 扣掉两边留白，正文一行最多 40 个汉字。
        outer = self.panel.layout()
        height = outer.sizeHint().height()-self.scroll.sizeHint().height()
        height += self.scroll.widget().layout().totalHeightForWidth(width-48)
        box.setSize(QSize(width, min(box.height(), height)))
        box.moveCenter(self.rect().center())
        start = self.source.mapTo(self.gallery.page, self.source.rect().center())
        offset = start-box.center()
        box.translate(offset*(1-self.grow.x))
        self.panel.setGeometry(box)
        self.update()

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHints(SMOOTH)
            p.setClipPath(glass.shape(QRectF(self.rect()), glass.KIND['panel'][0]))
            p.setOpacity(cut(self.grow.x))
            p.drawImage(QRectF(self.rect()), *self.background)
            p.fillRect(self.rect(), tone('scrim'))
            p.setOpacity(1)
            box = QRectF(self.panel.geometry())
            solid(p, box, glass.KIND['panel'][0], tone('surface'))
            glass.plate(p, box, 'panel', self.devicePixelRatioF())
            if self.scroll.hasFocus():
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(tone('track_on'), 2))
                p.drawRoundedRect(self.scroll.geometry().translated(self.panel.pos()).adjusted(-4, -4, 4, 4), 14, 14)

    def mousePressEvent(self, event):
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.dismiss()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.dismiss()
        else:
            super().keyPressEvent(event)
