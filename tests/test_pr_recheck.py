"""PR 复测判断（#119）：在临时目录合成提交历史，覆盖卡面列出的各类主线变化。"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest import mock

from tools import pr_recheck

ROOT = Path(__file__).resolve().parents[1]
GIT_ENV = {'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
           'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid',
           'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z'}


def clean_env():
    """去掉会把 git 指向别的仓库的变量，例如在 git 钩子里运行测试时。"""
    env = {k: v for k, v in os.environ.items() if k not in pr_recheck.REDIRECT_ENV}
    env.update(GIT_ENV)
    return env


def merge_tree_supported():
    if not shutil.which('git'):
        return False
    with TemporaryDirectory() as tmp:
        env = clean_env()
        subprocess.run(['git', 'init', '-q', tmp], env=env, check=True)
        result = subprocess.run(['git', '-C', tmp, 'merge-tree', '-h'], env=env, capture_output=True)
        return b'--write-tree' in result.stdout + result.stderr


def template_rows(count, start=0):
    return ''.join(f'{i:064x}  sp_auto_t{i}_1920x1080_0_0.png\n' for i in range(start, start + count))


@unittest.skipUnless(merge_tree_supported(), '需要 git 2.38 以上的 merge-tree --write-tree')
class RecheckTests(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, clean_env(), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q', '-b', 'main')
        self.commit('基线', {
            'README.md': '说明\n',
            'docs/guide.md': '指南\n',
            'src/__init__.py': '',
            'src/core.py': 'def helper():\n    return 1\n',
            'src/other.py': 'VALUE = 1\n',
            'src/shared.py': 'a = 1\nb = 2\nc = 3\nd = 4\ne = 5\nf = 6\n',
            'assets/templates.sha256': template_rows(3),
            'tests/__init__.py': '',
        })
        self.base = self.rev('HEAD')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True).stdout.decode().strip()

    def rev(self, name):
        return self.git('rev-parse', name)

    def commit(self, message, files, delete=()):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding='utf-8', newline='\n')
        for name in delete:
            (self.repo / name).unlink()
        self.git('add', '-A')
        self.git('commit', '-q', '-m', message)
        return self.rev('HEAD')

    def branch(self, name, files, start=None):
        self.git('checkout', '-q', '-b', name, start or self.base)
        head = self.commit(name, files)
        self.git('checkout', '-q', 'main')
        return head

    def on_main(self, files, delete=()):
        self.git('checkout', '-q', 'main')
        return self.commit('主线', files, delete)

    def judge(self, head, main='main', tested_head=None):
        return pr_recheck.classify(self.repo, self.base, main, head, tested_head or head)

    def test_main_unchanged_keeps_old_result(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        result = self.judge(head, tested_head=head)
        self.assertEqual((result['verdict'], result['cases']), ('none', ['unchanged']))

    def test_docs_only_update_needs_no_retest(self):
        head = self.branch('pr', {'src/feature.py': 'from src.core import helper\n'})
        self.on_main({'README.md': '新说明\n', 'docs/guide.md': '新指南\n', 'tasks/1-x/TASK.md': '任务\n'})
        result = self.judge(head)
        self.assertEqual((result['verdict'], result['cases']), ('none', ['docs_only']))

    def test_task_data_read_by_tests_is_not_docs_only(self):
        # tests/test_training_signals.py 读取 tasks/ 下的标注 CSV，只改它也可能让测试失败。
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        for name in ('tasks/25-x/signal_labels.csv', 'tasks/25-x/signal_scores.json'):
            with self.subTest(name=name):
                self.on_main({name: name})
                result = self.judge(head)
                self.assertEqual((result['verdict'], result['cases']), ('retest', ['other_code']))

    def test_same_doc_file_is_not_docs_only(self):
        head = self.branch('pr', {'README.md': '说明\n\n补充\n'})
        self.on_main({'README.md': '标题\n\n说明\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('same_file', result['cases'])

    def test_same_file_without_conflict_needs_retest(self):
        head = self.branch('pr', {'src/shared.py': 'a = 10\nb = 2\nc = 3\nd = 4\ne = 5\nf = 6\n'})
        self.on_main({'src/shared.py': 'a = 1\nb = 2\nc = 3\nd = 4\ne = 5\nf = 60\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('same_file', result['cases'])
        self.assertNotIn('conflict', result['cases'])
        self.assertTrue(result['merged_tree'])

    def test_real_merge_conflict(self):
        head = self.branch('pr', {'src/core.py': 'def helper():\n    return 2\n'})
        self.on_main({'src/core.py': 'def helper():\n    return 3\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'conflict')
        self.assertIn('conflict', result['cases'])
        self.assertIn('src/core.py', result['reasons'][result['cases'].index('conflict')])

    def test_conflict_without_conflicted_file_names(self):
        """目录重命名拆分：merge-tree 退出 1 但不列冲突文件（Codex 审查），仍须判为冲突。"""
        lines = lambda word: ''.join(f'{word} {i}\n' for i in range(20))
        self.commit('旧目录', {'old/a.md': lines('alpha'), 'old/b.md': lines('beta')})
        self.base = self.rev('HEAD')
        self.git('checkout', '-q', '-b', 'pr', self.base)
        (self.repo / 'x').mkdir()
        (self.repo / 'y').mkdir()
        self.git('mv', 'old/a.md', 'x/a.md')
        self.git('mv', 'old/b.md', 'y/b.md')
        self.git('commit', '-q', '-m', '拆分目录')
        head = self.rev('HEAD')
        self.git('checkout', '-q', 'main')
        self.on_main({'old/c.md': '新文档\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'conflict')
        self.assertIn('conflict', result['cases'])
        self.assertIn('old', result['reasons'][result['cases'].index('conflict')])
        with contextlib.redirect_stdout(io.StringIO()):
            code = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base, '--tested-head', head,
                                    '--head', head, '--main', 'main'])
        self.assertEqual(code, 3)

    def test_merge_tree_reports_unnamed_conflict_generically(self):
        with mock.patch.object(pr_recheck, 'git', side_effect=[(1, b''), (1, b'0' * 40 + b'\0')]):
            tree, conflicted, names = pr_recheck.merge_conflicts(self.repo, 'a', 'b')
        self.assertEqual((tree, conflicted, names), ('0' * 40, True, []))
        self.assertIn('未列出', pr_recheck.conflict_reason([]))

    def test_merge_tree_error_is_unconfirmed(self):
        failed = subprocess.CompletedProcess([], 128, b'', b'fatal: bad')
        with mock.patch.object(pr_recheck.subprocess, 'run', return_value=failed):
            with self.assertRaises(pr_recheck.Unconfirmed):
                pr_recheck.merge_conflicts(self.repo, 'a', 'b')

    def test_conflicting_tested_combination_is_unconfirmed(self):
        """检查时的组合本身冲突，说明摘要里的提交与实际检查不符，不能沿用。"""
        old = self.branch('pr', {'src/core.py': 'def helper():\n    return 2\n'})
        tested = self.on_main({'src/core.py': 'def helper():\n    return 3\n'})
        with self.assertRaises(pr_recheck.Unconfirmed):
            pr_recheck.classify(self.repo, tested, 'main', old, old)

    def test_template_count_pattern_from_82_and_94(self):
        """#94 写死模板数量，#82 只加模板和清单：路径不相交、合并无冲突，但合并结果断言失败。"""
        check = ('from pathlib import Path\n'
                 'def test_count():\n'
                 '    rows = Path("assets/templates.sha256").read_text().splitlines()\n'
                 '    assert len(rows) == 3\n')
        head = self.branch('pr-94', {'src/connection_check.py': 'MANIFEST = "assets/templates.sha256"\n',
                                     'tests/test_connection_check.py': check})
        self.on_main({'assets/templates.sha256': template_rows(5),
                      'assets/templates/sp_auto_t3_1920x1080_0_0.png': 'png\n',
                      'src/combat.py': 'DODGE = True\n'})
        result = self.judge(head)
        self.assertFalse(set(result['main_changed']) & set(result['pr_changed']))
        self.assertNotIn('conflict', result['cases'])
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('manifest', result['cases'])
        # 两边各自的清单都是 3 行或与自身测试一致，实际合并结果是 5 行，旧绿灯不能代表它。
        rows = lambda rev: len(self.git('cat-file', 'blob', f'{rev}:assets/templates.sha256').splitlines())
        self.assertEqual(rows(head), 3)
        self.assertEqual(rows(result['merged_tree']), 5)

    def test_manifest_change_in_pr_against_new_main_tests(self):
        head = self.branch('pr-82', {'assets/templates.sha256': template_rows(4)})
        self.on_main({'tests/test_count.py': 'EXPECTED = 3\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('manifest', result['cases'])

    def test_manifest_change_with_docs_only_pr_is_not_coupled(self):
        head = self.branch('pr', {'docs/guide.md': '更新\n'})
        self.on_main({'assets/templates.sha256': template_rows(4)})
        result = self.judge(head)
        self.assertNotIn('manifest', result['cases'])
        self.assertEqual(result['cases'], ['other_code'])

    def test_main_changes_module_imported_by_pr(self):
        head = self.branch('pr', {'src/feature.py': 'from src.core import helper\nVALUE = helper()\n'})
        self.on_main({'src/core.py': 'def helper(x):\n    return x\n'})
        result = self.judge(head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertEqual(result['cases'], ['interface'])
        self.assertIn('src/feature.py', result['reasons'][0])

    def test_relative_and_package_imports(self):
        head = self.branch('pr', {'src/pkg/__init__.py': '', 'src/pkg/feature.py': 'from .. import core\n'})
        self.on_main({'src/core.py': 'def helper(x):\n    return x\n'})
        self.assertIn('interface', self.judge(head)['cases'])

    def test_new_main_test_imports_module_changed_by_pr(self):
        head = self.branch('pr', {'src/other.py': 'VALUE = 2\n'})
        self.on_main({'tests/test_other.py': 'from src import other\nassert other.VALUE == 1\n'})
        result = self.judge(head)
        self.assertIn('interface', result['cases'])
        self.assertIn('tests/test_other.py', result['reasons'][0])

    def test_disjoint_code_paths_still_need_retest(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.on_main({'src/other.py': 'VALUE = 2\n'})
        result = self.judge(head)
        self.assertEqual((result['verdict'], result['cases']), ('retest', ['other_code']))
        self.assertIn('路径不相交不能证明兼容', result['reasons'][0])

    def test_pr_already_in_main(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.git('merge', '-q', '--no-ff', '--no-edit', head)
        self.on_main({'src/other.py': 'VALUE = 2\n'})
        result = self.judge(head)
        self.assertEqual((result['verdict'], result['cases']), ('none', ['in_main']))

    def test_pr_head_moved_since_check(self):
        old = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.git('checkout', '-q', 'pr')
        new = self.commit('PR 新提交', {'src/feature.py': 'X = 2\n'})
        self.git('checkout', '-q', 'main')
        result = self.judge(new, tested_head=old)
        self.assertEqual((result['verdict'], result['cases']), ('retest', ['head_changed']))

    def test_rewritten_main_is_not_unchanged(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.git('checkout', '-q', '--orphan', 'rewritten')
        rewritten = self.commit('重写', {})
        # 无共同祖先时无法判断，应为未确认而非沿用旧结果。
        with self.assertRaises(pr_recheck.Unconfirmed):
            self.judge(head, main=rewritten)
        self.git('checkout', '-q', '-f', 'main')
        tested = self.commit('检查时的主线', {'src/other.py': 'VALUE = 2\n'})
        self.git('reset', '-q', '--hard', self.base)
        rewritten = self.commit('改写后的主线', {'src/other.py': 'VALUE = 3\n'})
        result = pr_recheck.classify(self.repo, tested, rewritten, head, head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('base_rewritten', result['cases'])

    def test_cli_exit_codes_and_unconfirmed(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        run = lambda *args: pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base,
                                             '--head', head, '--tested-head', head, *args])
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run('--main', 'main', '--json'), 0)
        self.assertEqual(json.loads(out.getvalue())['cases'], ['unchanged'])
        self.on_main({'src/other.py': 'VALUE = 2\n'})
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run('--main', 'main'), 1)
        self.assertIn('Re-run jobs', out.getvalue())
        self.assertIn('merge --no-ff --no-edit', out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(run('--main', 'does-not-exist'), 2)
        self.assertIn('未确认', out.getvalue())

    def test_merge_then_revert_on_main_changes_merge_result(self):
        """主线合入 PR 第一个提交后又撤销：主线内容不变，但合并基点前移，实际合并结果丢掉该改动。"""
        self.git('checkout', '-q', '-b', 'pr', self.base)
        first = self.commit('PR 第一步', {'src/feature.py': 'A = 2\n'})
        head = self.commit('PR 第二步', {'src/other.py': 'VALUE = 2\n'})
        self.git('checkout', '-q', 'main')
        self.git('merge', '-q', '--no-ff', '--no-edit', first)
        self.git('revert', '--no-edit', '-m', '1', 'HEAD')
        tested = pr_recheck.merge_conflicts(self.repo, self.base, head)[0]
        for extra in ({}, {'README.md': '新说明\n'}):
            with self.subTest(docs=bool(extra)):
                if extra:
                    self.on_main(extra)
                result = self.judge(head)
                self.assertEqual(result['verdict'], 'retest')
                self.assertIn('merge_changed', result['cases'])
                self.assertIn('src/feature.py', result['reasons'][result['cases'].index('merge_changed')])
                blob = lambda tree: self.git('cat-file', 'blob', f'{tree}:src/feature.py')
                self.assertEqual(blob(tested), 'A = 2')
                self.assertNotIn('src/feature.py', self.git('ls-tree', '-r', '--name-only', result['merged_tree']))

    def test_missing_tested_head_is_unconfirmed(self):
        old = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.git('checkout', '-q', 'pr')
        new = self.commit('PR 新提交', {'src/feature.py': 'X = 2\n'})
        self.git('checkout', '-q', 'main')
        with self.assertRaises(pr_recheck.Unconfirmed):
            pr_recheck.classify(self.repo, self.base, 'main', new, None)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base, '--head', new,
                                    '--main', 'main'])
        self.assertEqual(code, 2)
        self.assertIn('未确认', out.getvalue())
        self.assertNotEqual(old, new)

    def test_pr_editing_workflow_always_needs_retest(self):
        """PR 改了检查工作流时，摘要由 PR 自己的工作流生成，不能据此沿用旧结果。"""
        for name in ('.github/workflows/pr-tests.yml', '.github/workflows/other.yml'):
            with self.subTest(name=name):
                head = self.branch(f'pr-{len(name)}', {name: 'on: pull_request\n'})
                result = self.judge(head)
                self.assertEqual(result['verdict'], 'retest')
                self.assertIn('workflow_changed', result['cases'])
                self.assertNotIn('unchanged', result['cases'])

    def test_redirected_output_is_utf8_whatever_the_locale(self):
        # Windows 管道的标准输出常为 cp1252，-I 下环境变量改不了；崩溃的退出码 1 会被当成「需要复测」。
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        cases = ((('--head', head), 0, '无需复测'), (('--head', 'missing'), 2, '未确认'))
        for args, code, word in cases:
            for extra in ((), ('--json',)):
                with self.subTest(code=code, extra=extra):
                    raw = io.BytesIO()
                    stream = io.TextIOWrapper(raw, encoding='cp1252')
                    with contextlib.redirect_stdout(stream):
                        result = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base,
                                                  '--tested-head', head, '--main', 'main', *args, *extra])
                    text = raw.getvalue().decode('utf-8')
                    self.assertEqual(result, code)
                    if extra:
                        self.assertIn('verdict', json.loads(text))
                    else:
                        self.assertIn(word, text)

        # 参数里的非 UTF-8 字节也按「未确认」退出，不因输出失败变成「需要复测」。
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding='utf-8')  # 保持引用，避免回收时关闭 raw
        with contextlib.redirect_stdout(stream):
            result = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base,
                                      '--tested-head', head, '--main', 'main', '--head', 'missing-\udcff'])
        self.assertEqual(result, 2)
        self.assertIn('未确认', raw.getvalue().decode('utf-8'))

    def test_local_retest_advice_requires_isolation(self):
        # git worktree 不隔离权限：在本机跑 PR 的全量测试等于执行 PR 的代码。
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        self.on_main({'src/other.py': 'Y = 1\n'})
        text = pr_recheck.render(self.judge(head))
        self.assertIn('git worktree add', text)
        self.assertIn('在隔离、无个人凭据的环境中执行；否则使用 GitHub Actions', text)

    def test_relative_diff_setting_does_not_hide_changes(self):
        # diff.relative=true 且 --repo 指向子目录时，git diff 会漏掉目录外的改动，误判为主线未变。
        head = self.branch('pr', {'src/feature.py': 'from src.core import helper\n'})
        self.on_main({'src/core.py': 'def helper(value):\n    return value\n'})
        self.git('config', 'diff.relative', 'true')
        result = pr_recheck.classify(self.repo / 'tests', self.base, 'main', head, head)
        self.assertEqual(result['verdict'], 'retest')
        self.assertIn('interface', result['cases'])

    def test_partial_clone_is_unconfirmed_and_never_fetches(self):
        head = self.branch('pr', {'src/feature.py': 'from src.core import helper\n'})
        self.on_main({'src/core.py': 'def helper(value):\n    return value\n'})
        self.git('config', 'uploadpack.allowFilter', 'true')
        with TemporaryDirectory() as tmp:
            clone = Path(tmp) / 'partial'
            subprocess.run(['git', 'clone', '-q', '--filter=blob:none', '--no-checkout', self.repo.as_uri(),
                            str(clone)], check=True, capture_output=True)

            def missing():
                out = subprocess.run(['git', '-C', str(clone), 'rev-list', '--objects', '--all', '--missing=print'],
                                     check=True, capture_output=True).stdout.decode()
                return sorted(line for line in out.splitlines() if line.startswith('?'))
            before = missing()
            self.assertTrue(before)
            with self.assertRaises(pr_recheck.Unconfirmed):
                pr_recheck.classify(clone, self.base, 'origin/main', head, head)
            self.assertEqual(missing(), before)

    def test_configured_programs_are_never_run(self):
        # PR 可用 .gitattributes 选中本机配置的合并驱动或过滤器，并替换它们运行的脚本。
        for kind, settings in (
                ('merge', {'merge.project.driver': '{} %A'}),
                ('filter', {'filter.project.clean': '{}', 'filter.project.smudge': '{}', 'merge.renormalize': 'true'})):
            with self.subTest(kind=kind):
                marker = self.repo / f'ran-{kind}'
                command = f"touch '{marker.as_posix()}'; cat"
                for key, value in settings.items():
                    self.git('config', key, value.format(command if kind == 'filter' else f"touch '{marker.as_posix()}' #"))
                head = self.branch(f'pr-{kind}', {'.gitattributes': f'*.py {kind}=project\n',
                                                  'src/shared.py': f'a = 1\nb = 2\nc = 3\nd = 4\ne = 5\nf = "{kind}"\n'})
                self.on_main({'src/shared.py': f'a = "{kind}"\nb = 2\nc = 3\nd = 4\ne = 5\nf = 6\n'})
                self.git('checkout', '-q', f'pr-{kind}')
                marker.unlink(missing_ok=True)
                if kind == 'merge':
                    with self.assertRaisesRegex(pr_recheck.Unconfirmed, 'merge.project.driver'):
                        self.judge(head)
                else:
                    self.assertEqual(self.judge(head)['verdict'], 'retest')
                self.assertFalse(marker.exists())
                for key in settings:
                    self.git('config', '--unset', key)
                self.git('checkout', '-q', '-f', 'main')
                self.git('reset', '-q', '--hard', self.base)

    def test_git_is_taken_only_from_absolute_path_entries_outside_the_checkout(self):
        # Windows 启动裸名 git 时先找当前目录：站在 PR 检出目录里会运行 PR 自带的 git.exe。
        name = 'git.exe' if os.name == 'nt' else 'git'
        real = os.path.dirname(shutil.which('git'))
        planted = self.repo / name
        planted.write_bytes(b'not git')
        planted.chmod(0o755)
        before = os.getcwd()
        self.addCleanup(os.chdir, before)
        os.chdir(self.repo)
        inside = self.repo / 'tests' / 'bin'
        inside.mkdir()
        shutil.copy(planted, inside / name)
        for bad in ('', '.', str(self.repo), str(inside)):
            with self.subTest(bad=bad), mock.patch.dict(os.environ, {'PATH': os.pathsep.join([bad, real])}):
                found = pr_recheck.trusted_git(self.repo / 'tests')
                self.assertTrue(os.path.isabs(found))
                self.assertTrue(os.path.samefile(os.path.dirname(found), real))
        with mock.patch.dict(os.environ, {'PATH': str(self.repo)}):
            with self.assertRaises(pr_recheck.Unconfirmed):
                pr_recheck.classify(self.repo, self.base, 'main', self.base, self.base)
        os.chdir(os.path.abspath(os.sep))  # 从根目录运行时，PATH 中的目录都在当前目录之下，仍应可用
        self.assertTrue(os.path.isabs(pr_recheck.trusted_git(self.repo)))
        calls = []
        run = subprocess.run
        with mock.patch.object(pr_recheck.subprocess, 'run', side_effect=lambda a, **k: calls.append(a[0]) or run(a, **k)):
            pr_recheck.commit(self.repo, 'main')
        self.assertTrue(all(os.path.isabs(name) for name in calls) and calls)
        os.chdir(before)

    @unittest.skipIf(os.name == 'nt' or sys.platform == 'darwin', '文件系统不接受非 UTF-8 文件名')
    def test_non_utf8_names_do_not_crash(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        for folder, code in ((b'docs', 0), (b'src', 1)):
            with self.subTest(folder=folder):
                self.git('checkout', '-q', 'main')
                with open(os.path.join(os.fsencode(self.repo), folder, b'bad-\xff.txt'), 'wb') as file:
                    file.write(b'1')
                self.git('add', '-A')
                self.git('commit', '-q', '-m', 'x')
                for extra in ((), ('--json',)):
                    raw = io.BytesIO()
                    stream = io.TextIOWrapper(raw, encoding='utf-8')
                    with contextlib.redirect_stdout(stream):
                        result = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base, '--main', 'main',
                                                  '--tested-head', head, '--head', head, *extra])
                    self.assertEqual(result, code)
                    self.assertTrue(raw.getvalue().decode('utf-8'))

    def test_default_main_is_the_tracking_ref_not_a_local_branch(self):
        # PR 分支名可以就叫 origin/main；简写会先选中本地分支，把 PR 当成主线。
        head = self.branch('pr', {'src/feature.py': 'from src.core import helper\n'})
        upstream = self.on_main({'src/core.py': 'def helper(value):\n    return value\n'})
        self.git('update-ref', 'refs/remotes/origin/main', upstream)
        self.git('branch', 'origin/main', self.base)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = pr_recheck.main(['--repo', str(self.repo), '--tested-base', self.base, '--tested-head', head,
                                    '--head', head, '--json'])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['main'], upstream)

    def test_git_redirect_variables_are_ignored(self):
        head = self.branch('pr', {'src/feature.py': 'X = 1\n'})
        bogus = str(self.repo / 'not-a-repo')
        with mock.patch.dict(os.environ, {'GIT_DIR': bogus, 'GIT_WORK_TREE': bogus,
                                          'GIT_INDEX_FILE': bogus + '/index'}):
            self.assertEqual(self.judge(head)['cases'], ['unchanged'])

    def test_judgement_is_read_only(self):
        head = self.branch('pr', {'src/core.py': 'def helper():\n    return 2\n'})
        self.on_main({'src/core.py': 'def helper():\n    return 3\n'})
        refs = self.git('show-ref')
        status = self.git('status', '--porcelain')
        self.judge(head)
        self.assertEqual((self.git('show-ref'), self.git('status', '--porcelain')), (refs, status))


