"""只比较临时配置、格式化抽卡停止信息，不加载真实任务或发送输入。"""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest


def _probe():
    from src.daily_flow import daily_presets, stop_outcome

    check = unittest.TestCase()
    with TemporaryDirectory() as folder:
        path = Path(folder) / 'settings.json'
        path.write_text('{"高级设置":true,"自动历练":true}', encoding='utf-8')
        daily_presets.check_current_file(path, {'自动历练': True})
        with check.assertRaisesRegex(ValueError, '已变化'):
            daily_presets.check_current_file(path, {'自动历练': 1})

    run = SimpleNamespace(fresh=lambda: ())
    for info, step in (({'抽卡导入': '打开破幕记录'}, '打开破幕记录'), ({}, '启动阶段')):
        result = stop_outcome.gacha_result('抽卡总结', '测试中断', info, run)
        check.assertEqual(result.step, step)
    check.assertFalse({'src.task_settings', 'src.gacha.importer'}.intersection(sys.modules))


class SharedEntryKeyTests(unittest.TestCase):
    def test_cold_callers_do_not_load_settings_or_importer(self):
        code = ('import sys; sys.path.insert(0, sys.argv[1]); '
                'from tests.test_shared_entry_keys import _probe; _probe()')
        result = subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', '-c', code,
                                 str(Path(__file__).resolve().parents[1])],
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_original_names_are_still_available(self):
        from src import gacha, task_registry, task_settings
        from src.gacha import importer

        self.assertEqual(task_registry.ADVANCED, '高级设置')
        self.assertIs(task_settings.ADVANCED, task_registry.ADVANCED)
        self.assertEqual(gacha.PROGRESS, '抽卡导入')
        self.assertIs(importer.PROGRESS, gacha.PROGRESS)
