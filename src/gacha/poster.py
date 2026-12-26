"""「保存图片」：总览和五个卡池的五星都画在一张长图里，一行两个。样子照新界面：渐变底、玻璃卡片。

有夜色和晴空两种，颜色固定，存出去给别人看时不跟着程序的主题变。
"""
from PySide6.QtCore import QPointF, QRectF, QStandardPaths, Qt
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontMetricsF, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
    QRadialGradient)
from PySide6.QtWidgets import QFileDialog, QFrame, QHBoxLayout, QScrollArea

from ok.ui.qt.kit import Button, Label, Switch, show_toast
from ok.ui.qt.kit.dialogs import Dialog
from ok.ui.qt.kit.theme import theme
from src.gacha import TITLE
from src.gacha.paint import (
    BARS, DIGITS, FIVE, SMOOTH, SPENT, STAMPS, TEXT, TITLES, bar, block, day, filled_bar, portrait, stamp, star)
from src.gacha.stats import short, tone

WIDE, SCALE, TALLEST = 540, 3, 4600  # 按 540 宽排，存成三倍大；高过 4600 的存成两倍
EDGE, TOP, GAP, PAD, HEAD, ROW = 22, 268, 14, 16, 50, 56
LEFT, CENTER, RIGHT = 0, 1, 2  # 写字时往左退几个半宽
# face、rim 是玻璃的面和边从上到下有多白；带八位数字的颜色，前两位是透明度
NIGHT = dict(back=('#0c1a34', '#1c315f', '#374872'), glow=('#8fa9ff', '#a9a0c8'), face=(45, 30, 24), rim=(120, 26, 42),
             shade='#60040a18', text='#f7f4ee', soft='#d3dbea', lead='#f6dba6', rule='#22ffffff', track='#22ffffff',
             pill='#fbf8f1', pill_end='#e9e4d8', ink='#15181f', tile='#21ffffff')
DAY = dict(back=('#a9ccf5', '#e6eefb', '#fbe6cf'), glow=('#ffffff', '#ffdcb0'), face=(225, 150, 120), rim=(255, 120, 192),
           shade='#2e5a74a8', text='#171a24', soft='#4a5268', lead='#3f48b4', rule='#1e282864', track='#1e282864',
           pill='#23262f', pill_end='#14161c', ink='#ffffff', tile='#1f3a468c')

# 随程序带的精简版 OpenCV 没有二维码编码器。下面是项目主页网址的点阵。
QR = (
    '#######..#..##..####..#######',
    '#.....#.#..#####.#..#.#.....#',
    '#.###.#.######..####..#.###.#',
    '#.###.#..###.###..##..#.###.#',
    '#.###.#.#....##.#.#...#.###.#',
    '#.....#.##.#.##...##..#.....#',
    '#######.#.#.#.#.#.#.#.#######',
    '........##..#.#..##..........',
    '##.#..##..#....##..#..###.##.',
    '####...#..##..##....#.#..#..#',
    '...####.###......#.###..####.',
    '.#####........##...##...#.##.',
    '##.#..#.#...#....#.#.##..#.##',
    '##...#.#.####....#..##.......',
    '..#...#.#.#.#.......#.#######',
    '.#####.#.#..###..##.###..#.#.',
    '##.#.###...#.##.###.#..#...#.',
    '.###.#.#.##.....##..####.#..#',
    '#.##..###....#.......#.##..##',
    '..#.#...#.##.#.#.##.##.##..##',
    '##...##.#.###.####.######.#..',
    '........#.####....###...#.###',
    '#######.##.####.###.#.#.#..#.',
    '#.....#....###......#...#####',
    '#.###.#...##..#####.#####...#',
    '#.###.#.##.#.##....##.######.',
    '#.###.#...##.##....##...###.#',
    '#.....#.##.#....######..#..#.',
    '#######.##..##.#.#..######.#.',
)


