"""各页里点一下就换掉、冒出来的地方，配上过渡。这里只管什么时候动，怎么动在 melt 里。"""
from difflib import SequenceMatcher
from functools import partial

from PySide6.QtCore import QEvent, QPoint, QRectF
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QLabel, QScrollArea

from src.look.controls import solid, tone
from src.look.melt import END, Melt, melt, seen, unfold
from src.look.motion import PAGE, POP, SLIDE, Spring, clock, cut
from src.look.settings import Mark
from src.look.shell import SMOOTH, restore, watch


def melting(where):
    """改之前照一张，改完让它淡掉。where(页面) 给出要淡的那几块。"""
    def change(original):
        def run(page, *args, **kwargs):
            return melt(where(page), lambda: original(page, *args, **kwargs))
        return run
    return change


def unfolding(parts, inside=lambda owner: owner):
    """改之前和改之后各问一遍 parts(谁, 位置)：多出来的几行展开，少掉的收起，下面的跟着滑。"""
    def change(original):
        def run(owner, *args, **kwargs):
            area = inside(owner)
            while area is not None and not isinstance(area, QScrollArea):
                area = area.parentWidget()
            if area is None or not area.isVisible():
                return original(owner, *args, **kwargs)

            def place(widget):
                top = widget.mapTo(area.widget(), QPoint()).y()
                return top, top + widget.height()

            def refresh():
                original(owner, *args, **kwargs)
                if parts is records:
                    for row in owner.records.rows:
                        row.show()

            # 只添行时原来的内容都还在，省去整屏重画。
            removing = parts is not rows or any(
                not row.isHidden() and not owner._ConfigContentMixin__is_config_visible(key, set())
                for key, row in owner.config_widget_by_key.items())
            return unfold(area, lambda: parts(owner, place), refresh, removing=removing)
        return run
    return change


# ---- 设置、通知：开关底下的几行 ----

def rows(form, place):
    end = place(form.card)[1]
    shown = [(key, *place(row)) for key, row in form.config_widget_by_key.items() if not row.isHidden()]
    return [*sorted(shown, key=lambda row: row[1]), (END, end, end)]


# ---- 日志 ----

def tail(original):
    """「跳到最新」从旁边长出来，用完收回去。"""
    def run(page, *_):
        button, on = page.tail_button, not page._at_tail()
        if not hasattr(page.window(), 'look_paint'):
            return original(page)
        s = vars(button).get('grow')
        if s is None:
            width = button.maximumWidth()

            def undo():
                clock.moving.pop(s, None)
                button.setMaximumWidth(width)
                del button.grow
                original(page)

            restore(page, undo)

            def fit():
                x = cut(s.x)
                button.setVisible(s.to == 1 or x > .02)
                button.setMaximumWidth(width if x == 1 else max(1, round(button.sizeHint().width() * x)))
            s = button.grow = Spring(0, SLIDE, .002, [fit])
        if s.to != on:
            s.aim(on) if seen(page) else s.jump(on)
    return run


def to_tail(original):
    """点「跳到最新」才淡过去；新日志一行行接上来时照旧直接跟着。"""
    def run(page):
        return melt([] if page._at_tail() or page.tail_button.isHidden() else [page.view], lambda: original(page))
    return run


# ---- 诊断 ----

def shots(page):
    """截图列表里的亮块也滑过去。"""
    listing = page.shot_list
    view, mark = listing.viewport(), Mark(listing.viewport().update)
    listing.setProperty('glide', True)

    def spot():
        item = listing.currentItem()
        return QRectF(listing.visualItemRect(item)) if item else None

    def paint(_, event):
        box = spot() if event.type() == QEvent.Paint and hasattr(listing.window(), 'look_paint') else None
        if box:
            with QPainter(view) as p:
                p.setRenderHints(SMOOTH)
                solid(p, mark.rect(box), 14, tone('tile'))

    def move(row):
        if row >= 0 and seen(listing):
            mark.aim(spot())

    def undo():
        listing.currentRowChanged.disconnect(move)
        listing.setProperty('glide', None)
        view.removeEventFilter(eye)

    eye = watch(view, paint)
    listing.currentRowChanged.connect(move)
    restore(listing, undo)


# ---- 关于：检查更新 ----

