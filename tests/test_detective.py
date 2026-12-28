from unittest import TestCase
from src.daily_flow.modules.detective import TRACK, TASKS, verified
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import Target


def snap(kind, state, level, xp, weekly):
    ready = state == 'ready'
    targets = (Target(kind + '_claim', (1404, 989)),) if ready else ()
    return page(kind, targets, (state, level, xp, weekly, ready and kind == TRACK, ready and kind == TASKS))


class DetectiveTests(TestCase):
    def test_weekly_receipt_requires_same_page_and_exact_growth(self):
        before = snap(TASKS, 'ready', 15, 400, 6400)
        self.assertTrue(verified(before, snap(TASKS, 'done', 16, 200, 7200)))
        self.assertTrue(verified(before, snap(TASKS, 'done', 15, 700, 6700)))
        for after in (snap(TRACK, 'ready', 16, 200, 7200), snap(TASKS, 'done', 15, 400, 6400),
                      snap(TASKS, 'done', 16, 200, 7100), snap(TASKS, 'ready', 16, 200, 7200),
                      snap(TASKS, 'unknown', 16, 200, 7200), snap(TASKS, 'done', 14, 400, 5400)):
            self.assertFalse(verified(before, after))

    def test_track_receipt_requires_unchanged_level_and_experience(self):
        before = snap(TRACK, 'ready', 16, 200, 7200)
        self.assertTrue(verified(before, snap(TRACK, 'done', 16, 200, 7200)))
        for after in (snap(TRACK, 'done', 15, 400, 6400), snap(TASKS, 'done', 16, 200, 7200),
                      snap(TRACK, 'unknown', 16, 200, 7200), snap(TRACK, 'ready', 16, 200, 7200)):
            self.assertFalse(verified(before, after))


    def test_distinct_native_button_receipt_accepts_capped_or_unknown_xp(self):
        for kind in (TASKS,TRACK):
            for xp in ((17,200,12000),(None,None,None)):
                before = page(kind,(Target(kind+'_claim',(1404,989)),),('ready',*xp,False,False,'active_bulk'))
                after = page(kind,payload=('done',*xp,False,False,'inactive_bulk'))
                self.assertTrue(verified(before,after))
                self.assertFalse(verified(before,page(kind,payload=('done',*xp,False,False,'unknown'))))
                other = TRACK if kind==TASKS else TASKS
                self.assertFalse(verified(before,page(other,payload=after.payload)))


# ---- #80：分阶段停止摘要与有限复核。仅合成页面序列，不含游戏画面。 ----
from itertools import cycle
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager, check_task_runtime
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_order import progress
from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal import ActionJournal
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import format_results
from src.daily_flow.window_retry import INTERRUPTIONS, blocked, hard_stop
from src.daily_flow.modules.detective import DetectiveModule, read_pass
from src.resolution import normalize_frame
from src.daily_flow.modules.reward_ui import CLOSE, ESC, HOME, MENU, OVERLAY, PC, Profile, Snapshot

try:
    import numpy as np
except ImportError:
    np = None

U = Snapshot()               # 未识别页面
DUP = object()               # 复用上一帧对象（缓存）
STALE = object()             # 新对象，捕获时间不前进
FOCUS = object()             # 读取时窗口失焦
TAKEOVER = object()          # 读取时检测到用户按键
BUG = object()               # 识别代码缺陷


class Arm:
    """给出 view，并让此后第 after 次 check_runtime 抛出窗口失焦或用户接管（模拟网关复读后的运行检查）。"""

    def __init__(self, view, kind, after=2):
        self.view, self.kind, self.after = view, kind, after


def interrupt(kind):
    return (blocked('所选窗口不在前台，已停止输入。') if kind == 'blocked'
            else hard_stop('检测到按键或鼠标按下，停止输入。'))


def pass_page(kind, ready):
    other = TASKS if kind == TRACK else TRACK
    targets = (Target(other + '_tab', (797, 64) if other == TRACK else (888, 64)),)
    if ready:
        targets += (Target(kind + '_claim', (1404, 989)),)
    return page(kind, targets, ('ready' if ready else 'done', 17, 200, 11200, False, False,
                                'active_bulk' if ready else 'inactive_bulk'))


HOME_VIEW = page(HOME)
MENU_VIEW = page(MENU, (Target('pass_entry', (1466, 460)),))
TASKS_READY, TASKS_DONE = pass_page(TASKS, True), pass_page(TASKS, False)
TRACK_READY, TRACK_DONE = pass_page(TRACK, True), pass_page(TRACK, False)
OVERLAY_VIEW = Snapshot(OVERLAY, (Target(CLOSE, (960, 910)),))


