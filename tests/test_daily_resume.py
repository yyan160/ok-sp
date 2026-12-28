"""#15 一键日常被弹窗或失焦打断后继续：合成测试，不连接游戏。"""
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.journal import ActionJournal
from src.daily_flow.orchestrator import MAX_RESUMES, DailyOrchestrator
from src.daily_flow.window_retry import (INTERRUPTIONS, WindowTemporarilyBlocked, blocked,
                                         hard_stop, wait_until_ready)

ROOT = Path(__file__).resolve().parents[1]


class Driver:
    def __init__(self):
        self.pending = None
        self.calls = []

    def send(self, action, boxes):
        self.calls.append(action)


class Step:
    """按脚本运行的模块。script 中每项代表一次运行：
    'ok' 完成；'popup' 弹窗打断后抛出；'popup_result' 打断后由模块自己转成失败结果；
    'sent_then_popup' 已发出领取后被打断；'f10' 打断后又按下 F10。
    """

    def __init__(self, module_id, script, driver=None):
        self.module_id = module_id
        self.title = module_id
        self.config_key = module_id
        self.order = 0
        self.evidence_level = EvidenceLevel.LIVE_VERIFIED
        self.script = list(script)
        self.calls = 0
        self.driver = driver or Driver()

    def ok(self):
        return ModuleResult(self.module_id, ModuleStatus.COMPLETED, self.title,
                            self.evidence_level, returned_home=True, actions=1, verified_actions=1)

    def run(self, task, lease, gateway):
        self.calls += 1
        step = self.script.pop(0) if self.script else 'ok'
        if step == 'ok':
            return self.ok()
        if step == 'popup':
            raise blocked('所选窗口不在前台，已停止输入。')
        if step == 'popup_result':
            blocked('目标被遮挡，停止点击。')
            return ModuleResult(self.module_id, ModuleStatus.FAILED, self.title, self.evidence_level,
                                note='WindowTemporarilyBlocked，本项已停止', returned_home=False)
        if step == 'sent_then_popup':
            gateway.dispatch(ActionPlan(self.module_id, 'claim', 'HOME', 'claim', '领取', mutating=True),
                             lease, driver=self.driver,
                             observe_fresh=lambda: (SimpleNamespace(page='HOME'), ()),
                             target_ok=lambda *_: True)
            raise blocked('所选窗口不在前台，已停止输入。')
        if step == 'popup_home':
            blocked('所选窗口不在前台，已停止输入。')
            return ModuleResult(self.module_id, ModuleStatus.FAILED, self.title, self.evidence_level,
                                note='本项已停止，已回主界面', returned_home=True, actions=2, verified_actions=2)
        if step == 'f10':
            blocked('所选窗口不在前台，已停止输入。')
            raise hard_stop('按下 F10，停止本次前台操作')
        raise AssertionError(step)


class OrchestratorCase(unittest.TestCase):
    def setUp(self):
        self.tmp = ROOT / 'tests' / ('.tmp-' + self._testMethodName)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.journal = ActionJournal(self.tmp / 'daily.json', self.tmp / 'estate.txt')
        self.gateway = ActionGateway(SimpleNamespace(), self.journal)
        self.waits = []
        self.recovered = []
        self.info = {}
        INTERRUPTIONS.clear()

    def run_daily(self, modules, ready=True):
        drivers = [m.driver for m in modules]

        def wait(lease, gateway):
            # 等待期间不得有任何输入。
            before = [len(d.calls) for d in drivers]
            self.waits.append(gateway)
            result = ready() if callable(ready) else ready
            self.assertEqual([len(d.calls) for d in drivers], before)
            return result

        task = SimpleNamespace(wait_window_ready=wait, info_set=self.info.__setitem__,
                               recover_daily=lambda *args: self.recovered.append(args) or None)
        return DailyOrchestrator(task, modules, self.gateway, config={'自动执行授权': True},
                                 lease_manager=WindowLeaseManager()).run()


