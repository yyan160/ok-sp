"""#253 PR 文件重叠提示：用替身服务器驱动真实的 tools/pr_overlap.py，不联网。"""
import contextlib
import email.message
import http.client
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f'{name}_under_test', ROOT / 'tools' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


overlap = load('pr_overlap')
REPO, TOKEN = 'Owner/ok-sp', 'secret-token'
NOW = datetime(2026, 12, 25, 4, 0, tzinfo=timezone.utc)


def sha(number, version=1):
    return f'{number:08x}{version:08x}'.ljust(40, 'a')


def renamed(old, new):
    return {'filename': new, 'previous_filename': old, 'status': 'renamed'}


class Reply(io.BytesIO):
    def __init__(self, body, headers):
        super().__init__(body)
        self.headers = headers


class Server:
    """GitHub 的替身。PR 用 add 登记；hook(第几次请求, 路径) 可改状态、返回响应或抛出错误。"""

    def __init__(self):
        self.pulls, self.files, self.requests, self.hook = {}, {}, [], None
        self.remaining = 990

    def add(self, number, files=(), **fields):
        base = fields.pop('base', 'main')
        self.files[number] = [f if isinstance(f, dict) else {'filename': f, 'status': 'modified'} for f in files]
        self.pulls[number] = {
            'number': number, 'state': 'open', 'draft': False, 'title': f'PR {number}', 'body': '',
            'user': {'login': f'user{number}'}, 'head': {'sha': sha(number)}, 'base': {'ref': base, 'sha': 'b' * 40},
            'updated_at': f'2026-12-{number % 28 + 1:02d}T00:00:00Z', 'changed_files': len(self.files[number]), **fields}
        return self.pulls[number]

    def headers(self, link=''):
        headers = email.message.Message()
        headers['X-RateLimit-Remaining'] = str(self.remaining)
        if link:
            headers['Link'] = link
        return headers

    def error(self, code, **headers):
        message = self.headers()
        for name, value in headers.items():
            del message[name.replace('_', '-')]
            message[name.replace('_', '-')] = value
        return urllib.error.HTTPError('https://x', code, '::error::boom', message, io.BytesIO(b'evil'))

    def __call__(self, request, timeout=None):
        assert request.get_method() == 'GET' and timeout
        url = urlsplit(request.full_url)
        path = url.path.removeprefix(f'/repos/{REPO}')
        self.requests.append((request.full_url, dict(request.header_items())))
        self.remaining -= 1
        if self.hook:
            reply = self.hook(len(self.requests), path)
            if isinstance(reply, Exception):
                raise reply
            if reply is not None:
                return reply
        query = {key: int(value[0]) for key, value in parse_qs(url.query).items() if value[0].isdigit()}
        if path == '/pulls':
            data = [pr for pr in self.pulls.values() if pr['state'] == 'open']
        elif match := re.fullmatch(r'/pulls/(\d+)', path):
            return Reply(json.dumps(self.pulls[int(match[1])]).encode(), self.headers())
        else:
            data = self.files[int(re.fullmatch(r'/pulls/(\d+)/files', path)[1])][:3000]
        size, page = query['per_page'], query['page']
        more = len(data) > size * page
        return Reply(json.dumps(data[size * (page - 1):size * page]).encode(),
                     self.headers('<https://evil.example/next>; rel="next"' if more else ''))


