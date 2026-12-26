"""共享键帽只读识别与各玩法的依赖边界，不启动游戏。"""
import ast
from pathlib import Path
import subprocess
import sys
import unittest

from src.daily_flow import key_vision
from src.daily_flow.modules import training_reward_vision
from tests.test_architecture import imports, under


ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / 'src' / 'daily_flow'


class KeyVisionTests(unittest.TestCase):
    def test_shared_reader_imports_without_game_or_vision_runtime(self):
        # 单独的解释器避免其他用例已经导入历练、OK 或 OpenCV 而掩盖问题。
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from src.daily_flow import key_vision
for name in ('cv2', 'numpy', 'ok', 'PySide6', 'src.daily_flow.modules.training_reward_vision',
             'src.daily_flow.modules.training_vision'):
    if name in sys.modules:
        raise AssertionError(name)
"""
        result = subprocess.run([sys.executable, '-B', '-I', '-S', '-c', code, str(ROOT)], cwd=ROOT,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_old_training_names_share_the_implementation(self):
        for name in ('KEY_INSIDE', 'hud_key', 'key_inside', 'prompt_key', 'f_prompt', 'button_key'):
            self.assertIs(getattr(training_reward_vision, name), getattr(key_vision, name))
        self.assertTrue((ROOT / 'assets' / 'templates' / key_vision.F_TEMPLATE).is_file())

    def test_non_training_consumers_do_not_import_training_rewards(self):
        for name in ('activities', 'battle_mode', 'modules/coffee_nav', 'modules/hotel_entry',
                     'modules/hotel_sight', 'modules/hotel_special', 'modules/pc_ui', 'modules/street_ui'):
            path = FLOW / (name + '.py')
            tree = ast.parse(path.read_text(encoding='utf-8-sig'))
            package = '.'.join(path.parent.relative_to(ROOT).parts)
            for line, target in imports(tree, package):
                self.assertFalse(under(target, 'src.daily_flow.modules.training_reward_vision'),
                                 f'{name}:{line} 请使用共享键帽识别模块')

    def test_shared_reader_has_no_gameplay_dependencies(self):
        tree = ast.parse((FLOW / 'key_vision.py').read_text(encoding='utf-8-sig'))
        for line, target in imports(tree, 'src.daily_flow'):
            self.assertFalse(under(target, 'src.daily_flow.modules', 'src.tasks'),
                             f'key_vision:{line} 不应依赖 {target}')
