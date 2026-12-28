"""子会话输入结果不明时停止整轮日常；下一次启动不受影响。合成测试，不连接游戏。"""
import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src import child_session_runtime as rt
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.failure import Kind, coffee_result, error_cause, note_cause, safe_note
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import report_failure, result_rows
from src.daily_flow.actions import WindowLeaseManager
from src.daily_flow.stop_outcome import Run
from src.daily_flow.window_retry import INTERRUPTIONS, UNCLEAR_INPUT, hard_stop
from tests.child_agent_fakes import FakeAgentClient
from tests.test_daily_resume import OrchestratorCase


class Client(FakeAgentClient):
    lose = refuse = False

    def call(self, cmd, **kwargs):
        if cmd == 'click' and self.refuse:
            self.calls.append((cmd, kwargs))
            return {'error': 'not sent: target point is covered'}
        reply = super().call(cmd, **kwargs)
        if cmd == 'click' and self.lose:
            raise OSError('lost reply')
        return reply


class Module:
    """每次运行新建驱动并点击一次，与各日常模块相同。"""
    evidence_level, order = EvidenceLevel.LIVE_VERIFIED, 0

    def __init__(self, name, adapter, handle=None):
        self.module_id = self.title = self.config_key = name
        self.adapter, self.handle, self.calls, self.driver = adapter, handle, 0, None

    def run(self, task, lease, gateway):
        self.calls += 1
        driver = self.adapter.foreground_input()
        try:
            driver.click_client('activity_hand', (600, 460), lambda: None)
        except RuntimeError as error:
            if self.handle is None:
                raise
            return ModuleResult(self.module_id, *self.handle(error))
        finally:
            driver.hwnd_window.visible_monitors.remove(driver)
        return ModuleResult(self.module_id, ModuleStatus.COMPLETED, self.title, self.evidence_level,
                            returned_home=True)


