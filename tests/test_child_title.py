"""子会话任务开始前的标题进入。合成测试，不连接游戏。"""
from contextlib import contextmanager
import random
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import child_session_runtime as rt, child_session_transport as transport
from src import child_start, child_title, task_registry
from tests.child_title_fakes import HAS_OK, POPUPS, PROMPT, PROMPT_POINT, SCENES, TITLE, WAKE_POINT, Task, TitleCase, boxes

if HAS_OK:
    from ok.task.exceptions import FinishedException, TaskDisabledException


class EnterTests(TitleCase):
    def test_wake_then_confirm_then_two_start_pages(self):
        game = self.play('static')
        game.after = [['static', 'prompt'], ['prompt', 'black', 'loading', 'home', 'loading', 'home']]
        self.assertEqual(self.launch().runs, 1)
        self.assertEqual(game.clicks, [WAKE_POINT, PROMPT_POINT])
        self.assert_clean()

    def test_visible_prompt_is_confirmed_without_waking(self):
        self.play('prompt').after = [['menu']]
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_waking_may_enter_the_game_directly(self):
        self.play('static').after = [['loading', 'home']]
        self.launch()
        self.assertEqual(self.game.clicks, [WAKE_POINT])

    def test_other_client_sizes_click_the_scaled_point(self):
        for size, points in (((1280, 720), [(640, 440), (640, 508)]), ((2560, 1440), [(1280, 880), (1280, 1016)])):
            with self.subTest(size=size):
                self.play('static', size=size).after = [['prompt'], ['home']]
                self.launch()
                self.assertEqual(self.game.clicks, points)

    def test_slow_load_and_black_screen(self):
        self.play('prompt').after = [['black'] * 8 + ['loading'] * 8 + ['home']]
        self.launch()
        self.assertGreater(self.now, 12)
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_black_screen_first_then_title(self):
        self.play(*['black'] * 20, 'static').after = [['prompt'], ['home']]
        self.launch()
        self.assertEqual(self.game.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_one_other_picture_is_not_enough_to_start(self):
        """第一张是加载画面，下一张就是标题：按标题处理，不放行任务。"""
        self.play('loading', 'static').after = [['prompt'], ['home']]
        self.launch()
        self.assertEqual(self.game.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_task_already_in_the_game_starts_without_touching_the_agent(self):
        for scene in ('home', 'menu', 'battle'):
            with self.subTest(scene=scene):
                self.play(scene)
                before = self.now
                self.launch()
                self.assertLessEqual(len(self.game.names()), 2)
                self.assertEqual(set(self.game.names()) - {'ok_clear_stop', 'ok_probe'}, set())  # 最多一次只读核验
                self.assertLess(self.now - before, 2)

    def test_weekly_review_enters_from_the_title(self):
        module, name = task_registry.TASKS['WeeklyReviewTask'].entry
        self.play('prompt').after = [['home']]
        self.assertEqual(self.launch(type(name, (Task,), {'__module__': module})(self)).runs, 1)
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_tasks_outside_the_list_and_the_host_never_enter(self):
        class Preview(Task):
            __module__ = 'src.tasks.PreviewTask'
        self.play('prompt')
        self.launch(Preview(self))
        self.assertEqual(self.game.names(), ['ok_clear_stop'])
        with patch.object(child_title, 'ensure_title_entered') as enter:
            rt.maybe_enter_title_for_executor(SimpleNamespace(current_task=Task(self), interaction=object()), None)
        enter.assert_not_called()

    def test_blinking_prompt_is_clicked_once(self):
        """提示按不同周期闪烁、识别快慢不同，都能点到，而且只点一次提示的位置。"""
        for ocr in (.2, .6, 1.2):
            for period, visible in ((1., .5), (1.5, .6), (2., .5), (2., .7), (3., .5), (3., .7), (4., .5)):
                for phase in range(8):
                    with self.subTest(ocr=ocr, period=period, visible=visible, phase=phase):
                        self.play('static').state['point_clear'] = True
                        self.adapter._ok_title_wake_pid = self.adapter._ok_title_seen_pid = 88
                        offset, before = period * phase / 8 - self.now, self.now

                        def look(entry):
                            entry.frame_at = self.now
                            shown = (self.now + offset) % period < period * visible
                            self.now += ocr
                            if self.game.clicks:
                                return 'page', 'home'
                            return ('confirm', PROMPT_POINT) if shown else ('wake', WAKE_POINT)
                        with patch.object(child_title.TitleEntry, 'look', look):
                            self.launch()
                        self.assertEqual(self.game.clicks, [PROMPT_POINT])
                        self.assertLess(self.now - before, 35)

    def test_popup_between_blinks_starts_over(self):
        for between in ('announcement over prompt', 'server full over static', 'unreadable popup', 'black', 'loading'):
            with self.subTest(between=between):
                self.play('prompt', 'prompt', between, 'prompt', 'static')
                self.refuse('没有发送点击')
                self.assertEqual(self.game.clicks, [])

    def test_blinking_prompt_is_never_replaced_by_waking(self):
        """提示出现过一次就不再点空白处；下一个任务也一样。"""
        self.play('static', 'prompt', 'static')
        for _ in range(2):
            self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])

    def test_prompt_must_stay_in_place(self):
        moved = {'prompt left': (*TITLE, ('CLICK TO START', 700, 752, 419, 21))}
        with patch.dict('tests.child_title_fakes.SCENES', moved):
            for frames in (['prompt', 'prompt left'] * 40, ['prompt', 'prompt', 'prompt left', 'prompt left', 'black']):
                self.play(*frames)
                self.refuse('没有发送点击')
                self.assertEqual(self.game.clicks, [])


