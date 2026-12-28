"""检查领奖模块之间的导入，含函数内导入和相对导入。"""
import ast
from collections import Counter
import subprocess
import sys
import unittest

from tests.test_architecture import MODULES, ROOT, imports

FOLDER = ROOT / 'src/daily_flow/modules'
# 只允许保留已有引用。拆掉一处，就从这里删掉对应的名字。
ALLOWED = {
    'detective': 'reward_cycle.RewardModule',
    'mail': 'reward_cycle.RewardModule',
    'pc_cycle': 'roam_paging',
    'pc_ui': '',
    'reward_cycle': ('reward_ui.Profile reward_ui.NativeReader reward_ui.NativeRewardDriver '
                     'reward_ui.required_features pc_cycle.run_pc pc_cycle.recover_pc pc_ui.templates'),
    'reward_ui': 'pc_ui.read_pc',
    'roam': 'reward_cycle.RewardModule',
    'roam_paging': '',
    'signin': 'reward_cycle.RewardModule',
}
READERS = ('detective_reader', 'mail_reader', 'roam_reader', 'signin_reader', 'pc_page')


def references(name):
    tree = ast.parse((FOLDER / (name + '.py')).read_text(encoding='utf-8-sig'))
    return imports(tree, MODULES)


class RewardImportTests(unittest.TestCase):
    def test_remaining_imports(self):
        for name, allowed in ALLOWED.items():
            found = Counter()
            for line, target in references(name):
                target = target.removeprefix(MODULES + '.')
                if target.split('.')[0] in ALLOWED:
                    print(f'{name}.py:{line} -> {target}')
                    found[target] += 1
            with self.subTest(name=name):
                self.assertEqual(found - Counter(allowed.split()), {})

    def test_readers_only_use_page_helpers_and_paging(self):
        for name in (*READERS, 'roam_paging'):
            for line, target in references(name):
                other = target.removeprefix(MODULES + '.').split('.')[0]
                if other in ALLOWED or other in READERS:
                    self.assertIn((name, other), {
                        ('detective_reader', 'pc_page'), ('roam_reader', 'pc_page'),
                        ('roam_reader', 'roam_paging'),
                    }, f'{name}.py:{line} 不应导入 {target}')

    def test_readers_load_without_execution(self):
        code = """
import sys
sys.path.insert(0, sys.argv[1])
from src.daily_flow.modules import pc_ui, reward_ui, detective_reader, mail_reader, roam_reader, signin_reader
for name in ('detective', 'mail', 'roam', 'signin', 'pc_cycle', 'reward_cycle'):
    if 'src.daily_flow.modules.' + name in sys.modules:
        raise AssertionError('识别时加载了执行模块 ' + name)
"""
        child = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', '-c', code, str(ROOT)],
                               capture_output=True, encoding='utf8', timeout=30)
        self.assertEqual(child.returncode, 0, child.stderr)

    def test_reader_exports(self):
        from src.daily_flow.modules import detective, mail, pc_ui, roam, signin
        from src.daily_flow.modules import detective_reader, mail_reader, pc_page, roam_reader, signin_reader
        for source, reader, names in (
            (detective, detective_reader, 'NEEDS marker read_pass verified weekly_refused'),
            (mail, mail_reader, 'read_mail_crops parse_mail read_mail_snapshot'),
            (pc_ui, pc_page, 'page _red'),
            (roam, roam_reader, 'page _red TIERS _claims _footprint_total read_roam Arrival ReceiptWatch receipt_evidence '
                                'receipt_same recheck_reason'),
            (signin, signin_reader, 'OPENING_CELLS parse_sign readable recheck template_loaded unread_note'),
        ):
            for name in names.split():
                self.assertIs(getattr(source, name), getattr(reader, name), name)

    def test_shared_definitions_only_need_dataclasses(self):
        self.assertEqual([target for _, target in references('reward_types')], ['dataclasses.dataclass'])

    def test_old_names_are_the_same_objects(self):
        from src.daily_flow.modules import detective, pc_ui, reward_cycle, reward_types, reward_ui, signin
        for source, names in (
            (reward_ui, 'Snapshot Target HOME MENU EVENTS SIGN MAIL OVERLAY UNKNOWN ESC CLOSE '
                        'LOCKED OBSERVE_SIGNIN SINGLE_CLAIM_MANUAL_DISMISS FULL PC ROAM'),
            (reward_cycle, 'FlowError UnstableEvidence PRESEND_REJECTED'),
            (pc_ui, 'ENTRY TODO_TRAINING'),
            (signin, 'READY DONE WAIT'),
            (detective, 'TRACK TASKS'),
        ):
            for name in names.split():
                with self.subTest(source=source.__name__, name=name):
                    self.assertIs(getattr(source, name), getattr(reward_types, name))
