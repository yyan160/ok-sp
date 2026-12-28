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

    def test_only_complete_balances_and_plausible_caps(self):
        for text in ('0/90', '1/099', '1/000', '1/345', '0/991', '117/1000', '117/35O', '117/35',
                     '/350', '117/', '117', '1/20/350', '17.5/350', '-1/350', '117/3500', '17/350?'):
            self.assertIsNone(idle_balance.parse_balance(text), text)
        self.assertEqual(idle_balance.parse_balance('0/100'), (0, 100))
        self.assertEqual(idle_balance.parse_balance('999/990'), (999, 990))

    def test_synthetic_balance_at_each_resolution(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest('需要 NumPy 和 OpenCV')
        from types import SimpleNamespace as NS
        from src.daily_flow.frame_gate import FrameGate
        from src.daily_flow.modules import hotel_reward, street_ui, training_vision

        def ocr(frame, threshold, **kwargs):
            self.assertTrue(frame.any())
            scores.append(threshold)
            return [NS(name=text, x=5, y=5, width=70, height=20)]

        def line(frame, det):
            self.assertFalse(det)
            self.assertTrue(frame.any())
            return [[(text, .90)]]

        task = NS(ocr=ocr, executor=NS(ocr_lib=lambda _: NS(ocr=line)))
        for size in (1920, 1080), (2560, 1440), (3840, 2160):
            gate = FrameGate()
            for expected in ((117, 350), (97, 350), (315, 300), (401, 350), (297, 240), (0, 240)):
                text = '%d/%d' % expected
                with self.subTest(size=size, text=text):
                    sample = np.zeros((1080, 1920, 3), np.uint8)
                    cv2.putText(sample, text, (1745, 68), cv2.FONT_HERSHEY_SIMPLEX, .56, (255, 255, 255), 1)
                    for _ in range(2):
                        frame = gate.accept(cv2.resize(sample, size), client_size=size)
                        scores = []
                        self.assertEqual(street_ui.balance(frame, task, street_ui.PURSE_AREA), expected)
                        self.assertEqual(coffee_reward.balance(frame, task), expected)
                        self.assertEqual(vine_reward._energy(frame, task), expected)
                        self.assertEqual(hotel_reward.energy(frame, task), expected)
                        self.assertEqual(training_vision._balance(task, frame, 1742), expected)
                        self.assertEqual(scores, [.80, .75, .80])

    def test_idle_balance_requires_a_single_confident_reading(self):
        for answers, expected in (
            ([(' 0/300 ', .90)], (0, 300)), ([('300/300', 1)], (300, 300)),
            ([('301/300', 1)], (301, 300)), ([('50/300', .899)], None),
            ([('050/300', 1)], (50, 300)), ([('5/200', 1)], (5, 200)), ([('５/300', 1)], None),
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