def update(card, place):
    line, (top, end) = card.controls_layout.geometry(), place(card)
    said = tuple((label.text(), label.isHidden()) for label in card.findChildren(QLabel) if label is not card.notes_edit)
    notes = [] if card.notes_edit.isHidden() else [(card.notes_edit.text(), *place(card.notes_edit))]
    edge = top + line.bottom() + 1
    return [('头', top, top), (said, top + line.top(), edge), ('说明', edge, edge), *notes, ('末行', end, end)]


# ---- 待核验 ----

def records(page, place):
    top, edge = place(page.state)
    end = place(page.records)[1] if page.records.isVisible() else edge
    lines = [((row.title_label.text(), row.description_label.text()), *place(row)) for row in page.records.rows]
    said = page.state.tone, page.summary.text(), page.hint.text(), page.open_button.isHidden()
    return [('头', top, top), (said, top, edge), ('记录', edge, edge), *lines, ('末行', end, end)]


# ---- 打轴 ----

class Glide:
    """一段轴的格子：加一步、删一步、换位置时，各自滑到新的位置，新加的从小长出来。
    只有画的时候用滑到一半的位置，点的是哪一格仍按排好的算，拖着走不会来回跳。"""

    def __init__(self, board):
        self.board, self.real, self.steps, self.spots, self.drawing = board, board.cell, (), [], False
        paint = board.paintEvent

        def show(event):
            self.drawing = True
            try:
                paint(event)
            finally:
                self.drawing = False

        def undo():
            del board.cell, board.paintEvent

        board.cell, board.paintEvent = self.cell, show
        restore(board, undo)
        self.follow()

    def moving(self, spot):
        return any(spring in clock.moving for spring in spot)

    def cell(self, i):
        rect = self.real(i)
        if not self.drawing or i >= len(self.spots) or not self.moving(self.spots[i]):
            return rect
        x, y, size = (spring.x for spring in self.spots[i])
        rect.moveTo(x, y)
        out = rect.width() * (1 - size) / 2
        return rect.adjusted(out, out, -out, -out)

    def follow(self):
        old, new = self.steps, tuple(self.board.steps)
        if new == old:
            return
        self.steps, live = new, seen(self.board)
        high = max((self.real(i).bottom() for i in range(len(old))), default=0)
        for i, spot in enumerate(self.spots):
            if not self.moving(spot):  # 停着的先对准现在的位置，窗口可能变过大小
                spot[0].x, spot[1].x = self.real(i).x(), self.real(i).y()
        left, spots = dict(enumerate(self.spots)), [None] * len(new)
        for kind, a, b, c, d in SequenceMatcher(None, old, new, False).get_opcodes():
            if kind == 'equal' or kind == 'replace' and b - a == d - c:
                spots[c:d] = [left.pop(i, None) for i in range(a, b)]
        for i, step in enumerate(new):  # 换了位置的认出来还是它
            spots[i] = spots[i] or next((left.pop(k) for k in [*left] if old[k] == step), None)
        for i, spot in enumerate(spots):
            to, fresh = self.real(i), spot is None
            if fresh:
                spot = spots[i] = [Spring(to.x(), PAGE, .05), Spring(to.y(), PAGE, .05), Spring(.6, POP, .002)]
                for spring in spot:
                    spring.heard = [self.board.update]
            for spring, end in zip(spot, (to.x(), to.y(), 1.)):
                spring.aim(end) if live and (not old or to.y() < high) else spring.jump(end)  # 新起的一行由展开的动画带出来
        self.spots = spots


