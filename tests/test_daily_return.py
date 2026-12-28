"""一键日常在领取前认不出页面。只用假页面和按键。"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.actions import ActionGateway
from src.daily_flow.contracts import ActionPlan, ModuleStatus
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import HOME, MAIL, MENU, PC, Profile, Snapshot, Target
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import result_rows
from src.daily_flow.window_retry import INTERRUPTIONS, blocked, hard_stop
from tests.test_daily_flow import FakeModule
from tests.test_daily_flow_estate import FakeDriver, FakeExecutor, load_task
from tests.test_pending_records import Fixture

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, '需要图像库')
class ReturnVisionTests(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules import go_home
        self.home = go_home
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        gold = (126, 200, 240)
        self.frame[51:69, 1836:1854] = gold
        self.frame[51:56, 1760:1780] = gold
        self.frame[61:63, 1750:1790] = gold
        self.frame[71:75, 1750:1790] = gold
        self.task = SimpleNamespace(executor=SimpleNamespace(feature_set=None), ocr=lambda **_: ())

    def test_both_icons_must_be_bright(self):
        self.assertTrue(self.home.page_icons(self.frame))
        self.assertFalse(self.home.page_icons(self.frame//2))
        for x in (1770, 1845):
            frame = self.frame.copy()
            frame[:, x-30:x+30] = 0
            self.assertFalse(self.home.page_icons(frame))

    def test_shop_story_battle_and_boxes_block_return(self):
        from src.daily_flow.modules import fight_icon
        with patch.object(self.home, '_text', return_value='邮件') as title:
            with patch('src.daily_flow.ocr.read', return_value=[('请确认购买的物品', (960, 540))]):
                self.assertEqual(self.home.full_page(self.frame, self.task), '邮件')
            for text in ('获得道具', '点击空白处关闭'):
                with patch('src.daily_flow.ocr.read', return_value=[(text, (960, 540))]):
                    self.assertIsNone(self.home.full_page(self.frame, self.task))
            with patch.object(fight_icon, 'visible', return_value=True):
                self.assertIsNone(self.home.full_page(self.frame, self.task))
            with patch('src.daily_flow.mode_prompt.dialog_buttons', return_value=True):
                self.assertIsNone(self.home.full_page(self.frame, self.task))
            for page_title in ('侦探行令行录', '侦探行令纪事', '侦探行令动机预览'):
                title.return_value = page_title
                self.assertEqual(self.home.full_page(self.frame, self.task), '侦探行令')
            for page_title in ('商城', '内幕交换', '剧情', '侦探行令等级购买', ''):
                title.return_value = page_title
                self.assertIsNone(self.home.full_page(self.frame, self.task))


@unittest.skipIf(np is None, '需要图像库')
class DailyReturnTests(Fixture):
    def setUp(self):
        super().setUp()
        from src.daily_flow import page_run
        from src.daily_flow.modules import go_home, gift
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.task, _ = load_task()
        self.task.config.update({'自动执行授权': True, '每日送礼': True})
        self.native = FakeDriver()
        self.task.executor = FakeExecutor(self.native)
        self.task.ocr = lambda **_: []
        self.task.executor.feature_set = SimpleNamespace(check_size=lambda _: True, feature_exists=lambda _: True)
        self.gateway = ActionGateway(self.task, self.journal)
        self.mail = MailModule(Profile(execution_scope=PC))
        self.later = FakeModule('later', '后续项', 60)
        self.here, self.sent, self.now = '菜单', [], 0

        def sleep(seconds):
            self.now += seconds
        self.task.sleep = sleep
        for module in (page_run, gift):
            self.enterContext(patch.object(module, 'monotonic', lambda: self.now))

        self.views = {
            '声望入口': page(MENU, (Target('rep_entry', (960, 210)),), (41,)),
            '成就入口': page('menu_second', (Target('menu_back', (240, 518)), Target('achievement_entry', (1467, 453)))),
            '菜单': page(MENU, (Target('mail_entry', (1414, 326)),)),
            '世界': page(HOME),
            '履迹': Snapshot('reward_unread', payload=('履迹',)),
            '成就': Snapshot('reward_unread', payload=('成就',)),
        }

        def press(key, point, guard):
            guard()
            self.sent.append(key)
            self.here = self.leads.get((self.here, key), self.leads[key])
        self.native.click_client = self.native.send_reward_point = press
        self.native.send_reward_esc = lambda guard: press('Esc', None, guard)
        self.leads = {'mail_entry': '邮件', 'Esc': '世界'}
        self.enterContext(patch('src.daily_flow.modules.pc_ui.read_pc',
                                lambda *a, **kw: self.views.get(self.here, Snapshot())))
        self.enterContext(patch.object(go_home, 'full_page',
                                       new=lambda *_: self.here if self.here in ('邮件', '履迹', '成就', '侦探行令') else None))

    def test_page_wait_uses_the_fixture_clock_without_spinning_frames(self):
        from src.daily_flow.modules.go_home import DailyHome

        # 在进入读帧循环前就检查计时来源，避免误用真时钟时积累大批模拟画面。
        with self.leases.acquire() as lease:
            home = DailyHome(self.task, self.native, lease, self.journal, lambda: None)
            loader = home._loading()
            self.assertEqual(loader.now(), self.now)
            self.task.sleep(.25)
            self.assertEqual(loader.now(), self.now)

    def daily(self, *items):
        return DailyOrchestrator(self.task, items or [self.mail, self.later], self.gateway).run()

    def test_unread_after_turn_is_not_a_claim(self):
        from src.daily_flow.modules.menu_rewards import ReputationModule, AchievementModule
        for module, start, key, title, back in (
                (ReputationModule, '声望入口', 'rep_entry', '履迹', ['Esc']),
                (AchievementModule, '成就入口', 'achievement_entry', '成就', ['Esc', 'menu_back'])):
            with self.subTest(title=title):
                self.here, self.sent, self.later.calls = start, [], 0
                self.leads[key] = title
                if module is AchievementModule:
                    self.later.supports_menu = True
                    self.leads.update(Esc='成就入口', menu_back='菜单')
                report = self.daily(module(Profile(execution_scope=PC)), self.later)
                self.assertEqual((self.sent, self.later.calls), ([key] + back, 1))
                self.assertIn(title + '页没看清，没有领取', report.modules[0].note)
                self.assertEqual(report.modules[0].status, ModuleStatus.FAILED)
                self.assertEqual((report.pending, self.journal.scoped_records()), (False, {}))

    def start_on(self, screen):
        method = self.task.executor.method
        method.capture_hwnd, method.get_frame = 7, self.task.executor.next_frame
        self.here = screen

    def pages_after_esc(self, *sequences):
        """每次按键后逐帧换页，序列用完就停在最后一页。"""
        sequences, pages = iter(sequences), iter(())
        executor = self.task.executor
        self.esc_at = []

        def press(guard):
            nonlocal pages
            guard()
            self.sent.append('Esc')
            self.esc_at.append(executor.next_frame.call_count)
            pages = iter(next(sequences, ()))

        def capture():
            self.here = next(pages, self.here)
            return executor._frame()

        self.native.send_reward_esc = press
        executor.next_frame.side_effect = capture

    def test_late_escape_opens_menu_before_handoff(self):
        self.later.supports_menu = True
        self.pages_after_esc([], ['世界']*31 + ['菜单'])
        report = self.daily()
        self.assertEqual((self.sent, self.later.calls), (['mail_entry', 'Esc', 'Esc'], 1))
        self.assertTrue(report.modules[0].returned_menu)
        self.assertFalse(report.modules[0].returned_home)
        self.assertGreaterEqual(self.task.executor.next_frame.call_count - self.esc_at[-1], 35)

    def test_two_late_escapes_open_then_close_menu(self):
        self.pages_after_esc([], [], ['世界']*12 + ['菜单']*19 + ['世界'])
        report = self.daily()
        self.assertEqual((self.sent, self.later.calls), (['mail_entry'] + ['Esc']*3, 1))
        self.assertTrue(report.modules[0].returned_home)
        self.assertGreaterEqual(self.task.executor.next_frame.call_count - self.esc_at[-1], 35)

    def test_unsettled_return_keeps_results_and_stops_next_item(self):
        self.pages_after_esc([], ['世界']*2 + ['菜单', '世界']*60)
        report = self.daily(FakeModule(), self.mail, self.later)
        self.assertTrue(report.round_stopped)
        self.assertEqual([m.status for m in report.modules],
                         [ModuleStatus.COMPLETED, ModuleStatus.FAILED, ModuleStatus.PENDING])
        self.assertEqual((self.sent, self.later.calls), (['mail_entry', 'Esc', 'Esc'], 0))

    def test_unsettled_start_does_not_defer_to_first_item(self):
        self.start_on('履迹')
        self.pages_after_esc([], ['世界']*2 + ['菜单', '世界']*60)
        report = self.daily(self.later)
        self.assertTrue(report.round_stopped)
        self.assertEqual((self.sent, self.later.calls), (['Esc', 'Esc'], 0))
        self.assertEqual(INTERRUPTIONS.hard_stop, '补按 Esc 后页面未稳定')

    def test_retry_driver_error_does_not_start_first_item(self):
        self.start_on('履迹')

        def press(guard):
            guard()
            self.sent.append('Esc')
            if len(self.sent) == 2:
                raise OSError('松开按键失败')

        self.native.send_reward_esc = press
        self.assertTrue(self.daily(self.later).round_stopped)
        self.assertEqual((self.sent, self.later.calls), (['Esc', 'Esc'], 0))

    def test_reconnect_breaks_the_final_streak(self):
        self.pages_after_esc([], ['世界'])
        capture = self.task.executor.next_frame

        def recoveries():
            return int(len(self.esc_at) == 2 and capture.call_count - self.esc_at[1] >= 32)

        with patch('src.daily_flow.reconnect.recoveries', recoveries):
            report = self.daily()
        self.assertTrue(report.modules[0].returned_home)
        self.assertGreaterEqual(capture.call_count - self.esc_at[-1], 36)

    def test_world_only_rechecks_after_leaving_menu_on_retry(self):
        for final in ('世界', '菜单'):
            with self.subTest(final=final):
                self.here, self.sent, self.later.calls = '菜单', [], 0
                self.pages_after_esc([], ['世界']*10 + ['菜单'], ['世界']*10 + [final])
                report = self.daily()
                self.assertEqual(self.sent, ['mail_entry'] + ['Esc']*3)
                self.assertEqual(self.later.calls, int(final == '世界'))
                self.assertEqual(report.round_stopped, final == '菜单')
                self.assertGreaterEqual(self.esc_at[2] - self.esc_at[1], 32)
                self.assertGreaterEqual(self.task.executor.next_frame.call_count - self.esc_at[2], 32)

    def test_world_only_read_error_after_leaving_menu_stops(self):
        from src.daily_flow.modules.go_home import DailyHome

        def broken(*_):
            raise OSError('读取大世界失败')

        self.task.in_world = broken
        with self.leases.acquire() as lease:
            home = DailyHome(self.task, self.native, lease, self.journal, lambda: None)
            with self.assertRaisesRegex(RuntimeError, '没有退回大世界'):
                home.run(world_only=True)
        self.assertEqual(self.sent, ['Esc'])
        self.assertEqual(INTERRUPTIONS.hard_stop, '没有退回大世界')

    def test_one_escape_per_page_keeps_original_frame_count(self):
        self.start_on('履迹')
        self.leads['履迹', 'Esc'] = '邮件'
        self.daily(self.later)
        self.assertEqual((self.sent, self.later.calls), (['Esc', 'Esc'], 1))
        # 启动检查一张，每页两张确认，按键前各复读一张。
        self.assertEqual(self.task.executor.next_frame.call_count, 9)

    def test_first_item_keeps_its_own_page(self):
        for title in ('红藤', '每日送礼', '自动历练'):
            with self.subTest(title=title), patch('src.daily_flow.modules.go_home.page_icons', return_value=True), \
                    patch.object(self.task, '_return_daily') as leave:
                self.start_on(title)
                self.task.config[title] = True
                first = FakeModule(title=title)
                report = self.daily(first)
                leave.assert_not_called()
                self.assertEqual((self.sent, first.calls, report.round_stopped), ([], 1, False))

    def hotel_start(self, pages):
        import cv2
        from src.daily_flow.modules import go_home, hotel_entry, hotel_free
        self.start_on(pages[0])
        frames, executor = iter(pages), self.task.executor
        executor.next_frame.reset_mock()
        self.sent = []
        level = '辉煌岁月层级'
        registration = {hotel_free.HEADER: hotel_entry.HOTEL + level, (1430, 97, 1650, 138): level}
        lobby = {hotel_free.HEADER: hotel_entry.HOTEL, (1115, 947, 1350, 1011): level, (72, 285, 235, 356): '每周报酬'}
        kept = {**registration, (1635, 953, 1850, 1026): '续订客房', (1539, 953, 1742, 1026): '终止并结算'}
        words = {'登记': {**registration, (1539, 953, 1742, 1026): '登记入住'}, '续订': kept, '续订无箭头': kept,
                 '大厅': lobby, '每周报酬': {**lobby, (568, 311, 793, 377): '每周报酬'},
                 '未知': {hotel_free.HEADER: '其他标题'}}

        def capture():
            self.here = next(frames, self.here)
            if isinstance(self.here, Exception):
                raise self.here
            frame = executor._frame()
            gold = (130, 190, 225)
            if self.here in ('登记', '续订'):
                frame[47:56, 1832:1842] = frame[63:72, 1862:1870] = frame[76:80, 1831:1859] = gold
            elif self.here in words:
                frame[51:69, 1836:1854] = gold
                frame[50:65, 120:260] = 210
            return cv2.resize(frame, self.native.size, interpolation=cv2.INTER_NEAREST)

        def click(key, point, guard):
            guard()
            self.sent.append((self.here, key, point, executor.next_frame.call_count))

        def buttons(*_):
            return [('退出', (626, 988), None), ('重新挑战', (975, 988), None),
                    ('领取奖励', (1307, 988), None)] if self.here == '结算' else []

        executor.next_frame.side_effect = capture
        self.native.click_client = click
        first = FakeModule(title='每日送礼')
        with patch.object(hotel_entry, '_read', lambda f, t, *box: [words.get(self.here, {}).get(box, '')]), \
                patch.object(go_home, '_ocr_boxes', buttons), patch.object(go_home, 'LOADING', 1):
            self.daily(first)
        return first.calls

    def test_start_leaves_registration_or_weekly_then_lobby(self):
        self.native.size = (3840, 2160)
        for start in ('登记', '续订', '每周报酬'):
            with self.subTest(start=start):
                # 点击后原页还在两帧，不能连点。下一页仍要两帧一致，点击前再读一次。
                calls = self.hotel_start([start]*6 + ['大厅']*3 + ['世界']*2)
                self.assertEqual(self.sent, [(start, 'home_back', (1845, 61), 4), ('大厅', 'home_back', (1845, 61), 9)])
                self.assertEqual((self.here, self.task.executor.next_frame.call_count, calls), ('世界', 11, 1))

    def test_old_record_of_another_item_does_not_keep_the_hotel_page(self):
        plans = {'estate': ('income', '城市地产', '当前可领取', '核对'), 'mail': ('mail-2', MAIL, 'mail_all', '领取'),
                 'hotel': ('hotel_reward', 'result', '双倍领取', '核对精力'),
                 'hotel_perks': ('activate', '会员特权', '激活', '点亮'),
                 'training': ('training_reward', 'single', 'training_confirm', '到账')}
        for old, plan in plans.items():
            left = old in ('estate', 'mail')
            with self.subTest(old=old):
                journal = self.journal.for_module(old)
                token = journal.begin(ActionPlan(old, *plan))
                calls = self.hotel_start(['登记']*6 + ['大厅']*3 + ['世界']*2)
                self.assertEqual([page for page, *_ in self.sent], ['登记', '大厅'] if left else [])
                self.assertEqual(calls, 1)
                self.assertTrue(journal.has_pending())  # 退页不算核对，记录原样留着
                journal.confirm(token, '测试')

    def test_start_leaves_lobby_and_waits_for_change(self):
        self.assertEqual(self.hotel_start(['大厅']*4 + ['世界']*2), 1)
        self.assertEqual(self.sent, [('大厅', 'home_back', (1845, 61), 4)])
        self.assertEqual(self.hotel_start(['大厅']), 0)
        self.assertEqual(self.sent, [('大厅', 'home_back', (1845, 61), 4)])

    def test_capture_error_before_hotel_click_defers_to_first_item(self):
        self.assertEqual(self.hotel_start(['大厅']*3 + [OSError('取帧失败')]), 1)
        self.assertEqual(self.sent, [])
        self.assertIsNone(INTERRUPTIONS.hard_stop)

    def test_capture_error_after_hotel_click_stops_before_first_item(self):
        self.assertEqual(self.hotel_start(['大厅']*4 + [OSError('取帧失败')]), 0)
        self.assertEqual(self.sent, [('大厅', 'home_back', (1845, 61), 4)])
        self.assertEqual(INTERRUPTIONS.hard_stop, '没有退回大世界')
        self.assertIn('取帧失败', self.task.log_warning.call_args.args[0])

    def test_reader_error_after_escape_or_menu_arrow_stops_before_first_item(self):
        from src.daily_flow.modules import pc_ui
        read = pc_ui.read_pc

        def broken(*args, **kwargs):
            if len(self.sent) == len(keys):
                raise ValueError('识别失败')
            return read(*args, **kwargs)

        self.leads.update(Esc='履迹', menu_back='菜单')
        for screen, keys in (('履迹', ['Esc']), ('履迹', ['Esc', 'Esc']), ('成就入口', ['menu_back'])):
            with self.subTest(keys=keys), patch.object(pc_ui, 'read_pc', broken):
                self.sent, self.later.calls = [], 0
                self.start_on(screen)
                self.assertTrue(self.daily(self.later).round_stopped)
                self.assertEqual((self.sent, self.later.calls), (keys, 0))
                self.assertEqual(INTERRUPTIONS.hard_stop, '没有退回大世界')
                self.assertIn('识别失败', self.task.log_warning.call_args.args[0])

    def test_stop_after_escape_keeps_original_reason(self):
        from tests.test_daily_flow_estate import Exiting, Stopped
        executor = self.task.executor

        def capture():
            if self.sent:
                raise hard_stop(reason) if reason else error
            return executor._frame()

        executor.next_frame.side_effect = capture
        for reason, error in (('按下 F10', None), ('用户接管', None), (None, Exiting()), (None, Stopped())):
            with self.subTest(reason=reason, error=error):
                self.sent = []
                self.start_on('履迹')
                run = DailyOrchestrator(self.task, [self.later], self.gateway, propagate_exceptions=(Exiting, Stopped))
                if reason:
                    self.assertTrue(run.run().round_stopped)
                else:
                    with self.assertRaises(type(error)) as caught:
                        run.run()
                    self.assertIs(caught.exception, error)
                self.assertEqual(INTERRUPTIONS.hard_stop, reason)
                self.assertEqual((self.sent, self.later.calls), (['Esc'], 0))

    def test_start_never_clicks_settlement_unknown_or_changed_page(self):
        for screen in ('结算', '未知', '续订无箭头'):
            with self.subTest(screen=screen):
                self.hotel_start([screen])
                self.assertEqual(self.sent, [])
                self.hotel_start(['续订']*3 + [screen])
                self.assertEqual(self.sent, [])
                self.assertEqual(self.hotel_start(['大厅']*4 + [screen]), 0)
                self.assertEqual(self.sent, [('大厅', 'home_back', (1845, 61), 4)])

    def test_start_leaves_second_menu_and_defers_if_return_fails(self):
        self.start_on('成就入口')
        self.leads['menu_back'] = '菜单'
        self.daily(self.later)
        self.assertEqual((self.sent, self.later.calls), (['menu_back'], 1))
        self.here = '履迹'
        with patch.object(self.task, '_return_daily', side_effect=RuntimeError('没有退回大世界')):
            self.daily(self.later)
        self.assertEqual(self.later.calls, 2)

    def test_start_from_previous_page_and_keep_old_turn_until_checked(self):
        self.start_on('履迹')
        journal = self.journal.for_module('reputation')
        journal.begin(ActionPlan('reputation', 'reputation-2', MENU, 'rep_entry', '等待界面回执'))
        old = journal.path.read_bytes()
        self.daily(self.later)
        self.assertEqual((self.sent, self.later.calls), (['Esc'], 1))
        self.assertEqual(journal.path.read_bytes(), old)

    def test_next_item_needs_world_and_menu_escape_is_not_repeated(self):
        self.later.supports_menu = False
        self.leads['Esc'] = '菜单'
        for destination in ('世界', '菜单'):
            self.here, self.sent, self.later.calls = '菜单', [], 0
            self.leads['菜单', 'Esc'] = destination
            report = self.daily()
            self.assertEqual(self.sent, ['mail_entry', 'Esc', 'Esc'])
            self.assertEqual(self.later.calls, int(destination == '世界'))
            self.assertEqual(report.round_stopped, destination == '菜单')

    def test_box_on_second_menu_blocks_arrow(self):
        self.leads['Esc'] = '成就入口'
        with patch('src.daily_flow.modules.go_home.obstructed', return_value=True):
            report = self.daily()
        self.assertEqual(self.sent, ['mail_entry', 'Esc'])
        self.assertTrue(report.round_stopped)
        self.assertEqual(self.later.calls, 0)

    def estate_start(self, screen):
        from src.daily_flow.modules import estate, hotel_free
        from src.estate import View
        self.start_on(screen)
        self.enterContext(patch.object(hotel_free, '_text', lambda *_: self.here))
        self.enterContext(patch.object(estate, '_read_estate', lambda *_: (View(self.here), (), ())))

    def test_estate_returns_through_city_to_menu(self):
        self.estate_start('城市地产')
        self.pages_after_esc(['城中动向', '未知'] + ['城中动向']*3, ['菜单']*2)
        self.assertFalse(self.daily(self.later).round_stopped)
        self.assertEqual((self.here, self.sent, self.later.calls), ('菜单', ['Esc', 'Esc'], 1))
        self.assertEqual(self.esc_at, [4, 9])  # 过场打断连续两帧，按键前再复读一帧。

    def test_start_on_city_returns_to_menu(self):
        self.estate_start('城中动向')
        self.pages_after_esc(['菜单']*2)
        self.daily(self.later)
        self.assertEqual((self.here, self.sent, self.later.calls), ('菜单', ['Esc'], 1))

    def test_unknown_page_after_estate_stops_before_first_item(self):
        self.estate_start('城市地产')
        self.pages_after_esc(['未知'])
        with patch('src.daily_flow.modules.go_home.LOADING', 1):
            self.assertTrue(self.daily(self.later).round_stopped)
        self.assertEqual((self.sent, self.later.calls), (['Esc'], 0))

    def test_estate_title_and_page_must_agree(self):
        from src.daily_flow.modules.estate import EstateModule
        self.estate_start('城中动向详情')
        frame = self.task.executor._frame()
        reads = []

        def read(*_):
            reads.append(self.here)
            return '城市地产'

        with patch.object(EstateModule, 'pending_exit_page', read):
            self.assertIsNone(self.task.daily_start_page(frame))
            self.here = '城中动向'
            self.assertIsNone(self.task.daily_start_page(frame))
            self.assertEqual(reads, ['城中动向'])

    def test_start_leaves_pages_that_can_be_opened_again(self):
        from src.daily_flow.modules import hotel_free
        from src.daily_flow.modules.estate import EstateModule
        plans = {'estate': ('income', '城市地产', '当前可领取', '核对'),
                 'detective': ('detective-1', 'pass_tasks', 'pass_tasks_claim', '领取')}
        estate = lambda *_: self.here if self.here in ('城市地产', '城中动向') else ''
        with patch.object(EstateModule, 'pending_exit_page', estate), patch.object(hotel_free, '_text', estate):
            for old, plan in plans.items():
                journal = self.journal.for_module(old)
                token = journal.begin(ActionPlan(old, *plan))
                original = journal.path.read_bytes()
                for screen in ('城市地产', '城中动向', '侦探行令', '邮件'):  # 自己的页面也能退：退回去以后随时能再打开核对
                    with self.subTest(old=old, screen=screen):
                        self.sent, self.later.calls = [], 0
                        self.start_on(screen)
                        self.daily(self.later)
                        self.assertEqual((self.sent, self.later.calls), (['Esc'], 1))
                        self.assertEqual(journal.path.read_bytes(), original)
                self.assertTrue(journal.has_pending())
                journal.confirm(token, '测试')

    def test_start_does_not_exit_over_an_unclear_claim(self):
        self.start_on('邮件')
        self.journal.for_module('mail').begin(ActionPlan('mail', 'mail-2', MAIL, 'mail_all', '领取'))
        report = self.daily(self.mail)
        self.assertTrue(report.pending)
        self.assertFalse(self.sent)

    def test_escape_is_limited_to_four_and_rechecks_after_the_last(self):
        for exit_on_fourth in (True, False):
            with self.subTest(exit_on_fourth=exit_on_fourth):
                self.here, self.sent, self.later.calls = '菜单', [], 0
                def esc(guard):
                    guard()
                    self.sent.append('Esc')
                    if exit_on_fourth and self.sent.count('Esc') == 4:
                        self.here = '世界'
                self.native.send_reward_esc = esc
                report = self.daily()
                self.assertEqual(self.sent, ['mail_entry'] + ['Esc']*4)
                self.assertEqual(report.round_stopped, not exit_on_fourth)
                self.assertEqual(self.later.calls, int(exit_on_fourth))

    def test_unread_mail_goes_home_and_keeps_reason(self):
        report = self.daily()
        self.assertEqual(self.sent, ['mail_entry', 'Esc'])
        self.assertEqual(self.later.calls, 1)
        self.assertEqual(report.modules[0].status, ModuleStatus.FAILED)
        self.assertIn('未取得连续一致的页面证据', dict(result_rows(report))['结果 · 邮件'])
        self.assertEqual(report.overall_status, 'failed')
        self.assertFalse(report.round_stopped)
        self.assertFalse(self.journal.scoped_records())

    def test_last_unread_mail_returns_to_menu_without_opening_it_again(self):
        self.views['邮件'] = Snapshot('reward_unread', payload=('邮件',))
        self.leads['Esc'] = '菜单'
        report = self.daily(self.mail)
        self.assertEqual(self.sent, ['mail_entry', 'Esc'])
        self.assertTrue(report.returned_menu)
        self.assertIn('邮件页没看清，没有领取', report.modules[0].note)
        self.assertFalse(report.pending)

    def test_unknown_or_changed_page_cannot_be_closed(self):
        for frames in (None, ['邮件', '邮件', None]):
            self.here, self.sent = '菜单', []
            with patch('src.daily_flow.modules.go_home.full_page', return_value=None, side_effect=frames):
                self.assertTrue(self.daily().round_stopped)
            self.assertEqual((self.sent, self.later.calls), (['mail_entry'], 0))

    def test_new_record_during_start_stops_input(self):
        def changed(guard):
            self.journal.for_module('mail').begin(ActionPlan('mail', 'mail-2', MAIL, 'mail_all', '领取'))
            guard()
            self.sent.append('Esc')
        self.native.send_reward_esc = changed
        self.start_on('履迹')
        report = self.daily()
        self.assertTrue(report.pending)
        self.assertEqual((self.sent, self.later.calls), ([], 0))

    def test_unread_estate_start_and_assist_can_return_before_any_submission(self):
        from src.daily_flow.modules import estate, estate_assist
        from src.estate import UNKNOWN, View
        self.task.config[estate_assist.ENABLED] = True
        self.enterContext(patch.object(estate, '_read_estate', lambda *_: (View(UNKNOWN), (), ())))
        self.enterContext(patch.object(estate_assist, 'monotonic', lambda: self.now))
        self.enterContext(patch.object(estate_assist.EstateAssistRun, 'place', lambda *_: None))
        for module in (estate.EstateModule(), estate_assist.EstateAssistModule()):
            with self.subTest(module=module.title):
                self.here, self.sent, self.later.calls = '邮件', [], 0
                report = self.daily(module, self.later)
                self.assertEqual((self.sent, self.later.calls), (['Esc'], 1))
                self.assertEqual(report.modules[0].status, ModuleStatus.FAILED)

    def test_no_extra_return_after_claim(self):
        self.views['可领'] = page(MAIL, (Target('mail_all', (382, 982)),), ('all_ready',))
        self.views['已领'] = page(MAIL, payload=('all_done',))
        for after, sent in (('已领', ['Esc']), ('邮件', [])):
            self.here, self.sent = '菜单', []
            self.leads.update(mail_entry='可领', mail_all=after, Esc='邮件')
            report = self.daily()
            self.assertEqual(self.sent, ['mail_entry', 'mail_all'] + sent)
            self.assertEqual((self.later.calls, report.pending), (0, after == '邮件'))
            self.assertTrue(report.round_stopped)

    def test_temporary_focus_loss_allows_confirmed_recovery(self):
        def lost_focus(*_):
            raise blocked('窗口失焦')
        self.native.send_reward_point = lost_focus
        self.task.wait_window_ready = None
        with patch.object(self.task, 'recover_daily', return_value='home'):
            report = self.daily()
        self.assertFalse(report.round_stopped)
        self.assertEqual(self.later.calls, 1)

    def test_stop_while_returning_does_not_start_next_item(self):
        for reason in ('按下 F10', '用户接管', '窗口失焦'):
            with self.subTest(reason=reason):
                self.here, self.sent = '菜单', []
                def interrupt(guard):
                    (blocked if reason == '窗口失焦' else hard_stop)(reason)
                    guard()
                    self.sent.append('Esc')
                self.native.send_reward_esc = interrupt
                report = self.daily()
                self.assertEqual(INTERRUPTIONS.blocked or INTERRUPTIONS.hard_stop, reason)
                self.assertEqual((self.sent, self.later.calls), (['mail_entry'], 0))
                self.assertTrue(report.round_stopped)

    def test_f10_during_start_prevents_first_item(self):
        self.start_on('履迹')
        def interrupt(guard):
            raise hard_stop('按下 F10')
        self.native.send_reward_esc = interrupt
        self.assertTrue(self.daily(self.later).round_stopped)
        self.assertEqual(self.later.calls, 0)

    def test_gift_can_leave_previous_page_before_opening_companions(self):
        from src.daily_flow.modules import gift, gift_plan, gift_ui as ui
        self.here = '邮件'
        self.leads.update(Esc='菜单', gift_companions='同谋')
        with self.leases.acquire() as lease, \
                patch.object(ui, 'companion', lambda *_: self.here == '同谋'), \
                patch.object(ui, 'gift_page', lambda *_: None), \
                patch.object(ui, 'find', lambda *_: (500, 480)):
            run = gift.GiftRun(self.task, self.native, lease, self.gateway, gift_plan.settings({}))
            run.actions = 1
            with self.assertRaisesRegex(RuntimeError, '没有回到大世界或主菜单'):
                run.open_companions()
            run.actions = 0
            run.open_companions()
        self.assertEqual(self.sent, ['Esc', 'gift_companions'])
        self.assertEqual(self.here, '同谋')
