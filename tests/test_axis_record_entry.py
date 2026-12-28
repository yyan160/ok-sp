"""录制入口和编辑页的交接，离屏运行。"""
import os
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

try:
    import win32api
    from PySide6.QtWidgets import QApplication
    from ok import og
    from src import axis_local, axis_overlay, axis_page
    from src.tasks import AxisTask as module
    from tests.test_axis_task import Case
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')

from src.daily_flow import axis
from src.daily_flow.axis_play import Seen
from src.daily_flow.window_lease import default_lease_manager
from tests.test_axis_record import TEAM, record, rotation, steps


class ScreenTests(unittest.TestCase):
    def test_classic_and_simple_combat_without_a_saved_axis(self):
        from tests.test_axis_task import AxisTask, ClassicScreenTests, make
        ClassicScreenTests.setUpClass()
        screen = ClassicScreenTests()
        task = make(AxisTask)
        self.addCleanup(task.stop_recording)
        task.executor.configure_mock(trigger_tasks=[task], exclusive_owner=None, current_job=None, paused=False)
        task.executor.feature_set = screen.features
        task.on_foreground = lambda: True
        self.enterContext(patch.object(module.axis_keys, 'Watch', lambda *a, **kw: MagicMock()))
        self.enterContext(patch.object(module, 'f10_down', lambda: False))
        self.enterContext(patch.object(module, 'monotonic', lambda: now))
        for simple in (True, False):
            for who in (module.SELF, module.PROGRAM):
                now = 10.
                task.config[module.WHO] = who
                raw, reason = task.start_recording((), SimpleNamespace(starting=False))
                self.assertFalse(reason)
                for slot, key in ((2, 'e'), (2, '3'), (3, 'lmb')):
                    frame = screen.screen(slot, 0, simple)
                    screen.features.check_size(frame)
                    task.picture = lambda: frame
                    now += .2
                    task.run()
                    task.pressed(key, now+.01)
                    task.released(key, now+.06)
                task.stop_recording(now+.1)
                self.assertEqual([s.kind for s in raw.order().steps if s.kind != 'wait'],
                                 ['switch', 'skill', 'switch', 'attack'])
                self.assertEqual(raw.order().steps[0].slot, 2)
                self.assertEqual(axis.check(raw.order())[0], '还没选队伍')
        task.executor.interaction.foreground_input.assert_not_called()


class Setup(Case):
    def setUp(self):
        super().setUp()
        task = self.task
        task.executor.configure_mock(trigger_tasks=[task], exclusive_owner=None, current_job=None, paused=False)
        self.controller = SimpleNamespace(starting=False)
        self.enterContext(patch.object(module, 'f10_down', lambda: False))
        self.enterContext(patch.object(module.team_wheel, '_people',
                                       lambda: SimpleNamespace(recognize_wheel=lambda *a, **k: None)))
        self.foreground = True
        task.on_foreground = lambda: self.foreground
        task.picture = lambda: '画面'
        task.engage = MagicMock()
        self.addCleanup(task.stop_recording)

    def start(self):
        raw, reason = self.task.start_recording(TEAM, self.controller)
        self.assertFalse(reason)
        self.assertEqual(axis_overlay.current().words, '录制中 · 0 秒')
        self.task.run()
        self.assertTrue(default_lease_manager().held)
        return raw


