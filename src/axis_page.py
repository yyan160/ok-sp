"""「打轴」页：编辑每套轴，选一套给「实时辅助」里的「打轴」用。只读写 configs/axes 下的文字文件，不发送输入。

每次改动立即保存；还没编完的也能存，缺什么写在下面，编完整了才能开打。"""
from dataclasses import replace

from src.axis_overlay import paint_link, paint_tile
from src.daily_flow import axis as data, axis_advice
from src.daily_flow.axis import EMPTY, KINDS, Axis, AxisError, make

TITLE = '打轴'
TILE, GAP = 74, 8
SECTIONS = (('opening', '启动', '开场只打一遍，可以留空'), ('loop', '循环', '启动打完后一直重复'))
PALETTE = ('skill', 'hold_skill', 'ultimate', 'attack', 'charge', 'gauge', 'dodge', 'wait')
HINTS = {'switch': '切到这个人', 'skill': '按一下 E', 'hold_skill': '按住 E', 'ultimate': '按一下 Q',
         'attack': '普攻一段时间', 'charge': '按住左键', 'gauge': '一直普攻，直到左下角圆盘变成金色',
         'dodge': '按一下 Shift', 'wait': '什么都不按'}


def build_page(store=None, parent=None):
    from PySide6.QtCore import QRectF, QSize, Qt, Signal
    from PySide6.QtGui import QColor, QPainter, QPen
    from PySide6.QtWidgets import (QApplication, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea, QSizePolicy, QVBoxLayout,
                                   QWidget)
    from ok.ui.qt.kit import Button, Card, ComboBox, Label, NumberBox, Switch, confirm, show_toast, theme

    class Tiles(QWidget):
        """一排会自动换行的格子。整块自己画，不为每格建控件。"""
        picked = Signal(int)
        edge = 0  # 左右各留多少

        def __init__(self, parent=None):
            super().__init__(parent)
            self.steps, self.team, self.hover = (), (), -1
            self.setMouseTracking(True)
            policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)

        def columns(self, width=None):
            return max(1, ((self.width() if width is None else width)-self.edge*2+GAP)//(TILE+GAP))

        def heightForWidth(self, width):
            rows = -(-max(1, len(self.steps))//self.columns(width))
            return rows*(TILE+GAP)

        def sizeHint(self):
            return QSize(4*(TILE+GAP), self.heightForWidth(max(self.width(), TILE)))

        minimumSizeHint = lambda self: QSize(TILE, TILE+GAP)

        def cell(self, i):
            columns = self.columns()
            return QRectF(self.edge+i % columns*(TILE+GAP), i//columns*(TILE+GAP), TILE, TILE)

        def at(self, point):
            return next((i for i in range(len(self.steps)) if self.cell(i).contains(point)), -1)

        def slot(self, i):
            return Axis(team=self.team, loop=tuple(self.steps)).slot(i)

        def mouseMoveEvent(self, event):
            hover = self.at(event.position())
            if hover != self.hover:
                self.hover = hover
                self.setCursor(Qt.CursorShape.PointingHandCursor if hover >= 0 else Qt.CursorShape.ArrowCursor)
                self.setToolTip(HINTS[self.steps[hover].kind] if hover >= 0 else '')
                self.update()

        def leaveEvent(self, event):
            self.hover = -1
            self.update()

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton and (i := self.at(event.position())) >= 0:
                self.picked.emit(i)

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
            for i, step in enumerate(self.steps):
                self.draw(painter, i, step)
            painter.end()

        def draw(self, painter, i, step):
            paint_tile(painter, self.cell(i).adjusted(3, 3, -3, -3), step, self.slot(i), self.team, now=i == self.hover,
                       solid=True)


    class Palette(Tiles):
        """能加进去的动作。换人的格子跟着队伍变。"""

        def fill(self, team):
            self.team = team
            self.steps = tuple([make('switch', n) for n, name in enumerate(team, 1) if name != EMPTY]
                               + [make(kind) for kind in PALETTE])
            self.updateGeometry()
            self.update()

        def slot(self, i):
            return self.steps[i].slot


    class Board(Tiles):
        """一段轴：点一下选中，按住拖动换位置，点两格之间把它们连起来（合轴）或拆开。"""
        moved = Signal(int, int)
        chosen = Signal()
        linked = Signal(int)
        edge = 14

        def __init__(self, first=1, parent=None):
            super().__init__(parent)
            self.first = first  # 从第几格起能和前一格相连：循环的第一格接着循环的最后一格
            self.joint = -1     # 鼠标停在第几格和它前一格之间
            self.selected, self._from = -1, None
            self.active = False
            self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

        def between(self, point):
            """点在第 i 格和前一格之间的空隙上时返回 i，否则 -1。"""
            for i in range(self.first, len(self.steps)):
                cell = self.cell(i)
                if -GAP-5 <= point.x()-cell.left() <= 5 and cell.top()+12 <= point.y() <= cell.bottom()-12:
                    return i
            return -1

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                joint = self.between(event.position())
                if joint >= 0:
                    self.linked.emit(joint)
                    return
                i = self.at(event.position())
                self._from = i if i >= 0 else None
                self.selected = i
                self.chosen.emit()

        def mouseMoveEvent(self, event):
            if self._from is None or not event.buttons() & Qt.MouseButton.LeftButton:
                super().mouseMoveEvent(event)
                joint = self.between(event.position())
                if joint >= 0:
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                    self.setToolTip('点一下拆开：等上一步放出来再按' if self.steps[joint].joined else
                                    '点一下连起来（合轴）：紧跟上一步按，不等它放完')
                if joint != self.joint:
                    self.joint = joint
                    self.update()
                return
            to = self.at(event.position())
            if to >= 0 and to != self._from:
                start, self._from, self.selected = self._from, to, to
                self.moved.emit(start, to)

        def mouseReleaseEvent(self, event):
            self._from = None

        def leaveEvent(self, event):
            self.joint = -1
            super().leaveEvent(event)

        def paintEvent(self, event):
            super().paintEvent(event)
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            for i in range(self.first, len(self.steps)):
                if self.steps[i].joined or i == self.joint:
                    self.link(painter, i, 1. if self.steps[i].joined else .4)
            painter.end()
            if not self.steps:
                painter = QPainter(self)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(theme.color('accent' if self.active else 'border_strong'), 1.4, Qt.PenStyle.DashLine))
                box = QRectF(1, 1, min(self.width()-2, 300), TILE-4)
                painter.drawRoundedRect(box, 10, 10)
                painter.setPen(theme.color('text_secondary'))
                painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter),
                                 '从下面点动作，会加到这里' if self.active else '点一下这里，再从下面加动作')
                painter.end()

        def link(self, painter, i, faint):
            """连上前一格；前一格在上一行末尾时，两头各画半截。"""
            here, last = self.cell(i).adjusted(3, 3, -3, -3), self.cell((i or len(self.steps))-1).adjusted(3, 3, -3, -3)
            color = theme.color('accent')
            if i and last.top() == here.top():
                paint_link(painter, last, here, faint, color)
                return
            paint_link(painter, here.translated(-TILE-GAP, 0), here, faint, color)
            paint_link(painter, last, last.translated(TILE+GAP, 0), faint, color)

        def draw(self, painter, i, step):
            paint_tile(painter, self.cell(i).adjusted(3, 3, -3, -3), step, self.slot(i), self.team,
                       now=i == self.selected and self.active, solid=True)
            if i == self.hover and i != self.selected:
                painter.setPen(QPen(QColor(255, 255, 255, 120), 1.5))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(self.cell(i).adjusted(3, 3, -3, -3), 10, 10)


    class AxisPage(QWidget):
        def __init__(self, store=None, parent=None):
            super().__init__(parent)
            self.setObjectName('ok_sp_axis')
            self.store = store or data.Store()
            self.axis = None
            self.section = 'loop'
            self._loading = False
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            view = QWidget()
            view.setObjectName('scrollContents')
            scroll.setWidget(view)
            outer.addWidget(scroll)
            page = QVBoxLayout(view)
            page.setContentsMargins(28, 20, 28, 28)
            page.setSpacing(14)
            page.setAlignment(Qt.AlignmentFlag.AlignTop)
            top = QVBoxLayout()
            top.setSpacing(8)
            top.addWidget(Label('打轴', 'display'))
            top.addWidget(Label('编好每个人上场后依次做什么，再到「实时辅助」打开「打轴」，在那里选自己打还是程序打。'
                                '点一下格子可以改，按住能拖动换位置，右上角的「?」表示没亮就跳过。'
                                '点两格中间可以连起来（合轴）：紧跟上一步按，不等它放完。',
                                'secondary', word_wrap=True))
            top.addWidget(Label('游戏的操作模式：自己打用经典、简化都行；程序打用简化，用经典时化解和闪避要你自己按。',
                                'secondary', word_wrap=True))
            page.addLayout(top)
            page.addWidget(self._head())
            self.empty = self._empty()
            page.addWidget(self.empty)
            self.editor = QWidget()
            body = QVBoxLayout(self.editor)
            body.setContentsMargins(0, 0, 0, 0)
            body.setSpacing(14)
            body.addWidget(self._people())
            self.boards = {}
            for key, title, note in SECTIONS:
                body.addWidget(self._board(key, title, note))
            body.addWidget(self._tools())
            page.addWidget(self.editor)
            theme.install(self)
            theme.changed.connect(self.update)
            self.reload()

        # 搭界面 ------------------------------------------------------------
        def _card(self):
            card = Card()
            layout = QVBoxLayout(card)
            layout.setContentsMargins(16, 14, 16, 14)
            layout.setSpacing(10)
            return card, layout

        def _head(self):
            card, layout = self._card()
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(Label('正在用', 'strong'))
            self.names = ComboBox()
            self.names.setMinimumWidth(190)
            self.names.activated.connect(lambda _: self.open(self.names.currentText()))
            row.addWidget(self.names)
            self.title = QLineEdit()
            self.title.setPlaceholderText('给这套轴起个名字')
            self.title.setMinimumWidth(170)
            self.title.setMaxLength(30)
            self.title.editingFinished.connect(self.rename)
            self.title_label = Label('名字', 'secondary')
            row.addWidget(self.title_label)
            row.addWidget(self.title, 1)
            layout.addLayout(row)
            row = QHBoxLayout()
            row.setSpacing(8)
            self.new_button = Button('新建', 'plus', size='small')
            self.new_button.clicked.connect(lambda: self.create(Axis()))
            self.copy_button = Button('复制一套', 'layers', size='small')
            self.copy_button.clicked.connect(lambda: self.create(self.axis))
            self.in_button = Button('从剪贴板导入', 'download', size='small')
            self.in_button.clicked.connect(self.bring_in)
            self.out_button = Button('导出到剪贴板', 'export', size='small')
            self.out_button.clicked.connect(self.send_out)
            self.delete_button = Button('删除', 'trash', 'danger', 'small')
            self.delete_button.clicked.connect(self.remove)
            for button in (self.new_button, self.copy_button, self.in_button, self.out_button):
                row.addWidget(button)
            row.addStretch(1)
            row.addWidget(self.delete_button)
            layout.addLayout(row)
            self.status = Label('', 'secondary', word_wrap=True)
            layout.addWidget(self.status)
            self.advice = Label('', 'secondary', word_wrap=True)
            layout.addWidget(self.advice)
            return card

        def _empty(self):
            card, layout = self._card()
            layout.addWidget(Label('还没有轴', 'subtitle'))
            layout.addWidget(Label('可以先放一套灰姑娘队的示例进来改，也可以从空白开始，或把别人发的文字复制后点「从剪贴板导入」。',
                                   'secondary', word_wrap=True))
            row = QHBoxLayout()
            sample = Button('放一套示例', 'layers', 'primary')
            sample.clicked.connect(lambda: self.create(data.parse(axis_advice.SAMPLE)))
            blank = Button('从空白开始', 'plus')
            blank.clicked.connect(lambda: self.create(Axis()))
            row.addWidget(sample)
            row.addWidget(blank)
            row.addStretch(1)
            layout.addLayout(row)
            return card

        def _people(self):
            from src.daily_flow.char_catalog import CHARACTERS
            card, layout = self._card()
            row = QHBoxLayout()
            row.addWidget(Label('队伍（按游戏里 1～4 的顺序）', 'strong'))
            row.addStretch(1)
            self.suggest_button = Button('按这队排一套参考轴', 'bolt', size='small')
            self.suggest_button.clicked.connect(self.suggest)
            row.addWidget(self.suggest_button)
            layout.addLayout(row)
            grid = QGridLayout()
            grid.setHorizontalSpacing(10)
            self.people = []
            for n in range(4):
                box = ComboBox([EMPTY]+[c.zh_name for c in CHARACTERS])
                box.setEditable(True)  # 名录里还没有的新角色可以直接打字
                box.setInsertPolicy(ComboBox.InsertPolicy.NoInsert)
                box.activated.connect(lambda _: self.set_team())
                box.lineEdit().editingFinished.connect(self.set_team)
                grid.addWidget(Label(f'{n+1} 号', 'secondary'), 0, n)
                grid.addWidget(box, 1, n)
                grid.setColumnStretch(n, 1)
                self.people.append(box)
            layout.addLayout(grid)
            return card

        def _board(self, key, title, note):
            card, layout = self._card()
            row = QHBoxLayout()
            row.addWidget(Label(title, 'strong'))
            row.addWidget(Label(note, 'secondary'))
            row.addStretch(1)
            layout.addLayout(row)
            board = Board(0 if key == 'loop' else 1)
            board.chosen.connect(lambda: self.pick(key))
            board.moved.connect(lambda a, b: self.move(key, a, b))
            board.linked.connect(lambda i: self.link(key, i))
            layout.addWidget(board)
            self.boards[key] = board
            return card

        def _tools(self):
            card, layout = self._card()
            self.where = Label('', 'strong')
            layout.addWidget(self.where)
            self.palette_tiles = Palette()
            self.palette_tiles.picked.connect(lambda i: self.add(self.palette_tiles.steps[i]))
            layout.addWidget(self.palette_tiles)
            self.detail = QWidget()
            row = QHBoxLayout(self.detail)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            self.detail_name = Label('', 'strong')
            row.addWidget(self.detail_name)
            self.seconds_label = Label('时间（秒）', 'secondary')
            self.seconds = NumberBox(1, .1, 90, .5, decimals=1)
            self.seconds.setFixedWidth(150)
            self.seconds.valueChanged.connect(self.set_seconds)
            self.optional_label = Label('没亮就跳过', 'secondary')
            self.optional = Switch()
            self.optional.toggled.connect(self.set_optional)
            self.joined_label = Label('紧跟上一步（合轴）', 'secondary')
            self.joined = Switch()
            self.joined.toggled.connect(lambda on: self._set(joined=bool(on)))
            for widget in (self.seconds_label, self.seconds, self.optional_label, self.optional, self.joined_label, self.joined):
                row.addWidget(widget)
            row.addStretch(1)
            self.left_button = Button('往前', 'chevron-left', size='small')
            self.left_button.clicked.connect(lambda: self.shift(-1))
            self.right_button = Button('往后', 'chevron-right', size='small')
            self.right_button.clicked.connect(lambda: self.shift(1))
            self.drop_button = Button('删掉这一步', 'trash', 'danger', 'small')
            self.drop_button.clicked.connect(self.drop)
            for button in (self.left_button, self.right_button, self.drop_button):
                row.addWidget(button)
            layout.addWidget(self.detail)
            return card

        # 数据 --------------------------------------------------------------
        def reload(self):
            names = self.store.names()
            self._loading = True
            self.names.clear()
            self.names.addItems(names)
            self._loading = False
            self.open(self.store.using()) if names else self.show_axis(None)

        def open(self, name):
            try:
                found, problem = self.store.load(name, draft=True), ''
            except AxisError as error:
                found, problem = None, f'「{name}」读不出来：{error.problems[0]}'
            except (OSError, UnicodeError) as error:
                found, problem = None, f'「{name}」读不出来：{error}'
            self.names.setCurrentText(name)
            self.store.use(name)
            self.section = 'loop'
            for board in self.boards.values():
                board.selected = -1
            self.show_axis(found, problem)

        def show_axis(self, found, problem=''):
            self.axis = found
            self.empty.setVisible(not self.store.names())
            self.editor.setVisible(found is not None)
            for widget in (self.names, self.delete_button):
                widget.setEnabled(bool(self.store.names()))
            for widget in (self.copy_button, self.out_button, self.title, self.title_label):
                widget.setEnabled(found is not None)
            self.refresh(problem)

        def refresh(self, problem=''):
            found = self.axis
            advice = axis_advice.tips(found) if found else []
            self.advice.setText('建议：' + '；'.join(advice))
            self.advice.setVisible(bool(advice))
            if found is None:
                self.title.clear()
                self._say(problem, 'danger' if problem else 'text_secondary')
                return
            self._loading = True
            self.title.setText(found.name)
            for n, box in enumerate(self.people):
                box.setCurrentText(found.team[n] if n < len(found.team) else EMPTY)
            self._loading = False
            for key, board in self.boards.items():
                board.steps, board.team = getattr(found, key), found.team
                board.active = key == self.section
                board.selected = min(board.selected, len(board.steps)-1) if board.active else -1
                board.updateGeometry()
                board.update()
            self.palette_tiles.fill(found.team)
            self.suggest_button.setEnabled(any(name != EMPTY for name in found.team))
            title = dict((k, t) for k, t, _ in SECTIONS)[self.section]
            step = self.step()
            self.where.setText(f'点一下加到「{title}」' + ('选中的后面' if step else '的最后'))
            self.detail.setVisible(step is not None)
            if step is not None:
                info = KINDS[step.kind]
                self._loading = True
                self.detail_name.setText('选中：' + (data.describe(step, found.team) if step.kind == 'switch' else info.name))
                for widget in (self.seconds_label, self.seconds):
                    widget.setVisible(bool(info.longest))
                for widget in (self.optional_label, self.optional):
                    widget.setVisible(info.lit)
                if info.longest:
                    self.seconds.setRange(.1, info.longest)
                    self.seconds.setValue(step.seconds)
                self.optional.setChecked(step.optional)
                for widget in (self.joined_label, self.joined):
                    widget.setVisible(self.boards[self.section].selected >= self.boards[self.section].first)
                self.joined.setChecked(step.joined)
                self._loading = False
            problems = data.check(found)
            if problems:
                self._say('还不能用：' + '；'.join(problems), 'warning')
            else:
                self._say('已保存，可以用了。改动从下一场战斗开始生效。', 'success')

        def _say(self, words, color):
            self.status.setText(words)
            self.status.setStyleSheet(f'color: {theme.color(color).name()};')
            self.status.setVisible(bool(words))

        def step(self):
            steps, i = getattr(self.axis, self.section), self.boards[self.section].selected
            return steps[i] if 0 <= i < len(steps) else None

        def change(self, **fields):
            """改一处，立即保存。"""
            self.axis = replace(self.axis, **fields)
            try:
                self.store.save(self.axis)
            except OSError as error:
                show_toast(self, f'没存上：{error}', tone='danger')
            self.refresh()

        # 操作 --------------------------------------------------------------
        def create(self, source):
            name = self.store.free(source.name or '新的轴')
            self.store.save(replace(source, name=name))
            self.store.use(name)
            self.reload()

        def rename(self):
            name = ' '.join(self.title.text().split())
            if self._loading or self.axis is None or not name or name == self.axis.name:
                return
            old = self.axis.name
            self.axis = replace(self.axis, name=self.store.free(name))
            self.store.save(self.axis)
            self.store.use(self.axis.name)
            if self.store._file(old) != self.store._file(self.axis.name):
                self.store.delete(old)
            self.reload()

        def remove(self):
            name = self.names.currentText()
            if name and confirm(self, f'删除「{name}」？', '删掉后找不回来，需要的话先导出。', '删除', danger=True):
                self.store.delete(name)
                self.reload()

        def bring_in(self):
            text = QApplication.clipboard().text()
            if not text.strip():
                show_toast(self, '剪贴板里没有文字。先复制别人发的轴，再点这里。', tone='warning')
                return
            try:
                found = data.parse(text, draft=True)
                if not found.steps:
                    raise AxisError(['没有找到任何步骤'])
            except AxisError as error:
                show_toast(self, '；'.join(error.problems[:4]), title='这段文字不是能用的轴', tone='danger', duration=9000)
                return
            self.create(found)
            show_toast(self, f'已导入「{self.axis.name}」', tone='success')

        def send_out(self):
            QApplication.clipboard().setText(data.dump(self.axis))
            show_toast(self, '已复制，直接粘贴发给别人就行。', tone='success')

        def set_team(self):
            if self._loading or self.axis is None:
                return
            team = [data.official(box.currentText()) or EMPTY for box in self.people]
            while team and team[-1] == EMPTY:
                team.pop()
            if tuple(team) != self.axis.team:
                self.change(team=tuple(team))

        def suggest(self):
            if self.axis.steps and not confirm(self, '用参考轴换掉现在的步骤？', '启动和循环里已经编的都会换掉，想留着先点「复制一套」。', '换掉'):
                return
            self.section = 'loop'
            self.boards['loop'].selected = -1
            self.change(opening=(), loop=axis_advice.suggest(self.axis.team))
            show_toast(self, '排好了。这是按各角色常见打法排的起点，可以照自己的习惯改。', tone='success')

        def pick(self, key):
            for name, board in self.boards.items():
                if name != key:
                    board.selected = -1
            self.section = key
            self.refresh()

        def _edit(self, steps, selected):
            self.boards[self.section].selected = selected
            self.change(**{self.section: tuple(steps)})

        def add(self, step):
            steps, i = list(getattr(self.axis, self.section)), self.boards[self.section].selected
            i = i+1 if 0 <= i < len(steps) else len(steps)
            steps.insert(i, step)
            self._edit(steps, i)

        def drop(self):
            steps, i = list(getattr(self.axis, self.section)), self.boards[self.section].selected
            if 0 <= i < len(steps):
                del steps[i]
                self._edit(steps, min(i, len(steps)-1))

        def move(self, key, start, to):
            steps = list(getattr(self.axis, key))
            steps.insert(to, steps.pop(start))
            self._edit(steps, to)

        def link(self, key, i):
            steps = list(getattr(self.axis, key))
            steps[i] = replace(steps[i], joined=not steps[i].joined)
            self.change(**{key: tuple(steps)})

        def shift(self, by):
            steps, i = getattr(self.axis, self.section), self.boards[self.section].selected
            if 0 <= i+by < len(steps):
                self.move(self.section, i, i+by)

        def set_seconds(self, value):
            self._set(seconds=float(value))

        def set_optional(self, on):
            self._set(optional=bool(on))

        def _set(self, **fields):
            step = self.step() if self.axis is not None and not self._loading else None
            if step is not None:
                steps, i = list(getattr(self.axis, self.section)), self.boards[self.section].selected
                steps[i] = replace(step, **fields)
                self._edit(steps, i)

        def keyPressEvent(self, event):
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.axis is not None and self.step():
                self.drop()
            else:
                super().keyPressEvent(event)

    return AxisPage(store, parent)
