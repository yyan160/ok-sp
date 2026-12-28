import unittest
from dataclasses import replace
from types import SimpleNamespace

from src.estate import View, HOME, CITY, MENU, ESTATE, EMPTY
from src.estate_run import EstateRun, ESC, BONUS, INCOME, button


class EstateRunTests(unittest.TestCase):
    def setUp(self):
        self.runflow = EstateRun(0)
        self.time = 0
        self.keys = []
        self.start = View(ESTATE, (33, 0), (1, 0), (90, 40), True, None, (10, 30), 1, False, True)
        self.mid = replace(self.start, balance=(100, 70), milestone=(80, None), red=True, milestone_ready=False)
        self.paid = replace(self.mid, balance=(133, 70), amount=(0, 0), available=False, cooldown=298)
        self.show(View(HOME), View(), View(MENU), View(CITY))
        self.assertEqual(self.keys, [ESC, CITY, '地产'])

    def show(self, *pages):
        for page in pages:
            for _ in range(2):
                self.time += .2
                key = self.runflow.tick(page, self.time)
                if key:
                    self.runflow.dispatched(key, self.time)
                    self.keys.append(key)

    def back(self):
        self.show(View(CITY), View(), View(MENU), View(HOME))
        self.assertTrue(self.runflow.home)
        self.assertEqual(self.keys[-3:], [ESC]*3)

    def test_both_rewards_and_return(self):
        self.show(self.start, self.start, View(), self.mid, self.mid, View(), self.paid)
        self.back()
        self.assertEqual(self.keys[3:-3], [BONUS, INCOME])
        self.assertIn('增量与收益一致', self.runflow.report())

    def test_live_start_inside_menu_and_stop_on_uncertainty(self):
        self.runflow = EstateRun(self.time, stop_uncertain=True)
        self.keys.clear()
        self.show(View(MENU), View(CITY), self.start, View(), self.start)
        self.time += 11
        self.show(self.start, self.mid, self.paid)
        self.assertTrue(self.runflow.finished)
        self.assertEqual(self.keys, [CITY, '地产', BONUS])
        self.assertIn('结果不明', self.runflow.report('所选窗口'))

    def test_skip_and_income_only(self):
        self.show(self.paid)
        self.back()
        self.assertEqual(len(self.keys), 6)
        self.setUp()
        self.show(self.mid, self.paid)
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])

    def test_missing_stage_is_reread_before_giving_up(self):
        blind = replace(self.mid, stage=None)
        self.show(blind, self.mid, self.paid)
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])
        self.setUp()
        self.show(blind, blind, blind, blind)
        self.back()
        self.assertEqual(self.keys[3:-3], [])
        self.assertIn('未读到阶段', self.runflow.report())

    def test_uncertain_never_retries(self):
        for first, wrong, key in [(self.start, replace(self.mid, balance=(100, 40)), BONUS),
                                  (self.mid, replace(self.paid, amount=(0, None)), INCOME)]:
            self.setUp()
            self.show(first, first, wrong, wrong, wrong)
            self.time += 11
            self.show(wrong)
            self.back()
            self.assertEqual(self.keys[3:-3], [key])
            self.assertIn('结果不明', self.runflow.report())

    def test_next_milestone_ready_right_after_claim(self):
        """2026-12-23 实机：领完余额到账，下一个里程碑立刻可领，普通收益同时自然增长。"""
        first = View(ESTATE, (96638, 5468), (106, 6), (74083, 17628), True, None, (20000, 150), 6, True, True)
        second = replace(first, amount=(96639, 5468), balance=(94083, 17628), milestone=(50000, 30000))
        third = replace(second, balance=(144083, 47628), milestone=(60000, 40000), milestone_ready=False)
        self.show(first, first, second, second, third, third)
        self.assertEqual(self.keys[3:6], [BONUS, BONUS, INCOME])

    def test_next_milestone_has_same_reward(self):
        """2026-12-23 实机：领到 50,000 / 30,000 后，下一个未达成的里程碑预览仍是 50,000 / 30,000。"""
        first = View(ESTATE, (98228, 5558), (106, 6), (93993, 17628), True, None, (50000, 30000), 6, True, True)
        paid = replace(first, amount=(98229, 5558), balance=(143993, 47628), milestone_ready=False)
        self.show(first, first, paid, paid)
        self.assertEqual(self.keys[3:5], [BONUS, INCOME])
        self.setUp()
        self.show(first, first, replace(paid, balance=first.balance), replace(paid, balance=first.balance))
        self.assertEqual(self.keys[3:], [BONUS])

    def test_milestone_during_cooldown(self):
        first = replace(self.start, available=False, cooldown=150, amount=(0, 0))
        after = replace(self.mid, available=False, cooldown=149, amount=(0, 0))
        self.show(first, after)
        self.back()
        self.assertEqual(self.keys[3:-3], [BONUS])
        self.assertIn('直接跳过', self.runflow.report())

    def test_one_extra_requires_other_column_and_decreasing_cooldown(self):
        self.runflow.stop_uncertain = True
        start = replace(self.mid, amount=(51, 12), rate=(5, 1))
        paid = replace(self.paid, balance=(152, 82), rate=start.rate)
        self.show(start, paid)
        self.assertEqual(self.runflow.pending, INCOME)
        for balance in [(150, 82), (153, 82), (152, 83), (152, None)]:
            self.show(replace(paid, balance=balance), replace(paid, balance=balance, cooldown=297))
            self.assertEqual(self.runflow.pending, INCOME)
        self.show(paid, replace(paid, cooldown=297))
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])
        self.assertIn('一栏多 1', self.runflow.report())

    def test_accrual_tolerance_depends_on_elapsed_time_short_vs_long(self):
        # 短间隔（0.8s）：同速率 (103, 6)，基础整跳 (1, 0)，拒绝 (20, 6)/(5, 4)/(2, 1)，
        # 且首次清零后即使继续等待冷却递减，settled_at 已锁定，仍不可放大容差。
        start = replace(self.mid, amount=(2370, 138), rate=(103, 6), balance=(152987, 43332), stage=6)
        base_paid = replace(self.paid, rate=start.rate, stage=6)
        for accepted in ((155359, 43470), (155358, 43471)):
            with self.subTest(short_accept=accepted):
                self.setUp()
                self.runflow.stop_uncertain = True
                self.show(start)
                submit_at = self.time
                # 提交后 0.8s 首次看到清零冷却帧（先喂 0.8s，不提前喂 paid）
                self.time = submit_at + 0.8
                self.assertIsNone(self.runflow.tick(replace(base_paid, balance=(155377, 43476), cooldown=298), self.time))
                self.assertEqual(self.runflow.settled_at, submit_at + 0.8)
                for bad in ((155377, 43476), (155362, 43474), (155359, 43471)):
                    self.show(replace(base_paid, balance=bad, cooldown=298),
                              replace(base_paid, balance=bad, cooldown=297))
                    self.assertEqual(self.runflow.pending, INCOME)
                # 即使再等 4 秒冷却继续递减，settled_at 已冻结在 0.8s，异常 +20/+6 依然待核验。
                self.time += 4.0
                self.assertIsNone(self.runflow.tick(replace(base_paid, balance=(155377, 43476), cooldown=293), self.time))
                self.assertIsNone(self.runflow.tick(replace(base_paid, balance=(155377, 43476), cooldown=292), self.time + 0.2))
                self.assertEqual(self.runflow.pending, INCOME)
                self.time += 0.2
                self.show(replace(base_paid, balance=accepted, cooldown=292),
                          replace(base_paid, balance=accepted, cooldown=291))
                self.back()
                self.assertEqual(self.keys[3:-3], [INCOME])

        # 长间隔（5.0s）：同速率 (103, 6)，基础整跳 (8, 0)，接受 (8, 1)/(9, 0)，拒绝 (10, 0)/(8, 2)/(20, 6)。
        for accepted, expected_note in (((155365, 43471), '结算前新增 8 / 1'),
                                        ((155366, 43470), '结算前新增 9 / 0')):
            with self.subTest(long_accept=accepted):
                self.setUp()
                self.runflow.stop_uncertain = True
                self.show(start)
                submit_at = self.time
                self.time = submit_at + 5.0
                self.assertIsNone(self.runflow.tick(replace(base_paid, balance=(155367, 43470), cooldown=298), self.time))
                self.assertEqual(self.runflow.settled_at, submit_at + 5.0)
                for bad in ((155367, 43470), (155365, 43472), (155377, 43476)):
                    self.show(replace(base_paid, balance=bad, cooldown=298),
                              replace(base_paid, balance=bad, cooldown=297))
                    self.assertEqual(self.runflow.pending, INCOME)
                self.show(replace(base_paid, balance=accepted, cooldown=297),
                          replace(base_paid, balance=accepted, cooldown=296))
                self.back()
                self.assertEqual(self.keys[3:-3], [INCOME])
                self.assertIn(expected_note, self.runflow.report())

    def test_confirmed_high_rate_real_sample_respects_elapsed_time(self):
        # 实机高倍率样本：rate=(540, 10), amount=(6293, 548), 增量多 (9, 0)。
        before = replace(self.mid, amount=(6293, 548), balance=(90850, 112146), rate=(540, 10))
        after = replace(before, amount=(0, 0), available=False, balance=(97152, 112694), cooldown=298)
        # 0.4s：整跳为 (3, 0)，多 9 应保留待核验。
        self.runflow.stop_uncertain = True
        self.show(before)
        submit_at = self.time
        self.time = submit_at + 0.4
        self.assertIsNone(self.runflow.tick(after, self.time))
        self.show(after, replace(after, cooldown=297))
        self.assertEqual(self.runflow.pending, INCOME)

        # 1.0s：整跳为 (9, 0)，多 (9, 0) 精确命中并核验。
        self.setUp()
        self.runflow.stop_uncertain = True
        self.show(before)
        submit_at = self.time
        self.time = submit_at + 1.0
        self.assertIsNone(self.runflow.tick(after, self.time))
        self.show(after, replace(after, cooldown=297))
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])
        self.assertIn('结算前新增 9 / 0', self.runflow.report())

    def test_accrual_uses_dispatch_time_not_selection_time(self):
        # 1) 缺少 dispatched() 回执时，不允许走非精确核验（精确到账仍可正常核验）。
        start = replace(self.mid, amount=(51, 12), rate=(5, 1))
        extra_paid = replace(self.paid, balance=(152, 82), rate=start.rate)
        exact_paid = replace(self.paid, balance=(151, 82), rate=start.rate)
        self.runflow.stop_uncertain = True
        self.time += .2
        self.assertIsNone(self.runflow.tick(start, self.time))
        self.time += .2
        self.assertEqual(self.runflow.tick(start, self.time), INCOME)
        self.assertIsNone(self.runflow.pending_since)
        self.show(extra_paid, replace(extra_paid, cooldown=297))
        self.assertEqual(self.runflow.pending, INCOME)
        self.assertIsNone(self.runflow.settled_at)
        self.show(exact_paid, replace(exact_paid, cooldown=297))
        self.back()
        self.assertIn('增量与收益一致', self.runflow.report())

        # 2) Xicheng-Z 复现：仅改变点击前延迟（0.0s vs 4.8s），点击后同样 0.2s 首次清零，
        #    extra=(8, 1) 在两种情况下都必须拒绝；且继续等待 3.0s 仍因 settled_at 锁定而拒绝。
        high_start = replace(self.mid, amount=(2370, 138), rate=(103, 6), balance=(152987, 43332), stage=6)
        high_paid = replace(self.paid, balance=(155365, 43471), rate=high_start.rate, stage=6)
        for pre_delay in (0.0, 4.8):
            with self.subTest(pre_delay=pre_delay):
                self.setUp()
                self.runflow.stop_uncertain = True
                self.time += .2
                self.assertIsNone(self.runflow.tick(high_start, self.time))
                self.time += .2
                self.assertEqual(self.runflow.tick(high_start, self.time), INCOME)
                self.assertIsNone(self.runflow.pending_since)
                dispatch_at = self.time + pre_delay
                self.runflow.dispatched(INCOME, dispatch_at)
                self.assertEqual(self.runflow.pending_since, dispatch_at)
                self.time = dispatch_at + 0.2
                self.assertIsNone(self.runflow.tick(high_paid, self.time))
                self.assertEqual(self.runflow.settled_at, dispatch_at + 0.2)
                self.show(high_paid, replace(high_paid, cooldown=297))
                self.assertEqual(self.runflow.pending, INCOME)
                self.time += 3.0
                self.assertIsNone(self.runflow.tick(replace(high_paid, cooldown=294), self.time))
                self.assertIsNone(self.runflow.tick(replace(high_paid, cooldown=293), self.time + 0.2))
                self.assertEqual(self.runflow.pending, INCOME)

        # 3) 派发后真实经过 5.0s（点击前 2.0s），extra=(8, 1) 可按实际 5.0s 核验通过。
        self.setUp()
        self.runflow.stop_uncertain = True
        self.time += .2
        self.assertIsNone(self.runflow.tick(high_start, self.time))
        self.time += .2
        self.assertEqual(self.runflow.tick(high_start, self.time), INCOME)
        self.keys.append(INCOME)
        dispatch_at = self.time + 2.0
        self.runflow.dispatched(INCOME, dispatch_at)
        self.time = dispatch_at + 5.0
        self.assertIsNone(self.runflow.tick(high_paid, self.time))
        self.assertEqual(self.runflow.settled_at, dispatch_at + 5.0)
        self.show(high_paid, replace(high_paid, cooldown=297))
        self.back()
        self.assertEqual(self.keys[3:-3], [INCOME])
        self.assertIn('结算前新增 8 / 1', self.runflow.report())

    def test_status_only_income_accepts_real_nine_difference_and_balance_ocr_drop(self):
        self.runflow.income_status_only = True
        self.runflow.cooldown_only = True
        before = replace(self.mid, amount=(6293,548), balance=(90850,112146), rate=(540,10))
        after = replace(before, amount=(0,0), available=False, balance=(97152,112694), cooldown=297)
        self.show(before, View())
        self.assertEqual(self.runflow.pending,INCOME)
        self.assertIsNone(self.runflow.tick(after,self.time+.2))
        self.assertEqual(self.runflow.pending,INCOME)
        self.assertEqual(self.runflow.tick(replace(after,balance=EMPTY,cooldown=296),self.time+.4),ESC)
        self.keys.append(ESC)
        self.back()
        self.assertEqual(self.keys.count(INCOME),1)
        self.assertIn('已进入冷却',self.runflow.report())
        self.assertIn('未核对实际到账金额', self.runflow.report())

    def test_income_cooldown_ignores_growing_or_missing_amount(self):
        for first, second in [((0, 0), (2, 0)), ((2, 0), (7, 0)), (EMPTY, (None, 5))]:
            self.setUp()
            self.runflow.income_status_only = True
            self.runflow.cooldown_only = True
            self.show(replace(self.mid, amount=(416284, 3054)))
            self.assertIsNone(self.runflow.tick(replace(self.paid, amount=first, cooldown=299), self.time+.8))
            self.assertEqual(self.runflow.pending, INCOME)
            self.assertEqual(self.runflow.tick(replace(self.paid, amount=second, cooldown=298), self.time+1.6), ESC)
            self.assertIsNone(self.runflow.pending)
            self.assertEqual(self.keys.count(INCOME), 1)

    def test_status_only_still_needs_same_estate_and_new_cooldown(self):
        for wrong in (replace(self.paid, cooldown=None), replace(self.paid, cooldown=0),
                      replace(self.paid, stage=2), replace(self.paid, available=True)):
            self.setUp()
            self.runflow.income_status_only = True
            self.show(self.mid, wrong, wrong)
            self.assertEqual(self.runflow.pending,INCOME)
            self.assertEqual(self.keys.count(INCOME),1)

    def test_status_only_confirms_real_400_regrowth_after_clear_and_slow_ocr(self):
        """#400 实录复现：0/8,462 (300) -> 0/0 (299) -> 2/0 (298) 应在复核帧确认已到账，不误判待核验。"""
        before = View(ESTATE, (192558, 8462), (144, 24), (720, 399950), True, None, (50000, 30000), 6, False, False)
        f1_half = replace(before, amount=(0, 8462), balance=(193282, 399950), available=False, cooldown=300)
        f2_zero = replace(before, amount=(0, 0), balance=(193282, 408412), available=False, cooldown=299)
        f3_grow = replace(before, amount=(2, 0), balance=(193282, 408412), available=False, cooldown=298)
        f4_grow = replace(before, amount=(3, 0), balance=(193282, 408412), available=False, cooldown=297)

        # 场景 A：2026-12-26 实录帧序列（单帧 0/0 尚不确认，下一帧 2/0 + 冷却 298 才确认）
        self.setUp()
        self.runflow.income_status_only = True
        self.show(before)
        self.assertEqual(self.runflow.pending, INCOME)
        self.time += 1.0
        self.assertIsNone(self.runflow.tick(f1_half, self.time))
        self.assertEqual(self.runflow.pending, INCOME)
        self.time += 0.9
        self.assertIsNone(self.runflow.tick(f2_zero, self.time))  # 单帧清零绝不直接判定到账
        self.assertEqual(self.runflow.pending, INCOME)
        self.time += 0.8
        self.assertEqual(self.runflow.tick(f3_grow, self.time), ESC)
        self.keys.append(ESC)
        self.assertIsNone(self.runflow.pending)
        self.back()
        self.assertEqual(self.keys.count(INCOME), 1)
        self.assertIn('复核帧自然增长至 2 / 0', self.runflow.report())

        # 场景 B：慢 OCR 跳过完整 (0, 0)，但左栏于 f1 清零、右栏于 f3 清零，再经 f4 复核确认
        self.setUp()
        self.runflow.income_status_only = True
        self.show(before)
        self.time += 1.0
        self.assertIsNone(self.runflow.tick(f1_half, self.time))
        self.time += 1.2
        self.assertIsNone(self.runflow.tick(f3_grow, self.time))  # 右栏首次清零，仅一帧不确认
        self.assertEqual(self.runflow.pending, INCOME)
        self.time += 0.8
        self.assertEqual(self.runflow.tick(f4_grow, self.time), ESC)
        self.keys.append(ESC)
        self.assertIsNone(self.runflow.pending)
        self.back()
        self.assertEqual(self.keys.count(INCOME), 1)

    def test_status_only_regrowth_at_356_and_12_per_minute(self):
        from src.estate_run import _post_clear_regrowth_ok
        before = replace(self.mid, amount=(12000, 400), rate=(356, 12))
        zero = replace(before, amount=(0, 0), available=False, cooldown=299)
        later = replace(zero, amount=(222, 6), cooldown=259)
        # 04:19 是清零后约 40 秒的读数。核验期内先看到清零和第一笔增长就已确认。
        self.assertTrue(_post_clear_regrowth_ok(before, zero, later, (1, 1), 1, 41))
        self.runflow.income_status_only = True
        self.show(before)
        self.assertIsNone(self.runflow.tick(zero, self.time + 1))
        self.assertEqual(self.runflow.tick(replace(zero, amount=(6, 0), cooldown=298), self.time + 2), ESC)
        self.assertIsNone(self.runflow.pending)

    def test_late_counter_does_not_replace_the_claim_check(self):
        self.runflow.income_status_only = self.runflow.stop_uncertain = True
        before = replace(self.mid, amount=(12000, 400), rate=(356, 12))
        self.show(before)
        zero = replace(before, amount=(0, 0), available=False, cooldown=299)
        self.runflow.tick(zero, self.time + 1)
        self.runflow.tick(replace(zero, amount=(222, 6), cooldown=259), self.time + 41)
        self.assertTrue(self.runflow.finished)
        self.assertEqual(self.runflow.pending, INCOME)

    def test_status_only_rejects_cooldown_only_single_zero_and_abnormal_regrowth(self):
        """#400 反例：不能只凭冷却、不能只凭单帧清零、不能接受超速率跳涨或未清零回弹，且绝不重试领取。"""
        before = View(ESTATE, (192558, 8462), (144, 24), (720, 399950), True, None, (50000, 30000), 6, False, False)
        zero = replace(before, amount=(0, 0), available=False, cooldown=299)
        cases = (
            ('仅进入冷却但收益未清零', [
                (0.9, replace(before, amount=(192558, 8462), available=False, cooldown=299)),
                (0.8, replace(before, amount=(192560, 8462), available=False, cooldown=298)),
                (0.8, replace(before, amount=(192562, 8462), available=False, cooldown=297)),
            ]),
            ('仅单栏清零右栏未清', [
                (0.9, replace(before, amount=(0, 8462), available=False, cooldown=299)),
                (0.8, replace(before, amount=(2, 8462), available=False, cooldown=298)),
                (0.8, replace(before, amount=(3, 8462), available=False, cooldown=297)),
            ]),
            ('单帧清零后回弹未领', [
                (0.9, zero),
                (0.8, replace(before, amount=(192558, 8462), available=False, cooldown=298)),
                (0.8, replace(before, amount=(192560, 8462), available=False, cooldown=297)),
            ]),
            ('单帧清零后出现可领取反例再出现冷却', [
                (0.9, zero),
                (0.8, replace(before, amount=(192558, 8462), available=True, cooldown=None)),
                (0.8, replace(before, amount=(2, 0), available=False, cooldown=298)),
            ]),
            ('单帧清零后冷却停滞不减且自然增长', [
                (0.9, zero),
                (0.8, replace(before, amount=(2, 0), available=False, cooldown=299)),
            ]),
            ('单帧清零后超速率异常跳涨', [
                (0.9, zero),
                (0.8, replace(before, amount=(500, 0), available=False, cooldown=298)),
            ]),
            ('单帧清零后证据不足(OCR缺失)', [
                (0.9, zero),
                (0.8, replace(before, amount=(2, None), available=False, cooldown=298)),
            ]),
            ('单帧清零后零速率栏位增长', [
                (0.9, replace(before, amount=(0, 0), rate=(144, 0), available=False, cooldown=299)),
                (0.8, replace(before, amount=(2, 5), rate=(144, 0), available=False, cooldown=298)),
            ]),
        )
        for label, seq in cases:
            with self.subTest(label=label):
                self.setUp()
                self.runflow.income_status_only = True
                self.runflow.stop_uncertain = True
                start_view = replace(before, rate=(144, 0)) if '零速率' in label else before
                self.show(start_view)
                self.assertEqual(self.runflow.pending, INCOME)
                for dt, frame in seq:
                    self.time += dt
                    self.assertIsNone(self.runflow.tick(frame, self.time))
                self.assertEqual(self.runflow.pending, INCOME)
                self.assertEqual(self.keys.count(INCOME), 1)
                # 超时后明确标记结果不明并停止，绝不重发 INCOME
                self.time += 11.0
                self.assertIsNone(self.runflow.tick(seq[-1][1], self.time))
                self.assertTrue(self.runflow.finished)
                self.assertEqual(self.runflow.pending, INCOME)
                self.assertEqual(self.keys.count(INCOME), 1)
                self.assertIn('结果不明', self.runflow.report())

    def test_no_blind_input(self):
        self.show(*[replace(self.start, balance=EMPTY)]*4)  # 先有限复读，仍读不到才放弃
        self.back()
        self.assertEqual(len(self.keys), 6)
        box = SimpleNamespace(name=BONUS, center=lambda: (130, 370))
        self.assertEqual(button(BONUS, [box]), (130, 370))
        self.assertIsNone(button(BONUS, [box, box]))
        box.center = lambda: (130, 109)
        self.assertIsNone(button(BONUS, [box]))

    def test_high_rate_real_20261228_log_claims_and_confirms_with_slow_ocr(self):
        """2026-12-28 实机日志复现：9 帧加载后 ~2s/帧递增地产收益应立即领取并用慢 OCR 复核成功。"""
        from src.estate_run import _post_clear_regrowth_ok
        self.runflow.income_status_only = self.runflow.stop_uncertain = True
        base = View(ESTATE, (10339, 394), (211, 8), (44160, 801894), True, None, (50000, 30000), 6, False, False)
        for dt in (0.49, 0.45, 1.23, 1.11, 1.29, 1.22, 0.91, 0.71, 0.98):
            self.time += dt
            self.assertIsNone(self.runflow.tick(View(), self.time))
        self.time += 2.16
        self.assertIsNone(self.runflow.tick(base, self.time))
        self.time += 2.13
        f2 = replace(base, amount=(10344, 394))
        self.assertEqual(self.runflow.tick(f2, self.time), INCOME)
        self.runflow.dispatched(INCOME, self.time)
        self.keys.append(INCOME)
        # 冷却降 1 秒且 1.38s 慢 OCR 涨到 7/0，或降 2 秒涨到 8/0，均应确认；清零时刻非零仍拒绝
        zero = replace(base, amount=(0, 0), balance=(54504, 802288), available=False, cooldown=299)
        self.assertTrue(_post_clear_regrowth_ok(f2, zero, replace(zero, amount=(7, 0), cooldown=298),
                                                (5.0, 5.0), 5.0, 6.38))
        self.assertFalse(_post_clear_regrowth_ok(f2, replace(zero, amount=(1, 0)),
                                                 replace(zero, amount=(2, 0), cooldown=298),
                                                 (5.0, 5.0), 5.0, 6.38))
        self.time += 1.9
        self.assertIsNone(self.runflow.tick(zero, self.time))
        self.time += 1.38
        self.assertEqual(self.runflow.tick(replace(zero, amount=(8, 0), cooldown=297), self.time), ESC)
        self.keys.append(ESC)
        self.assertIsNone(self.runflow.pending)
        self.back()
        self.assertTrue(self.runflow.home)
        self.assertEqual(self.keys.count(INCOME), 1)

    def test_growth_entry_then_cooldown_only_uses_real_time_and_frozen_baseline(self):
        self.runflow.income_status_only = self.runflow.cooldown_only = True
        baseline = View(ESTATE, (10339, 394), (211, 8), (44160, 801894),
                        True, None, (50000, 30000), 6, False, False)
        self.time += 2
        self.assertIsNone(self.runflow.tick(baseline, self.time, real_now=100))
        self.time += 2
        ready = replace(baseline, amount=(10345, 394))
        self.assertEqual(self.runflow.tick(ready, self.time, real_now=102), INCOME)
        self.runflow.dispatched(INCOME, self.time, real_now=102)
        self.keys.append(INCOME)
        cooling = replace(ready, amount=EMPTY, balance=EMPTY, available=False, cooldown=299)
        self.time += .5
        self.assertIsNone(self.runflow.tick(cooling, self.time, real_now=105))
        self.time += .3
        self.assertEqual(self.runflow.tick(replace(cooling, cooldown=297), self.time, real_now=107), ESC)
        self.assertEqual(self.runflow.session.before, ready)
        self.assertIsNone(self.runflow.pending)
        self.assertEqual(self.keys.count(INCOME), 1)
        self.assertIn('未核对实际到账金额', self.runflow.report())

    def test_high_rate_cooldown_milestone_and_frozen_pending_baseline(self):
        # 1) 冷却中收益递增：跳过冷却并返回
        self.runflow.income_status_only = True
        cd1 = View(ESTATE, (214, 12), (211, 8), (44160, 801894), False, 240, (50000, 30000), 6, False, False)
        self.time += 2.0
        self.assertIsNone(self.runflow.tick(cd1, self.time))
        self.time += 2.0
        self.assertEqual(self.runflow.tick(replace(cd1, amount=(221, 12), cooldown=238), self.time), ESC)
        self.keys.append(ESC)
        self.assertTrue(self.runflow.skipped_cooldown)
        self.back()
        self.assertTrue(self.runflow.home)

        # 2) 里程碑可领且每帧收益增长：领完里程碑后收益继续涨，核验通过并接着领普通收益；待核期间冻结 session.before
        self.setUp()
        self.runflow.stop_uncertain = True
        m1 = View(ESTATE, (10339, 394), (211, 8), (44160, 801894), True, None, (20000, 10000), 6, False, True)
        m2 = replace(m1, amount=(10344, 394))
        self.time += 2.0
        self.assertIsNone(self.runflow.tick(m1, self.time))
        self.time += 2.0
        self.assertEqual(self.runflow.tick(m2, self.time), BONUS)
        self.runflow.dispatched(BONUS, self.time)
        a1 = replace(m2, amount=(10351, 394), balance=(64160, 811894), milestone=(50000, 30000), milestone_ready=False)
        a2 = replace(a1, amount=(10358, 394))
        self.time += 2.0
        self.assertIsNone(self.runflow.tick(a1, self.time))
        self.time += 2.0
        self.assertEqual(self.runflow.tick(a2, self.time), INCOME)
        self.runflow.dispatched(INCOME, self.time)
        # 发出 INCOME 后若仍见涨字帧，不得覆盖 session.before
        self.time += 2.0
        self.assertIsNone(self.runflow.tick(replace(a2, amount=(10365, 394)), self.time))
        self.time += 2.0
        self.assertIsNone(self.runflow.tick(replace(a2, amount=(10372, 394)), self.time))
        self.assertEqual(self.runflow.session.before, a2)
