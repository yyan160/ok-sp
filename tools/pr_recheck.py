"""主线前进后判断 PR 旧的绿灯是否仍然有效（#119）。只读、离线，不推送、不联网、不改分支。

  python -I <可信主线检出>/tools/pr_recheck.py --repo <待检查仓库>
      --tested-base <检查时的主线> --tested-head <检查时的 PR head>
      --head <当前 PR head> [--remote origin] [--main refs/remotes/<remote>/main] [--json]

本脚本须取自可信的上游主线检出。不要运行 PR 检出目录中的副本，那会在本机执行 PR 的代码。

--tested-base 和 --tested-head 取 PR 检查摘要里「实际检出提交」的第一、第二父提交。
缺少 --tested-head 时无法判断 PR 是否变化，结论为未确认。--remote 指向上游仓库。
脚本对比检查时的主线与当前主线，再与 PR 自身改动对照，分为以下情况：

  unchanged      主线未变，旧结果仍对应当前组合，无需复测
  in_main        PR head 已合入当前主线，合并结果就是主线本身，以主线自身的检查为准
  docs_only      主线只改了文档、笔记或任务记录，测试不读取这些文件，无需复测
  conflict       当前主线与 PR head 实际合并冲突，须由贡献者同步主线后再测
  workflow_changed PR 改了 .github/workflows/，检查摘要由 PR 自己的工作流生成，不可信
  merge_changed  主线内容未变或只改文档，但合并基点移动，实际合并结果的非文档文件与检查时不同
  head_changed   PR head 已不是检查时的提交
  base_rewritten 检查时的主线不再是当前主线的祖先
  same_file      两边改了同一文件
  manifest       一边改了模板清单、依赖、CI 等全局清单，另一边有非文档改动（#82 与 #94 的模板数量断言）
  interface      一边改动的 Python 文件导入了另一边改动的模块
  other_code     主线有其他代码改动，未发现直接耦合；路径不相交不能证明兼容，仍需复测

无需复测的前提是：重新计算的检查时合并结果与当前合并结果在非文档文件上完全相同。
退出码：0 无需复测，1 需在包含最新主线的实际合并结果上复测，3 合并冲突，
2 未确认（缺少检查时的 PR head、提交取不到或没有共同祖先）。
不改引用、索引和工作区；git merge-tree 会把合并结果写入对象库。
"""
import argparse
import ast
from fnmatch import fnmatchcase
import json
import os
from pathlib import PurePosixPath
import subprocess
import sys

# 测试不读取的文件。若出现测试读取的文件，须从这里移除。tasks/ 下只有 *.md 算文档：标注等数据会被测试读取。
DOC_PATTERNS = ('*.md', 'docs/*', 'context/*', '.github/ISSUE_TEMPLATE/*', 'TEST-RESULT.txt')
# 全局清单：不靠导入关联，但会改变测试预期（模板数量、摘要、依赖、CI 环境）。
MANIFEST_PATTERNS = ('assets/templates.sha256', 'assets/templates/*', 'tools/verify_release.py',
                     'requirements*.txt', 'pyappify.yml', '.github/workflows/*', 'tests/__init__.py',
                     'i18n/*')

NO_RETEST = ('unchanged', 'in_main', 'docs_only')
LABELS = {
    'unchanged': '主线未变',
    'in_main': 'PR 已合入主线',
    'workflow_changed': 'PR 改了检查工作流',
    'merge_changed': '实际合并结果变化',
    'docs_only': '主线仅文档更新',
    'conflict': '实际合并冲突',
    'head_changed': 'PR head 已变化',
    'base_rewritten': '检查时的主线已不在当前主线历史中',
    'same_file': '同一文件改动',
    'manifest': '全局清单变化',
    'interface': '跨文件接口变化',
    'other_code': '主线其他代码改动',
}
# 改检查工作流的 PR，其摘要由 PR 自己的工作流生成，不能据此沿用旧结果。
WORKFLOW_PATTERNS = ('.github/workflows/*',)
# 会把 git 指向别的仓库、索引或对象库的环境变量（例如在 git 钩子里运行时），一律不继承。
REDIRECT_ENV = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY',
                'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_COMMON_DIR', 'GIT_NAMESPACE',
                'GIT_CEILING_DIRECTORIES', 'GIT_DISCOVERY_ACROSS_FILESYSTEM', 'GIT_REPLACE_REF_BASE',
                'GIT_GRAFT_FILE', 'GIT_SHALLOW_FILE', 'GIT_QUARANTINE_PATH')
EXIT = {'none': 0, 'retest': 1, 'unconfirmed': 2, 'conflict': 3}


class Unconfirmed(Exception):
    """git 信息取不到或无法解析，结论写未确认。"""


