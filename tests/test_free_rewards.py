"""模拟中断、重开页面和继续日常。使用临时目录里的真实记录。"""
from dataclasses import replace
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_flow import free_claim
from src.daily_flow.actions import ActionGateway
from src.daily_flow.contracts import ActionPlan, ModuleStatus
from src.daily_flow.modules import estate, pc_ui
from src.daily_flow.modules.detective import DetectiveModule
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.menu_rewards import AchievementModule, ReputationModule
from src.daily_flow.modules.reward_types import ESC, MAIL, MENU, PC, UNREAD, Snapshot, Target
from src.daily_flow.modules.reward_ui import Profile
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.window_retry import INTERRUPTIONS, hard_stop
from tests import test_estate_entry as entry
from tests.test_daily_flow import FakeModule
from tests.test_daily_flow_estate import FakeDriver, FakeExecutor, load_task
from tests.test_daily_scopes import DOUBLE, GIFT, POTION
from tests.test_detective import MENU_VIEW, TRACK_READY, TRACK_DONE, TASKS_READY, TASKS_DONE, weekly_page
from tests.test_menu_rewards import FIRST, OTHER, WORLD, READY, GONE, GOT, level
from tests.test_pending_records import Fixture, Kill, coffee_record, vine_record

NOW = datetime(2026, 12, 28, 6, tzinfo=timezone.utc)
PROFILE = Profile(execution_scope=PC)
MAIL_MENU = pc_ui.page(MENU, (Target('mail_entry', (1410, 330)),))
FULL = pc_ui.page(MAIL, (Target('mail_all', (380, 980)),), ('all_ready',))
EMPTY = pc_ui.page(MAIL, payload=('all_done',))


class Pending(Fixture):
    def setUp(self):
        super().setUp()
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.uid = Mock(return_value='123456789')
        self.enterContext(patch.object(free_claim, 'uid', new=lambda frame, task: self.uid(id(frame))))
        self.time = self.enterContext(patch.object(free_claim, 'datetime', wraps=datetime))
        self.time.now.return_value = NOW
        self.enterContext(patch('src.daily_flow.journal._now', return_value=NOW.isoformat()))
        self.later = FakeModule(order=100)

    def daily(self, module, task):
        task.config = {'自动执行授权': True, module.config_key: True, self.later.config_key: True}
        return DailyOrchestrator(task, [module, self.later], ActionGateway(task, self.journal),
                                 lease_manager=self.leases, propagate_exceptions=(AssertionError, TypeError,
                                                                                AttributeError, IndexError)).run()

    def pause_once(self, task, when, kind):
        """核对途中取帧停顿一次：missing 没取到，stale 又拿到上一张。返回两个列表，跑完再看：
        停顿时已取到几张；每次核对用的两张画面各是停顿后的第几张，不是新收下的记为 None。"""
        take, verify = task.executor.next_frame, free_claim.ReviewTask.verify
        taken, broken, pairs = [], [], []

        def next_frame(time_out=None):
            if taken and not broken and when():
                broken.append(len(taken))
                return taken[-1] if kind == 'stale' else None
            taken.append(take())
            return taken[-1]

        def verified(review, reason):
            if reason and broken:
                pairs.append([next((n for n, frame in enumerate(taken[broken[0]:], 1) if frame is kept), None)
                              for kept in review.frames])
            return verify(review, reason)

        task.next_frame = task.executor.next_frame = next_frame
        self.enterContext(patch.object(free_claim.ReviewTask, 'verify', new=verified))
        return broken, pairs


