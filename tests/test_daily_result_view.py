"""#42 一键日常逐项结果展示：合成测试，不连接游戏。"""
import importlib.util
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
from threading import Event
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.journal import NoPendingJournal
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import (DailyReport, RESULT_COUNTS, RESULT_PREFIX, display_reason,
                                   final_modules, format_results, insert_skipped, result_rows)
from src.daily_flow.modules.training_run import ALLOW, TARGET

ORDERS = {'estate': 10, 'signin': 20, 'mail': 30, 'training': 35, 'roam': 40, 'detective': 50}


class Step:
    def __init__(self, module_id, title, order, result=None, on_run=None):
        self.module_id, self.title, self.config_key, self.order = module_id, title, title, order
        self.evidence_level = EvidenceLevel.LIVE_VERIFIED
        self.result, self.on_run, self.calls = result, on_run, 0

    def run(self, task, lease, gateway):
        self.calls += 1
        if self.on_run:
            self.on_run()
        return self.result or ModuleResult(self.module_id, ModuleStatus.COMPLETED, self.title,
                                           self.evidence_level, 1, 1, returned_home=True)


def mixed_round():
    """邮件完成后总超时：漫游未开始；历练在构建模块时因未授权跳过。"""
    clock = [0.0]
    mail = Step('mail', '邮件', 30, on_run=lambda: clock.__setitem__(0, 700.0))
    roam = Step('roam', '城中漫游/足迹', 40)
    gateway = ActionGateway(SimpleNamespace(), NoPendingJournal())
    report = DailyOrchestrator(SimpleNamespace(), [mail, roam], gateway,
                               config={'自动执行授权': True, '总超时（秒）': 600},
                               lease_manager=WindowLeaseManager(), clock=lambda: clock[0]).run()
    insert_skipped(report, ModuleResult('training', ModuleStatus.NOT_AUTHORIZED, '历练 · 实战锻炼',
                                        note='请选择分类和副本，并允许消耗精力领奖'), 35, ORDERS)
    return report, roam


class ResultRowsTests(unittest.TestCase):
    def test_skipped_done_and_not_started_are_listed_separately(self):
        report, roam = mixed_round()
        self.assertEqual(roam.calls, 0)
        rows = result_rows(report)
        self.assertEqual(rows, [
            (RESULT_COUNTS, '已完成 1 · 已跳过 1 · 未开始 1 · 待核验 0 · 未完成 0'),
            (RESULT_PREFIX + '邮件', '已完成'),
            (RESULT_PREFIX + '历练 · 实战锻炼', '已跳过（未授权）：请选择分类和副本，并允许消耗精力领奖'),
            (RESULT_PREFIX + '城中漫游/足迹', '未开始：超过总超时，未执行。'),
        ])
        # 只调整展示：整轮状态仍按原口径。
        self.assertEqual(report.overall_status, 'timed_out')

    def test_failed_and_to_verify_show_reasons(self):
        report = DailyReport.create()
        report.modules += [
            ModuleResult('estate', ModuleStatus.FAILED, '城市地产', note='未确认返回主界面。'),
            ModuleResult('signin', ModuleStatus.UNCERTAIN, '活动签到', note='领取结果不明，未重试'),
            ModuleResult('mail', ModuleStatus.UNCONFIRMED, '邮件'),
            ModuleResult('roam', ModuleStatus.PARTIAL, '城中漫游/足迹', note='已核验 1/3 场'),
            ModuleResult('detective', ModuleStatus.NOT_IMPLEMENTED, '侦探行令', note='尚未完成实机自动闭环'),
        ]
        rows = dict(result_rows(report))
        self.assertEqual(rows[RESULT_COUNTS], '已完成 0 · 已跳过 1 · 未开始 0 · 待核验 2 · 未完成 2')
        self.assertEqual(rows[RESULT_PREFIX + '城市地产'], '失败：未确认返回主界面。')
        self.assertEqual(rows[RESULT_PREFIX + '活动签到'], '待核验（结果不明）：领取结果不明，未重试')
        self.assertEqual(rows[RESULT_PREFIX + '邮件'], '待核验（结果未确认）：未给出原因')
        self.assertEqual(rows[RESULT_PREFIX + '城中漫游/足迹'], '未完成（部分完成）：已核验 1/3 场')
        self.assertEqual(rows[RESULT_PREFIX + '侦探行令'], '已跳过（缺少适配）：尚未完成实机自动闭环')

    def test_same_module_is_shown_once_with_its_final_result(self):
        report = DailyReport.create()
        report.modules += [ModuleResult('mail', ModuleStatus.FAILED, '邮件', note='被打断'),
                           ModuleResult('roam', ModuleStatus.COMPLETED, '城中漫游/足迹'),
                           ModuleResult('mail', ModuleStatus.COMPLETED, '邮件')]
        self.assertEqual([m.module_id for m in final_modules(report.modules)], ['mail', 'roam'])
        rows = result_rows(report)
        self.assertEqual(rows[0][1], '已完成 2 · 已跳过 0 · 未开始 0 · 待核验 0 · 未完成 0')
        self.assertEqual(rows[1], (RESULT_PREFIX + '邮件', '已完成'))
        self.assertEqual(len(report.to_observation().items), 2)

    def test_build_skip_is_not_added_twice_and_goes_last_without_order(self):
        report = DailyReport.create()
        skip = ModuleResult('training', ModuleStatus.NOT_AUTHORIZED, '历练', note='未授权')
        insert_skipped(report, skip, 35, ORDERS)
        insert_skipped(report, skip, 35, ORDERS)
        self.assertEqual(len(report.modules), 1)
        self.assertEqual(result_rows(DailyReport.create()), [(RESULT_COUNTS, '本轮没有项目结果')])


