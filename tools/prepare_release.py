"""从本地的 origin/main 预览下一正式版。加 --write 才改当前目录的四个文件。"""
import argparse
import re
import subprocess
from pathlib import Path


MAIN = 'refs/remotes/origin/main'
CONFIG = 'src/config.py'
STABLE_TAGS = 'tools/stable-versions.txt'
STABLE = r'v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}'
GROUPS = {
    '希尔伯特旅馆': '旅馆|hotel',
    '自动历练': '历练|training',
    '一键日常': '日常|送礼|地产|足迹|daily',
    '咖啡工坊': '咖啡|coffee',
    '红藤秘弈': '红藤|vine',
    '自动悬赏': '悬赏|bounty',
    '启动与窗口': '启动|分辨率|子会话',
    '自动战斗': '战斗|化解|闪避|大招|敌人|格挡|combat',
    '界面': '待核验|界面|归档',
    '开发与维护': r'^ci\b|^docs\b|\bPR\b',
}


def git(*args):
    return subprocess.check_output(['git', *args], encoding='utf-8').splitlines()


def number(tag):
    return tuple(map(int, tag[1:].split('.')))


def previous_version(version):
    if not re.fullmatch(STABLE, version):
        raise ValueError('只接受正式版本号，例如 v0.0.37')
    tags = [t for t in git('tag', '--list') if re.fullmatch(STABLE, t)]
    if version in tags:
        raise ValueError('该版本已有标签')
    if not tags:
        raise ValueError('找不到上一正式版，请先获取标签')
    previous = max(tags, key=number)
    if number(version) < number(previous):
        raise ValueError(f'版本必须高于 {previous}')
    if previous not in git('tag', '--merged', MAIN):
        raise ValueError(f'主线历史中找不到 {previous}，请先更新主线和标签')
    return previous


def draft(version, subjects):
    groups = {name: [] for name in (*GROUPS, '其他')}
    for subject in subjects:
        match = re.fullmatch(r'(.+) \(#([0-9]+)\)', subject)
        if not match:
            continue
        title, pr = match.groups()
        group = next((k for k, pattern in GROUPS.items() if re.search(pattern, title, re.I)), '其他')
        title = re.sub(r'^[a-z]+(?:\([^)]*\))?!?:\s*', '', title)
        # 标题中还可能有任务卡号或其他分支的 PR 号，只保留合并时的尾号。
        title = re.sub(r'[（(]?[#＃][0-9]+[）)]?', '', title).strip()
        groups[group].append(f'{title}（#{pr}）')
    rows = [f'- {name}：' + '；'.join(items) for name, items in groups.items() if items]
    if not rows:
        raise ValueError('上一正式版之后找不到已合入的 PR')
    return f'## {version}\n\n' + '\n'.join(rows) + '\n\n感谢参与开发、测试和反馈问题的贡献者。\n\n'


def prepare(version, root, write=False):
    previous = previous_version(version)
    subjects = git('log', '--first-parent', '--reverse', '--format=%s', f'refs/tags/{previous}..{MAIN}')
    notes = draft(version, subjects)
    files = {name: (root / name).read_bytes() for name in (CONFIG, STABLE_TAGS, 'README.md', 'CHANGELOG.md')}
    texts = {name: data.decode('utf-8').replace('\r\n', '\n') for name, data in files.items()}

    def replace(name, old, new):
        if texts[name].count(old) != 1:
            raise ValueError(f'{name} 格式已变，未写入任何文件')
        texts[name] = texts[name].replace(old, new)

    if len(re.findall(r'(?m)^VERSION\s*=', texts[CONFIG])) != 1:
        raise ValueError(f'{CONFIG} 应只有一个版本号')
    replace(CONFIG, f"\nVERSION = '{previous}'\n", f"\nVERSION = '{version}'\n")
    tags = texts[STABLE_TAGS].splitlines()[1:]
    if not tags or tags[-1] != previous or not all(re.fullmatch(STABLE, tag) for tag in tags):
        raise ValueError(f'{STABLE_TAGS} 的正式版名单与 {previous} 不符')
    texts[STABLE_TAGS] = texts[STABLE_TAGS].rstrip('\n') + f'\n{version}\n'
    releases = 'https://github.com/Xicheng-Z/ok-sp/releases'
    for old in (
        f'  <img alt="{previous} 正式版" src="https://img.shields.io/badge/stable-{previous}-238636">\n',
        f'### OK-SP {previous} 正式版\n',
        f'[下载 Windows x64 便携包]({releases}/download/{previous}/ok-sp-win32-Windows-full-{previous}.zip)',
        f'[安装包与更新说明]({releases}/tag/{previous})',
    ):
        replace('README.md', old, old.replace(previous, version))
    header = '# 发布记录\n\n'
    if not texts['CHANGELOG.md'].startswith(f'{header}## {previous}\n') or f'## {version}\n' in texts['CHANGELOG.md']:
        raise ValueError('CHANGELOG.md 的版本标题与预期不符')
    replace('CHANGELOG.md', header, header + notes)

    if write:
        for name, text in texts.items():
            newline = '\r\n' if b'\r\n' in files[name] else '\n'
            (root / name).write_bytes(text.replace('\n', newline).encode('utf-8'))
    return f'从 {previous} 到 {version} 的更新说明草稿\n\n{notes}'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('version', help='目标正式版本号，例如 v0.0.37')
    parser.add_argument('--write', action='store_true', help='写入版本文件')
    args = parser.parse_args()
    try:
        print(prepare(args.version, Path.cwd(), args.write), end='')
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f'准备失败：{error}\n')