class EntryTests(Setup):
    def test_wheel_keeps_the_named_detective(self):
        wheel = SimpleNamespace(members=('detective-muninn',))
        reader = SimpleNamespace(recognize_wheel=lambda *a, **k: wheel)
        self.enterContext(patch.object(module.team_wheel, '_people', lambda: reader))
        raw, _ = self.task.start_recording(('海基',), self.controller)
        self.task.run()
        self.task.stop_recording()
        self.assertEqual(raw.team[0], '海基')

    def test_recorded_dark_skill_skips_without_extra_attacks_in_round_two(self):
        raw = self.start()
        start = self.now
        for i in range(1, 68):
            self.now = start+i/20
            self.state.update(skill_ready=i == 25, skill_dim=i >= 37, ultimate_dim=1 < i < 37)
            self.task.run()
        for at, key, duration in ((0, 'lmb', 1.25), (1.25, 'e', .05), (1.55, 'shift', .05),
                                  (1.85, 'lmb', 1.25), (3.10, 'shift', .05)):
            self.task.pressed(key, start+at)
            self.task.released(key, start+at+duration)
        self.task.stop_recording()
        order = raw.order()
        self.assertEqual([s.key for s in order.loop if s.optional], ['e'])
        self.assertEqual((raw.played, raw.problem), (5, None), raw.report)
        self.assertEqual(raw.pictures[1][1], Seen(1))
        self.assertEqual(raw.pictures[2][1], Seen(1, ultimate_dark=True))

    def test_first_clear_wheel_fills_names_and_shift_needs_a_prompt_to_be_omitted(self):
        wheel = SimpleNamespace(members=('cinderella', 'cordelia', 'cynthia-ii', 'gratia'))
        reader = SimpleNamespace(recognize_wheel=lambda *a, **k: wheel)
        self.enterContext(patch.object(module.team_wheel, '_people', lambda: reader))
        self.slot = None
        raw, _ = self.task.start_recording((), self.controller)
        self.task.run()
        self.slot = 2
        self.state.update(dodge=True)
        self.now += .4
        self.task.run()
        self.task.pressed('shift', self.now)
        self.task.released('shift', self.now+.05)
        self.state.update(dodge=False, finish=True)
        self.now += .4
        self.task.run()
        self.task.pressed('f', self.now)
        self.now += .4
        self.task.pressed('shift', self.now)
        self.task.stop_recording()
        self.assertEqual(raw.team, TEAM)
        self.assertEqual(steps(raw.order()), [('switch', 2), ('finish', 0), ('wait', .1), ('dodge', 0)])
        self.assertEqual(raw.omitted, 1)
        self.assertIn('核对没有算进去', raw.report)       # 录的时候出过提示，不能说时间完全一致

    def test_settlement_and_f10_cut_off_held_button_without_engaging(self):
        for who, stop in ((module.SELF, False), (module.PROGRAM, True)):
            with self.subTest(who):
                self.task.config[module.WHO] = who
                self.state['page'] = 'combat'
                raw = self.start()
                self.now += 3
                self.task.run()
                self.task.pressed('lmb', self.now)
                self.now += 1.25
                self.assertEqual(self.task.view().words, '录制中 · 1 秒')
                if not stop:
                    self.state['page'] = 'settlement'
                with patch.object(module, 'f10_down', lambda: stop):
                    self.task.run()
                self.assertEqual(raw.end, self.now)
                self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', 1.25)])
                self.assertFalse(self.task.enabled)
                self.assertFalse(default_lease_manager().held)
                self.assertIsNone(axis_overlay.current())
                self.task.engage.assert_not_called()
                self.task.executor.interaction.foreground_input.assert_not_called()
        self.task.executor.pause.assert_called_once()

    def test_focus_and_timeout_do_not_add_other_windows_or_eight_seconds(self):
        self.task.enable()
        raw = self.start()
        self.foreground = False
        self.task.pressed('e', self.now)
        self.task.run()
        self.assertFalse(raw.keys)
        self.foreground = True
        self.task.run()
        self.task.pressed('lmb', self.now)
        self.now += .5
        self.task.run()
        last = self.now
        self.state['page'] = 'unknown'
        self.now += self.task.lost_after+.1
        self.task.run()
        self.assertEqual(raw.end, last)
        self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', .5)])
        self.assertTrue(self.task.enabled)

    def test_outage_ends_the_recording_before_it(self):
        raw = self.start()
        self.task.pressed('lmb', self.now)
        self.now += .5
        self.task.run()
        last, self.now = self.now, self.now+.3
        with patch.object(module.reconnect, 'is_reconnecting', return_value=True):
            self.task.run()
        self.assertEqual((raw.end, self.task.recording), (last, None))
        self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', .5)])
        self.assertIn('只录到断线前', raw.summary())

    def test_preheld_key_and_release_outside_the_game(self):
        watcher = MagicMock(held={'q'})
        with patch.object(module.axis_keys, 'Watch', return_value=watcher):
            raw = self.start()
        self.task.released('q', self.now+.05)
        self.task.pressed('lmb', self.now+.1)
        self.now += .2
        self.foreground = False
        self.task.run()
        self.task.pressed('e', self.now)
        self.task.released('e', self.now+.05)
        self.task.released('lmb', self.now+.27)
        self.now += .6
        self.task.stop_recording()
        self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', .37)])
        self.assertEqual(raw.reasons, {'开始时已按住': 1, '游戏不在前台': 1})
        self.assertEqual((raw.total, raw.omitted), (3, 2))
        self.assertNotIn('e', [key for _, key, _ in raw.keys])
        watcher.stop.assert_called_once()

    def test_old_watcher_cannot_press_or_release_in_next_recording(self):
        with patch.object(module.axis_keys, 'Watch', side_effect=[MagicMock(), MagicMock()]) as watch:
            self.start()
            old_press, old_release = watch.call_args.args
            old_press('lmb', self.now)
            self.task.stop_recording()
            self.now += 1.
            raw = self.start()
            press, release = watch.call_args.args
        press('lmb', self.now)
        old_release('lmb', self.now+.05)
        old_press('e', self.now+.1)
        release('lmb', self.now+.5)
        self.task.stop_recording(self.now+.6)
        self.assertEqual(raw.keys, [(self.now, 'lmb', True), (self.now+.5, 'lmb', False)])
        self.assertEqual(steps(raw.order()), [('switch', 1), ('charge', .5)])

    def test_switch_in_a_cutscene_is_confirmed_on_return(self):
        raw = self.start()
        self.state['page'] = 'unknown'
        self.now += 1.
        self.task.run()
        self.task.pressed('3', self.now)
        self.now += 1.
        self.slot = 3
        self.state['page'] = 'combat'
        self.task.run()
        self.task.pressed('lmb', self.now)
        self.task.stop_recording(self.now+.08)
        self.assertEqual([s.kind for s in raw.order().steps if s.kind != 'wait'], ['switch', 'attack'])
        self.assertEqual(raw.total, 2)
        self.assertEqual(raw.omitted, 0)
        self.task.engage.assert_not_called()

    def test_busy_and_failure_leave_no_listener_or_lease(self):
        with default_lease_manager().acquire():
            self.assertTrue(self.task.start_recording(TEAM, self.controller)[1])
            self.assertFalse(self.task.enabled)
        self.start()
        self.task.picture = lambda: 1/0
        with self.assertRaises(ZeroDivisionError):
            self.task.run()
        self.assertFalse(default_lease_manager().held)
        self.assertIsNone(self.task._keys)

    def test_mouse_swap_and_right_button_are_limited_to_recording(self):
        from src.daily_flow import axis_keys
        import win32con
        with patch.object(axis_keys, 'threading', MagicMock()), patch.object(axis_keys, 'Watch', self.original), \
                patch.object(win32api, 'GetSystemMetrics', return_value=1), \
                patch.object(win32api, 'GetAsyncKeyState', side_effect=lambda code: 0x8000 if code == 1 else 0), \
                patch.object(win32con, 'SM_SWAPBUTTON', 23, create=True):
            self.assertEqual(axis_keys.Watch(None, None, right=True).held, {'rmb'})
            self.assertEqual(axis_keys.Watch(None, None).held, set())

    original = module.axis_keys.Watch

    def test_no_input_from_other_assists_or_in_the_waiting_room(self):
        self.task.executor.trigger_tasks.append(SimpleNamespace(enabled=True, live_assist=True))
        raw, reason = self.task.start_recording(TEAM, self.controller)
        self.assertIsNone(raw)
        self.assertIn('其他实时辅助', reason)
        self.task.executor.trigger_tasks.pop()
        self.state['page'] = 'unknown'
        raw = self.start()
        self.task.pressed('e', self.now)
        self.assertFalse(raw.keys)
        self.task.disable()
        self.assertIsNone(raw.order())
        self.assertFalse(default_lease_manager().held)