def axis(page):
    """换一套轴整块淡过去；选中一步，下面那一行设置展开；格子多到换行，下面的让开。"""
    from src.axis_page import GAP, TILE
    head, tools, area = page.names.parentWidget(), page.detail.parentWidget(), page.editor
    while not isinstance(area, QScrollArea):
        area = area.parentWidget()
    glides = [Glide(board) for board in page.boards.values()]

    def lines(card):
        """卡片里从上到下的每一行，最后加一条底边。格子那一块按行拆开。"""
        top, out, layout = card.mapTo(area.widget(), QPoint()).y(), [], card.layout()
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item.isEmpty() or item.geometry().height() <= 0:
                continue
            box, high = item.geometry(), item.geometry().height()
            key = (i, page.detail_name.text()) if item.widget() is page.detail else i
            tall = TILE + GAP if item.widget() in page.boards.values() else high
            for k in range(max(1, round(high / tall))):
                out.append(((id(card), key, k), top + box.y() + k * tall, top + box.y() + min(high, (k + 1) * tall)))
        return [*out, ((id(card), END), out[-1][2], out[-1][2])]

    def parts():
        cards = [head, page.people[0].parentWidget(), *(board.parentWidget() for board in page.boards.values()), tools]
        return [line for card in cards for line in lines(card)]

    def refreshed(change):
        change()
        for glide in glides:
            glide.follow()

    def another(change):
        for glide in glides:
            glide.steps, glide.spots = (), []
        melt([area], change)

    def edit(change):
        unfold(area, parts, change)

    def remove(change):
        board = page.boards[page.section]
        if board.selected == len(board.steps) - 1 and board.steps and seen(board):
            before = board.grab()
            edit(change)
            Melt(board, before)
        else:
            edit(change)

    wrap(page, 'refresh', refreshed)
    wrap(page, 'show_axis', another)
    wrap(page, 'pick', edit)
    wrap(page, 'add', edit)
    wrap(page, 'drop', remove, page.drop_button.clicked)


def wrap(page, name, change, *signals):
    """页面自己在函数里定义了类，只改这一页。已经连到旧方法的信号一起换，退出时原样接回去。"""
    old = getattr(page, name)

    def run(*args, **kwargs):
        return change(lambda: old(*args, **kwargs))

    def undo():
        delattr(page, name)
        for signal in signals:
            signal.disconnect(run)
            signal.connect(old)

    restore(page, undo)
    setattr(page, name, run)
    for signal in signals:
        signal.disconnect(old)
        signal.connect(run)


# ---- 创意工坊 ----

def workshop(page):
    def results(change):
        # 卡片自己滑入，输入时只给页码和总数留过渡，避免每个字都截整页。
        return melt([page.gallery.position, page.count], change)

    wrap(page, 'filter', results, page.search.textChanged)
    wrap(page, 'rebuild', results, page.sort.picked)


def built(lazy):
    page = lazy._page
    if type(page).__name__ == 'Workshop' and page.gallery and 'rebuild' not in vars(page):
        workshop(page)
    elif lazy.objectName() == 'ok_sp_axis' and 'refresh' not in vars(page):
        axis(page)


def added(win):
    for page in win._pages.values():
        if page.objectName() == 'ok_sp_axis' and hasattr(page, 'boards') and 'refresh' not in vars(page):
            axis(page)      # 第一次点开才搭的，搭好时走 built


def patches():
    from ok.ui.qt.about.UpdateCard import UpdateCard
    from ok.ui.qt.debug.diagnosis_page import DiagnosisPage
    from ok.ui.qt.MainWindow import MainWindow
    from ok.ui.qt.plugins.PluginTab import PluginTab
    from ok.ui.qt.shell.lazy_page import LazyPage
    from ok.ui.qt.shell.log_page import LogPage
    from ok.ui.qt.tasks.config_form import ConfigContentMixin
    from src import axis_share, workshop_page
    from src.look import axis_preview
    from src.look.workshop import Gallery
    from src.overview import PendingPage
    view, viewer = lambda page: [page.view], lambda page: [page.view.parentWidget()]
    change = [
        (axis_share, 'preview', lambda original: axis_preview.share),
        (workshop_page, 'build_page', lambda original: partial(original, gallery=Gallery)),
        (ConfigContentMixin, '_ConfigContentMixin__apply_sub_config_visibility', unfolding(rows)),
        (LogPage, '_apply_filter', melting(view)), (LogPage, 'clear', melting(view)),
        (LogPage, 'toggle_pause', melting(lambda page: [page.view, page.pause_button])),
        (LogPage, 'scroll_to_tail', to_tail), (LogPage, '_sync_tail_button', tail),
        (DiagnosisPage, '_show_selection', melting(viewer)), (DiagnosisPage, '_on_image_loaded', melting(view)),
        (PluginTab, 'refresh', melting(lambda page: [page.plugins.parentWidget().parentWidget()])),
        (PendingPage, 'refresh', unfolding(records, lambda page: page.state))]
    change += [(UpdateCard, name, unfolding(update)) for name in
               ('check_for_updates', '_apply_versions', '_selection_changed', '_apply_update_result')]
    return change, [(DiagnosisPage, '__init__', shots), (MainWindow, 'add_page', added), (LazyPage, 'page', built)]
