"""工坊详情和投稿共用的只读战斗轴。"""
from html import escape

from src import axis_cells, workshop_axis
from src.axis_cells import EDGE, GAP, TILE
from src.axis_overlay import COLORS, avatar


def build(axis, scroll, work_name):
    from PySide6.QtCore import QPoint, QRectF, QSize, Qt
    from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
    from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolTip, QVBoxLayout, QWidget
    from ok.ui.qt.kit import Label
    from src.look.controls import CENTER, LEFT, font, short, tone

    class Member(QWidget):
        def __init__(self, slot, name):
            super().__init__()
            self.slot, self.name = slot, name
            self.setFixedHeight(46)
            self.setAccessibleName(f'{slot} 号 {name}')
            self.setToolTip('<qt>'+escape(self.accessibleName())+'</qt>')

        def paintEvent(self, event):
            with QPainter(self) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                face = QRectF(2, 2, 38, 38)
                color = QColor(COLORS[self.slot])
                picture = avatar(self.name)
                if picture:
                    clip = QPainterPath()
                    clip.addEllipse(face)
                    p.setClipPath(clip)
                    p.drawPixmap(face, picture, QRectF(picture.rect()))
                    p.setClipping(False)
                else:
                    p.setFont(font(16, 600))
                    p.setPen(tone('text'))
                    p.drawText(face, CENTER, self.name[:1])
                p.setPen(QPen(color, 2))
                p.drawEllipse(face)
                badge = QRectF(27, 26, 18, 18)
                p.setBrush(color)
                p.setPen(Qt.NoPen)
                p.drawEllipse(badge)
                p.setPen(QColor('#10141F'))
                p.setFont(font(12, 700))
                p.drawText(badge, CENTER, str(self.slot))
                p.setPen(tone('text'))
                p.setFont(font(13, 600))
                room = self.width()-50
                p.drawText(QRectF(50, 0, room, 44), LEFT, short(self.name, 13, 600, room))

    class Cell(QLabel):
        """每格都有独立的焦点和读屏名称，图案和连线一起画在底下。"""
        def __init__(self, board, index, sentence):
            super().__init__(board)
            self.index = index
            self.setFocusPolicy(Qt.StrongFocus)
            self.setAccessibleName(sentence)
            self.setToolTip('<qt>'+escape(sentence)+'</qt>')

        def focusInEvent(self, event):
            super().focusInEvent(event)
            self.parentWidget().update()
            scroll.ensureWidgetVisible(self)
            QToolTip.showText(self.mapToGlobal(QPoint(0, TILE)), self.toolTip(), self)

        def focusOutEvent(self, event):
            super().focusOutEvent(event)
            self.parentWidget().update()
            QToolTip.hideText()

        def keyPressEvent(self, event):
            board = self.parentWidget()
            count = axis_cells.columns(board.width(), EDGE)
            move = {Qt.Key_Left: -1, Qt.Key_Right: 1, Qt.Key_Up: -count, Qt.Key_Down: count}
            if event.key() in move:
                to = self.index+move[event.key()]
                if 0 <= to < len(board.cells):
                    board.cells[to].setFocus(Qt.TabFocusReason)
            elif event.key() not in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
                super().keyPressEvent(event)

    class Board(QWidget):
        def __init__(self, title, steps, start, first):
            super().__init__()
            self.steps = steps
            self.first = first
            self.slots = [axis.slot(start+i) for i in range(len(steps))]
            self.cells = []
            for i, step in enumerate(steps):
                prefix = f'{title}第 {i+1} 步'
                who = '' if step.switches else axis.team[self.slots[i]-1]+'，'
                sentence = who+workshop_axis.line(axis, start+i)
                self.cells.append(Cell(self, i, prefix+'，'+sentence))
                if step.note:
                    notes.append(prefix+'　'+step.note)
            policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)

        def heightForWidth(self, width):
            count = axis_cells.columns(width, EDGE)
            return -(-len(self.steps)//count)*(TILE+GAP)-GAP

        def sizeHint(self):
            return QSize(TILE, self.heightForWidth(self.width()))

        def resizeEvent(self, event):
            count = axis_cells.columns(self.width(), EDGE)
            for i, cell in enumerate(self.cells):
                cell.setGeometry(axis_cells.cell(i, count, EDGE).toRect())
            self.setFixedHeight(self.heightForWidth(self.width()))

        def paintEvent(self, event):
            with QPainter(self) as p:
                p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
                for step, slot, cell in zip(self.steps, self.slots, self.cells):
                    axis_cells.draw(p, QRectF(cell.geometry()), step, slot, axis.team, selected=cell.hasFocus())
                for i in range(self.first, len(self.steps)):
                    if self.steps[i].joined:
                        last, here = self.cells[i-1], self.cells[i]
                        axis_cells.link(p, QRectF(last.geometry()), QRectF(here.geometry()), i)

    class Preview(QWidget):
        def sizeHint(self):
            # 原生分享框打开前，滚动区还没排好。按六格宽算出正文实际需要的高度。
            width = 6*(TILE+GAP)-GAP+2*EDGE
            return QSize(width, self.layout().totalHeightForWidth(width))

    preview = Preview()
    layout = QVBoxLayout(preview)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    if work_name != axis.name:
        name = Label('', 'strong', word_wrap=True)
        name.setTextFormat(Qt.PlainText)
        name.setText('战斗轴「'+axis.name+'」')
        name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        layout.addWidget(name)
    team = QHBoxLayout()
    team.setSpacing(4)
    for n, name in enumerate(axis.team, 1):
        team.addWidget(Member(n, name), 1)
    layout.addLayout(team)
    notes = []
    preview.cells = []
    for title, steps, start, first in (('启动', axis.opening, 0, 1), ('循环', axis.loop, len(axis.opening), 0)):
        if not steps:
            layout.addWidget(Label(workshop_axis.empty_section(start), 'secondary'))
            continue
        layout.addWidget(Label(f'{title} · {len(steps)} 步', 'strong'))
        board = Board(title, steps, start, first)
        layout.addWidget(board)
        preview.cells.extend(board.cells)
    for note in notes:
        label = Label('', 'secondary')
        label.setTextFormat(Qt.PlainText)
        label.setText(note)
        layout.addWidget(label)
    return preview


def tab_after(previous, cells):
    from PySide6.QtWidgets import QWidget
    for cell in cells:
        QWidget.setTabOrder(previous, cell)
        previous = cell


def share(dialog, axis):
    from PySide6.QtCore import QEvent, QObject, Qt
    from PySide6.QtWidgets import QScrollArea

    class Cycle(QObject):
        def eventFilter(self, obj, event):
            if event.type() == QEvent.KeyPress:
                if obj is last and event.key() == Qt.Key_Tab:
                    dialog.cancel_button.setFocus(Qt.TabFocusReason)
                    return True
                if obj is dialog.cancel_button and event.key() == Qt.Key_Backtab:
                    last.setFocus(Qt.BacktabFocusReason)
                    return True
            return False

    # 沿用原对话框按窗口高度收起正文的滚动区，按钮留在外面。
    scroll = dialog.panel.findChild(QScrollArea)
    notice = scroll.takeWidget()
    notice.setText(workshop_axis.public_notice(axis))
    preview = build(axis, scroll, '')
    preview.layout().insertWidget(0, notice)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.setWidget(preview)
    preview.setAutoFillBackground(False)
    notice.show()
    tab_after(dialog.ok_button, preview.cells)
    last = preview.cells[-1]
    cycle = Cycle(dialog)
    last.installEventFilter(cycle)
    dialog.cancel_button.installEventFilter(cycle)