class OrchestratorResumeTests(OrchestratorCase):
    def test_brief_popup_resumes_same_step_without_rerunning_earlier_steps(self):
        first, second, third = Step('签到', ['ok']), Step('邮件', ['popup', 'ok']), Step('漫游', ['ok'])
        report = self.run_daily([first, second, third])
        self.assertEqual((first.calls, second.calls, third.calls), (1, 2, 1))
        self.assertEqual(len(self.waits), 1)
        self.assertEqual(report.overall_status, 'completed')
        self.assertTrue(any('从该项继续' in note for note in report.notes))

    def test_module_that_converts_the_error_to_a_result_also_resumes(self):
        step = Step('签到', ['popup_result', 'ok'])
        report = self.run_daily([step])
        self.assertEqual(step.calls, 2)
        self.assertEqual(report.overall_status, 'completed')

    def test_lasting_popup_stops_without_input_or_recovery(self):
        step, following = Step('邮件', ['popup']), Step('漫游', ['ok'])
        report = self.run_daily([step, following], ready=False)
        self.assertEqual((step.calls, following.calls), (1, 0))
        self.assertEqual(self.recovered, [])
        self.assertIn('窗口持续遮挡或失焦', report.modules[0].note)
        self.assertEqual(report.overall_status, 'not_returned')

    def test_sent_claim_is_never_repeated_after_interruption(self):
        step, following = Step('邮件', ['sent_then_popup', 'ok']), Step('漫游', ['ok'])
        report = self.run_daily([step, following])
        self.assertEqual(step.driver.calls, ['claim'])  # 只发出一次
        self.assertEqual((step.calls, following.calls), (1, 0))
        self.assertEqual(self.waits, [])
        self.assertTrue(report.pending)
        self.assertEqual(report.overall_status, 'uncertain')
        self.assertTrue(self.journal.has_pending())

    def test_pending_created_while_waiting_stops(self):
        step = Step('邮件', ['popup', 'ok'])

        def ready():
            plan = ActionPlan('other', 'x', 'HOME', 'x', '外部提交', mutating=True)
            self.journal.begin(plan)
            return True

        report = self.run_daily([step], ready=ready)
        self.assertEqual(step.calls, 1)
        self.assertTrue(report.pending)

    def test_f10_or_user_input_is_not_resumed(self):
        step = Step('邮件', ['f10', 'ok'])
        report = self.run_daily([step])
        self.assertEqual(step.calls, 1)
        self.assertEqual(self.waits, [])
        self.assertEqual(report.modules[0].status, ModuleStatus.FAILED)

    def test_plain_failure_is_not_retried(self):
        class Broken(Step):
            def run(self, task, lease, gateway):
                self.calls += 1
                raise RuntimeError('模板缺失')
        step = Broken('邮件', [])
        self.run_daily([step])
        self.assertEqual(step.calls, 1)
        self.assertEqual(self.waits, [])

    def test_repeated_popups_are_bounded(self):
        step = Step('邮件', ['popup'] * (MAX_RESUMES + 5))
        report = self.run_daily([step])
        self.assertEqual(step.calls, MAX_RESUMES + 1)
        self.assertEqual(len(self.waits), MAX_RESUMES)
        self.assertTrue(any('多次' in note for note in report.notes))

    def test_counts_from_interrupted_attempts_are_kept(self):
        class Partial(Step):
            def run(self, task, lease, gateway):
                self.calls += 1
                if self.calls == 1:
                    blocked('所选窗口不在前台，已停止输入。')
                    return ModuleResult(self.module_id, ModuleStatus.PARTIAL, self.title, self.evidence_level,
                                        returned_home=False, actions=2, verified_actions=2)
                return self.ok()
        report = self.run_daily([Partial('漫游', [])])
        self.assertEqual((report.action_count, report.verified_count), (3, 3))


