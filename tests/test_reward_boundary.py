"""领奖结果和行程读数的兼容边界，不执行领奖。"""
import ast
from pathlib import Path
import pickle
import unittest
from unittest.mock import MagicMock, Mock

from src.daily_flow import idle_balance, reward_result
from src.daily_flow.modules import coffee_reward, vine_reward
from tests.test_architecture import imports, under


class RewardBoundaryTests(unittest.TestCase):
    def test_rewards_do_not_import_other_games_for_shared_evidence(self):
        flow = Path(__file__).resolve().parents[1] / 'src' / 'daily_flow'
        games = ('coffee_reward', 'vine_reward')
        for name in ('reward_result', 'idle_balance', *('modules/' + n for n in games)):
            tree = ast.parse((flow / (name + '.py')).read_text(encoding='utf-8-sig'))
            package = 'src.daily_flow'
            forbidden = ('src.daily_flow.modules', 'src.tasks')
            if name.startswith('modules/'):
                package += '.modules'
                forbidden = tuple(package + '.' + n for n in games if name != 'modules/' + n)
            for line, target in imports(tree, package):
                self.assertFalse(under(target, *forbidden), f'{name}:{line} 不应依赖 {target}')

    def test_original_apis_use_the_shared_objects(self):
        for module in (coffee_reward, vine_reward):
            self.assertIs(module.Claim, reward_result.Claim)
            self.assertEqual(module.NOT_SUBMITTED, '未提交')
        self.assertEqual((vine_reward.PENDING, vine_reward.VERIFIED), ('已提交待核验', '已核验'))
        self.assertIs(vine_reward._energy, idle_balance.read_idle_balance)

    def test_old_claim_can_still_be_restored(self):
        # 由旧版 Claim(10, VERIFIED, None, 'ok') 生成的固定测试数据。
        old = (b'csrc.daily_flow.modules.vine_reward\nClaim\np0\n(I10\n'
               b'V\\u5df2\\u6838\\u9a8c\np1\nNVok\np2\ntp3\nRp4\n.')
        value = pickle.loads(old)
        self.assertIs(type(value), reward_result.Claim)
        self.assertEqual((int(value), value.stage, value.reason, value.text), (10, '已核验', None, 'ok'))

    def test_idle_balance_requires_a_single_confident_reading(self):
        for answers, expected in (
            ([(' 0/300 ', .90)], 0), ([('300/300', 1)], 300),
            ([('301/300', 1)], None), ([('50/300', .899)], None),
            ([('050/300', 1)], 50), ([('5/200', 1)], None), ([('５/300', 1)], None),
            ([], None), ([('5/300', 1), ('5/300', 1)], None),
        ):
            with self.subTest(answers=answers):
                frame, task = MagicMock(), Mock()
                library = task.executor.ocr_lib
                library.return_value.ocr.return_value = [answers]
                self.assertEqual(idle_balance.read_idle_balance(frame, task), expected)
                frame.__getitem__.assert_called_once_with((slice(40, 83), slice(1736, 1842), slice(None, 3)))
                library.assert_called_once_with('default')
                library.return_value.ocr.assert_called_once_with(frame.__getitem__.return_value, det=False)