class Menu(Pending):
    def setUp(self):
        super().setUp()
        self.driver = driver = FakeDriver()
        self.task, _ = load_task()
        self.task.executor = FakeExecutor(driver)
        self.task.ocr = lambda **_: []
        self.task.executor.feature_set = SimpleNamespace(check_size=lambda _: True, feature_exists=lambda _: True)
        driver.send_reward_point = self.send
        driver.send_reward_esc = lambda guard: self.send(ESC, None, guard)
        self.enterContext(patch.object(pc_ui, 'read_pc', new=lambda *_args, **_kw: self.view))

    def send(self, key, point, guard):
        guard()
        if key.endswith('_claim') or key == 'mail_all':
            self.assertTrue(self.archived())
        self.driver.sent.append(key)
        self.view = next(self.pages)

    def save(self, module, before, overlay=False, key=None):
        scope = self.journal.for_module(module.mode)
        key = key or module.review_key
        effect = module.claim_effect(before, key, self.task, scope, object())
        token = scope.begin(ActionPlan(module.mode, module.mode+'-1', before.page, key, effect, mutating=True))
        if overlay:
            scope.reserve_overlay_close(token, module.mode)
        self.assertNotIn('123456789', scope.path.read_text(encoding='utf8'))
        self.uid.reset_mock()
        return scope

    def play(self, module, *pages):
        self.pages = iter(pages)
        self.view = next(self.pages)
        return self.daily(module, self.task)

    def test_mail_crash_at_the_click_and_restart(self):
        module = MailModule(PROFILE)
        def interrupt(key, point, guard):
            if key != 'mail_all':
                return self.send(key, point, guard)
            guard()
            record = self.record('mail')
            match = module.can_review(self.journal, record)
            self.assertIsNotNone(match)
            self.assertNotIn(match['account'], self.journal.for_module('mail').pending_message())
            raise Kill()

        with patch.object(self.driver, 'send_reward_point', new=interrupt), self.assertRaises(Kill):
            self.play(module, MAIL_MENU, FULL)
        report = self.play(MailModule(PROFILE), MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
        self.assertTrue(report.rechecked)
        self.assertFalse(report.pending)
        self.assertEqual(report.verified_count, 0)
        self.assertNotIn('mail_all', self.driver.sent)

    def test_a_pause_while_checking_takes_two_new_pictures(self):
        """核对空邮箱时取帧停顿一次。拒收的旧画面和没取到的都不能拿来核对账号。"""
        for kind in ('missing', 'stale'):
            with self.subTest(kind=kind):
                self.setUp()
                module = MailModule(PROFILE)
                self.save(module, FULL)
                looked = []
                broken, pairs = self.pause_once(self.task, lambda: self.view is EMPTY and (looked.append(1) or len(looked) > 1), kind)
                report = self.play(module, MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
                self.assertTrue(broken)
                self.assertFalse(report.pending)
                self.assertTrue(self.archived())
                self.assertEqual(pairs, [[1, 2]])
                self.assertNotIn('mail_all', self.driver.sent)

    def test_unclear_new_mail_claim_waits_for_the_next_run(self):
        from src.daily_flow.report import result_rows
        module = MailModule(PROFILE)

        def send(key, point, guard):
            if key != 'mail_all':
                return self.send(key, point, guard)
            guard()
            self.driver.sent.append(key)
            self.view = WORLD

        with patch.object(self.driver, 'send_reward_point', new=send):
            report = self.play(module, MAIL_MENU, FULL)
        self.assertTrue(report.waiting_review)
        self.assertFalse(report.round_stopped)
        self.assertEqual(self.driver.sent.count('mail_all'), 1)
        self.assertEqual(self.later.calls, 1)
        self.assertFalse(self.archived())
        self.assertIn('下次运行时自动核对', result_rows(report)[1][1])
        self.assertIn('下次运行时自动核对', dict(report.to_observation().hints)['邮件'])

    def test_given(self):
        module = ReputationModule(PROFILE)
        self.save(module, level(ready=True))
        report = self.play(module, WORLD, FIRST, level(), WORLD, FIRST, level(), WORLD)
        self.assertTrue(report.rechecked)
        self.assertIn('已核对上次记录', report.summary())
        result, = self.dir.rglob('*.result.json')
        reason = json.loads(result.read_bytes())['basis']
        for part in ('同一账号', '游戏日 cn:2026-12-28', '连续两张新画面', '履迹 38 级已领取'):
            self.assertIn(part, reason)
        self.assertIn('履迹 38 级已领取', ''.join(report.notes))
        self.assertNotIn('rep_claim', self.driver.sent)
        self.assertEqual(report.verified_count, 0)
        self.assertEqual(report.overall_status, 'completed')
        self.assertNotEqual(self.uid.call_args_list[0], self.uid.call_args_list[1])

    def test_page_turn_is_not_a_reward_check(self):
        module = ReputationModule(PROFILE)
        with patch('src.daily_flow.journal._now', return_value='2020-01-01T00:00:00+08:00'):
            self.journal.for_module(module.mode).begin(
                ActionPlan(module.mode, 'reputation-1', MENU, 'rep_entry', '等待界面回执'))
        report = self.play(module, FIRST, level(), WORLD)
        self.assertFalse(report.pending)
        self.assertFalse(report.rechecked)
        self.assertIn('只是翻页', ''.join(report.notes))

    def test_unreached_level_is_not_proof(self):
        module = ReputationModule(PROFILE)
        self.save(module, level(ready=True))
        locked = replace(level(), payload=('locked', 38, 39))
        report = self.play(module, FIRST, locked, WORLD)
        self.assertTrue(report.pending)
        self.assertFalse(self.archived())
        self.assertEqual(self.driver.sent, ['rep_entry', ESC])

    def test_not_given_normal_flow_claims_once(self):
        module = ReputationModule(PROFILE)
        self.save(module, level(ready=True))
        report = self.play(module, FIRST, level(ready=True), WORLD, FIRST, level(ready=True), GOT, level(), WORLD)
        self.assertIn('仍可领取', ''.join(report.notes))
        self.assertEqual(report.verified_count, 1)
        self.assertEqual(self.driver.sent.count('rep_claim'), 1)
        self.assertFalse(self.journal.scoped_records())

    def test_check_lower_level_only(self):
        module = ReputationModule(PROFILE)
        self.save(module, level(36, True))
        # 切换时先连续看到两次原来的等级。
        delay = iter((level(lower=36), level(lower=36)))

        def read(*args, **kwargs):
            return next(delay, self.view) if self.driver.sent[-1:] == ['rep_level'] else self.view

        with patch.object(pc_ui, 'read_pc', new=read):
            report = self.play(module, FIRST, level(lower=36), level(36), WORLD, FIRST, level(), WORLD)
        self.assertIn('履迹 36 级已领取', ''.join(report.notes))
        self.assertEqual(self.driver.sent.count('rep_level'), 1)

    def test_wrong_level(self):
        module = ReputationModule(PROFILE)
        self.save(module, level(36, True))
        self.assertTrue(self.play(module, FIRST, level(), WORLD).pending)
        self.assertEqual(self.later.calls, 1)
        self.assertFalse(self.archived())

    def test_cost_records_are_never_free_even_with_a_copied_effect(self):
        module = MailModule(PROFILE)
        scope = self.save(module, FULL)
        effect = scope.pending_effect(self.record('mail'))
        for plan in (GIFT, DOUBLE, POTION, ActionPlan('gift', 'gift_give', 'gift', 'gift_submit', effect)):
            with self.subTest(action=plan.action_id):
                self.journal.for_module(plan.module_id).begin(replace(plan, expected_effect=effect))
                record = self.record(plan.module_id)
                self.assertFalse(free_claim.previous(self.journal, record))
                self.assertFalse(module.can_review(self.journal, record))
                self.assertTrue(self.journal.for_module(plan.module_id).has_pending())
                self.archive(record)
        raw = self.write('daily-pending-vine-shop.json', dict(vine_record(), expected_effect=effect))
        self.assertFalse(free_claim.previous(self.journal, self.record('vine_shop')))
        self.write('daily-pending-coffee.json', dict(coffee_record(), expected_effect=effect))
        self.assertFalse(free_claim.previous(self.journal, self.record('coffee')))
        self.play(module, MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
        self.assertEqual((self.dir / 'daily-pending-vine-shop.json').read_bytes(), raw)
        self.assertTrue(self.journal.vine_shop().has_pending())

    def test_new_in_game_record_does_not_change_the_round_locks(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)

        def during_review(_):
            self.write('daily-pending-vine-shop.json', vine_record())
            return '123456789'

        self.uid.side_effect = during_review
        report = self.play(module, MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
        self.assertTrue(report.rechecked)
        self.assertFalse(report.pending)
        self.assertTrue(self.journal.vine_shop().has_pending())

    def test_missing_account_or_state_never_opens_a_page(self):
        module = MailModule(PROFILE)
        self.uid.return_value = None
        scope = self.save(module, FULL)
        for effect in (scope.pending_effect(self.record('mail')), '等待界面回执',
                       '游戏日 cn:2026-12-28，账号 ' + 'a'*24):
            self.write(scope.path.name, dict(json.loads(scope.path.read_bytes()), expected_effect=effect))
            before = self.tree()
            report = self.play(module, MAIL_MENU)
            self.assertTrue(report.pending)
            self.assertFalse(report.waiting_review)
            self.assertFalse(self.driver.sent)
            self.assertEqual(before, self.tree())
        self.assertEqual(self.later.calls, 3)

    def test_mail_grey_with_another_record(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        self.journal.for_module('gift').begin(GIFT)
        gift = self.record('gift')
        report = self.play(module, MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
        self.assertTrue(report.pending)
        self.assertEqual(self.journal.scoped_records(), {'gift': gift})
        self.assertFalse(report.waiting_review)
        self.assertIn('按已领取处理', ''.join(report.notes))
        self.assertNotIn('mail_all', self.driver.sent)

    def test_unclear_mail_does_not_block_the_second_check(self):
        module = MailModule(PROFILE)
        self.later = ReputationModule(PROFILE)
        self.save(module, FULL)
        mail = self.record('mail')
        self.save(self.later, level(ready=True))
        report = self.play(module, MAIL_MENU, FULL, WORLD, FIRST, level(), WORLD, FIRST, level(), WORLD)
        self.assertTrue(report.pending)
        self.assertEqual(self.journal.scoped_records(), {'mail': mail})
        self.assertIn('履迹 38 级已领取', ''.join(report.notes))
        self.assertNotIn('mail_all', self.driver.sent)
        self.assertNotIn('rep_claim', self.driver.sent)

    def test_mail_may_be_new(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        report = self.play(module, MAIL_MENU, FULL, WORLD)
        self.assertTrue(report.pending)
        self.assertEqual(self.later.calls, 1)
        self.assertTrue(report.waiting_review)
        self.assertIn('下次运行时自动核对', report.to_observation().note)
        self.assertNotIn('逐笔归档', report.to_observation().note)
        self.assertFalse(self.archived())
        self.assertNotIn('mail_all', self.driver.sent)

    def test_unread_mail_goes_through_daily_home_and_keeps_the_record(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        before = self.tree()
        self.task.next_frame = lambda: self.fail('核对时直接取帧，不自动关闭弹窗')
        with patch('src.daily_flow.modules.go_home.full_page', new=lambda *_: '邮件' if self.view.page == UNREAD else None):
            report = self.play(module, MAIL_MENU, Snapshot(UNREAD, payload=('邮件',)), WORLD)
        self.assertEqual(self.driver.sent, ['mail_entry', ESC])
        self.assertTrue(report.waiting_review)
        self.assertFalse(report.round_stopped)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.later.calls, 1)

    def test_reopen_after_starting_on_mail(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        self.task.executor.method.capture_hwnd = 7
        self.task.executor.method.get_frame = self.task.executor.next_frame
        with patch('src.daily_flow.modules.go_home.full_page', new=lambda *_: '邮件' if self.view == FULL else None):
            report = self.play(module, FULL, MAIL_MENU, EMPTY, WORLD, MAIL_MENU, EMPTY, WORLD)
        self.assertEqual(self.driver.sent[:2], [ESC, 'mail_entry'])
        self.assertTrue(report.rechecked)
        self.assertNotIn('mail_all', self.driver.sent)

    def test_one_frame_of_grey_is_not_enough(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        once = iter([EMPTY])
        def read(*args, **kwargs):
            return next(once, self.view) if self.view == FULL else self.view
        with patch.object(pc_ui, 'read_pc', new=read):
            report = self.play(module, MAIL_MENU, FULL, WORLD)
        self.assertTrue(report.pending)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 1)

    def test_mail_lights_up_again_before_leaving(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        reads = iter((EMPTY, EMPTY))

        def read(*args, **kwargs):
            return next(reads, FULL) if self.view == EMPTY else self.view

        with patch.object(pc_ui, 'read_pc', new=read):
            report = self.play(module, MAIL_MENU, EMPTY, WORLD)
        self.assertTrue(report.pending)
        self.assertFalse(self.archived())
        self.assertNotIn('mail_all', self.driver.sent)

    def test_achievement_after_overlay(self):
        module = AchievementModule(PROFILE)
        self.save(module, READY, overlay=True)
        report = self.play(module, FIRST, OTHER, GONE, OTHER, FIRST, WORLD, FIRST, OTHER, GONE, WORLD)
        self.assertIn('成就总览没有待领奖励', ''.join(report.notes))
        self.assertEqual(self.driver.sent.count('menu_back'), 1)
        self.assertFalse(report.pending)
        self.assertNotIn('achievement_claim', self.driver.sent)

    def test_no_overlay_no_inference(self):
        module = AchievementModule(PROFILE)
        self.save(module, READY)
        self.assertTrue(self.play(module, FIRST).pending)
        self.assertFalse(self.driver.sent)

    def test_tasks_f10_after_click_then_reopen_from_track(self):
        module = DetectiveModule(PROFILE)

        def interrupt(key, point, guard):
            if key != 'pass_tasks_claim':
                return self.send(key, point, guard)
            guard()
            self.driver.sent.append(key)
            raise hard_stop('按下 F10，停止本次前台操作')

        with patch.object(self.driver, 'send_reward_point', new=interrupt):
            first = self.play(module, MENU_VIEW, weekly_page(11200, width=3840))
        self.assertTrue(first.pending)
        scope = self.journal.for_module('detective')
        effect = scope.pending_effect(self.record('detective'))
        self.assertIn('当日纪事', effect)
        self.assertIn('一键收取可用', effect)
        self.assertNotIn('123456789', effect)
        done = weekly_page(11500, xp=500, button=False, width=3840)
        report = self.play(DetectiveModule(PROFILE), MENU_VIEW, TRACK_DONE, done, WORLD,
                           MENU_VIEW, TASKS_DONE, TRACK_DONE, WORLD)
        self.assertIn('当日纪事已领取', ''.join(report.notes))
        self.assertEqual(self.driver.sent.count('pass_tasks_tab'), 1)
        self.assertEqual(self.driver.sent.count('pass_tasks_claim'), 1)
        self.assertFalse(report.pending)
        self.assertEqual(report.verified_count, 0)

    def test_tasks_still_ready_then_normal_claim_once(self):
        module = DetectiveModule(PROFILE)
        self.save(module, TASKS_READY, key='pass_tasks_claim')
        report = self.play(module, MENU_VIEW, TASKS_READY, WORLD,
                           MENU_VIEW, TASKS_READY, TASKS_DONE, TRACK_DONE, WORLD)
        self.assertIn('当日纪事仍可领取', ''.join(report.notes))
        self.assertFalse(report.pending)
        self.assertEqual(self.driver.sent.count('pass_tasks_claim'), 1)
        self.assertEqual(report.verified_count, 1)

    def test_tasks_unread_or_weekly_limit_is_not_a_receipt(self):
        module = DetectiveModule(PROFILE)
        self.save(module, TASKS_READY, key='pass_tasks_claim')
        before = self.tree()
        for view in (replace(TASKS_DONE, payload=('unknown', *TASKS_DONE.payload[1:6], 'unknown')),
                     weekly_page(12000), weekly_page(12000, button=False),
                     weekly_page(11000, button=False), weekly_page(11200, tip='已达本周经验上限'),
                     replace(TASKS_READY, targets=TASKS_DONE.targets),
                     replace(TASKS_DONE, targets=TASKS_READY.targets),
                     replace(TASKS_DONE, targets=TASKS_READY.targets * 2)):
            with self.subTest(state=view.payload):
                report = self.play(module, MENU_VIEW, view, WORLD)
                self.assertTrue(report.waiting_review)
                self.assertEqual(self.tree(), before)
                self.assertNotIn('pass_tasks_claim', self.driver.sent)

    def test_tasks_without_a_confirmed_tab_do_not_use_the_daily_page(self):
        module = DetectiveModule(PROFILE)
        scope = self.save(module, TASKS_READY, key='pass_tasks_claim')
        effect = scope.pending_effect(self.record('detective'))
        for text in ('等待界面回执', effect.replace('当日纪事', '本周纪事'), effect.replace('当日纪事', '本期纪事')):
            self.write(scope.path.name, dict(json.loads(scope.path.read_bytes()), expected_effect=text))
            before = self.tree()
            self.assertTrue(self.play(module, MENU_VIEW).pending)
            self.assertEqual(before, self.tree())
            self.assertFalse(self.driver.sent)

    def test_tasks_without_xp_use_the_confirmed_button(self):
        module = DetectiveModule(PROFILE)
        ready = replace(TASKS_READY, payload=('ready', None, None, None, False, False, 'active_bulk'))
        self.save(module, ready, key='pass_tasks_claim')
        done = replace(TASKS_DONE, payload=('done', None, None, None, False, False, 'inactive_bulk'))
        report = self.play(module, MENU_VIEW, done, WORLD, MENU_VIEW, done, TRACK_DONE, WORLD)
        self.assertTrue(report.rechecked)
        self.assertNotIn('pass_tasks_claim', self.driver.sent)

    def test_tasks_other_account(self):
        module = DetectiveModule(PROFILE)
        self.save(module, TASKS_READY, key='pass_tasks_claim')
        self.uid.return_value = '123456780'
        self.assertTrue(self.play(module, MENU_VIEW, TASKS_DONE, WORLD).pending)
        self.assertEqual(self.driver.sent, ['pass_entry', ESC])
        self.assertFalse(self.archived())

    def test_tasks_next_day(self):
        module = DetectiveModule(PROFILE)
        self.save(module, TASKS_READY, key='pass_tasks_claim')
        record = self.record('detective')
        self.assertTrue(module.can_review(self.journal, record))
        self.time.now.return_value = NOW + timedelta(days=1)
        self.assertTrue(self.play(module, MENU_VIEW).pending)
        self.assertFalse(self.driver.sent)
        self.assertEqual(self.record('detective'), record)

    def test_track_unchanged_xp_and_no_dot(self):
        module = DetectiveModule(PROFILE)
        self.save(module, replace(TRACK_READY, payload=(*TRACK_READY.payload[:4], True, False, 'active_bulk')))
        report = self.play(module, MENU_VIEW, TASKS_DONE, TRACK_DONE, WORLD, MENU_VIEW, TASKS_DONE, TRACK_DONE, WORLD)
        self.assertIn('行录红点已消失', ''.join(report.notes))
        self.assertFalse(report.pending)

    def test_track_changed_or_red_dot_keeps_the_record(self):
        module = DetectiveModule(PROFILE)
        self.save(module, replace(TRACK_READY, payload=(*TRACK_READY.payload[:4], True, False, 'active_bulk')))
        for index in (1, 2, 3, 4):
            payload = list(TRACK_DONE.payload)
            payload[index] = True if index == 4 else payload[index] + 1
            self.assertTrue(self.play(module, MENU_VIEW, replace(TRACK_DONE, payload=tuple(payload)), WORLD).pending)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 4)

    def test_missing_timestamp_prevents_input_and_archive(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        frame = self.task.executor.next_frame()
        self.task.executor._last_frame_time = None
        self.task.executor.next_frame = lambda: frame
        self.assertTrue(self.play(module, MAIL_MENU).pending)
        self.assertFalse(self.driver.sent)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 1)

    def test_second_frame_other_account(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        self.uid.side_effect = ['123456789', '123456780']
        self.assertTrue(self.play(module, MAIL_MENU, EMPTY, WORLD).pending)
        self.assertEqual(self.later.calls, 1)
        self.assertEqual(self.uid.call_count, 2)
        self.assertFalse(self.archived())

    def test_next_day_or_unsettled_hour(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        for hours in (24, 14):
            self.time.now.return_value = NOW + timedelta(hours=hours)
            self.assertTrue(self.play(module, MAIL_MENU).pending)
        self.assertFalse(self.driver.sent)
        self.assertEqual(self.later.calls, 2)

    def test_reset_while_checking(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        self.time.now.return_value = NOW + timedelta(days=1)
        self.time.now.side_effect = lambda *_: NOW if not self.uid.called else self.time.now.return_value
        self.assertTrue(self.play(module, MAIL_MENU, EMPTY, WORLD).pending)
        self.assertFalse(self.archived())
        self.assertEqual(self.uid.call_count, 2)

    def test_changed_while_checking(self):
        module = MailModule(PROFILE)
        scope = self.save(module, FULL)
        changed = scope.path.read_bytes() + b' '
        def swap(*_):
            scope.path.write_bytes(changed)
            return '123456789'
        self.uid.side_effect = swap
        self.assertTrue(self.play(module, MAIL_MENU, EMPTY, WORLD).pending)
        self.assertEqual(scope.path.read_bytes(), changed)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 0)

    def test_stop_reading_account(self):
        module = MailModule(PROFILE)
        self.save(module, FULL)
        def stop(*_):
            raise hard_stop('按下 F10，停止本次前台操作')
        self.uid.side_effect = stop
        self.play(module, MAIL_MENU, EMPTY, WORLD)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 0)

    def test_unrelated_target_and_damaged_record(self):
        module = MailModule(PROFILE)
        scope = self.save(module, FULL)
        scope.path.write_bytes(scope.path.read_bytes().replace(b'mail_all', b'mail_claim'))
        self.assertTrue(self.play(module, MAIL_MENU).pending)
        scope.path.write_bytes(b'{')
        self.assertTrue(self.play(module, MAIL_MENU).pending)
        self.assertEqual(self.later.calls, 1)
        self.assertFalse(self.driver.sent)


class Estate(Pending, entry.ModuleHarness):
    def play(self, *views, left_open=False):
        task, driver, _ = self.make([(v, None) for v in views])
        if left_open:
            driver.screen.view = entry.READY
            self.enterContext(patch('src.daily_flow.modules.estate_assist_ui.page', new=lambda *_: None))
        effect = estate.income_effect(task, self.journal, object(), entry.READY)
        self.journal.for_module('estate').begin(ActionPlan('estate', 'income', entry.ESTATE, entry.INCOME, effect))
        # 地产的模拟帧只有尺寸，弹窗另测。
        with patch.object(free_claim, 'dialog_buttons', new=lambda _: False):
            report = self.daily(estate.EstateModule(), task)
        self.assertEqual(self.later.calls, 1)
        return report, driver.sent

    def test_popup_over_estate_stops_before_navigation(self):
        task, driver, _ = self.make([(entry.PAID, None)])
        effect = estate.income_effect(task, self.journal, object(), entry.READY)
        self.journal.for_module('estate').begin(ActionPlan('estate', 'income', entry.ESTATE, entry.INCOME, effect))
        with patch.object(free_claim, 'dialog_buttons', new=lambda _: True):
            self.assertTrue(self.daily(estate.EstateModule(), task).pending)
        self.assertFalse(driver.sent)
        self.assertFalse(self.archived())
        self.assertEqual(self.later.calls, 0)

    def test_driver_writes_the_last_view_before_click(self):
        task, driver, _ = self.make([(entry.READY, None), (entry.READY, None),
                                     (replace(entry.READY, amount=(34, 0)), None)])
        send = driver.send
        def interrupt(action, boxes):
            if action == entry.INCOME:
                driver.journal.begin_estate(action)
                driver.pending = action
                raise RuntimeError('中断')
            send(action, boxes)
        driver.send = interrupt
        self.daily(estate.EstateModule(), task)
        record = self.record('estate')
        scope = self.journal.for_module('estate')
        self.assertIn('收益 34/0', scope.pending_effect(record))
        self.assertNotIn('123456789', scope.pending_effect(record))
        self.assertIsNone(driver.journal.describe)

    def test_paid_and_growing(self):
        report, sent = self.play(entry.PAID, replace(entry.PAID, amount=(1, 0), cooldown=298))
        self.assertFalse(report.pending)
        self.assertIn('普通收益已领取', ''.join(report.notes))
        self.assertNotIn(entry.INCOME, sent)
        self.assertEqual(report.verified_count, 0)

    def test_reopen_instead_of_using_interrupted_page(self):
        report, sent = self.play(entry.PAID, left_open=True)
        self.assertEqual(sent[:3], [entry.ESC]*3)
        self.assertNotIn(entry.INCOME, sent)
        self.assertFalse(report.pending)

    def test_still_ready(self):
        report, sent = self.play(entry.READY)
        self.assertFalse(report.pending)
        self.assertEqual(sent.count(entry.INCOME), 1)
        self.assertEqual(report.verified_count, 1)

    def test_account_missing_keeps_record(self):
        self.uid.side_effect = ['123456789', '123456789', None]
        report, sent = self.play(entry.PAID)
        self.assertTrue(report.pending)
        self.assertNotIn(entry.INCOME, sent)
        self.assertFalse(self.archived())

    def test_balance_conflict(self):
        report, sent = self.play(entry.COOL)
        self.assertTrue(report.pending)
        self.assertNotIn(entry.INCOME, sent)
        self.assertEqual(sent.count('地产'), 1)
        self.assertFalse(self.archived())

    def test_estate_balance_changes_before_leaving(self):
        report, sent = self.play(entry.PAID, entry.PAID, entry.COOL)
        self.assertTrue(report.pending)
        self.assertNotIn(entry.INCOME, sent)
        self.assertFalse(self.archived())

    def reconnect_after_first_frame(self, later):
        """第二次读地产页时断线。返回日常报告，和核对用的两张画面是断线后的第几张。"""
        from contextvars import copy_context
        from src.daily_flow import reconnect
        task, driver, _ = self.make([(entry.PAID, None)] * 2 + [(later, None)])
        effect = estate.income_effect(task, self.journal, object(), entry.READY)
        self.journal.for_module('estate').begin(ActionPlan('estate', 'income', entry.ESTATE, entry.INCOME, effect))
        taken, broken, pairs = [], [], []
        take, verify = task.executor.next_frame, free_claim.ReviewTask.verify

        def next_frame():
            taken.append(take())
            return taken[-1]

        def disconnected(frame, task):
            if driver.screen.index != 1 or broken:
                return False
            broken.append(len(taken))
            return True

        def verified(review, reason):
            if reason:
                pairs.append([n - broken[0] for n, frame in enumerate(taken, 1) if any(frame is f for f in review.frames)])
            return verify(review, reason)

        task.next_frame = task.executor.next_frame = next_frame
        with patch.object(free_claim, 'dialog_buttons', new=lambda _: False), \
                patch.object(free_claim.ReviewTask, 'verify', new=verified), \
                patch.object(reconnect, 'is_reconnecting', new=disconnected):
            report = copy_context().run(self.daily, estate.EstateModule(), task)
        self.assertTrue(broken)
        self.assertNotIn(entry.INCOME, driver.sent)
        return report, pairs

    def test_a_pause_between_estate_frames_takes_two_new_ones(self):
        for kind in ('missing', 'stale'):
            for later in (entry.PAID, entry.READY):
                with self.subTest(kind=kind, later=later):
                    self.setUp()
                    task, driver, _ = self.make([(entry.PAID, None)] * 2 + [(later, None)])
                    effect = estate.income_effect(task, self.journal, object(), entry.READY)
                    self.journal.for_module('estate').begin(
                        ActionPlan('estate', 'income', entry.ESTATE, entry.INCOME, effect))
                    broken, pairs = self.pause_once(task, lambda: driver.screen.index == 1, kind)
                    with patch.object(free_claim, 'dialog_buttons', new=lambda _: False):
                        report = self.daily(estate.EstateModule(), task)
                    self.assertTrue(broken)
                    same = later is entry.PAID
                    self.assertEqual((report.pending, bool(self.archived())), (not same, same))
                    self.assertEqual(pairs, [[1, 2]] if same else [])
                    self.assertNotIn(entry.INCOME, driver.sent)

    def test_reconnect_between_estate_frames_takes_two_new_ones(self):
        report, pairs = self.reconnect_after_first_frame(entry.PAID)
        self.assertFalse(report.pending)
        self.assertTrue(self.archived())
        self.assertEqual([(len(pair), min(pair) > 0) for pair in pairs], [(2, True)])

    def test_reconnect_then_another_view_keeps_the_record(self):
        report, pairs = self.reconnect_after_first_frame(entry.READY)
        self.assertTrue(report.pending)
        self.assertFalse(self.archived())
        self.assertEqual(pairs, [])