def trusted_git(repo):
    """PATH 中的 git 绝对路径。Windows 启动裸名程序时先找当前目录，PR 检出里的 git.exe 会被执行，所以自己找，
    并跳过相对路径、当前目录和待检查仓库内的目录。"""
    name = 'git.exe' if os.name == 'nt' else 'git'
    clean = lambda p: os.path.normcase(os.path.realpath(p))
    here, root = clean(os.getcwd()), clean(repo)
    parent = root
    while not os.path.exists(os.path.join(parent, '.git')) and os.path.dirname(parent) != parent:
        parent = os.path.dirname(parent)
    if os.path.exists(os.path.join(parent, '.git')):  # --repo 可能是检出中的子目录
        root = parent
    for folder in os.environ.get('PATH', '').split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        real = clean(folder)
        if real in (here, root) or real.startswith(root.rstrip(os.sep) + os.sep):
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise Unconfirmed('PATH 中没有可信的 git（已跳过当前目录和待检查仓库）')


def git(repo, *args, ok=(0,)):
    env = {k: v for k, v in os.environ.items() if k not in REDIRECT_ENV}
    env.update(GIT_TERMINAL_PROMPT='0', GIT_OPTIONAL_LOCKS='0', GIT_NO_REPLACE_OBJECTS='1')
    # 部分克隆缺少对象时 git 会自动联网补取。两项都设：前者需 git 2.45，后者在旧版本上禁用全部传输。
    env.update(GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL='none')
    # merge.renormalize 会在合并时运行 filter 命令，关闭后只比较已入库的内容。
    result = subprocess.run([trusted_git(repo), '-C', str(repo), '-c', 'core.quotepath=false', '-c', 'merge.renormalize=false', *args],
                            capture_output=True, env=env)
    if result.returncode not in ok:
        raise Unconfirmed(f'git {args[0]} 失败：{result.stderr.decode("utf-8", "replace").strip()}')
    return result.returncode, result.stdout


def commit(repo, rev):
    _, out = git(repo, 'rev-parse', '--verify', '--quiet', '--end-of-options', f'{rev}^{{commit}}', ok=(0, 1))
    sha = out.decode().strip()
    if not sha:
        raise Unconfirmed(f'无法解析提交 {rev}')
    return sha


def changed(repo, old, new):
    if old == new:
        return set()
    # --no-relative：不受 diff.relative 配置影响，repo 是子目录时也列出全部改动。
    _, out = git(repo, 'diff', '--no-relative', '--no-renames', '--name-only', '-z', old, new, '--')
    return {p for p in out.decode('utf-8', 'surrogateescape').split('\0') if p}


def matches(path, patterns):
    return any(fnmatchcase(path, p) for p in patterns)


def module_paths(name):
    """模块名可能对应的文件，含各级包的 __init__.py。"""
    parts = name.split('.')
    paths = {'/'.join(parts) + '.py'}
    for i in range(1, len(parts) + 1):
        paths.add('/'.join(parts[:i]) + '/__init__.py')
    return paths