class GlobalEntryTests(TitleCase):
    path = r'D:\Games\SILVERpalaceLauncherGlobal\Silver Palace\client.exe'

    def setUp(self):
        super().setUp()
        title = (*TITLE[:5], ('Asia', 906, 874, 108, 24))
        self.start(patch.dict(SCENES, {
            'global': title, 'start': (*title, PROMPT),
            'announcement': (*title, PROMPT, *POPUPS['announcement']),
        }))

    def global_game(self, *frames):
        game = self.play(*frames)
        game.state['game_path'] = self.path
        return game

    def test_wake_confirm_and_two_pages_once_per_process(self):
        game = self.global_game('global')
        game.after = [['start'], ['home', 'loading', 'menu', 'menu']]
        self.assertEqual(self.launch().scene, 'menu')
        self.assertEqual(self.adapter._ok_title_entered_pid, 88)
        self.launch()
        self.assertEqual(game.clicks, [WAKE_POINT, PROMPT_POINT])
        self.assert_clean()

    def test_no_repeat_after_lost_confirm_or_stuck_wake(self):
        game = self.global_game('global')
        self.refuse('已唤醒')
        self.refuse('已唤醒')
        self.assertEqual(game.clicks, [WAKE_POINT])
        game.show('start')
        game.replies['click'] = 'lose'
        self.refuse('结果不明')
        game.replies.clear()
        self.refuse('已发送过')
        self.assertEqual(game.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_process_path_wins_over_saved_path_and_requires_exact_directory(self):
        self.og.device_manager = SimpleNamespace(config={'pc_full_path': self.path})
        for path in ('D:/SilverPalaceLauncherCN/client.exe', 'D:/SilverPalaceLauncherGlobal-old/client.exe'):
            with self.subTest(path=path):
                game = self.play('start')
                game.state['game_path'] = path
                self.launch()
                self.assertNotIn('move', game.names())
        self.og.device_manager.config.clear()
        self.play('start')
        self.launch()
        self.assertNotIn('move', self.game.names())

    def test_old_agent_can_use_saved_path_or_preferred_device(self):
        for dm in (SimpleNamespace(config={'pc_full_path': self.path}),
                   SimpleNamespace(get_preferred_device=lambda: 'pc', get_exe_path=lambda device: self.path)):
            self.og.device_manager = dm
            game = self.play('start')
            dm.interaction, dm.capture_method = self.adapter, self.adapter.capture
            dm._ok_switch_seq = dm._ok_switch_applied_seq = 0
            dm.child_session_config, dm._active_capture = {'enabled': True}, lambda: 'ChildSession'
            game.after = [['menu']]
            self.launch()
            self.assertEqual(game.clicks, [PROMPT_POINT])

    def test_announcement_or_blink_breaks_confirmation_including_last_read(self):
        for frames in (('start', 'start', 'global', 'start', 'home'),
                       ('start', 'start', 'start', 'global', 'home'),
                       ('start', 'start', 'start', 'announcement', 'home'),
                       ('start', 'announcement', 'announcement', 'home')):
            with self.subTest(frames=frames):
                game = self.global_game(*frames)
                self.launch()
                self.assertNotIn('move', game.names())
                self.assertEqual(game.clicks, [])

    def test_start_page_and_monthly_card_take_priority_even_before_binding(self):
        game = self.global_game('start')
        with patch.object(child_title, 'task_start_page', return_value='home'):
            self.launch()
        self.assertNotIn('move', game.names())
        self.global_game('global')
        entry = child_title.TitleEntry(self.adapter, Task(self), SimpleNamespace(pressed=False))
        target = ('领取月卡', (960, 850))
        with patch.object(entry.card, 'target', return_value=target):
            self.assertEqual(entry.look(), ('card', target))
        with patch.object(entry, 'in_battle', return_value=True):
            self.assertEqual(entry.look(), ('game', None))
        self.assertNotIn('move', self.game.names())

    def test_f10_manual_key_or_focus_loss_on_final_read_blocks_click(self):
        for change in ('f10', 'manual', 'focus'):
            with self.subTest(change=change):
                def interrupt(task):
                    if change == 'f10':
                        self.keys.tap()
                    elif change == 'manual':
                        self.game.state['down'] = [69]
                    else:
                        self.game.state['foreground'] = False
                    return task.frame('start')
                game = self.global_game('start', 'start', 'start', interrupt)
                with self.assertRaises(RuntimeError):
                    self.launch()
                self.assertNotIn('move', game.names())
                self.assertEqual(game.clicks, [])
                self.assertIsNone(self.adapter._ok_title_clicked_pid)


class FrameTests(TitleCase):
    """缺失、重复、过期和读不出的画面都打断连续判断。"""

    def broken(self):
        kept = {}

        def missing(task):
            return None

        def error(task):
            raise OSError('capture')

        def same(task):
            if 'frame' not in kept:
                kept['frame'] = task.frame('home')
            task.scene = 'home'
            return kept['frame']

        def view(task):
            return same(task)[:]

        def stale(task):
            task.executor._last_frame_time -= 1
            return task.frame('home')

        def wrong_size(task):
            return task.frame('home')[:720, :1280]
        return {'missing': missing, 'error': error, 'same': same, 'view': view, 'stale': stale,
                'wrong size': wrong_size, 'black': 'black', 'overlay': 'overlay', 'other page': 'menu'}

    def test_one_page_then_a_bad_frame_is_not_a_confirmation(self):
        for name, bad in self.broken().items():
            with self.subTest(name=name):
                game = self.play('prompt')
                if name in ('same', 'view'):
                    bad(Task(self))
                    game.after = [[bad, bad, bad, 'loading']]
                else:
                    game.after = [[*['home', bad] * 3, 'loading']]
                self.refuse('没有重复点击')
                self.assertIsNone(self.adapter._ok_title_entered_pid)

    def test_bad_frames_do_not_lead_to_a_click(self):
        for name in ('missing', 'error', 'stale', 'black'):
            for scene in ('prompt', 'static'):
                with self.subTest(name=name, scene=scene):
                    bad = self.broken()[name]
                    self.play(*[scene, bad] * 60, bad)
                    self.refuse('没有发送点击')
                    self.assertEqual(self.game.clicks, [])

    def test_ocr_error_is_not_leaving_the_title(self):
        self.play('prompt').after = [['home']]
        task = Task(self)
        read = task.ocr

        def fail(**kwargs):
            if self.game.clicks:
                raise RuntimeError('ocr')
            return read(**kwargs)
        task.ocr = fail
        self.refuse('没有重复点击', task)

    def test_frame_too_old_when_the_click_is_due(self):
        self.ocr_cost = 4
        self.play('prompt')
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])


