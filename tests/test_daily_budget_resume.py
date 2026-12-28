"""一键日常断点保存与恢复预览的共享预算联调与回归测试（Part of #376）。

验证预算关闭、缺少预算依据、已启用三种状态，以及已用额度、剩余额度、预留、
待核锁定、额度耗尽与重启防清零/防误开新一轮保护。
当主线或组合工作区包含 #435 的真实 SharedBudget 时，直接联合真实 SharedBudget 与临时账本验证。
"""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from src import daily_resume_dialog as rdialog
from src.daily_flow import reward_budget
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.daily_checkpoint_runtime import (
    SHARED_BUDGET_ENABLED_KEY,
    create_recorder_for_task,
    plan_order_and_digest,
    snapshot_shared_budget,
)
from src.daily_flow.daily_resume import (
    BudgetSnapshot,
    CheckpointStore,
    decide_resume,
    from_daily_report,
)
from src.daily_flow.journal import ActionJournal
from src.daily_flow.report import DailyReport

HAS_REAL_SHARED_BUDGET = hasattr(reward_budget, 'SharedBudget') and hasattr(reward_budget, 'ResourceBudget')
HAS_OK = all(importlib.util.find_spec(m) for m in ('ok', 'PySide6'))


class _AccountView:
    """与 #435 ResourceBudget 同构的离线最小账户视图（仅在主线尚未合入 #435 时使用）。"""

    def __init__(self, limit, reserve=0, *, spent=0, balance=None, pending=None, journal_locked=False):
        self.limit = limit
        self.reserve = reserve
        self.spent = spent
        self.balance = balance
        self.pending = pending
        self.journal_locked = journal_locked

    @property
    def remaining(self):
        return self.limit - self.spent


class _SharedBudgetView:
    """与 #435 SharedBudget 同构的离线最小视图（仅在主线尚未合入 #435 时使用）。"""
    enabled = True

    def __init__(self, config, *, energy=None, idle_trip=None):
        self.settings = {
            '共享精力上限': config.get('共享精力上限', 0),
            '共享精力预留': config.get('共享精力预留', 0),
            '共享空闲行程上限': config.get('共享空闲行程上限', 0),
            '共享空闲行程预留': config.get('共享空闲行程预留', 0),
        }
        self.energy = energy or _AccountView(self.settings['共享精力上限'], self.settings['共享精力预留'])
        self.idle_trip = idle_trip or _AccountView(self.settings['共享空闲行程上限'], self.settings['共享空闲行程预留'])

    def check(self, config):
        if (config.get(SHARED_BUDGET_ENABLED_KEY) is not True
                or any(config.get(k, 0) != v for k, v in self.settings.items())):
            raise RuntimeError('共享预算设置已变更，已停止本轮')

    @property
    def locked(self):
        return any(a.pending or a.journal_locked for a in (self.energy, self.idle_trip))

    @property
    def confirmed(self):
        return not self.locked

    @property
    def energy_used(self):
        return self.energy.spent

    @property
    def energy_remaining(self):
        return self.energy.remaining

    @property
    def idle_trip_used(self):
        return self.idle_trip.spent

    @property
    def idle_trip_remaining(self):
        return self.idle_trip.remaining


def _partial_report():
    rep = DailyReport.create()
    rep.modules = [
        ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', EvidenceLevel.LIVE_VERIFIED, actions=1, verified_actions=1),
        ModuleResult('mail', ModuleStatus.PENDING, '邮件', note='未开始'),
        ModuleResult('training', ModuleStatus.PENDING, '自动历练', note='未开始'),
        ModuleResult('extra_coffee', ModuleStatus.PENDING, '咖啡工坊', note='未开始'),
    ]
    return rep.finish('partial')


class BudgetThreeStateAndProtectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = ActionJournal(self.tmp / 'daily-pending.json', self.tmp / 'estate-pending.txt')

    def test_none_budget_cannot_be_treated_as_disabled_without_explicit_false_config(self):
        """SharedBudget.start 关闭时返回 None，但缺少明确 False 配置时绝不可误判为已关闭。"""
        # 1. 仅凭 None 且无 config -> 缺少预算依据（enabled=True, confirmed=False）
        s_no_cfg = snapshot_shared_budget(None, config=None)
        self.assertTrue(s_no_cfg.enabled)
        self.assertFalse(s_no_cfg.confirmed)
        self.assertEqual(s_no_cfg.source, 'unconnected')

        # 2. config 缺少「跨任务共享预算」键且 shared=None -> 缺少预算依据
        s_missing_key = snapshot_shared_budget(None, config={'城市地产': True, '自动历练': True})
        self.assertTrue(s_missing_key.enabled)
        self.assertFalse(s_missing_key.confirmed)

        # 3. config 明确启用（True）但 shared=None -> 缺少预算依据
        s_enabled_none = snapshot_shared_budget(None, config={SHARED_BUDGET_ENABLED_KEY: True})
        self.assertTrue(s_enabled_none.enabled)
        self.assertFalse(s_enabled_none.confirmed)

        # 4. config 开关值非法（非 bool）-> 锁定禁止消费
        for bad_flag in (0, '关', None, 'false'):
            with self.subTest(bad_flag=bad_flag):
                s_bad = snapshot_shared_budget(None, config={SHARED_BUDGET_ENABLED_KEY: bad_flag})
                self.assertTrue(s_bad.enabled)
                self.assertFalse(s_bad.confirmed)
                self.assertTrue(s_bad.locked)

        # 5. config 明确关闭（False）且 shared=None -> 明确关闭（沿用独立授权）
        s_disabled = snapshot_shared_budget(None, config={SHARED_BUDGET_ENABLED_KEY: False})
        self.assertFalse(s_disabled.enabled)
        self.assertEqual(s_disabled.source, 'disabled')

        # 6. config 明确关闭但意外传入启用中共享预算 -> 配置冲突，保守锁定
        cfg_en = {SHARED_BUDGET_ENABLED_KEY: True, '共享精力上限': 60}
        s_mismatch = snapshot_shared_budget(_SharedBudgetView(cfg_en), config={SHARED_BUDGET_ENABLED_KEY: False})
        self.assertTrue(s_mismatch.enabled)
        self.assertFalse(s_mismatch.confirmed)
        self.assertTrue(s_mismatch.locked)

    def test_recorder_persists_disabled_missing_reserve_journal_lock_and_exhausted_states(self):
        """保存端准确区分预算关闭、缺依据、预留收紧、账本待核锁定与额度耗尽。"""
        base_cfg = {'城市地产': True, '邮件': True, '自动历练': True, '咖啡工坊': True, '保存执行报告': False}
        rep = _partial_report()

        # A. 明确关闭共享预算（shared_budget=None + config[ENABLED]=False）
        cfg_off = {**base_cfg, SHARED_BUDGET_ENABLED_KEY: False}
        t_off = SimpleNamespace(config=cfg_off, shared_budget=None, _build_skips=(), executor=None)
        rec_off = create_recorder_for_task(t_off, cfg_off, store=self.store, journal=self.journal, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec_off.try_begin())
        try:
            self.assertTrue(rec_off.on_progress(rep, activated=True))
        finally:
            rec_off.close()
        cp_off = self.store.load()
        self.assertFalse(cp_off.budget.enabled)
        self.assertEqual(cp_off.budget.source, 'disabled')

        # B. 启用但余额触底预留（limit=120, spent=30, remaining=90, balance=60, reserve=60 -> 有效剩余 0）
        cfg_res = {
            **base_cfg,
            SHARED_BUDGET_ENABLED_KEY: True,
            '共享精力上限': 120, '共享精力预留': 60,
            '共享空闲行程上限': 60, '共享空闲行程预留': 20,
        }
        sb_res = _SharedBudgetView(
            cfg_res,
            energy=_AccountView(120, 60, spent=30, balance=60),      # 触底预留 -> 有效剩余 0
            idle_trip=_AccountView(60, 20, spent=20, balance=None),  # 未读余额且 reserve>0 -> 剩余未核实 None，但已用 20 保留
        )
        t_res = SimpleNamespace(config=cfg_res, shared_budget=sb_res, _build_skips=(), executor=None)
        rec_res = create_recorder_for_task(t_res, cfg_res, store=self.store, journal=self.journal, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec_res.try_begin())
        try:
            self.assertTrue(rec_res.on_progress(rep, activated=True))
        finally:
            rec_res.close()
        cp_res = self.store.load()
        self.assertTrue(cp_res.budget.enabled)
        self.assertEqual(cp_res.budget.energy_used, 30)
        self.assertEqual(cp_res.budget.energy_remaining, 0)
        self.assertEqual(cp_res.budget.idle_trip_used, 20)
        self.assertIsNone(cp_res.budget.idle_trip_remaining)

        # C. 实时账本写入待核记录（即使未再次调用 check_records）-> 立即锁定、不清空已用且不改原账本
        training_journal = self.journal.for_module('training')
        training_journal.begin(ActionPlan('training', 'training_reward', 'single', 'training_confirm', '到账', mutating=True))
        raw_pending = training_journal.path.read_bytes()

        sb_live = _SharedBudgetView(
            cfg_res,
            energy=_AccountView(120, 0, spent=30, balance=150),
            idle_trip=_AccountView(60, 0, spent=20, balance=80),
        )
        t_lock = SimpleNamespace(config=cfg_res, shared_budget=sb_live, _build_skips=(), executor=None)
        rec_lock = create_recorder_for_task(t_lock, cfg_res, store=self.store, journal=self.journal, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec_lock.try_begin())
        try:
            self.assertTrue(rec_lock.on_progress(rep, activated=True))
        finally:
            rec_lock.close()
        cp_lock = self.store.load()
        self.assertTrue(cp_lock.budget.locked)
        self.assertFalse(cp_lock.budget.confirmed)
        self.assertEqual(cp_lock.budget.energy_used, 30)
        self.assertIsNone(cp_lock.budget.energy_remaining)
        self.assertEqual(training_journal.path.read_bytes(), raw_pending)

    def test_restart_never_resets_used_quota_or_opens_new_round_and_handles_exhausted_preview(self):
        """重启后传入 None 或新建空白账本均不得清零已用额度，额度耗尽精准拦截且不误开新一轮。"""
        cfg = {
            '城市地产': True, '邮件': True, '自动历练': True, '咖啡工坊': True, '保存执行报告': False,
            SHARED_BUDGET_ENABLED_KEY: True,
            '共享精力上限': 60, '共享精力预留': 0,
            '共享空闲行程上限': 40, '共享空闲行程预留': 0,
        }
        order, digest = plan_order_and_digest(cfg)
        rep = _partial_report()

        # 上轮已消耗 60/60 精力（额度耗尽）、20/40 空闲行程
        cp = from_daily_report(
            rep, order,
            cycle_key='2026-12-26', account_digest='acct_1', config_digest=digest,
            budget=BudgetSnapshot(
                enabled=True, confirmed=True,
                energy_used=60, energy_remaining=0,
                idle_trip_used=20, idle_trip_remaining=20,
                source='shared_budget_374',
            ),
            stop_reason='f10',
        )
        self.store.save(cp)

        # 1. 重启后传入 None（无实时账本对象）-> 绝不清零已用额度，禁止消费
        m_none = rdialog.inspect_resume(
            self.store,
            current_order=order, current_config_digest=digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='acct_1',
            current_budget=None, journal=self.journal,
        )
        self.assertEqual(m_none.effective_budget.energy_used, 60)
        self.assertEqual(m_none.effective_budget.idle_trip_used, 20)
        self.assertEqual(m_none.effective_budget.energy_remaining, 0)
        self.assertFalse(m_none.can_execute_spending)
        self.assertIn('自动历练', ' '.join(m_none.budget_blocked_titles))
        self.assertNotIn('自动历练', m_none.runnable_titles)

        # 2. 重启后新建空白账本（spent=0, remaining=60）-> 阻断清零，保留已用 60/20，且 new_round 也不可绕过继续消费
        blank_sb = _SharedBudgetView(cfg)
        m_blank = rdialog.inspect_resume(
            self.store,
            current_order=order, current_config_digest=digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='acct_1',
            current_budget=blank_sb, journal=self.journal,
        )
        self.assertEqual(m_blank.effective_budget.source, 'restart_reset_blocked')
        self.assertEqual(m_blank.effective_budget.energy_used, 60)
        self.assertEqual(m_blank.effective_budget.idle_trip_used, 20)
        self.assertTrue(m_blank.effective_budget.locked)
        self.assertFalse(m_blank.can_execute_spending)
        self.assertTrue(any('清零' in msg for msg in m_blank.missing_evidences))
        self.assertNotIn('自动历练', m_blank.runnable_titles)
        self.assertNotIn('咖啡工坊', m_blank.runnable_titles)

        new_round_plan = decide_resume(
            cp, mode='new_round',
            current_cycle_key='2026-12-26', current_account_digest='acct_1',
            current_config_digest=digest, current_order=order,
            journal=self.journal, current_budget=m_blank.effective_budget,
        )
        for mod_id in ('training', 'extra_coffee'):
            step = next(s for s in new_round_plan.steps if s.module_id == mod_id)
            self.assertEqual(step.action, 'block_unconfirmed_budget')

        # 3. 重启后正确恢复历史账本（精力 60/60 耗尽，空闲行程 20/40 剩 20）-> 历练明确跳过耗尽，仅空闲行程可继续
        resumed_sb = _SharedBudgetView(
            cfg,
            energy=_AccountView(60, 0, spent=60, balance=120),
            idle_trip=_AccountView(40, 0, spent=20, balance=100),
        )
        m_resumed = rdialog.inspect_resume(
            self.store,
            current_order=order, current_config_digest=digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='acct_1',
            current_budget=resumed_sb, journal=self.journal,
        )
        self.assertTrue(m_resumed.can_resume)
        self.assertIn('自动历练（本轮额度已用尽）', m_resumed.budget_blocked_titles)
        self.assertNotIn('自动历练', m_resumed.runnable_titles)
        self.assertIn('咖啡工坊', m_resumed.runnable_titles)
        self.assertTrue(m_resumed.can_execute_spending)

        # 4. 两项额度全部耗尽 -> 全部拦截且 can_execute_spending=False
        both_exhausted_sb = _SharedBudgetView(
            cfg,
            energy=_AccountView(60, 0, spent=60, balance=120),
            idle_trip=_AccountView(40, 0, spent=40, balance=100),
        )
        m_all_exh = rdialog.inspect_resume(
            self.store,
            current_order=order, current_config_digest=digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='acct_1',
            current_budget=both_exhausted_sb, journal=self.journal,
        )
        self.assertFalse(m_all_exh.can_execute_spending)
        self.assertIn('自动历练（本轮额度已用尽）', m_all_exh.budget_blocked_titles)
        self.assertIn('咖啡工坊（本轮额度已用尽）', m_all_exh.budget_blocked_titles)
        self.assertEqual(m_all_exh.runnable_titles, ('邮件',))

    def test_disabled_snapshot_mapping_or_object_cannot_clear_checkpoint_or_bypass_enabled_config(self):
        """所有输入类型（BudgetSnapshot/Mapping/禁用对象/None）遇到显式开关矛盾或断点已用时一律保留已用并锁定。"""
        cp_used = BudgetSnapshot(
            enabled=True, confirmed=True,
            energy_used=20, energy_remaining=40,
            idle_trip_used=10, idle_trip_remaining=30,
            source='shared_budget_374',
        )
        disabled_inputs = (
            ('snapshot', BudgetSnapshot.disabled()),
            ('mapping', {'enabled': False, 'confirmed': False, 'source': 'disabled'}),
            ('object', SimpleNamespace(enabled=False)),
        )
        for kind, raw in disabled_inputs:
            with self.subTest(case='enabled_cfg_with_cp', kind=kind):
                res = snapshot_shared_budget(raw, config={SHARED_BUDGET_ENABLED_KEY: True}, checkpoint_budget=cp_used)
                self.assertTrue(res.enabled)
                self.assertFalse(res.confirmed)
                self.assertTrue(res.locked)
                self.assertEqual((res.energy_used, res.idle_trip_used), (20, 10))
                self.assertIsNone(res.energy_remaining)
                self.assertEqual(res.source, 'budget_config_mismatch')

            with self.subTest(case='enabled_cfg_without_cp', kind=kind):
                res = snapshot_shared_budget(raw, config={SHARED_BUDGET_ENABLED_KEY: True}, checkpoint_budget=None)
                self.assertTrue(res.enabled)
                self.assertFalse(res.confirmed)
                self.assertTrue(res.locked)
                self.assertEqual(res.source, 'budget_config_mismatch')

            for cfg_label, cfg in (('false_cfg', {SHARED_BUDGET_ENABLED_KEY: False}), ('no_cfg', None)):
                with self.subTest(case=f'{cfg_label}_with_cp', kind=kind):
                    res = snapshot_shared_budget(raw, config=cfg, checkpoint_budget=cp_used)
                    self.assertTrue(res.enabled)
                    self.assertFalse(res.confirmed)
                    self.assertTrue(res.locked)
                    self.assertEqual((res.energy_used, res.idle_trip_used), (20, 10))
                    self.assertEqual(res.source, 'checkpoint_preserved')

        # 反向矛盾：配置显式关闭（False）但传入启用中的快照/Mapping/对象 -> 保留双方较大已用量并锁定
        enabled_inputs = (
            ('snapshot', BudgetSnapshot(enabled=True, confirmed=True, energy_used=25, energy_remaining=35, source='live')),
            ('mapping', {'enabled': True, 'confirmed': True, 'energy_used': 25, 'energy_remaining': 35, 'source': 'live'}),
            ('object', _SharedBudgetView(
                {SHARED_BUDGET_ENABLED_KEY: True, '共享精力上限': 60},
                energy=_AccountView(60, 0, spent=25, balance=90),
            )),
        )
        for kind, raw in enabled_inputs:
            with self.subTest(case='false_cfg_with_enabled_input', kind=kind):
                res = snapshot_shared_budget(raw, config={SHARED_BUDGET_ENABLED_KEY: False}, checkpoint_budget=cp_used)
                self.assertTrue(res.enabled)
                self.assertFalse(res.confirmed)
                self.assertTrue(res.locked)
                self.assertEqual((res.energy_used, res.idle_trip_used), (25, 10))
                self.assertEqual(res.source, 'budget_config_mismatch')

        # 端到端反例：inspect_resume 与 decide_resume 不得因传入 disabled 快照/Mapping 而按独立授权放行
        cfg = {
            '城市地产': True, '邮件': True, '自动历练': True, '咖啡工坊': True, '保存执行报告': False,
            SHARED_BUDGET_ENABLED_KEY: True, '共享精力上限': 60, '共享空闲行程上限': 40,
        }
        order, digest = plan_order_and_digest(cfg)
        cp = from_daily_report(
            _partial_report(), order,
            cycle_key='2026-12-26', account_digest='acct_1', config_digest=digest,
            budget=cp_used, stop_reason='f10',
        )
        self.store.save(cp)
        for kind, raw in disabled_inputs[:2]:
            with self.subTest(case='inspect_and_decide_blocked', kind=kind):
                model = rdialog.inspect_resume(
                    self.store,
                    current_order=order, current_config_digest=digest, current_config=cfg,
                    current_cycle_key='2026-12-26', current_account_digest='acct_1',
                    current_budget=raw, journal=self.journal,
                )
                self.assertTrue(model.effective_budget.enabled)
                self.assertTrue(model.effective_budget.locked)
                self.assertEqual((model.effective_budget.energy_used, model.effective_budget.idle_trip_used), (20, 10))
                self.assertFalse(model.can_execute_spending)
                self.assertNotIn('自动历练', model.runnable_titles)
                self.assertNotIn('咖啡工坊', model.runnable_titles)
                for mode in ('resume', 'new_round'):
                    plan = decide_resume(
                        cp, mode=mode,
                        current_cycle_key='2026-12-26', current_account_digest='acct_1',
                        current_config_digest=digest, current_order=order,
                        journal=self.journal, current_budget=model.effective_budget,
                    )
                    for mod_id in ('training', 'extra_coffee'):
                        step = next(s for s in plan.steps if s.module_id == mod_id)
                        self.assertEqual(step.action, 'block_unconfirmed_budget')

    def test_same_recorder_preserves_round_usage_when_budget_temporarily_lost_without_leaking_to_new_round(self):
        """同一 recorder 已保存进度后暂失预算对象应保留本轮已用量；真正新开一轮不得混账。"""
        cfg = {
            '城市地产': True, '邮件': True, '自动历练': True, '咖啡工坊': True, '保存执行报告': False,
            SHARED_BUDGET_ENABLED_KEY: True,
            '共享精力上限': 90, '共享精力预留': 0,
            '共享空闲行程上限': 40, '共享空闲行程预留': 0,
        }
        sb = _SharedBudgetView(
            cfg,
            energy=_AccountView(90, 0, spent=30, balance=120),
            idle_trip=_AccountView(40, 0, spent=10, balance=80),
        )
        task = SimpleNamespace(config=cfg, shared_budget=sb, _build_skips=(), executor=None)
        rec = create_recorder_for_task(task, cfg, store=self.store, journal=self.journal, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec.try_begin())
        try:
            rep1 = _partial_report()
            self.assertTrue(rec.on_progress(rep1, activated=True))
            cp1 = self.store.load()
            self.assertEqual((cp1.budget.energy_used, cp1.budget.energy_remaining), (30, 60))
            self.assertEqual((cp1.budget.idle_trip_used, cp1.budget.idle_trip_remaining), (10, 30))

            # 同轮暂失预算对象（None）-> 保留本轮已用量 30/10，剩余未知、阻断消费
            task.shared_budget = None
            rep2 = _partial_report()
            rep2.modules[1] = ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED, actions=1, verified_actions=1)
            self.assertTrue(rec.on_progress(rep2))
            cp2 = self.store.load()
            self.assertTrue(cp2.budget.enabled)
            self.assertFalse(cp2.budget.confirmed)
            self.assertEqual((cp2.budget.energy_used, cp2.budget.idle_trip_used), (30, 10))
            self.assertIsNone(cp2.budget.energy_remaining)

            # 同轮被误换为 disabled 快照或新建空白预算 -> 仍保留已用量 30/10 且锁定
            task.shared_budget = BudgetSnapshot.disabled()
            rep3 = _partial_report()
            rep3.modules[1] = ModuleResult('mail', ModuleStatus.PARTIAL, '邮件', EvidenceLevel.LIVE_PARTIAL, actions=1, verified_actions=1)
            self.assertTrue(rec.on_progress(rep3))
            cp3 = self.store.load()
            self.assertTrue(cp3.budget.locked)
            self.assertEqual((cp3.budget.energy_used, cp3.budget.idle_trip_used), (30, 10))

            # 同轮恢复为同一持续累计预算对象（spent=60 >= 30）-> 正常推进到 60/30
            sb.energy.spent = 60
            sb.idle_trip.spent = 20
            task.shared_budget = sb
            rep4 = _partial_report()
            rep4.modules[1] = ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED, actions=1, verified_actions=1)
            self.assertTrue(rec.on_progress(rep4))
            cp4 = self.store.load()
            self.assertTrue(cp4.budget.confirmed)
            self.assertFalse(cp4.budget.locked)
            self.assertEqual((cp4.budget.energy_used, cp4.budget.energy_remaining), (60, 30))
        finally:
            rec.close()

        # 真正新开一轮（新建 recorder + 新轮空白预算）-> 不把上一轮已用量混账带入新轮
        new_sb = _SharedBudgetView(
            cfg,
            energy=_AccountView(90, 0, spent=0, balance=180),
            idle_trip=_AccountView(40, 0, spent=0, balance=100),
        )
        new_task = SimpleNamespace(config=cfg, shared_budget=new_sb, _build_skips=(), executor=None)
        new_rec = create_recorder_for_task(new_task, cfg, store=self.store, journal=self.journal, cycle_key='2026-12-27', account_digest='a1')
        self.assertTrue(new_rec.try_begin())
        try:
            self.assertTrue(new_rec.on_progress(_partial_report(), activated=True))
        finally:
            new_rec.close()
        cp_new = self.store.load()
        self.assertTrue(cp_new.budget.confirmed)
        self.assertFalse(cp_new.budget.locked)
        self.assertEqual((cp_new.budget.energy_used, cp_new.budget.energy_remaining), (0, 90))
        self.assertEqual((cp_new.budget.idle_trip_used, cp_new.budget.idle_trip_remaining), (0, 40))