class ReceiptCountTests(OrchestratorCase):
    """#105 计数交接：带回执身份的结果按身份合并；普通模块的恢复计数与改动前逐一相同。"""

    # (脚本, 窗口能否恢复) -> (总览动作, 总览核验, 本项动作, 本项核验, 运行次数)；数值取自改动前的编排器。
    GOLDEN = (
        (('popup_home', 'ok'), True, (3, 3, 1, 1, 2)),
        (('popup_result', 'ok'), True, (1, 1, 1, 1, 2)),
        (('popup', 'popup_home', 'ok'), True, (3, 3, 1, 1, 3)),
        (('popup_home',), False, (2, 2, 2, 2, 1)),
        (('popup_home',) * (MAX_RESUMES + 1), True, (6, 6, 2, 2, MAX_RESUMES + 1)),
        (('ok',), True, (1, 1, 1, 1, 1)),
    )

    def test_other_modules_resume_counts_unchanged(self):
        for name in ('signin', 'mail', 'roam', 'detective', 'estate'):
            for script, ready, expected in self.GOLDEN:
                with self.subTest(module=name, script=script, ready=ready):
                    INTERRUPTIONS.clear()
                    step = Step(name, script)
                    report = self.run_daily([step], ready=ready)
                    module = report.modules[0]
                    self.assertEqual((report.action_count, report.verified_count, module.actions,
                                      module.verified_actions, step.calls), expected)

    def test_receipt_ids_merge_and_plain_counts_add(self):
        class Receipts(Step):
            def run(self, task, lease, gateway):
                self.calls += 1
                kind, ids = self.script.pop(0)
                if kind == 'crash':
                    raise ValueError('识别异常')
                if kind == 'plain':  # 没有回执身份的结果：自身计数照加
                    return ModuleResult(self.module_id, ModuleStatus.FAILED, self.title, self.evidence_level,
                                        returned_home=False, actions=1, verified_actions=0)
                blocked('所选窗口不在前台，已停止输入。')
                result = ModuleResult(self.module_id, ModuleStatus.FAILED, self.title, self.evidence_level,
                                      returned_home=False, actions=len(ids), verified_actions=len(ids))
                result.submitted_receipts = result.verified_receipts = frozenset(ids)
                return result
        cases = (
            # 重进又带回 a 并新增 b；之后异常结果没有回执身份，仍保留并集。
            ([('blocked', {'a'}), ('blocked', {'a', 'b'}), ('crash', None)], (2, 2)),
            # 各次回执不同也不丢；无身份结果的自身计数加在并集之上。
            ([('blocked', {'a'}), ('blocked', {'b'}), ('plain', None)], (3, 2)),
        )
        for script, expected in cases:
            with self.subTest(script=script):
                INTERRUPTIONS.clear()
                step = Receipts('training', script)
                report = self.run_daily([step])
                self.assertEqual(step.calls, 3)
                self.assertEqual((report.action_count, report.verified_count), expected)
                self.assertEqual((report.modules[0].actions, report.modules[0].verified_actions), expected)


