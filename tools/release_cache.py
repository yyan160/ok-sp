"""只复用 PyAppify 的启动器、打包工具和下载文件。"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


RELEASE = 'src-tauri/target/release'
FILES = ('package.json', 'pnpm-lock.yaml', 'pnpm-workspace.yaml',
         f'{RELEASE}/ok-sp.exe', f'{RELEASE}/pyappify-builder.exe')


def inventory(folder):
    result = {}
    for path in folder.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError('缓存中有链接')
        if path.is_file():
            with path.open('rb') as stream:
                result[path.relative_to(folder).as_posix()] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return result


def save(cache, build, nsis):
    # 上游在 data 留下安装包的内容，target 还包含上次打包的中间文件。
    staging = cache.with_name('new-release-cache')
    files = staging / 'files'
    target = files / 'p'
    shutil.copytree(build / 'src-tauri', target / 'src-tauri', ignore=shutil.ignore_patterns('data', 'target'))
    (target / RELEASE).mkdir(parents=True)
    for name in FILES:
        shutil.copyfile(build / name, target / name)
    shutil.copytree(build / 'dist', target / 'dist')
    shutil.copytree(build / 'cache/pip', target / 'cache/pip')
    if nsis:
        shutil.copytree(nsis, files / 'NSIS')
    (staging / 'sha256.json').write_text(json.dumps(inventory(files)), encoding='utf-8')
    staging.rename(cache)


def restore(cache, build, nsis):
    files = cache / 'files'
    source = files / 'p'
    recorded = json.loads((cache / 'sha256.json').read_text(encoding='utf-8'))
    if not all((source / name).is_file() for name in FILES) or inventory(files) != recorded:
        raise ValueError('缓存文件与清单不一致')
    # 启动器存在时上游跳过编译和 pnpm 安装，正式版仍要用 pnpm 打两个安装包。
    source.rename(build)
    try:
        if nsis:
            if not shutil.which('pnpm'):
                subprocess.run(['npm.cmd', 'install', '-g', 'pnpm'], check=True)
            subprocess.run(['pnpm.cmd', 'install', '--frozen-lockfile'], cwd=build, check=True)
            nsis.parent.mkdir(parents=True, exist_ok=True)
            # 用户目录和构建目录可能位于不同的盘。
            with TemporaryDirectory(dir=nsis.parent) as tmp:
                staged = Path(tmp) / 'NSIS'
                shutil.copytree(files / 'NSIS', staged)
                staged.rename(nsis)
    except (OSError, subprocess.CalledProcessError):
        build.rename(source)
        raise


def main(action):
    temp = Path(os.environ['RUNNER_TEMP'])
    nsis = Path(os.environ['LOCALAPPDATA']) / 'tauri/NSIS' if os.environ['RELEASE_CHANNEL'] == 'stable' else None
    try:
        action(temp / 'release-cache', temp / 'p', nsis)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        message = '缓存不可用，重新构建' if action is restore else '未能保存缓存'
        print(f'{message}：{error}')


if __name__ == '__main__':
    main(restore if sys.argv[1] == 'restore' else save)