class Poster:
    def __init__(self, summary, uid='', show_link=True, light=False):
        self.summary, self.uid, self.light, self.look = summary, uid, light, DAY if light else NIGHT
        self.show_link = show_link and summary.total > 0

    def draw(self):
        cards, bottom = self.cards()
        if not cards:
            bottom = TOP+72+GAP
        high = round(bottom+(98 if self.show_link else 30))
        scale = SCALE if high <= TALLEST else 2
        self.image = QImage(WIDE*scale, high*scale, QImage.Format.Format_RGB32)
        for resolution in (self.image.setDotsPerMeterX, self.image.setDotsPerMeterY):
            resolution(3780)  # 96 dpi，字号才和别处一样大
        self.painter = QPainter(self.image)
        self.painter.setRenderHints(SMOOTH)
        self.painter.scale(scale, scale)
        self._background(high)
        self._top()
        for stats, rect, across in cards:
            self._pool(stats, rect, across)
        if not cards:
            rect = QRectF(EDGE, TOP, WIDE-2*EDGE, 72)
            self._glass(rect)
            self._say('还没有五星记录', WIDE/2, rect.center().y(), 13, 'soft', align=CENTER)
        self._footer(bottom)
        self.painter.end()
        return self.image

    # 排位置 --------------------------------------------------------------
    def cards(self):
        """[(卡池, 位置, 一行几个)] 和下面从哪接着画。

        限定池占整行，一行两个；常驻和首演各占半行，最多的那个也占整行更省地方时就占整行。"""
        pools = [stats for stats in self.summary.pools if stats.golds or stats.gap]
        rest = sorted((stats for stats in pools if not stats.pool.limited), key=lambda stats: len(stats.golds))
        return min((self._arrange(pools, rest), self._arrange(pools, rest[:-1])), key=lambda found: found[1])

    def _arrange(self, pools, halves):
        halves = halves if len(halves) > 1 else []
        found, ends = [], [TOP, TOP]
        for stats in sorted(pools, key=lambda stats: stats in halves):  # 占半行的排在后面，放进矮的那一列
            half = stats in halves
            side, rows = (ends.index(min(ends)), len(stats.golds)) if half else (0, (len(stats.golds)+1)//2)
            wide = (WIDE-2*EDGE-GAP)/2 if half else WIDE-2*EDGE
            rect = QRectF(EDGE+side*(wide+GAP), ends[side] if half else max(ends), wide, HEAD+rows*ROW+8)
            found.append((stats, rect, 1 if half else 2))
            for column in (side,) if half else (0, 1):
                ends[column] = rect.bottom()+GAP
        return found, max(ends)

    # 基本画法 ------------------------------------------------------------
    def _color(self, name, alpha=None):
        """这套颜色里的名字，或 paint 里一浅一深的一对。"""
        color = QColor(name[not self.light] if isinstance(name, tuple) else self.look[name])
        if alpha is not None:
            color.setAlpha(alpha)
        return color

    def _font(self, pixels, weight=400, serif=False):
        font = QFont()
        font.setFamilies(TITLES if serif else TEXT)
        font.setPointSizeF(pixels*.75)  # 用磅数，字号才能带半个像素
        font.setWeight(QFont.Weight(weight))
        return font

    def _wide(self, text, *font):
        return QFontMetricsF(self._font(*font), self.image).horizontalAdvance(text)

    def _say(self, text, x, y, pixels, color='text', weight=400, align=LEFT, serif=False, room=None):
        """x 是左边、中间还是右边看 align，y 是这行字的正中；放不下就省略结尾。返回写了多宽。"""
        font = self._font(pixels, weight, serif)
        size = QFontMetricsF(font, self.image)
        if room is not None:
            text = size.elidedText(text, Qt.TextElideMode.ElideRight, room)
        wide = size.horizontalAdvance(text)
        self.painter.setFont(font)
        self.painter.setPen(self._color(color))
        self.painter.drawText(QPointF(x-wide*align/2, y+(size.ascent()-size.descent())/2), text)
        return wide

    def _star(self, x, y, size):
        self.painter.setPen(Qt.PenStyle.NoPen)
        self.painter.setBrush(self._color('lead'))
        self.painter.drawPath(star(QPointF(x, y), size))

    def _shadow(self, rect, radius):
        """先画一张小图再放大，影子就是软的。玻璃是透的，所以只画在卡片外面。"""
        area = rect.adjusted(-44, -44, 44, 44)
        small = QImage(round(area.width()/10), round(area.height()/10), QImage.Format.Format_ARGB32_Premultiplied)
        small.fill(Qt.GlobalColor.transparent)
        with QPainter(small) as painter:
            painter.setRenderHints(SMOOTH)
            painter.scale(small.width()/area.width(), small.height()/area.height())
            painter.translate(-area.topLeft())
            block(painter, rect.adjusted(6, 6, -6, -6), radius, self._color('shade'))
        for step in (4, 2):
            small = small.scaled(small.size()*step, mode=Qt.TransformationMode.SmoothTransformation)
        outside, inside = QPainterPath(), QPainterPath()
        outside.addRect(area.adjusted(0, 0, 0, 20))
        inside.addRoundedRect(rect, radius, radius)
        self.painter.save()
        self.painter.setClipPath(outside-inside)
        self.painter.drawImage(area.translated(0, 9), small)
        self.painter.restore()

    def _glass(self, rect, radius=24):
        """一张玻璃卡片：软影子、透光的面、上沿亮下沿暗的边。"""
        self._shadow(rect, radius)
        face, rim = QLinearGradient(rect.topLeft(), rect.bottomLeft()), QLinearGradient(rect.topLeft(), rect.bottomLeft())
        for brush, whites, reach in ((face, self.look['face'], 46), (rim, self.look['rim'], 70)):
            for at, white in zip((0, min(.6, reach/rect.height()), 1), whites):
                brush.setColorAt(at, QColor(255, 255, 255, white))
        block(self.painter, rect, radius, face)
        self.painter.setPen(QPen(QBrush(rim), 1))
        self.painter.setBrush(Qt.BrushStyle.NoBrush)
        self.painter.drawRoundedRect(rect.adjusted(.5, .5, -.5, -.5), radius, radius)

    # 各块 ----------------------------------------------------------------
    def _background(self, high):
        whole = QRectF(0, 0, WIDE, high)
        layer = QImage(WIDE, high, QImage.Format.Format_RGBA64_Premultiplied)  # 每色 16 位，几层渐变叠着也没有色带
        cold, warm = self.look['glow']
        with QPainter(layer) as painter:
            back = QLinearGradient(0, 0, WIDE*.45, high)
            for at, color in zip((0, .55, 1), self.look['back']):
                back.setColorAt(at, QColor(color))
            painter.fillRect(whole, back)
            for color, x, y, reach, alpha in ((cold, WIDE*.92, 40, 330, 105), (warm, 30, high-60, 380, 70),
                                              (cold, -40, high*.45, 300, 46)):
                glow, color = QRadialGradient(x, y, reach), QColor(color)
                for at, share in ((0, 1), (.45, .42), (1, 0)):
                    color.setAlpha(round(alpha*share))
                    glow.setColorAt(at, color)
                painter.fillRect(whole, glow)
        self.painter.drawImage(whole, layer)

    def _top(self):
        painter, summary, x, y = self.painter, self.summary, 72, 82
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for radius, alpha in ((29, 150), (38, 90), (48, 52)):
            painter.setPen(QPen(self._color('lead', alpha), .9))
            painter.drawEllipse(QPointF(x, y), radius, radius)
        self._star(x, y, 22)
        for right, down, size in ((34, -17, 2.2), (-36, 10, 1.7), (20, 43, 2)):
            painter.drawEllipse(QPointF(x+right, y+down), size, size)
        self._say(f'ok-sp {TITLE}', 138, 41, 13, 'soft', 500)
        self._say(summary.title, 136, 76, 37, 'lead', 900, serif=True)
        self._say(summary.note, 138, 112, 12.5, 'soft', room=WIDE-EDGE-138)
        if self.uid:
            self._say(f'UID {self.uid}', WIDE-EDGE-4, 41, 12, 'soft', align=RIGHT)
        card = QRectF(EDGE, 146, WIDE-2*EDGE, 106)
        self._glass(card)
        each = card.width()/5
        for i, ((number, unit, name), stats) in enumerate(zip(summary.scores, summary.pools)):
            left, unit = card.x()+each*i, unit if number != '—' else ''
            if i:
                painter.fillRect(QRectF(left-.4, card.y()+18, .8, 34), self._color('rule'))
            size = self._wide(number, 23, 700)
            start = left+(each-size-(self._wide(unit, 11)+3 if unit else 0))/2
            self._say(number, start, card.y()+27, 23, 'lead' if unit else 'text', 700)
            self._say(unit, start+size+3, card.y()+30, 11, 'soft')
            self._say(name, left+each/2, card.y()+48, 10.5, 'soft', align=CENTER, room=each-6)
            # 下面一排是每个卡池离保底多远，和页面左边那一列一样
            at, hard = stats.total if stats.ended else stats.pity, stats.pool.hard
            slot, color = QRectF(left+10, card.y()+86, each-20, 5), SPENT if stats.ended else BARS[tone(at, hard)]
            self._say(stats.pool.name, slot.x(), card.y()+74, 10, 'soft')
            self._say(f'{at}{"+"*stats.least}/{hard}', slot.right(), card.y()+74, 10, 'text', 600, RIGHT)
            bar(painter, slot, at/hard, self._color(color), track=self._color('track'))

    def _pool(self, stats, rect, across):
        """一个卡池一张卡片。"""
        self._glass(rect)
        used = self._say(stats.pool.name, rect.x()+PAD, rect.y()+27, 18, 'text', 900, serif=True)
        words = f'{stats.total} 抽 · {len(stats.golds)} 个五星'
        if across > 1 and stats.average is not None:
            words += f' · 平均 {short(stats.average)} 抽出金'
        words += ' · 没读全'*bool(stats.gap)
        self._say(words, rect.right()-PAD, rect.y()+28, 11.5, 'soft', align=RIGHT, room=rect.width()-2*PAD-used-10)
        wide = (rect.width()-2*PAD+16)/across
        for i, gold in enumerate(stats.golds):
            self._gold(gold, QRectF(rect.x()+PAD+i % across*wide, rect.y()+HEAD+i//across*ROW, wide-16, ROW))

    def _gold(self, gold, rect):
        """一个五星：字头像、名字、保底条、日期和抽数，歪了或吃满保底的盖个小章。"""
        painter, middle = self.painter, rect.center().y()
        lit, dim = ([self._color(name) for name in names] for names in (('pill', 'pill_end', 'ink'), ('tile', 'tile', 'soft')))
        portrait(painter, QRectF(rect.x(), middle-20, 40, 40), gold, lit, dim)
        shade, left, right = 'full' if gold.full else gold.tone, rect.x()+51, rect.right()-22
        self._say('抽', right, middle+3, 11, 'soft', align=RIGHT)
        used = self._say(gold.count, right-14, middle, 19, DIGITS[shade], 700, RIGHT)
        slot = QRectF(left, middle+7, right-14-max(used, 24)-8-left, 6)
        room = slot.width()-27*gold.up
        size = next((size for size in (14, 13, 12) if self._wide(gold.name, size, 600) <= room), 11)
        used = self._say(gold.name, left, middle-11, size, FIVE, 600, room=room+2)
        if gold.up:
            chip = QRectF(left+used+6, middle-18, 21, 14)
            block(painter, chip, 7, self._color(FIVE, 46))
            self._say('UP', chip.center().x(), chip.center().y(), 9, FIVE, 700, CENTER)
        self._say(day(gold.time), left, middle+22, 9.5, 'soft')
        color, track = self._color(BARS[shade]), self._color('track')
        if gold.full:
            filled_bar(painter, slot, gold, 1., color, self._color(SPENT), track)
        else:
            bar(painter, slot, gold.pulls/gold.pool.hard, color, track=track)
        stamp(painter, QPointF(rect.right()-9, middle), gold, 8.5, self._color(STAMPS['满' if gold.full else '歪']))

    def _footer(self, y):
        if not self.show_link:
            self._say('白银之城 · 破幕记录', EDGE+4, y+8, 11, 'soft')
            self._say('本地记录', WIDE-EDGE-4, y+8, 11, 'soft', align=RIGHT)
            return
        self._star(EDGE+13, y+20, 9)
        used = self._say('ok-sp', EDGE+30, y+20, 21, 'lead', 800)
        self._say('白银之城自动化助手', EDGE+40+used, y+21, 14, 'text', 600)
        self._say(f'一键日常 · 自动战斗 · 自动旅馆 · {TITLE}', EDGE+5, y+45, 12, 'soft')
        self._say('开源免费  github.com/Xicheng-Z/ok-sp', EDGE+5, y+65, 11.5, 'soft')
        left, top = WIDE-EDGE-78, round(y/2)*2  # 对齐偶数坐标，缩到一半时每格仍有 3 个完整像素
        block(self.painter, QRectF(left, top, 78, 78), 14, QColor('#ffffff'))
        for row, line in enumerate(QR):  # 每格 2 个单位，四边各留 5 格空白
            for col, cell in enumerate(line):
                if cell == '#':
                    self.painter.fillRect(left+10+2*col, top+10+2*row, 2, 2, QColor('#192c54'))


def draw(summary, uid='', show_link=True, light=False):
    """画成一张，返回 QImage；uid 空着就不写 UID。"""
    return Poster(summary, uid, show_link, light).draw()


class Share(Dialog):
    """保存前先看图：选深浅、要不要写 UID 和地址，存成 PNG 或者复制出去。"""
    SHOWN = 500

    def __init__(self, parent, summary, uid):
        super().__init__(parent, '保存图片', ok_text='保存图片', cancel_text='关闭', width=self.SHOWN+64)
        self.summary, self.uid = summary, uid
        self.show_uid, self.show_link, self.light = Switch(), Switch(checked=True), Switch(checked=not theme.is_dark())
        line = QHBoxLayout()
        line.setSpacing(8)
        for text, switch in (('显示 UID', self.show_uid), ('带上 ok-sp 地址', self.show_link), ('浅色', self.light)):
            line.addWidget(Label(text))
            line.addWidget(switch)
            line.addSpacing(8)
            switch.toggled.connect(self._draw)
        line.addStretch(1)
        self.body.addLayout(line)
        self.view, self.picture = QScrollArea(), Label()
        self.view.setFrameShape(QFrame.Shape.NoFrame)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.view.setWidget(self.picture)
        self.body.addWidget(self.view)
        copy = Button('复制图片', 'image')
        copy.clicked.connect(self._copy)
        self._buttons.insertWidget(0, copy)
        self._draw()

    def _draw(self, *_):
        self.image = draw(self.summary, self.uid if self.show_uid.isChecked() else '', self.show_link.isChecked(),
                          self.light.isChecked())
        ratio = self.devicePixelRatioF()
        shown = QPixmap.fromImage(
            self.image.scaledToWidth(round(self.SHOWN*ratio), Qt.TransformationMode.SmoothTransformation))
        shown.setDevicePixelRatio(ratio)
        self.picture.setPixmap(shown)
        self.picture.resize(shown.deviceIndependentSize().toSize())
        self.view.setFixedHeight(min(self.picture.height(), max(240, self.window().height()-250)))

    def _copy(self):
        QGuiApplication.clipboard().setImage(self.image)
        show_toast(self, '图片已复制', tone='success')

    def accept(self):
        """存完不关，可以换个样子再存。"""
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
        path, _ = QFileDialog.getSaveFileName(self, '保存图片', f'{folder}/{TITLE}.png', 'PNG 图片 (*.png)')
        if path:
            good = self.image.save(path, 'PNG')
            show_toast(self, '图片已保存' if good else '没保存成功，换个文件夹再试', tone='success' if good else 'danger')
