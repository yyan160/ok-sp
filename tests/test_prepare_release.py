"""正式版准备与 Windows 检查。"""
from contextlib import chdir
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
import unittest
from unittest.mock import patch

from tools import prepare_release as release


ROOT = Path(__file__).resolve().parents[1]
OLD = 'v0.0.9'
NEW = 'v0.0.10'
URL = 'https://github.com/Xicheng-Z/ok-sp/releases'
FILES = {
    release.CONFIG: f"import os\nVERSION = '{OLD}'\n",
    release.STABLE_TAGS: f'# 正式版标签\nv0.0.8\n{OLD}\n',
    'README.md': (
        f'  <img alt="{OLD} 正式版" src="https://img.shields.io/badge/stable-{OLD}-238636">\n'
        f'### OK-SP {OLD} 正式版\n'
        f'[下载 Windows x64 便携包]({URL}/download/{OLD}/ok-sp-win32-Windows-full-{OLD}.zip) · '
        f'[安装包与更新说明]({URL}/tag/{OLD})\n'
    ),
    'CHANGELOG.md': f'# 发布记录\n\n## {OLD}\n\n- 旧说明\n',
}


class PrepareTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, text in FILES.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.replace('\n', '\r\n').encode())
        mock = patch.object(release, 'git', side_effect=self.git)
        mock.start()
        self.addCleanup(mock.stop)

    def git(self, *args):
        if args == ('tag', '--list'):
            return ['v0.0.8', OLD, 'v0.0.10-beta.1']
        if args == ('tag', '--merged', 'refs/remotes/origin/main'):
            return [OLD]
        if args == ('log', '--first-parent', '--reverse', '--format=%s', f'refs/tags/{OLD}..refs/remotes/origin/main'):
            return ['fix: 格挡（#99） (#7)', '临时提交', 'fix: 旅馆 (#8)', 'fix: 战斗 (#9)']
        self.fail(f'只能读取主线的合并记录，实际读取了 {args}')

    def snapshot(self):
        return {name: (self.root / name).read_bytes() for name in FILES}

    def test_preview_uses_only_main_and_only_merge_numbers(self):
        before = self.snapshot()
        text = release.prepare(NEW, self.root)
        self.assertEqual(before, self.snapshot())
        self.assertEqual(re.findall(r'#([0-9]+)', text), ['8', '7', '9'])
        self.assertIn('自动战斗：格挡（#7）；战斗（#9）', text)
        self.assertNotIn('临时提交', text)

    def test_existing_lower_and_beta_do_not_write(self):
        before = self.snapshot()
        for target in (OLD, 'v0.0.7', 'v0.0.10-beta.1', 'v0.0.010', 'v0.0.10\n'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                release.prepare(target, self.root, True)
            self.assertEqual(before, self.snapshot())

    def test_write_once_keeps_line_endings_and_previous_versions(self):
        release.prepare(NEW, self.root, True)
        result = self.snapshot()
        for data in result.values():
            self.assertNotIn(b'\n', data.replace(b'\r\n', b''))
        for name in (release.CONFIG, 'README.md'):
            self.assertEqual(result[name].decode().splitlines(), FILES[name].replace(OLD, NEW).splitlines())
        tags = result[release.STABLE_TAGS].decode().splitlines()
        self.assertEqual(tags, FILES[release.STABLE_TAGS].splitlines() + [NEW])
        self.assertIn(f'## {NEW}', result['CHANGELOG.md'].decode())
        self.assertIn(f'## {OLD}', result['CHANGELOG.md'].decode())
        with self.assertRaises(ValueError):
            release.prepare(NEW, self.root, True)
        self.assertEqual(result, self.snapshot())

    def test_any_unexpected_format_leaves_all_files_alone(self):
        for name, text in FILES.items():
            path = self.root / name
            with self.subTest(name=name):
                path.write_text(text.replace(OLD, 'v0.0.8'), encoding='utf-8')
                before = self.snapshot()
                with self.assertRaises(ValueError):
                    release.prepare(NEW, self.root, True)
                self.assertEqual(before, self.snapshot())
                path.write_text(text, encoding='utf-8')

    def test_beta_cannot_be_admitted_to_stable_list(self):
        path = self.root / release.STABLE_TAGS
        path.write_text(FILES[release.STABLE_TAGS].replace('v0.0.8', 'v0.0.8-beta.1'), encoding='utf-8')
        before = self.snapshot()
        with self.assertRaises(ValueError):
            release.prepare(NEW, self.root, True)
        self.assertEqual(before, self.snapshot())


class WorkflowTests(unittest.TestCase):
    def test_current_stable_version_has_its_channel_entry(self):
        config = (ROOT / release.CONFIG).read_text(encoding='utf-8')
        version = re.search(r"^VERSION = '([^']+)'$", config, re.M)[1]
        header, *tags = (ROOT / release.STABLE_TAGS).read_text(encoding='utf-8').splitlines()
        self.assertTrue(header.startswith('#'))
        for tag in tags:
            self.assertIsNotNone(re.fullmatch(release.STABLE, tag), tag)
        if re.fullmatch(release.STABLE, version):
            self.assertEqual(tags[-1], version)

    def run_channel_step(self, tag, root=ROOT):
        workflow = (ROOT / '.github/workflows/release.yml').read_text(encoding='utf-8')
        before, step = workflow.split('        shell: python\n        run: |\n')
        self.assertIn('actions/checkout@', before)
        self.assertNotIn('RELEASE_CHANNEL', before)
        code = dedent(step.split('\n      - name:', 1)[0])
        with TemporaryDirectory() as folder:
            env = Path(folder) / 'env'
            with chdir(root), patch.dict('os.environ', RELEASE_TAG=tag, GITHUB_ENV=str(env)):
                exec(code, {})
            return env.read_text(encoding='utf-8')

    def test_release_step_matches_only_exact_tags(self):
        self.assertEqual(self.run_channel_step('v0.0.36'), 'RELEASE_CHANNEL=stable\n')
        for tag in ('v0.0.36-beta.1', 'V0.0.36', 'v0.0.36extra', 'v0.0.3'):
            with self.subTest(tag=tag):
                self.assertEqual(self.run_channel_step(tag), 'RELEASE_CHANNEL=beta\n')

    def test_release_step_requires_readable_list(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / release.STABLE_TAGS
            path.parent.mkdir()
            with self.assertRaises(FileNotFoundError):
                self.run_channel_step(OLD, folder)
            path.write_bytes(b'\xff')
            with self.assertRaises(UnicodeDecodeError):
                self.run_channel_step(OLD, folder)

    def test_only_create_can_write_and_dispatch(self):
        workflow = (ROOT / '.github/workflows/prepare-release.yml').read_text(encoding='utf-8')
        preview, create = workflow.split('\n  create:\n')
        self.assertIn('contents: read', preview)
        self.assertNotIn(': write', preview)
        self.assertNotIn('--write', preview)
        for job in (preview, create):
            self.assertIn("github.ref == 'refs/heads/main'", job)
            self.assertIn("github.repository == 'Xicheng-Z/ok-sp'", job)
            self.assertIn('ref: refs/heads/main', job)
            self.assertIn('fetch-depth: 0', job)
        for forbidden in ('pull_request_target', 'secrets.', 'git tag', 'gh release', 'release.yml/dispatches'):
            self.assertNotIn(forbidden, workflow)
        self.assertIn('actions/workflows/pr-tests.yml/dispatches', create)
        self.assertIn('if git show-ref --verify --quiet "$remote"', create)
        self.assertIn('if [[ -z $pr ]]', create)
        self.assertIn('/compare/main...$branch', create)
        self.assertIn(f'git add {release.CONFIG} {release.STABLE_TAGS} README.md CHANGELOG.md', create)
        self.assertNotIn('.github/workflows/release.yml', create)
        self.assertNotIn('--force', create)

    def test_dispatch_checks_the_merge_and_reports_each_duration(self):
        text = (ROOT / '.github/workflows/pr-tests.yml').read_text(encoding='utf-8')
        for part in ('workflow_dispatch:', 'github.event.pull_request.number || inputs.pr',
                     'refs/pull/{0}/merge', '$p1 != "$PR_BASE"', '$p2 != "$PR_HEAD"',
                     'HEAD^{tree}', '准备 $PREPARED', 'CHECK_START - QUEUED', '$(date +%s) - CHECK_START'):
            self.assertIn(part, text)
        self.assertNotIn(': write', text)


if __name__ == '__main__':
    unittest.main()
