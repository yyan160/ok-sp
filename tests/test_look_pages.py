"""新界面里点开、收起和换内容的过渡。离屏运行。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import look
from tests.test_look_settings import SettingsCase


class PageTests(SettingsCase):
    def setUp(self):
        from src.look import melt
        super().setUp()
        self.addCleanup(self.win.hide)
        self.enterContext(patch.object(melt, 'animations', lambda: self.moves))

    def form(self):
        """第一组设置的那张表和它的滚动区。"""
        return self.page.sections[0].form

    def folds(self):
        from src.look.melt import Fold
        return [fold for fold in self.win.findChildren(Fold) if fold.isVisible()]

    def test_rows_change_at_once_without_animations(self):
        self.moves = False
        self.form().config_widget_by_key['第0组开关'].switch_button.click()
        self.assertFalse(self.folds() or self.clock.moving)
        self.moves = True
        switch = self.form().config_widget_by_key['第0组开关'].switch_button
        switch.click()
        self.assertTrue(self.folds())
        self.moves = False
        switch.click()
        self.assertFalse(self.folds())

    def test_rows_of_a_switch_unfold_and_turn_back_half_way(self):
        form = self.form()
        switch, row = form.config_widget_by_key['第0组开关'].switch_button, form.config_widget_by_key['第0组第0项']
        self.page.anchors[1].click()
        self.step(2)
        self.assertTrue(row.isHidden())
        switch.click()
        fold, = self.folds()
        self.assertFalse(row.isHidden())  # 真的那几行马上就在
        first = dict(fold.new.all)
        self.step(.1)
        self.assertTrue(first)
        self.assertTrue(all(fold.new.all.get(k) is image for k, image in first.items()))
        at = fold.s.x
        self.assertTrue(0 < at < 1)
        switch.click()
        self.assertEqual(self.folds(), [fold])
        self.assertEqual(fold.s.x, at)
        self.assertEqual(fold.s.to, 0)
        self.step(2)
        self.assertFalse(self.folds() or self.clock.moving)
        self.assertTrue(row.isHidden())

    def test_replaced_content_fades_and_leaves_nothing_behind(self):
        from PySide6.QtWidgets import QLabel
        from src.look.melt import Melt, melt
        label = QLabel('旧的', self.win)
        label.show()
        melt([label], lambda: melt([label], lambda: label.setText('新的')))
        film, = self.win.findChildren(Melt)  # 套着的两次改动只淡一次
        self.assertEqual(label.text(), '新的')
        self.assertEqual(film.geometry(), label.geometry())
        self.step(1)
        self.assertTrue(film.isHidden())
        self.assertFalse(self.clock.moving)

    def show(self, widget):
        self.page.hide()
        self.win.layout().addWidget(widget)
        self.step(1)
        return widget

    def fading(self):
        from src.look.melt import Melt
        return [film for film in self.win.findChildren(Melt) if film.isVisible()]

    def rollback(self):
        with patch.object(look, '_log'):
            look.uninstall()
        self.step(1)
        self.assertFalse(self.folds() or self.fading())

    def test_reset_slides_the_switch_back_and_rollback_removes_the_fold(self):
        switch = self.form().config_widget_by_key['第0组开关'].switch_button
        self.page.anchors[1].click()
        self.step(1)
        switch.click()
        self.step(1)
        self.form().reset_clicked()
        switch.grab()
        self.step(.05)
        self.assertTrue(0 < switch.slide.x < 1)
        self.assertTrue(self.folds())
        self.rollback()
        switch.click()
        self.assertFalse(self.folds())
        self.assertFalse(self.form().config_widget_by_key['第0组第0项'].isHidden())

    def test_log_can_still_be_used_while_fading(self):
        from ok.ui.qt.shell.log_page import LogPage
        from PySide6.QtCore import Qt
        from src.look import shell
        log = self.show(LogPage(Path(self.enterContext(TemporaryDirectory())) / '日志'))
        shell.scroll_hint(log.view)
        log.append_lines([f'记录{i}' for i in range(200)])
        bar, button = log.view.verticalScrollBar(), log.tail_button
        bar.setValue(0)
        self.assertTrue(bar.property('active'))
        self.step(.08)
        self.assertTrue(0 < button.maximumWidth() < button.sizeHint().width())
        button.click()
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(button.grow.to, 0)
        self.assertTrue(self.fading())
        log.pause_button.click()
        self.assertTrue(log._paused)
        log.clear_button.click()
        self.assertTrue(log.view.document().isEmpty())
        self.assertTrue(all(f.testAttribute(Qt.WA_TransparentForMouseEvents) for f in self.fading()))
        self.step(1)
        self.assertTrue(button.isHidden())
        self.assertFalse(self.fading())
        log.append_lines(['新记录'] * 120)
        bar.setValue(0)
        self.step(.05)
        self.rollback()
        self.assertNotIn('grow', vars(button))
        self.assertIsNone(log.view.property('scrollHint'))
        self.assertGreaterEqual(button.maximumWidth(), button.sizeHint().width())
        button.click()
        self.assertTrue(button.isHidden())
        self.assertIsNone(bar.property('active'))

    def test_task_switch_waits_for_the_first_frame_and_skips_motion_when_disabled(self):
        from PySide6.QtCore import QRectF, Qt
        from PySide6.QtWidgets import QLabel, QWidget
        from src.look.desk import Desk, Stage
        right = self.show(QWidget())
        label = QLabel('第一项', right)
        label.setGeometry(right.rect().adjusted(0, 132, 0, 0))
        label.show()
        desk = SimpleNamespace(right=right, sky=lambda *_: None, slide=Desk.slide, bands=lambda: [QRectF(label.rect())])
        stage = desk.stage = Stage(desk)

        def change(text):
            label.setText(text)
            return label

        Desk.swap(desk, lambda: change('第二项'))
        self.assertTrue(stage.isVisible())
        self.assertTrue(stage.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertFalse(stage.springs)
        self.clock.toil(float('inf'))
        self.step(.08)
        self.assertTrue(0 < stage.springs[-1].x < 1)
        Desk.swap(desk, lambda: change('第一项'), -1)
        self.assertEqual(label.text(), '第一项')
        self.clock.toil(float('inf'))
        self.step(1)
        self.assertTrue(stage.isHidden())
        self.moves = False
        Desk.swap(desk, lambda: change('第二项'))
        self.assertTrue(stage.isHidden())
        self.assertFalse(self.clock.later or self.clock.moving)

    def test_cards_and_sheet_keep_the_control_and_reverse(self):
        from PySide6.QtWidgets import QWidget
        from src.look.desk import Cards, Sheet
        task = SimpleNamespace(config={'展开': False, '次数': 1, '下一项': True}, config_description={},
                               config_type={'展开': {'sub_configs': {True: ['次数']}}})
        task.default_config = dict(task.config)
        keys = ['展开', '下一项']
        desk = SimpleNamespace(window=lambda: self.win, reset=QWidget(self.win), edited=lambda _: None,
                               host_sky=lambda _: None, soften=lambda *_: None)
        cards = self.show(Cards(desk, task, keys, [('选项', 'gear', keys, '')], self.win))
        for body in (cards.body, None):
            if body is None:
                body = desk.sheet = Sheet(desk, cards.body, cards.body.tiles[0], 0)
                self.addCleanup(body.close_now)
                self.step(1)
            first, last = body.fields
            top = last.y()
            first.control.setFocus()
            first.control.click()
            self.assertTrue(task.config['展开'])
            self.assertEqual(last.y(), top)
            self.step(.08)
            middle, at = body.fields[1], last.y()
            self.assertTrue(top < at < top + middle.height())
            self.assertTrue(first.control.hasFocus())
            first.control.click()
            self.assertEqual(last.y(), at)
            self.assertEqual(middle.reveal.to, 0)
            self.step(1)
            self.assertEqual(body.fields, [first, last])
            self.assertEqual(last.y(), top)
            self.moves = False
            first.control.click()
            self.assertGreaterEqual(last.y(), top + body.fields[1].height())
            first.control.click()
            self.assertEqual(body.fields, [first, last])
            self.moves = True

    def test_a_page_built_on_first_use_gets_its_transitions_then(self):
        from ok.ui.qt.shell.lazy_page import LazyPage
        from src import axis_page
        from src.look import pages
        store = axis_page.data.Store(Path(self.enterContext(TemporaryDirectory())) / '轴')
        lazy = LazyPage(lambda: axis_page.build_page(store))
        lazy.setObjectName('ok_sp_axis')
        self.addCleanup(lazy.deleteLater)
        pages.added(SimpleNamespace(_pages={'ok_sp_axis': lazy}))   # 还没搭时不能出错，出错整个新界面都会退回去
        self.assertFalse(lazy.is_built())
        self.assertIn('refresh', vars(lazy.page()))

    def test_axis_action_names_and_help(self):
        from src import axis_page
        store = axis_page.data.Store(Path(self.enterContext(TemporaryDirectory())) / '轴')
        store.save(axis_page.data.parse('队伍: 灰姑娘\n1 奇袭, 长按技能 1秒, 长按普攻 1秒'))
        page = self.show(axis_page.build_page(store))
        page.help_button.click()
        self.assertIn('奇袭技', page.help_text.text())
        self.assertIn('用奇袭技或等待', page.help_text.text())
        board = page.boards['loop']
        for i, name in enumerate(('奇袭技', '技能长按', '蓄力')):
            board.selected = i
            page.pick('loop')
            self.assertIn(name, page.detail_name.text())
        board.mouseMoveEvent(SimpleNamespace(position=lambda: board.cell(2).center()))
        self.assertEqual(board.toolTip(), '按住左键，松开打出重击')

    def test_axis_hold_pair_and_hundredths(self):
        from src import axis_page
        store = axis_page.data.Store(Path(self.enterContext(TemporaryDirectory())) / '轴')
        store.save(axis_page.data.parse('队伍: 灰姑娘\n1 普攻 0.12秒'))
        page = self.show(axis_page.build_page(store))
        for kind in ('hold', 'wait', 'release'):
            page.palette_tiles.picked.emit(page.palette_tiles.steps.index(axis_page.make(kind)))
            if kind == 'hold':
                self.assertIn('结束前', page.status.text())
            if kind == 'wait':
                page.seconds.setValue(.07)
                page.seconds.plus_button.click()
                self.assertEqual(page.seconds.value(), .12)
        self.assertEqual(store.load(page.axis.name).loop[-2].seconds, .12)
        self.assertIn('可以用了', page.status.text())

    def test_axis_note_moves_with_its_tile_and_is_plain_text(self):
        from PySide6.QtWidgets import QScrollArea
        from src import axis_page
        from src.look import pages
        store = axis_page.data.Store(Path(self.enterContext(TemporaryDirectory())) / '轴')
        store.save(axis_page.data.parse('队伍: 灰姑娘, 汀思黎\n1 技能'))
        toast = self.enterContext(patch('ok.ui.qt.kit.show_toast'))
        page = self.show(axis_page.build_page(store))
        pages.added(SimpleNamespace(_pages={'打轴': page}))
        for kind, slot in (('ambush', 2), ('finish', 0)):
            page.palette_tiles.picked.emit(page.palette_tiles.steps.index(axis_page.make(kind, slot)))
            self.step(1)
            self.assertEqual(page.step().kind, kind)
            self.assertEqual(page.note.text(), '')
            page.note.insert('<b>等一下</b>' if slot else '红圈')
            self.assertEqual(store.load(page.axis.name).loop[-1].note, page.note.text())
        page.left_button.click()
        self.step(1)
        self.assertEqual(page.step().note, '红圈')
        board = page.boards['loop']
        board.selected = 3
        page.pick('loop')
        self.step(1)
        self.assertEqual(page.note.text(), '<b>等一下</b>')
        board.mouseMoveEvent(SimpleNamespace(position=lambda: board.cell(3).center()))
        self.assertIn('&lt;b&gt;等一下&lt;/b&gt;', board.toolTip())
        page.note.insert('字'*21)
        toast.assert_called_once()
        self.assertEqual(page.note.text(), '<b>等一下</b>')
        page.note.selectAll()
        page.note.backspace()
        self.assertEqual(store.load(page.axis.name).loop[-1].note, '')
        page.setFixedWidth(680)
        page.add(axis_page.make('hold_skill'))
        self.step(1)
        area = page.findChild(QScrollArea)
        self.assertLessEqual(area.widget().width(), area.viewport().width())

    def test_axis_moves_the_drawn_cells_and_restores_the_delete_button(self):
        from src import axis_page
        from src.look import pages
        store = axis_page.data.Store(Path(self.enterContext(TemporaryDirectory())) / '轴')
        page = self.show(axis_page.build_page(store))
        pages.added(SimpleNamespace(_pages={'打轴': page}))
        page.new_button.click()
        self.assertTrue(self.fading())
        self.step(1)
        board = page.boards['loop']
        page.add(axis_page.make('skill'))
        self.assertTrue(self.folds())
        self.step(1)
        page.add(axis_page.make('attack'))
        self.step(1)
        page.left_button.click()
        self.assertEqual(board.steps[0].kind, 'attack')
        self.step(.08)
        glide = board.cell.__self__
        x = glide.spots[0][0].x
        self.assertTrue(board.cell(0).left() < x < board.cell(1).left())
        self.assertEqual(board.at(board.cell(0).center()), 0)
        page.right_button.click()
        self.assertEqual(glide.spots[1][0].x, x)
        self.assertEqual(glide.spots[1][0].to, board.cell(1).left())
        self.step(1)
        page.drop_button.click()
        self.assertEqual(len(board.steps), 1)
        self.assertIn(board, [f.widget for f in self.fading()])
        page.add(axis_page.make('attack'))
        self.rollback()
        self.assertFalse({'cell', 'paintEvent'} & vars(board).keys())
        self.assertFalse({'refresh', 'show_axis', 'pick', 'add', 'drop'} & vars(page).keys())
        page.drop_button.click()
        self.assertEqual(len(board.steps), 1)
        self.assertFalse(self.folds())

    def test_workshop_signals_filter_sort_and_turn_pages_once(self):
        from ok.ui.qt.shell.lazy_page import LazyPage
        from src import workshop, workshop_page
        self.enterContext(patch('ok.core.script_packager.scan_import_folders', return_value=[]))
        self.enterContext(patch('ok.core.plugin_staging.pending_plugin_changes', return_value={}))
        win = SimpleNamespace(plugin_tab=SimpleNamespace(_busy=False))
        lazy = self.show(LazyPage(lambda: workshop_page.build_page(win)))
        page = lazy.page()
        page.populate(tuple(workshop.Plugin(str(i), f'作品{i}', '', '工具', '1.0.0') for i in range(12)), '目录')
        self.step(1)
        page.next.click()
        self.assertEqual(page.offset, 12)
        self.assertEqual(len(self.fading()), 2)
        self.step(1)
        page.sort._choose(1)
        self.assertEqual(page.offset, 0)
        self.assertEqual(len(self.fading()), 2)
        self.step(1)
        page.search.setText('作品11')
        self.assertEqual([item.name for item, widget in page.rows if widget.isVisible()], ['作品11'])
        self.assertEqual(len(self.fading()), 2)
        self.rollback()
        self.assertFalse({'filter', 'rebuild', 'working'} & vars(page).keys())
        page.search.clear()
        self.assertEqual(sum(widget.isVisible() for _, widget in page.rows), 10)
        self.assertFalse(self.fading())

    def test_pending_rows_are_ready_and_the_title_stays_in_place(self):
        from src import overview
        self.enterContext(patch.object(overview, '_status', return_value=([], '')))
        self.enterContext(patch.object(overview, '_pages', []))
        self.enterContext(patch.object(overview, '_seen', set()))
        page = self.show(overview.PendingPage())
        self.clock.settle()  # 首次显示也会刷新，等空页排好、过渡结束再加记录。
        self.assertFalse(self.folds())
        records = [SimpleNamespace(title=f'记录{i}', scope='说明', status='待核验', operation='操作', created_at='',
                                   archivable=True, file_name=str(i), digest='') for i in range(5)]
        page.refresh(records)
        self.step(.06)
        fold, = self.folds()
        self.assertGreater(fold.y(), 0)
        self.assertEqual(fold.runs[-1][1], page.records.y() + page.records.height())
        self.assertTrue(all(row.isVisible() for row in page.records.rows))
        self.assertGreater(fold.runs[-1][1], fold.runs[-1][0])
        page.refresh([])
        self.assertEqual(fold.s.to, 0)

    def test_about_opens_only_below_the_heading(self):
        from ok.ui.qt.about.UpdateCard import UpdateCard
        from PySide6.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget
        area, body = QScrollArea(), QWidget()
        area.setWidgetResizable(True)
        area.setWidget(body)
        card = UpdateCard('v1.0.0', SimpleNamespace(calculate_update_notes=lambda *_: ['改动'] * 3))
        layout = QVBoxLayout(body)
        layout.addWidget(QLabel('关于'))
        layout.addWidget(card)
        layout.addStretch()
        self.show(area)
        card._apply_versions((True, [dict(version='v1.0.1')]))
        fold, = self.folds()
        self.assertEqual(fold.y(), card.y())
        self.assertTrue(card.notes_edit.isVisible())
        self.assertGreater(fold.runs[-1][1], fold.runs[-1][0])
        self.step(1)
        self.assertFalse(self.folds())

    def test_only_new_rows_do_not_need_an_old_picture_and_scroll_takes_over(self):
        from src.look import melt
        from PySide6.QtCore import Qt
        self.page.anchors[1].click()
        self.step(1)
        with patch.object(melt, 'shoot', wraps=melt.shoot) as shots:
            self.form().config_widget_by_key['第0组开关'].switch_button.click()
        self.assertTrue(all(call.args[1].height() <= melt.Strips.HIGH for call in shots.call_args_list))
        fold, = self.folds()
        self.assertTrue(fold.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.bar.setValue(self.bar.value() + 10)
        self.assertFalse(self.folds())

    def test_repeated_changes_keep_one_layer_and_turning_motion_off_removes_it(self):
        from PySide6.QtWidgets import QLabel
        from src.look.melt import melt
        label = QLabel('甲', self.win)
        label.show()
        for text in ('乙', '丙', '甲'):
            melt([label], lambda: label.setText(text))
            self.step(.05)
            self.assertEqual(len(self.fading()), 1)
        self.moves = False
        melt([label], lambda: label.setText('丁'))
        self.assertEqual(label.text(), '丁')
        self.assertFalse(self.fading())

    def test_theme_opens_at_the_clicked_tab_and_can_turn_back(self):
        from PySide6.QtCore import Qt
        from ok.ui.qt.common.config import cfg
        from ok.ui.qt.kit import theme
        from src.look import glass, shell
        self.enterContext(patch.object(shell, 'animations', lambda: self.moves))
        self.enterContext(patch.object(cfg, 'save'))
        self.enterContext(patch.object(cfg, 'theme_mode', cfg.theme_mode))
        self.enterContext(patch.dict(glass.state, saved=None))
        self.addCleanup(theme.set_theme, theme.mode)
        tabs = self.page.theme_tabs
        before, after = ('dark', 'light') if glass.dark() else ('light', 'dark')
        target = tabs.item(after)
        target.click()
        cover = self.win.cover
        self.assertTrue(cover.testAttribute(Qt.WA_TransparentForMouseEvents))
        self.assertEqual(cover.at.toPoint(), target.mapTo(self.win, target.rect().center()))
        self.step(.1)
        at = cover.s.x
        self.assertTrue(0 < at < 1)
        tabs.item(before).click()
        self.assertIs(self.win.cover, cover)
        self.assertEqual((cover.s.x, cover.s.to), (at, 0))
        self.step(1)
        self.assertIsNone(self.win.cover)
        self.moves = False
        target.click()
        self.assertEqual(cfg.theme_mode, after)
        self.assertIsNone(self.win.cover)
        self.rollback()
        self.assertNotIn('base_tabs', vars(self.page))
        self.assertNotIsInstance(tabs._indicator, shell.Slide)
        self.assertIs(tabs._indicator.item(), target)

    def test_diagnosis_selection_and_tabs_follow_the_picture(self):
        from ok.ui.qt.debug.diagnosis_page import DiagnosisPage
        from PySide6.QtGui import QImage
        from src.look import shell
        self.enterContext(patch('ok.ui.qt.debug.diagnosis_page.list_shots', return_value=[]))
        page = self.show(DiagnosisPage())
        listing, tabs = page.shot_list, page.kind_tabs
        page._load = lambda _: None
        page.shots = [SimpleNamespace(title=text, time_text='', files={'boxed': text, 'original': text},
                                      path=lambda _, path=text: path) for text in ('甲', '乙')]
        listing.addItems(['甲', '乙'])
        listing.setCurrentRow(0)
        self.step(1)
        listing.setCurrentRow(1)
        self.assertTrue(listing.property('glide'))
        self.assertTrue(self.fading())
        image = QImage(32, 24, QImage.Format_RGB32)
        image.fill(0)
        page._on_image_loaded('乙', image)
        self.assertEqual(page.view.path, '乙')
        self.assertIn(page.view, [f.widget for f in self.fading()])
        tabs.item('original').click()
        self.step(.06)
        with patch.object(shell, 'tone', wraps=shell.tone) as tone:
            tabs.item('original').text_label.grab()
        self.assertEqual([call.args[0] for call in tone.call_args_list], ['text_secondary', 'ink'])
        self.assertTrue(tabs._indicator.is_animating())
        self.rollback()
        self.assertIsNone(listing.property('glide'))
        self.assertNotIn('empty', vars(page))

    def test_plugin_list_refresh_fades_with_no_downloads(self):
        from ok.ui.qt.plugins.PluginTab import PluginTab
        self.enterContext(patch('ok.ui.qt.plugins.PluginTab.scan_import_folders', return_value=[]))
        self.enterContext(patch('ok.ui.qt.plugins.PluginTab.pending_plugin_changes', return_value={}))
        self.enterContext(patch.object(PluginTab, '_schedule_update_checks'))
        page = self.show(PluginTab())
        page.refresh()
        film, = self.fading()
        self.assertTrue(film.widget.isAncestorOf(page.plugins))
        self.rollback()
        page.refresh()
        self.assertFalse(self.fading())


if __name__ == '__main__':
    unittest.main()