@unittest.skipUnless(HAS_REAL_SHARED_BUDGET, '等待 #435 SharedBudget 合入主线后自动启用真实联调')
class RealSharedBudgetIntegrationTests(unittest.TestCase):
    """直接联合 #435 真实 SharedBudget / ResourceBudget 与临时 ActionJournal 验证全链路。"""

    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = CheckpointStore(self.tmp / 'daily-resume.json')
        self.journal = ActionJournal(self.tmp / 'daily-pending.json', self.tmp / 'estate-pending.txt')

    def test_real_shared_budget_three_states_reserve_lock_exhausted_and_restart_resume(self):
        from src.daily_flow.reward_budget import (
            ENABLED,
            ENERGY_LIMIT,
            ENERGY_RESERVE,
            TRIP_LIMIT,
            TRIP_RESERVE,
            ResourceBudget,
            SharedBudget,
        )

        base_cfg = {'城市地产': True, '邮件': True, '自动历练': True, '咖啡工坊': True, '保存执行报告': False}
        rep = _partial_report()

        # 1. 关闭：SharedBudget.start 返回 None；有明确 False 配置才标为 disabled，无配置标为 unconnected
        closed_cfg = {**base_cfg, ENABLED: False}
        self.assertIsNone(SharedBudget.start(closed_cfg))
        self.assertFalse(snapshot_shared_budget(SharedBudget.start(closed_cfg), config=closed_cfg).enabled)
        self.assertTrue(snapshot_shared_budget(SharedBudget.start(closed_cfg), config=None).enabled)
        self.assertFalse(snapshot_shared_budget(SharedBudget.start(closed_cfg), config=None).confirmed)

        # 2. 已启用 + 实读余额触底预留 + confirm_charge 未读余额预留 + 保存→重启恢复
        cfg = {
            **base_cfg,
            ENABLED: True,
            ENERGY_LIMIT: 120, ENERGY_RESERVE: 60,
            TRIP_LIMIT: 40, TRIP_RESERVE: 0,
        }
        sb = SharedBudget.start(cfg)
        self.assertIsNotNone(sb)
        # 消耗 30 精力后实读余额 60，恰好触底 60 预留
        self.assertTrue(sb.energy.begin('energy-1', 30, balance=90, authorized=30))
        self.assertTrue(sb.energy.confirm('energy-1', balance=60, verified=True))
        # 空闲行程通过 confirm_charge 确认 20（reserve=0，剩余 20 仍可确认）
        self.assertTrue(sb.idle_trip.begin('trip-1', 20, balance=80, authorized=20))
        self.assertTrue(sb.idle_trip.confirm_charge('trip-1', 20, verified=True))

        task = SimpleNamespace(config=cfg, shared_budget=sb, _build_skips=(), executor=None)
        rec = create_recorder_for_task(task, cfg, store=self.store, journal=self.journal, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec.try_begin())
        try:
            self.assertTrue(rec.on_progress(rep, activated=True))
        finally:
            rec.close()

        cp = self.store.load()
        self.assertEqual((cp.budget.energy_used, cp.budget.energy_remaining), (30, 0))
        self.assertEqual((cp.budget.idle_trip_used, cp.budget.idle_trip_remaining), (20, 20))

        # 3. 重启新建空白 SharedBudget.start(cfg) -> 必须拦截清零，已用额度维持 30/20，绝不放行消费
        restarted_blank = SharedBudget.start(cfg)
        m_blank = rdialog.inspect_resume(
            self.store,
            current_order=cp.order, current_config_digest=cp.config_digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='a1',
            current_budget=restarted_blank, journal=self.journal,
        )
        self.assertEqual(m_blank.effective_budget.source, 'restart_reset_blocked')
        self.assertEqual((m_blank.effective_budget.energy_used, m_blank.effective_budget.idle_trip_used), (30, 20))
        self.assertFalse(m_blank.can_execute_spending)

        # 4. 通过真实 ResourceBudget.resume(snapshot) 恢复后 -> 已用保留、精力耗尽（预留触底）跳过、空闲行程可续
        restarted_resumed = SharedBudget.start(cfg)
        restarted_resumed.energy = ResourceBudget.resume(sb.energy.snapshot())
        restarted_resumed.idle_trip = ResourceBudget.resume(sb.idle_trip.snapshot())
        m_resumed = rdialog.inspect_resume(
            self.store,
            current_order=cp.order, current_config_digest=cp.config_digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='a1',
            current_budget=restarted_resumed, journal=self.journal,
        )
        self.assertIn('自动历练（本轮额度已用尽）', m_resumed.budget_blocked_titles)
        self.assertIn('咖啡工坊', m_resumed.runnable_titles)

        # 5. 写入真实待核记录（无需手动调用 sb.check_records）-> 实时账本立即锁定
        self.journal.for_module('coffee').begin(
            ActionPlan('coffee', 'coffee_reward', 'result', 'coffee_claim', '咖啡领奖待核', mutating=True)
        )
        m_locked = rdialog.inspect_resume(
            self.store,
            current_order=cp.order, current_config_digest=cp.config_digest, current_config=cfg,
            current_cycle_key='2026-12-26', current_account_digest='a1',
            current_budget=restarted_resumed, journal=self.journal,
        )
        self.assertTrue(m_locked.effective_budget.locked)
        self.assertFalse(m_locked.can_execute_spending)
        self.assertIn('咖啡工坊', m_locked.pending_titles)

        # 6. 同一 recorder 使用真实 SharedBudget 落盘后暂失预算对象（None）保留本轮已用；真正新轮不混账
        journal2 = ActionJournal(self.tmp / 'daily-pending-r2.json', self.tmp / 'estate-pending-r2.txt')
        store2 = CheckpointStore(self.tmp / 'daily-resume-r2.json')
        cfg_r2 = {**base_cfg, ENABLED: True, ENERGY_LIMIT: 90, ENERGY_RESERVE: 0, TRIP_LIMIT: 40, TRIP_RESERVE: 0}
        sb_r2 = SharedBudget.start(cfg_r2)
        self.assertTrue(sb_r2.energy.begin('r2-e1', 30, balance=120, authorized=30))
        self.assertTrue(sb_r2.energy.confirm('r2-e1', balance=90, verified=True))
        t_r2 = SimpleNamespace(config=cfg_r2, shared_budget=sb_r2, _build_skips=(), executor=None)
        rec_r2 = create_recorder_for_task(t_r2, cfg_r2, store=store2, journal=journal2, cycle_key='2026-12-26', account_digest='a1')
        self.assertTrue(rec_r2.try_begin())
        try:
            self.assertTrue(rec_r2.on_progress(_partial_report(), activated=True))
            t_r2.shared_budget = None
            rep_lost = _partial_report()
            rep_lost.modules[1] = ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED, actions=1, verified_actions=1)
            self.assertTrue(rec_r2.on_progress(rep_lost))
            cp_lost = store2.load()
            self.assertEqual(cp_lost.budget.energy_used, 30)
            self.assertIsNone(cp_lost.budget.energy_remaining)
            self.assertFalse(cp_lost.budget.confirmed)
        finally:
            rec_r2.close()

        # 新开一轮使用全新 SharedBudget.start(cfg_r2) -> 不把上一轮已用 30 混入新轮
        t_r3 = SimpleNamespace(config=cfg_r2, shared_budget=SharedBudget.start(cfg_r2), _build_skips=(), executor=None)
        rec_r3 = create_recorder_for_task(t_r3, cfg_r2, store=store2, journal=journal2, cycle_key='2026-12-27', account_digest='a1')
        self.assertTrue(rec_r3.try_begin())
        try:
            self.assertTrue(rec_r3.on_progress(_partial_report(), activated=True))
        finally:
            rec_r3.close()
        cp_r3 = store2.load()
        self.assertEqual((cp_r3.budget.energy_used, cp_r3.budget.energy_remaining), (0, 90))
        self.assertTrue(cp_r3.budget.confirmed)


