"""#93：活动页入口与卡片的只读复核。仅合成时钟与合成页面序列，不含游戏画面。

每帧经真实 FrameGate.accept（新对象、捕获时间前进），输入经真实 ActionGateway 与待核验记录；
驱动遵守 NativeRewardDriver 约定（同帧唯一目标，Esc 无坐标）。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager, check_task_runtime
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal import ActionJournal
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.modules import pc_ui
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import (
    CLOSE, ESC, EVENTS, HOME, MAIL, MENU, OVERLAY, PC, SIGN, Profile, Snapshot, Target,
)
from src.daily_flow.modules.signin import DONE, READY, WAIT, SignInModule

try:
    import numpy as np
except ImportError:
    np = None

GAP = 1.0  # 与 signin.RECHECK_GAP 一致；单独写出，基线缺少该常量时测试仍能导入
CAL, SIGN_ENTRY = Target('calendar_entry', (136, 212)), Target('sign_entry', (124, 319))
READY7, TAKEN7 = (DONE, READY) + (WAIT,) * 5, (DONE, DONE) + (WAIT,) * 5

HOME_V = page(HOME)
MENU_V = page(MENU, (Target('events_entry', (449, 481)),))
MAIL_MENU = page(MENU, (Target('mail_entry', (1414, 326)),))
EV_DONE = page(EVENTS, (SIGN_ENTRY,), TAKEN7)
EV_DONE_NO_ENTRY = page(EVENTS, (), TAKEN7)
EV_READY = page(EVENTS, (SIGN_ENTRY, Target('calendar_claim', (1275, 490))), READY7)
EV_UNREAD = page(EVENTS, (SIGN_ENTRY,), ('unknown',))
EV_UNREAD_NO_ENTRY = page(EVENTS, (), ('unknown',))
SG_DONE = page(SIGN, (CAL,), TAKEN7)
SG_READY = page(SIGN, (CAL, Target('signin_claim', (818, 772))), READY7)
SG_UNREAD = page(SIGN, (CAL,), ('unknown',))   # 页头已确认，卡片未读全或冲突


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Screens:
    """每次输入后进入下一段；段内按读取顺序给出页面，末项重复。"""

    def __init__(self, clock, phases):
        self.clock, self.phases = clock, iter(phases)
        self.gate, self.executor = FrameGate(), SimpleNamespace(_last_frame_time=0)
        self.reads = 0
        self.advance()

    def advance(self):
        phase = next(self.phases, None)
        if phase is not None:
            items = list(phase)
            def repeat():
                yield from items
                while True:
                    yield items[-1]
            self.source = repeat()

    def __call__(self):
        item = next(self.source)
        self.reads += 1
        self.clock.now += .01
        self.executor._last_frame_time = self.clock.now
        self.gate.accept(np.zeros((1080, 1920, 3), dtype=np.uint8), self.executor)
        return item


class Driver:
    pending = None

    def __init__(self, screens, task):
        self.screens, self.task, self.sent = screens, task, []

    def send(self, action, boxes):
        check_task_runtime(self.task)
        matches = [t for t in boxes if isinstance(t, Target) and t.key == action]
        if len(matches) != 1:
            raise RuntimeError('目标不唯一')
        if (action == ESC) != (matches[0].point is None):
            raise RuntimeError('非法目标')
        self.sent.append(action)
        self.screens.advance()


class Harness(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root / 'action.json', root / 'estate.txt')
        self.clock = Clock()
        self.sleeps = []
        self.task = SimpleNamespace(info_set=lambda *_: None, sleep=self.sleep)
        self.gateway = ActionGateway(self.task, self.journal)
        self.gateway.clock = self.clock

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.clock.now += seconds

    def run_flow(self, *phases):
        self.screens = Screens(self.clock, phases)
        self.driver = Driver(self.screens, self.task)
        with WindowLeaseManager().acquire() as lease:
            return SignInModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)

    def rechecks(self):
        return self.sleeps.count(GAP)


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class SigninEntryRecheckTests(Harness):
    # 入口第 3 次复核才出现：只重读，出现后按已确认入口导航一次。
    def test_entry_appears_on_third_recheck(self):
        result = self.run_flow([MENU_V], [EV_DONE_NO_ENTRY] * 6 + [EV_DONE], [SG_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'sign_entry', ESC])
        self.assertEqual(self.rechecks(), 3)
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertTrue(result.returned_home)
        self.assertIn('活动页已打开', result.note)
        self.assertIn('开幕签到入口复核3次后出现', result.note)
        self.assertIn('十四日推演当前页无待领', result.note)
        self.assertNotIn('未点击', result.note)

    # 入口一直缺失：最多 3 次，不点击，不把缺失当作活动结束，安全回到主界面。
    def test_entry_always_missing_is_not_treated_as_ended(self):
        result = self.run_flow([MENU_V], [EV_DONE_NO_ENTRY], [MENU_V], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', ESC, ESC])
        self.assertEqual(self.rechecks(), 3)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertTrue(result.returned_home)
        self.assertIn('开幕签到入口未匹配，未点击（入口复核3次；入口缺失不能证明活动已结束）', result.note)
        self.assertFalse(self.journal.has_pending())

    # 日历一直未读全且入口缺失：两处在总览分别说明，复核仍只 3 次。
    def test_both_unconfirmed_reported_separately(self):
        result = self.run_flow([MENU_V], [EV_UNREAD_NO_ENTRY], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', ESC])
        self.assertEqual(self.rechecks(), 3)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertIn('十四日推演卡片3次复核仍未读全或状态冲突，未领取', result.note)
        self.assertIn('开幕签到入口未匹配，未点击（入口复核3次', result.note)

    # 两个活动页都打开了但卡片都未读全或冲突：各页各自最多 3 次，不领取，仍按入口切页一次。
    def test_both_pages_open_but_cards_conflict(self):
        result = self.run_flow([MENU_V], [EV_UNREAD], [SG_UNREAD], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'sign_entry', ESC])
        self.assertEqual(self.rechecks(), 6)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertIn('十四日推演卡片3次复核仍未读全或状态冲突，未领取', result.note)
        self.assertIn('开幕签到卡片3次复核仍未读全或状态冲突，未领取', result.note)
        self.assertTrue(result.returned_home)

    # 日历迟到：读全后照常判断，不再多等。
    def test_calendar_read_late_then_no_work(self):
        result = self.run_flow([MENU_V], [EV_UNREAD] * 22 + [EV_DONE], [SG_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'sign_entry', ESC])
        self.assertEqual(self.rechecks(), 1)  # 首次复核耐心等到卡片读全
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertNotIn('未确认', result.note)

    # 开幕签到卡片迟到后可领：读全后只领一次并核验。
    def test_sign_cards_late_then_single_claim(self):
        result = self.run_flow([MENU_V], [SG_UNREAD] * 2 + [SG_READY], [SG_DONE], [EV_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'signin_claim', 'calendar_entry', ESC])
        self.assertEqual(self.rechecks(), 1)
        self.assertEqual(result.verified_actions, 1)
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertFalse(self.journal.has_pending())

    # 领取已发出并核验后入口才出现：剩余次数内只重读，不补发领取。
    def test_entry_late_after_claim_never_resends_claim(self):
        result = self.run_flow([MENU_V], [EV_READY], [EV_DONE_NO_ENTRY] * 4 + [EV_DONE], [SG_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'calendar_claim', 'sign_entry', ESC])
        self.assertEqual(self.driver.sent.count('calendar_claim'), 1)
        self.assertEqual(self.rechecks(), 2)
        self.assertIn('开幕签到入口复核2次后出现', result.note)
        self.assertEqual(result.verified_actions, 1)
        self.assertFalse(self.journal.has_pending())

    # 领取已发出但入口一直缺失：只读 3 次后停在本页返回，不再领取。
    def test_claim_sent_then_entry_missing_no_resend(self):
        result = self.run_flow([MENU_V], [EV_READY], [EV_DONE_NO_ENTRY], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'calendar_claim', ESC])
        self.assertEqual(self.rechecks(), 3)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertEqual(result.verified_actions, 1)

    # 每页合计最多 3 次：领取前已用完时，领取后不再另起 3 次复核。
    def test_recheck_budget_is_shared_per_page(self):
        ready_no_entry = page(EVENTS, (Target('calendar_claim', (1275, 490)),), READY7)
        result = self.run_flow([MENU_V], [ready_no_entry], [EV_DONE_NO_ENTRY], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'calendar_claim', ESC])
        self.assertEqual(self.rechecks(), 3)
        self.assertEqual(result.verified_actions, 1)
        self.assertIn('开幕签到入口未匹配，未点击（入口复核3次', result.note)

    # 复核中页面换成另一页：不沿用新页的目标，停止并只走已知退出路线。
    def test_page_change_during_recheck_stops_without_click(self):
        result = self.run_flow([MENU_V], [EV_DONE_NO_ENTRY] * 2 + [SG_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', ESC])
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertTrue(result.returned_home)
        self.assertIn('已回主界面', result.note)

    # 领取已发出、回执不明：保留记录，不复核、不重试、不返回。
    def test_claim_without_receipt_keeps_pending(self):
        result = self.run_flow([MENU_V], [EV_READY], [EV_READY])
        self.assertEqual(self.driver.sent, ['events_entry', 'calendar_claim'])
        self.assertEqual(self.rechecks(), 0)
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())

    # 复核中总超时：停止，不点击。
    def test_deadline_during_recheck_stops(self):
        self.gateway.deadline = self.clock() + 2.5
        result = self.run_flow([MENU_V], [EV_DONE_NO_ENTRY], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry'])
        self.assertIn('总超时', result.note)
        self.assertLessEqual(self.rechecks(), 3)

    # 签到部分完成后回主界面，本轮邮件照常从主界面接手。
    def test_partial_signin_hands_over_to_mail(self):
        def simulate(module, task, lease, gateway, **options):
            return module.execute(task, lease, gateway, self.driver, self.screens, **options)
        self.screens = Screens(self.clock, [[MENU_V], [EV_UNREAD_NO_ENTRY], [HOME_V], [MAIL_MENU],
                                            [page(MAIL, payload=('all_done',))], [MAIL_MENU], [HOME_V]])
        self.driver = Driver(self.screens, self.task)
        profile = Profile(execution_scope=PC)
        modules = [SignInModule(profile), MailModule(profile)]
        config = {'自动执行授权': True}
        with patch('src.daily_flow.modules.reward_cycle.RewardModule.run', simulate):
            report = DailyOrchestrator(self.task, modules, self.gateway, config=config).run()
        # 签到虽只部分完成，但已确认停在主菜单；邮件支持菜单入口，
        # 因此直接在菜单进入邮件，邮件结束后也可停在菜单，无需再回大世界。
        self.assertEqual(self.driver.sent, ['events_entry', ESC, ESC, 'mail_entry', ESC])
        signin, mail = report.modules
        self.assertEqual(signin.status, ModuleStatus.PARTIAL)
        self.assertIn('十四日推演卡片3次复核仍未读全', signin.note)
        self.assertIn('开幕签到入口未匹配', signin.note)
        self.assertEqual(mail.status, ModuleStatus.SKIPPED_NO_WORK)
        # 签到仍在旧的 partial 路径回大世界；邮件支持从主菜单入口进入，
        # 且作为最后一项可以直接停在已确认的主菜单。
        self.assertTrue(signin.returned_home)
        self.assertFalse(signin.returned_menu)
        self.assertTrue(mail.returned_menu)
        self.assertFalse(mail.returned_home)
        self.assertFalse(report.returned_home)
        self.assertTrue(report.returned_menu)
        self.assertIn('返回主界面 否（停在主菜单）', report.summary())
        self.assertFalse(report.pending)

    # 旧路径回归：后续模块不接受主菜单入口时，部分完成的签到仍先回大世界。
    def test_partial_signin_still_returns_home_for_non_menu_followup(self):
        def simulate(module, task, lease, gateway, **options):
            return module.execute(task, lease, gateway, self.driver, self.screens, **options)
        self.screens = Screens(self.clock, [[MENU_V], [EV_UNREAD_NO_ENTRY], [HOME_V], [MAIL_MENU],
                                            [page(MAIL, payload=('all_done',))], [MAIL_MENU], [HOME_V]])
        self.driver = Driver(self.screens, self.task)
        profile = Profile(execution_scope=PC)
        signin, mail = SignInModule(profile), MailModule(profile)
        mail.supports_menu = False  # 模拟尚未适配主菜单入口的后续模块。
        config = {'自动执行授权': True}
        with patch('src.daily_flow.modules.reward_cycle.RewardModule.run', simulate):
            report = DailyOrchestrator(self.task, [signin, mail], self.gateway, config=config).run()
        self.assertEqual(self.driver.sent, ['events_entry', ESC, ESC, 'mail_entry', ESC, ESC])
        signin_result, mail_result = report.modules
        self.assertTrue(signin_result.returned_home)
        self.assertFalse(signin_result.returned_menu)
        self.assertTrue(mail_result.returned_home)
        self.assertFalse(mail_result.returned_menu)
        self.assertTrue(report.returned_home)
        self.assertFalse(report.returned_menu)
        self.assertFalse(report.pending)


# 本页三次复核都花在卡片上、第三次才读全所需的未读全帧数（新设计：首次复核耐心等待）。
UNREAD_READS = 11 + 63 + 11 + 9


class TimedScreens:
    """按合成时钟给出画面：点进开幕签到后页头立即出现，卡片在 load 秒后才读全。
    每次读取耗时 READ 秒（假设值），每帧经真实 FrameGate。"""
    READ = .30

    def __init__(self, clock, load, ready=True, never=False, entry=True, read=None):
        self.clock, self.load, self.ready, self.never = clock, load, ready, never
        self.entry, self.read = entry, self.READ if read is None else read
        self.gate, self.executor = FrameGate(), SimpleNamespace(_last_frame_time=0)
        self.screen, self.t0, self.claimed, self.claimed_at = 'menu', None, False, None

    def view(self):
        if self.screen == 'menu':
            return MENU_V
        if self.screen == 'home':
            return HOME_V
        if self.screen == 'events':
            return EV_DONE
        if self.never or self.clock() - self.t0 < self.load:
            view = SG_UNREAD
        else:
            view = SG_READY if self.ready and not self.claimed else SG_DONE
        if self.entry:
            return view
        return Snapshot(view.page, tuple(t for t in view.targets if t.key != 'calendar_entry'), view.payload)

    def __call__(self):
        self.clock.now += self.read
        self.executor._last_frame_time = self.clock.now
        self.gate.accept(np.zeros((1080, 1920, 3), dtype=np.uint8), self.executor)
        return self.view()

    def advance(self, action):
        if action == 'events_entry':
            self.screen, self.t0 = 'sign', self.clock()
        elif action == 'signin_claim':
            self.claimed, self.claimed_at = True, self.clock() - self.t0
        elif action == 'calendar_entry':
            self.screen = 'events'
        elif action == ESC:
            self.screen = 'home'


class TimedDriver(Driver):
    def send(self, action, boxes):
        check_task_runtime(self.task)
        matches = [t for t in boxes if isinstance(t, Target) and t.key == action]
        if len(matches) != 1 or (action == ESC) != (matches[0].point is None):
            raise RuntimeError('目标不唯一或非法')
        self.sent.append(action)
        self.screens.advance(action)


class Features:
    def __init__(self, missing=()):
        self.missing = set(missing)

    def feature_exists(self, name):
        return name not in self.missing


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class SigninReviewRegressionTests(Harness):
    """独立审查 6cc9960 后的回归：卡片慢加载、入口复核计数、可选入口模板未加载。"""

    def run_timed(self, load, **options):
        self.screens = TimedScreens(self.clock, load, **options)
        self.driver = TimedDriver(self.screens, self.task)
        start = self.clock()
        with WindowLeaseManager().acquire() as lease:
            result = SignInModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)
        return result, self.clock() - start

    # F1：卡片在点击后 L 秒才读全，耐心至少与主线一致（主线约 52 帧），领取不丢失。
    def test_slow_sign_cards_still_claim_once(self):
        for load in (0.5, 5, 6, 7, 10, 20):
            with self.subTest(load=load):
                result, _ = self.run_timed(load)
                self.assertEqual(self.driver.sent, ['events_entry', 'signin_claim', 'calendar_entry', ESC])
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertEqual(result.verified_actions, 1)
                self.assertFalse(self.journal.has_pending())

    # F1：L=6 时旧版会在卡片加载中点十四日推演入口，被网关拒绝后失败。卡片未读全时绝不切页。
    def test_never_navigates_while_sign_cards_loading(self):
        result, _ = self.run_timed(6)
        self.assertNotIn('RuntimeError', result.note)
        self.assertEqual(self.driver.sent[:2], ['events_entry', 'signin_claim'])
        result, elapsed = self.run_timed(0, never=True)
        self.assertEqual(self.driver.sent, ['events_entry', ESC])
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertIn('开幕签到卡片', result.note)
        self.assertIn('十四日推演未检查', result.note)
        # 主线 goto 的 52 帧（每帧读 .30 + 等 .15 秒）是下限。
        self.assertGreaterEqual(elapsed, 52 * (TimedScreens.READ + .15))

    # Codex P2：卡片 3 秒后读全、十四日推演入口始终不出现（模板已加载），每帧读 1 秒。
    # 卡片读全即结束长等待并先领取；入口只用其后剩余的普通复核，不占用卡片等待。
    def test_cards_ready_claim_promptly_when_entry_never_matches(self):
        result, _ = self.run_timed(3, entry=False, read=1.0)
        self.assertEqual(self.driver.sent, ['events_entry', 'signin_claim', ESC])
        self.assertLessEqual(self.screens.claimed_at, 3 + 4 * (1.0 + .15) + 1)
        self.assertEqual(result.verified_actions, 1)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertIn('开幕签到已领取', result.note)
        self.assertIn('十四日推演入口未匹配，未点击', result.note)
        self.assertLessEqual(self.rechecks(), 3)
        self.assertFalse(self.journal.has_pending())

    # F2：领取前的复核花在卡片上，入口复核次数只计入口缺失时的复核。
    def test_entry_count_excludes_card_rechecks(self):
        result = self.run_flow([MENU_V], [EV_UNREAD] * 22 + [EV_READY],
                               [EV_DONE_NO_ENTRY] * 4 + [EV_DONE], [SG_DONE], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', 'calendar_claim', 'sign_entry', ESC])
        self.assertIn('开幕签到入口复核2次后出现', result.note)

    # F2：本页次数已用在卡片上时，如实说明入口没有复核。
    def test_entry_note_never_counts_rechecks_that_did_not_run(self):
        result = self.run_flow([MENU_V], [EV_UNREAD] * UNREAD_READS + [EV_READY], [EV_DONE_NO_ENTRY], [HOME_V])
        self.assertEqual(self.rechecks(), 3)  # 三次都花在卡片上，第三次才读全
        self.assertIn('开幕签到入口未匹配，未点击', result.note)
        self.assertNotIn('入口复核3次', result.note)
        self.assertNotIn('（3次复核', result.note)
        self.assertIn('本页复核次数已用完，入口未复核', result.note)

    # F3：可选的十四日推演入口模板未加载时不复核，立即说明。
    def test_missing_optional_entry_template_reports_at_once(self):
        self.task.executor = SimpleNamespace(feature_set=Features({'sp_auto_calendar_menu'}))
        no_entry = page(SIGN, (), TAKEN7)
        result = self.run_flow([MENU_V], [no_entry], [HOME_V])
        self.assertEqual(self.driver.sent, ['events_entry', ESC])
        self.assertEqual(self.rechecks(), 0)
        self.assertIn('十四日推演入口模板未加载，未点击', result.note)
        self.task.executor = SimpleNamespace(feature_set=Features())
        self.sleeps.clear()
        self.run_flow([MENU_V], [no_entry], [HOME_V])
        self.assertEqual(self.rechecks(), 3)


@unittest.skipUnless(np is not None, 'NumPy required for 1920×1080 sample')
class SigninReaderTests(unittest.TestCase):
    """开幕签到页头已确认、卡片冲突时只交付导航目标，绝不交付领取目标。"""

    def test_opening_conflict_keeps_page_without_claim(self):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        marks = {'events_anchor', 'sign_anchor', 'calendar_menu'}

        def find(_, features, spec, threshold):
            name = spec.name[8:]
            if name in marks:
                return (136, 212)
            # 每格同时命中两种底栏：冲突。
            return (1, 1) if name in ('sign_ready', 'sign_done') else None

        with patch.object(pc_ui, 'unique_hit', find):
            view = pc_ui.read_pc(frame, None, None, 'signin')
            self.assertEqual(view, page(SIGN, (CAL,), ('unknown',)))
            self.assertIsNone(view.target('signin_claim'))
            marks.discard('calendar_menu')
            self.assertEqual(pc_ui.read_pc(frame, None, None, 'signin'), page(SIGN, (), ('unknown',)))
            marks.add('calendar')  # 两种页头同时出现仍拒绝
            self.assertEqual(pc_ui.read_pc(frame, None, None, 'signin'), Snapshot())

    def test_card_patience_ends_once_cards_readable(self):
        """recheck 的长等待只看卡片是否读全，不因调用方另要求入口而耗尽 52 帧。"""
        from src.daily_flow.modules.signin import recheck
        no_entry = page(SIGN, (), TAKEN7)
        frames = iter([SG_UNREAD] * 3 + [no_entry] * 500)
        reads = []

        def stable(predicate, budget=12):
            previous = None
            for _ in range(budget):
                view = next(frames)
                reads.append(view)
                if predicate(view):
                    if previous == view:
                        return view
                    previous = view
                else:
                    previous = None
            raise AssertionError('budget')

        view, used, _ = recheck(SG_UNREAD, lambda v: len(v.payload) == 7 and v.target('calendar_entry'),
                                stable, lambda _: None)
        self.assertEqual(view, no_entry)
        self.assertEqual(used, 3)
        self.assertEqual(len(reads), 5 + 2 + 2)

    def test_module_never_claims_unread_sign(self):
        module = SignInModule(Profile(execution_scope=PC))
        self.assertEqual(module.decision(SG_UNREAD), 'unknown')
        self.assertFalse(module.verified(SG_READY, SG_UNREAD))


if __name__ == '__main__':
    unittest.main()
