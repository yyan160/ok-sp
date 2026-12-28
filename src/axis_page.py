"""「打轴」页：编辑每套轴，选一套给「实时辅助」里的「打轴」用。只读写 configs/axes 下的文字文件，不发送输入。

手写的轴每次改动立即保存。录制草稿先留在本页，补全后另存。"""
from dataclasses import replace
from html import escape

from src import axis_cells, axis_local, axis_share
from src.axis_cells import GAP, TILE
from src.daily_flow import axis as data, axis_advice, axis_record
from src.daily_flow.axis import EMPTY, KINDS, Axis, AxisError, make

TITLE = '打轴'
SECTIONS = (('opening', '启动', '开场只打一遍，可以留空'), ('loop', '循环', '启动后重复，留空时「程序打」接着普攻'))
PALETTE = ('skill', 'hold_skill', 'ultimate', 'finish', 'attack', 'charge', 'hold', 'release', 'gauge', 'dodge', 'wait')
HINTS = {'switch': '切到这个人', 'skill': '按一下 E', 'hold_skill': '按住 E', 'ultimate': '按一下 Q',
         'ambush': '等满环再切人，程序打按普通切人处理', 'finish': f'看到红圈按一下 {KINDS["finish"].label}',
         'attack': '普攻一段时间', 'charge': '按住左键，松开打出重击', 'gauge': '一直普攻，直到左下角圆盘变成金色',
         'hold': '按住左键，切人时别松手', 'release': '松开左键，打出重击',
         'dodge': '按一下 Shift', 'wait': '什么都不按'}


