"""#89 城中漫游领取后的到账核验：合成时钟、真实 FrameGate、ActionGateway 与 ActionJournal。

仅合成测试。画面序列按卡面记录重放：领取前足迹 0、可领 3 项、礼盒 0；领取后两次未识别，
随后连续可识别的漫游页。任务名与奖励数值均为虚构。"""
from itertools import chain, cycle
import json
import unittest

from src.daily import READY, TODO, Item
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.modules.pc_ui import page
from src.daily_flow.modules.reward_ui import CLOSE, ESC, MENU, OVERLAY, PC, ROAM, Profile, Snapshot, Target
from src.daily_flow.modules import roam as roam_module
from src.daily_flow.modules.roam import RoamModule
from src.daily_flow.modules.roam_paging import RoamView
from src.daily_flow.actions import WindowLeaseManager
from tests.test_detective import Driver, HOME_VIEW, OVERLAY_VIEW, Screens, StageHarness, U, np

A, B, C = ('任务甲', 20), ('任务乙', 10), ('任务丙', 8)
ROWS = (A, B, C)
CLAIM = Target('roam_claim', (1542, 364))
MENU_ROAM = page(MENU, (Target('roam_entry', (559, 481)),))
BEFORE = page(ROAM, (CLAIM,), (0, ROWS, (), ()))
GIFT20 = Target('footprint_claim', (328, 688))
TIERS = (100, 80, 60, 40, 20)


def roam(total, rows=(), gifts=None, done=(), targets=None):
    """按 read_roam 的约束生成读数：足迹以内的档位只能可领或已领。"""
    if gifts is None:
        gifts = tuple(t for t in TIERS if t <= total and t not in done)
    if targets is None:
        targets = (CLAIM,) if rows else (GIFT20,) if gifts == (20,) else ()
    return page(ROAM, targets, (total, rows, gifts, done))


def listed(total, rows=(), others=0, gifts=None, done=(40, 20), all_read=True):
    """带可见行的漫游页：可领的行在上，下面是 others 行未完成的任务。"""
    view = roam(total, rows, gifts, done)
    items = tuple(Item(n, f'1/1 · 足迹 +{v}', '领取', READY) for n, v in rows) + tuple(
        Item(f'未完成{i}', '0/1 · 足迹 +20', '前往', TODO) for i in range(others))
    targets = view.targets
    if view.payload[2]:
        targets += (Target('footprint_claim', (328, {100: 342, 60: 515}[view.payload[2][0]])),)
    return RoamView(view.page, targets, view.payload + ((items,) if len(done) == 5 else ()), items, all_read)


ALL_CLAIMED = roam(38, gifts=(20,))      # 三行一次消失，合计 +38，20 档亮起
GIFT_TAKEN = roam(38, gifts=(), done=(20,))
ARRIVED = 'arrived'
OBSERVED_READ_COST = .72                 # 让 44 次读取约占记录中的 38 秒


def receipt_evidence(before, after):
    # 按属性取用，基线源码缺少分类时以断言失败呈现，而非导入错误。
    classify = getattr(roam_module, 'receipt_evidence', None)
    return classify(before, after) if classify else (None, '')


class SlowScreens(Screens):
    """每次读取另加识别耗时；一段画面可以是「前缀 + 无限交替」。"""

    def advance(self):
        phase = next(self.phases, None)
        if isinstance(phase, tuple) and phase and isinstance(phase[-1], cycle):
            self.source = chain(phase[:-1], phase[-1])
        elif phase is not None:
            self.phases = chain((phase,), self.phases)
            super().advance()

    def __call__(self):
        self.clock.now += OBSERVED_READ_COST
        return super().__call__()