class OnceTests(TitleCase):
    def test_unclear_click_is_still_reported_when_f10_was_pressed(self):
        game = self.play('prompt')
        game.replies, real = {'click': 'lose'}, game.call

        def call(cmd, **kwargs):
            if cmd == 'click':
                self.keys.tap()
            return real(cmd, **kwargs)
        game.call = call
        self.assertIn('提交结果不明', self.refuse('结果不明').info['结果'])

    def test_unclear_click_is_recorded_and_never_repeated(self):
        for scene, point, record in (('prompt', PROMPT_POINT, '_ok_title_clicked_pid'),
                                     ('static', WAKE_POINT, '_ok_title_wake_pid')):
            with self.subTest(scene=scene):
                game = self.play(scene)
                game.replies = {'click': 'lose'}
                task = self.refuse('结果不明')
                self.assertIn('提交结果不明', task.info['结果'])
                self.assertIn('不会再次点击', task.info['结果'])
                self.assertEqual(getattr(self.adapter, record), 88)
                game.replies = {}
                self.refuse('没有重复点击')
                self.assertEqual(game.clicks, [point])
                game.show('loading', 'home')
                self.launch()
                self.assertEqual(game.clicks, [point])

    def test_move_or_refused_click_is_not_counted(self):
        for replies in ({'move': 'lose'}, {'move': 'refuse'}, {'click': 'refuse'}):
            with self.subTest(replies=replies):
                game = self.play('prompt')
                game.replies = replies
                self.refuse('')
                self.assertEqual((game.clicks, self.adapter._ok_title_clicked_pid), ([], None))
                game.replies = {}
                game.after = [['home']]
                self.launch()
                self.assertEqual(game.clicks, [PROMPT_POINT])

    def test_record_is_written_before_the_click_is_sent(self):
        game = self.play('static')
        game.after = [['prompt'], ['home']]
        seen, real = [], game.call

        def call(cmd, **kwargs):
            if cmd == 'click':
                seen.append((self.adapter._ok_title_wake_pid, self.adapter._ok_title_clicked_pid))
            return real(cmd, **kwargs)
        game.call = call
        self.launch()
        self.assertEqual(seen, [(88, None), (88, 88)])

    def test_two_entries_on_one_adapter_share_the_reservation(self):
        """两个线程同时走到发送前：只有一个能登记并点击。"""
        game = self.play('prompt')
        entries = [child_title.TitleEntry(self.adapter, Task(self), child_start.join(None)) for _ in range(2)]
        results, barrier = [], threading.Barrier(2)
        for entry in entries:
            entry.open()

        def click(entry):
            barrier.wait(5)
            try:
                entry.driver.click_client('title_confirm', PROMPT_POINT, lambda: None,
                                          once=entry.reserve('_ok_title_clicked_pid'))
                results.append('sent')
            except rt.InputNotSent:
                results.append('refused')
        threads = [threading.Thread(target=click, args=(entry,)) for entry in entries]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((sorted(results), len(game.clicks)), (['refused', 'sent'], 1))

    def test_title_that_stays_after_the_click(self):
        self.play('prompt')
        self.refuse('进入点击已发送过一次')
        self.assertLess(self.now, 30)
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_returning_to_the_title_is_not_clicked_again(self):
        for scene in ('prompt', 'static'):
            with self.subTest(scene=scene):
                self.play('static').after = [['home', 'loading', scene]]
                self.refuse('又回到了标题画面')
                self.assertEqual(self.game.clicks, [WAKE_POINT])

    def test_two_queued_tasks(self):
        self.play('static').after = [['prompt'], ['loading', 'home']]
        self.launch()
        self.launch()
        self.assertEqual(self.game.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_second_queued_task_waits_after_a_failed_first(self):
        self.play('prompt').after = [['loading']]
        self.refuse('没有重复点击')
        self.game.show('loading', 'loading', 'home')
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_title_appearing_after_the_task_began(self):
        """认不出的画面放行了任务，随后出现标题：运行中不点击，下一次启动才处理，两次点击各一次。"""
        game = self.play('loading')
        task = self.launch()
        game.show('static')
        self.assertEqual((task.runs, game.clicks), (1, []))
        game.after = [['prompt'], ['home']]
        self.launch()
        self.launch()
        self.assertEqual(game.clicks, [WAKE_POINT, PROMPT_POINT])

    def test_title_seen_once_must_be_confirmed_even_if_nothing_was_clicked(self):
        self.play('login expired over static')
        self.refuse('没有发送点击')
        self.game.show('loading')
        self.refuse('没有发送点击')  # 加载画面不能放行任务
        self.game.show('loading', 'home')
        self.launch()
        self.assertEqual(self.game.clicks, [])


class LimitTests(TitleCase):
    """标题不再可见、识别失败和暂停时的时限与说明。"""

    def setUp(self):
        super().setUp()
        self.start(patch.object(child_title, 'LOAD_TIMEOUT', 300.))
        self.frame_cost = 1

    def seen(self, scene='login expired over static'):
        """登录弹窗挡着标题，任务停止；没有点击过。"""
        self.play(scene)
        self.refuse('处理子会话中的公告、登录或更新提示')

    @contextmanager
    def pages(self, task):
        """submenu 有 Esc 图标，battle 有限时战斗的界面。"""
        task.executor.feature_set = SimpleNamespace(check_size=lambda frame: True, feature_exists=lambda name: False)
        with patch('src.daily_flow.template_match.unique_hit',
                   lambda pixels, features, spec, *args, **kwargs:
                   (1, 1) if spec.name == 'sp_auto_hud_esc' and task.scene == 'submenu' else None), \
                patch('src.daily_flow.modules.combat.training_visible', lambda *args: task.scene == 'battle'):
            yield

    def refuse_within(self, seconds, *patterns, words='公告|登录'):
        before, task = self.now, Task(self)
        with self.pages(task):
            self.refuse(patterns[0], task)
        for pattern in patterns:
            self.assertRegex(task.info['结果'], pattern)
        self.assertNotRegex(task.info['结果'], words)
        self.assertLess(self.now - before, seconds)

    def test_player_walked_into_a_battle_or_a_game_page(self):
        for scene in ('battle', 'submenu'):
            with self.subTest(scene=scene):
                self.seen()
                self.game.show(scene)
                self.refuse_within(15, '先回到大世界或主菜单', '没有发送点击')
                self.game.show('home')
                self.launch()
        self.assertEqual(self.game.clicks, [])

    def test_popup_after_our_own_click_leaves_time_to_close_it(self):
        for scene in ('static', 'prompt'):
            with self.subTest(scene=scene):
                self.play(scene).after = [['loading', *['submenu'] * 25, 'home']]
                task = Task(self)
                with self.pages(task):
                    self.launch(task)
                self.play(scene).after = [['loading', 'submenu']]
                self.refuse_within(90, '关闭奖励或公告弹窗', '没有重复点击', words='登录')

    def test_unknown_page_when_nothing_was_clicked(self):
        self.seen()
        self.game.show('loading')
        self.refuse_within(125, '先回到大世界或主菜单')

    def test_slow_loading_is_not_cut_short(self):
        for scene in ('static', 'prompt'):
            with self.subTest(scene=scene):
                self.play(scene).after = [['loading'] * 150 + ['home']]
                before = self.now
                self.launch()
                self.assertGreater(self.now - before, 200)
        self.seen()
        self.game.show(*['loading'] * 60, 'home')  # 玩家手动进入，还在载入
        self.launch()

    def test_recognition_that_always_fails(self):
        for scene, clicks in (('static', 0), ('prompt', 1)):
            with self.subTest(clicks=clicks):
                game, task = self.play(scene), Task(self)
                read = task.ocr

                def broken(**kwargs):
                    if len(game.clicks) == clicks:
                        raise RuntimeError('ocr')
                    return read(**kwargs)
                task.ocr = broken
                before = self.now
                self.refuse('画面识别连续出错', task)
                self.assertLess(self.now - before, 30)
                self.assertNotRegex(task.info['结果'], '公告|登录')
                self.assertEqual(len(game.clicks), clicks)

    def test_a_few_recognition_errors_are_tolerated(self):
        self.play('prompt').after = [['home']]
        task = Task(self)
        read, calls = task.ocr, [0]

        def flaky(**kwargs):
            calls[0] += 1
            if calls[0] < 5:
                raise RuntimeError('ocr')
            return read(**kwargs)
        task.ocr = flaky
        self.launch(task)
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_slow_recognition_needs_several_failures(self):
        """识别很慢时，两次失败就超过了时限，仍要再看一张。"""
        self.play('home')
        self.adapter._ok_title_seen_pid = 88
        task = Task(self)
        read, calls = task.ocr, [0]

        def slow(**kwargs):
            calls[0] += 1
            if calls[0] <= 2:
                self.now += child_title.FAILED_TIMEOUT + 1
                raise RuntimeError('ocr')
            return read(**kwargs)
        task.ocr = slow
        self.launch(task)

    def test_pause_while_reading_a_frame_is_not_counted(self):
        def pause(scene):
            def read(task):
                self.now += 1000
                return scene and task.frame(scene)
            return read
        for scene in ('loading', None):
            with self.subTest(scene=scene):
                self.play('prompt').after = [['loading', pause(scene), 'loading', pause(scene), 'home']]
                self.launch()
                self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_pause_while_reading_breaks_the_streak(self):
        def paused(task):
            self.now += 1000
            return task.frame('prompt')
        for frames in (['prompt', 'prompt', paused, 'black'], ['prompt', 'prompt', 'prompt', paused, 'black']):
            self.play(*frames)
            self.refuse('没有发送点击')
            self.assertEqual(self.game.clicks, [])

    def test_one_false_page_reading_on_the_title(self):
        self.play('static', 'home', 'static')
        task = self.refuse('没有发送点击')
        self.assertNotIn('又回到', task.info['结果'])
        self.assertEqual(self.game.clicks, [])


class ColdStartTests(TitleCase):
    """进程刚启动：有画面的加载页不能放行任务。"""

    def setUp(self):
        super().setUp()
        self.start(patch.object(child_title, 'LOAD_TIMEOUT', 300.))
        self.frame_cost = 2

    def young(self, *frames, age=20):
        self.play(*frames)
        self.game.state['game_age'] = age
        return self.game

    def test_task_waits_through_a_long_loading_page(self):
        self.young(*['loading'] * 120, 'static').after = [['prompt'], ['loading', 'home']]
        self.assertEqual(self.launch().runs, 1)
        self.assertGreater(self.now, 300)
        self.assertEqual(self.game.clicks, [WAKE_POINT, PROMPT_POINT])
        self.assertEqual(self.adapter._ok_title_entered_pid, 88)

    def test_wait_is_bounded_with_advice(self):
        self.young('loading')
        self.refuse('回到大世界或主菜单')
        self.assertTrue(600 < self.now < 620)
        self.assertEqual(self.game.clicks, [])

    def test_next_task_is_not_released_by_the_loading_page(self):
        self.young('loading')
        self.on_sleep = lambda: self.now > 60 and setattr(self.f10, 'return_value', True)
        self.refuse('F10')
        self.on_sleep, self.f10.return_value = None, False
        self.game.state['game_age'] = 1000
        self.start(patch.object(child_title, 'AWAY_TIMEOUT', 30.))
        self.refuse('回到大世界或主菜单')
        self.assertTrue(600 < self.now < 620)  # 从启动算起，不是每个任务重新计时
        self.game.show('home')
        self.launch()

    def test_older_process_or_agent_without_the_time_starts_at_once(self):
        for age in (child_title.YOUNG_PROCESS, 5000, None, -50):
            with self.subTest(age=age):
                before = self.now
                self.young('loading', age=age)
                self.launch()
                self.assertLess(self.now - before, 10)

    def test_late_task_still_gets_a_minimum_wait(self):
        """快到 10 分钟时才启动的任务，也至少等 2 分钟，不会一开始就放弃。"""
        self.young('loading')
        self.on_sleep = lambda: self.now > 550 and setattr(self.f10, 'return_value', True)
        self.refuse('F10')
        self.on_sleep, self.f10.return_value = None, False
        self.game.show(*['loading'] * 30, 'home')
        self.launch()
        self.assertTrue(610 < self.now < 660)

    def test_start_long_ago_no_longer_blocks_an_unknown_page(self):
        """由本程序启动后一直没有确认进入：10 分钟后，认不出的游戏页面不再被当成加载。"""
        self.young('loading', age=200)
        record = child_start.GameStart()
        record.launched = 2, self.now
        self.start(patch('ok.og', SimpleNamespace(executor=None, device_manager=SimpleNamespace(_ok_game_start=record))))
        self.start(patch.object(rt, '_ok_active_child_adapter', return_value=True))
        self.refuse('回到大世界或主菜单')
        self.assertTrue(600 < self.now < 620)
        self.game.state['game_age'] = 3600
        before = self.now
        self.assertEqual(self.launch().runs, 1)
        self.assertLess(self.now - before, 15)

    def test_launch_belongs_to_one_process_of_that_session(self):
        """启动记录过期、来自别的子会话，或已经认领给上一个进程时，都不影响现在的游戏。"""
        record = child_start.GameStart()
        self.start(patch('ok.og', SimpleNamespace(executor=None, device_manager=SimpleNamespace(_ok_game_start=record))))
        self.start(patch.object(rt, '_ok_active_child_adapter', return_value=True))
        self.now = 1000.
        for launched in ((2, 1000. - child_title.START_TIMEOUT), (3, 1000.)):
            with self.subTest(launched=launched):
                record.launched = launched
                self.young('loading', age=1000)
                self.assertEqual(self.launch().runs, 1)
        record.launched = 2, self.now
        self.young('home', age=1000)
        self.launch()
        self.assertEqual((self.adapter._ok_title_entered_pid, record.launched), (88, None))
        self.restart(99, 'loading')
        before = self.now
        self.launch()
        self.assertLess(self.now - before, 15)

    def test_no_game_window(self):
        for known in (False, True):
            with self.subTest(known=known):
                self.play('black').state.update(exists=False, visible=False, hwnd=0, game_pid=0, match_count=0)
                if known:
                    self.adapter._ok_title_seen_pid = 88
                task = self.refuse('没有看到游戏窗口')
                self.assertIn('用顶部的「开始」启动游戏', task.info['结果'])

    def test_young_process_already_in_the_world(self):
        self.young('home')
        self.launch()
        self.assertLess(self.now, 15)
        self.assertEqual(self.game.clicks, [])


class LastLookTests(TitleCase):
    def test_popup_without_readable_text_is_not_a_blink(self):
        """弹窗盖住提示和「白银之城」，自己的字又读不出来：不能当成提示闪灭。"""
        for frames in (['prompt', 'prompt', 'prompt', 'unreadable popup'],
                       ['prompt', 'prompt', 'static', 'prompt', 'unreadable popup'],
                       ['static', 'static', 'static', 'unreadable popup'],
                       ['static', 'static', 'unreadable popup', 'static', 'unreadable popup'],
                       ['unreadable popup']):
            with self.subTest(frames=frames):
                self.play(*frames)
                self.refuse('没有发送点击')
                self.assertEqual(self.game.clicks, [])

    def test_visible_prompt_does_not_replace_the_title_text(self):
        """弹窗只盖住「白银之城」、提示仍看得见：确认点击同样不能发送，唤醒之后也一样。"""
        popup = 'unreadable popup beside prompt'
        for frames in ([popup], ['prompt', 'prompt', popup], ['prompt', 'prompt', 'prompt', popup],
                       ['prompt', 'static', 'prompt', popup]):
            with self.subTest(frames=frames):
                self.play(*frames)
                self.refuse('没有发送点击')
                self.assertEqual(self.game.clicks, [])
        self.play('static').after = [[popup]]
        self.refuse('已唤醒过一次')
        self.assertEqual(self.game.clicks, [WAKE_POINT])

    def test_start_page_in_the_last_look_is_remembered(self):
        """点击前最后一张画面已是大世界或主菜单，之后又回到标题：与平时看到时一样停止，不再点击。"""
        for page in ('home', 'menu'):
            with self.subTest(page=page):
                self.play('static').after = [['prompt', 'prompt', page, 'prompt']]
                self.refuse('又回到了标题画面')
                self.assertEqual(self.game.clicks, [WAKE_POINT])
                self.play('prompt', 'prompt', 'prompt', page, 'prompt')
                self.refuse('先后出现')
                self.assertEqual(self.game.clicks, [])
                self.play('static').after = [['prompt', 'prompt', page]]  # 留在游戏里则照常开始
                self.launch()
                self.assertEqual(self.game.clicks, [WAKE_POINT])

    def test_prompt_first_seen_in_the_last_look_forbids_waking(self):
        """准备唤醒时，点击前最后一张才出现提示，随后闪灭：不能再点空白处，提示回来后仍可确认。"""
        self.play('static', 'static', 'static', 'prompt', 'static')
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])
        self.assertEqual(self.adapter._ok_title_prompt_pid, self.game.state['game_pid'])
        self.play('static', 'static', 'static', 'prompt', 'static', 'static', 'prompt').after = [['home']]
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_prompt_seen_before_the_window_is_bound_forbids_waking(self):
        self.play('prompt', 'static')
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])

    def test_prompt_is_forgotten_after_a_changed_last_look(self):
        """点击前复核发现画面变了：之后要重新看到两次提示，再复核。"""
        self.play('prompt', 'prompt', 'prompt', 'unreadable popup', 'prompt', 'prompt', 'black')
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])

    def test_popup_or_change_just_before_the_click(self):
        for scene in ('prompt', 'static'):
            for change in ('announcement over prompt', 'login expired over static', 'black', 'loading'):
                with self.subTest(scene=scene, change=change):
                    self.play(scene, scene, scene, change)
                    self.refuse('没有发送点击')
                    self.assertEqual(self.game.clicks, [])

    def test_click_uses_a_frame_taken_right_before_it(self):
        taken, real = [], Task.frame

        def frame(task, scene):
            taken.append(self.now)
            return real(task, scene)
        game = self.play('prompt')
        game.after = [['home']]
        landed, call = [], game.call

        def timed(cmd, **kwargs):
            if cmd == 'click':
                landed.append(self.now - taken[-1])
            return call(cmd, **kwargs)
        game.call = timed
        with patch.object(Task, 'frame', frame):
            self.launch()
        self.assertLess(landed[0], self.ocr_cost + .2)
        self.assertEqual(len(taken), 6)  # 绑定前一张、连续两张、点击前一张，起始页两张


