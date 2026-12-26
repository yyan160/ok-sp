"""城中漫游智能补足迹离线测试（#377）。"""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_plan import TIERS, Candidate, Snapshot
from src.daily_flow.roam_topup import (
    TopupStep,
    advise_topup,
    make_extras_runner,
    run_topup_loop,
)

ALL_FREE = {'claim', 'gift', 'estate', 'mail', 'extra_bounty', 'extra_street'}
SAFE_FREE_CONFIGS = {
    'extra_street': {'领取次数': 0},
    'gift': {'礼物不够就去买': False},
}


class RoamTopupTests(unittest.TestCase):
    def test_80_points_two_free_tasks_stops_immediately_after_first_reaches_100(self):
        """验收样例：80 点时有两个可做免费任务，第一项核验后已到 100，不再为补分执行第二项，只领礼盒。"""
        c1 = Candidate('task:bounty', 20, 'extra_bounty')
        c2 = Candidate('task:street', 20, 'extra_street')
        s0 = Snapshot('2026-12-26', 80, (c1, c2), frozenset(), frozenset({20, 40, 60, 80}))
        s1_claimable = Snapshot(
            '2026-12-26', 80,
            (Candidate('row:悬赏完成', 20, 'claim', claimable=True), c2),
            frozenset(), frozenset({20, 40, 60, 80}),
        )
        s2_reached = Snapshot('2026-12-26', 100, (c2,), frozenset({100}), frozenset({20, 40, 60, 80}))
        s3_done = Snapshot('2026-12-26', 100, (c2,), frozenset(), TIERS)

        # 只读试算先验证不执行任何操作（按 daily_order.EXTRAS 默认顺序，自动刷狼人在自动悬赏之前）
        dry = run_topup_loop(lambda: s0, registered=ALL_FREE, authorized=ALL_FREE, enabled=ALL_FREE,
                             task_configs=SAFE_FREE_CONFIGS, dry_run=True)
        self.assertEqual(dry.outcome, 'dry_run')
        self.assertEqual(dry.executed_tasks, ())
        self.assertEqual(dry.suggested_order, ('task:street',))

        # 逐步执行 + 每步重读核验
        timeline = [s0]
        ran = []

        def run_task(step):
            ran.append(step.key)
            timeline.append(s1_claimable)
            return True, False, '狼人完成'

        def run_claim(step):
            if step.key == 'row:悬赏完成':
                timeline.append(s2_reached)
            elif step.key == 'gift:100':
                timeline.append(s3_done)
            return True, False

        report = run_topup_loop(
            lambda: timeline[-1],
            registered=ALL_FREE,
            authorized=ALL_FREE,
            enabled=ALL_FREE,
            task_configs=SAFE_FREE_CONFIGS,
            run_claim=run_claim,
            run_task=run_task,
            dry_run=False,
        )
        self.assertEqual(report.outcome, 'completed')
        self.assertEqual(ran, ['task:street'])  # 绝不执行第二个免费任务 task:bounty
        self.assertEqual(report.executed_tasks, ('自动刷狼人',))
        self.assertEqual(report.claimed_rows, ('row:悬赏完成',))
        self.assertEqual(report.claimed_tiers, (100,))
        self.assertEqual((report.start_points, report.end_points, report.remaining_deficit), (80, 100, 0))
        self.assertIn('80 → 100', report.summary())

    def test_already_100_with_unclaimed_gift_only_claims_gift(self):
        """已满 100 但礼盒未领时，只领礼盒，不额外补做任何任务。"""
        extra = Candidate('task:bounty', 20, 'extra_bounty')
        s0 = Snapshot('2026-12-26', 100, (extra,), frozenset({100, 80}), frozenset({20, 40, 60}))
        s1 = Snapshot('2026-12-26', 100, (extra,), frozenset({80}), frozenset({20, 40, 60, 100}))
        s2 = Snapshot('2026-12-26', 100, (extra,), frozenset(), TIERS)
        state = [s0]
        tasks_called = []

        def run_claim(step):
            if step.key == 'gift:100':
                state.append(s1)
            elif step.key == 'gift:80':
                state.append(s2)
            return True, False

        report = run_topup_loop(
            lambda: state[-1],
            registered=ALL_FREE,
            authorized=ALL_FREE,
            enabled=ALL_FREE,
            run_claim=run_claim,
            run_task=lambda step: (tasks_called.append(step), (True, False, ''))[1],
            dry_run=False,
        )
        self.assertEqual(report.outcome, 'completed')
        self.assertEqual(tasks_called, [])
        self.assertEqual(report.claimed_tiers, (100, 80))

    def test_spending_disabled_by_default_and_respects_budget_callback_and_scheduled_queue(self):
        """消费项默认关闭且在 #374 预算接口未接入前被拦截；已排队任务不重复派发；旅馆被排除。"""
        free_scheduled = Candidate('task:bounty', 20, 'extra_bounty')
        paid_coffee = Candidate('task:coffee', 20, 'extra_coffee', cost=(('idle_trip', 20),))
        hotel = Candidate('task:hotel', 20, 'extra_hotel')
        snap = Snapshot(
            '2026-12-26', 80, (free_scheduled, paid_coffee, hotel),
            balances=(('idle_trip', 100),),
        )
        caps = ALL_FREE | {'extra_coffee', 'extra_hotel'}

        # 1. 默认 allow_spend=False，且 bounty 已在用户原计划里：不重复派发、不花资源、不拉旅馆
        adv = advise_topup(snap, registered=caps, authorized=caps, enabled=caps, scheduled=('自动悬赏',))
        self.assertEqual(adv.status, 'insufficient')
        self.assertIsNone(adv.next_step)
        reasons = dict(adv.skipped_reasons)
        self.assertIn('已在用户原计划队列中', reasons['task:bounty'])
        self.assertIn('默认关闭', reasons['task:coffee'])
        self.assertIn('旅馆独立维护', reasons['task:hotel'])

        # 2. allow_spend=True 但未提供 #374 budget_checker：仍然拦截消费项
        adv_no_budget = advise_topup(snap, registered=caps, authorized=caps, enabled=caps,
                                     scheduled=('自动悬赏',), allow_spend=True, budget_checker=None)
        self.assertEqual(adv_no_budget.status, 'insufficient')
        self.assertIn('#374', dict(adv_no_budget.skipped_reasons)['task:coffee'])

        # 3. 接入 #374 预算回调：拒绝时拦截，允许时才纳入建议
        adv_denied = advise_topup(snap, registered=caps, authorized=caps, enabled=caps,
                                  scheduled=('自动悬赏',), allow_spend=True,
                                  budget_checker=lambda _: (False, '空闲行程预算不足'))
        self.assertEqual(adv_denied.status, 'insufficient')
        self.assertEqual(dict(adv_denied.skipped_reasons)['task:coffee'], '空闲行程预算不足')

        adv_ok = advise_topup(snap, registered=caps, authorized=caps, enabled=caps,
                              scheduled=('自动悬赏',), allow_spend=True,
                              budget_checker=lambda _: (True, '预算充足'))
        self.assertEqual(adv_ok.status, 'recommend_paid')
        self.assertEqual(adv_ok.next_step.key, 'task:coffee')

    def test_exit_guards_unconfirmed_no_progress_unverified_claim_pending_and_takeover(self):
        c1 = Candidate('task:bounty', 20, 'extra_bounty')
        c2 = Candidate('task:street', 20, 'extra_street')

        # 1. 读数不清直接退出
        bad = Snapshot('2026-12-26', 80, (c1,), known=False)
        rep = run_topup_loop(lambda: bad, registered=ALL_FREE, authorized=ALL_FREE, enabled=ALL_FREE, dry_run=False)
        self.assertEqual(rep.outcome, 'unconfirmed')

        # 2. 存在待核验锁直接退出
        s0 = Snapshot('2026-12-26', 80, (c1,))
        rep_p = run_topup_loop(lambda: s0, registered=ALL_FREE, authorized=ALL_FREE, enabled=ALL_FREE,
                               pending_check=lambda: True, dry_run=False)
        self.assertEqual(rep_p.outcome, 'uncertain')

        # 3. 人工接管立即退出
        rep_t = run_topup_loop(lambda: s0, registered=ALL_FREE, authorized=ALL_FREE, enabled=ALL_FREE,
                               takeover_check=lambda: True, dry_run=False)
        self.assertEqual(rep_t.outcome, 'stopped')

        # 4. 进度不变时不循环点击同一候选，尝试完后明确报剩余缺口退出
        calls = []
        s_two = Snapshot('2026-12-26', 80, (c1, c2))
        rep_np = run_topup_loop(
            lambda: s_two,
            registered=ALL_FREE,
            authorized=ALL_FREE,
            enabled=ALL_FREE,
            task_configs=SAFE_FREE_CONFIGS,
            run_task=lambda step: (calls.append(step.key), (True, False, '无新进展'))[1],
            dry_run=False,
        )
        self.assertEqual(calls, ['task:street', 'task:bounty'])  # 每项最多试一次，绝不循环
        self.assertEqual(rep_np.outcome, 'partial')
        self.assertEqual(rep_np.remaining_deficit, 20)

        # 5. 领取后新画面未核验到账（预测分值不能当作到账）立刻停手不重试
        claim_snap = Snapshot('2026-12-26', 80, (Candidate('row:送礼', 20, 'claim', claimable=True),))
        claim_calls = []
        rep_unv = run_topup_loop(
            lambda: claim_snap,  # 画面没变
            registered=ALL_FREE,
            authorized=ALL_FREE,
            enabled=ALL_FREE,
            run_claim=lambda step: (claim_calls.append(step.key), (True, False))[1],
            dry_run=False,
        )
        self.assertEqual(claim_calls, ['row:送礼'])
        self.assertEqual(rep_unv.outcome, 'uncertain')
        self.assertEqual(rep_unv.verified_steps, 0)

    def test_make_extras_runner_reuses_366_extras_run_one(self):
        step = advise_topup(
            Snapshot('2026-12-26', 80, (Candidate('task:bounty', 20, 'extra_bounty'),)),
            registered=ALL_FREE, authorized=ALL_FREE, enabled=ALL_FREE,
        ).next_step
        bounty_task = type('BountyTask', (), {'config': {}})()
        daily = SimpleNamespace(executor=SimpleNamespace(onetime_tasks=[bounty_task]))
        runner = make_extras_runner(daily, allow_spend=False)
        with patch('src.daily_flow.extras.run_one',
                   return_value=(ModuleResult('extra_bounty', ModuleStatus.COMPLETED, '自动悬赏',
                                              EvidenceLevel.LIVE_PARTIAL, note='完成'), True)) as mocked:
            ok, pending, note = runner(step)
        mocked.assert_called_once()
        self.assertEqual((ok, pending, note), (True, False, '完成'))

    def test_review_406_unknown_cost_and_paid_local_configs_blocked_when_spend_disabled(self):
        """#406 审查复现：区分已确认免费与费用未知；红藤缺费用、狼人开付费领奖、送礼自动买、速清全部行程在关消费时一律不执行，保留只读建议。"""
        caps = ALL_FREE | {'extra_vine', 'extra_idle', 'unknown_mod'}
        snap = Snapshot(
            '2026-12-26', 80,
            (
                Candidate('task:vine_nocost', 20, 'extra_vine', cost=()),         # 红藤缺费用
                Candidate('task:street_paid', 20, 'extra_street', cost=()),       # 狼人开启付费领奖
                Candidate('task:gift_autobuy', 20, 'gift', cost=()),              # 送礼默认/开启自动购买
                Candidate('task:idle_all', 20, 'extra_idle', cost=()),            # 速清全部行程
                Candidate('task:unknown', 20, 'unknown_mod', cost=()),            # 未在支持列表，费用未知
            ),
            balances=(('idle_trip', 100), ('coin', 50000)),
        )
        paid_configs = {
            'extra_vine': {'领取次数': 1},
            'extra_street': {'领取次数': 2},
            'gift': {'礼物不够就去买': True},
            'extra_idle': {'消耗模式': '全部'},
        }

        # 1. 筛选阶段：allow_spend=False 时全部不得进入免费池，仅保留只读建议与跳过原因
        adv = advise_topup(snap, registered=caps, authorized=caps, enabled=caps,
                           allow_spend=False, task_configs=paid_configs)
        self.assertEqual(adv.status, 'insufficient')
        self.assertIsNone(adv.next_step)
        reasons = dict(adv.skipped_reasons)
        self.assertIn('费用未知', reasons['task:vine_nocost'])
        self.assertIn('付费领奖', reasons['task:street_paid'])
        self.assertIn('自动购买', reasons['task:gift_autobuy'])
        self.assertIn('速清', reasons['task:idle_all'])
        self.assertIn('费用未知', reasons['task:unknown'])

        # 2. 缺少本机配置时，条件免费项（狼人/送礼）按费用未知拦截，不得伪装免费
        adv_no_cfg = advise_topup(
            Snapshot('2026-12-26', 80, (Candidate('task:street', 20, 'extra_street'), Candidate('task:gift', 20, 'gift'))),
            registered=caps, authorized=caps, enabled=caps, allow_spend=False, task_configs=None,
        )
        self.assertEqual(adv_no_cfg.status, 'insufficient')
        self.assertIsNone(adv_no_cfg.next_step)
        no_cfg_reasons = dict(adv_no_cfg.skipped_reasons)
        self.assertIn('费用未知', no_cfg_reasons['task:street'])
        self.assertIn('费用未知', no_cfg_reasons['task:gift'])

        # 3. 派发前二次核查：make_extras_runner 读取实时本机任务配置，allow_spend=False 时拒绝派发付费/未知任务
        street_paid_task = type('StreetHuntTask', (), {'config': {'领取次数': 2}})()
        vine_task = type('VineTask', (), {'config': {'领取次数': 1}})()
        idle_task = type('CoffeeIdleTask', (), {'config': {'消耗模式': '全部'}})()
        daily = SimpleNamespace(executor=SimpleNamespace(onetime_tasks=[street_paid_task, vine_task, idle_task]))
        runner = make_extras_runner(daily, allow_spend=False)

        with patch('src.daily_flow.extras.run_one') as mocked:
            for step in (
                TopupStep('task', 'task:street', 20, free=True, task_label='自动刷狼人', capability='extra_street'),
                TopupStep('task', 'task:vine', 20, free=True, task_label='红藤秘弈', capability='extra_vine'),
                TopupStep('task', 'task:idle', 20, free=True, task_label='速清空闲行程', capability='extra_idle'),
            ):
                ok, pending, note = runner(step)
                self.assertFalse(ok)
                self.assertFalse(pending)
                self.assertTrue(note)
        mocked.assert_not_called()

        # 4. 仅当本机配置明确为免费（狼人领取次数=0、送礼关闭自动补买）时才允许进入免费池
        adv_safe = advise_topup(
            Snapshot('2026-12-26', 80, (Candidate('task:gift', 20, 'gift'), Candidate('task:street', 20, 'extra_street'))),
            registered=caps, authorized=caps, enabled=caps, allow_spend=False, task_configs=SAFE_FREE_CONFIGS,
        )
        self.assertEqual(adv_safe.status, 'recommend_free')
        self.assertEqual(adv_safe.next_step.key, 'task:gift')

    def test_result_view_footprint_advice_from_roam_observation_and_unconfirmed_reasons(self):
        from src.daily import DONE, READY, ROAM, TODO, UNKNOWN, Item, Observation
        from src.daily_flow.roam_topup import advise_from_observation

        # 1. 清晰读出 60/100 缺口：优先列免费项、标清条件免费与消费项未启用、排除旅馆
        obs_deficit = Observation(
            ROAM,
            (
                Item('领取城市地产收益', '0/1 · 足迹 +20', '前往', TODO, '任务'),
                Item('向任意角色送出1份礼物', '0/1 · 足迹 +20', '前往', TODO, '任务'),
                Item('消耗120点精力', '0/1 · 足迹 +40', '前往', TODO, '任务'),
                Item('完成一次希尔伯特旅馆', '0/1 · 足迹 +20', '前往', TODO, '任务'),
                Item('足迹 100 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 80 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 60 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                Item('足迹 40 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                Item('足迹 20 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
            ),
            '模板 + OCR',
        )
        adv = advise_from_observation(obs_deficit)
        self.assertIsNotNone(adv)
        self.assertTrue(adv.confirmed)
        self.assertEqual((adv.status, adv.current_points, adv.deficit), ('deficit_advice', 60, 40))
        joined = '\n'.join(adv.suggestions)
        self.assertIn('优先免费项：城市地产', joined)
        self.assertIn('条件免费参考：每日送礼', joined)
        self.assertIn('消费项未启用：自动历练', joined)
        self.assertNotIn('旅馆', joined)
        self.assertIn('#374', adv.note)

        # 2. 有待领取已完成任务时，优先建议先领取再重算
        obs_claim = Observation(
            ROAM,
            (
                Item('收取邮件', '1/1 · 足迹 +20', '领取', READY, '任务'),
                *obs_deficit.items[4:],
            ),
            '模板 + OCR',
        )
        adv_claim = advise_from_observation(obs_claim)
        self.assertEqual((adv_claim.status, adv_claim.confirmed, adv_claim.deficit), ('claim_ready', True, 40))

        # 3. 满 100 且五档已领：提示无需补做
        obs_full = Observation(
            ROAM,
            tuple(Item(f'足迹 {t} 档', '足迹合计 100', '勾选模板', DONE, '奖励') for t in (100, 80, 60, 40, 20)),
            '模板 + OCR',
        )
        adv_full = advise_from_observation(obs_full)
        self.assertEqual((adv_full.status, adv_full.confirmed, adv_full.deficit), ('target_reached', True, 0))
        self.assertIn('无需额外补做', adv_full.summary)

        # 4. 无法确认当前足迹的各类反例：全部明确显示原因，不推测进度
        unconfirmed_cases = (
            ('无档位', Observation(ROAM, (Item('领取地产', '0/1 · 足迹 +20', '前往', TODO, '任务'),), 'OCR', '公测列表 · 奖励档位未可靠读出')),
            ('总数为问号', Observation(ROAM, tuple(Item(f'足迹 {t} 档', '足迹合计 ?', '总数缺失或标记冲突', UNKNOWN, '奖励') for t in (100, 80, 60, 40, 20)), 'OCR')),
            ('总数冲突', Observation(ROAM, (
                Item('足迹 100 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 80 档', '足迹合计 80', '勾选模板', DONE, '奖励'),
                Item('足迹 60 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                Item('足迹 40 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                Item('足迹 20 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
            ), 'OCR')),
            ('档位不全', Observation(ROAM, (
                Item('足迹 100 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 80 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 60 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
            ), 'OCR')),
            ('礼盒状态未知', Observation(ROAM, (
                Item('足迹 100 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 80 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                Item('足迹 60 档', '足迹合计 60', '未确认礼盒标记', UNKNOWN, '奖励'),
                Item('足迹 40 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                Item('足迹 20 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
            ), 'OCR')),
        )
        for label, bad_obs in unconfirmed_cases:
            with self.subTest(label=label):
                bad_adv = advise_from_observation(bad_obs)
                self.assertEqual(bad_adv.status, 'unconfirmed')
                self.assertFalse(bad_adv.confirmed)
                self.assertIsNone(bad_adv.current_points)
                self.assertIsNone(bad_adv.deficit)
                self.assertIn('不推测进度', bad_adv.summary)

        # 5. 待核验阻塞
        adv_pending = advise_from_observation(obs_deficit, pending=True)
        self.assertEqual(adv_pending.status, 'blocked_pending')
        self.assertFalse(adv_pending.confirmed)

        # 6. 非漫游/日常页面不显示足迹建议
        self.assertIsNone(advise_from_observation(Observation('城市地产', (), 'OCR')))

    def test_result_view_footprint_advice_from_daily_report_and_overview_offscreen(self):
        import importlib.util
        import os
        from src.daily_flow.contracts import ModuleResult, ModuleStatus
        from src.daily_flow.report import DailyReport
        from src.daily_flow.roam_topup import advise_from_observation

        # 1. 一键日常部分完成（还差 40 足迹）
        rep_gap = DailyReport.create()
        rep_gap.modules = [
            ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', note='已核验'),
            ModuleResult('mail', ModuleStatus.SKIPPED_NO_WORK, '邮件', note='领取全部未亮'),
            ModuleResult('roam', ModuleStatus.PARTIAL, '城中漫游/足迹',
                         note='还差 40 足迹，可见区域没有可领取的项目，已查到末尾；初始 20，足迹 60，距 100 档还差 40，礼盒已领 3/5'),
        ]
        rep_gap.finish('partial')
        obs_gap = rep_gap.to_observation()
        adv_gap = advise_from_observation(obs_gap)
        self.assertTrue(adv_gap.confirmed)
        self.assertEqual((adv_gap.status, adv_gap.current_points, adv_gap.deficit), ('deficit_advice', 60, 40))
        sug_text = '\n'.join(adv_gap.suggestions)
        self.assertIn('自动悬赏', sug_text)
        self.assertNotIn('城市地产', sug_text)
        self.assertNotIn('邮件', sug_text)
        self.assertNotIn('旅馆', sug_text)
        self.assertIn('#374', adv_gap.note)

        # 2. 一键日常未启用/未读清/缺读数/数值冲突 -> 明确原因，不推测进度
        rep_no_roam = DailyReport.create()
        rep_no_roam.modules = [ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', note='已核验')]
        rep_no_roam.finish('completed')
        adv_no_roam = advise_from_observation(rep_no_roam.to_observation())
        self.assertEqual((adv_no_roam.status, adv_no_roam.confirmed), ('unconfirmed', False))
        self.assertIn('不推测进度', adv_no_roam.summary)

        rep_conflict = DailyReport.create()
        rep_conflict.modules = [
            ModuleResult('roam', ModuleStatus.PARTIAL, '城中漫游/足迹',
                         note='还差 20 足迹；初始 20，足迹 60，礼盒已领 3/5'),
        ]
        rep_conflict.finish('partial')
        adv_conflict = advise_from_observation(rep_conflict.to_observation())
        self.assertEqual((adv_conflict.status, adv_conflict.confirmed), ('unconfirmed', False))
        self.assertIn('不一致', adv_conflict.summary)

        # 3. 离屏 Overview 渲染验证（含一键日常与城中漫游观察页）
        if importlib.util.find_spec('PySide6') and importlib.util.find_spec('ok'):
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            from PySide6.QtWidgets import QApplication
            from src.overview import Overview
            app = QApplication.instance() or QApplication([])
            view = Overview()
            self.addCleanup(view.deleteLater)
            view.show_observation(obs_gap)
            app.processEvents()
            rendered = view.toPlainText()
            self.assertIn('足迹缺口建议（只读）', rendered)
            self.assertIn('当前足迹 60/100，还差 40 足迹', rendered)
            self.assertIn('消费补做当前未启用', rendered)

            view.show_observation(rep_no_roam.to_observation())
            app.processEvents()
            rendered_unconf = view.toPlainText()
            self.assertIn('足迹缺口建议（只读）', rendered_unconf)
            self.assertIn('无法确认当前足迹，不推测进度', rendered_unconf)

            # 同步验证城中漫游单页观察在 Overview 中的只读渲染（缺口与未确认）
            from src.daily import DONE, ROAM, TODO, UNKNOWN, Item, Observation
            roam_obs = Observation(
                ROAM,
                (
                    Item('领取城市地产收益', '0/1 · 足迹 +20', '前往', TODO, '任务'),
                    Item('足迹 100 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                    Item('足迹 80 档', '足迹合计 60', '足迹不足', TODO, '奖励'),
                    Item('足迹 60 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                    Item('足迹 40 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                    Item('足迹 20 档', '足迹合计 60', '勾选模板', DONE, '奖励'),
                ),
                '模板 + OCR',
            )
            view.show_observation(roam_obs)
            app.processEvents()
            rendered_roam = view.toPlainText()
            self.assertIn('足迹缺口建议（只读）', rendered_roam)
            self.assertIn('优先免费项：城市地产', rendered_roam)

            roam_unknown = Observation(
                ROAM,
                (Item('足迹 100 档', '足迹合计 ?', '总数缺失或标记冲突', UNKNOWN, '奖励'),),
                'OCR',
            )
            view.show_observation(roam_unknown)
            app.processEvents()
            self.assertIn('足迹总数未读清', view.toPlainText())


if __name__ == '__main__':
    unittest.main()