class OverlapCase(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.server.add(1, ['src/a.py', 'src/b.py', 'tests/test_a.py', 'docs/a.md', 'assets/templates.sha256'])

    def run_check(self, number=1, limit=300, **options):
        self.api = overlap.GitHub(REPO, TOKEN, limit=limit, open_url=self.server, sleep=lambda seconds: None, **options)
        self.result = overlap.inspect(self.api, REPO, number)
        self.text = overlap.render(self.result, self.api, NOW)
        # 任何输出除引用外都不能说谁先合入
        self.assertNotRegex(re.sub('「[^」]*」', '', self.text), '可先|先处理|先合|先于')
        return self.text

    def row(self, number):
        return next(row for row in self.result['others'] if row['number'] == number)

    def assert_incomplete(self, pattern='未完整检查'):
        self.assertIn('**未完整检查。**', self.text)
        self.assertNotIn('没有共同文件。仅代表', self.text)
        self.assertRegex(self.text, pattern)

    def section(self, title):
        return self.text.split(f'### {title}', 1)[1].split('\n### ')[0]


class CompareTest(OverlapCase):
    def test_no_overlap_is_only_a_file_level_statement(self):
        self.server.add(2, ['src/c.py'])
        self.run_check()
        self.assertIn('没有共同文件。仅代表文件层面，不同文件也可能依赖同一接口', self.text)
        self.assertNotIn('未完整检查', self.text)
        self.assertIn('[#2](https://github.com/Owner/ok-sp/pull/2)', self.text)

    def test_shared_files_are_grouped_and_never_called_a_conflict(self):
        self.server.add(2, ['src/a.py', 'tests/test_a.py', 'docs/a.md', 'assets/templates.sha256', 'src/z.py'], draft=True)
        self.run_check()
        self.assertIn('可能需要协调。共同文件不等于实际冲突', self.text)
        self.assertIn('有 4 个共同文件', self.text)
        self.assertEqual(re.findall(r'^- (\S+) (\d+) 个$', self.text, re.M),
                         [('业务代码', '1'), ('测试', '1'), ('模板或清单', '1'), ('文档', '1')])
        self.assertIn('[#2](https://github.com/Owner/ok-sp/pull/2)（草稿）', self.text)
        self.assertIn(f'`{sha(2)[:10]}`', self.text)
        self.assertIn(f'本 PR 提交 `{sha(1)[:10]}`', self.text)
        self.assertIn('2026-12-25 12:00:00（北京时间）', self.text)
        self.assertIn('协调顺序待确认', self.text)
        self.assertIn('PR 有合并冲突时 GitHub 不会运行本检查，没有看到它不代表没有重叠', self.text)

    def test_only_open_pulls_to_the_same_base_and_not_itself(self):
        self.server.add(2, ['src/a.py'], base='release/1')
        self.server.add(3, ['src/a.py'], state='closed')
        self.run_check()
        self.assertEqual(self.result['others'], [])
        self.assertIn('同一目标分支没有其他开放 PR', self.text)
        self.server.pulls[2]['base']['ref'] = self.server.pulls[1]['base']['ref'] = 'release/1'
        self.server.add(4, ['src/a.py'])
        self.run_check()
        self.assertEqual([row['number'] for row in self.result['others']], [2])

    def test_rename_counts_both_paths(self):
        self.server.add(2, [renamed('src/a.py', 'src/moved.py')])
        self.server.add(3, [renamed('src/old.py', 'src/b.py')])
        self.run_check()
        self.assertEqual(self.row(2)['common'], {'src/a.py': True})
        self.assertEqual(self.row(3)['common'], {'src/b.py': True})
        self.assertIn('（重命名）', self.text)
        self.server.files[1] = [renamed('src/x.py', 'src/y.py')]
        self.server.pulls[1]['changed_files'] = 1
        self.server.add(4, ['src/x.py'])
        self.run_check()
        self.assertEqual(self.row(4)['common'], {'src/x.py': True})

    def test_copied_source_is_not_a_change(self):
        self.server.add(2, [{'filename': 'src/new.py', 'previous_filename': 'src/a.py', 'status': 'copied'}])
        self.run_check()
        self.assertEqual(self.row(2)['common'], {})

    def test_all_pages_are_read(self):
        self.server.add(1, [f'src/{i}.py' for i in range(250)])
        self.server.add(2, [f'other/{i}.py' for i in range(200)] + ['src/249.py'])
        for number in range(100, 230):
            self.server.add(number, ['x.py'])
        self.server.add(999, ['src/0.py'])
        self.run_check(limit=1000)
        self.assertEqual((len(self.row(2)['common']), len(self.row(999)['common'])), (1, 1))
        self.assertEqual(len(self.result['others']), 132)
        self.assertNotIn('未完整检查', self.text)

    def test_next_page_by_link_or_by_length(self):
        names = [f'x/{i}.py' for i in range(130)] + ['src/a.py']
        for link, first in (('', 100), ('<x>; rel="next"', 40)):
            with self.subTest(link=link):
                self.server.add(2, names)

                def hook(_count, path, pages=[names[:first], names[first:first + 90], names[first + 90:]]):
                    if path == '/pulls/2/files':
                        part = pages.pop(0)
                        body = json.dumps([{'filename': f, 'status': 'added'} for f in part]).encode()
                        return Reply(body, self.server.headers(link if pages and pages[0] else ''))
                self.server.hook = hook
                self.run_check()
                self.assertEqual((self.row(2)['why'], list(self.row(2)['common'])), ('', ['src/a.py']))

    def test_patches_are_not_kept(self):
        kept = []
        paths_of = overlap.paths_of
        self.server.add(2, [{'filename': 'src/a.py', 'status': 'modified', 'patch': 'x' * 1000}])
        with patch.object(overlap, 'paths_of', lambda items: kept.extend(items) or paths_of(items)):
            self.run_check()
        self.assertEqual({key for item in kept for key in item}, {'filename', 'previous_filename', 'status'})

    def test_closed_pull_is_not_compared(self):
        self.server.pulls[1]['state'] = 'closed'
        self.run_check()
        self.assertIn('本 PR 已关闭，没有比较', self.text)
        self.assertEqual(len(self.server.requests), 1)

    def test_each_file_list_is_read_once_and_counted(self):
        self.server.add(2, ['src/a.py'])
        self.server.add(3, ['src/c.py'])
        self.run_check()
        lists = [url for url, _ in self.server.requests if '/files' in url]
        self.assertEqual(len(lists), len(set(lists)))
        self.assertEqual(len(self.server.requests), 9)       # 自身、列表、清单，各 PR 两次，复核两次
        self.assertIn('API 请求 9 次，上限 300 次，本小时剩余 981 次', self.text)

    def test_groups(self):
        for path, group in {
            'src/a.py': '业务代码', 'main.py': '业务代码', 'tools/x.py': '业务代码', 'tests/test_a.py': '测试',
            'tests/data/a.json': '测试', 'docs/a.png': '文档', 'README.md': '文档', 'tasks/1/TASK.md': '文档',
            'assets/templates/a.png': '模板或清单', 'assets/templates.sha256': '模板或清单',
            '.github/workflows/a.yml': '模板或清单', 'requirements.txt': '模板或清单', 'tests/__init__.py': '模板或清单',
        }.items():
            self.assertEqual(overlap.group_of(path), group, path)
        self.assertEqual(overlap.MANIFEST_PATTERNS, load('pr_recheck').MANIFEST_PATTERNS)


class OrderTest(OverlapCase):
    def advice(self, mine='', theirs=''):
        self.server.add(2, ['src/a.py'], body=theirs)
        self.server.pulls[1]['body'] = mine
        self.run_check()
        return self.section('与 [#2]')

    def test_explicit_references_are_quoted_without_an_order(self):
        check = '，合并顺序请打开正文核对'
        self.assertIn(f'- #1 的正文写有「依赖 #2」{check}\n- 顺序待确认\n', self.advice('本 PR 依赖 #2'))
        self.assertIn(f'#1 的正文写有「先合入 #2」{check}', self.advice('请先合入 #2。'))
        self.assertIn(f'- #2 的正文写有「叠在 #1」{check}\n- 顺序待确认\n', self.advice('', '叠在 PR #1 上'))
        self.assertIn(f'#2 的正文写有「依赖 #1」{check}', self.advice('', '依赖：#7、#1'))
        self.assertIn(f'#1 的正文写有「依赖 #2」{check}', self.advice('依赖 https://github.com/Owner/ok-sp/pull/2'))
        split = self.advice('拆分自 #2 切片 F')
        self.assertIn(f'#1 的正文写有「拆分自 #2」{check}\n- 可能有拆分关系，顺序待确认', split)
        self.assertIn('避免把已拆出的改动再次带入', split)
        self.assertIn(f'#2 的正文写有「#1（拆分…」{check}\n- 可能有拆分关系，顺序待确认', self.advice('', '关联 #1（拆分项，不关闭 #1）。'))
        self.assertIn(f'#1 的正文写有「依赖 #2」；#2 的正文写有「依赖 #1」{check}\n- 双方都写了依赖，顺序待确认', self.advice('依赖 #2', '依赖 #1'))

    def test_no_output_claims_an_order(self):
        """后文没写编号的改口看不出来，仍会引用，但只请人核对。run_check 对每份摘要都查有没有说谁先合入。"""
        for later in ('', '\n\n以上关系已取消。', '\n## 已取消', '\n\n更正：请先合入本 PR'):
            for words in self.WORDS:
                for mine, theirs in ((words + later, ''), ('', words.replace('#2', '#1') + later), (words + later, words.replace('#2', '#1'))):
                    self.assertRegex(self.advice(mine, theirs), '」，合并顺序请打开正文核对\n- .*顺序待确认')

    def test_naming_the_number_again_or_linking_elsewhere_is_not_quoted(self):
        repo = f'https://github.com/{REPO}'
        for body in ([f'{words}{gap}{later}' for words in self.WORDS for gap in ('\n', '\n\n') for later in (
                '## 更正：不再依赖 #2', '### #2', '更正：请在 #2 之前合入本 PR', '本 PR 应先于 #2 合入', '#2 要等本 PR 合入后再处理',
                '#2 已关闭，关系作废', '现在是 #2 基于本 PR', f'见 {repo}/pull/2')]
                + [f'{words}\n{blank}\n已取消' for words in self.WORDS for blank in '\u3000\xa0\u2028\x0b\x0c\x85']
                + ['## 先合本 PR，再合 #2\n## 依赖\n依赖 #2', '依赖 [#2](https://github.com/other/repo/pull/2)', f'依赖 [#2]({repo}/pull/9)',
                   f'依赖 [#2]({repo}/pull/20)', f'依赖 [#2]({repo}/issues/2)', '依赖 [#2](x)', '依赖 #2\n\n依赖 [#2](x)']):
            self.assertNotIn(2, overlap.mentions(body, REPO), repr(body))

    def test_anything_else_is_to_be_confirmed(self):
        for body in ('Closes #2', '见 #2', '不依赖 #2', '无需先合入 #2', '不再依赖 #2', '依赖 #20', '依赖 #2a',
                     '依赖 other/repo#2', '依赖 https://github.com/evil/ok-sp/pull/2', '<!-- 依赖 #2 -->', '`依赖 #2`',
                     '```\n依赖 #2\n```', '<!-- 依赖 #2', '依赖\n\n#2', '依赖的接口变了 #2',
                     '关联 #2（见下）', 'other/repo#2（拆分项）', '不要先合入 #2', '请勿先合入 #2', '不需要先合入 #2',
                     '无须依赖 #2', '没有先后依赖 #2', '是否依赖 #2？', '依赖 #2 吗', '依赖 #2?', '原来依赖 #2，现已解除',
                     '依赖 #2（已取消）', '#9 依赖 #2', '#9 和本 PR 都依赖 #2', '如果依赖 #2，请说明', '曾依赖 #2',
                     '依赖 #2。\n\n后来改了，不再依赖 #2。', '这项改动并不\n依赖 #2', '不是 #2（拆分项）', '#2（拆分项，已取消）',
                     '依赖 #2' + '很长' * 600, '已解除依赖 #2', '禁止先合入 #2', '## 没有依赖\n依赖 #2'):
            with self.subTest(body):
                section = self.advice(body)
                self.assertIn('协调顺序待确认', section)
                self.assertNotIn('正文写有', section)

    def test_recognised_wording(self):
        """认得的写法只有这些，见 WORDING。"""
        for body in ('依赖 **#2**', '依赖 [#2](https://github.com/Owner/ok-sp/pull/2)', '依赖 **[#2](https://github.com/Owner/ok-sp/pull/2)**', '**依赖**：#2',
                     '- 依赖 #2', '1. 依赖 PR #2', '依赖 #7、#2', '依赖 #2\r\n', '## 关联 PR\n\n依赖 #2', '## 依赖：\n- 依赖 #2',
                     'Part of #253\n依赖 #2', '依赖 #2\nCloses #5', '- 依赖 #7\n- 依赖 #2', '叠在 #2 上，请先合入 #2', '叠在 #2 之上。',
                     '需要先合入 #2 和 #3', '本卡依赖于 #2（原 #7）', '## 别的\n说明\n## 依赖\n依赖 #2', '<!-- 说明 -->\n依赖 #2',
                     '依赖 #2\n\n别的说明。', '依赖 #2\n\n<!-- 说明 -->', '依赖 #2\n\n```\nx\n```'):
            with self.subTest(body):
                self.assertRegex(self.advice(body), '#1 的正文写有「.*#2」，合并顺序请打开正文核对\n- 顺序待确认\n')
        for body in ('Part of #97。拆分自 #2（原 #7），切片 B：子会话输入稳定性，不改别的。', '拆分自 #2，切片 F：说明。',
                     '拆分自 #2（原 #7）', '拆自 #2。', '#2（拆分项）', '关联 PR：#2（拆分项）', '- #2(拆分)', '#2（拆分项，不会关闭 #2）'):
            with self.subTest(body):
                self.assertIn('可能有拆分关系，顺序待确认', self.advice(body))

    WORDS = ('依赖 #2', '依赖：#2', '拆分自 #2', '拆自 #2', '叠在 #2 上', '先合入 #2', '先合并 #2', '#2（拆分项）', '关联 #2（拆分项，不关闭 #2）')

    def test_any_other_text_around_gives_no_order(self):
        """认得的写法前后加上任何别的字，都不能给出顺序。"""
        before = ('已解除 已经解除 禁止 撤销 取消 已取消 避免 曾 曾经 假如 假设 如果 倘若 除非 不再 并非 并不 未 尚未 无 毋 别 勿 请勿 '
                  '不要 不必 不用 不需要 不应 不会 无需 无须 没有 没有先后 谁说 何必 是否 难道 能否 要不要 原来 原先 本来 之前 以前 过去 '
                  '可能 也许 据说 误以为 停止 终止 拒绝 反对 移除 删除 废弃 忽略 跳过 改为不 早已不 与其 只有不 仅当 直到 暂不 暂缓 免于 '
                  '脱离 摆脱 打消 讨论过 他们 上游 别的分支 ~~ > | > ` ( （ “ 「 dont not no 以下已取消 **已取消** <del> <details>').split()
        after = ('已解除 已取消 已撤销 已作废 的关系已解除 不成立 是错的 有误 吗 ？ ? 么 前请勿合入 之前不要合 的说法不对 已不需要 除外 '
                 '仅供参考 （已取消） （已解除） （不再需要） （误写） ，现已解除 ，但已取消 。已取消。 ；后来撤销 、已取消 …… ~~ ` x </del>').split()
        self.assertGreater(len(before), 60)
        for words in self.WORDS:
            self.assertIn(2, overlap.mentions(words, REPO), words)
            for text in ([f'{x}{gap}{words}' for x in before for gap in
                          ('', ' ', '：', '，', '。', '\n', '：\n- ', '：\n\n', '\n\n', '\n\n- ', '。\n\n')]
                         + [f'{words}{gap}{x}' for x in after for gap in ('', ' ', '\n', '\n- ', '\n  - ', '\n\n  ')]
                         + [f'{mark} {x}\n{words}' for x in before for mark in ('##', '-', '- [x]')]
                         + [f'{words}。\n\n{x}{words}' for x in before]):
                self.assertEqual(overlap.mentions(text, REPO), {}, repr(text))

    def test_cancelled_or_hidden_context_gives_no_order(self):
        for words in self.WORDS:
            for text in (f'- 已取消\n  - {words}', f'- 已取消\n\n  {words}', f'以下已取消\n\n- {words}', f'已取消。{words}',
                         f'以下关系已作废。{words}。', f'**已取消**\n\n{words}', f'<del>\n\n{words}\n\n</del>',
                         f'<details><summary>x</summary>\n\n## 关联\n\n{words}', f'## 已取消\n### 关联\n{words}', f'    {words}', f'\t{words}',
                         f'## 已取消\n\n### 依赖\n\n- {words}', f'````\n```\n{words}\n```\n{words}\n````', f'~~~\n```\n{words}\n~~~',
                         f'```\n\n{words}\n\n```', f'<!--\n\n{words}\n\n-->', f'<!--\n\n{words}', f'已取消\n---\n{words}',
                         f'```\n## 依赖\n{words}\n\n```', f'~~~\n## 依赖\n{words}\n\n~~~', f'    ```\n```\n## 依赖\n{words}\n\n```',
                         f'````\n```\n```\n## 依赖\n{words}\n\n````', f'已取消\n<!-- 说明 -->\n{words}',
                         f'> {words}', f'| {words} |', f'- [ ] {words}', f'{words}\n\n以上不再依赖 #2', f'{words}\n\n#2 的依赖已经去掉',
                         f'{words}\n\n' + '很长' * 600 + '不再依赖 #2', f'{words}\n\n```\n```\n没有先后依赖 #2'):
                self.assertEqual(overlap.mentions(text, REPO), {}, repr(text))

    def test_english_and_other_subjects_give_no_order(self):
        for body in ("don't merge #2 first", 'depends on #2', 'merge #2 first', 'Blocked by #2', '#9 依赖 #2', '#9 与 #2 有依赖',
                     '依赖 #2 的接口', '依赖 https://github.com/Owner/ok-sp/pull/2/files', '依赖 [这里](#2)', '依赖 #2依赖 #7',
                     '依赖 #2a', '依赖 #1234567890', '依赖 https://github.com/Owner/ok-sp/pull/20', '拆分自 #2，切片 B：与 #9 无关',
                     '依赖 #2，切片 B：说明', '依赖 #', '依赖 ##2', '依赖 #２', '依赖 #\nCloses #2', '依赖 #、#2',
                     '拆分自 #2，切片 B：' + '长' * 300):
            with self.subTest(body):
                self.advice(body)
                self.assertNotIn('正文写有', self.text)

    def test_wording_of_real_pull_requests(self):
        split = '## 关联\n\n关联 #1（拆分项，不关闭 #1）。\n\n## 问题与改动\n\n不会把测试通过当成到账证据。'
        self.assertIn('可能有拆分关系，顺序待确认', self.advice('- 部分上游测试依赖 PySide6；无该依赖的系统请用项目 runtime。', split))
        for theirs in ('## 关联 PR\n\n- #1：同样修改 `vine.py`，但不是同一段逻辑，没有先后依赖。一方合入后，另一方由我同步主线。',
                       '## 关联 PR\n#1 同样修改 `vine.py`，但不是同一段逻辑，没有先后依赖。一方合入后，另一方由我同步主线。'):
            self.assertIn('协调顺序待确认', self.advice('', theirs))
            self.assertNotIn('正文写有', self.text)

    def test_relation_without_shared_files_is_still_shown(self):
        self.server.add(2, ['src/z.py'])
        self.server.pulls[1]['body'] = '依赖 #2'
        self.assertIn('#1 的正文写有「依赖 #2」，合并顺序请打开正文核对', self.run_check())

    def test_hostile_body_is_parsed_quickly(self):
        """GitHub 的正文最长 65536 字。实测都在 50 毫秒内，这里放宽到 1 秒，避免 CI 机器慢时误报。"""
        link = f'https://github.com/{REPO}/pull/1 '
        for lead, part in (('依赖 ', '#1、'), ('', '依赖 ' + '#1、' * 240 + '\n'), ('', '依赖 ' + '#1、' * 98 + '\n'),
                           ('', '依赖 #1。' * 140 + 'x\n\n'), ('依赖', ' '), ('依赖 #7\n', '# '), ('依赖 #7\n', '#\n'), ('', '依赖 #1\n'),
                           ('依赖 #7\n', '# a\n## b\n'), ('依赖 #7\n', '\n'), ('依赖 #7\n', 'a\n'), ('依赖 #7\n', '<!--'),
                           ('依赖 #7\n', '<!---->'), ('依赖 #7\n', '```\n'), ('依赖 #7\n', '`'), ('依赖 ', '[#1]('), ('依赖 #', '1'),
                           ('依赖 ', '#1'), ('依赖 ', link), ('', '拆分自 #1，切片 B：' + 'x' * 280 + '\n'), ('', '依赖')):
            body = (lead + part * 65536)[:65536]
            start = time.perf_counter()
            overlap.mentions(body, REPO)
            self.assertLess(time.perf_counter() - start, 1, repr(body[:20]))

    def test_each_body_is_parsed_once(self):
        for number in range(2, 9):
            self.server.add(number, ['src/a.py'] if number % 2 else ['z'], body=f'{number}')
        self.server.pulls[1]['body'] = 'own'
        parsed = []
        with patch.object(overlap, 'mentions', lambda body, repo: parsed.append(body) or {}):
            self.run_check()
        self.assertEqual(sorted(parsed), ['2', '3', '4', '5', '6', '7', '8', 'own'])


class IncompleteTest(OverlapCase):
    """取不全时一律写明，不能显示成没有重叠。"""

    def fail(self, when, reply, times=99):
        """when 为路径结尾；reply 每次调用生成一个响应。"""
        left = [times]

        def hook(_count, path):
            if path.endswith(when) and left[0]:
                left[0] -= 1
                return reply()
        self.server.hook = hook

    def test_every_error_on_every_kind_of_request(self):
        def broken():
            reply = Reply(b'', self.server.headers())
            reply.read = lambda *_: (_ for _ in ()).throw(http.client.IncompleteRead(b'['))
            return reply
        body = lambda data: lambda: Reply(data, self.server.headers())
        errors = {
            '403': lambda: self.server.error(403), '401': lambda: self.server.error(401),
            '404': lambda: self.server.error(404), '429': lambda: self.server.error(429),
            '限流': lambda: self.server.error(403, X_RateLimit_Remaining='0'), '500': lambda: self.server.error(502),
            '跳转': lambda: self.server.error(301, Location='https://evil.example'),
            '超时': lambda: TimeoutError('::error::x'), '断开': lambda: urllib.error.URLError('x'), '读到一半': broken,
            '截断': body(b'[{"filename": "src/'), '非 UTF-8': body(b'\xff\xfe'), '类型不符': body(b'"x"'),
            '空对象': body(b'{}'), '元素不符': body(b'[1]'), 'null': body(b'null'),
            '嵌套过深': body(b'[' * 200_000), '缺文件名': body(b'[{"status": "modified"}]'),
        }
        places = ('/pulls/1', '/pulls', '/pulls/1/files', '/pulls/2', '/pulls/2/files')
        self.server.add(2, ['src/z.py'])
        self.server.add(3, ['src/a.py'])
        for place in places:
            for name, reply in errors.items():
                if name == '缺文件名' and not place.endswith('files'):
                    continue
                with self.subTest(place, error=name):
                    self.server.requests.clear()
                    self.fail(place, reply)
                    self.run_check()
                    self.assert_incomplete()
                    self.assertNotIn('evil', self.text)
                    self.assertNotIn('::', self.text)
                    self.assertLess(len(self.server.requests), 25)
                    if place in ('/pulls/2', '/pulls/2/files'):
                        self.assertTrue(self.row(2)['why'])
                        self.assertNotIn('没有共同文件的 PR', self.text)

    def test_one_failure_is_retried(self):
        self.server.add(2, ['src/a.py'])
        for reply in (lambda: self.server.error(502), lambda: TimeoutError(), lambda: Reply(b'[', self.server.headers())):
            self.fail('/pulls/2/files', reply, times=1)
            self.run_check()
            self.assertNotIn('未完整检查', self.text)

    def test_rate_limit_stops_all_further_requests(self):
        for number in range(2, 30):
            self.server.add(number, ['src/z.py'])
        self.fail('/files', lambda: self.server.error(429))
        self.server.hook, limited = None, self.server.hook
        self.server.hook = lambda count, path: limited(count, path) if count > 3 else None
        self.run_check()
        self.assertEqual(len(self.server.requests), 5)
        self.assert_incomplete('限流（HTTP 429）')
        self.assertTrue(all(row['why'] for row in self.result['others']))

    def test_file_cap_and_count_mismatch(self):
        self.server.add(2, [f'x/{i}' for i in range(3200)])
        self.server.add(3, ['src/a.py'], changed_files=2)
        self.server.add(4, ['src/z.py'], changed_files=None)
        self.run_check()
        self.assertIn('共 3200 个文件，只取到 3000 个（超过接口上限 3000 个）', self.row(2)['why'])
        self.assertIn('数量不符', self.row(3)['why'])
        self.assertIn('无法核对', self.row(4)['why'])
        self.assertEqual(self.row(3)['common'], {'src/a.py': False})
        self.assert_incomplete('有 1 个共同文件')
        self.assertLessEqual(sum('/pulls/2/files' in url for url, _ in self.server.requests), 30)

    def test_own_list_incomplete(self):
        def too_many():
            self.server.pulls[1]['changed_files'] = 3500

        def new_commit():
            self.server.hook = lambda count, path: count == 6 and self.server.pulls[1]['head'].update(sha=sha(1, 2)) or None
        for change in (too_many, new_commit):
            for path in ('src/z.py', 'src/a.py'):
                with self.subTest(change.__name__, path=path):
                    self.setUp()
                    self.server.add(2, [path])
                    change()
                    self.run_check()
                    self.assert_incomplete('本 PR 的文件清单不完整|本 PR 有新提交')
                    self.assertNotIn('### 没有共同文件的 PR', self.text)
                    self.assertNotIn('与 0 个', self.text)
                    if path == 'src/z.py':
                        self.assertIn('已取得的部分中没有发现共同文件，**不能当作没有重叠**', self.text)
                        self.assertIn('不能当作没有重叠。', self.section('已取得的部分中没有共同文件的 PR'))
                    else:
                        self.assertIn('已发现与 1 个开放 PR 有共同文件', self.text)

    def test_repeated_files_do_not_hide_missing_ones(self):
        self.server.add(2, ['src/z.py', 'src/z.py', 'src/y.py'])
        self.run_check()
        self.assert_incomplete('共 3 个文件，只取到 2 个（数量不符）')

    def test_other_pulls_are_not_read_without_the_own_list(self):
        for number in range(2, 9):
            self.server.add(number, ['src/a.py'])
        self.fail('/pulls/1/files', lambda: self.server.error(404))
        self.run_check()
        self.assert_incomplete('本 PR 的文件清单取不全')
        self.assertEqual(len(self.server.requests), 3)
        self.assertEqual({row['why'] for row in self.result['others']}, {'未检查：本 PR 的文件清单取不全'})

    def test_missing_original_path_of_a_rename(self):
        self.server.add(2, [{'filename': 'src/z.py', 'status': 'renamed'}])
        self.run_check()
        self.assert_incomplete('取不全')

    def test_empty_page_with_more_announced(self):
        self.server.add(2, ['src/z.py'])
        self.fail('/pulls', lambda: Reply(b'[]', self.server.headers('<x>; rel="next"')))
        self.run_check()
        self.assert_incomplete('分页中断')

    def test_changes_during_the_comparison(self):
        def new_head(): self.server.pulls[2]['head']['sha'] = sha(2, 2)
        def closed(): self.server.pulls[2]['state'] = 'closed'
        def retarget(): self.server.pulls[2]['base']['ref'] = 'other'
        def own_head(): self.server.pulls[1]['head']['sha'] = sha(1, 2)
        def own_base(): self.server.pulls[1]['base']['ref'] = 'other'
        def own_closed(): self.server.pulls[1]['state'] = 'closed'
        def base_moved(): self.server.pulls[1]['base']['sha'] = 'c' * 40
        def opened(): self.server.add(7, ['src/a.py'])
        for change, pattern in ((new_head, '期间有新提交'), (closed, '期间已关闭或更换'), (retarget, '期间已关闭或更换'),
                                (own_head, '本 PR 有新提交'), (own_base, '更换了目标分支'), (own_closed, '已关闭'),
                                (base_moved, '目标分支有更新'), (opened, '新开了 PR，未检查：#7')):
            with self.subTest(change.__name__):
                self.setUp()
                self.server.add(2, ['src/z.py'])
                self.server.hook = lambda count, path: change() if count == 6 else None  # 清单都已读完，复核之前
                self.run_check()
                self.assert_incomplete(pattern)

    def test_newer_commit_than_the_event(self):
        self.api = overlap.GitHub(REPO, TOKEN, open_url=self.server)
        self.result = overlap.inspect(self.api, REPO, 1, event_head=sha(1, 9))
        self.assertIn('按最新提交比较', self.result['problems'][0])

    def test_budget_checks_recently_updated_first_and_lists_the_rest(self):
        for number in range(2, 25):
            self.server.add(number, ['src/a.py'], updated_at=f'2026-12-{number:02d}T00:00:00Z')
        self.run_check(limit=20)
        self.assertLessEqual(self.api.used, 20)
        checked = [row['number'] for row in self.result['others'] if not row['why']]
        self.assertEqual(checked, list(range(24, 24 - len(checked), -1)))
        self.assertGreater(len(checked), 5)
        self.assert_incomplete('剩余请求数不够')
        self.assertEqual(self.section('未完整检查的 PR').count('剩余请求数不够'), 23 - len(checked))
        self.assertFalse(self.result['problems'], '须留出最后复核的请求')

    def test_large_pull_is_skipped_when_the_budget_is_short(self):
        self.server.add(2, [f'x/{i}' for i in range(2500)], updated_at='2026-12-31T00:00:00Z')
        self.server.add(3, ['src/a.py'])
        self.run_check(limit=20)
        self.assertIn('剩余请求数不够', self.row(2)['why'])
        self.assertEqual((self.row(3)['why'], len(self.row(3)['common'])), ('', 1))
        self.assertEqual(self.result['problems'], [])
        self.assertFalse(any('/pulls/2/files' in url for url, _ in self.server.requests))

    def test_request_limit_is_never_exceeded(self):
        api = overlap.GitHub(REPO, limit=1, open_url=self.server)
        api.get('/pulls/1')
        with self.assertRaisesRegex(overlap.Incomplete, '请求上限'):
            api.get('/pulls/1')
        self.assertEqual(len(self.server.requests), 1)

    def test_time_limit(self):
        clock = [0.0]

        def hook(count, path):
            clock[0] += 60
        self.server.hook = hook
        for number in range(2, 9):
            self.server.add(number, ['src/z.py'])
        self.run_check(clock=lambda: clock[0])
        self.assertEqual(self.api.used, 4)
        self.assert_incomplete('时限')

    def test_oversized_reply(self):
        self.server.add(2, ['src/z.py'])
        with patch.object(overlap, 'MAX_BODY', 1000):
            self.fail('/pulls/2/files', lambda: Reply(b'[' + b' ' * 2000 + b']', self.server.headers()))
            self.run_check()
        self.assert_incomplete('内容过大')


EVIL = ('a|b`c`\n## 标题\r\n<img src=x onerror=1> @Xicheng-Z #1 [x](https://evil.example) ![i](h) **粗** <!-- '
        '\u202e\u200b\x00\x1b[31m\ud800 ::error::x ${{ github.token }} $(id) </code></details>')


class HostileTextTest(OverlapCase):
    """标题、路径、分支名、作者和正文都由贡献者控制。"""

    def assert_plain(self, text):
        for bad in ('<img', '@Xicheng', '\u202e', '\u200b', '\x00', '\x1b', '::error', '[x](', '![i]', '## 标题',
                    '**粗**', '${{', '$(id)', 'evil.example', '|b', '<!--', '</details>'):
            self.assertNotIn(bad, text)
        text.encode('utf-8')

    def test_nothing_from_contributors_is_active(self):
        path = 'src/' + EVIL
        self.server.add(1, [path], title=EVIL, body=EVIL, user={'login': EVIL}, base='main')
        self.server.add(2, [path], title=EVIL, body=EVIL, user={'login': EVIL})
        self.server.add(3, ['z'], title=EVIL, changed_files=5)
        self.server.add(4, ['z'], title=EVIL)
        for pr in self.server.pulls.values():
            pr['base']['ref'] = EVIL
        self.run_check()
        self.assertEqual(len(self.row(2)['common']), 1)
        self.assert_plain(self.text)
        self.assertEqual(self.text.count('<code>'), self.text.count('</code>'))
        self.assertLessEqual({url for url in re.findall(r'\]\((.*?)\)', self.text)},
                             {f'https://github.com/{REPO}/pull/{n}' for n in (1, 2, 3, 4)})

    def test_safe(self):
        self.assertEqual(overlap.safe('中文 a.py'), '<code>中文 a&#46;py</code>')
        self.assertEqual(overlap.safe('a\nb\u2028c\u2066'), '<code>a\ufffdb\ufffdc\ufffd</code>')
        self.assertEqual(len(re.sub(r'<.*?>', '', overlap.safe('长' * 5000))), 201)
        self.assertNotRegex(overlap.safe(''.join(map(chr, range(128)))).removeprefix('<code>').removesuffix('</code>')
                            .replace('&#', '').replace(';', ''), r'[^\w \ufffd/-]')

    def test_invalid_sha_and_repository_are_never_shown_or_requested(self):
        self.server.pulls[1]['head']['sha'] = '`](x)' + 'a' * 35
        self.run_check()
        self.assert_incomplete('格式不符')
        for repo in ('a/b/../c', 'a', '', 'a/b?x', 'a/b\n', '../x', None):
            with self.assertRaises(ValueError):
                overlap.GitHub(repo)
        for api in ('http://api.github.com', 'https://x@evil', 'file:///etc'):
            with self.assertRaises(ValueError):
                overlap.GitHub(REPO, api=api)

    def test_token_only_goes_to_the_api_and_never_to_the_output(self):
        self.server.add(2, [f'src/{i}' for i in range(150)])
        self.run_check()
        for url, headers in self.server.requests:
            self.assertTrue(url.startswith(f'https://api.github.com/repos/{REPO}/pulls'))
            self.assertEqual(headers['Authorization'], f'Bearer {TOKEN}')
        self.assertNotIn(TOKEN, self.text)
        self.assertIsNone(overlap.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://evil.example'))
        opener = overlap.GitHub(REPO).open.__self__
        handlers = [h for h in opener.handlers if isinstance(h, overlap.urllib.request.HTTPRedirectHandler)]
        self.assertEqual([type(h).__name__ for h in handlers], ['NoRedirect'])

    def test_long_summaries_are_cut_visibly(self):
        self.server.add(1, [f'src/{i}.py' for i in range(300)])
        self.server.add(2, [f'src/{i}.py' for i in range(300)])
        self.assertIn('另有 250 个未列出', self.run_check())
        text = overlap.fit(['头'], [['中' * 300] * 100], ['尾'], limit=20_000)
        self.assertLessEqual(len(text.encode()), 20_000)
        self.assertIn('摘要过长', text)
        self.assertTrue(text.endswith('尾\n'))
        self.assertNotIn('摘要过长', overlap.fit(['头'], [['中']], ['尾']))
        self.assertLess(overlap.SUMMARY_BYTES, 1024 * 1024)


class CommandTest(OverlapCase):
    def main(self, *argv, event=None, env=()):
        with tempfile.TemporaryDirectory() as folder:
            summary, payload = Path(folder, 'summary.md'), Path(folder, 'event.json')
            payload.write_text(json.dumps(event), encoding='utf-8')
            values = {'GITHUB_STEP_SUMMARY': str(summary), 'GITHUB_EVENT_PATH': str(payload),
                      'GITHUB_REPOSITORY': REPO, 'GITHUB_TOKEN': TOKEN, **dict(env)}
            output = io.TextIOWrapper(io.BytesIO(), encoding='cp1252')   # 与 Windows 控制台一样不支持中文
            with patch.dict(os.environ, values), contextlib.redirect_stdout(output), \
                 patch.object(overlap.time, 'sleep', lambda seconds: None):
                code = overlap.main(list(argv), open_url=self.server, now=NOW)
            output.flush()
            self.log = output.buffer.getvalue().decode('utf-8')
            data = summary.read_bytes() if summary.exists() else b''
            self.assertNotIn(b'\r', data)
            return code, data.decode('utf-8')

    EVENT = {'pull_request': {'number': 1, 'head': {'sha': sha(1)}}}

    def test_overlap_and_incomplete_both_succeed(self):
        self.server.add(2, ['src/a.py'], title=EVIL)
        code, text = self.main(event=self.EVENT)
        self.assertEqual((code, self.log), (0, 'PR #1：比较了 1 个开放 PR，1 个有共同文件，请求 7 次\n'))
        self.assertIn('有 1 个共同文件', text)
        self.server.hook = lambda count, path: self.server.error(403)
        code, text = self.main(event=self.EVENT)
        self.assertEqual(code, 0)
        self.assertIn('未完整检查', text)
        self.assertTrue(self.log.startswith('::warning::未完整检查。'))

    def test_internal_errors_are_visible_and_do_not_block(self):
        for event in ({}, {'pull_request': {'number': '1; id', 'head': {'sha': 'x'}}}, None, {'pull_request': 5}):
            code, text = self.main(event=event)
            self.assertEqual(code, 0)
            self.assertIn('**未检查。** 脚本内部出错', text)
            self.assertIn('这不代表没有重叠', text)
            self.assertEqual(self.log.count('\n'), 1)
            self.assertEqual(self.server.requests, [])
        with patch.object(overlap, 'inspect', side_effect=KeyError('::error::x')):
            code, text = self.main(event=self.EVENT)
        self.assertEqual((code, '::error' in text + self.log), (0, False))

    def test_unwritable_summary_fails(self):
        code, _ = self.main(event=self.EVENT, env={'GITHUB_STEP_SUMMARY': str(ROOT)}.items())
        self.assertEqual(code, 1)
        self.assertIn('写入失败', self.log)

    def test_local_use(self):
        self.server.add(2, ['src/a.py'])
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder, 'out.md')
            self.assertEqual(self.main('--repo', REPO, '--pr', '2', '--output', str(target))[0], 0)
            self.assertIn('本次 PR：[#2]', target.read_text(encoding='utf-8'))
        self.assertIn('内部出错', self.main('--repo', REPO)[1])

    def test_help_and_errors_on_a_console_without_chinese(self):
        """Windows 控制台可能是 cp1252：帮助和参数错误也要能显示中文。"""
        for args, code, said in ((['--help'], 0, '只读'), (['--pr', 'x'], 2, '--pr')):
            streams = [io.TextIOWrapper(io.BytesIO(), encoding='cp1252') for _ in range(2)]
            with patch.object(sys, 'stdout', streams[0]), patch.object(sys, 'stderr', streams[1]):
                with self.assertRaises(SystemExit) as stop:
                    overlap.main(args)
            self.assertEqual(stop.exception.code, code)
            shown = b''.join((stream.flush(), stream.buffer.getvalue())[1] for stream in streams).decode('utf-8')
            self.assertIn(said, shown)

    def test_isolated_script_needs_nothing_else(self):
        """Actions 中只检出这一个文件，用 -I -B 运行。"""
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder, 'pr_overlap.py')
            script.write_bytes((ROOT / 'tools/pr_overlap.py').read_bytes())
            Path(folder, 'json.py').write_text('raise SystemExit(9)', encoding='utf-8')
            result = subprocess.run([sys.executable, '-I', '-B', str(script), '--help'], cwd=folder, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(Path(folder, '__pycache__').exists())


class WorkflowTest(unittest.TestCase):
    """不解析 YAML（测试环境没有解析库），按行核对关键设置。"""

    def setUp(self):
        self.text = (ROOT / '.github/workflows/pr-overlap.yml').read_text(encoding='utf-8')  # 换行统一为 \n
        self.code = re.sub(r'(?m)^\s*#.*\n', '', self.text)

    def test_event_and_permissions(self):
        self.assertIn('on:\n  pull_request:\n    types: [opened, synchronize, reopened, ready_for_review, edited]\n', self.code)
        self.assertNotIn('pull_request_target', self.text)
        self.assertNotIn('workflow_run', self.text)
        block = re.search(r'(?m)^permissions:\n((?:  .*\n)+)', self.code)[1]
        self.assertEqual(block, '  contents: read\n  pull-requests: read\n')
        self.assertEqual(self.code.count('permissions:'), 1)
        self.assertNotIn('write', self.code)
        self.assertNotIn('secrets', self.code)

    def test_expressions_never_reach_a_command(self):
        allowed = {
            'github.event.pull_request.number', 'github.event.pull_request.base.ref', 'github.token',
            "(github.event.action == 'edited' && !github.event.changes.base) && github.run_id || 'check'"}
        self.assertEqual({e.strip() for e in re.findall(r'\$\{\{(.*?)\}\}', self.text)}, allowed)
        run = self.code.split('        run: |\n', 1)[1]
        self.assertNotIn('${{', run)
        self.assertEqual(self.code.count('run:'), 1)
        self.assertNotIn('github-script', self.code)

    def test_only_the_base_branch_script_is_checked_out(self):
        uses = re.findall(r'uses: (\S+)', self.code)
        self.assertEqual(len(uses), 1)
        self.assertRegex(uses[0], r'^actions/checkout@[0-9a-f]{40}$')
        self.assertIn(uses[0], (ROOT / '.github/workflows/pr-tests.yml').read_text(encoding='utf-8'))
        for line in ('ref: refs/heads/${{ github.event.pull_request.base.ref }}', 'persist-credentials: false',
                     'sparse-checkout: tools/pr_overlap.py', 'exec python3 -I -B tools/pr_overlap.py'):
            self.assertIn(line, self.code)
        self.assertNotIn('pull_request.head', self.code)
        self.assertNotIn('repository:', self.code)
        self.assertEqual(re.findall(r'runs-on: (.*)', self.code), ['ubuntu-24.04'])
        self.assertNotIn('container:', self.code)
        self.assertNotIn('merge', self.code)

    def test_superseded_runs_are_cancelled_but_title_edits_do_not_cancel(self):
        self.assertIn('cancel-in-progress: true', self.code)
        self.assertIn("if: github.event.action != 'edited' || github.event.changes.base\n", self.code)
        self.assertIn('timeout-minutes: 10', self.code)

    def test_missing_script_is_reported_as_unchecked(self):
        self.assertIn('**未检查。** 目标分支还没有', self.text)
        self.assertIn('这不代表没有重叠', self.text)

    @unittest.skipIf(os.name == 'nt', '工作流在 Linux 上运行')
    def test_run_block_with_and_without_the_script(self):
        script = '\n'.join(line[10:] for line in self.text.split('        run: |\n', 1)[1].splitlines())
        for present in (False, True):
            with self.subTest(present=present), tempfile.TemporaryDirectory() as folder:
                if present:
                    Path(folder, 'tools').mkdir()
                    Path(folder, 'tools/pr_overlap.py').write_text('print("ran")', encoding='utf-8')
                summary = Path(folder, 'summary.md')
                result = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', script], cwd=folder,
                                        env={'PATH': os.environ['PATH'], 'GITHUB_STEP_SUMMARY': str(summary)},
                                        capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((b'ran' in result.stdout, summary.exists()), (present, not present))


if __name__ == '__main__':
    unittest.main()