class ProcessTests(TitleCase):
    def enter(self, scenes=('prompt',), after=(['home'],)):
        self.play(*scenes).after = list(after)
        self.launch()

    def test_restarted_game_gets_its_own_clicks(self):
        self.enter(['static'], [['prompt'], ['home']])
        self.restart(99, 'static')
        self.game.after = [['prompt'], ['home']]
        self.launch()
        self.assertEqual(self.game.clicks, [WAKE_POINT, PROMPT_POINT] * 2)

    def test_restart_while_waiting_stops_without_a_click(self):
        for scene in ('prompt', 'static', 'black', 'home'):
            with self.subTest(scene=scene):
                game = self.play('prompt')

                def restarted(task):
                    self.restart(99, scene)
                    return task.frame(scene)
                game.after = [['loading', restarted]]
                self.refuse('窗口身份')
                self.assertEqual((game.clicks, self.adapter._ok_title_entered_pid), ([PROMPT_POINT], None))

    def test_replaced_agent_while_waiting(self):
        for change in ({'agent_pid': 13}, {'session': 3}):
            with self.subTest(change=change):
                game = self.play('prompt')

                def replaced(task):
                    game.state.update(change)
                    return task.frame('home')
                game.after = [['home', replaced]]
                self.refuse('agent 已')
                self.assertIsNone(self.adapter._ok_title_entered_pid)
                self.launch()  # 同一 PID：只确认，不点击
                self.assertEqual(game.clicks, [PROMPT_POINT])

    def test_same_pid_under_another_agent_is_confirmed_again_but_not_clicked(self):
        for change in ({'agent_pid': 13}, {'session': 3}):
            with self.subTest(change=change):
                self.enter()
                self.game.state.update(change)
                self.game.show('prompt')
                self.refuse('没有重复点击')
                self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_restart_with_the_same_pid_is_not_taken_as_entered(self):
        """同一个 agent 下新进程恰好用了相同的 PID：窗口句柄不同，重新确认，仍不点击。"""
        self.enter()
        self.game.state.update(hwnd=505, match_hwnds=[505])
        self.game.show('prompt')
        self.refuse('没有重复点击')
        self.game.show('home')
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_unknown_process_after_an_earlier_title(self):
        self.enter()
        for state in ({'game_pid': 0}, {'agent_pid': 0}):
            with self.subTest(state=state), patch.dict(self.game.state, state):
                self.refuse('无法确认子会话中的游戏进程')
        self.game.replies = {'ok_probe': 'lose'}
        self.refuse('无法确认子会话中的游戏进程')

    def test_frame_before_the_window_is_bound_is_not_a_target(self):
        """第一张标题画面可能属于旧窗口，绑定到的是新窗口：它的提示不算一次看到，只用来禁止点空白处唤醒。"""
        def switch(*frames):
            def old(task):
                self.restart(99, *frames)
                return task.frame('prompt')
            self.play(old).after = [['home']]
        switch('prompt', 'static')  # 新窗口只看到一次提示，不足以确认
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])
        switch('static', 'static', 'prompt')
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])
        self.assertEqual(self.adapter._ok_title_entered_pid, 99)


