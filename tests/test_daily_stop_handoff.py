"""日常调度 → 追加任务 → 补领的停止交接。只记录调用，无游戏输入。"""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow import extras
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.orchestrator import DailyOrchestrator, MAX_RESUMES
from src.daily_flow.window_retry import INTERRUPTIONS
from tests.test_daily_resume import Step


class DailyStopHandoffTests(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        self.now = 0
        self.task = SimpleNamespace(check_runtime=Mock(), info_set=Mock(),
                                    wait_window_ready=Mock(return_value=False))
        self.pending = False
        self.gateway = ActionGateway(self.task, SimpleNamespace(has_pending=lambda: self.pending))

    def run_daily(self, *steps):
        return DailyOrchestrator(self.task, steps, self.gateway, clock=lambda: self.now,
                                 config={'自动执行授权': True, '总超时（秒）': 30},
                                 lease_manager=WindowLeaseManager()).run()

    def check_handoff(self, report, allowed):
        # 不依赖上次任务的全局状态或提示文案，模拟 DailyUnifiedTask.run 对返回值的判断。
        INTERRUPTIONS.clear()
        report.notes.clear()
        key = '咖啡工坊'
        completed = extras.result(key, ModuleStatus.COMPLETED, '')
        with patch.object(extras, 'go_home') as home, \
                patch.object(extras, 'run_one', return_value=(completed, True)) as run:
            self.assertEqual(extras.run(self.task, report, [key]), allowed)
        self.assertEqual(home.call_count, 2 if allowed else 0)
        self.assertEqual(run.call_count, int(allowed))
        self.assertEqual(report.modules[-1].status, ModuleStatus.COMPLETED if allowed else ModuleStatus.PENDING)

    def test_interrupted_round_never_starts_extras_even_if_last_step_reached_home(self):
        for event in ('popup', 'popup_home', 'f10'):
            for ready in (False, True):
                for last in (False, True):
                    with self.subTest(event=event, ready=ready, last=last):
                        self.task.wait_window_ready.return_value = ready
                        step = Step('mail', [event] * (MAX_RESUMES + 1))
                        following = Step('roam', ['ok'])
                        report = self.run_daily(step, *([] if last else [following]))
                        self.assertEqual(step.calls, MAX_RESUMES + 1 if ready and event != 'f10' else 1)
                        self.assertEqual(following.calls, 0)
                        self.check_handoff(report, False)

    def test_round_deadline_at_last_result(self):
        def finish_at_deadline(*_):
            self.now = 30
            return step.ok()
        for last in (False, True):
            with self.subTest(last=last):
                self.now = 0
                step = Step('mail', [])
                step.run = finish_at_deadline
                following = Step('roam', ['ok'])
                report = self.run_daily(step, *([] if last else [following]))
                self.assertEqual(following.calls, 0)
                self.check_handoff(report, False)

    @unittest.skipUnless(all(importlib.util.find_spec(n) for n in ('ok', 'numpy', 'PySide6')),
                         '需要 OK 运行环境')
    def test_daily_entry_skips_return_extra_and_second_claim(self):
        from src.tasks import DailyUnifiedTask as entry
        step = Step('mail', ['popup_home'])
        task = self.task
        task.config = {'咖啡工坊': True, '保存执行报告': False}
        task.clear_results = Mock()
        task.build_modules = Mock(return_value=[step])
        task.show_results = Mock()
        task.claim_again = Mock()
        with patch.object(entry, 'ActionJournal', return_value=self.gateway.journal), \
                patch.object(entry.og, 'my_app', Mock(), create=True), \
                patch.object(extras, 'go_home') as home, patch.object(extras, 'run_one') as run:
            entry.DailyUnifiedTask.run(task)
        self.assertEqual(step.calls, 1)
        home.assert_not_called()
        run.assert_not_called()
        task.claim_again.assert_not_called()
        report, = task.show_results.call_args.args
        self.assertTrue(report.round_stopped)
        self.assertEqual(report.modules[-1].module_id, 'extra_coffee')
        self.assertEqual(report.modules[-1].status, ModuleStatus.PENDING)

    def test_pending_and_recoverable_outcomes(self):
        self.pending = True
        self.gateway.journal.pending_message = lambda: '待核'
        self.check_handoff(self.run_daily(Step('mail', ['ok'])), False)
        self.pending = False
        self.check_handoff(self.run_daily(), True)
        self.check_handoff(self.run_daily(Step('mail', ['ok'])), True)
        self.task.wait_window_ready.return_value = True
        self.check_handoff(self.run_daily(Step('mail', ['popup', 'ok'])), True)
        step = Step('mail', [])
        result = step.ok()
        result.status = ModuleStatus.FAILED
        step.run = lambda *_: result
        self.check_handoff(self.run_daily(step), True)