@unittest.skipUnless(HAS_OK, '需要 OK 和 Qt')
class BudgetPreviewRealConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(TemporaryDirectory())).resolve()

    def test_real_ok_config_show_resume_preview_blocks_when_shared_budget_key_missing_and_allows_when_explicitly_disabled(self):
        """真实 OK Config 传给 show_resume_preview：缺共享预算开关键时不误判关闭，显式关闭且全依据齐备才放行独立授权。"""
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication, QWidget
        from ok import og
        from ok.ui.qt.kit import Dialog
        from ok.util.config import Config
        from src.tasks.DailyUnifiedTask import DailyUnifiedTask

        QApplication.instance() or QApplication([])
        with patch.object(Config, 'config_folder', str(self.tmp)):
            executor = MagicMock(paused=True, current_task=None, exclusive_owner=None, basic_options={})
            daily = DailyUnifiedTask(executor=executor, app=None)
            daily.load_config()
            daily.config['保存执行报告'] = False
            daily.config['自动历练'] = True
            executor.onetime_tasks = [daily]

            store = CheckpointStore(rdialog.checkpoint_path_for(daily))
            journal = rdialog.journal_for(store.path)
            order, digest = plan_order_and_digest(daily.config, daily=daily)
            rep = _partial_report()
            store.save(from_daily_report(
                rep, order,
                cycle_key='2026-12-26', account_digest='acct_ok', config_digest=digest,
                budget=BudgetSnapshot(enabled=True, confirmed=False, source='unconnected'),
                stop_reason='f10',
            ))

            win = QWidget()
            win.resize(1000, 900)
            self.addCleanup(win.deleteLater)
            desk = MagicMock(task=daily)
            desk.window.return_value = win

            # 1. 当配置缺共享预算开关键（或显式启用但未提供预算对象）时，传入 current_budget=None 不得误判为已关闭
            if SHARED_BUDGET_ENABLED_KEY in daily.config:
                daily.config[SHARED_BUDGET_ENABLED_KEY] = True
                order, digest = plan_order_and_digest(daily.config, daily=daily)
                store.save(from_daily_report(
                    rep, order,
                    cycle_key='2026-12-26', account_digest='acct_ok', config_digest=digest,
                    budget=BudgetSnapshot(enabled=True, confirmed=False, source='unconnected'),
                    stop_reason='f10',
                ))

            with patch.object(og, 'app', SimpleNamespace(tr=lambda s: s), create=True), \
                    patch('src.daily_preset_dialog.busy', return_value=False), \
                    patch.object(Dialog, 'exec', return_value=False):
                model_missing = rdialog.show_resume_preview(
                    desk, store=store, journal=journal,
                    current_cycle_key='2026-12-26', current_account_digest='acct_ok',
                    current_budget=None,
                )
            self.assertFalse(model_missing.can_execute_spending)
            self.assertIn('自动历练', model_missing.budget_blocked_titles)
            executor.start.assert_not_called()

            # 2. 当配置明确关闭共享预算（False）且全部依据齐备时，即使 current_budget=None 也准确识别为 disabled（沿用独立授权）
            daily.config[SHARED_BUDGET_ENABLED_KEY] = False
            order_off, digest_off = plan_order_and_digest(daily.config, daily=daily)
            store.save(from_daily_report(
                rep, order_off,
                cycle_key='2026-12-26', account_digest='acct_ok', config_digest=digest_off,
                budget=BudgetSnapshot.disabled(),
                stop_reason='f10',
            ))
            with patch.object(og, 'app', SimpleNamespace(tr=lambda s: s), create=True), \
                    patch('src.daily_preset_dialog.busy', return_value=False), \
                    patch.object(Dialog, 'exec', return_value=False):
                model_off = rdialog.show_resume_preview(
                    desk, store=store, journal=journal,
                    current_cycle_key='2026-12-26', current_account_digest='acct_ok',
                    current_budget=None,
                )
            self.assertFalse(model_off.effective_budget.enabled)
            self.assertEqual(model_off.effective_budget.source, 'disabled')
            self.assertTrue(model_off.can_resume)
            self.assertTrue(model_off.can_execute_spending)
            executor.start.assert_not_called()


if __name__ == '__main__':
    unittest.main()