class CancelTests(TitleCase):
    def moments(self):
        """(说明, 首个画面, 点击后的画面)：点击前、等待提示时、载入时。"""
        return (('before', 'login expired over static', []), ('after wake', 'static', [['static']]),
                ('loading', 'prompt', [['loading']]), ('black', 'black', []))

    def cancel(self, action, expected):
        for name, scene, after in self.moments():
            with self.subTest(moment=name):
                self.play(scene).after = [list(item) for item in after]
                self.f10.return_value = False
                count = [0]

                def later():
                    count[0] += 1
                    if count[0] == 6:
                        action()
                self.on_sleep = later
                task, before = Task(self), self.now
                with self.assertRaises(expected):
                    self.launch(task)
                self.assertEqual(task.runs, 0)
                self.assertLess(self.now - before, 12)
                self.assertLessEqual(len(self.game.clicks), len(after))
                self.game.state['down'] = []
                self.assert_clean()
                yield task

    def test_f10_focus_loss_and_missing_window(self):
        for action, text in ((lambda: setattr(self.f10, 'return_value', True), 'F10'),
                             (lambda: self.game.state['down'].append(rt.F10_VK), 'F10'),
                             (lambda: self.game.state.update(foreground=False), '失焦'),
                             (lambda: self.game.state.update(exists=False), '不存在')):
            for task in self.cancel(action, RuntimeError):
                self.assertIn(text, task.info['结果'])

    def test_short_f10_while_waiting_or_reading_the_agent(self):
        """短按时按键状态读不到按下：落在等待、识别或读取 agent 期间都不能漏掉。"""
        for moment in ('sleep', 'ocr', 'probe', 'move', 'loading'):
            with self.subTest(moment=moment):
                game, count = self.play('static', 'static', 'loading' if moment == 'loading' else 'static'), [0]
                before = self.now
                game.after = [['prompt'], ['home']]
                real, waiting = game.call, SimpleNamespace(enabled=True, paused=False, disable=lambda: setattr(waiting, 'enabled', False))

                def tap(*args):
                    count[0] += 1
                    if count[0] == 2:
                        self.keys.tap()

                def call(cmd, **kwargs):
                    if cmd == {'probe': 'ok_probe', 'move': 'move'}.get(moment):
                        count[0] = 1 if moment == 'move' else count[0]
                        tap()
                    return real(cmd, **kwargs)
                self.on_sleep, self.on_ocr = tap if moment in ('sleep', 'loading') else None, tap if moment == 'ocr' else None
                game.call, task = call, Task(self)
                self.og.executor = SimpleNamespace(onetime_tasks=[waiting])
                self.refuse('F10', task)
                self.assertEqual(game.clicks, [])
                self.assertLess(self.now - before, 10)
                self.assertFalse(waiting.enabled)  # 后面排队的任务不会接着点
        self.on_sleep = self.on_ocr = self.og.executor = None

    def test_short_f10_while_waiting_for_the_connection(self):
        """登记和点击前要等其他命令结束：等待期间按下 F10，不登记也不点击。"""
        game = self.play('static')
        real, taps = transport._ready_connection, []

        def busy(client, identity, cmd):
            taps.append(cmd)
            self.keys.tap()
            return real(client, identity, cmd)
        with patch.object(transport, '_ready_connection', busy):
            self.refuse('F10')
        self.assertEqual((taps, game.clicks, self.adapter._ok_title_wake_pid), (['click'], [], None))

    def test_every_wait_overruns(self):
        """电脑太慢，每次等待都多出很多：不是暂停，仍要点击。"""
        for late in (.5, 2.):
            with self.subTest(late=late):
                game = self.play('prompt')
                game.after = [['home']]
                self.on_sleep = lambda: setattr(self, 'now', self.now + late)
                self.launch()
                self.assertEqual(game.clicks, [PROMPT_POINT])
        entry = child_title.TitleEntry(self.adapter, Task(self), child_start.join(None))
        for extra, count in ((2., 1), (2., 2), (0., 0), (2., 1)):  # 有一次正常就重新计数
            self.on_sleep = lambda: setattr(self, 'now', self.now + extra)
            entry.wait()
            self.assertEqual(entry.overruns, count)
        entry.f10.release()
        self.on_sleep = None

    def test_long_waits_beyond_the_timer_are_pauses_but_timer_error_is_not(self):
        """系统计时每次多出十几毫秒不是暂停，不能打断连续判断（Windows CI 上出现过）。"""
        for late, clicked in ((.0156, 1), (child_title.PAUSE_GAP + .1, 0)):
            with self.subTest(late=late), patch.object(child_title, 'POLL', .002):
                game = self.play('prompt')
                game.after = [['home']]
                self.on_sleep = lambda: setattr(self, 'now', self.now + late)
                count, self.frame_cost = [0], .1

                def limit():
                    count[0] += 1
                    if count[0] > child_title.MAX_PAUSES + 1:
                        raise TaskDisabledException()
                self.on_ocr = limit
                try:
                    self.launch()
                except TaskDisabledException:
                    pass
                self.assertEqual(len(game.clicks), clicked)
        self.on_sleep = self.on_ocr = None

    def test_stop_button(self):
        def stop():
            self.task.executor.stopped = True
        real = self.launch

        def launch(task):
            self.task = task
            return real(task)
        with patch.object(self, 'launch', launch):
            for task in self.cancel(stop, TaskDisabledException):
                self.assertNotIn('结果', task.info)

    def test_finished_and_disabled_propagate(self):
        for error in (FinishedException, TaskDisabledException):
            def leave(task):
                raise error()
            self.play('prompt').after = [[leave]]
            self.assertRaises(error, self.launch)
            self.assert_clean()

    def test_stop_f10_and_manual_input_just_before_the_click(self):
        """鼠标移动到位后、按下之前的变化。"""
        for name in ('stopped', 'paused', 'task paused', 'f10', 'manual', 'focus', 'covered'):
            with self.subTest(name=name):
                game, task = self.play('prompt'), Task(self)
                self.f10.return_value = False
                real = game.call

                def call(cmd, **kwargs):
                    reply = real(cmd, **kwargs)
                    if cmd == 'move':
                        if name == 'task paused':
                            task.paused = True
                        elif name in ('stopped', 'paused'):
                            setattr(task.executor, name, True)
                        elif name == 'f10':
                            self.f10.return_value = True
                        else:
                            game.state.update({'manual': {'down': [1]}, 'focus': {'foreground': False},
                                               'covered': {'point_clear': False}}[name])
                    return reply
                game.call = call
                with self.assertRaises((RuntimeError, TaskDisabledException)):
                    self.launch(task)
                self.assertEqual((game.clicks, self.adapter._ok_title_clicked_pid, task.runs), ([], None, 0))

    def test_pause_is_not_counted_and_needs_new_frames(self):
        game, task = self.play('prompt'), Task(self)
        pauses = [0]

        def paused():
            pauses[0] += 1
            if pauses[0] in (2, 8):
                self.now += 1000
        self.on_sleep = paused
        game.after = [['loading'] * 8 + ['home']]
        self.launch(task)
        self.assertEqual((game.clicks, task.runs), ([PROMPT_POINT], 1))

    def test_frames_before_and_after_a_pause_are_not_consecutive(self):
        self.play('prompt', 'prompt', 'prompt', 'prompt', 'black')
        slept = [0]

        def paused():
            slept[0] += 1
            if slept[0] == 2:
                self.now += 1000
        self.on_sleep = paused
        self.refuse('没有发送点击')
        self.assertEqual(self.game.clicks, [])

    def test_driver_is_closed_afterwards(self):
        self.play('prompt').after = [['home']]
        with patch.object(self.adapter, '_new', side_effect=self.adapter._new) as new, \
                patch.object(rt.ChildInput, 'on_destroy', autospec=True, side_effect=rt.ChildInput.on_destroy) as close:
            self.launch()
        self.assertEqual((new.call_count, close.call_count), (1, 1))

    def test_waiting_is_bounded(self):
        self.frame_cost = 5
        self.start(patch.object(child_title, 'LOAD_TIMEOUT', 300.))
        for scene, after, text in (('prompt', [['loading']], '回到大世界或主菜单'),
                                   ('static', [['loading']], '没有重复点击'), ('black', [], '黑屏')):
            with self.subTest(scene=scene):
                self.play(scene).after = list(after)
                before = self.now
                task = self.refuse(text)
                self.assertIn('等待超时', task.info['结果'])
                self.assertTrue(300 < self.now - before < 360)