def build_page(store=None, parent=None):
    from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
    from PySide6.QtGui import QPainter, QPen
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
            return axis_cells.columns(self.width() if width is None else width, self.edge)

        def heightForWidth(self, width):
            rows = -(-max(1, len(self.steps))//self.columns(width))
            return rows*(TILE+GAP)

        def sizeHint(self):
            return QSize(4*(TILE+GAP), self.heightForWidth(max(self.width(), TILE)))

        minimumSizeHint = lambda self: QSize(TILE, TILE+GAP)

        def cell(self, i):
            return axis_cells.cell(i, self.columns(), self.edge)

        def at(self, point):
            return next((i for i in range(len(self.steps)) if self.cell(i).contains(point)), -1)

        def slot(self, i):
            return Axis(team=self.team, loop=tuple(self.steps)).slot(i)

        def mouseMoveEvent(self, event):
            hover = self.at(event.position())
            if hover != self.hover:
                self.hover = hover
                self.setCursor(Qt.CursorShape.PointingHandCursor if hover >= 0 else Qt.CursorShape.ArrowCursor)
                if hover >= 0:
                    step = self.steps[hover]
                    note = '<br>备注：' + escape(step.note) if step.note else ''
                    self.setToolTip(HINTS[step.kind] + note)
                else:
                    self.setToolTip('')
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
            axis_cells.draw(painter, self.cell(i), step, self.slot(i), self.team, selected=i == self.hover)


    class Palette(Tiles):
        """能加进去的动作。换人的格子跟着队伍变。"""

        def fill(self, team):
            self.team = team
            self.steps = tuple([make(kind, n) for kind in ('switch', 'ambush')
                                for n, name in enumerate(team, 1) if name != EMPTY]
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
        edge = axis_cells.EDGE

        def __init__(self, first=1, parent=None):
            super().__init__(parent)
            self.first = first  # 从第几格起能和前一格相连：循环的第一格接着循环的最后一格
            self.joint = -1     # 鼠标停在第几格和它前一格之间
            self.selected, self._from = -1, None
            self.active = False
            self.problem = None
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
            axis_cells.link(painter, self.cell((i or len(self.steps))-1), self.cell(i), i, faint)

        def draw(self, painter, i, step):
            axis_cells.draw(painter, self.cell(i), step, self.slot(i), self.team, wrong=i == self.problem,
                            selected=i == self.selected and self.active, hover=i == self.hover and i != self.selected)


    class AxisPage(QWidget):
        def __init__(self, store=None, parent=None):
            super().__init__(parent)
            self.setObjectName('ok_sp_axis')
            self.store = store or data.Store()
            self.axis = None
            self.recorder = self.raw = self.draft = None
            self.checked = self.problem = None
            self.whole = ''         # 刚录的这条没认出重复的一轮，可以自己指定从哪格起重复
            self.timer = QTimer(self)
            self.timer.timeout.connect(self.record_status)
            self.section = 'loop'
            self._loading = False
            outer = QVBoxLayout(self)
            outer.setContentsMargins(0, 0, 0, 0)
            self.scroll = scroll = QScrollArea()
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
            title = QHBoxLayout()
            title.addWidget(Label('打轴', 'display'))
            title.addStretch(1)
            self.help_button = Button('怎么用', size='small')
            title.addWidget(self.help_button)
            self.share_button = Button('分享到工坊', 'export', size='small')
            self.share_button.clicked.connect(lambda: axis_share.share(self, self.axis))
            title.addWidget(self.share_button)
            top.addLayout(title)
            top.addWidget(Label('录一遍或点格子编轴。到「实时辅助」打开打轴，选自己打或程序打。', 'secondary', word_wrap=True))
            self.help_text = Label('拖动格子换位置，点两格之间连起来，紧跟上一步按。问号表示没亮就跳过，黄点是备注。\n'
                                   '普攻次数选「自动」沿用游戏模式，填数字就按次数连点。时间可写两位小数，加减每次 0.05 秒。\n'
                                   '防御后默认从头打这一串普攻。填「第几下起算数」，点够了就接着打。\n'
                                   '处决等红圈，奇袭技等满环，程序打按普通切人处理。按住普攻后只能切人、用奇袭技或等待，段末前要松开。\n'
                                   '经典模式松手出重击，化解和轴外的闪避要自己按。简化模式按住会连招。', 'secondary', word_wrap=True)
            self.help_text.hide()
            self.help_button.clicked.connect(lambda: self.help_text.setVisible(self.help_text.isHidden()))
            top.addWidget(self.help_text)
            page.addLayout(top)
            page.addWidget(self._head())
            self.timing = Label('', 'secondary', word_wrap=True)
            self.timing.hide()
            page.addWidget(self.timing)
            self.clock = QTimer(self)
            self.clock.timeout.connect(self.show_timing)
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
            self.record_button = Button('录一遍', 'timer', 'primary', 'small')
            self.record_button.clicked.connect(self.record)
            row.addWidget(self.record_button)
            self.record_note = Label('打开游戏，任选一场战斗，自己打完再回来改轴。', 'secondary', word_wrap=True)
            row.addWidget(self.record_note, 1)
            self.retry = Button('重新整理', size='small')
            self.retry.clicked.connect(self.result)
            row.addWidget(self.retry)
            layout.addLayout(row)
            row = QHBoxLayout()
            self.mode = Label('正在用', 'strong')
            row.addWidget(self.mode)
            self.names = ComboBox()
            self.names.setMinimumWidth(190)
            self.names.activated.connect(lambda _: self.open(self.names.currentText()))
            row.addWidget(self.names)
            self.use_button = Button('选用这套轴', 'check', 'primary', 'small')
            self.use_button.clicked.connect(lambda: self.open(self.names.currentText()))
            row.addWidget(self.use_button)
            self.title = QLineEdit()
            self.title.setPlaceholderText('给这套轴起个名字')
            self.title.setMinimumWidth(170)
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
            self.status.setTextFormat(Qt.PlainText)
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
            if key == 'loop':
                self.mark = Button('从这里循环', size='small')
                self.mark.clicked.connect(self.mark_loop)
                row.addWidget(self.mark)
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
            detail = QVBoxLayout(self.detail)
            detail.setContentsMargins(0, 0, 0, 0)
            detail.setSpacing(8)
            row = QHBoxLayout()
            detail.addLayout(row)
            row.setSpacing(8)
            self.detail_name = Label('', 'strong')
            row.addWidget(self.detail_name)
            self.seconds_label = Label('时间（秒）', 'secondary')
            self.seconds = NumberBox(1, .01, 90, .05, decimals=2)
            self.seconds.setFixedWidth(150)
            self.seconds.valueChanged.connect(self.set_seconds)
            self.taps_label = Label('次数', 'secondary')
            self.taps = NumberBox(0, 0, 9000)
            self.taps.spin_box.setSpecialValueText('自动')
            self.taps.setFixedWidth(146)
            self.taps.valueChanged.connect(lambda value: self._set(taps=value))
            self.optional_label = Label('没亮就跳过', 'secondary')
            self.optional = Switch()
            self.optional.toggled.connect(self.set_optional)
            self.joined_label = Label('合轴', 'secondary')
            self.joined_label.setToolTip('紧跟上一步按，不等它放完')
            self.joined = Switch()
            self.joined.toggled.connect(lambda on: self._set(joined=bool(on)))
            for widget in (self.seconds_label, self.seconds, self.taps_label, self.taps, self.optional_label,
                           self.optional, self.joined_label, self.joined):
                row.addWidget(widget)
            row.addStretch(1)
            row = QHBoxLayout()
            row.setSpacing(8)
            detail.addLayout(row)
            self.counts_label = Label('第几下起算数', 'secondary')
            self.counts_label.setToolTip('从这串普攻的第一下算。简化模式请同时填次数。')
            self.counts = NumberBox(0, 0, 9000)
            self.counts.spin_box.setSpecialValueText('打完')
            self.counts.setFixedWidth(126)
            self.counts.valueChanged.connect(lambda value: self._set(counts=value))
            row.addWidget(self.counts_label)
            row.addWidget(self.counts)
            row.addWidget(Label('备注', 'secondary'))
            self.note = QLineEdit()
            self.note.setPlaceholderText('最多 20 个字，例如「等黄圈再按」')
            self.note.textEdited.connect(self.set_note)
            row.addWidget(self.note, 1)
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

        # 录一场 ------------------------------------------------------------
        @staticmethod
        def task():
            from ok import og
            tasks = getattr(og.executor, 'trigger_tasks', ())
            return next((t for t in tasks if hasattr(t, 'start_recording')), None)

        def show_timing(self):
            report = getattr(self.task(), 'last_timing', '')
            if report and report != self.timing.text():
                self.timing.setText(report)
                self.timing.show()

        def record(self):
            if self.recorder:
                self.recorder.stop_recording()
                self.record_status()
                return
            from ok import og
            task = self.task()
            if not task:
                self.record_note.setText('请先启动助手，再点「录一遍」。')
                return
            self.current, reason = task.start_recording(self.axis.team if self.axis else (), og.app.start_controller)
            if reason:
                self.record_note.setText(reason)
                return
            self.recorder = task
            self.waiting = task.executor.paused
            self.record_button.setText('停止录制')
            self.retry.hide()
            self.timer.start(100)
            self.record_status()

        def record_status(self):
            task = self.recorder
            if not task:
                return
            if self.current.end is None:
                if task.executor.paused and self.waiting:
                    from ok import og
                    from src.start_queue import start_watching
                    start_watching(task.executor, og.app.start_controller)
                    if task.executor.paused:
                        self.record_note.setText('等游戏连接，连不上时请点右上角启动助手。')
                        return
                if not task.executor.paused:
                    self.waiting = False
                    view = task.view()
                    if view:
                        self.record_note.setText(view.words+'。只看不按，打完自动停止，也可以按 F10。')
                    return
                task.stop_recording()  # 小窗的 F10 可能先暂停了执行器
            self.timer.stop()
            self.recorder = None
            self.record_button.setText('录一遍')
            self.result(self.current)
            self.current = None

        def result(self, raw=None):
            raw = raw or self.raw
            found = raw.order()
            note = raw.summary()+'\n'+raw.report
            self.checked = self.problem = None
            if found is None:
                self.record_note.setText(note+'没录到可用的按键，请确认队伍顺序后再录。')
                self.refresh()
                return
            self.raw = raw
            self.draft = replace(found, name=self.store.free(found.name))
            self.checked, self.problem = self.draft, raw.problem
            self.whole = '' if raw.repeats else self.draft.name
            self.record_note.setText(note+('已找到循环。' if raw.repeats else axis_record.NO_LOOP))
            if self.reload(self.draft.name):
                self.change()

        def mark_loop(self):
            note = self.record_note.text().partition(axis_record.NO_LOOP)[0]
            try:
                order = axis_record.mark_loop(self.axis, self.boards['loop'].selected)
            except AxisError as error:
                self.record_note.setText(note+axis_record.NO_LOOP+'\n'+error.problems[0])
                return
            self.record_note.setText(note+'已标好循环。')
            self.section = 'loop'
            self.change(opening=order.opening, loop=order.loop)

        # 数据 --------------------------------------------------------------
        def options(self):
            return self.store.names()+([self.draft.name] if self.draft else [])

        def showEvent(self, event):
            super().showEvent(event)
            self.show_timing()
            self.clock.start(1000)
            # 工坊另存的轴直接写进同一个目录。回到这页时补进列表，正在用的那条不变（#378）。
            if not self.isEnabled() or [self.names.itemText(i) for i in range(self.names.count())] != self.options():
                self.reload(self.draft.name if self.draft and self.axis is self.draft else '')

        def hideEvent(self, event):
            self.clock.stop()
            super().hideEvent(event)

        def view(self, name):
            self.reload(name)
            self.names.setFocus()
            self.scroll.verticalScrollBar().setValue(0)

        def reload(self, name=''):
            try:
                self.active = axis_local.selected(self.store)
            except (OSError, ValueError):
                self.active = ''
                self.setEnabled(False)
                if self.draft:
                    self.open(self.draft.name, use=False)
                else:
                    self.show_axis(None, '请先检查工坊备份和打轴文件权限，再重新打开这页。')
                return False
            self.setEnabled(True)
            names = self.options()
            self._loading = True
            self.names.clear()
            self.names.addItems(names)
            self._loading = False
            if names:
                self.open(name or self.active or names[0], use=False)
            else:
                self.show_axis(None)
            return True

        def open(self, name, *, use=True):
            draft = self.draft and self.draft.name == name
            try:
                found, problem = self.draft if draft else self.store.load(name, draft=True), ''
            except AxisError as error:
                found, problem = None, f'「{name}」读不出来：{error.problems[0]}'
            except (OSError, UnicodeError) as error:
                found, problem = None, f'「{name}」读不出来：{error}'
            self.names.setCurrentText(name)
            if use and not draft:
                self.store.use(name)
                self.active = name
            self.section = 'loop'
            for board in self.boards.values():
                board.selected = -1
            self.show_axis(found, problem)

        def show_axis(self, found, problem=''):
            self.axis = found
            self.empty.setVisible(not self.options())
            self.editor.setVisible(found is not None)
            for widget in (self.names, self.delete_button):
                widget.setEnabled(bool(self.options()))
            for widget in (self.copy_button, self.out_button, self.title, self.title_label):
                widget.setEnabled(found is not None)
            self.refresh(problem)

        def refresh(self, problem=''):
            found = self.axis
            viewing = bool(found and found.name != self.active)
            self.mode.setText('查看中' if viewing else '正在用' if self.active else '未选用')
            problems = data.check(found) if found else []
            ready = bool(found and not problems and found is not self.draft)
            self.use_button.setVisible(viewing)
            for button in (self.use_button, self.share_button):
                button.setEnabled(ready)
            self.retry.setVisible(bool(found and found is self.draft and not self.recorder))
            self.mark.setVisible(bool(found and found.name == self.whole and not found.opening))
            self.mark.setEnabled(self.section == 'loop' and self.boards['loop'].selected > 0)
            advice = axis_advice.tips(found) if found else []
            self.advice.setText('建议：' + '；'.join(advice))
            self.advice.setVisible(bool(advice))
            if found is None:
                self.title.clear()
                self._say(problem, 'danger' if problem else 'text_secondary')
                return
            self._loading = True
            self.title.setMaxLength(max(self.store.LONGEST, len(found.name.encode('utf-16-le'))//2))
            self.title.setText(found.name)
            for n, box in enumerate(self.people):
                box.setCurrentText(found.team[n] if n < len(found.team) else EMPTY)
            self._loading = False
            for key, board in self.boards.items():
                board.steps, board.team = getattr(found, key), found.team
                board.problem = None
                if self.problem is not None and found == self.checked:
                    index = self.problem-(len(found.opening) if key == 'loop' else 0)
                    if 0 <= index < len(board.steps):
                        board.problem = index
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
                self.detail_name.setText('选中：' + (data.describe(step, found.team) if step.switches else info.name))
                for widget in (self.seconds_label, self.seconds):
                    widget.setVisible(bool(info.longest))
                for widget in (self.taps_label, self.taps, self.counts_label, self.counts):
                    widget.setVisible(step.kind == 'attack')
                self.taps.setValue(step.taps)
                self.counts.setValue(step.counts)
                for widget in (self.optional_label, self.optional):
                    widget.setVisible(info.lit)
                if info.longest:
                    self.seconds.setRange(.01, info.longest)
                    self.seconds.setValue(step.seconds)
                if self.note.text() != step.note:
                    self.note.setText(step.note)
                self.optional.setChecked(step.optional)
                for widget in (self.joined_label, self.joined):
                    widget.setVisible(self.boards[self.section].selected >= self.boards[self.section].first)
                self.joined.setChecked(step.joined)
                self._loading = False
            if found is self.draft:
                if problems:
                    self._say('录制草稿未保存，原始按键还在本页。'+'；'.join(problems), 'warning')
                else:
                    self._say('没存上，草稿还在。请检查重名、磁盘空间和文件权限。', 'warning')
            elif problems:
                self._say('还不能用：' + '；'.join(problems), 'warning')
            elif viewing:
                state = f'正在用「{self.active}」' if self.active else '还没有选用轴'
                self._say(state + '。点「选用这套轴」才会切换，打轴开关不变。', 'text_secondary')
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
            changed = replace(self.axis, **fields)
            try:
                if self.axis is self.draft:
                    self.axis = self.draft = changed
                    if not data.check(changed):
                        self.keep()
                        return
                else:
                    axis_local.edit(self.store, changed, self.axis.name)
                    self.axis = changed
            except OSError:
                if self.axis is not self.draft:
                    show_toast(self, '没存上，请检查磁盘空间和文件权限。', tone='danger')
            self.refresh()

        def keep(self):
            """录好的草稿能打了，存成正式的一条。正在用的不变，原来没选用的也不替他选。"""
            saved = axis_local.create(self.store, self.draft, select=False)
            if self.whole == self.draft.name:
                self.whole = saved
            self.draft = self.raw = None
            self.reload(saved)

        # 操作 --------------------------------------------------------------
        def create(self, source):
            try:
                axis_local.create(self.store, source, select=True)
            except OSError:
                show_toast(self, '没存上，请检查磁盘空间和文件权限。', tone='danger')
                return
            self.reload()
            return True

        def rename(self):
            name = ' '.join(self.title.text().split())
            if self._loading or self.axis is None or not name or name == self.axis.name:
                return
            if self.axis is self.draft:
                self.draft = replace(self.axis, name=self.store.free(name))
                if self.axis.name == self.whole:
                    self.whole = self.draft.name
                self.reload(self.draft.name)
                return
            try:
                saved = axis_local.rename(self.store, self.axis, name)
                if self.axis.name == self.whole:
                    self.whole = saved
            except OSError:
                saved = self.axis.name
                show_toast(self, '没能改名，请检查磁盘空间和文件权限。', tone='danger')
            self.reload(saved)

        def remove(self):
            name = self.names.currentText()
            if name and confirm(self, f'删除「{name}」？', '删掉后找不回来，需要的话先导出。', '删除', danger=True):
                if self.draft and name == self.draft.name:
                    self.draft = self.raw = None
                else:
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
            if self.create(found):
                show_toast(self, f'已导入「{self.axis.name}」', tone='success')

        def send_out(self):
            QApplication.clipboard().setText(data.dump(self.axis))
            show_toast(self, '已复制，直接粘贴发给别人就行。', tone='success')

        def set_team(self):
            if self._loading or self.axis is None:
                return
            team = [data.team_name(box.currentText()) or EMPTY for box in self.people]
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

        def set_note(self, note):
            try:
                data.check_note(note)
            except AxisError as error:
                self.note.setText(self.step().note)
                show_toast(self, str(error), tone='warning')
                return
            self._set(note=note)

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