def weekly_page(weekly, level=29, xp=200, *, kind=TASKS, tip='', button=True, width=1920):
    """合成行令页，顶部用白块标出提示文字的位置。"""
    frame = np.full((width*9//16, width, 3), 230, np.uint8)
    if button:
        frame[width*960//1920:width*1020//1920, width*1280//1920:width*1520//1920] = 56 if tip else 5
    frame[width*149//1920:width*168//1920, width*880//1920:width*1050//1920] = 255
    hits = {'pass_title', 'pass_guard', kind+'_title', kind+'_on', 'pass_daily', 'pass_lane',
            'pass_track_tab' if kind == TASKS else 'pass_tasks_tab'}
    if button:
        hits.add('pass_collect')

    def hit(name, x, y, r, b, **kw):
        if name in hits:
            return (x+r)//2, (y+b)//2

    numbers = iter((f'本周经验上限：{weekly}/12000', str(level), f'{xp}/1000', str(level)))

    def ocr(frame, **kw):
        if frame.max() == 255:
            return [SimpleNamespace(name=tip)] if tip else []
        return [SimpleNamespace(name=next(numbers))]

    return read_pass(normalize_frame(frame), SimpleNamespace(ocr=ocr), hit)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Screens:
    """每次输入后切换到下一段；段内按读取顺序给出页面，列表末项重复，cycle 无限交替。"""

    def __init__(self, clock, phases):
        self.clock, self.phases = clock, iter(phases)
        self.view = None
        self.source = None
        self.advance()
        self.gate = FrameGate()
        self.executor = SimpleNamespace(_last_frame_time=0)
        self.frame = None
        self.reads = 0
        self.armed = None

    def check_runtime(self):
        if self.armed:
            count, kind = self.armed
            self.armed = (count - 1, kind) if count > 1 else None
            if count == 1:
                raise interrupt(kind)

    def advance(self):
        phase = next(self.phases, None)
        if phase is not None:
            self.source = phase if isinstance(phase, cycle) else self._repeat(list(phase))

    @staticmethod
    def _repeat(items):
        yield from items
        while True:
            yield items[-1]

    def __call__(self):
        """遵守 FrameGate：每帧经真实 accept，重复对象或时间不前进即拒绝。"""
        item = next(self.source)
        self.reads += 1
        if isinstance(item, Arm):
            self.armed = (item.after, item.kind)
            item = item.view
        if item is BUG:
            raise TypeError('识别缺陷')
        if item is FOCUS:
            raise blocked('所选窗口不在前台，已停止输入。')
        if item is TAKEOVER:
            raise hard_stop('检测到按键或鼠标按下，停止输入。')
        if item is DUP:
            frame = self.frame
        else:
            frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        if item is not STALE:  # 缓存帧沿用上次捕获时间，与 OK executor 一致
            self.clock.now += .01
            self.executor._last_frame_time = self.clock.now
        self.gate.accept(frame, self.executor)
        self.frame = frame
        if item in (DUP, STALE):
            return self.view
        self.view = item
        return item


class Driver:
    """遵守 NativeRewardDriver 约定：同帧唯一目标，Esc 无坐标，其余须有坐标；
    发送前先过运行检查（guard），点击中可被窗口失焦或用户接管打断。"""
    pending = None

    def __init__(self, screens, task=None):
        self.screens, self.task, self.sent, self.broken = screens, task, [], set()
        self.interrupts = {}
        self.calls = []  # 每次进入驱动都记，含随后抛错的

    def send(self, action, boxes):
        self.calls.append(action)
        if self.task is not None:
            check_task_runtime(self.task)
        if action in self.interrupts:
            raise interrupt(self.interrupts.pop(action))
        if action in self.broken:
            self.sent.append(action)
            raise OSError('输入驱动异常')
        matches = [t for t in boxes if isinstance(t, Target) and t.key == action]
        if len(matches) != 1:
            raise RuntimeError('目标不唯一')
        if (action == ESC) != (matches[0].point is None):
            raise RuntimeError('非法目标')
        self.sent.append(action)
        self.screens.advance()


class StageHarness(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root / 'action.json', root / 'estate.txt')
        self.clock = Clock()
        self.info = []
        self.task = SimpleNamespace(info_set=lambda *a: self.info.append(a), sleep=self.sleep,
                                    check_runtime=lambda: self.screens and self.screens.check_runtime())
        self.screens = None
        self.gateway = ActionGateway(self.task, self.journal)
        self.gateway.clock = self.clock
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)

    def sleep(self, seconds):
        self.clock.now += seconds

    def run_flow(self, *phases, module=None, broken=(), interrupts=None):
        self.screens = Screens(self.clock, phases)
        self.driver = Driver(self.screens, self.task)
        self.driver.broken.update(broken)
        self.driver.interrupts.update(interrupts or {})
        with WindowLeaseManager().acquire() as lease:
            return (module or DetectiveModule(Profile(execution_scope=PC))).execute(
                self.task, lease, self.gateway, self.driver, self.screens)

    def assertStopped(self, result, *parts):
        for part in parts:
            self.assertIn(part, result.note)
        self.assertNotIn('未取得连续一致的页面证据', result.note)


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class DetectiveStageTests(StageHarness):

    def test_weekly_limit_only_blocks_tasks_with_readable_full_line(self):
        for width in (3840, 2560, 1920, 1280):
            with self.subTest(width=width):
                full = weekly_page(12000, width=width)
                self.assertIsNone(full.target('pass_tasks_claim'))
                self.assertEqual(full.payload[1:4], (29, 200, 12000))
                for weekly in (11800, '12?00'):
                    self.assertIsNotNone(weekly_page(weekly, width=width).target('pass_tasks_claim'))
                self.assertIsNotNone(weekly_page(12000, kind=TRACK, width=width).target('pass_track_claim'))

    def test_reaching_limit_counts_only_observed_gain_even_if_still_lit(self):
        for old, button, tip in ((11200, False, ''), (11200, True, ''), (11800, True, '已达本周经验上限')):
            with self.subTest(old=old, button=button, tip=tip):
                before = weekly_page(old, xp=900)
                gain = 12000-old
                after = weekly_page(12000, 30, gain-100, button=button, tip=tip)
                track = weekly_page(12000, 30, gain-100, kind=TRACK, button=False)
                result = self.run_flow([before], [after], [track], [HOME_VIEW])
                self.assertEqual(self.driver.sent, ['pass_tasks_claim', 'pass_track_tab', ESC])
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertEqual(result.verified_actions, 1)
                self.assertIn(f'纪事经验 +{gain}', result.note)
                self.assertIn('已达本周经验上限，下周刷新后再领', result.note)
                self.assertFalse(self.journal.has_pending())

    def test_exact_tip_and_unchanged_numbers_clear_only_this_claim(self):
        for width in (3840, 2560, 1920, 1280):
            with self.subTest(width=width):
                before = weekly_page(11800, width=width)
                tip = weekly_page(11800, tip='已达本周经验上限', width=width)
                other = weekly_page(11800, tip='已达本日经验上限', width=width)
                self.assertNotEqual(tip, other)
                track = weekly_page(11800, kind=TRACK, button=False, width=width)
                result = self.run_flow([before], [before, tip], [track], [HOME_VIEW])
                self.assertEqual(self.driver.sent, ['pass_tasks_claim', 'pass_track_tab', ESC])
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertEqual(result.verified_actions, 0)
                self.assertIn('已达本周经验上限，下周刷新后再领', result.note)
                self.assertFalse(self.journal.has_pending())

    def test_explicit_cap_before_click_skips_tasks_even_with_missing_xp(self):
        for cap in (weekly_page('12?00', tip='已达本周经验上限'),
                    weekly_page('12?00', tip='周经验到达上限'),
                    weekly_page(12000, level='?', xp='?')):
            with self.subTest(cap=cap):
                track = weekly_page(12000, kind=TRACK)
                result = self.run_flow([cap], [track], [weekly_page(12000, kind=TRACK, button=False)],
                                       [HOME_VIEW])
                self.assertEqual(self.driver.calls, ['pass_track_tab', 'pass_track_claim', ESC])
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertEqual(result.verified_actions, 1)
                self.assertFalse(self.journal.has_pending())

    def test_cap_after_click_without_consistent_receipt_keeps_pending(self):
        for after in (weekly_page('12?00', tip='已达本周经验上限'),
                      weekly_page('12?00', tip='周经验到达上限'),
                      weekly_page(11800, xp=400, tip='已达本周经验上限'),
                      weekly_page(12000, level='?', xp='?'),
                      weekly_page(12000, xp=500),  # 经验 +300、本周 +200，不能确认拒绝或到账
                      weekly_page(12000, xp=500, tip='已达本周经验上限')):
            with self.subTest(after=after):
                self.setUp()
                result = self.run_flow([weekly_page(11800)], [after])
                self.assertEqual(self.driver.calls, ['pass_tasks_claim'])
                self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
                self.assertEqual(result.verified_actions, 0)
                self.assertTrue(self.journal.for_module('detective').has_pending())

    def test_cap_after_popup_waits_for_consistent_delayed_receipt(self):
        before = weekly_page(11800, xp=200)
        inconsistent = weekly_page(12000, xp=500)
        after = weekly_page(12000, xp=400)
        track = weekly_page(12000, xp=400, kind=TRACK, button=False)
        result = self.run_flow([before], [OVERLAY_VIEW], [inconsistent]*5 + [after], [track], [HOME_VIEW])
        self.assertEqual(self.driver.calls, ['pass_tasks_claim', CLOSE, 'pass_track_tab', ESC])
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(result.verified_actions, 1)
        self.assertIn('纪事经验 +200', result.note)
        self.assertFalse(self.journal.has_pending())

    def test_unrelated_tip_without_clear_button_keeps_pending(self):
        unclear = [weekly_page(11800, tip='已达本日经验上限'), weekly_page(11800, tip='网络异常')]
        result = self.run_flow([weekly_page(11800)], [view for view in unclear for _ in range(3)])
        self.assertEqual(self.driver.sent, ['pass_tasks_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())

    # 暂时未知后恢复
    def test_brief_unknown_in_each_stage_recovers_and_continues(self):
        result = self.run_flow([HOME_VIEW], [MENU_VIEW], [U, U, U, TASKS_DONE], [U, U, TRACK_DONE],
                               [U, U, HOME_VIEW])
        self.assertEqual(self.driver.sent, [ESC, 'pass_entry', 'pass_track_tab', ESC])
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertTrue(result.returned_home)
        self.assertFalse(self.journal.has_pending())

    def test_brief_unknown_after_claim_still_verifies_once(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [U, U, U, TASKS_DONE], [U, TRACK_READY],
                               [U, OVERLAY_VIEW], [U, TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim', 'pass_track_tab',
                                            'pass_track_claim', CLOSE, ESC])
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(result.verified_actions, 2)
        self.assertTrue(result.returned_home)
        self.assertFalse(self.journal.has_pending())

    # 已领状态
    def test_already_claimed_sends_no_claim(self):
        result = self.run_flow([MENU_VIEW], [TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab', ESC])
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertEqual(result.verified_actions, 0)

    # 交替抖动
    def test_alternating_switch_stops_with_stage_summary_and_no_esc(self):
        result = self.run_flow([HOME_VIEW], [MENU_VIEW], [TASKS_DONE], cycle([TRACK_DONE, U]))
        self.assertEqual(self.driver.sent, [ESC, 'pass_entry', 'pass_track_tab'])
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertFalse(result.returned_home)
        self.assertStopped(result, '切页阶段停止', '预期页面闪现但未连续两帧一致', '最后确认页：纪事页',
                           '预期：等待切换到行录页', '独立新帧复核 52/52 次', '未发出领取', '本项已停止')

    def test_alternating_claim_state_never_claims(self):
        result = self.run_flow([MENU_VIEW], cycle([TASKS_READY, TASKS_DONE]))
        self.assertEqual(self.driver.sent, ['pass_entry'])
        self.assertFalse(self.journal.has_pending())
        self.assertStopped(result, '入口阶段停止', '最后确认页：主菜单', '预期：等待进入侦探行令',
                           '未发出领取')

    # 持续未知
    def test_persistent_unknown_entry_reports_page_step_and_count(self):
        result = self.run_flow([HOME_VIEW], [MENU_VIEW], [U])
        self.assertEqual(self.driver.sent, [ESC, 'pass_entry'])
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertFalse(result.returned_home)
        self.assertStopped(result, '入口阶段停止：持续未识别页面', '最后确认页：主菜单',
                           '预期：等待进入侦探行令', '独立新帧复核 52/52 次', '未发出领取')

    def test_persistent_unknown_before_any_page_is_entry_stage(self):
        result = self.run_flow([U])
        self.assertEqual(self.driver.sent, [])
        self.assertStopped(result, '入口阶段停止：持续未识别页面', '最后确认页：尚未确认',
                           '预期：等待主界面或主菜单', '独立新帧复核 36/36 次')

    def test_wrong_page_confirmed_home_allows_next_without_esc(self):
        result = self.run_flow([HOME_VIEW], [MENU_VIEW], [HOME_VIEW])
        self.assertEqual(self.driver.sent, [ESC, 'pass_entry'])
        self.assertTrue(result.returned_home)
        self.assertStopped(result, '入口阶段停止：页面已识别但不是预期页面', '已回主界面，可继续下一项')

    def test_return_stage_failure_names_return_step(self):
        result = self.run_flow([MENU_VIEW], [TASKS_DONE], [TRACK_DONE], [U])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab', ESC])
        self.assertFalse(result.returned_home)
        self.assertStopped(result, '返回阶段停止：持续未识别页面', '最后确认页：行录页',
                           '预期：等待回到主界面或主菜单')

    def test_return_via_menu_failure_stays_return_stage(self):
        result = self.run_flow([MENU_VIEW], [TASKS_DONE], [TRACK_DONE], [MENU_VIEW], [U])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab', ESC, ESC])
        self.assertStopped(result, '返回阶段停止：持续未识别页面', '最后确认页：主菜单',
                           '预期：等待回到主界面或主菜单')

    def test_failure_after_verified_claim_reports_claim_count(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [U])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim', 'pass_track_tab'])
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertFalse(self.journal.has_pending())
        self.assertStopped(result, '切页阶段停止：持续未识别页面', '最后确认页：纪事页',
                           '已发出领取 1 次，已核验 1 次')

    # 可领取后结果不明
    def test_unknown_after_claim_keeps_pending_and_never_resends(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [U])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertFalse(result.returned_home)
        self.assertTrue(self.journal.has_pending())
        self.assertStopped(result, '领取后复核阶段停止：持续未识别页面', '最后确认页：纪事页',
                           '预期：领取后等待奖励弹层或按钮变灰', '独立新帧复核 44/44 次',
                           '已发出领取，结果未核验，保留待核验记录', '领取结果不明，未重试')
        again = self.run_flow([TASKS_READY])
        self.assertEqual(self.driver.sent, [])
        self.assertEqual(again.status, ModuleStatus.UNCERTAIN)

    def test_still_ready_after_overlay_keeps_pending_and_never_resends(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [OVERLAY_VIEW], [TASKS_READY])
        self.assertEqual(self.driver.calls, ['pass_entry', 'pass_tasks_claim', CLOSE])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(result.verified_actions, 0)
        self.assertTrue(self.journal.has_pending())
        self.assertIn('领取结果不明，未重试', result.note)

    def test_still_ready_on_track_retains_its_own_receipt(self):
        result = self.run_flow([TASKS_DONE], [TRACK_READY], [TRACK_READY])
        self.assertEqual(self.driver.calls, ['pass_track_tab', 'pass_track_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(result.verified_actions, 0)
        self.assertTrue(self.journal.has_pending())

    def test_delayed_payout_on_both_tabs_is_verified_without_resubmission(self):
        result = self.run_flow([TASKS_READY], [TASKS_READY]*12 + [TASKS_DONE],
                               [TRACK_READY], [TRACK_READY]*12 + [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.calls, ['pass_tasks_claim', 'pass_track_tab', 'pass_track_claim', ESC])
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(result.verified_actions, 2)
        self.assertFalse(self.journal.has_pending())

    def test_send_exception_on_claim_is_pending_and_not_retried(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], broken={'pass_tasks_claim'})
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())
        self.assertStopped(result, '领取阶段停止：输入或存储异常（OSError）',
                           '领取是否发出未确认，保留待核验记录')
        self.assertNotIn('已发出领取', result.note)

    # 单帧闪现
    def test_single_frame_ready_flash_never_claims(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab', ESC])
        self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
        self.assertFalse(self.journal.has_pending())

    def test_pre_send_flash_rechecks_then_claims_once(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, TASKS_DONE, TASKS_READY],
                               [TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim', 'pass_track_tab', ESC])
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertFalse(self.journal.has_pending())

    def test_pre_send_mismatch_over_limit_sends_nothing_then_returns(self):
        flicker = [TASKS_READY, TASKS_READY, TASKS_DONE] * 3 + [TASKS_DONE]
        result = self.run_flow([MENU_VIEW], flicker, [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', ESC])
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertTrue(result.returned_home)
        self.assertFalse(self.journal.has_pending())
        self.assertStopped(result, '领取阶段停止：提交前复读与已确认页面不一致 3 次，未发送',
                           '预期：提交前确认可领取按钮', '未发出领取', '已回主界面，可继续下一项')
        self.assertNotIn('领取后复核', result.note)

    # 重复缓存
    def test_duplicate_or_stale_frame_never_counts_or_clicks(self):
        for cached in (DUP, STALE):
            with self.subTest(cached='dup' if cached is DUP else 'stale'):
                result = self.run_flow([MENU_VIEW], [TASKS_READY, cached])
                self.assertEqual(self.driver.sent, ['pass_entry'])
                self.assertEqual(result.status, ModuleStatus.FAILED)
                self.assertFalse(self.journal.has_pending())
                self.assertStopped(result, '入口阶段停止：未取得独立新帧（重复或过期画面）',
                                   '最后确认页：主菜单', '未发出领取')

    # 总时限
    def test_total_deadline_reports_stage_and_sends_no_esc(self):
        self.gateway.deadline = self.clock() + 3
        result = self.run_flow([HOME_VIEW], [MENU_VIEW], [U])
        self.assertEqual(self.driver.sent, [ESC, 'pass_entry'])
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertStopped(result, '入口阶段停止：总超时', '最后确认页：主菜单', '未发出领取')
        self.assertNotIn('52/52', result.note)

    # 失焦或用户接管
    def test_focus_loss_or_takeover_never_presses_esc(self):
        for marker in (FOCUS, TAKEOVER):
            with self.subTest(focus=marker is FOCUS):
                INTERRUPTIONS.clear()
                result = self.run_flow([MENU_VIEW], [TASKS_DONE], [TRACK_DONE, marker, TRACK_DONE])
                self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab'])
                self.assertFalse(result.returned_home)
                self.assertStopped(result, '切页阶段停止：' + ('窗口失焦或被遮挡' if marker is FOCUS
                                                                else '用户接管或手动停止'),
                                   '窗口失焦或用户接管，未按 Esc 返回')

    def test_failure_on_pass_page_returns_with_one_esc_per_page(self):
        result = self.run_flow([MENU_VIEW], [TASKS_DONE], [U] * 52 + [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_track_tab', ESC])
        self.assertTrue(result.returned_home)
        self.assertEqual(result.status, ModuleStatus.FAILED)
        self.assertStopped(result, '切页阶段停止：持续未识别页面', '已回主界面，可继续下一项')

    def test_logs_only_stage_text(self):
        self.run_flow([MENU_VIEW], [TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
        stages = [value for key, value in self.info if key == '行令阶段']
        self.assertEqual(stages, ['', '入口：等待进入侦探行令', '切页：等待切换到行录页',
                                  '返回：等待回到主界面或主菜单'])


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class DetectiveReviewFixTests(StageHarness):
    """#80 审查后补充：提交前复读的中断、阶段标签、原因分类和计数。"""

    def test_interrupt_after_presend_read_never_retries_or_claims(self):
        for kind, label in (('blocked', '窗口失焦或被遮挡'), ('hard', '用户接管或手动停止')):
            with self.subTest(kind=kind):
                INTERRUPTIONS.clear()
                result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, Arm(TASKS_DONE, kind), TASKS_READY],
                                       [TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
                self.assertEqual(self.driver.sent, ['pass_entry'])
                self.assertFalse(self.journal.has_pending())
                self.assertStopped(result, '领取阶段停止：' + label, '未发出领取',
                                   '窗口失焦或用户接管，未按 Esc 返回')

    def test_interrupt_mid_claim_click_keeps_pending_and_sends_nothing_more(self):
        for kind in ('blocked', 'hard'):
            with self.subTest(kind=kind):
                INTERRUPTIONS.clear()
                self.setUp()
                result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [HOME_VIEW],
                                       interrupts={'pass_tasks_claim': kind})
                self.assertEqual(self.driver.sent, ['pass_entry'])
                self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
                self.assertTrue(self.journal.has_pending())
                self.assertStopped(result, '领取是否发出未确认，保留待核验记录')
                self.assertNotIn('已发出领取', result.note)

    def test_same_page_state_change_during_presend_wait(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, TASKS_DONE, TASKS_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry', ESC])
        self.assertStopped(result, '领取阶段停止：预期页面状态变化，与提交前确认不一致', '独立新帧复核 12/12 次')

    def test_persistent_page_with_jittering_reading(self):
        jitter = [page(TASKS, (Target('pass_track_tab', (797, 64)),),
                       ('done', 17, xp, 12000, False, False, 'inactive_bulk')) for xp in range(200, 260)]
        result = self.run_flow([MENU_VIEW], jitter)
        self.assertStopped(result, '入口阶段停止：预期页面持续出现但读数不稳定', '独立新帧复核 52/52 次')

    def test_rejections_counted_per_send(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, TASKS_DONE, TASKS_READY],
                               [OVERLAY_VIEW], [TASKS_DONE],
                               [TRACK_READY, TRACK_READY] + [TASKS_DONE, TRACK_READY, TRACK_READY] * 3
                               + [TRACK_READY], [HOME_VIEW])
        self.assertStopped(result, '领取阶段停止：提交前复读与已确认页面不一致 3 次，未发送',
                           '已发出领取 1 次，已核验 1 次')

    def test_dispatch_time_failure_does_not_show_previous_wait_count(self):
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, STALE])
        self.assertEqual(self.driver.sent, ['pass_entry'])
        self.assertStopped(result, '领取阶段停止：未取得独立新帧（重复或过期画面）', '提交时停止，未在等待中')
        self.assertNotIn('2/52', result.note)

    def test_code_defect_is_labelled_separately(self):
        result = self.run_flow([MENU_VIEW], [TASKS_DONE, BUG])
        self.assertStopped(result, '入口阶段停止：程序内部错误（TypeError）', '未发出领取')

    def test_foreign_pending_record_is_not_reported_as_own_claim(self):
        def plant():
            if self.screens.reads == 5 and not self.journal.has_pending():
                self.journal.begin(ActionPlan('other', 'x', 'p', 'k', 'e', timeout=1, mutating=True))
        self.task.check_runtime = plant
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, TASKS_DONE] + [TASKS_READY] * 3, [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertStopped(result, '领取阶段停止：存在待核验记录，禁止新的输入', '未发出领取',
                           '存在非本次写入的待核验记录')
        self.assertNotIn('已发出领取', result.note)

    def test_foreign_record_during_presend_read_is_not_own_claim(self):
        def plant():
            if self.screens.reads == 6 and not self.journal.has_pending():
                self.journal.begin(ActionPlan('other', 'x', 'p', 'k', 'e', timeout=1, mutating=True))
        self.task.check_runtime = plant
        result = self.run_flow([MENU_VIEW], [TASKS_READY, TASKS_READY, TASKS_DONE] + [TASKS_READY] * 3, [HOME_VIEW])
        self.assertEqual(self.driver.sent, ['pass_entry'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertStopped(result, '未发出领取；存在非本次写入的待核验记录')
        self.assertNotIn('已发出领取', result.note)


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class DetectiveClaimRecordTests(StageHarness):
    """记录存在与已进入驱动分开（维护者审查 #83）。真实 ActionGateway 与临时目录中的 ActionJournal。"""

    def assertNoRetry(self, result):
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertFalse(result.returned_home)
        self.assertTrue(self.journal.has_pending())  # 不自动撤销
        self.assertLessEqual(self.driver.calls.count('pass_tasks_claim'), 1)
        self.assertNotIn(ESC, self.driver.sent)
        self.assertIn('领取结果不明，未重试', result.note)

    def test_fsync_fails_after_record_created_is_not_sent(self):
        from src.daily_flow import journal as journal_module
        real = journal_module.os.fsync
        failed = []
        def fsync(fd):
            if not failed:
                failed.append(fd)
                raise OSError('写盘失败')
            return real(fd)
        with patch.object(journal_module.os, 'fsync', fsync):
            result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [HOME_VIEW])
        self.assertEqual(len(failed), 1)
        self.assertEqual(self.driver.calls, ['pass_entry'])
        self.assertNoRetry(result)
        self.assertStopped(result, '领取阶段停止：输入或存储异常（OSError）', '未发送领取，保留待核验记录')
        self.assertNotIn('已发出领取', result.note)
        self.assertNotIn('是否发出未确认', result.note)

    def test_presend_check_fails_and_rollback_fails_is_not_sent(self):
        def check():
            if self.journal.has_pending():
                raise RuntimeError('发送前运行检查失败')
        self.task.check_runtime = check
        from pathlib import Path as P
        with patch.object(P, 'unlink', side_effect=PermissionError('撤销失败')):
            result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.calls, ['pass_entry'])
        self.assertNoRetry(result)
        self.assertStopped(result, '领取阶段停止：取帧、窗口或输入检查中断（RuntimeError）',
                           '未发送领取，保留待核验记录')
        self.assertNotIn('已发出领取', result.note)

    def test_driver_raises_before_click_or_after_mouse_moves_is_unclear(self):
        for where in ('before', 'after'):
            with self.subTest(where=where):
                self.setUp()
                if where == 'before':
                    result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [HOME_VIEW],
                                           interrupts={'pass_tasks_claim': 'hard'})
                else:
                    result = self.run_flow([MENU_VIEW], [TASKS_READY], [TASKS_DONE], [HOME_VIEW],
                                           broken={'pass_tasks_claim'})
                self.assertEqual(self.driver.calls, ['pass_entry', 'pass_tasks_claim'])
                self.assertNoRetry(result)
                self.assertStopped(result, '领取是否发出未确认，保留待核验记录')
                self.assertNotIn('已发出领取', result.note)
                self.assertNotIn('未发送领取', result.note)

    def test_dispatched_then_receipt_times_out(self):
        self.gateway.deadline = self.clock() + 3
        result = self.run_flow([MENU_VIEW], [TASKS_READY], [U])
        self.assertEqual(self.driver.calls, ['pass_entry', 'pass_tasks_claim'])
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim'])
        self.assertNoRetry(result)
        self.assertStopped(result, '领取后复核阶段停止：总超时', '已发出领取，结果未核验，保留待核验记录')
        again = self.run_flow([TASKS_READY])
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(again.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())


class Later:
    module_id, title, config_key, order = 'later', '后续项', '后续项', 60
    evidence_level, supports_menu = EvidenceLevel.PC_TEST, False

    def __init__(self):
        self.ran = 0

    def run(self, task, lease, gateway, **_):
        self.ran += 1
        return ModuleResult(self.module_id, ModuleStatus.COMPLETED, self.title,
                            self.evidence_level, 0, 0, True, '')


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class DetectiveOrchestratorTests(StageHarness):
    def run_daily(self, *phases, recover=None, runs=None):
        detective, later = DetectiveModule(Profile(execution_scope=PC)), Later()
        self.task.recover_daily = recover
        self.task.wait_window_ready = lambda *_: True
        runs = iter(runs or [phases])
        self.sent_runs = []
        def simulate(module, task, lease, gateway, **_):
            self.screens = Screens(self.clock, next(runs))
            self.driver = Driver(self.screens, task)
            self.sent_runs.append(self.driver.sent)
            return module.execute(task, lease, gateway, self.driver, self.screens)
        with patch('src.daily_flow.modules.reward_cycle.RewardModule.run', simulate):
            report = DailyOrchestrator(self.task, [detective, later], self.gateway,
                                       config={'自动执行授权': True}).run()
        return report, later

    def test_full_week_skips_tasks_but_not_track_or_next_module(self):
        self.task.manual_daily = True
        message = '已达本周经验上限，下周刷新后再领'
        self.assertIsNotNone(known_cause(message))
        self.assertEqual(known_cause(message).kind, Kind.FINISHED)
        for ready in (False, True):
            with self.subTest(ready=ready):
                track = weekly_page(12000, kind=TRACK, button=False)
                phases = [[MENU_VIEW], [weekly_page(12000)]]
                if ready:
                    phases.append([weekly_page(12000, kind=TRACK)])
                with patch.object(ActionJournal, 'begin', autospec=True, side_effect=ActionJournal.begin) as begin:
                    report, later = self.run_daily(*phases, [track], [HOME_VIEW])
                self.assertEqual([call.args[1].target_key for call in begin.call_args_list],
                                 ['pass_track_claim'] if ready else [])
                self.assertNotIn('pass_tasks_claim', self.driver.sent)
                self.assertIn('pass_track_tab', self.driver.sent)
                result = report.modules[0]
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertIn(message, format_results(report))
                self.assertIn(message, progress(self.task)['侦探行令'][1])
                self.assertEqual(report.verified_count, int(ready))
                self.assertFalse(report.pending)
                self.assertEqual(later.ran, 1)

    def test_next_module_only_after_confirmed_safe_return(self):
        report, later = self.run_daily([HOME_VIEW], [MENU_VIEW], [HOME_VIEW])
        self.assertEqual(later.ran, 1)
        self.assertFalse(report.pending)
        report, later = self.run_daily([HOME_VIEW], [MENU_VIEW], [U], recover=lambda *_: None)
        self.assertEqual(later.ran, 0)
        self.assertEqual(report.modules[1].status, ModuleStatus.PENDING)

    def test_focus_loss_on_pass_page_resumes_there_without_esc(self):
        for start in (TRACK_DONE, TASKS_DONE):
            with self.subTest(start=start.page):
                report, later = self.run_daily(runs=[
                    ([MENU_VIEW], [TASKS_DONE], [TRACK_DONE, TRACK_DONE, FOCUS]),
                    ([TRACK_DONE], [TASKS_DONE], [TRACK_DONE], [HOME_VIEW]) if start is TRACK_DONE
                    else ([TASKS_DONE], [TRACK_DONE], [HOME_VIEW])])
                first = 'pass_tasks_tab' if start is TRACK_DONE else 'pass_track_tab'
                self.assertEqual(self.sent_runs[0], ['pass_entry', 'pass_track_tab'])
                self.assertEqual(self.sent_runs[1][0], first)
                self.assertEqual(self.sent_runs[1][-1], ESC)
                self.assertEqual(self.sent_runs[1].count(ESC), 1)
                result = report.modules[0]
                self.assertEqual(result.status, ModuleStatus.SKIPPED_NO_WORK)
                self.assertTrue(result.returned_home)
                self.assertIn('从已确认的当前页面接手', result.note)
                self.assertEqual(later.ran, 1)

    def test_restart_after_payout_never_repeats_an_unconfirmed_claim(self):
        report, _ = self.run_daily([TASKS_READY], [TASKS_READY], recover=lambda *_: None)
        self.assertEqual(self.sent_runs, [['pass_tasks_claim']])
        self.assertEqual(report.modules[0].status, ModuleStatus.UNCERTAIN)
        self.assertTrue(report.pending)
        scope = self.journal.for_module('detective')
        pending = scope.path.read_bytes()

        # 奖励在两次运行之间已经派发；新网关只有磁盘记录，不能拿新页面替旧领取核销。
        reopened = ActionJournal(self.journal.path, self.journal.legacy_path).for_module('detective')
        self.gateway = ActionGateway(self.task, reopened)
        self.gateway.clock = self.clock
        again = self.run_flow([TASKS_DONE], [TRACK_DONE], [HOME_VIEW])
        self.assertEqual(self.driver.calls, [])
        self.assertEqual(again.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(again.verified_actions, 0)
        self.assertEqual(reopened.path.read_bytes(), pending)

    def test_resume_keeps_claims_verified_before_interruption(self):
        report, later = self.run_daily(runs=[
            ([MENU_VIEW], [TASKS_READY], [OVERLAY_VIEW], [TASKS_DONE], [TRACK_DONE, TRACK_DONE, FOCUS]),
            ([TRACK_DONE], [TASKS_DONE], [TRACK_DONE], [HOME_VIEW])])
        self.assertEqual(self.sent_runs, [['pass_entry', 'pass_tasks_claim', CLOSE, 'pass_track_tab'],
                                          ['pass_tasks_tab', 'pass_track_tab', ESC]])
        result = report.modules[0]
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertIn('被打断前已核验领取 1 次', result.note)
        self.assertNotIn('未发出领取', result.note)
        self.assertEqual(report.verified_count, 1)
        self.assertFalse(report.pending)

    def pending_claim(self, back):
        calls = []
        report, later = self.run_daily([MENU_VIEW], [TASKS_READY], [U], recover=lambda *a: calls.append(a) or back)
        self.assertEqual(len(calls), 1)
        self.assertTrue(report.pending)
        self.assertEqual(report.modules[0].status, ModuleStatus.UNCERTAIN)
        self.assertEqual(self.driver.sent, ['pass_entry', 'pass_tasks_claim'])
        self.assertTrue(self.journal.for_module('detective').has_pending())
        return later

    def test_pending_claim_locks_itself_and_the_round_goes_on_from_home(self):
        self.assertEqual(self.pending_claim('home').ran, 1)

    def test_pending_claim_stops_round_when_home_is_not_confirmed(self):
        self.assertEqual(self.pending_claim(None).ran, 0)