def imports(repo, rev, path):
    """读取 rev 中 path 导入的仓库文件候选。文件不存在或无法解析时返回空集。"""
    _, blob = git(repo, 'rev-parse', '--verify', '--quiet', '--end-of-options', f'{rev}:{path}', ok=(0, 1))
    if not blob.strip():
        return set()
    _, out = git(repo, 'cat-file', 'blob', blob.decode().strip())  # 文件存在但内容不在本地：未确认
    try:
        tree = ast.parse(out)
    except (SyntaxError, ValueError):
        return set()
    package = list(PurePosixPath(path).parent.parts)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found |= module_paths(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if node.level - 1 > len(package):
                    continue
                base = package[:len(package) - (node.level - 1)]
                base = '.'.join(base + ([node.module] if node.module else []))
            else:
                base = node.module or ''
            if base:
                found |= module_paths(base)
            for alias in node.names:
                if alias.name != '*':
                    found |= module_paths(f'{base}.{alias.name}' if base else alias.name)
    return found


def coupled(repo, rev, files, other):
    """files（取 rev 版本）中导入了 other 里文件的对应关系。"""
    hits = []
    for path in sorted(f for f in files if f.endswith('.py')):
        for target in sorted(imports(repo, rev, path) & other):
            if target != path:
                hits.append((path, target))
    return hits


def merge_conflicts(repo, main, head):
    """返回 (合并树, 是否冲突, 涉及路径)。

    退出码 1 即冲突，不论是否列出文件：目录重命名拆分等冲突只出现在信息段，不在冲突文件列表里。
    其他非零退出码由 git() 抛出未确认。
    """
    # 自定义合并驱动是本机命令，PR 可用 .gitattributes 选中它并替换其脚本；有配置就不执行合并。
    _, drivers = git(repo, 'config', '--name-only', '-z', '--get-regexp', r'^merge\..*\.driver$', ok=(0, 1))
    if drivers:
        names = '、'.join(sorted(set(drivers.decode('utf-8', 'replace').split('\0')) - {''}))
        raise Unconfirmed(f'本机配置了自定义合并驱动（{names}），合并时可能执行 PR 中的脚本；请改用没有该配置的检出')
    code, out = git(repo, 'merge-tree', '--write-tree', '--name-only', '-z', main, head, ok=(0, 1))
    fields = out.decode('utf-8', 'surrogateescape').split('\0')
    if not fields or not fields[0]:
        raise Unconfirmed('git merge-tree 未给出合并结果')
    tree, names, i = fields[0], set(), 1
    while i < len(fields) and fields[i]:  # 冲突文件列表，以空字段结束
        names.add(fields[i])
        i += 1
    i += 1
    # 信息段：<路径数> NUL <路径>... NUL <类型> NUL <说明> NUL
    while code and i < len(fields) and fields[i].isdigit():
        count = int(fields[i])
        paths, kind = fields[i + 1:i + 1 + count], fields[i + 1 + count] if i + 1 + count < len(fields) else ''
        if kind.startswith('CONFLICT'):
            names.update(paths)
        i += count + 3
    return tree, code == 1, sorted(names)


def conflict_reason(names):
    return '、'.join(names) if names else 'git merge-tree 报告冲突但未列出文件（如目录重命名冲突）'


def classify(repo, tested_base, main, head, tested_head):
    """返回判断结果字典；git 信息不全时抛出 Unconfirmed。"""
    if not tested_head:
        raise Unconfirmed('缺少检查时的 PR head（摘要中实际检出提交的第二父提交），无法判断 PR 是否已变化')
    tested_base, main, head, tested_head = (commit(repo, r) for r in (tested_base, main, head, tested_head))
    cases, reasons = [], []

    def add(case, reason):
        cases.append(case)
        reasons.append(f'{LABELS[case]}：{reason}')

    def fork_of(a, b):
        _, out = git(repo, 'merge-base', a, b, ok=(0, 1))
        found = out.decode().strip()
        if not found:
            raise Unconfirmed(f'{a[:12]} 与 {b[:12]} 没有共同祖先')
        return found

    if tested_head != head:
        add('head_changed', f'检查时 {tested_head[:12]}，当前 {head[:12]}')
    rewritten = git(repo, 'merge-base', '--is-ancestor', tested_base, main, ok=(0, 1))[0] == 1
    if rewritten:
        add('base_rewritten', f'{tested_base[:12]} 不是 {main[:12]} 的祖先')
    main_files = changed(repo, tested_base, main)
    pr_files = changed(repo, fork_of(main, head), head)
    tested_pr_files = changed(repo, fork_of(tested_base, tested_head), tested_head)
    merged_tree = None
    if not pr_files and git(repo, 'merge-base', '--is-ancestor', head, main, ok=(0, 1))[0] == 0:
        add('in_main', f'{head[:12]} 是 {main[:12]} 的祖先，合并结果就是主线本身，以主线自身的检查为准')
    else:
        workflows = sorted(f for f in pr_files | tested_pr_files if matches(f, WORKFLOW_PATTERNS))
        if workflows:
            add('workflow_changed', f'{"、".join(workflows)}；检查摘要由 PR 自己的工作流生成，不能据此沿用旧结果')
        merged_tree, conflicted, conflicts = merge_conflicts(repo, main, head)
        tested_tree, tested_conflicted, _ = merge_conflicts(repo, tested_base, tested_head)
        if tested_conflicted:
            raise Unconfirmed(f'检查时的组合 {tested_base[:12]} + {tested_head[:12]} 本身合并冲突，与实际检查不符')
        moved = sorted(f for f in changed(repo, tested_tree, merged_tree) if not matches(f, DOC_PATTERNS))
        if conflicted:
            add('conflict', conflict_reason(conflicts))
        same = sorted(main_files & pr_files)
        if same:
            add('same_file', '、'.join(same))
        main_code = {f for f in main_files if not matches(f, DOC_PATTERNS)}
        pr_code = {f for f in pr_files if not matches(f, DOC_PATTERNS)}
        main_manifest = sorted(f for f in main_code if matches(f, MANIFEST_PATTERNS))
        pr_manifest = sorted(f for f in pr_code if matches(f, MANIFEST_PATTERNS))
        if main_manifest and pr_code:
            add('manifest', f'主线改了 {"、".join(main_manifest)}，PR 的测试预期可能随之变化')
        elif pr_manifest and main_code:
            add('manifest', f'PR 改了 {"、".join(pr_manifest)}，主线新代码的测试预期可能随之变化')
        links = [f'PR {a} 导入主线改动的 {b}' for a, b in coupled(repo, head, pr_files, main_files)]
        links += [f'主线 {a} 导入 PR 改动的 {b}' for a, b in coupled(repo, main, main_files, pr_files)]
        if links:
            add('interface', '；'.join(links))
        if cases:
            pass
        elif main_code:
            add('other_code', f'{len(main_code)} 个非文档文件，与 PR 路径不相交且未发现导入关系；路径不相交不能证明兼容')
        elif moved:
            # 主线内容未变或只改文档，但合并基点移动（如合入 PR 的部分提交后又撤销），合并结果已不同。
            add('merge_changed', f'非文档文件与检查时的合并结果不同：{"、".join(moved)}')
        elif not main_files:
            add('unchanged', f'{main[:12]} 与检查时的主线内容相同，合并结果的非文档文件未变')
        else:
            add('docs_only', f'{"、".join(sorted(main_files))}；合并结果的非文档文件未变')

    if 'conflict' in cases:
        verdict = 'conflict'
    elif all(c in NO_RETEST for c in cases):
        verdict = 'none'
    else:
        verdict = 'retest'
    return {
        'verdict': verdict,
        'cases': cases,
        'reasons': reasons,
        'tested_base': tested_base,
        'tested_head': tested_head,
        'main': main,
        'head': head,
        'merged_tree': merged_tree,
        'main_changed': sorted(main_files),
        'pr_changed': sorted(pr_files),
    }


VERDICT_TEXT = {
    'none': '无需复测：旧的检查结果仍对应当前组合。',
    'retest': '需要复测：在包含最新主线的实际合并结果上重新运行测试。',
    'conflict': '合并冲突：须由贡献者同步最新主线并解决冲突，之后在新的合并结果上测试。',
}


def render(result):
    lines = [VERDICT_TEXT[result['verdict']],
             f'检查时主线 {result["tested_base"]}',
             f'当前主线   {result["main"]}',
             f'PR head    {result["head"]}',
             f'检查时 head {result["tested_head"] or "未确认"}']
    lines += [f'- {r}' for r in result['reasons']]
    if result['verdict'] == 'retest':
        lines += [
            '复测方式（任选其一，都须包含当前主线）：',
            f'  本地：git worktree add --detach <临时目录> {result["main"]}',
            f'        git -C <临时目录> merge --no-ff --no-edit {result["head"]}，然后在该目录运行全部测试',
            '        这会在本机执行 PR 的代码，worktree 不隔离权限：在隔离、无个人凭据的环境中执行；否则使用 GitHub Actions。',
            '  GitHub：须产生新的 pull_request 事件（贡献者推送，或维护者关闭后重新打开 PR），',
            '          并核对新摘要中实际检出提交的第一父提交等于当前主线。',
            '  「Re-run jobs」复用原来的合并提交，不算新组合。',
        ]
    return '\n'.join(lines)


def _emit(text):
    """结论一律以 UTF-8 写出，做法同 tools/offline_replay.py：Windows 重定向时标准输出常为 cp1252/cp936，
    -I 下环境变量不生效，直接 print 中文会崩溃，退出码 1 又与「需要复测」相同。"""
    buffer = getattr(sys.stdout, 'buffer', None)
    if buffer is None:  # StringIO 等文本流
        sys.stdout.write(text + '\n')
        return
    sys.stdout.flush()
    buffer.write((text + '\n').encode('utf-8', 'backslashreplace'))
    buffer.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description='判断主线前进后 PR 是否需在新的合并结果上复测（只读）')
    parser.add_argument('--tested-base', required=True, help='检查时的主线：摘要中实际检出提交的第一父提交')
    parser.add_argument('--head', required=True, help='当前 PR head，用提交号或 refs/ 开头的完整引用；简写可能选中同名本地分支')
    parser.add_argument('--remote', default='origin', help='指向上游仓库的远程名，默认 origin')
    parser.add_argument('--main', help='当前主线，默认 refs/remotes/<remote>/main（请先 fetch）')
    parser.add_argument('--tested-head', help='检查时的 PR head：摘要中实际检出提交的第二父提交；缺少时结论为未确认')
    parser.add_argument('--repo', default='.', help='本地仓库路径')
    parser.add_argument('--json', action='store_true', help='输出 JSON')
    args = parser.parse_args(argv)
    try:
        result = classify(args.repo, args.tested_base, args.main or f'refs/remotes/{args.remote}/main', args.head,
                          args.tested_head)
    except (Unconfirmed, OSError) as error:
        result = {'verdict': 'unconfirmed', 'reasons': [f'未确认：{error}']}
        _emit(json.dumps(result, ensure_ascii=False) if args.json else '\n'.join(result['reasons']))
        return EXIT['unconfirmed']
    _emit(json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result))
    return EXIT[result['verdict']]


if __name__ == '__main__':
    sys.exit(main())
