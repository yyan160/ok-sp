from pathlib import Path
import subprocess
import sys
import unittest


class TrainingVisionBoundaryTest(unittest.TestCase):
    def test_navigation_and_entry_check_do_not_load_combat_or_the_runner(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
from types import SimpleNamespace
from src.daily_flow.modules import training_nav as nav

task = SimpleNamespace(config={'允许消耗精力领奖': True, '领取倍率': '单倍（30精力）'})
assert nav.authorized(task)
assert nav.navigation_scene(None, task, None, lambda *args: None) == nav.Scene()
for name in ('training_run', 'combat', 'training_reward_search'):
    assert 'src.daily_flow.modules.' + name not in sys.modules, name
"""
        result = subprocess.run([sys.executable, '-B', '-c', code], cwd=root,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_target_recognition_does_not_load_training_runner(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
from src.daily_flow.modules import training_targets
from src.daily_flow.modules.training_vision import Scene

runner = 'src.daily_flow.modules.training_run'
assert runner not in sys.modules

def hit(name, *args):
    return (1, 1) if name in ('hud_h', 'training_gate') else None

assert training_targets.recognize(None, None, hit, training_targets.EXERCISE) == Scene('gate_walk')
assert training_targets.recognize(None, None, hit, training_targets.OFF) == Scene()
assert runner not in sys.modules
"""
        result = subprocess.run([sys.executable, '-c', code], cwd=root,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
