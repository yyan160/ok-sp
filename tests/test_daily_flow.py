import json
from pathlib import Path
import shutil
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, LeaseBusy, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules.unavailable import UnavailableModule
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import DailyReport

try:
    from src.daily_flow.modules import training_options
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    training_options = None

MISSING = object()


class Driver:
    def __init__(self, pending=None, fail=False):
        self.pending = pending
        self.fail = fail
        self.calls = []

    def send(self, action, boxes):
        self.calls.append((action, tuple(boxes)))
        if self.fail:
            raise OSError('send failed')
        if action == 'MUTATE':
            self.pending = action


class FakeModule:
    def __init__(self, module_id='fake', title='测试模块', order=10, result=None, error=None,
                 evidence_level=EvidenceLevel.LIVE_VERIFIED):
        self.module_id, self.title, self.order = module_id, title, order
        self.config_key = title
        self.evidence_level = evidence_level
        self.result = result
        self.error = error
        self.calls = 0

    def run(self, task, lease, gateway, **options):
        self.calls += 1
        self.last_options = options
        lease.assert_valid()
        if self.error:
            raise self.error
        return self.result or ModuleResult(self.module_id, ModuleStatus.COMPLETED,
                                           self.title, self.evidence_level, returned_home=True)


class Stop(Exception):
    pass


class DeadlineModule(FakeModule):
    def __init__(self, clock):
        super().__init__('deadline', '超时模块', 10)
        self.clock = clock
        self.deadline_seen = None
        self.driver = Driver()

    def run(self, task, lease, gateway):
        self.calls += 1
        self.deadline_seen = gateway.deadline
        self.clock[0] = 2.0
        gateway.dispatch(
            ActionPlan('deadline', 'late', 'HOME', 'MUTATE', '不应发送', timeout=5.0),
            lease, driver=self.driver,
            observe_fresh=lambda: (_ for _ in ()).throw(AssertionError('超时后不得取帧')),
            target_ok=lambda *_: True)


class CountingLeaseManager(WindowLeaseManager):
    def __init__(self):
        super().__init__()
        self.acquired = 0

    def acquire(self):
        self.acquired += 1
        return super().acquire()


# OK 原生界面只给开关写 True/False；以下是手改配置或程序传入时可能出现的非布尔值（#116）。
NON_BOOL = ('false', '0', 'False', 'true', 'True', '', 'off', 0, 1, 2, 0.0, 1.0, None, [], {})


class DailyFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / ('.tmp-' + self._testMethodName)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.journal = ActionJournal(self.tmp / 'daily.json', self.tmp / 'estate.txt')
        self.manager = WindowLeaseManager()
        self.gateway = ActionGateway(SimpleNamespace(), self.journal)
        self.plan = ActionPlan('m', 'a1', 'HOME', 'MUTATE', '增加余额', mutating=True)
        self.view = SimpleNamespace(page='HOME')

    def orchestrate(self, modules, config=None):
        config = {'自动执行授权': True, **(config or {})}
        return DailyOrchestrator(
            SimpleNamespace(), modules, self.gateway, config=config,
            lease_manager=self.manager, propagate_exceptions=(Stop,)).run()

    def test_gateway_requires_valid_lease_and_fresh_target(self):
        driver = Driver()
        lease = self.manager.acquire()
        lease.release()
        with self.assertRaises(RuntimeError):
            self.gateway.dispatch(self.plan, lease, driver=driver, observe_fresh=lambda: (self.view, ('x',)),
                                  target_ok=lambda *_: True)
        self.assertEqual(driver.calls, [])

        lease = self.manager.acquire()
        with self.assertRaises(RuntimeError):
            self.gateway.dispatch(self.plan, lease, driver=driver, observe_fresh=lambda: (self.view, ('x',)),
                                  target_ok=lambda *_: False)
        self.assertEqual(driver.calls, [])
        receipt = self.gateway.dispatch(self.plan, lease, driver=driver,
                                        observe_fresh=lambda: (self.view, ('x',)),
                                        target_ok=lambda *_: True)
        self.assertTrue(receipt.dispatched)
        self.assertEqual(driver.calls, [('MUTATE', ('x',))])
        lease.release()

    def test_gateway_refuses_driver_pending_and_marks_journal_uncertain(self):
        lease = self.manager.acquire()
        driver = Driver(pending='MUTATE')
        with self.assertRaises(RuntimeError):
            self.gateway.dispatch(self.plan, lease, driver=driver, observe_fresh=lambda: (self.view, ('x',)),
                                  target_ok=lambda *_: True)
        self.assertEqual(driver.calls, [])

        driver = Driver(fail=True)
        with self.assertRaises(OSError):
            self.gateway.dispatch(self.plan, lease, driver=driver, observe_fresh=lambda: (self.view, ('x',)),
                                  target_ok=lambda *_: True)
        self.assertEqual(len(driver.calls), 1)
        self.assertTrue(self.journal.has_pending())
        record = json.loads(self.journal.path.read_text(encoding='utf8'))
        self.assertIn('OSError', record['uncertain'])
        lease.release()

    def test_pending_created_during_ocr_and_action_timeout_block_send(self):
        lease = self.manager.acquire()
        driver = Driver()

        def late_pending():
            self.journal.legacy_path.write_text('late', encoding='utf8')
            return self.view, ('x',)

        with self.assertRaises(PendingOperationError):
            self.gateway.dispatch(self.plan, lease, driver=driver, observe_fresh=late_pending,
                                  target_ok=lambda *_: True)
        self.assertEqual(driver.calls, [])
        self.journal.legacy_path.unlink()

        clock = [0.0]
        gateway = ActionGateway(SimpleNamespace(), self.journal)
        gateway.clock = lambda: clock[0]
        plan = ActionPlan('m', 'a2', 'HOME', 'MUTATE', 'x', timeout=1.0, mutating=True)

        def slow_ocr():
            clock[0] = 2.0
            return self.view, ('x',)

        with self.assertRaises(RuntimeError):
            gateway.dispatch(plan, lease, driver=driver, observe_fresh=slow_ocr,
                             target_ok=lambda *_: True)
        self.assertEqual(driver.calls, [])
        lease.release()

    def test_journal_begin_confirm_and_legacy_file_never_auto_cleared(self):
        lease = self.manager.acquire()
        driver = Driver()
        receipt = self.gateway.dispatch(self.plan, lease, driver=driver,
                                        observe_fresh=lambda: (self.view, ('x',)),
                                        target_ok=lambda *_: True)
        self.assertTrue(self.journal.has_pending())
        with self.assertRaises(PendingOperationError):
            self.journal.confirm(receipt.token)
        self.journal.confirm(receipt.token, 'balance matched')
        self.assertFalse(self.journal.has_pending())
        lease.release()

        self.journal.legacy_path.write_text('old pending', encoding='utf8')
        with self.assertRaises(PendingOperationError):
            self.journal.assert_clear()
        with self.assertRaises(PendingOperationError):
            self.journal.begin(self.plan)
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old pending')

    def test_single_flight_lease_and_unauthorized_never_reaches_module(self):
        lease = self.manager.acquire()
        with self.assertRaises(LeaseBusy):
            self.manager.acquire()
        lease.release()
        lease = self.manager.acquire()
        lease.release()
        with self.assertRaises(RuntimeError):
            lease.assert_valid()

        module = FakeModule()
        report = DailyOrchestrator(SimpleNamespace(), [module], self.gateway,
                                   config={'自动执行授权': False},
                                   lease_manager=self.manager).run()
        self.assertEqual(module.calls, 0)
        self.assertEqual(report.overall_status, 'not_authorized')
        self.assertEqual(report.modules[0].status, ModuleStatus.NOT_AUTHORIZED)

    def test_pending_or_busy_blocks_all_modules(self):
        self.journal.legacy_path.write_text('old pending', encoding='utf8')
        module = FakeModule()
        report = self.orchestrate([module])
        self.assertEqual(module.calls, 0)
        self.assertTrue(report.pending)
        self.assertEqual(report.overall_status, 'uncertain')

        self.journal.legacy_path.unlink()
        lease = self.manager.acquire()
        report = self.orchestrate([module])
        lease.release()
        self.assertEqual(module.calls, 0)
        self.assertEqual(report.overall_status, 'busy')

    def test_unimplemented_is_explicit_and_not_fake_completion(self):
        report = self.orchestrate([UnavailableModule('signin', '活动签到', 20)])
        self.assertEqual(report.overall_status, 'partial')
        self.assertEqual(report.modules[0].status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertEqual(report.action_count, 0)

    def test_failure_isolated_but_uncertain_or_no_return_stops_following(self):
        failed = FakeModule('a', 'A', 10, ModuleResult('a', ModuleStatus.FAILED, 'A',
                                                       returned_home=True, note='普通失败'))
        completed = FakeModule('b', 'B', 20)
        report = self.orchestrate([failed, completed])
        self.assertEqual((failed.calls, completed.calls), (1, 1))
        self.assertEqual([r.status for r in report.modules],
                         [ModuleStatus.FAILED, ModuleStatus.COMPLETED])
        self.assertEqual(report.overall_status, 'failed')

        uncertain = FakeModule('a', 'A', 10, ModuleResult('a', ModuleStatus.UNCERTAIN, 'A',
                                                          actions=1, returned_home=True))
        second = FakeModule('b', 'B', 20)
        report = self.orchestrate([uncertain, second])
        self.assertEqual(second.calls, 0)
        self.assertTrue(report.pending)
        self.assertEqual(report.overall_status, 'uncertain')
        self.assertEqual(report.modules[-1].status, ModuleStatus.PENDING)

        stopped = FakeModule('a', 'A', 10, ModuleResult('a', ModuleStatus.NOT_RETURNED, 'A',
                                                        returned_home=False))
        second = FakeModule('b', 'B', 20)
        report = self.orchestrate([stopped, second])
        self.assertEqual(second.calls, 0)
        self.assertEqual(report.overall_status, 'not_returned')
        self.assertFalse(report.returned_home)

        no_home = FakeModule('a', 'A', 10, ModuleResult('a', ModuleStatus.COMPLETED, 'A',
                                                         returned_home=None))
        second = FakeModule('b', 'B', 20)
        report = self.orchestrate([no_home, second])
        self.assertEqual(second.calls, 0)
        self.assertEqual(report.overall_status, 'not_returned')

    def test_framework_stop_propagates_and_releases_lease(self):
        module = FakeModule(error=Stop('stop'))
        with self.assertRaises(Stop):
            self.orchestrate([module])
        lease = self.manager.acquire()
        lease.release()

    def test_pending_created_between_modules_blocks_next(self):
        class Writer(FakeModule):
            def run(self, task, lease, gateway):
                self.calls += 1
                gateway.journal.legacy_path.write_text('pending', encoding='utf8')
                return ModuleResult('a', ModuleStatus.COMPLETED, 'A', returned_home=True)

        first = Writer('a', 'A', 10)
        second = FakeModule('b', 'B', 20)
        report = self.orchestrate([first, second])
        self.assertEqual((first.calls, second.calls), (1, 0))
        self.assertTrue(report.pending)
        self.assertEqual(report.overall_status, 'uncertain')
        self.assertEqual(report.modules[-1].status, ModuleStatus.UNCERTAIN)

    def test_global_deadline_reaches_module_and_blocks_input(self):
        clock = [0.0]
        module = DeadlineModule(clock)
        report = DailyOrchestrator(
            SimpleNamespace(), [module], self.gateway,
            config={'自动执行授权': True, '总超时（秒）': 1},
            lease_manager=self.manager, clock=lambda: clock[0]).run()
        self.assertEqual(module.calls, 1)
        self.assertEqual(module.deadline_seen, 1.0)
        self.assertEqual(module.driver.calls, [])
        self.assertEqual(report.modules[0].status, ModuleStatus.FAILED)
        self.assertIn('超过总超时', report.modules[0].note)
        self.assertNotEqual(report.overall_status, 'completed')

    def test_recovery_verifies_next_entry_and_never_retries_failed_module(self):
        for recovery, expected in (('home',1), ('menu',1), (None,0)):
            first = FakeModule('a','A',10,error=RuntimeError('失败'))
            next_step = FakeModule('b','B',20)
            next_step.supports_menu = True
            visited = []
            task = SimpleNamespace(recover_daily=lambda module,lease,gateway: visited.append(module) or recovery)
            r = DailyOrchestrator(task,[first,next_step],self.gateway,
                                  config={'自动执行授权':True},lease_manager=self.manager).run()
            self.assertEqual(first.calls,1)
            self.assertEqual(next_step.calls,expected)
            self.assertEqual(visited,[next_step])
            self.assertEqual(r.overall_status,'failed' if expected else 'not_returned')

    def test_uncertain_result_blocks_recovery_even_when_on_home(self):
        first = FakeModule('a','A',10,ModuleResult('a',ModuleStatus.UNCERTAIN,returned_home=True))
        next_step = FakeModule('b','B',20)
        def recover(*args):
            self.fail('提交待核验时不可调用恢复')
        r = DailyOrchestrator(SimpleNamespace(recover_daily=recover),[first,next_step],self.gateway,
                              config={'自动执行授权':True},lease_manager=self.manager).run()
        self.assertTrue(r.pending)
        self.assertEqual(next_step.calls,0)

    def snapshot(self):
        return {path.name: path.read_bytes() for path in sorted(self.tmp.iterdir())}

    def refused(self, config, modules, *, task=None):
        manager = CountingLeaseManager()
        before = self.snapshot()
        report = DailyOrchestrator(task or SimpleNamespace(), modules, self.gateway, config=config,
                                   lease_manager=manager, propagate_exceptions=(Stop,)).run()
        self.assertEqual([m.calls for m in modules], [0] * len(modules))
        self.assertEqual(manager.acquired, 0)
        self.assertEqual(report.overall_status, 'not_authorized')
        self.assertEqual(report.action_count, 0)
        self.assertEqual({r.status for r in report.modules}, {ModuleStatus.NOT_AUTHORIZED})
        self.assertEqual(self.snapshot(), before)  # 不新建提交，也不动已有待核验记录。
        return report

    def test_authorization_accepts_only_real_true(self):
        for value in NON_BOOL:
            with self.subTest(value=value):
                module = FakeModule()
                report = self.refused({'自动执行授权': value}, [module])
                self.assertIn('自动执行授权', report.notes[0])
                self.assertIn('无效', report.notes[0])
                self.assertIn('无效', report.modules[0].note)
        for config in ({'自动执行授权': False}, {}):
            with self.subTest(config=config):
                report = self.refused(config, [FakeModule()])
                self.assertNotIn('无效', report.notes[0])
        module = FakeModule()
        report = self.orchestrate([module])
        self.assertEqual((module.calls, report.overall_status), (1, 'completed'))

    def test_invalid_authorization_keeps_existing_pending_records(self):
        self.journal.legacy_path.write_text('old pending', encoding='utf8')
        self.journal.path.write_text('{"token": "t"}', encoding='utf8')
        for value in ('false', 1, None):
            with self.subTest(value=value):
                report = self.refused({'自动执行授权': value}, [FakeModule()])
                self.assertTrue(report.pending)  # 已有待核验记录仍要提示，不被配置错误掩盖。
                self.assertTrue(any('estate-pending.txt' in note for note in report.notes), report.notes)
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old pending')
        self.assertEqual(self.journal.path.read_text(encoding='utf8'), '{"token": "t"}')

    def test_invalid_config_refusal_is_read_only_for_every_record_scope(self):
        """Codex P2：配置无效的拒绝路径不得迁移旧咖啡或红藤记录（改名也算改动），各作用域照常报告。"""
        from tests.test_pending_records import coffee_record, daily_record, vine_record
        coffee, vine = self.tmp / 'daily-coffee.json', self.tmp / 'daily-vine-shop.json'
        blocker = self.tmp / 'daily-blocked-1.json'
        cases = (  # (写入的文件, 是否阻止一键日常, 提示中应出现的记录名)
            ({self.journal.path: coffee_record()}, False, '咖啡工坊'),
            ({self.journal.path: vine_record()}, False, '红藤秘弈'),
            ({self.journal.path: daily_record()}, True, '日常操作记录'),
            ({self.journal.path: coffee_record(), coffee: coffee_record()}, True, '日常操作记录'),
            ({coffee: coffee_record()}, False, '咖啡工坊'),
            ({vine: vine_record()}, False, '红藤秘弈'),
            ({self.journal.legacy_path: 'old pending'}, True, 'estate-pending.txt'),
            ({blocker: {'created_at': '2026-12-19T20:00:00+08:00'}}, True, '归档异常保护记录'),
            ({self.journal.path: '{broken'}, True, '日常操作记录'),
        )
        configs = ({'自动执行授权': None}, {'自动执行授权': 0}, {'自动执行授权': ''},
                   {'自动执行授权': 'false'}, {'自动执行授权': True, '邮件': 'false'})
        for files, blocks, title in cases:
            for config in configs:
                with self.subTest(files=sorted(p.name for p in files), config=config):
                    for path in self.tmp.iterdir():
                        path.unlink()
                    for path, content in files.items():
                        path.write_text(content if isinstance(content, str) else json.dumps(content),
                                        encoding='utf8')
                    report = self.refused(config, [FakeModule('mail', '邮件', 30)])
                    self.assertEqual(report.pending, blocks)
                    self.assertTrue(any(title in note for note in report.notes), report.notes)

    def test_false_authorization_with_legacy_record_matches_main(self):
        """授权为 False 时与 main 相同：在查待核验记录之前就返回，旧记录不迁移。"""
        from tests.test_pending_records import coffee_record
        self.journal.path.write_text(json.dumps(coffee_record()), encoding='utf8')
        report = self.refused({'自动执行授权': False}, [FakeModule()])
        self.assertFalse(report.pending)
        self.assertEqual(report.notes, ['未确认自动执行授权；只读诊断请使用原有独立入口。'])

    def test_module_switch_accepts_only_bool_and_refuses_whole_round(self):
        for value in NON_BOOL:
            with self.subTest(value=value):
                mail, roam = FakeModule('mail', '邮件', 30), FakeModule('roam', '城中漫游/足迹', 40)
                report = self.refused({'自动执行授权': True, '邮件': value}, [mail, roam])
                self.assertEqual([r.module_id for r in report.modules], ['mail', 'roam'])
                self.assertTrue(any('「邮件」' in note and '无效' in note for note in report.notes))
        for value, calls, status in ((True, 1, 'completed'), (False, 0, 'no_work')):
            with self.subTest(value=value):
                mail = FakeModule('mail', '邮件', 30)
                report = self.orchestrate([mail], {'邮件': value})
                self.assertEqual((mail.calls, report.overall_status), (calls, status))
        mail = FakeModule('mail', '邮件', 30)  # 未出现的开关仍按原约定视为开启。
        self.assertEqual(self.orchestrate([mail]).overall_status, 'completed')
        self.assertEqual(mail.calls, 1)

    def test_invalid_switch_with_pending_record_still_keeps_record(self):
        self.journal.legacy_path.write_text('old pending', encoding='utf8')
        report = self.refused({'自动执行授权': True, '邮件': 'false'}, [FakeModule('mail', '邮件', 30)])
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old pending')
        self.assertTrue(report.pending)
        self.assertTrue(any('estate-pending.txt' in note for note in report.notes), report.notes)
        self.assertTrue(any('「邮件」' in note and '无效' in note for note in report.notes))

    def test_selection_config_is_not_a_switch(self):
        """历练目标是下拉选择：合法分类照常运行，不在选项中的值按无效配置拒绝。"""
        if training_options is None:
            self.skipTest('需要 NumPy')
        task = SimpleNamespace(default_config={}, config_type={})
        training_options.configure(task, daily=True)
        target = training_options.TARGET
        for group, choices in training_options.GROUPS.items():
            with self.subTest(group=group):
                module = FakeModule('training', '历练 · ' + choices[0], 35)
                module.config_key = target
                report = DailyOrchestrator(task, [module], self.gateway,
                                           config={'自动执行授权': True, target: group, group: choices[0]},
                                           lease_manager=self.manager).run()
                self.assertEqual((module.calls, report.overall_status), (1, 'completed'))
        for value in ('false', '', 1, None, True, '不存在的分类'):
            with self.subTest(value=value):
                module = FakeModule('training', '历练', 35)
                module.config_key = target
                self.refused({'自动执行授权': True, target: value}, [module], task=task)
        # ok-script resolve_config_type：只写 options、不写 type 的配置同样是下拉（如 ActivityTask）。
        bare = SimpleNamespace(config_type={'策略': {'options': ['经典', 'E_s']}}, default_config={'策略': '经典'})
        module = FakeModule('vine', '策略', 60)
        report = DailyOrchestrator(bare, [module], self.gateway, config={'自动执行授权': True, '策略': 'E_s'},
                                   lease_manager=self.manager).run()
        self.assertEqual((module.calls, report.overall_status), (1, 'completed'))
        self.refused({'自动执行授权': True, '策略': 'false'}, [FakeModule('vine', '策略', 60)], task=bare)
        multi = SimpleNamespace(config_type={'策略': {'options': ['经典', 'E_s']}}, default_config={'策略': []})
        self.refused({'自动执行授权': True, '策略': 'E_s'}, [FakeModule('vine', '策略', 60)], task=multi)
        module = FakeModule('training', '历练', 35)  # 无下拉定义时，字符串不当作开关。
        module.config_key = target
        self.refused({'自动执行授权': True, target: '日常筹备'}, [module])

    def test_normal_daily_mail_and_training_configs_still_run(self):
        if training_options is None:
            self.skipTest('需要 NumPy')
        task = SimpleNamespace(default_config={}, config_type={})
        training_options.configure(task, daily=True)
        modules = [FakeModule('estate', '城市地产', 10), FakeModule('signin', '活动签到', 20),
                   FakeModule('mail', '邮件', 30), FakeModule('training', '历练 · 实战锻炼', 35),
                   FakeModule('roam', '城中漫游/足迹', 40), FakeModule('detective', '侦探行令', 50)]
        modules[3].config_key = training_options.TARGET
        config = {'自动执行授权': True, '城市地产': True, '活动签到': True, '邮件': True,
                  training_options.TARGET: '日常筹备', '日常筹备': '实战锻炼',
                  '城中漫游/足迹': True, '侦探行令': False, '总超时（秒）': 600}
        report = DailyOrchestrator(task, modules, self.gateway, config=config,
                                   lease_manager=self.manager).run()
        self.assertEqual([m.calls for m in modules], [1, 1, 1, 1, 1, 0])
        self.assertEqual(report.overall_status, 'completed')

    def test_manual_entry_defaults_authorization_but_keeps_explicit_values(self):
        from tests.test_daily_flow_estate import load_task
        seen = []

        class Spy(DailyOrchestrator):
            def __init__(self, task, modules, gateway, **kwargs):
                seen.append(dict(kwargs['config']))
                super().__init__(task, modules, gateway, **kwargs)

        for value in (MISSING, True, False, 'false', '0', 1, 0, None, ''):
            with self.subTest(value=value):
                task, emit = load_task()
                task.config['保存执行报告'] = False
                if value is MISSING:
                    task.config.pop('自动执行授权', None)
                else:
                    task.config['自动执行授权'] = value
                task.executor.next_frame = Mock()
                entry = type(task).run.__globals__
                with patch.dict(entry, {'DailyOrchestrator': Spy}), \
                        patch.object(DailyOrchestrator, 'run', return_value=DailyReport.create().finish('x')) \
                        if value in (MISSING, True) else nullcontext():
                    task.run()
                expected = True if value is MISSING else value
                self.assertIs(type(seen[-1]['自动执行授权']), type(expected))
                self.assertEqual(seen[-1]['自动执行授权'], expected)
                if value not in (MISSING, True):
                    task.executor.next_frame.assert_not_called()
                    observation = emit.call_args.args[1]
                    self.assertTrue(all(item.value == 'not_authorized' for item in observation.items))

    def timed(self, timeout, modules=None, clock=None, task=None, manager=None):
        clock = clock if clock is not None else [100.0]
        modules = modules if modules is not None else [FakeModule()]
        config = {'自动执行授权': True}
        if timeout is not MISSING:
            config['总超时（秒）'] = timeout
        report = DailyOrchestrator(task or SimpleNamespace(), modules, self.gateway, config=config,
                                   lease_manager=manager or self.manager, clock=lambda: clock[0]).run()
        return report, modules

    def test_invalid_total_timeout_refused_before_lease(self):
        invalid = ('bad', '600s', '', '  ', 'nan', 'NaN', 'inf', '-inf', 'Infinity', '1e400', '-1e400',
                   float('nan'), float('inf'), float('-inf'), -1, -0.5, '-1', True, False,
                   10 ** 400, -10 ** 400, 10 ** 5000, '9' * 5000, None, [600], {'s': 600}, b'600')
        for value in invalid:
            big = type(value) is int and abs(value) > 10 ** 9 or isinstance(value, str) and len(value) > 16
            with self.subTest(value=f'{type(value).__name__}（超长）' if big else value):  # 超长整数 repr 会报错。
                manager = CountingLeaseManager()
                before = self.snapshot()
                self.gateway.deadline = 'untouched'
                try:
                    report, modules = self.timed(value, [FakeModule('a', 'A', 10), FakeModule('b', 'B', 20)],
                                                 manager=manager)
                except Exception as error:  # 配置错误不得变成未处理异常。
                    self.fail(f'未处理异常：{error!r}')
                self.assertEqual([m.calls for m in modules], [0, 0])
                self.assertEqual(manager.acquired, 0)
                self.assertEqual(self.gateway.deadline, 'untouched')
                self.assertEqual(report.overall_status, 'failed')
                self.assertIn('总超时（秒）', report.notes[0])
                self.assertIn('无效', report.notes[0])
                self.assertEqual([r.status for r in report.modules], [ModuleStatus.PENDING] * 2)
                self.assertTrue(all('总超时' in r.note for r in report.modules))
                self.assertEqual(self.snapshot(), before)

    def test_invalid_timeout_keeps_existing_pending_record(self):
        self.journal.legacy_path.write_text('old pending', encoding='utf8')
        report, modules = self.timed('nan')
        self.assertEqual(modules[0].calls, 0)
        self.assertEqual(self.journal.legacy_path.read_text(encoding='utf8'), 'old pending')
        self.assertTrue(report.pending)  # 已有记录照旧提示待核验，不被配置错误掩盖。

    def test_invalid_timeout_refusal_is_read_only_for_legacy_records(self):
        """总超时无效的拒绝路径同样只读：不迁移 daily-pending.json 里的旧咖啡或红藤记录。"""
        from tests.test_pending_records import coffee_record, daily_record, vine_record
        for record, blocks, title in ((coffee_record(), False, '咖啡工坊'), (vine_record(), False, '红藤秘弈'),
                                      (daily_record(), True, '日常操作记录')):
            with self.subTest(title=title):
                for path in self.tmp.iterdir():
                    path.unlink()
                self.journal.path.write_text(json.dumps(record), encoding='utf8')
                manager = CountingLeaseManager()
                before = self.snapshot()
                report, modules = self.timed('nan', manager=manager)
                self.assertEqual((modules[0].calls, manager.acquired), (0, 0))
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(report.pending, blocks)
                self.assertTrue(any(title in note for note in report.notes), report.notes)
        # 没有启用模块时沿用原路径：与 main 一样报「无启用项目」，不报总超时错误。
        for path in self.tmp.iterdir():
            path.unlink()
        report = DailyOrchestrator(SimpleNamespace(), [FakeModule()], self.gateway,
                                   config={'自动执行授权': True, '测试模块': False, '总超时（秒）': 'nan'},
                                   lease_manager=self.manager).run()
        self.assertEqual(report.overall_status, 'no_work')

    def test_valid_total_timeout_values_and_zero_convention(self):
        for value, deadline in ((600, 700.0), (600.0, 700.0), (1, 101.0), (1.5, 101.5), ('600', 700.0),
                                (' 600 ', 700.0), ('1.5', 101.5), ('1e3', 1100.0), (3600, 3700.0)):
            with self.subTest(value=value):
                seen = []
                module = FakeModule()
                module.run = lambda task, lease, gateway, m=module: (
                    seen.append(gateway.deadline) or FakeModule.run(m, task, lease, gateway))
                report, _ = self.timed(value, [module])
                self.assertEqual(seen, [deadline])
                self.assertEqual(report.overall_status, 'completed')
        for value in (MISSING, 0, 0.0, -0.0, '0', '0.0'):
            with self.subTest(value=value):
                seen = []
                module = FakeModule()
                module.run = lambda task, lease, gateway, m=module: (
                    seen.append(gateway.deadline) or FakeModule.run(m, task, lease, gateway))
                report, _ = self.timed(value, [module])
                self.assertEqual(seen, [None])  # 缺省与零值：不设整轮时限（原约定）。
                self.assertEqual(report.overall_status, 'completed')

    def test_total_timeout_stops_following_modules_on_simulated_clock(self):
        clock = [0.0]

        class Slow(FakeModule):
            def run(self, task, lease, gateway):
                clock[0] += 400
                return super().run(task, lease, gateway)

        modules = [Slow('a', 'A', 10), Slow('b', 'B', 20), Slow('c', 'C', 30)]
        report, _ = self.timed('600', modules, clock)
        self.assertEqual([m.calls for m in modules], [1, 1, 0])
        self.assertEqual(report.overall_status, 'timed_out')
        self.assertEqual(report.modules[-1].status, ModuleStatus.PENDING)
        self.assertIn('超过总超时', report.modules[-1].note)

    def test_resume_keeps_round_deadline_and_pending_record(self):
        from src.daily_flow.window_retry import INTERRUPTIONS, blocked
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        clock = [0.0]
        seen = []

        class Popup(FakeModule):
            def run(self, task, lease, gateway):
                seen.append(gateway.deadline)
                if not seen[1:]:
                    self.calls += 1
                    clock[0] = 100.0
                    raise blocked('所选窗口不在前台，已停止输入。')
                return super().run(task, lease, gateway)

        def wait(lease, gateway):
            clock[0] = 200.0
            return True

        module = Popup()
        report, _ = self.timed(600, [module], clock, SimpleNamespace(wait_window_ready=wait))
        self.assertEqual((module.calls, report.overall_status), (2, 'completed'))
        self.assertEqual(seen, [600.0, 600.0])  # 恢复后不按新时刻重算整轮截止时间。

        # 恢复等待越过整轮时限：停止，不再重进。
        clock[0], seen[:] = 0.0, []

        def late(lease, gateway):
            clock[0] = 700.0
            return True

        module = Popup()
        report, _ = self.timed(600, [module], clock, SimpleNamespace(wait_window_ready=late))
        self.assertEqual((module.calls, seen), (1, [600.0]))
        self.assertNotEqual(report.overall_status, 'completed')

        # 已发出领取留下待核验记录：不恢复，记录原样保留。
        clock[0] = 0.0
        driver = Driver()

        class Sent(FakeModule):
            def run(self, task, lease, gateway):
                self.calls += 1
                gateway.dispatch(ActionPlan('m', 'claim', 'HOME', 'claim', '领取', mutating=True), lease,
                                 driver=driver, observe_fresh=lambda: (SimpleNamespace(page='HOME'), ()),
                                 target_ok=lambda *_: True)
                raise blocked('所选窗口不在前台，已停止输入。')

        module = Sent()
        report, _ = self.timed(600, [module], clock, SimpleNamespace(wait_window_ready=wait))
        record = self.journal.path.read_bytes()
        self.assertEqual((module.calls, len(driver.calls)), (1, 1))
        self.assertTrue(report.pending)
        report, _ = self.timed(600, [FakeModule()], clock, SimpleNamespace(wait_window_ready=wait))
        self.assertEqual(report.overall_status, 'uncertain')
        self.assertEqual(self.journal.path.read_bytes(), record)

    def test_report_schema_observation_and_save(self):
        report = DailyReport.create()
        report.modules.append(ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产',
                                           EvidenceLevel.LIVE_PARTIAL, actions=2,
                                           verified_actions=2, returned_home=True, note='已核验'))
        report.action_count, report.verified_count, report.returned_home = 2, 2, True
        report.finish('completed')
        observation = report.to_observation()
        self.assertEqual(observation.page, '一键日常')
        self.assertEqual(observation.items[0].value, 'completed')
        path = report.save(self.tmp / 'reports')
        data = json.loads(path.read_text(encoding='utf8'))
        self.assertEqual(data['modules'][0]['status'], 'completed')
        self.assertEqual(data['returned_home'], True)
        self.assertNotIn('frame', data)


if __name__ == '__main__':
    unittest.main()