class LookAlikeTests(TitleCase):
    def assert_never_clicked(self, scene):
        self.play(scene)
        self.refuse('没有发送点击')
        self.assertNotIn('move', self.game.names())
        self.assertLess(self.now, 30)

    def test_popups_over_the_title(self):
        for name in POPUPS:
            for under in ('prompt', 'static'):
                with self.subTest(name=name, under=under):
                    self.now = 0
                    self.assert_never_clicked(f'{name} over {under}')

    def test_closing_the_popup_continues(self):
        self.play(*['announcement over prompt'] * 5, 'prompt').after = [['home']]
        self.launch()
        self.assertEqual(self.game.clicks, [PROMPT_POINT])

    def test_popup_appearing_after_the_wake(self):
        self.play('static').after = [['server full over prompt']]
        self.refuse('已唤醒过一次')
        self.assertEqual(self.game.clicks, [WAKE_POINT])


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class TargetTests(unittest.TestCase):
    def target(self, *extra, base=TITLE):
        return child_title.title_target(boxes((*base, *extra)))

    def test_real_title(self):
        self.assertEqual(self.target(), ('wake', WAKE_POINT))
        self.assertEqual(self.target(PROMPT), ('confirm', PROMPT_POINT))
        self.assertEqual(self.target((' click to Start ', 760, 745, 400, 36, .99)), ('confirm', (960, 763)))
        for name in ('白钱之城', '银之城', '银城', '钱之城'):  # 日志中见过的识别误差
            self.assertEqual(self.target(base=((name, *TITLE[0][1:]), *TITLE[1:]))[0], 'wake')
        self.assertEqual(self.target(base=TITLE[:-1])[0], 'wake')
        self.assertEqual(self.target(('版本号：1.0.1.2', 1620, 1040, 220, 24), base=TITLE[:-1])[0], 'wake')
        # 日志中的装饰误识别不影响确认；唤醒点空白处，要求更严。
        noise = ('口', 1450, 544, 18, 20, .89)
        self.assertEqual((self.target(PROMPT, noise)[0], self.target(noise)[0]), ('confirm', None))

    def test_unusable_prompt_blocks_both_clicks(self):
        for prompt in (('点击开始', 760, 745, 400, 36), ('CLICK TO START NOW', 760, 745, 400, 36),
                       ('CLICK TO START', 760, 745, 400, 36, .89), ('CLICK TO START', 760, 745, 400, 36, float('nan')),
                       ('CLICK TO START', 760, 300, 400, 36), ('CLICK TO START', 1700, 745, 200, 36),
                       ('CLICK TO START', 760, 950, 400, 36), ('CLICK TO START', 10, 745, 400, 36),
                       ('CLICK TO START', 760, 745, 20, 36), ('CLICK TO START', 760, 745, 400, 8)):
            with self.subTest(prompt=prompt):
                self.assertEqual(self.target(prompt), (None, None))
        self.assertEqual(self.target(PROMPT, ('CLICK TO START', 750, 820, 419, 21)), (None, None))

    def test_other_text(self):
        for extra in (('是否退出白银之城？', 1630, 500, 260, 40), ('公告栏', 1800, 640, 90, 30),
                      ('公告', 900, 300, 60, 32), ('批准文号', 686, 940, 200, 20), ('错误', 700, 500, 60, 40),
                      ('版本号：1.0.0.36测试', 1620, 1040, 220, 24)):
            with self.subTest(extra=extra):
                self.assertEqual(self.target(extra), (None, None))
        for extra in (('系统提示', 1150, 745, 60, 36), ('公告弹窗', 800, 750, 220, 30), ('连接已断开', 700, 400, 500, 40)):
            with self.subTest(extra=extra):
                self.assertEqual(self.target(PROMPT, extra), (None, None))
        edge = 'CLICK TO START', 1420, 745, 170, 36
        self.assertEqual(self.target(edge)[0], 'confirm')
        self.assertEqual(self.target(edge, ('提示', 1500, 750, 60, 24)), (None, None))
        for missing in (('批准', '著作'), ('公告', '设置', '登出', '修复'), ('白银之城',)):
            base = [item for item in TITLE if not item[0].startswith(missing)]
            self.assertEqual(self.target(base=base), (None, None))