@unittest.skipUnless(np is not None, 'NumPy required for FrameGate frames')
class RoamReceiptTests(StageHarness):
    def run_roam(self, *after, follow=(), record=None, before=BEFORE):
        phase = after if isinstance(after[-1], cycle) else list(after)
        self.screens = SlowScreens(self.clock, ([MENU_ROAM], [before], phase, *follow))
        self.driver = Driver(self.screens, self.task)
        if record is not None:
            send = self.driver.send
            def tracked(action, boxes):
                if action == 'roam_claim':
                    record.extend((t.key, t.point) for t in boxes if t.key == action)
                return send(action, boxes)
            self.driver.send = tracked
        with WindowLeaseManager().acquire() as lease:
            return RoamModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)

    def assertKeptOnePending(self, result, *parts):
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim'])   # 不重发、不按 Esc
        self.assertFalse(result.returned_home)
        self.assertEqual(result.verified_actions, 0)
        files = sorted(p.name for p in self.journal.path.parent.iterdir())
        self.assertEqual(files, ['action.json'])
        record = json.loads(self.journal.path.read_text(encoding='utf8'))
        self.assertEqual((record['module_id'], record['target_key'], record['uncertain']),
                         ('roam', 'roam_claim', ''))
        for part in (*parts, '领取结果不明，未重试'):
            self.assertIn(part, result.note)
        self.assertNotIn('未取得连续一致的页面证据', result.note)
        for name, _ in ROWS:
            self.assertNotIn(name, result.note)
        # 待核验记录仍在时，下一轮不发任何输入。
        again = self.run_roam(BEFORE)
        self.assertEqual(again.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(self.driver.sent, [])

    def assertContinued(self, result):
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim', 'footprint_claim', CLOSE, ESC])
        self.assertEqual(result.verified_actions, 2)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)          # 足迹未到 100
        self.assertIn('初始 0，足迹 38', result.note)
        self.assertTrue(result.returned_home)
        self.assertFalse(self.journal.has_pending())

    def follow_gift(self):
        return ([OVERLAY_VIEW], [GIFT_TAKEN], [HOME_VIEW])

    # 卡面序列：两次未识别后 42 次漫游页，目标行仍在。
    def test_observed_sequence_target_row_still_present_keeps_one_pending(self):
        started = self.clock()
        result = self.run_roam(U, U, roam(38, ROWS))
        reads = self.screens.reads
        self.assertKeptOnePending(
            result, '漫游领取后复核 44 帧未确认到账（未识别页面 2 帧，目标行仍在 42 帧）',
            '核验条件不符，最后一帧漫游页为目标行仍在（足迹差额 +38，消失 0 行合计 +0）')
        self.assertGreater(reads, 44)
        self.assertGreater(self.clock() - started, 38)

    def test_total_deadline_during_wait_keeps_its_own_reason(self):
        self.gateway.deadline = self.clock() + 15
        result = self.run_roam(U, U, roam(38, ROWS))
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(result.note.startswith('总超时'))
        self.assertNotIn('漫游领取后复核', result.note)
        self.assertTrue(self.journal.has_pending())

    def test_unchanged_page_is_reported_as_unchanged(self):
        result = self.run_roam(U, U, BEFORE)
        self.assertKeptOnePending(result, '未识别页面 2 帧，漫游页与领取前相同 42 帧',
                                  '最后一帧漫游页为漫游页与领取前相同（足迹差额 +0）')

    # 一次消失多项：合计一致则继续，后续礼盒单独核验。
    def test_several_rows_vanish_at_once_with_matching_total_continues(self):
        result = self.run_roam(U, U, ALL_CLAIMED, follow=self.follow_gift())
        self.assertContinued(result)

    def test_several_rows_vanish_with_excess_total_stops(self):
        result = self.run_roam(U, U, roam(48, gifts=(40, 20), targets=()))
        self.assertKeptOnePending(result, '足迹增加超过已消失行合计 42 帧',
                                  '（足迹差额 +48，消失 3 行合计 +38）')

    # 4K 录像：可见 3 行全可领，合计 +120；点一次后 50 数到 240，看不到的行也领了，可见行里没有可领的了。
    SEEN = listed(50, (('任务甲', 20), ('任务乙', 20), ('任务丙', 80)))

    def after_all(self, total, **options):
        return listed(total, others=3, **options)

    def assertSwept(self, result, total, extra):
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim', 'footprint_claim', CLOSE, ESC])
        self.assertEqual((result.status, result.verified_actions), (ModuleStatus.COMPLETED, 2))
        self.assertIn(f'列表下方的任务也一起领了（足迹多 {extra}），初始 50，足迹 {total}，已达 100 档，礼盒已领 5/5', result.note)
        self.assertFalse(self.journal.has_pending())

    def follow_boxes(self, total):
        return ([OVERLAY_VIEW], [self.after_all(total, done=TIERS)], [HOME_VIEW])

    def test_one_click_also_takes_the_finished_rows_below_the_list(self):
        counting = [self.after_all(n) for n in (107, 137, 170, 207, 230)]     # 170 正好等于可见行合计
        result = self.run_roam(self.SEEN, U, *counting, self.after_all(240), follow=self.follow_boxes(240),
                               before=self.SEEN)
        self.assertSwept(result, 240, 70)

    def test_number_caught_halfway_is_never_the_result(self):
        # 两帧同为 200，不到 1.5 秒又继续加：等到真正停稳的 240。
        halfway = self.after_all(200)
        result = self.run_roam(U, halfway, halfway, self.after_all(240), follow=self.follow_boxes(240), before=self.SEEN)
        self.assertSwept(result, 240, 70)
        self.fresh()
        result = self.run_roam(U, cycle([halfway, halfway, self.after_all(240), self.after_all(240)]), before=self.SEEN)
        self.assertKeptOnePending(result, '足迹多于已消失行合计，等数字停稳 43 帧', '消失 3 行合计 +120）')

    def test_more_than_the_visible_rows_stays_strict(self):
        rows = self.SEEN.payload[1]
        new = ('任务丁', 20)
        cases = {
            '最下面一行不可领': (listed(50, rows, others=1), self.after_all(240), 'excess'),
            '有行没读清': (listed(50, rows, all_read=False), self.after_all(240), 'excess'),
            '多出的不是 10 的倍数': (self.SEEN, self.after_all(245), 'excess'),
            '还有可领的行': (self.SEEN, listed(240, (new,), others=2), 'excess'),
            '可见行没领完': (self.SEEN, listed(240, rows[2:], others=2), 'excess'),
            '目标行还在': (self.SEEN, listed(240, rows[:1], others=2), 'target'),
            '剩余行奖励变了': (self.SEEN, listed(240, (('任务丙', 60),), others=2), 'row_value'),
            '没点礼盒却打了勾': (self.SEEN, self.after_all(240, done=(60, 40, 20)), 'excess'),
            '档位和足迹不符': (self.SEEN, self.after_all(240, gifts=(60,)), 'tier'),
            '足迹没增加': (self.SEEN, self.after_all(50), 'not_increased'),
        }
        for label, (before, after, code) in cases.items():
            with self.subTest(label):
                self.fresh()
                self.assertEqual(receipt_evidence(before, after)[0], code)
                self.assertKeptOnePending(self.run_roam(U, after, before=before))

    def test_rows_below_are_also_taken_beyond_100_and_with_all_boxes(self):
        rows = self.SEEN.payload[1]
        for done, sent in (((80, 60, 40, 20), ['footprint_claim', CLOSE]), (TIERS, [])):
            with self.subTest(done=done):
                self.fresh()
                before = listed(150 if done == TIERS else 90, rows, done=done)
                total = before.payload[0] + 150
                follow = self.follow_boxes(total) if sent else ([HOME_VIEW],)
                result = self.run_roam(U, self.after_all(total, done=done), follow=follow, before=before)
                self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim', *sent, ESC])
                self.assertEqual(result.status, ModuleStatus.COMPLETED)
                self.assertIn('（足迹多 30）', result.note)
                self.assertFalse(self.journal.has_pending())

    def test_recheck_after_a_settled_total_names_the_moving_target(self):
        a, b = (page(ROAM, (Target('footprint_claim', (328, y)),), self.after_all(240).payload) for y in (342, 343))
        self.assertEqual(roam_module.recheck_reason(self.SEEN, [a, b]), '下一目标位置未连续两帧一致')

    # 足迹计数动画：中途读数不算，追平后两帧一致才继续；停在半途则说明原因。
    def test_footprint_animation_waits_until_total_matches(self):
        result = self.run_roam(U, roam(12, targets=()), U, roam(25, targets=()), roam(25, targets=()),
                               ALL_CLAIMED, follow=self.follow_gift())
        self.assertContinued(result)

    def test_footprint_stuck_midway_is_counting_not_arrival(self):
        result = self.run_roam(U, U, roam(25, targets=()))
        self.assertKeptOnePending(result, '足迹增加未达已消失行合计，可能仍在计数动画 42 帧',
                                  '（足迹差额 +25，消失 3 行合计 +38）')

    def test_single_row_claim_only_removes_target(self):
        one = roam(20, (B, C))
        self.assertEqual(receipt_evidence(BEFORE, one)[0], ARRIVED)
        self.assertEqual(receipt_evidence(BEFORE, roam(20, (A, C)))[0], 'target')
        self.assertEqual(receipt_evidence(BEFORE, roam(20, ((A[0], 30), B, C)))[0], 'row_value')
        self.assertEqual(receipt_evidence(BEFORE, roam(0, (B, C)))[0], 'not_increased')

    # 档位变化：新亮起的档位合法；未领就打勾或档位与足迹不符均不合法。
    def test_tier_changes(self):
        self.assertEqual(receipt_evidence(BEFORE, ALL_CLAIMED)[0], ARRIVED)
        for bad in (roam(38, gifts=(), done=(20,)), roam(38, gifts=(40, 20)), roam(38, gifts=())):
            with self.subTest(bad=bad.payload):
                self.assertEqual(receipt_evidence(BEFORE, bad)[0], 'tier')
                self.assertFalse(RoamModule.verified(BEFORE, bad))
        result = self.run_roam(U, U, roam(38, gifts=(), done=(20,)))
        self.assertKeptOnePending(result, '礼盒档位状态不合法 42 帧')

    # #106：上一笔到账核验与下一次点击分开。下一目标位置只差 ≤2 像素时，回执照常确认；
    # 下一次点击仍须从新画面完全一致地重新取得目标，取不到就停下，不重发上一笔。
    def at(self, x, y, total=20, rows=(B, C), key='roam_claim'):
        return roam(total, rows, targets=(Target(key, (x, y)),))

    def fresh(self):
        """每个子用例一套新的记录目录与网关，前一例留下的待核验记录不影响下一例。"""
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.daily_flow.actions import ActionGateway
        from src.daily_flow.journal import ActionJournal
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.journal = ActionJournal(root / 'action.json', root / 'estate.txt')
        self.gateway = ActionGateway(self.task, self.journal)
        self.gateway.clock = self.clock

    def assertReceiptThenStopped(self, result, reason='下一目标位置未连续两帧一致'):
        # 不重发上一笔、不点下一项；画面稳定时可按 Esc 安全返回。
        self.assertEqual(self.driver.sent[:2], ['roam_entry', 'roam_claim'])
        self.assertEqual(set(self.driver.sent[2:]) - {ESC}, set())
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertEqual(result.verified_actions, 1)
        self.assertFalse(self.journal.has_pending())
        self.assertIn(f'上一笔领取已核验；{reason}，未继续点击', result.note)

    def test_one_pixel_jitter_confirms_receipt_but_never_clicks_unstable_next_target(self):
        for first, second in (((1542, 364), (1542, 365)), ((1542, 365), (1542, 364))):  # 含镜像
            with self.subTest(first=first):
                self.fresh()
                result = self.run_roam(U, U, cycle([self.at(*first), self.at(*second)]))
                self.assertReceiptThenStopped(result)

    def test_same_coordinates_control_confirms_without_extra_recheck(self):
        same = getattr(roam_module, 'receipt_same', None)
        self.assertIsNotNone(same)
        self.assertTrue(same(self.at(1542, 364), self.at(1542, 364)))
        result = self.run_roam(U, U, self.at(1542, 364), follow=([roam(30, (C,))], [ALL_CLAIMED]) + self.follow_gift())
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim', 'roam_claim', 'roam_claim',
                                            'footprint_claim', CLOSE, ESC])
        self.assertEqual(result.verified_actions, 4)
        self.assertFalse(self.journal.has_pending())

    def test_jitter_then_settled_next_click_uses_fresh_point(self):
        points = []
        result = self.run_roam(U, U, self.at(1542, 364), self.at(1542, 365), self.at(1542, 366),
                               self.at(1542, 366), follow=([roam(30, (C,))], [ALL_CLAIMED]) + self.follow_gift(),
                               record=points)
        self.assertEqual(self.driver.sent, ['roam_entry', 'roam_claim', 'roam_claim', 'roam_claim',
                                            'footprint_claim', CLOSE, ESC])
        self.assertEqual(result.verified_actions, 4)
        # 回执两帧为 364/365；第二次点击用的是其后两帧完全一致的新坐标 366，不沿用旧点位。
        self.assertEqual(points[1], ('roam_claim', (1542, 366)))
        self.assertFalse(self.journal.has_pending())

    def test_reading_changed_after_jitter_receipt_stops_next_click(self):
        # 回执后重新取点时读数变了（例如后续任务奖励不同）：不按新读数点击，停下。
        changed = self.at(1542, 364, rows=(B, ('任务丙', 9)))
        result = self.run_roam(U, U, self.at(1542, 364), self.at(1542, 365), changed, changed)
        self.assertReceiptThenStopped(result, '读数不再符合到账条件（剩余行奖励读数变化）')

    # 重新取点失败时按看到的画面分类说明（#106 审查）。
    def test_recheck_after_jitter_reports_what_it_saw(self):
        extra = self.at(1542, 364, rows=(B, C, ('任务丁', 10)))
        for label, frames, reason in (
                ('回到领取前', (self.at(1542, 364), self.at(1542, 365), BEFORE), '画面回到领取前读数'),
                ('读数交替', (self.at(1542, 364), self.at(1542, 365), cycle([self.at(1542, 364), extra])),
                 '读数变化，未连续两帧一致'),
                ('位置交替', (cycle([self.at(1542, 364), self.at(1542, 365)]),), '下一目标位置未连续两帧一致'),
                ('持续未识别', (self.at(1542, 364), self.at(1542, 365), U),
                 '未取得两帧完全一致且符合到账条件的新画面')):
            with self.subTest(label=label):
                self.fresh()
                result = self.run_roam(U, U, *frames)
                self.assertReceiptThenStopped(result, reason)

    def test_jitter_boundary_is_two_pixels_each_axis(self):
        same = getattr(roam_module, 'receipt_same', None)
        self.assertIsNotNone(same)
        base = self.at(1542, 364)
        for x, y, ok in ((1542, 366, True), (1542, 362, True), (1544, 364, True), (1540, 366, True),
                         (1542, 367, False), (1542, 361, False), (1545, 364, False), (1539, 364, False)):
            with self.subTest(point=(x, y)):
                self.assertEqual(same(base, self.at(x, y)), ok)
                self.assertEqual(same(self.at(x, y), base), ok)
        result = self.run_roam(U, U, cycle([self.at(1542, 364), self.at(1542, 366)]))
        self.assertReceiptThenStopped(result)
        self.fresh()
        result = self.run_roam(U, U, cycle([self.at(1542, 364), self.at(1542, 367)]))
        self.assertKeptOnePending(result, '符合到账条件 42 帧',
                                  '已符合到账条件但画面不稳定，相邻新帧目标位置不一致 41 次')

    def test_jitter_never_confirms_without_receipt_evidence(self):
        cases = {
            '目标行仍在': (self.at(1542, 364, 20, ROWS), self.at(1542, 365, 20, ROWS)),
            '合计不符': (self.at(1542, 364, 15), self.at(1542, 365, 15)),
            '礼盒档位异常': (page(ROAM, (Target('roam_claim', (1542, 364)),), (20, (B, C), (), ())),
                       page(ROAM, (Target('roam_claim', (1542, 365)),), (20, (B, C), (), ()))),
            '后续任务变化': (self.at(1542, 364), self.at(1542, 365, rows=(B, ('任务丙', 9)))),
            '后续任务增减': (self.at(1542, 364), self.at(1542, 365, rows=(B, C, ('任务丁', 10)))),
            '目标类型改变': (self.at(1542, 364), self.at(1542, 365, key='footprint_claim')),
            '明显跳位': (self.at(1542, 364), self.at(1542, 451)),
        }
        for label, (first, second) in cases.items():
            with self.subTest(label=label):
                self.fresh()
                result = self.run_roam(U, U, cycle([first, second]))
                self.assertKeptOnePending(result)
        # 单帧闪现：符合条件的帧之间夹着其他读数，不算连续两帧。
        self.fresh()
        result = self.run_roam(U, U, cycle([self.at(1542, 364), roam(25, targets=()),
                                            self.at(1542, 365), roam(25, targets=())]))
        self.assertKeptOnePending(result, '已符合到账条件但未连续两帧出现')

    def test_receipt_same_is_roam_only_and_keeps_full_branch_separate(self):
        same = getattr(roam_module, 'receipt_same', None)
        self.assertIsNotNone(same)
        menu_a = page(MENU, (Target('roam_entry', (559, 481)),))
        menu_b = page(MENU, (Target('roam_entry', (559, 482)),))
        self.assertFalse(same(menu_a, menu_b))
        self.assertFalse(same(self.at(1542, 364), roam(20, (B, C), targets=())))
        from src.daily import Item, READY, TODO
        rows = (('任务甲', 30), ('任务乙', 30))
        items = tuple(Item(n, '1/1 · 足迹 +30', '领取', READY) for n, _ in rows)
        before = page(ROAM, (CLAIM,), (100, rows, (), TIERS, items))
        stale = page(ROAM, (Target('roam_claim', (1542, 365)),), (100, rows, (), TIERS, items))
        self.assertTrue(same(before, stale))                 # 只看位置时两帧相同
        self.assertEqual(receipt_evidence(before, stale)[0], 'unchanged')   # 到账仍由满档分支判定

    def test_arrival_with_flickering_new_row_is_unstable_reading(self):
        extra = roam(20, (B, C, ('任务丁', 10)))
        result = self.run_roam(U, U, cycle([roam(20, (B, C)), extra]))
        self.assertKeptOnePending(result, '相邻新帧读数不一致 41 次')

    def test_isolated_arrival_frames_are_unstable(self):
        result = self.run_roam(U, U, cycle([ALL_CLAIMED, roam(25, targets=())]))
        self.assertKeptOnePending(result, '符合到账条件 21 帧', '足迹增加未达已消失行合计，可能仍在计数动画 21 帧',
                                  '已符合到账条件但未连续两帧出现，画面不稳定')

    def test_brief_arrival_then_two_equal_frames_still_confirms(self):
        result = self.run_roam(U, ALL_CLAIMED, roam(25, targets=()), ALL_CLAIMED, ALL_CLAIMED,
                               follow=self.follow_gift())
        self.assertContinued(result)

    # 礼盒领取后的复核也说明原因，弹层只按一次关闭。
    def test_gift_still_ready_after_overlay_keeps_pending(self):
        before = roam(38, gifts=(20,))
        self.screens = SlowScreens(self.clock, ([before], [OVERLAY_VIEW], [before]))
        self.driver = Driver(self.screens, self.task)
        with WindowLeaseManager().acquire() as lease:
            result = RoamModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)
        self.assertEqual(self.driver.sent, ['footprint_claim', CLOSE])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())
        self.assertIn('漫游领取后弹层已关闭（关闭前复核 2 帧：奖励弹层 2 帧）；'
                      '关闭后复核 44 帧未确认到账（漫游页与领取前相同 44 帧）：核验条件不符', result.note)

    def run_gift(self, *after):
        before = roam(38, gifts=(20,))
        self.screens = SlowScreens(self.clock, ([before], after if isinstance(after[-1], cycle) else list(after)))
        self.driver = Driver(self.screens, self.task)
        with WindowLeaseManager().acquire() as lease:
            return RoamModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)

    # 弹层闪烁、从未连续两帧一致：说明弹层阶段不稳定，不按关闭，不归为漫游页条件不符。
    def test_flickering_gift_overlay_is_reported_as_overlay_stage(self):
        result = self.run_gift(U, cycle([OVERLAY_VIEW, U]))
        self.assertEqual(self.driver.sent, ['footprint_claim'])
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(self.journal.has_pending())
        self.assertIn('漫游领取后复核 44 帧未确认到账（未识别页面 22 帧，奖励弹层 22 帧）'
                      '：领取弹层未稳定，未连续两帧一致或缺少关闭按钮，未关闭', result.note)
        self.assertNotIn('未见可识别的漫游页', result.note)
        self.assertNotIn('弹层已关闭', result.note)

    # 行领取不接受弹层：同样的闪烁仍按条件不符说明。
    def test_overlay_during_row_claim_is_not_overlay_stage(self):
        result = self.run_roam(U, cycle([OVERLAY_VIEW, U]))
        self.assertKeptOnePending(result, '：核验条件不符，未见可识别的漫游页')
        self.assertNotIn('领取弹层未稳定', result.note)

    # 足迹必须增加：奖励合计为零或负数的行不能抵消足迹不变或减少（基线 verified 的 total < new_total）。
    def test_footprint_must_increase_even_if_removed_sum_is_not_positive(self):
        cases = (((30, (('a', -10),), (20,), ()), (20, (), (20,), ())),
                 ((30, (('a', 5), ('b', -15)), (20,), ()), (20, (), (20,), ())),
                 ((30, (('a', 0),), (20,), ()), (30, (), (20,), ())))
        for before, after in cases:
            with self.subTest(before=before):
                b, a = page(ROAM, (), before), page(ROAM, (), after)
                self.assertFalse(RoamModule.verified(b, a))
                self.assertEqual(receipt_evidence(b, a)[0], 'not_increased')

    # 详细原因按异常类型识别；类型与原文都固定，防止改文字后悄悄退回笼统说明。
    def test_unstable_evidence_type_and_text_are_pinned(self):
        from src.daily_flow.modules import reward_cycle
        unstable = getattr(reward_cycle, 'UnstableEvidence', None)
        self.assertIsNotNone(unstable)
        self.assertTrue(issubclass(unstable, reward_cycle.FlowError))
        result = self.run_roam(U)
        self.assertIn('漫游领取后复核 44 帧未确认到账（未识别页面 44 帧）', result.note)
        from src.daily_flow.modules.mail import MailModule
        self.screens = SlowScreens(self.clock, ([HOME_VIEW],))
        self.driver = Driver(self.screens, self.task)
        self.journal.path.unlink()
        with WindowLeaseManager().acquire() as lease:
            other = MailModule(Profile(execution_scope=PC)).execute(
                self.task, lease, self.gateway, self.driver, self.screens)
        # 未传入 watch 的模块（此处为邮件）仍是原文。
        self.assertTrue(other.note.startswith('未取得连续一致的页面证据，'))

    # 足迹已满的独立分支保留：足迹不变时只认列表变化。
    def test_full_footprint_branch_is_separate(self):
        from src.daily import Item, READY, TODO
        rows = (('任务甲', 30), ('任务乙', 30))
        items = tuple(Item(n, '1/1 · 足迹 +30', '领取', READY) for n, _ in rows)
        other = Item('未完成丙', '0/1 · 足迹 +20', '前往', TODO)
        before = page(ROAM, (CLAIM,), (100, rows, (), TIERS, items + (other,)))
        after = page(ROAM, (CLAIM,), (100, rows[1:], (), TIERS, items[1:] + (other,)))
        self.assertEqual(receipt_evidence(before, after)[0], ARRIVED)
        stale = page(ROAM, (), (100, (), (), TIERS, ()))
        self.assertEqual(receipt_evidence(before, stale)[0], 'full')
        self.assertEqual(receipt_evidence(before, before)[0], 'unchanged')

    def test_page_presence_or_growth_alone_is_not_arrival(self):
        for view, code in ((U, 'unknown'), (OVERLAY_VIEW, 'overlay'), (HOME_VIEW, 'other'),
                           (page(ROAM, (), (38,)), 'format'), (roam(38, ROWS), 'target')):
            with self.subTest(code=code):
                self.assertEqual(receipt_evidence(BEFORE, view)[0], code)
                self.assertFalse(RoamModule.verified(BEFORE, view))

    def test_watch_counts_only_codes_and_differences(self):
        watch_type = getattr(roam_module, 'ReceiptWatch', None)
        self.assertIsNotNone(watch_type)
        watch = watch_type(BEFORE)
        for view in (U, Snapshot(OVERLAY), roam(12, targets=()), ALL_CLAIMED, ALL_CLAIMED):
            watch.see(view)
        self.assertEqual(watch.counts, {'unknown': 1, 'overlay': 1, 'counting': 1, ARRIVED: 2})
        self.assertEqual(watch.unstable, 0)
        # 中间隔着未符合条件的帧，前后两帧不算相邻，不计为画面不一致。
        watch = watch_type(BEFORE)
        for view in (roam(20, (B, C)), U, roam(20, (B, C), targets=(Target('roam_claim', (1542, 370)),))):
            watch.see(view)
        self.assertEqual(watch.unstable, 0)
        self.assertIn('已符合到账条件但未连续两帧出现', watch.reason())


if __name__ == '__main__':
    unittest.main()
