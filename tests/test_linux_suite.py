"""tools/linux_tests/suite.py 的结果判定：没跑完或没有执行任何用例时不能算通过。不需要 Docker。"""
from unittest import TestCase

from tools.linux_tests.suite import HEAVY, NO_SUMMARY, batches, judge, reason

LINE = '-' * 70


class JudgeTests(TestCase):
    def test_normal_results(self):
        self.assertEqual(judge(0, f'..\n{LINE}\nRan 2 tests in 0.001s\n\nOK\n'), (0, 2, 0))
        self.assertEqual(judge(0, f's\n{LINE}\nRan 1 test in 0.001s\n\nOK (skipped=1)\n'), (0, 1, 1))
        # 整个文件在 setUpModule 跳过：执行 0 项，但有跳过原因，退出码为 0。
        self.assertEqual(judge(0, f'{LINE}\nRan 0 tests in 0.000s\n\nOK (skipped=1)\n'), (0, 0, 1))
        self.assertEqual(judge(1, f'F\n{LINE}\nRan 3 tests in 0.1s\n\nFAILED (failures=1, skipped=1)\n'), (1, 3, 1))

    def test_nothing_ran_is_not_a_pass(self):
        code, ran, _ = judge(5, f'\n{LINE}\nRan 0 tests in 0.000s\n\nNO TESTS RAN\n')
        self.assertEqual((code, ran), (5, 0))
        self.assertIn('没有执行任何用例', reason({'code': code}))

    def test_early_exit_with_code_zero_is_not_a_pass(self):
        for output in ('', '..', 'Ran 3 tests\n'):  # sys.exit(0)、os._exit(0)、用例自己打印的文字
            with self.subTest(output=output):
                code, ran, _ = judge(0, output)
                self.assertEqual((code, ran), (NO_SUMMARY, 0))
                self.assertIn('提前退出', reason({'code': code}))

    def test_counts_use_the_last_summary(self):
        printed = f'Ran 999 tests in 0.0s\n\nOK (skipped=77)\n.\n{LINE}\nRan 1 test in 0.1s\n\nOK\n'
        self.assertEqual(judge(0, printed), (0, 1, 0))

    def test_killed_and_timeout_are_failures(self):
        for code, text in ((-9, '内存超限'), (137, '内存超限'), (124, '超过')):
            self.assertEqual(judge(code, '...')[0], code)
            self.assertIn(text, reason({'code': code}))


class BatchTests(TestCase):
    def test_same_file_never_runs_in_two_environments_at_once(self):
        # 部分用例在 tests/ 下建固定名称的临时目录，两套环境共用同一目录树，不能同时跑同一文件。
        modules = ['tests.test_daily_flow', *sorted(HEAVY), 'tests.test_plan']
        groups = batches(['plain', 'ok'], modules)
        for group in groups:
            self.assertEqual(len({module for _, module in group}), len(group))
            if any(module in HEAVY for _, module in group):
                self.assertEqual(len(group), 1)
        self.assertEqual(sorted(pair for group in groups for pair in group),
                         sorted((env, module) for env in ('plain', 'ok') for module in modules))
