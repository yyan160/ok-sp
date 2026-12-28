"""容器内的测试入口：每个测试文件一个进程并行执行，汇总结果和内存峰值。由 run.sh 调用。

用法：suite.py [-j N] [plain|ok|both] [tests.test_x ...]，不写模块名则跑 tests/ 下全部 test_*.py。
任一模块失败、超时或因内存超限被结束时返回 1。
"""
import argparse
import concurrent.futures
import os
import pathlib
import re
import signal
import subprocess
import tempfile
import time

PYTHON = {'plain': '/venv/bin/python', 'ok': '/venv-ok/bin/python'}
TIMEOUT = 600
# 单独占用超过 1GB 的文件，逐个执行，不与其他文件并行。
HEAVY = {'tests.test_launcher', 'tests.test_offline_replay', 'tests.test_vine_redeal'}
# 部分用例会替换 sys.modules；NumPy/OpenCV 的扩展每个进程只能加载一次，所以先导入。
NO_SUMMARY = 'no-summary'  # 进程正常退出但没有 unittest 汇总，说明用例没有跑完
BOOT = ("import sys, numpy, cv2, unittest; sys.argv[0] = 'python -m unittest'; "
        "unittest.main(module=None)")


def counts(output):
    """返回（执行数，跳过数）。取最后一处汇总，避免被用例自己打印的文字干扰；没有汇总时执行数为 None。"""
    summary = re.findall(r'^Ran (\d+) tests? in .*\n+(OK|FAILED|NO TESTS RAN)(?: \((.*)\))?\s*$', output, re.M)
    if not summary:
        return None, 0
    ran, _, detail = summary[-1]
    skipped = re.search(r'skipped=(\d+)', detail)
    return int(ran), int(skipped[1]) if skipped else 0


def judge(code, output):
    """返回（结果码，执行数，跳过数）；结果码为 0 才算通过。退出码为 0 但没有汇总时，用例没有跑完。"""
    ran, skipped = counts(output)
    return NO_SUMMARY if code == 0 and ran is None else code, ran or 0, skipped


def run(env, module):
    started = time.monotonic()
    with tempfile.TemporaryFile('w+', encoding='utf-8', errors='replace') as log:
        process = subprocess.Popen(['timeout', '-k', '10', str(TIMEOUT), PYTHON[env], '-c', BOOT, module],
                                   stdout=log, stderr=subprocess.STDOUT)
        _, status, usage = os.wait4(process.pid, 0)
        code = process.returncode = os.waitstatus_to_exitcode(status)
        log.seek(0)
        output = log.read()
    code, ran, skipped = judge(code, output)
    return {'env': env, 'module': module, 'code': code, 'output': output,
            'ran': ran, 'skipped': skipped,
            'seconds': time.monotonic() - started, 'mb': usage.ru_maxrss // 1024}


def batches(envs, modules):
    """分批：同一批内并行，批与批之间依次执行。

    两套环境共用同一目录树，部分用例在 tests/ 下建固定名称的临时目录，所以跑完一套再跑另一套。
    """
    groups = []
    for env in envs:
        groups.append([(env, module) for module in modules if module not in HEAVY])
        groups += [[(env, module)] for module in modules if module in HEAVY]
    return [group for group in groups if group]


def reason(result):
    if result['code'] in (-9, 137):  # timeout -k 强制结束时同为 137
        return '被强制结束，通常是内存超限（或超时后未退出）；可单独运行该文件，或调高 OKSP_TEST_MEMORY'
    if result['code'] == 124:
        return f'超过 {TIMEOUT} 秒'
    if result['code'] == NO_SUMMARY:
        return '进程提前退出，没有测试汇总'
    if result['code'] == 5:
        return '没有执行任何用例'
    return f"退出码 {result['code']}"


def main():
    # Ctrl-C 或停止容器时立即退出；本进程结束后容器随之停止。
    for stop in (signal.SIGINT, signal.SIGTERM):
        signal.signal(stop, lambda *_: os._exit(130))
    parser = argparse.ArgumentParser(description='每个测试文件一个进程并行执行，并汇总内存峰值')
    parser.add_argument('-j', type=int, default=4, dest='jobs', help='并行进程数')
    parser.add_argument('targets', nargs='*', metavar='plain|ok|both|tests.test_x',
                        help='先写环境（省略为 both），再写测试模块（省略为全部）')
    options = parser.parse_args()
    envs, modules = ['plain', 'ok'], options.targets
    if modules and modules[0] in ('plain', 'ok', 'both'):
        envs = envs if modules[0] == 'both' else [modules[0]]
        modules = modules[1:]
    modules = modules or ['tests.' + path.stem for path in sorted(pathlib.Path('tests').glob('test_*.py'))]
    started = time.monotonic()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max(1, options.jobs)) as pool:
        for group in batches(envs, modules):
            results += pool.map(lambda pair: run(*pair), group)

    failed = [r for r in results if r['code']]
    for result in failed:
        print(f"=== 失败 [{result['env']}] {result['module']}：{reason(result)}\n{result['output'][-8000:]}")
    for env in envs:
        rows = [r for r in results if r['env'] == env]
        print(f"[{env}] {len(rows)} 个文件，{sum(r['ran'] for r in rows)} 项，"
              f"跳过 {sum(r['skipped'] for r in rows)}，失败文件 {sum(bool(r['code']) for r in rows)}")
    top = sorted(results, key=lambda r: -r['mb'])[:5]
    print('内存最高：' + '，'.join(f"{r['module'][6:]}[{r['env']}] {r['mb']}MB" for r in top)
          + f'；用时 {time.monotonic() - started:.0f} 秒')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
