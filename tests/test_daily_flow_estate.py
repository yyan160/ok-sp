from contextlib import ExitStack
from dataclasses import replace
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
import shutil
import sys
from threading import Event
from time import monotonic
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, ModuleStatus
from src.daily_flow.estate_runner import EstateCycleResult, run_estate_cycle
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.journal import ActionJournal, NoPendingJournal
from src.daily_flow.modules.estate import ESTATE_ALLOWED_ACTIONS, EstateModule
from src.estate import CITY, HOME, MENU, View
from src.estate_run import BONUS, ESC, INCOME, EstateRun, button


class Stopped(Exception):
    pass


class Exiting(Exception):
    pass


def _load_task_module():
    import src
    from src import tasks

    class Base:
        def __init__(self):
            self.default_config, self.config_type, self.config_description = {}, {}, {}  # 与 OK BaseTask 一致
            self.exit_after_task = False
            self.executor = SimpleNamespace(check_enabled=Mock(), exit_event=Event())
            self.info_set, self.sleep = Mock(), Mock()
            self.log_info, self.log_warning = Mock(), Mock()

        def next_frame(self):
            return self.executor.next_frame()

    ok, kit, errors = (ModuleType(name) for name in ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions'))
    ok.BaseTask = Base
    ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=Mock())))
    errors.FinishedException, errors.TaskDisabledException = Exiting, Stopped
    kit.icon = lambda name: name
    stubs = {'ok': ok, 'ok.ui.qt.kit': kit, 'ok.task.exceptions': errors}
    with ExitStack() as cleanup:
        # 只还原替身涉及的键。整表回滚会留下陈旧的父包属性，产生两份 SharedBudget 类。
        for key in (*stubs, 'src.tasks.BaseSPTask'):
            if key in sys.modules:
                cleanup.callback(sys.modules.__setitem__, key, sys.modules[key])
            else:
                cleanup.callback(sys.modules.pop, key, None)
        cleanup.enter_context(patch.object(tasks, 'BaseSPTask', None, create=True))
        sys.modules.update(stubs)
        sys.modules.pop('src.tasks.BaseSPTask', None)
        file = Path(src.__file__).parent / 'tasks' / 'DailyUnifiedTask.py'
        spec = importlib.util.spec_from_file_location('test_daily_unified_entry', file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, ok.og.my_app.ready.emit


def load_task():
    module, emit = _load_task_module()
    obj = module.DailyUnifiedTask()
    obj.config = dict(obj.default_config)
    return obj, emit


class FakeWindow:
    def __init__(self, hwnd=7):
        self.hwnd = hwnd
        self.visible_monitors = []


class FakeDriver:
    def __init__(self):
        self.target = 7
        self.size = (1920, 1080)
        self.hwnd_window = FakeWindow(self.target)
        self.pending = None
        self.sent = []
        self.confirmations = []

    def check(self):
        return True

    def send(self, action, boxes):
        self.sent.append(action)
        if action in (BONUS, INCOME):
            self.pending = action

    def confirmed(self, action):
        self.confirmations.append(action)
        self.pending = None


class FakeExecutor:
    def __init__(self, driver):
        self.interaction = SimpleNamespace(estate_input=lambda: driver, foreground_input=lambda: driver)
        self.method = SimpleNamespace(hwnd_window=driver.hwnd_window)
        self._last_frame_time = 0.0
        self.next_frame = Mock(side_effect=self._frame)
        self.check_enabled = Mock()
        self.exit_event = Event()

    def _frame(self):
        import numpy as np  # 任务取画面时会看一眼有没有弹窗，要给真的画面
        self._last_frame_time += 0.01
        return np.zeros((1080, 1920, 3), np.uint8)


class FakeEstateRun:
    last_income_status_only = None

    def __init__(self, now, stop_uncertain=False, allow_single_column_extra=None, *, income_status_only=False, cooldown_only=False):
        FakeEstateRun.last_cooldown_only = cooldown_only
        FakeEstateRun.last_income_status_only = income_status_only
        self.finished = False
        self.home = False
        self.pending = None
        self.deadline = now + 30
        self.notes = []
        self.incomplete_evidence = False
        self.skipped_cooldown = False
        self.step = 0

    def tick(self, view, now, *, real_now=None):
        if self.step == 0:
            self.step = 1
            self.pending = INCOME
            return INCOME
        if self.step == 1:
            self.step = 2
            self.pending = None
            return None
        self.finished = True
        self.home = True
        return None

    def report(self, scope):
        return '城市地产 · ' + scope


def income_boxes():
    return [
        SimpleNamespace(name=CITY, center=lambda: (400, 580)),
        SimpleNamespace(name='地产', center=lambda: (500, 580)),
        SimpleNamespace(name=INCOME, center=lambda: (360, 112)),
    ]


def configure_estate_only(task):
    task.config.update({
        '自动执行授权': True, '城市地产': True, '活动签到': False, '声望奖励': False, '成就奖励': False,
        '城中漫游/足迹': False, '邮件': False, '历练': False, '保存执行报告': False, '侦探行令': False,
    })


def replay(sequence):
    views = iter(sequence)

    def next_image():
        return next(views), income_boxes(), []
    return next_image


def shared_cycle(source, flow, driver, *, live=False, allowed_actions=None):
    task = SimpleNamespace(info_set=Mock(), log_info=Mock(), sleep=Mock())
    next_image = source if callable(source) else replay(source)
    lease = WindowLeaseManager().acquire()
    try:
        gateway = ActionGateway(task, NoPendingJournal())
        cycle = run_estate_cycle(
            task, flow, driver, next_image, gateway=gateway, lease=lease,
            live=live, scope='test', allowed_actions=allowed_actions)
        return cycle, task
    finally:
        lease.release()


def legacy_cycle(source, flow, driver, *, live=False):
    task = SimpleNamespace(info_set=Mock(), log_info=Mock(), sleep=Mock())
    next_image = source if callable(source) else replay(source)
    try:
        while not flow.finished:
            view, boxes, _ = next_image()
            pending = flow.pending
            action = flow.tick(view, monotonic())
            if pending and pending != flow.pending:
                driver.confirmed(pending)
            if action:
                if live and action != ESC:
                    current, fresh, _ = next_image()
                    if (current != view or not button(action, fresh)
                            or monotonic() > flow.deadline):
                        raise RuntimeError('点击前页面或目标变化，本次未点击。')
                    boxes = fresh
                driver.send(action, boxes)
            if not flow.finished:
                task.sleep(.15)
    except (RuntimeError, OSError) as error:
        flow.notes.append(str(error))
        if getattr(driver, 'pending', None):
            flow.notes.append('未核实提交结果，停止领取。')
        task.log_info(str(error))
    return (flow.report('test'), flow.home, flow.pending,
            list(driver.sent), list(driver.confirmations))


class WindowDriver(FakeDriver):
    def __init__(self, window):
        super().__init__()
        self.window = window

    def send(self, action, boxes):
        super().send(action, boxes)
        self.window.advance(action)


class FakeLiveWindow:
    def __init__(self):
        self.view = View(HOME)

    def next_image(self):
        return self.view, income_boxes(), []

    def advance(self, action):
        page = self.view.page
        if action == ESC:
            if page == '城市地产':
                self.view = View(CITY)
            else:
                self.view = View({HOME: MENU, CITY: MENU, MENU: HOME}.get(page, HOME))
        elif action == CITY:
            self.view = View(CITY)
        elif action == '地产':
            self.view = View('城市地产', (33, 0), (1, 0), (90, 40), True, None,
                             (10, 30), 1, False, False)
        elif action == INCOME:
            self.view = replace(self.view, amount=(0, 0), balance=(123, 40),
                                available=False, cooldown=299)


def standard_views():
    start = View('城市地产', (33, 0), (1, 0), (90, 40), True, None, (10, 30), 1, False, False)
    paid = replace(start, amount=(0, 0), balance=(123, 40), available=False, cooldown=299)
    return ([View(HOME), View(HOME), View(MENU), View(MENU), View(CITY), View(CITY),
             start, start, paid, paid, View(CITY), View(CITY), View(MENU), View(MENU),
             View(HOME), View(HOME)])


class DailyUnifiedEstateTests(unittest.TestCase):
    def setUp(self):
        # 断点默认与用户配置同目录。模拟任务和结果窗口不能读写真实断点或相互带入旧结果。
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('src.daily_flow.daily_checkpoint_runtime.DEFAULT_CHECKPOINT_PATH',
                                folder / 'daily-resume.json'))
        # 此处的模拟窗口只包含地产画面。战斗设置路径由独立用例覆盖。
        self.enterContext(patch('src.daily_flow.battle_mode.ensure_simple'))

    def test_unauthorized_task_sends_no_input_and_emits_report(self):
        task, emit = load_task()
        task.config.update({'自动执行授权': False, '保存执行报告': False})
        task.executor.next_frame = Mock()
        task.run()
        task.executor.next_frame.assert_not_called()
        observation = emit.call_args.args[1]
        self.assertEqual(observation.page, '一键日常')
        self.assertTrue(observation.items)
        self.assertTrue(all(item.value == 'not_authorized' for item in observation.items))

    def test_authorized_task_uses_fake_executor_driver_and_frames(self):
        task, emit = load_task()
        driver = FakeDriver()
        task.executor = FakeExecutor(driver)
        configure_estate_only(task)
        with patch('src.daily_flow.modules.estate.EstateRun', FakeEstateRun), \
                patch('src.daily_flow.modules.estate._read_estate',
                      return_value=(View(HOME), income_boxes(), [])):
            task.run()
        self.assertEqual(driver.sent, [INCOME])
        self.assertEqual(driver.confirmations, [INCOME])
        self.assertIs(FakeEstateRun.last_income_status_only, True)
        self.assertIs(FakeEstateRun.last_cooldown_only, True)
        observation = emit.call_args.args[1]
        self.assertEqual(len(observation.items), 1)
        self.assertEqual(observation.items[0].name, '城市地产')
        self.assertEqual(observation.items[0].value, 'completed')
        self.assertGreaterEqual(task.executor.next_frame.call_count, 3)

    def test_open_menu_start_enters_city_without_esc(self):
        task, emit = load_task()
        window = FakeLiveWindow()
        window.view = View(MENU)
        driver = WindowDriver(window)
        task.executor = FakeExecutor(driver)
        configure_estate_only(task)
        with patch('src.daily_flow.modules.estate._read_estate',
                   side_effect=lambda *_: window.next_image()):
            task.run()
        self.assertEqual(driver.sent, [CITY, '地产', INCOME, ESC, ESC, ESC])
        self.assertEqual(driver.confirmations, [INCOME])
        self.assertEqual(window.view.page, HOME)
        self.assertEqual(emit.call_args.args[1].items[0].value, 'completed')

    def test_unstable_or_invalid_menu_does_not_send_input(self):
        menu = (View(MENU), income_boxes(), [])
        for second in ((View(HOME), income_boxes(), []), (View(MENU), [], []),
                       (View(MENU), income_boxes()*2, [])):
            task, _ = load_task()
            driver = FakeDriver()
            task.executor = FakeExecutor(driver)
            configure_estate_only(task)
            with patch('src.daily_flow.modules.estate._read_estate', side_effect=[menu, second]):
                task.run()
            self.assertEqual(driver.sent, [])

    def test_city_start_does_not_send_input(self):
        task, emit = load_task()
        driver = FakeDriver()
        task.executor = FakeExecutor(driver)
        configure_estate_only(task)
        with patch('src.daily_flow.modules.estate.EstateRun', FakeEstateRun), \
                patch('src.daily_flow.modules.estate._read_estate',
                      return_value=(View(CITY), income_boxes(), [])):
            task.run()
        self.assertEqual(driver.sent, [])
        observation = emit.call_args.args[1]
        self.assertEqual(observation.items[0].name, '城市地产')
        self.assertEqual(observation.items[0].state, '未知')

    def test_cancel_during_ocr_prevents_input(self):
        task, _ = load_task()
        driver = FakeDriver()
        task.executor = FakeExecutor(driver)
        configure_estate_only(task)

        def cancel(_task, _frame, _threshold):
            task.executor.exit_event.set()
            return View(HOME), income_boxes(), []

        with patch('src.daily_flow.modules.estate._read_estate', side_effect=cancel):
            with self.assertRaises(Exiting):
                task.run()
        self.assertEqual(driver.sent, [])

    def test_duplicate_frame_rejected(self):
        gate = FrameGate()
        executor = SimpleNamespace(_last_frame_time=10.0)
        frame = object()
        gate.accept(frame, executor)
        with self.assertRaises(RuntimeError):
            gate.accept(frame, executor)
        with self.assertRaises(RuntimeError):
            gate.accept(object(), executor)
        executor._last_frame_time = 10.1
        # #69：同一缓存对象即使读取时间前进也不是独立新帧。
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            gate.accept(frame, executor)
        fresh = object()
        self.assertIs(gate.accept(fresh, executor), fresh)
        no_stamp = FrameGate()
        fake = object()
        no_stamp.accept(fake, SimpleNamespace())
        with self.assertRaises(RuntimeError):
            no_stamp.accept(fake, SimpleNamespace())

    def test_frame_gate_checks_raw_client_size_before_scaling(self):
        gate = FrameGate()
        frame = SimpleNamespace(shape=(720, 1280, 3))
        self.assertIs(gate.accept(frame, client_size=(1280, 720)), frame)
        with self.assertRaisesRegex(RuntimeError, '不一致'):
            FrameGate().accept(frame, client_size=(1920, 1080))
        with self.assertRaisesRegex(RuntimeError, '不是 16:9'):
            FrameGate().accept(SimpleNamespace(shape=(800, 1280, 3)),
                               client_size=(1280, 800))

    def test_real_estate_run_through_shared_runner(self):
        driver = FakeDriver()
        flow = EstateRun(monotonic(), stop_uncertain=False)
        cycle, _ = shared_cycle(standard_views(), flow, driver,
                                allowed_actions=ESTATE_ALLOWED_ACTIONS)
        self.assertTrue(cycle.home)
        self.assertEqual(cycle.error, '')
        self.assertEqual(cycle.mutating_actions, 1)
        self.assertEqual(cycle.verified_actions, 1)
        self.assertEqual(driver.sent, [ESC, CITY, '地产', INCOME, ESC, ESC, ESC])
        self.assertEqual(driver.confirmations, [INCOME])

    def test_original_and_shared_runner_equivalence(self):
        legacy_driver, shared_driver = FakeDriver(), FakeDriver()
        legacy = legacy_cycle(standard_views(), EstateRun(monotonic()), legacy_driver)
        shared, _ = shared_cycle(standard_views(), EstateRun(monotonic()), shared_driver)
        self.assertEqual(legacy, (shared.report, shared.home, shared.pending,
                                  shared_driver.sent, shared_driver.confirmations))

    def test_live_shared_cycle_equivalence(self):
        legacy_window = FakeLiveWindow()
        legacy_driver = WindowDriver(legacy_window)
        legacy = legacy_cycle(legacy_window.next_image,
                              EstateRun(monotonic(), stop_uncertain=True), legacy_driver, live=True)
        shared_window = FakeLiveWindow()
        shared_driver = WindowDriver(shared_window)
        shared, _ = shared_cycle(shared_window.next_image,
                                 EstateRun(monotonic(), stop_uncertain=True), shared_driver,
                                 live=True, allowed_actions=ESTATE_ALLOWED_ACTIONS)
        self.assertEqual(legacy, (shared.report, shared.home, shared.pending,
                                  shared_driver.sent, shared_driver.confirmations))
        self.assertEqual(shared_driver.sent, [ESC, CITY, '地产', INCOME, ESC, ESC, ESC])
        self.assertEqual(shared_driver.confirmations, [INCOME])

    def test_unverified_action_blocked(self):
        milestone = View('城市地产', (0, 0), (1, 0), (90, 40), False, 100,
                         (10, 30), 1, False, True)
        sequence = [View(HOME), View(HOME), View(MENU), View(MENU), View(CITY), View(CITY),
                    milestone, milestone, View(CITY), View(CITY), View(MENU), View(MENU),
                    View(HOME), View(HOME)]
        driver = FakeDriver()
        cycle, _ = shared_cycle(sequence, EstateRun(monotonic()), driver,
                                allowed_actions=ESTATE_ALLOWED_ACTIONS)
        self.assertNotIn(BONUS, driver.sent)
        self.assertEqual(cycle.locked_actions, (BONUS,))
        self.assertTrue(cycle.home)
        self.assertIn('已锁定', '；'.join(cycle.notes))

    def test_unknown_milestone_marks_incomplete_not_completed(self):
        start = View('城市地产', (33, 0), (1, 0), (90, 40), True, None,
                     (10, 30), 1, False, None)
        paid = replace(start, amount=(0, 0), balance=(123, 40), available=False, cooldown=299)
        sequence = [View(HOME), View(HOME), View(MENU), View(MENU), View(CITY), View(CITY),
                    start, start, paid, paid, View(CITY), View(CITY), View(MENU), View(MENU),
                    View(HOME), View(HOME)]
        driver = FakeDriver()
        cycle, _ = shared_cycle(sequence, EstateRun(monotonic()), driver,
                                allowed_actions=ESTATE_ALLOWED_ACTIONS)
        self.assertTrue(cycle.incomplete_evidence)
        self.assertTrue(cycle.home)
        result = EstateModule()._result(cycle, SimpleNamespace(home=True))
        self.assertEqual(result.status, ModuleStatus.PARTIAL)

    def test_fresh_page_changed_before_esc(self):
        driver = FakeDriver()
        cycle, _ = shared_cycle([View(HOME), View(HOME), View(MENU)],
                                EstateRun(monotonic()), driver, live=True)
        self.assertEqual(driver.sent, [])
        self.assertIn('返回前页面变化', cycle.error)

    def test_incomplete_partial_and_locked_reporting(self):
        module = EstateModule()
        flow = SimpleNamespace(home=True)
        base = dict(report='', home=True, pending=None, actions=0, mutating_actions=0,
                    verified_actions=0)
        self.assertEqual(module._result(EstateCycleResult(**base, incomplete_evidence=True), flow).status,
                         ModuleStatus.UNCONFIRMED)
        self.assertEqual(module._result(EstateCycleResult(**base, skipped_cooldown=True), flow).status,
                         ModuleStatus.SKIPPED_COOLDOWN)
        self.assertEqual(module._result(EstateCycleResult(**base), flow).status,
                         ModuleStatus.SKIPPED_NO_WORK)
        self.assertEqual(module._result(EstateCycleResult(
            **{**base, 'mutating_actions': 1, 'verified_actions': 1}, locked_actions=(BONUS,)), flow).status,
            ModuleStatus.PARTIAL)
        self.assertEqual(module._result(EstateCycleResult(
            **{**base, 'mutating_actions': 1, 'verified_actions': 1}, incomplete_evidence=True), flow).status,
            ModuleStatus.PARTIAL)

    def test_local_journal_ignores_live_pending_files(self):
        tmp = Path(__file__).resolve().parent / '.tmp-local-pending'
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir()
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / 'estate.txt').write_text('live pending', encoding='utf8')
        journal = ActionJournal(tmp / 'daily.json', tmp / 'estate.txt')
        with self.assertRaises(RuntimeError):
            journal.assert_clear()
        task = SimpleNamespace(info_set=Mock(), log_info=Mock(), sleep=Mock())
        driver = FakeDriver()
        lease = WindowLeaseManager().acquire()
        try:
            gateway = ActionGateway(task, NoPendingJournal())
            receipt = gateway.dispatch(
                ActionPlan('estate', 'a1', HOME, ESC, '导航', timeout=5.0), lease,
                driver=driver, observe_fresh=lambda: (View(HOME), income_boxes()),
                target_ok=lambda *_: True, driver_managed_pending=True)
            self.assertTrue(receipt.dispatched)
        finally:
            lease.release()
        self.assertEqual(driver.sent, [ESC])

    def test_uncertain_claim_keeps_real_pending_and_hides_stale_entry_diagnosis(self):
        """#400 保护：未到账/证据不足时保留真实待核验记录、不重试领取，且不把入页旧拒绝带入结果诊断。"""
        before = View('城市地产', (192558, 8462), (144, 24), (720, 399950), True, None, (50000, 30000), 6, False, False)
        only_cd = replace(before, amount=(192558, 8462), available=False, cooldown=299)
        flow = EstateRun(0.0, stop_uncertain=True, income_status_only=True)
        flow.last_reject = ('入页确认', '标题证据缺失', 3, 3, 18.7)
        flow.expected = '城市地产'
        flow.tick(before, 0.2)
        self.assertEqual(flow.tick(before, 0.4), INCOME)
        flow.dispatched(INCOME, 0.4)
        flow.tick(only_cd, 1.4)
        flow.tick(replace(only_cd, cooldown=298), 2.2)
        flow.tick(replace(only_cd, cooldown=290), 11.0)
        self.assertEqual(flow.pending, INCOME)
        self.assertEqual(flow.diagnosis(current_only=True), '')
        self.assertIn('入页确认最后拒绝', flow.diagnosis(current_only=False))

        task = SimpleNamespace(info_set=Mock(), log_info=Mock())
        EstateModule._record(task, flow)
        task.log_info.assert_not_called()

        res = EstateModule()._result(
            EstateCycleResult(report=flow.report(), home=False, pending=INCOME, actions=1,
                              mutating_actions=1, verified_actions=0, error='当前可领取结果不明，停止领取，不再提交。'),
            flow,
        )
        self.assertEqual(res.status, ModuleStatus.UNCERTAIN)
        self.assertNotIn('入页确认最后拒绝', res.note)

    def test_bonus_fresh_read_allows_natural_amount_growth_and_rejects_anomalies(self):
        boxes_with_bonus = income_boxes() + [SimpleNamespace(name=BONUS, center=lambda: (120, 400))]
        bonus_ready = View('城市地产', (10339, 394), (211, 8), (44160, 801894), True, None,
                           (20000, 10000), 6, False, True)
        bonus_fresh_ok = replace(bonus_ready, amount=(10346, 394))
        bonus_paid = replace(bonus_fresh_ok, amount=(10352, 394), balance=(64160, 811894),
                             milestone=(50000, 30000), milestone_ready=False)
        income_zero = replace(bonus_paid, amount=(0, 0), available=False, cooldown=299)
        income_zero2 = replace(income_zero, cooldown=298)

        def run_with_step(seq, step=1.8):
            now = [100.0]
            clock = lambda: now[0]
            views = iter(seq)

            def read():
                now[0] += step
                return next(views), boxes_with_bonus, []

            driver = FakeDriver()
            with patch('src.daily_flow.estate_runner.monotonic', clock), \
                    patch('src.daily_flow.reconnect.wall_time', clock):
                cycle, _ = shared_cycle(
                    read,
                    EstateRun(clock(), stop_uncertain=True, income_status_only=True),
                    driver, live=True, allowed_actions=ESTATE_ALLOWED_ACTIONS | {BONUS},
                )
            return cycle, driver

        # 1) 可领态领取里程碑：点击前复读收益自然涨 7 点应放行，随后继续领完普通收益
        seq = [
            View(HOME), View(HOME), View(HOME),
            View(MENU), View(MENU), View(MENU),
            View(CITY), View(CITY), View(CITY),
            bonus_ready, bonus_ready, bonus_fresh_ok,
            bonus_paid, bonus_paid, bonus_paid,
            income_zero, income_zero2, replace(income_zero2, cooldown=296),
            View(CITY), View(CITY), View(CITY),
            View(MENU), View(MENU), View(MENU),
            View(HOME), View(HOME),
        ]
        cycle, driver = run_with_step(seq)
        self.assertEqual(cycle.error, '')
        self.assertTrue(cycle.home)
        self.assertEqual(driver.sent, [ESC, CITY, '地产', BONUS, INCOME, ESC, ESC, ESC])
        self.assertEqual(driver.confirmations, [BONUS, INCOME])

        # 2) 冷却中领取里程碑：冷却递减且收益自然增长也放行
        cool_bonus = replace(bonus_ready, amount=(214, 12), available=False, cooldown=240)
        cool_fresh = replace(cool_bonus, amount=(221, 12), cooldown=239)
        cool_paid = replace(cool_fresh, amount=(228, 12), balance=(64160, 811894),
                            milestone=(50000, 30000), milestone_ready=False, cooldown=238)
        cool_paid2 = replace(cool_paid, amount=(235, 12), cooldown=237)
        seq_cd = [
            View(HOME), View(HOME), View(HOME),
            View(MENU), View(MENU), View(MENU),
            View(CITY), View(CITY), View(CITY),
            cool_bonus, cool_bonus, cool_fresh,
            cool_paid, cool_paid2, replace(cool_paid2, amount=(242, 12), cooldown=236),
            View(CITY), View(CITY), View(CITY),
            View(MENU), View(MENU), View(MENU),
            View(HOME), View(HOME),
        ]
        cycle_cd, driver_cd = run_with_step(seq_cd)
        self.assertEqual(cycle_cd.error, '')
        self.assertTrue(cycle_cd.home)
        self.assertEqual(driver_cd.sent, [ESC, CITY, '地产', BONUS, ESC, ESC, ESC])

        # 3) 异常变化（余额变动、收益回退、超速率跳涨、里程碑失亮）均阻止点击
        for label, bad_fresh in (
            ('余额变化', replace(bonus_ready, balance=(44161, 801894))),
            ('收益回退', replace(bonus_ready, amount=(10330, 394))),
            ('超速率跳涨', replace(bonus_ready, amount=(10900, 394))),
            ('里程碑状态变化', replace(bonus_ready, milestone_ready=False)),
        ):
            with self.subTest(label=label):
                seq_bad = [
                    View(HOME), View(HOME), View(HOME),
                    View(MENU), View(MENU), View(MENU),
                    View(CITY), View(CITY), View(CITY),
                    bonus_ready, bonus_ready, bad_fresh,
                ]
                cycle_bad, driver_bad = run_with_step(seq_bad)
                self.assertEqual(driver_bad.sent, [ESC, CITY, '地产'])
                self.assertIn('点击前页面或目标变化', cycle_bad.error)


if __name__ == '__main__':
    unittest.main()
