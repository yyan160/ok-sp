"""在独立进程验证历练费用测试不会影响随后加载的任务。"""
from pathlib import Path
import subprocess
import sys
import unittest

from tests.test_training_cost_display import HAS_OK, tr


@unittest.skipIf(tr is None, '需要 NumPy')
class TrainingImportIsolationTests(unittest.TestCase):
    def check_process(self, code):
        result = subprocess.run([sys.executable, '-B', '-c', code], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, encoding='utf-8', errors='replace', timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout[-500:] + result.stderr[-1500:])

    @unittest.skipUnless(HAS_OK, '需要 OK 运行库')
    def test_real_framework_keeps_a_single_base_class(self):
        self.check_process("""
from types import SimpleNamespace
import ok
from tests.test_training_cost_display import _training_task

_training_task()
from src.tasks.AssistTask import CombatAssist
from src.daily_flow.modules import combat

assert issubclass(ok.TriggerTask, ok.BaseTask)
assert CombatAssist.__mro__.count(ok.BaseTask) == 1
task = CombatAssist(executor=SimpleNamespace(scene=None), app=None)
assert task.default_config[combat.ATTACK] is True
""")

    def test_stub_does_not_remain_on_task_package(self):
        self.check_process("""
import sys
from types import ModuleType
from unittest.mock import patch
import src.tasks as tasks
from tests import test_training_cost_display as display

fake = ModuleType('ok')
fake.BaseTask = type('BaseTask', (), {})
kit = ModuleType('ok.ui.qt.kit')
kit.icon = lambda name: None
names = ('BaseSPTask', 'CombatTask', 'TrainingTask')
def load_stub():
    stubs = {'ok': fake, 'ok.ui.qt.kit': kit}
    with patch.object(display, '_ok_task_modules', return_value=stubs):
        module, task = display._training_task()
        assert isinstance(task, fake.BaseTask)

load_stub()
for name in names:
    assert name not in vars(tasks), name
    assert 'src.tasks.' + name not in sys.modules, name

original = {name: ModuleType('src.tasks.' + name) for name in names}
for name, module in original.items():
    setattr(tasks, name, module)
    sys.modules[module.__name__] = module
load_stub()
for name, module in original.items():
    assert vars(tasks)[name] is sys.modules[module.__name__] is module, name
""")