class ResultViewTests(OrchestratorCase):
    """#42 任务页逐项结果：恢复后同一项目只显示最终结果。"""

    def test_resumed_step_is_listed_once_with_final_status(self):
        from src.daily_flow.report import RESULT_COUNTS, RESULT_PREFIX, result_rows
        report = self.run_daily([Step('签到', ['ok']), Step('邮件', ['popup_result', 'ok'])])
        self.assertEqual(result_rows(report), [
            (RESULT_COUNTS, '已完成 2 · 已跳过 0 · 未开始 0 · 待核验 0 · 未完成 0'),
            (RESULT_PREFIX + '签到', '已完成'),
            (RESULT_PREFIX + '邮件', '已完成'),
        ])
        self.assertEqual(len(report.to_observation().items), 2)

    def use_journal(self, name='daily-pending.json'):
        self.journal = ActionJournal(self.tmp / name, self.tmp / 'estate-pending.txt')
        self.gateway = ActionGateway(SimpleNamespace(), self.journal)

    def test_previous_pending_record_marks_this_round_not_started(self):
        """PR #52 审查：开始前被上轮记录拦下，不能把三个未执行的项目算成待核验。"""
        from src.daily_flow.report import RESULT_COUNTS, RESULT_PREFIX, result_rows
        PENDING_ROW = '上轮操作待核验'
        self.use_journal()
        self.journal.begin(ActionPlan('mail', 'mail_all', 'MAIL', 'mail_all', '领取全部邮件', mutating=True))
        created = json.loads((self.tmp / 'daily-pending.json').read_text(encoding='utf8'))['created_at']
        steps = [Step('城市地产', ['ok']), Step('活动签到', ['ok']), Step('邮件', ['ok'])]
        report = self.run_daily(steps)
        self.assertEqual([s.calls for s in steps], [0, 0, 0])
        rows = result_rows(report)
        self.assertEqual(rows[0], (RESULT_COUNTS,
                                   '已完成 0 · 已跳过 0 · 未开始 3 · 待核验 0 · 未完成 0；上轮操作待核验 1'))
        self.assertEqual(rows[1], (PENDING_ROW, '存在未核验的操作记录，请人工核对：操作 mail:mail_all · '
                                                f'时间 {created} · 记录文件 daily-pending.json'))
        self.assertEqual(rows[2:], [(RESULT_PREFIX + name, '未开始')
                                    for name in ('城市地产', '活动签到', '邮件')])
        observation = report.to_observation()
        shown = observation.note + ''.join(i.name + i.value + i.evidence for i in observation.items)
        self.assertEqual(shown.count(f'时间 {created}'), 1)
        self.assertEqual(shown.count('daily-pending.json'), 1)
        self.assertNotIn(str(self.tmp), shown)
        self.assertNotIn(str(self.tmp), ''.join(v for _, v in rows))
        self.assertEqual([i.value for i in observation.items], ['uncertain', 'pending', 'pending', 'pending'])
        # 底层记录与报告保持原样：仍为待核验，记录文件未被清除。
        self.assertTrue(report.pending)
        self.assertEqual(report.overall_status, 'uncertain')
        self.assertTrue(self.journal.has_pending())

    def test_uncertain_after_a_real_submit_this_round_stays_to_verify(self):
        from src.daily_flow.report import RESULT_COUNTS, RESULT_PREFIX, result_rows
        PENDING_ROW = '上轮操作待核验'
        self.use_journal()

        class Claim(Step):
            def run(self, task, lease, gateway):
                self.calls += 1
                gateway.journal.begin(ActionPlan('邮件', 'mail_all', 'MAIL', 'mail_all', '领取', mutating=True))
                return ModuleResult(self.module_id, ModuleStatus.UNCERTAIN, self.title, self.evidence_level,
                                    actions=1, returned_home=False, note='领取结果不明，未重试')
        steps = [Step('活动签到', ['ok']), Claim('邮件', []), Step('城中漫游', ['ok'])]
        report = self.run_daily(steps)
        self.assertEqual([s.calls for s in steps], [1, 1, 0])
        rows = dict(result_rows(report))
        self.assertNotIn(PENDING_ROW, rows)
        self.assertEqual(rows[RESULT_COUNTS], '已完成 1 · 已跳过 0 · 未开始 1 · 待核验 1 · 未完成 0')
        self.assertEqual(rows[RESULT_PREFIX + '邮件'], '待核验（结果不明）：领取结果不明，未重试')
        self.assertEqual(rows[RESULT_PREFIX + '城中漫游'], '未开始：前序步骤停止，未执行。')


class ReviewFindingTests(OrchestratorCase):
    """PR #19 自动审查指出的情况。"""

    def test_failed_wait_stops_following_steps_even_when_back_home(self):
        step, following = Step('签到', ['popup_home']), Step('邮件', ['ok'])
        report = self.run_daily([step, following], ready=False)
        self.assertEqual((step.calls, following.calls), (1, 0))
        self.assertEqual(report.modules[1].status, ModuleStatus.PENDING)

    def test_interrupted_attempt_counted_once_when_wait_fails(self):
        report = self.run_daily([Step('签到', ['popup_home'])], ready=False)
        self.assertEqual((report.action_count, report.verified_count), (2, 2))


class StopWholeRoundTests(OrchestratorCase):
    """维护者在 PR #19 复核中指出：手动停止和继续次数用尽后不能进入下一项。"""

    def run_with_recovery(self, modules, recovery='home'):
        drivers = [m.driver for m in modules]
        task = SimpleNamespace(wait_window_ready=lambda lease, gateway: True, info_set=self.info.__setitem__,
                               recover_daily=lambda *args: self.recovered.append(args) or recovery)
        return DailyOrchestrator(task, modules, self.gateway, config={'自动执行授权': True},
                                 lease_manager=WindowLeaseManager()).run()

    def test_manual_stop_skips_recovery_and_following_steps(self):
        first, following = Step('first', ['f10']), Step('next', ['ok'])
        report = self.run_with_recovery([first, following])
        self.assertEqual((first.calls, following.calls), (1, 0))
        self.assertEqual(self.recovered, [])
        self.assertTrue(any('F10' in note for note in report.notes))

    def test_exhausted_resumes_skip_following_steps(self):
        first = Step('first', ['popup_home'] * (MAX_RESUMES + 1))
        following = Step('next', ['ok'])
        report = self.run_daily([first, following])
        self.assertEqual((first.calls, following.calls), (MAX_RESUMES + 1, 0))
        self.assertEqual(len(self.waits), MAX_RESUMES)
        self.assertEqual(self.recovered, [])
        self.assertEqual(report.modules[1].status, ModuleStatus.PENDING)

    def test_exhausted_resumes_skip_recovery_even_if_it_would_succeed(self):
        first = Step('first', ['popup'] * (MAX_RESUMES + 1))
        following = Step('next', ['ok'])
        self.run_with_recovery([first, following])
        self.assertEqual((first.calls, following.calls), (MAX_RESUMES + 1, 0))
        self.assertEqual(self.recovered, [])

    def test_plain_failure_keeps_original_recovery(self):
        class Broken(Step):
            def run(self, task, lease, gateway):
                self.calls += 1
                raise RuntimeError('模板缺失')
        first, following = Broken('first', []), Step('next', ['ok'])
        self.run_with_recovery([first, following])
        self.assertEqual((first.calls, following.calls), (1, 1))
        self.assertEqual(len(self.recovered), 1)