class InterleavingTests(TitleCase):
    """随机组合画面、点击结果、游戏重启和多次启动：每个进程每种点击最多一次。"""
    frame_cost = 1

    def test_never_a_second_click_for_one_process(self):
        scenes = ['static', 'prompt', 'static', 'prompt', 'black', 'loading', 'home', 'menu', 'overlay', 'battle',
                  'server full over prompt', 'update required over static']
        for seed in range(25):
            with self.subTest(seed=seed):
                rng = random.Random(seed)
                game = self.play('black')
                sent, pid = [], 88

                def shot():
                    scene = rng.choice(scenes)
                    return [scene] * rng.randint(1, 5)
                for _ in range(6):
                    if rng.random() < .2:
                        pid += 1
                    if rng.random() < .2:
                        game.state['agent_pid'] += 1
                    game.latched = False
                    self.restart(pid, *(scene for _ in range(8) for scene in shot()))
                    game.after = [[scene for _ in range(6) for scene in shot()] for _ in range(3)]
                    game.replies = {'click': rng.choice([None, None, 'lose'])}
                    before = len(game.clicks)
                    task = Task(self)
                    try:
                        self.launch(task)
                    except RuntimeError:
                        self.assertEqual(task.runs, 0)
                    sent += [(pid, point) for point in game.clicks[before:]]
                    self.assert_clean()
                self.assertEqual(len(sent), len(set(sent)), sent)


if __name__ == '__main__':
    unittest.main()
