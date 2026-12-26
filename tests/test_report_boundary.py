"""报告展示不能为了取得名称、提示或恢复次数而加载任务执行流程。"""
from pathlib import Path
import subprocess
import sys
import unittest

from src.daily_flow import daily_catalog, daily_order, orchestrator, report, window_retry
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.modules import pass_xp


class ReportBoundaryTests(unittest.TestCase):
    def test_report_runs_without_scheduler_or_gameplay(self):
        root = Path(__file__).resolve().parents[1]
        # 单独解释器运行，覆盖生成报告时才执行的函数内导入。
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from src.daily_flow import report
from src.daily_flow.contracts import ModuleResult, ModuleStatus

run = report.DailyReport.create()
run.notes.append('「邮件」被打断（目标被遮挡），窗口恢复后从该项继续（第 1 次）。')
result = ModuleResult('mail', ModuleStatus.COMPLETED, '邮件')
report.module_failure(run, result)
report.compact_notes(run.notes)
for name in ('orchestrator', 'daily_order', 'modules', 'actions'):
    if 'src.daily_flow.' + name in sys.modules:
        raise AssertionError(name)
"""
        check = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c', code, str(root)],
                               cwd=root, capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(check.returncode, 0, check.stderr)

    def test_shared_names_and_existing_imports(self):
        for name in ('MODULES', 'EXTRAS', 'DEFAULT', 'DAILY', 'KEYS'):
            self.assertIs(getattr(daily_order, name), getattr(daily_catalog, name))
        self.assertIs(report.EXTRAS, daily_order.EXTRAS)
        self.assertEqual(orchestrator.MAX_RESUMES, 2)
        self.assertEqual(report.MAX_RESUMES, window_retry.MAX_RESUMES)
        self.assertEqual(window_retry.MAX_RESUMES, orchestrator.MAX_RESUMES)

    def test_completion_notes_follow_the_same_rules(self):
        def shows(module, note=''):
            return report.show_reason(ModuleResult(module, ModuleStatus.COMPLETED, note=note))

        self.assertTrue(shows('extra_coffee'))
        self.assertFalse(shows('mail'))
        self.assertFalse(shows('detective', '已领取'))
        self.assertTrue(shows('detective', '纪事' + pass_xp.WEEKLY_FULL))
        self.assertFalse(shows('mail', pass_xp.WEEKLY_FULL))