@unittest.skipUnless(importlib.util.find_spec('ok'), '需要 ok-script')
class RoundStopTests(OrchestratorCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(INTERRUPTIONS.clear)
        for mocker in (patch.object(rt.time, 'sleep'), patch.object(rt, '_f10_pressed', return_value=False)):
            mocker.start()
            self.addCleanup(mocker.stop)
        self.client = Client()
        window = SimpleNamespace(hwnd=0, visible_monitors=[], is_child_session=True)
        capture = SimpleNamespace(client=self.client, hwnd_window=window, capture_hwnd=0)
        self.adapter = rt.ChildSessionAdapter(capture, window, self.client)

    def run_round(self, *modules):
        """恢复检查总是确认已回主界面：只有整轮停止才能拦住下一项。"""
        task = SimpleNamespace(wait_window_ready=lambda *args: True, info_set=self.info.__setitem__,
                               recover_daily=lambda *args: self.recovered.append(args) or 'home')
        return DailyOrchestrator(task, modules, self.gateway, config={'自动执行授权': True},
                                 lease_manager=WindowLeaseManager()).run()

    def modules(self, handle=None):
        return Module('邮件', self.adapter, handle), Module('漫游', self.adapter)

    def start_task(self):
        executor = SimpleNamespace(is_executor_thread=lambda: True)
        with patch('ok.og', SimpleNamespace(executor=executor)):
            self.adapter.on_run()

    def test_unclear_click_stops_the_round(self):
        self.client.lose = True
        type_only = lambda error: (ModuleStatus.FAILED, '邮件', EvidenceLevel.LIVE_VERIFIED, 0, 0, False,
                                   type(error).__name__ + '，本项已停止')
        for handle in (None, type_only):
            with self.subTest(handle=handle):
                INTERRUPTIONS.clear()
                self.client.landed.clear()
                first, following = self.modules(handle)
                report = self.run_round(first, following)
                self.assertEqual((following.calls, self.recovered, self.client.landed), (0, [], ['click']))
                self.assertEqual(report.modules[1].status, ModuleStatus.PENDING)
                self.assertNotIn(report.overall_status, ('completed', 'partial'))
                top = report_failure(report)
                self.assertEqual((top.step, top.kind, top.reason), ('邮件', Kind.UNCLEAR, UNCLEAR_INPUT))
                self.assertIn('确认上一次操作是否生效', top.headline())
                shown = str(result_rows(report)) + report.to_observation().detail
                self.assertNotIn('InputUnclear', shown)
                self.assertNotIn('手动接管', shown)

    def test_round_is_never_completed_after_an_unclear_click(self):
        self.client.lose = True
        done = lambda error: (ModuleStatus.COMPLETED, '邮件', EvidenceLevel.LIVE_VERIFIED, 0, 0, True)
        report = self.run_round(Module('邮件', self.adapter, done))
        self.assertEqual((report.modules[0].status, report.overall_status),
                         (ModuleStatus.UNCONFIRMED, 'unconfirmed'))
        self.assertEqual(report_failure(report).kind, Kind.UNCLEAR)

    def test_input_that_was_not_sent_keeps_the_original_recovery(self):
        self.client.refuse = True
        first, following = self.modules()
        original = following.run

        def run(*args):
            self.client.refuse = False
            return original(*args)
        following.run = run
        report = self.run_round(first, following)
        self.assertIsNone(INTERRUPTIONS.hard_stop)
        self.assertEqual((len(self.recovered), following.calls, self.client.landed), (1, 1, ['click']))
        self.assertEqual(report.modules[1].status, ModuleStatus.COMPLETED)

    def test_the_next_start_is_not_affected(self):
        self.client.lose = True
        self.run_round(*self.modules())
        self.client.lose = False
        self.start_task()
        self.assertIsNone(INTERRUPTIONS.hard_stop)
        report = self.run_round(*self.modules())
        self.assertEqual(report.overall_status, 'completed')

    def test_starting_a_task_keeps_a_manual_stop_signal(self):
        hard_stop('按下 F10，停止本次前台操作')
        self.start_task()
        self.assertEqual(INTERRUPTIONS.hard_stop, '按下 F10，停止本次前台操作')


class WordingTests(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)

    def test_every_form_reads_the_same(self):
        said = ('InputUnclear', 'InputUnclear，本项已停止', 'InputUnclear: 子会话命令 click 结果不明，未重发，已停止: timed out',
                '子会话命令 click 执行出错，结果不明: click failed', '上一次子会话输入结果不明，本驱动不再发送输入。',
                '操作模式检查失败：子会话命令 click 结果不明，未重发，已停止: timed out', UNCLEAR_INPUT)
        for text in said:
            with self.subTest(text=text):
                cause = note_cause(text)
                self.assertEqual((cause.kind, cause.reason), (Kind.UNCLEAR, UNCLEAR_INPUT))
        self.assertEqual(note_cause('InputNotSent，本项已停止').kind, Kind.NOT_SUBMITTED)
        self.assertEqual(safe_note('AgentChanged，本项已停止'), '子会话或 agent 已更换，本项已停止')

    def test_standalone_tasks_do_not_call_it_a_takeover(self):
        from src.daily_flow.modules.detective import stop_reason
        error = rt.InputUnclear('子会话命令 click 结果不明，未重发，已停止: timed out')
        self.assertEqual(error_cause(error).reason, UNCLEAR_INPUT)
        hard_stop(UNCLEAR_INPUT)
        run = Run(begun=True)
        self.assertEqual((run.stop.kind, run.stop.reason), (Kind.UNCLEAR, UNCLEAR_INPUT))
        shown = coffee_result(error, {}, hard_stop=run.stop.reason)
        self.assertEqual((shown.kind, shown.reason), (Kind.UNCLEAR, UNCLEAR_INPUT))
        self.assertEqual(stop_reason(error), UNCLEAR_INPUT)
        hard_stop('按下 F10，停止本次前台操作')
        self.assertEqual((run.stop.kind, stop_reason(error)), (Kind.TAKEOVER, '用户接管或手动停止'))


if __name__ == '__main__':
    unittest.main()
