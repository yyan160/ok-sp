"""只用大世界和主菜单标识的入口，不应为取常量加载领奖读图和执行流程。"""
import ast
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import unittest

from tests.test_architecture import MODULES, ROOT, imports, under


CALLERS = {
    MODULES + '.bounty': ('HOME', 'MENU'),
    MODULES + '.go_home': ('HOME', 'MENU'),
    MODULES + '.street_hunt': ('HOME', 'MENU'),
    MODULES + '.street_ui': ('MENU',),
    'src.gacha.importer': ('HOME', 'MENU'),
}
REWARD_FLOW = tuple(MODULES + '.' + name for name in ('reward_ui', 'reward_cycle', 'pc_cycle'))


def probe():
    from src.daily_flow.modules import reward_types

    check = unittest.TestCase()
    for name, keys in CALLERS.items():
        module = import_module(name)
        for key in keys:
            check.assertIs(getattr(module, key), getattr(reward_types, key), f'{name}.{key}')
        check.assertFalse(set(REWARD_FLOW).intersection(sys.modules), name)


class RewardPageConstantsTests(unittest.TestCase):
    def test_page_constants_do_not_come_from_reward_flow(self):
        for name in CALLERS:
            path = Path(*name.split('.')).with_suffix('.py')
            tree = ast.parse((ROOT / path).read_bytes())
            with self.subTest(module=name):
                for line, target in imports(tree, name.rpartition('.')[0]):
                    self.assertFalse(under(target, *REWARD_FLOW), f'{path}:{line} -> {target}')

    @unittest.skipUnless(find_spec('numpy') and find_spec('cv2'), '需要 NumPy 和 OpenCV')
    def test_cold_import_keeps_shared_page_ids(self):
        code = 'from tests.test_reward_page_constants import probe; probe()'
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code], cwd=ROOT,
                                capture_output=True, encoding='utf-8', timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
