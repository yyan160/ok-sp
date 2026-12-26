"""在独立解释器中检查玩法包的导入边界和旧接口。"""
from pathlib import Path
import subprocess
import sys
import unittest


class GameplayImportTests(unittest.TestCase):
    def test_rules_do_not_load_the_estate_task_or_inputs(self):
        # 父进程可能已运行过地产测试，不能用它的模块缓存判断首次导入。
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from src.daily_flow import modules
from src.daily_flow.modules import vine_rules

blocked = {'src.daily_flow.modules.estate', 'src.daily_flow.modules.unavailable',
           'src.daily_flow.estate_runner', 'src.estate_run',
           'src.daily_flow.actions', 'src.daily_flow.journal'}
assert not blocked.intersection(sys.modules), sorted(blocked.intersection(sys.modules))
assert set(modules.__all__) <= set(dir(modules))
from src.daily_flow.modules import UnavailableModule
assert 'src.daily_flow.modules.estate' not in sys.modules
from src.daily_flow.modules.unavailable import UnavailableModule as direct
assert UnavailableModule is direct
from src.daily_flow.modules import EstateModule
from src.daily_flow.modules.estate import EstateModule as estate
assert EstateModule is estate
assert not hasattr(modules, 'unknown_task')
"""
        result = subprocess.run([sys.executable, '-I', '-B', '-S', '-X', 'utf8', '-c', code,
                                 str(Path(__file__).resolve().parents[1])],
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