class WorkflowTests(unittest.TestCase):
    def test_pr_check_records_versions_with_read_only_permissions(self):
        text = (ROOT / '.github/workflows/pr-tests.yml').read_text(encoding='utf-8')
        self.assertIn('permissions:\n  contents: read\n', text)
        self.assertNotIn('pull_request_target', text)
        self.assertNotIn('secrets.', text)
        self.assertNotIn('write', text.split('permissions:')[1].split('\n\n')[0])
        for needle in ('github.event.pull_request.head.sha', 'github.event.pull_request.base.sha',
                       'git cat-file -p', 'GITHUB_STEP_SUMMARY', '未确认', 'tools/pr_recheck.py'):
            self.assertIn(needle, text)
        # 强制推送后普通 fetch 会被拒绝并留下旧的 PR 引用，必须用 + 覆盖。
        self.assertIn('+main:refs/remotes/${remote}/main', text)
        self.assertIn('+pull/${PR_NUMBER:-<PR 号>}/head:refs/remotes/${remote}/pr-', text)
        self.assertIn('--remote ${remote}', text)
        self.assertIn('--tested-head', text)
        self.assertIn('--head refs/remotes/${remote}/pr-', text)
        # 复测工具只从可信主线检出运行，用 --repo 指向待检查仓库；不给出会运行 PR 副本的相对路径命令。
        self.assertIn('python -I <可信主线检出>/tools/pr_recheck.py --repo <待检查仓库>', text)
        self.assertIn('git -C <待检查仓库> fetch', text)
        # fetch 失败时不能接着用旧引用判断。文档不在这里检查：测试读取的文件不能算「只改文档」。
        fetch = next(line for line in text.splitlines() if 'git -C <待检查仓库> fetch' in line)
        self.assertIn('&& python -I <可信主线检出>/tools/pr_recheck.py', fetch)
        usage = (ROOT / 'tools/pr_recheck.py').read_text(encoding='utf-8')
        for source in (text, usage):
            self.assertNotIn('python -I tools/pr_recheck.py', source)
        self.assertLess(text.index('Record tested versions'), text.index('Run offline tests'))


if __name__ == '__main__':
    unittest.main()