class WaitUntilReadyTests(unittest.TestCase):
    def run_wait(self, states, timeout=10.):
        now = [0.]
        probes = iter(states)
        last = [None]

        def probe():
            last[0] = next(probes, last[0])
            return last[0]

        def sleep(seconds):
            now[0] += seconds

        result = wait_until_ready(probe, check=lambda: None, sleep=sleep, clock=lambda: now[0],
                                  timeout=timeout)
        return result, now[0]

    def test_flicker_needs_two_stable_seconds(self):
        # 0.5 秒一查：先失焦，短暂回来又被挡，然后持续可用。
        ok, elapsed = self.run_wait(['不在前台', None, '不在前台', None])
        self.assertTrue(ok)
        self.assertGreaterEqual(elapsed, 1.5 + 2.)

    def test_lasting_block_times_out(self):
        ok, elapsed = self.run_wait(['不在前台'], timeout=10.)
        self.assertFalse(ok)
        self.assertGreaterEqual(elapsed, 10.)

    def test_stop_during_wait_propagates(self):
        def check():
            raise RuntimeError('用户停止')
        with self.assertRaisesRegex(RuntimeError, '用户停止'):
            wait_until_ready(lambda: None, check=check, sleep=lambda s: None, clock=lambda: 0., timeout=5.)


def load_live(state):
    """在隔离的 sys.modules 中用桩模块加载 estate_live 副本。"""
    def module(name, **attrs):
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        return mod

    stubs = {
        'psutil': module('psutil', Process=lambda pid: SimpleNamespace(create_time=lambda: 1., exe=lambda: state['path'])),
        'pywintypes': module('pywintypes', error=OSError),
        'win32api': module('win32api', GetAsyncKeyState=lambda key: 0x8000 if key in state['keys'] else 0),
        'win32gui': module(
            'win32gui', GetForegroundWindow=lambda: state['foreground'], GetCursorPos=lambda: state['cursor'],
            ClientToScreen=lambda hwnd, p: (p[0] + 100, p[1] + 50), WindowFromPoint=lambda pos: state['under'],
            IsWindow=lambda hwnd: True, IsWindowVisible=lambda hwnd: True,
            IsIconic=lambda hwnd: state['minimized'], GetWindowText=lambda hwnd: 'SilverPalace',
            GetClientRect=lambda hwnd: (0, 0) + state['size'], GetClassName=lambda hwnd: 'UnrealWindow'),
        'win32process': module('win32process', GetWindowThreadProcessId=lambda hwnd: (1, state['pid'])),
        'win32security': module('win32security'),
        'ok': module('ok'),
        'ok.device': module('ok.device'),
        'ok.device.capture_methods': module('ok.device.capture_methods'),
        'ok.device.capture_methods.windows_graphics': module(
            'ok.device.capture_methods.windows_graphics', WindowsGraphicsCaptureMethod=type('WGC', (), {})),
        'ok.device.interaction_methods': module('ok.device.interaction_methods'),
        'ok.device.interaction_methods.pynput': module(
            'ok.device.interaction_methods.pynput', PynputInteraction=type('Pynput', (), {})),
    }
    with patch.dict(sys.modules, stubs):
        spec = importlib.util.spec_from_file_location('estate_live_resume_test', ROOT / 'src' / 'estate_live.py')
        live = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(live)
    return live