class SanitizeTests(unittest.TestCase):
    def test_raw_exception_text_paths_and_long_numbers_are_hidden(self):
        uid = '1234567890'
        cases = {
            f'RuntimeError: 识别到 某玩家 UID {uid}；附件 金币': '运行异常（RuntimeError）',
            f'未确认返回；待核文件=C:\\Users\\someone\\ok-sp\\daily.json（非日志）': None,
            f'签到格 {uid} 不一致': '签到格 〈数字已隐藏〉 不一致',
        }
        for note, expected in cases.items():
            text = display_reason(ModuleResult('m', ModuleStatus.FAILED, '模块', note=note))
            self.assertNotIn(uid, text)
            self.assertNotIn('someone', text)
            self.assertNotIn('某玩家', text)
            self.assertLessEqual(len(text), 80)
            if expected:
                self.assertEqual(text, expected)
        self.assertIn('〈本地路径〉', display_reason(ModuleResult(
            'm', ModuleStatus.FAILED, note='模板目录 /home/someone/ok-sp/assets 不完整')))

    def test_observation_and_rows_use_the_sanitised_reason(self):
        report = DailyReport.create()
        report.modules.append(ModuleResult('mail', ModuleStatus.FAILED, '邮件',
                                           note='ValueError: 邮件正文 亲爱的玩家 13800000000'))
        report.notes.append('「邮件」被打断；C:\\Users\\someone\\pending.json')
        observation = report.to_observation()
        shown = observation.note + format_results(report) + ''.join(
            item.name + item.value + item.evidence for item in observation.items)
        for secret in ('亲爱的玩家', '13800000000', 'someone'):
            self.assertNotIn(secret, shown)
        self.assertEqual(observation.items[0].value, 'failed')  # 总览窗口仍按状态值着色。
        self.assertEqual(observation.items[0].evidence, '运行异常（ValueError）')
        self.assertIn('已完成 0 · 已跳过 0 · 未开始 0 · 待核验 0 · 未完成 1', observation.note)
        # 保存的报告沿用原格式，不改写原始说明。
        self.assertIn('亲爱的玩家', report.as_dict()['modules'][0]['note'])