class PageTests(Setup):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(og, 'executor', self.task.executor, create=True))
        self.enterContext(patch.object(og, 'app', SimpleNamespace(start_controller=self.controller), create=True))
        self.store = axis.Store(self.enterContext(TemporaryDirectory()))
        self.store.save(axis.Axis('老轴', TEAM, loop=(axis.make('switch', 1), axis.make('attack'))))
        self.page = axis_page.build_page(self.store)
        self.page.resize(880, 1000)
        self.page.show()
        self.addCleanup(self.page.deleteLater)
        self.addCleanup(self.page.hide)

    def test_editing_the_team_keeps_huginn_for_the_overlay(self):
        self.page.people[0].setCurrentText('海基')
        self.page.set_team()
        self.assertEqual(self.page.axis.team[0], '海基')

    def test_hidden_timer_preserves_draft_and_selection_after_three_conflicts(self):
        page = self.page
        page.record_button.click()
        self.task.run()
        self.task.pressed('lmb', self.now)
        page.hide()
        self.task.stop_recording(self.now+.55)
        self.assertTrue(page.timer.isActive())
        free = self.store.free
        taken = []

        def take(name):
            found = free(name)
            if page.draft:
                taken.append(self.store.save(axis.replace(self.store.load('老轴'), name=found)))
            return found

        with patch.object(self.store, 'free', take):
            page.timer.timeout.emit()
        self.assertFalse(page.timer.isActive())
        page.show()
        self.assertEqual(len(taken), 3)
        self.assertEqual(self.store.using(), '老轴')
        self.assertIs(page.axis, page.draft)
        self.assertIsNotNone(page.raw)
        self.assertIn('没存上', page.status.text())
        for name in taken:
            self.assertEqual(self.store.load(name).steps, self.store.load('老轴').steps)
        page.retry.click()
        self.assertEqual(self.store.load(page.axis.name).loop[-1].seconds, .55)
        self.assertEqual(self.store.using(), '老轴')

    def test_two_pages_finish_with_the_same_name_before_first_publication(self):
        page = self.page
        other = axis_page.build_page(axis.Store(self.store.folder))
        self.addCleanup(other.deleteLater)
        raw = record([(0, 'lmb', .4)], [(0, Seen(1))], .5)
        second = rotation()
        first = axis.replace(raw.order(), name='同名')
        second_order = axis.replace(second.order(), name='同名')
        free = self.store.free

        def finish_other(name):
            found = free(name)
            if page.draft and '同名' not in self.store.names():
                other.result(second)
            return found

        with (patch.object(raw, 'order', return_value=first), patch.object(second, 'order', return_value=second_order),
              patch.object(self.store, 'free', finish_other)):
            page.result(raw)
        self.assertEqual(other.axis, second_order)
        self.assertEqual(self.store.load('同名'), second_order)
        self.assertEqual(self.store.load('同名 2'), axis.replace(first, name='同名 2'))
        self.assertEqual(page.whole, page.axis.name)
        self.assertEqual(self.store.using(), '老轴')

    def test_page_create_retries_a_name_taken_before_writing(self):
        free = self.store.free
        mine = self.store.load('老轴')

        def take(name):
            found = free(name)
            if found == '新轴':
                self.store.save(axis.replace(mine, name=found))
            return found

        with patch.object(self.store, 'free', take):
            self.page.create(axis.Axis('新轴'))
        self.assertEqual(self.store.load('新轴').steps, mine.steps)
        self.assertEqual(self.store.using(), '新轴 2')
        self.assertEqual(self.page.axis, axis.Axis('新轴 2'))

    def test_failed_import_does_not_select_or_announce_a_new_axis(self):
        with patch('ok.ui.qt.kit.show_toast') as toast:
            page = axis_page.build_page(self.store)
        self.addCleanup(page.deleteLater)
        clipboard = SimpleNamespace(text=lambda: '队伍: 灰姑娘\n1 技能')
        with (patch.object(QApplication, 'clipboard', return_value=clipboard),
              patch.object(axis.Store, 'use', side_effect=PermissionError)):
            page.bring_in()
        self.assertEqual(self.store.names(), ['老轴'])
        self.assertEqual(self.store.using(), '老轴')
        toast.assert_called_once()
        self.assertIn('没存上', toast.call_args.args[1])

    def test_failed_selection_does_not_remove_a_later_recording(self):
        self.store.use('老轴')
        recorded = axis.replace(rotation().order(), name='同名')
        use = axis.Store.use

        def fail(store, name):
            if name == recorded.name:
                self.store.delete(name)
                axis_local.create(self.store, recorded, select=False)
                raise PermissionError
            use(store, name)

        with patch.object(axis.Store, 'use', fail):
            self.page.create(recorded)  # 后来存的轴连内容也一样，仍要保留
        self.assertEqual(self.store.load('同名'), recorded)
        self.assertEqual(self.store.using(), '老轴')

    def test_disk_failure_keeps_draft_and_exact_choice(self):
        page = self.page
        self.store.use('老轴')
        before = {p: p.read_bytes() for p in self.store.folder.iterdir()}

        def broken(store, order):
            store._file(order.name).write_text('写了一半', 'utf-8')
            raise OSError('磁盘已满')

        def denied(store, name):
            (store.folder / store.USING).write_text('', 'utf-8')
            raise PermissionError

        for method, failure in [('save', broken), ('use', denied)]:
            raw = rotation()
            with self.subTest(method=method), patch.object(axis.Store, method, failure):
                page.result(raw)
                self.assertIs(page.axis, page.draft)
                self.assertIs(page.raw, raw)
                self.assertIn('没存上', page.status.text())
                self.assertEqual({p: p.read_bytes() for p in self.store.folder.iterdir()}, before)
                self.assertEqual(axis_local.selected(self.store), '老轴')
        page.retry.click()
        self.assertEqual(self.store.load(page.axis.name), page.axis)
        self.assertIsNone(page.draft)

    def test_unreadable_choice_leaves_recording_on_page(self):
        raw = rotation()
        with patch.object(axis_local, 'selected', side_effect=PermissionError):
            self.page.result(raw)
        self.assertIs(self.page.axis, self.page.draft)
        self.assertIs(self.page.raw, raw)
        self.assertIn('没存上', self.page.status.text())
        self.assertEqual(self.store.names(), ['老轴'])

    def test_count_and_hundredths_survive_edit_save_and_reload(self):
        page = self.page
        self.assertTrue(page.help_text.isHidden())
        page.help_button.click()
        self.assertTrue(page.help_text.isVisible())
        raw = record([(i*.267, 'lmb', .12) for i in range(4)], [(i/10, Seen(1)) for i in range(11)], 1.)
        with patch.object(module.combat, '_controller', side_effect=AssertionError('核对时不能发键')):
            page.result(raw)
        self.assertIn('按了 4 下，入轴 4 下，略过 0 下', page.record_note.text())
        self.assertIn('按键一下不差', page.record_note.text())
        page.boards['loop'].selected = 1
        page.pick('loop')
        self.assertTrue(page.taps.isVisible())
        self.assertEqual((page.taps.value(), page.seconds.value()), (4, 1.07))
        self.assertEqual(self.store.load(page.axis.name), page.axis)
        page.seconds.plus_button.click()
        self.assertEqual(page.seconds.value(), 1.12)
        page.seconds.spin_box.lineEdit().setText('1.13')
        page.seconds.spin_box.interpretText()
        page.taps.minus_button.click()
        page.reload(page.axis.name)
        self.assertEqual(page.axis.loop[1], axis.Step('attack', seconds=1.13, taps=3))
        page.boards['loop'].selected = 1
        page.pick('loop')
        page.taps.setValue(0)
        self.assertEqual(self.store.load(page.axis.name).loop[1].taps, 0)
        self.assertEqual(page.taps.spin_box.text(), '自动')
        self.assertTrue(page.counts.isVisible())
        page.counts.setValue(3)
        self.assertEqual(self.store.load(page.axis.name).loop[1].counts, 3)
        page.add(axis.make('skill'))
        self.assertTrue(page.counts.isHidden())

    def test_strip_shows_both_the_count_and_duration(self):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QImage, QPainter
        labels = []

        class Painter(QPainter):
            def drawText(self, rect, flags, text):
                labels.append(text)

        tile = QImage(100, 100, QImage.Format.Format_ARGB32)
        with Painter(tile) as painter:
            axis_overlay.paint_tile(painter, QRectF(0, 0, 100, 100), axis.Step('attack', seconds=1.05, taps=4), 1, TEAM)
        self.assertIn('4下 1.05秒', labels)

    def test_first_bad_cell_and_last_fight_report_are_visible(self):
        page = self.page
        raw = record([(0, 'lmb', .05), (.12, 'e', .08)], [(0, Seen(1, skill=True)), (.4, Seen(1))], .5)
        page.result(raw)
        self.assertIn('循环第 3 格', page.record_note.text())
        self.assertEqual(page.boards['loop'].problem, 2)
        self.assertIsNone(page.boards['opening'].problem)
        page.open('老轴')
        self.assertIsNone(page.boards['loop'].problem)
        self.task._timing = module.Timing()
        self.task._timing.late(page.axis, 1, .17, '画面晚')
        self.task.log_info = MagicMock()
        self.task._report()
        page.show_timing()
        self.assertTrue(page.timing.isVisible())
        self.assertIn('循环2 画面晚 0.17 秒', page.timing.text())
        self.task.log_info.assert_called_once_with(page.timing.text())

    def test_mark_loop_cannot_split_a_held_attack_at_a_switch(self):
        page = self.page
        page.result(record([(0, 'lmb', 1.), (.3, '2', .05), (1.2, 'lmb', .4)],
                           [(0, Seen(1)), (.4, Seen(2)), (1., Seen(2))], 1.6))
        original = page.axis
        board = page.boards['loop']
        board.selected = original.loop.index(axis.Step('switch', 2))
        page.pick('loop')
        with patch.object(axis_local, 'edit', wraps=axis_local.edit) as edit:
            page.mark.click()
            edit.assert_not_called()
        self.assertIs(page.axis, original)
        self.assertEqual(self.store.load(original.name), original)
        self.assertIn('按住普攻', page.record_note.text())
        board.selected = len(original.loop)-1
        page.pick('loop')
        page.mark.click()
        self.assertIn('已标好循环', page.record_note.text())
        self.assertNotIn('按住普攻', page.record_note.text())
        self.assertEqual(self.store.load(original.name).opening, original.loop[:-1])

    def test_stop_draft_retry_and_choose(self):
        page = self.page
        page.record_button.click()
        self.assertEqual(page.record_button.text(), '停止录制')
        self.task.run()
        self.task.pressed('lmb', self.now)
        self.now += .55
        page.record_button.click()
        self.assertEqual(len(self.store.names()), 2)        # 没有重复也直接存成一条能用的
        self.assertIn('整段当作循环', page.record_note.text())
        self.assertTrue(page.mark.isVisible())
        self.assertFalse(page.mark.isEnabled())
        page.boards['loop'].selected = 1
        page.pick('loop')
        page.mark.click()
        self.assertEqual(len(page.axis.opening), 1)
        self.assertFalse(page.mark.isVisible())
        self.assertEqual(self.store.load(page.axis.name), page.axis)
        self.assertEqual(self.store.using(), '老轴')
        page.title.setText('另起名字')
        page.rename()
        self.assertEqual(self.store.using(), '老轴')
        page.use_button.click()
        self.assertEqual(self.store.using(), '另起名字')

    def test_new_order_separate_from_current_even_when_there_is_none(self):
        page = self.page
        self.store.delete('老轴')
        page.reload()
        for n in range(2):
            page.raw = rotation()
            page.result()
            self.assertEqual(self.store.using(), '')
            self.assertEqual(len(self.store.names()), n+1)
            self.assertTrue(page.axis.name.startswith('录的 '))
            self.assertEqual(self.store.load(page.axis.name), page.axis)
        page.use_button.click()
        self.assertEqual(self.store.using(), page.axis.name)

    def test_paused_by_overlay_finishes_recording(self):
        self.page.record_button.click()
        self.task.run()
        self.task.pressed('e', self.now)
        self.task.executor.paused = True
        self.page.record_status()
        self.assertFalse(self.page.timer.isActive())
        self.assertFalse(default_lease_manager().held)
        self.assertEqual(steps(self.page.axis), [('switch', 1), ('skill', 0)])

    def test_waits_for_connection_and_does_not_restart_after_pause(self):
        executor = self.task.executor
        executor.configure_mock(paused=True, current_task=None, onetime_task_queue=[])
        executor.connected.return_value = False
        self.page.record_button.click()
        executor.start.assert_not_called()
        executor.connected.return_value = True
        executor.start.side_effect = lambda: setattr(executor, 'paused', False)
        self.page.record_status()
        executor.paused = True
        self.page.record_status()
        executor.start.assert_called_once()
        self.assertIsNone(self.task.recording)
        self.assertEqual(self.store.names(), ['老轴'])