class LiveInputClassificationTests(unittest.TestCase):
    """弹窗与失焦可恢复；F10、按键、移动鼠标和窗口变化都直接停止。"""

    def setUp(self):
        self.state = dict(foreground=42, keys=set(), cursor=(110, 60), under=42, minimized=False,
                          size=(1920, 1080), pid=7, path='C:\\Game\\SilverPalaceClient-Win64-Shipping.exe')
        self.live = load_live(self.state)
        ok = patch.dict(sys.modules, ok=SimpleNamespace(og=SimpleNamespace(device_manager=None)))  # 默认启动，没有子会话
        ok.start()
        self.addCleanup(ok.stop)
        self.selected = self.live.Window.identify(42)
        self.driver = object.__new__(self.live.LiveInput)
        self.driver.target, self.driver.point = 42, (10, 10)
        self.driver.hwnd_window = SimpleNamespace()
        self.driver.capture = SimpleNamespace(capture_hwnd=42)
        self.driver.check_window = lambda window: None
        INTERRUPTIONS.clear()

    def test_focus_loss_and_popup_are_resumable(self):
        self.state['foreground'] = 99
        with self.assertRaises(WindowTemporarilyBlocked):
            self.driver.check()
        self.assertTrue(INTERRUPTIONS.resumable())
        INTERRUPTIONS.clear()
        self.state['foreground'], self.state['under'] = 42, 99
        with self.assertRaisesRegex(WindowTemporarilyBlocked, '遮挡'):
            self.driver.clickable()
        self.assertTrue(INTERRUPTIONS.resumable())

    def test_f10_keys_and_cursor_moves_are_hard_stops(self):
        for change in ({'keys': {0x79}}, {'keys': {1}}, {'cursor': (300, 300)}):
            with self.subTest(change=change):
                INTERRUPTIONS.clear()
                state = dict(self.state, **change)
                self.state.update(state)
                with self.assertRaises(RuntimeError) as caught:
                    self.driver.clickable()
                self.assertNotIsInstance(caught.exception, WindowTemporarilyBlocked)
                self.assertIsNotNone(INTERRUPTIONS.hard_stop)
                self.assertFalse(INTERRUPTIONS.resumable())
                self.state.update(keys=set(), cursor=(110, 60))

    def test_manual_input_at_focus_loss_is_a_hard_stop(self):
        self.state['foreground'] = 99
        for key in (18, 1, 91):  # Alt（Alt+Tab）、鼠标左键、Win
            with self.subTest(key=key):
                INTERRUPTIONS.clear()
                self.state['keys'] = {key}
                with self.assertRaises(RuntimeError) as caught:
                    self.driver.check()
                self.assertNotIsInstance(caught.exception, WindowTemporarilyBlocked)
                self.assertFalse(INTERRUPTIONS.resumable())
        # 骑术自己按住的 W 和 Shift 不算手动操作。
        INTERRUPTIONS.clear()
        self.state['keys'] = {87, 16}
        with self.assertRaises(WindowTemporarilyBlocked):
            self.driver.check()
        self.assertTrue(INTERRUPTIONS.resumable())

    def test_ready_rechecks_the_covered_target(self):
        self.state['under'] = 99
        with self.assertRaises(WindowTemporarilyBlocked):
            self.driver.clickable()
        self.assertEqual(INTERRUPTIONS.blocked_point, (10, 10))
        with patch.object(self.live, '_selected', self.selected):
            self.assertIn('遮挡', self.live.window_ready())  # 游戏在前台，但目标仍被挡
            self.state['under'] = 42
            self.assertIsNone(self.live.window_ready())

    def test_window_ready_is_read_only_and_stops_on_identity_change(self):
        with patch.object(self.live, '_selected', self.selected):
            self.assertIsNone(self.live.window_ready())
            self.state['foreground'] = 99
            self.assertEqual(self.live.window_ready(), '游戏窗口不在前台')
            self.state['minimized'] = True
            self.assertIn('最小化', self.live.window_ready())
            self.state.update(minimized=False, foreground=42, pid=8)
            with self.assertRaisesRegex(RuntimeError, '发生变化'):
                self.live.window_ready()
            self.state.update(pid=7, keys={0x79})
            with self.assertRaisesRegex(RuntimeError, 'F10'):
                self.live.window_ready()


if __name__ == '__main__':
    unittest.main()