class PreviousPendingTests(unittest.TestCase):
    MESSAGE = ('存在未核验的日常操作记录，禁止新的自动输入；请先人工核对（操作=mail:mail_all；预期=领取全部邮件；'
               '状态=已提交待核验；时间=2026-12-20T09:15:42+08:00；'
               '待核文件=C:\\Users\\someone\\ok-sp\\configs\\daily-pending.json（非日志，清空日志无效））。')

    def blocked(self, message=MESSAGE):
        # 与编排器开始前被拦下时的报告形状一致。
        report = DailyReport.create()
        report.modules += [ModuleResult(m, ModuleStatus.UNCERTAIN, t, note=message)
                           for m, t in (('estate', '城市地产'), ('mail', '邮件'), ('roam', '城中漫游/足迹'))]
        report.pending = True
        report.notes.append(message)
        return report.finish('uncertain')

    def test_build_time_skip_does_not_hide_the_previous_record(self):
        report = self.blocked()
        insert_skipped(report, ModuleResult('training', ModuleStatus.NOT_AUTHORIZED, '历练 · 实战锻炼',
                                            note='请选择分类和副本'), 35, ORDERS)
        rows = result_rows(report)
        self.assertEqual(rows[1], ('上轮操作待核验', '存在未核验的操作记录，请人工核对：操作 mail:mail_all · '
                                              '时间 2026-12-20T09:15:42+08:00 · 记录文件 daily-pending.json'))
        self.assertEqual(rows[0][1], '已完成 0 · 已跳过 1 · 未开始 3 · 待核验 0 · 未完成 0；上轮操作待核验 1')
        self.assertNotIn('someone', format_results(report) + report.to_observation().note)

    def test_legacy_and_unreadable_records_show_only_file_names(self):
        legacy = '存在旧的 estate-pending.txt，禁止新的自动输入；请先人工核对并归档。'
        self.assertEqual(dict(result_rows(self.blocked(legacy)))['上轮操作待核验'],
                         '存在旧的地产待核验记录，请人工核对并归档 · 记录文件 estate-pending.txt')
        broken = ('存在未核验的日常操作记录，禁止新的自动输入；请先人工核对'
                  '（记录文件 /home/someone/ok-sp/configs/daily-pending.json 无法读取或已损坏）。')
        self.assertEqual(dict(result_rows(self.blocked(broken)))['上轮操作待核验'],
                         '存在未核验的操作记录，请人工核对：记录文件 daily-pending.json · 记录无法读取，原样保留')

    def test_a_module_that_acted_is_never_treated_as_blocked(self):
        report = self.blocked()
        report.modules[0].actions = report.action_count = 1
        rows = dict(result_rows(report))
        self.assertNotIn('上轮操作待核验', rows)
        self.assertTrue(rows[RESULT_PREFIX + '城市地产'].startswith('待核验（结果不明）：'))


def load_task():
    """用替身 OK 导入 DailyUnifiedTask。executor 与真实 BaseTask 一样是只读属性，info_set 写 info 字典。"""
    import src
    from src import tasks

    class Base:
        def __init__(self):
            self.default_config, self.config_type, self.info = {}, {}, {}
            self._executor = SimpleNamespace(check_enabled=Mock(), exit_event=Event())
            self.log_warning, self.sleep = Mock(), Mock()

        @property
        def executor(self):
            return self._executor

        def info_set(self, key, value):
            self.info[key] = value

    ok, kit, errors = (ModuleType(name) for name in ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions'))
    ok.BaseTask = Base
    ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=Mock())))
    errors.FinishedException = type('FinishedException', (Exception,), {})
    errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
    kit.icon = lambda name: name
    stubs = {'ok': ok, 'ok.ui.qt.kit': kit, 'ok.task.exceptions': errors}
    with ExitStack() as cleanup:
        # 只还原被替换的模块，保留导入期间首次加载的真实依赖。导入基类还会写父包属性。
        for key in (*stubs, 'src.tasks.BaseSPTask'):
            if key in sys.modules:
                cleanup.callback(sys.modules.__setitem__, key, sys.modules[key])
            else:
                cleanup.callback(sys.modules.pop, key, None)
        cleanup.enter_context(patch.object(tasks, 'BaseSPTask', None, create=True))
        sys.modules.update(stubs)
        sys.modules.pop('src.tasks.BaseSPTask', None)
        file = Path(src.__file__).parent / 'tasks' / 'DailyUnifiedTask.py'
        spec = importlib.util.spec_from_file_location('test_daily_result_view_entry', file)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module, ok.og.my_app.ready.emit


class DailyTaskDisplayTests(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.daily_resume import CheckpointStore
        self.module, self.emit = load_task()
        self.enterContext(patch.object(self.module, 'load_local_profiles', return_value={}))
        self.task = self.module.DailyUnifiedTask()
        self.task.checkpoint_store = CheckpointStore(Path(self.enterContext(TemporaryDirectory())) / 'daily-resume.json')
        self.task.config = dict(self.task.default_config)
        self.task.config.update({'自动历练': True, '按培养目标选副本': False,
                                 TARGET: '日常筹备', '日常筹备': '实战锻炼', ALLOW: False})
        self.seen = []
        outer = self

        class Orchestrator:
            def __init__(self, task, modules, gateway, **kwargs):
                outer.seen.append([m.module_id for m in modules])

            def run(self):
                report = DailyReport.create()
                report.modules += [
                    ModuleResult('estate', ModuleStatus.COMPLETED, '城市地产', returned_home=True),
                    ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', returned_home=True),
                    ModuleResult('roam', ModuleStatus.PENDING, '城中漫游/足迹', note='超过总超时，未执行。'),
                ]
                return report.finish('timed_out')

        self.enterContext(patch.object(self.module, 'DailyOrchestrator', Orchestrator))

    def rows(self):
        return [(k, v) for k, v in self.task.info.items() if k == RESULT_COUNTS or k.startswith(RESULT_PREFIX)]

    def test_unauthorised_training_is_shown_between_mail_and_roam(self):
        self.task.config['保存执行报告'] = False
        self.task.run()
        self.assertNotIn('training', self.seen[0])  # 未授权历练仍不进入调度。
        self.assertEqual(self.rows(), [
            (RESULT_COUNTS, '已完成 2 · 已跳过 1 · 未开始 1 · 待核验 0 · 未完成 0'),
            (RESULT_PREFIX + '城市地产', '已完成'),
            (RESULT_PREFIX + '邮件', '已完成'),
            (RESULT_PREFIX + '历练 · 实战锻炼', '已跳过（未授权）：请选择分类和副本，并允许消耗精力领奖'),
            (RESULT_PREFIX + '城中漫游/足迹', '未开始：超过总超时，未执行。'),
        ])
        observation = self.emit.call_args.args[1]
        self.assertEqual([i.name for i in observation.items],
                         ['城市地产', '邮件', '历练 · 实战锻炼', '城中漫游/足迹'])

    def test_complete_summary_is_reconciled_after_unauthorised_build_skip(self):
        self.task.config['保存执行报告'] = False
        report = DailyReport.create().finish('completed')
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', returned_home=True))
        with patch.object(self.module, 'DailyOrchestrator') as conductor, patch(
            'src.daily_shutdown.capture_daily_game', return_value={'pid': 7}
        ), patch('src.daily_shutdown.shutdown_bound_game') as shutdown:
            conductor.return_value.run.return_value = report
            self.task.run()
            shutdown.assert_not_called()
        self.assertEqual(report.overall_status, 'partial')
        self.assertIn('部分完成', self.task.info['任务结果'])
        self.assertTrue(any(m.module_id == 'training' and m.status is ModuleStatus.NOT_AUTHORIZED
                            for m in report.modules))

    def test_next_round_has_no_stale_rows(self):
        self.task.info[RESULT_PREFIX + '侦探行令'] = '失败：上一轮'
        self.task.config.update({'保存执行报告': False, ALLOW: True, '日常筹备': '实战锻炼'})
        with patch.object(self.module.training_run, 'authorized', return_value=True):
            self.task.run()
        keys = [k for k, _ in self.rows()]
        self.assertNotIn(RESULT_PREFIX + '侦探行令', keys)
        self.assertNotIn(RESULT_PREFIX + '历练 · 实战锻炼', keys)  # 已授权时不再显示构建期跳过。

    def test_only_a_finished_recheck_with_nothing_left_skips_the_window(self):
        self.task.config.update({'保存执行报告': False, '自动历练': False})
        for status, pending, rechecked, shown in (('completed', False, True, 0), ('completed', False, False, 1),
                                                 ('uncertain', True, True, 1), ('partial', False, True, 1)):
            self.emit.reset_mock()
            report = DailyReport.create().finish(status)
            report.rechecked, report.pending = rechecked, pending
            report.modules.append(ModuleResult('mail', ModuleStatus.SKIPPED_NO_WORK, '邮件', returned_home=True))
            with patch.object(self.module.DailyOrchestrator, 'run', return_value=report), patch(
                'src.daily_shutdown.capture_daily_game', return_value={'pid': 7}
            ), patch('src.daily_shutdown.shutdown_bound_game') as shutdown:
                self.task.run()
                self.assertEqual(shutdown.call_count, int(status == 'completed' and not pending))
            self.assertEqual(self.emit.call_count, shown)
            self.assertIn('任务结果', self.task.info)

    def test_unclear_free_claim_stays_on_result_page_unless_the_round_stops(self):
        self.task.config.update({'保存执行报告': False, '自动历练': False})
        for stopped, status, shown in ((False, ModuleStatus.COMPLETED, 0), (True, ModuleStatus.PENDING, 1),
                                       (False, ModuleStatus.FAILED, 1)):
            self.emit.reset_mock()
            report = DailyReport.create().finish('uncertain')
            report.pending = report.waiting_review = True
            report.round_stopped = stopped
            report.modules.extend([ModuleResult('mail', ModuleStatus.SKIPPED_PENDING, '邮件', note='上次邮件待核验'),
                                   ModuleResult('other', status, '后续项', returned_home=True)])
            with patch.object(self.module.DailyOrchestrator, 'run', return_value=report), patch(
                'src.daily_shutdown.capture_daily_game', return_value={'pid': 7}
            ), patch('src.daily_shutdown.shutdown_bound_game') as shutdown:
                self.task.run()
                shutdown.assert_not_called()
            self.assertEqual(self.emit.call_count, shown)
            self.assertIn('下次运行时自动核对', self.task.info[RESULT_PREFIX + '邮件'])

    def test_last_track_claim_also_waits_for_next_run(self):
        report = DailyReport.create().finish('completed')
        again = DailyReport.create().finish('uncertain')
        again.modules.append(ModuleResult('detective', ModuleStatus.UNCERTAIN, '侦探行令'))
        again.locked([SimpleNamespace(file_name='daily-pending-detective.json', title='侦探行令记录')])
        again.review_later()
        with patch.object(self.module.DailyOrchestrator, 'run', return_value=again):
            self.task.claim_again({'侦探行令': True}, report)
        self.assertTrue(report.waiting_review)
        self.assertEqual(report.locks, again.locks)
        self.assertIn('下次运行时自动核对', report.to_observation().headline)

    def test_failed_save_still_shows_recheck_result(self):
        self.task.config.update({'保存执行报告': True, '自动历练': False})
        report = DailyReport.create().finish('completed')
        report.rechecked = True
        report.modules.append(ModuleResult('mail', ModuleStatus.COMPLETED, '邮件', returned_home=True))
        with patch.object(self.module.DailyOrchestrator, 'run', return_value=report), patch(
            'src.daily_shutdown.capture_daily_game', return_value={'pid': 7}
        ), patch('src.daily_shutdown.shutdown_bound_game') as shutdown, patch.object(
            DailyReport, 'save', side_effect=OSError()
        ):
            self.task.run()
            shutdown.assert_not_called()
        self.emit.assert_called_once()

    def test_rows_and_window_remain_when_saving_fails(self):
        for error in (OSError('disk full'), ValueError('bad json')):
            self.emit.reset_mock()
            self.task.info.clear()
            with patch.object(DailyReport, 'save', side_effect=error):
                if isinstance(error, OSError):
                    self.task.run()
                else:
                    with self.assertRaises(ValueError):
                        self.task.run()
            self.assertEqual(len(self.rows()), 5)
            self.assertIn('任务结果', self.task.info)
            self.emit.assert_called_once()


@unittest.skipUnless(importlib.util.find_spec('PySide6'), '离屏界面测试需要 PySide6（Windows 运行环境自带）')
class OverviewOffscreenTests(unittest.TestCase):
    def setUp(self):
        # 断点默认与用户配置同目录。模拟任务和结果窗口不能读写真实断点或相互带入旧结果。
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch('src.daily_flow.daily_resume.DEFAULT_CHECKPOINT_PATH',
                                folder / 'daily-resume.json'))

    def test_one_previous_claim_blocks_six_modules_without_repeating_it(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from src.overview import Overview, PENDING_ENTRY
        app = QApplication.instance() or QApplication([])
        message = PreviousPendingTests.MESSAGE.replace('mail:mail_all', 'training:training_reward')
        report = DailyReport.create()
        report.pending = True
        report.notes.extend([message, '报告保存失败：OSError'])
        names = ['城市地产', '活动签到', '邮件', '历练 · 资金筹集', '城中漫游/足迹', '侦探行令']
        report.modules = [ModuleResult(str(i), ModuleStatus.UNCERTAIN, name, note=message)
                          for i, name in enumerate(names)]
        report.finish('uncertain')
        original = report.as_dict()
        view = Overview()
        self.addCleanup(view.deleteLater)
        view.show_observation(report.to_observation())
        app.processEvents()
        text = view.toPlainText()
        for part in ('上轮操作待核验', '历练领奖', 'daily-pending.json', '09:15:42', '未开始（6 项）',
                     '报告保存失败', PENDING_ENTRY, *names):
            self.assertEqual(text.count(part), 1, part)
        for part in ('someone', '待核账', 'training:training_reward', '领取全部邮件'):
            self.assertNotIn(part, text)
        self.assertEqual(report.as_dict(), original)
        self.assertEqual(format_results(report).count('daily-pending.json'), 1)

    def test_overview_window_lists_each_item_without_raw_text(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        from src.overview import Overview
        app = QApplication.instance() or QApplication([])
        report, _ = mixed_round()
        report.modules.append(ModuleResult('detective', ModuleStatus.FAILED, '侦探行令',
                                           note='RuntimeError: 行令 某玩家 1234567890'))
        view = Overview()
        view.show_observation(report.to_observation())
        app.processEvents()
        text = view.toPlainText()
        for name in ('邮件', '历练 · 实战锻炼', '城中漫游/足迹', '侦探行令', '运行异常（RuntimeError）'):
            self.assertIn(name, text)
        self.assertNotIn('某玩家', text)
        self.assertNotIn('1234567890', text)


if __name__ == '__main__':
    unittest.main()
