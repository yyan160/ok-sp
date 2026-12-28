"""#67 连接自检：逐类判定、建议、脱敏摘要、只读探测和离屏界面。"""
from dataclasses import replace
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import connection_check as cc
from src.config import GAME_CLASS, GAME_EXE

HWND, PID, OWN = 987654321, 24681357, 13572468
TITLE = 'SilverPalace '
SECRET_PATH = 'C:\\Users\\张三的账号\\Games\\' + GAME_EXE
SECRETS = ('张三', 'Users', SECRET_PATH, str(HWND), str(PID), str(OWN), '20240613UID', 'UID')
GOOD = cc.Templates(5, 0, 0, 'ok', True)


def good(**changes):
    base = cc.Snapshot(windows_build=22631, process_count=1, candidates=1, minimized=False, covered=0,
                       game_level=0x3000, helper_level=0x3000, client=(1920, 1080), scale=1.25,
                       wgc='available', capture='ok', capture_method='WGC', frame=(1920, 1080), templates=GOOD,
                       bound='same')
    return replace(base, **changes)


def status(snapshot):
    return {item.key: item.status for item in cc.evaluate(snapshot).items}


class EvaluateTest(unittest.TestCase):
    CASES = {
        'not_found': (dict(candidates=0, process_count=0), 'window', '未找到游戏窗口'),
        'process_no_window': (dict(candidates=0, process_count=1), 'window', '没有可见的游戏窗口'),
        'multiple': (dict(candidates=2), 'window', '2 个候选'),
        'minimized': (dict(minimized=True, client=None, covered=None), 'state', '已最小化'),
        'occluded': (dict(covered=2), 'state', '遮挡'),
        'integrity': (dict(game_level=0x3000, helper_level=0x2000), 'level', '高于助手'),
        'client_size': (dict(client=(1600, 1000), frame=(1600, 1000)), 'client', '不是 16:9'),
        'client_small': (dict(client=(1024, 576), frame=(1024, 576)), 'client', '过小'),
        'wgc': (dict(wgc='unavailable'), 'wgc', '不启用 WGC'),
        'capture_empty': (dict(capture='empty', frame=None), 'capture', '没有收到画面'),
        'capture_error': (dict(capture='error', frame=None), 'capture', '截图出错'),
        'capture_error_sized': (dict(capture='error'), 'capture', '截图出错'),
        'capture_not_wgc': (dict(capture_method='BitBlt'), 'capture', '未用 WGC 取帧'),
        'capture_other_window': (dict(bound='different'), 'capture', '未确认绑定，请重新连接'),
        'frame_mismatch': (dict(frame=(2400, 1350)), 'match', '截图 2400×1350'),
        'templates_missing': (dict(templates=cc.Templates(5, 3, 0, 'ok', True)), 'templates', '缺少 3 张'),
        'templates_changed': (dict(templates=cc.Templates(5, 0, 2, 'ok', True)), 'templates', '2 张内容'),
        'manifest_missing': (dict(templates=cc.Templates(manifest='missing')), 'templates', '缺少模板清单'),
        'manifest_bad': (dict(templates=cc.Templates(manifest='unreadable')), 'templates', '无法读取'),
        'unaudited': (dict(templates=cc.Templates(5, 0, 0, 'ok', False)), 'templates', '审核版本不符'),
    }

    def test_all_pass(self):
        report = cc.evaluate(good())
        self.assertEqual(report.failures, ())
        self.assertEqual(report.overall, '全部通过')
        self.assertEqual(status(good())['scale'], cc.INFO)
        self.assertIn('1920×1080，宽高比 1.778', cc.summary(report))
        self.assertIn('显示缩放 125%', cc.summary(report))

    def test_each_category_fails_only_its_item_with_suggestion(self):
        for name, (changes, key, text) in self.CASES.items():
            with self.subTest(name):
                report = cc.evaluate(good(**changes))
                failed = {item.key: item for item in report.failures}
                self.assertIn(key, failed)
                self.assertIn(text, failed[key].detail)
                for item in report.failures:
                    self.assertTrue(item.suggestion.strip(), item)
                    self.assertIn('建议：' + item.suggestion, cc.details(report))
                    self.assertNotIn(item.suggestion, cc.summary(report))

    def test_window_prerequisite_leaves_dependent_items_unchecked(self):
        for count in (0, 2, None):
            with self.subTest(count=count):
                result = status(good(candidates=count))
                for key in ('state', 'level', 'client', 'capture', 'match'):
                    self.assertEqual(result[key], cc.UNCHECKED, key)
                self.assertEqual(result['window'], cc.FAIL if count is not None else cc.UNCHECKED)

    def test_unknown_or_unchecked_items_are_not_faults(self):
        result = status(cc.Snapshot())
        self.assertNotIn(cc.FAIL, result.values())
        self.assertEqual(set(result.values()), {cc.UNCHECKED, cc.UNKNOWN})
        result = status(good(game_level=None, wgc='unknown', scale=None, windows_build=None,
                             capture=None, frame=None, templates=None))
        self.assertEqual(result['level'], cc.UNKNOWN)
        self.assertEqual(result['wgc'], cc.UNKNOWN)
        self.assertEqual(result['scale'], cc.UNKNOWN)
        self.assertEqual(result['capture'], cc.UNCHECKED)
        self.assertEqual(result['match'], cc.UNCHECKED)
        self.assertEqual(result['templates'], cc.UNCHECKED)
        self.assertEqual(cc.evaluate(good(capture=None)).overall, '未发现异常，部分项目未检查或未知')
        self.assertEqual(status(good(failed=frozenset({'window'}), candidates=None))['window'], cc.UNKNOWN)

    def test_scaling_and_windows_version_alone_never_fail(self):
        for scale in (1.0, 1.25, 1.5, 1.75, 2.0, 3.0):
            for build in (17763, 19041, 22000, 26100):
                with self.subTest(scale=scale, build=build):
                    self.assertEqual(cc.evaluate(good(scale=scale, windows_build=build)).failures, ())
        # 帧与客户区按缩放倍数不同也只报尺寸不一致，并列出缩放供参考，不把缩放说成原因。
        item = {i.key: i for i in cc.evaluate(good(scale=1.5, frame=(2880, 1620))).items}['match']
        self.assertEqual(item.status, cc.FAIL)
        self.assertIn('显示缩放 150%', item.detail)
        self.assertNotIn('缩放导致', item.suggestion)

    def test_helper_above_game_is_fine(self):
        self.assertEqual(status(good(game_level=0x2000, helper_level=0x3000))['level'], cc.PASS)


class FakeApi:
    """模拟只读查询；窗口标题和路径故意带 UID 和用户名。"""

    # 抽查点命中的窗口：游戏子窗口、他人置顶窗、他人普通窗、助手自身窗口（含子控件）。
    CHILD, TOPMOST, PLAIN, MINE, MINE_CHILD = 4444, 4242, 4343, 0x7777, 0x7778
    ROOTS = {CHILD: HWND, MINE_CHILD: MINE}
    PIDS = {HWND: PID, TOPMOST: 5555, PLAIN: 5556}

    def __init__(self, rows=None, *, iconic=False, cover=0, game=0x2000, own=0x3000, wgc=True,
                 size=(1920, 1080), raise_on=(), hits=None):
        self.rows = rows if rows is not None else [(HWND, TITLE, GAME_EXE, SECRET_PATH),
                                                   (11, 'QQ 20240613UID', 'QQ.exe', 'C:\\Users\\张三\\QQ.exe')]
        self.iconic, self.cover, self.game, self.own, self.wgc_value, self.size = iconic, cover, game, own, wgc, size
        self.raise_on = set(raise_on)
        self.calls = []
        self.points = 0
        self.hits = list(hits) if hits is not None else [self.TOPMOST] * cover

    def _call(self, name):
        self.calls.append(name)
        if name in self.raise_on:
            raise OSError(f'拒绝访问 {SECRET_PATH} {TITLE} UID 20240613UID')

    def windows(self):
        self._call('windows')
        return list(self.rows)

    def class_name(self, hwnd):
        if hwnd == 12:
            raise OSError('窗口已关闭')
        return GAME_CLASS if hwnd != 11 else 'Qt'

    def processes(self):
        self._call('processes')
        return sum(1 for row in self.rows if row[2] == GAME_EXE)

    def is_iconic(self, hwnd):
        self._call('is_iconic')
        return self.iconic

    def client_size(self, hwnd):
        self._call('client_size')
        return self.size

    def client_to_screen(self, hwnd, point):
        return point[0] + 100, point[1] + 50

    def window_from_point(self, point):
        self._call('window_from_point')
        self.points += 1
        return self.hits[self.points - 1] if self.points <= len(self.hits) else HWND

    def root(self, hwnd):
        self._call('root')
        return self.ROOTS.get(hwnd, hwnd)

    def topmost(self, hwnd):
        self._call('topmost')
        return hwnd == self.TOPMOST

    def pid(self, hwnd):
        # 其他句柄视为助手自身的窗口（等待窗口、自检对话框）。
        return self.PIDS.get(hwnd, OWN)

    def own_pid(self):
        return OWN

    def integrity(self, pid):
        self._call('integrity')
        return self.game if pid == PID else self.own

    def scale(self, hwnd):
        self._call('scale')
        return 1.5

    def wgc(self):
        self._call('wgc')
        return self.wgc_value

    def build(self):
        return 22631


def run(api, **kwargs):
    kwargs.setdefault('templates', lambda: GOOD)
    report = cc.evaluate(cc.collect(api, **kwargs))
    return report, {item.key: item.status for item in report.items}


class CollectTest(unittest.TestCase):
    def test_probes_map_to_categories(self):
        frame = lambda: ('ok', 'WindowsGraphicsCaptureMethod', (1920, 1080), HWND)
        self.assertEqual(run(FakeApi(), frame_probe=frame)[0].failures, ())
        self.assertEqual(run(FakeApi(rows=[]))[1]['window'], cc.FAIL)
        two = FakeApi()
        two.rows.append((HWND + 1, 'SilverPalace', GAME_EXE, SECRET_PATH))
        self.assertIn('2 个候选', run(two)[0].items[0].detail)
        report, result = run(FakeApi(iconic=True))
        self.assertEqual((result['state'], result['client']), (cc.FAIL, cc.UNCHECKED))
        self.assertEqual(run(FakeApi(cover=1))[1]['state'], cc.FAIL)
        self.assertEqual(run(FakeApi(game=0x4000, own=0x3000))[1]['level'], cc.FAIL)
        self.assertEqual(run(FakeApi(wgc=False))[1]['wgc'], cc.FAIL)
        self.assertEqual(run(FakeApi(size=(1600, 1000)))[1]['client'], cc.FAIL)
        self.assertEqual(run(FakeApi(), frame_probe=lambda: ('ok', 'WindowsGraphicsCaptureMethod', (1280, 720), HWND))[1]['match'],
                         cc.FAIL)
        self.assertEqual(run(FakeApi(), frame_probe=lambda: ('empty', None, None))[1]['capture'], cc.FAIL)
        self.assertEqual(run(FakeApi(), frame_probe=lambda: 1 / 0)[1]['capture'], cc.FAIL)
        self.assertEqual(run(FakeApi(), frame_probe=lambda: ('ok',))[1]['capture'], cc.FAIL)
        self.assertEqual(run(FakeApi())[1]['capture'], cc.UNCHECKED)

    def test_occlusion_ignores_own_windows_and_only_fails_on_topmost(self):
        api = FakeApi
        # 助手自身的等待窗口或自检对话框盖在游戏上：不算遮挡（审查复现 1）。
        report, result = run(FakeApi(hits=[api.MINE, api.MINE_CHILD]))
        self.assertEqual(result['state'], cc.PASS)
        self.assertIn('2 个为助手自身窗口', report.items[1].detail)
        self.assertEqual(run(FakeApi(hits=[api.CHILD]))[1]['state'], cc.PASS)
        # 他人非置顶窗口在前：只作参考，任务开始时会请求游戏切到前台。
        report, result = run(FakeApi(hits=[api.PLAIN, api.MINE]))
        self.assertEqual(result['state'], cc.INFO)
        self.assertEqual(report.failures, ())
        self.assertIn('1 个在其他窗口之下', report.items[1].detail)
        # 他人置顶窗口：异常并给出建议。
        report, result = run(FakeApi(hits=[api.TOPMOST, api.PLAIN, api.MINE]))
        item = report.items[1]
        self.assertEqual(item.status, cc.FAIL)
        self.assertIn('1 个被其他程序的置顶窗口遮挡', item.detail)
        self.assertIn('置顶', item.suggestion)
        # 命中为空（可能在屏幕外）：参考并提示移回屏幕内，不判异常。
        report, result = run(FakeApi(hits=[0]))
        self.assertEqual(result['state'], cc.INFO)
        self.assertIn('屏幕', report.items[1].suggestion)

    def test_unreadable_game_level_with_unelevated_helper_is_suspect(self):
        api = FakeApi(own=0x2000)
        api.raise_on.add('game_integrity')
        original = api.integrity

        def integrity(pid):
            if pid == PID:
                raise OSError('拒绝访问')
            return original(pid)
        api.integrity = integrity
        report, result = run(api)
        item = report.items[2]
        self.assertEqual(item.status, cc.SUSPECT)
        self.assertIn('以管理员身份运行', item.suggestion)
        self.assertNotIn('未发现异常', report.overall)
        self.assertIn('1 项可能异常', report.overall)
        self.assertIn('建议：', cc.details(report))
        # 助手已是高完整性：读不到游戏级别只是未知。
        api.own = 0x3000
        self.assertEqual(run(api)[1]['level'], cc.UNKNOWN)

    def test_wgc_disabled_by_ok_is_a_fault(self):
        # OK 对假值（含 19041 以下返回的 None）一律不启用 WGC，实时任务要求 WGC。
        for value in (None, False):
            report, result = run(FakeApi(wgc=value))
            self.assertEqual(result['wgc'], cc.FAIL)
            self.assertIn('实时自动任务不可用', report.items[5].detail)
        self.assertEqual(run(FakeApi(raise_on={'wgc'}))[1]['wgc'], cc.UNKNOWN)

    def test_one_unreadable_window_does_not_hide_the_game(self):
        api = FakeApi()
        api.rows.insert(0, (12, 'SilverPalace', GAME_EXE, SECRET_PATH))
        self.assertEqual(run(api)[1]['window'], cc.PASS)

    def test_frame_must_come_from_the_enumerated_window(self):
        wgc = 'WindowsGraphicsCaptureMethod'
        # 重连：帧来自旧窗口 A，枚举到的唯一窗口是 B，尺寸相同（维护者复现）。
        report, result = run(FakeApi(), frame_probe=lambda: ('ok', wgc, (1920, 1080), HWND + 7))
        items = {item.key: item for item in report.items}
        self.assertEqual(result['capture'], cc.FAIL)
        self.assertIn('未确认绑定，请重新连接', items['capture'].detail)
        self.assertEqual(result['match'], cc.UNCHECKED)
        self.assertIn('未确认绑定，请重新连接', items['match'].detail)
        self.assertNotEqual(report.overall, '全部通过')
        # 同一窗口：照常通过。
        self.assertEqual(run(FakeApi(), frame_probe=lambda: ('ok', wgc, (1920, 1080), HWND))[0].overall, '全部通过')
        # 身份读不到：不判尺寸一致，结论不是全部通过。
        for probe in (lambda: ('ok', wgc, (1920, 1080), None), lambda: ('ok', wgc, (1920, 1080))):
            report, result = run(FakeApi(), frame_probe=probe)
            self.assertEqual((result['capture'], result['match']), (cc.SUSPECT, cc.UNCHECKED))
            self.assertIn('未确认绑定，请重新连接', report.items[6].detail)
            self.assertNotIn('未发现异常', report.overall)
        # 窗口身份只在本地比较，不进入快照和摘要。
        snapshot = cc.collect(FakeApi(), frame_probe=lambda: ('ok', wgc, (1920, 1080), HWND + 7), templates=lambda: GOOD)
        self.assertNotIn(str(HWND + 7), repr(snapshot) + cc.summary(cc.evaluate(snapshot)))

    def test_non_wgc_frame_is_never_all_pass(self):
        for name in ('BitBltCaptureMethod', 'ForegroundBitBltCaptureMethod', 'DesktopDuplicationCaptureMethod'):
            report, result = run(FakeApi(), frame_probe=lambda: ('ok', name, (1920, 1080), HWND))
            self.assertEqual(result['capture'], cc.FAIL)
            self.assertIn('实时任务不可用', report.items[6].detail)
            self.assertTrue(report.items[6].suggestion)
            self.assertNotEqual(report.overall, '全部通过')
            self.assertEqual(result['match'], cc.PASS)  # 尺寸仍可比较
        report, result = run(FakeApi(), frame_probe=lambda: ('ok', 'WindowsGraphicsCaptureHDRMethod', (1920, 1080), HWND))
        self.assertEqual(result['capture'], cc.PASS)
        report, result = run(FakeApi(), frame_probe=lambda: ('ok', 'SomethingElse', (1920, 1080), HWND))
        self.assertEqual(result['capture'], cc.SUSPECT)

    def test_probe_errors_become_unknown_without_text(self):
        api = FakeApi(raise_on={'windows', 'wgc', 'integrity'})
        report, result = run(api, templates=lambda: 1 / 0)
        self.assertEqual((result['window'], result['wgc'], result['templates']), (cc.UNKNOWN, cc.UNKNOWN, cc.UNKNOWN))
        api = FakeApi(raise_on={'integrity', 'is_iconic'})
        report, result = run(api)
        self.assertEqual((result['level'], result['state']), (cc.UNKNOWN, cc.UNKNOWN))
        self.assertEqual(report.failures, ())

    def test_summary_and_details_are_redacted(self):
        scenarios = [dict(), dict(raise_on={'windows'}), dict(raise_on={'integrity', 'scale', 'wgc'}),
                     dict(cover=5), dict(iconic=True)]
        for kwargs in scenarios:
            for frame in (None, lambda: ('ok', SECRET_PATH, (1921, 1080), HWND + 1), lambda: (_ for _ in ()).throw(
                    RuntimeError(SECRET_PATH))):
                with self.subTest(kwargs=kwargs, frame=bool(frame)):
                    report = cc.evaluate(cc.collect(FakeApi(**kwargs), frame_probe=frame,
                                                    templates=lambda: GOOD))
                    for text in (cc.summary(report), cc.details(report)):
                        for secret in SECRETS:
                            self.assertNotIn(secret, text)
                        self.assertNotIn('\\', text)
                        self.assertIsNone(re.search(r'\d{6,}', text))
                        self.assertNotIn('SilverPalace', text)
        snapshot = cc.collect(FakeApi(), templates=lambda: GOOD)
        self.assertNotIn(str(HWND), repr(snapshot))
        self.assertNotIn('张三', repr(snapshot))

    def test_template_check_reports_counts_only(self):
        result = cc.check_templates()
        self.assertEqual((result.manifest, result.missing, result.mismatched, result.audited), ('ok', 0, 0, True))
        expected = sum(1 for row in cc.TEMPLATE_MANIFEST.read_bytes().splitlines() if row.strip())
        self.assertEqual(result.expected, expected)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp) / 'templates'
            folder.mkdir()
            names = [f'sp_auto_x{i}_1920x1080_1_1.png' for i in range(3)]
            for name in names:
                (folder / name).write_bytes(name.encode())
            manifest = Path(tmp) / 'templates.sha256'
            rows = [f'{hashlib.sha256(n.encode()).hexdigest()}  {n}' for n in names]
            manifest.write_text('\n'.join(rows) + '\n', encoding='ascii')
            digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
            self.assertEqual(cc.check_templates(folder, manifest, digest), cc.Templates(3, 0, 0, 'ok', True))
            # 重复文件和同名模板的不同坐标都不能算作新模板。
            for extra in (rows[0], rows[0].replace('_1_1.png', '_2_2.png')):
                invalid = Path(tmp) / 'duplicate.sha256'
                invalid.write_text('\n'.join([*rows, extra]), encoding='ascii')
                self.assertEqual(cc.check_templates(folder, invalid, digest).manifest, 'unreadable')
            (folder / names[0]).unlink()
            (folder / names[1]).write_bytes(b'changed')
            result = cc.check_templates(folder, manifest, digest)
            self.assertEqual((result.missing, result.mismatched), (1, 1))
            self.assertIs(cc.check_templates(folder, manifest, '0' * 64).audited, False)
            (folder / 'my_crop.png').write_bytes(b'x')
            result = cc.check_templates(folder, manifest, digest)
            self.assertEqual(result.extra, 1)
            self.assertIn('另有 1 个清单外文件', cc.summary(cc.evaluate(good(templates=cc.Templates(3, extra=1)))))
            self.assertEqual(status(good(templates=cc.Templates(3, extra=1)))['templates'], cc.PASS)
            bad = Path(tmp) / 'bad.sha256'
            bad.write_text(f'{"0" * 64}  ../outside.png\n', encoding='ascii')
            self.assertEqual(cc.check_templates(folder, bad, None).manifest, 'unreadable')
            manifest.write_text('not a manifest', encoding='ascii')
            self.assertEqual(cc.check_templates(folder, manifest, digest).manifest, 'unreadable')
            self.assertEqual(cc.check_templates(folder, Path(tmp) / 'none', digest).manifest, 'missing')
            text = cc.summary(cc.evaluate(good(templates=result)))
            self.assertNotIn(tmp, text)
            self.assertNotIn('sp_auto_', text)


FORBIDDEN = ('SetForegroundWindow', 'BringWindowToTop', 'SetActiveWindow', 'SetFocus', 'ShowWindow',
             'SetWindowPos', 'MoveWindow', 'PostMessage', 'SendMessage', 'SendInput', 'keybd_event',
             'mouse_event', 'SetCursorPos', 'resize_window', 'show_title_bar', 'bind', 'refresh_binding',
             'LiveInput', 'ShellExecute', 'Popen', 'request_start', 'kill')
READ_ONLY = {'find_all_visible_windows', 'GetClassName', 'process_iter', 'IsIconic', 'GetClientRect',
             'ClientToScreen', 'WindowFromPoint', 'GetWindowThreadProcessId', 'integrity',
             'get_window_bounds', 'windows_graphics_available', 'getpid', 'GetAncestor', 'GetWindowLong'}


class ReadOnlyTest(unittest.TestCase):
    def test_platform_calls_are_read_only(self):
        """把 pywin32、psutil、OK 和 estate_live 换成记录器，走真实的 windows_api 组装。"""
        spy = Mock()
        spy.win32_window.find_all_visible_windows.return_value = [(HWND, TITLE, GAME_EXE, SECRET_PATH)]
        spy.win32_window.get_window_bounds.return_value = (0, 0, 1936, 1119, 1920, 1080, 1.25)
        spy.win32_window.windows_graphics_available.return_value = True
        spy.win32_window.WINDOWS_BUILD_NUMBER = 22631
        spy.win32gui.GetClassName.return_value = GAME_CLASS
        spy.win32gui.IsIconic.return_value = 0
        spy.win32gui.GetClientRect.return_value = (0, 0, 1920, 1080)
        spy.win32gui.ClientToScreen.side_effect = lambda hwnd, p: (p[0] + 8, p[1] + 31)
        # 第 1 个抽查点命中助手自身对话框的子控件，第 2 个命中他人非置顶窗口。
        spy.win32gui.WindowFromPoint.side_effect = [0x7778, 0x4343] + [HWND] * 3
        spy.win32gui.GetAncestor.side_effect = lambda hwnd, flag: {0x7778: 0x7777}.get(hwnd, hwnd)
        spy.win32gui.GetWindowLong.return_value = 0
        spy.win32process.GetWindowThreadProcessId.side_effect = lambda hwnd: (
            1, os.getpid() if hwnd == 0x7777 else PID if hwnd == HWND else 5556)
        spy.psutil.process_iter.return_value = [SimpleNamespace(info={'name': GAME_EXE})]
        spy.estate_live.integrity.return_value = 0x3000
        selected = object()
        spy.estate_live._selected = selected
        ok_util = SimpleNamespace(win32_window=spy.win32_window)
        win32con = SimpleNamespace(GA_ROOT=2, GWL_EXSTYLE=-20, WS_EX_TOPMOST=8)
        modules = {'psutil': spy.psutil, 'win32gui': spy.win32gui, 'win32process': spy.win32process,
                   'win32con': win32con,
                   'ok': SimpleNamespace(util=ok_util), 'ok.util': ok_util, 'ok.util.win32_window': spy.win32_window,
                   'src.estate_live': spy.estate_live}
        with patch.dict(sys.modules, modules):
            report, body, brief = cc.run_check()
        self.assertEqual(report.failures, ())
        names = {name.split('.')[-1] for name, _, _ in spy.mock_calls if name}
        self.assertTrue(names, spy.mock_calls)
        self.assertLessEqual(names, READ_ONLY)
        for name in FORBIDDEN:
            self.assertNotIn(name, names)
        self.assertIs(spy.estate_live._selected, selected)
        self.assertEqual(spy.win32gui.WindowFromPoint.call_count, len(cc.SAMPLE_POINTS))
        self.assertIn('显示缩放 125%', brief)
        self.assertIn('1 个在其他窗口之下', brief)
        self.assertIn('1 个为助手自身窗口', brief)
        spy.win32gui.GetAncestor.assert_any_call(0x7778, 2)
        spy.win32gui.GetWindowLong.assert_called_once_with(0x4343, -20)

    def test_module_source_has_no_input_or_window_changes(self):
        text = Path(cc.__file__).read_text(encoding='utf-8')
        for name in FORBIDDEN + ('pynput', 'pydirectinput', 'runas', 'ShellExecute'):
            self.assertNotIn(name, text)

    @unittest.skipUnless(sys.platform == 'win32', '需要 Windows：真实 pywin32 查询')
    def test_windows_real_queries_send_no_input(self):
        from src import estate_live as live
        import win32api
        import win32gui
        spies = {}
        with patch.object(live, '_selected', None):
            with patch.object(win32gui, 'SetForegroundWindow') as fg, patch.object(win32gui, 'ShowWindow') as show, \
                    patch.object(win32gui, 'SetWindowPos') as pos, patch.object(win32api, 'keybd_event') as key, \
                    patch.object(win32api, 'mouse_event') as mouse, patch.object(win32api, 'SetCursorPos') as cursor:
                spies = dict(fg=fg, show=show, pos=pos, key=key, mouse=mouse, cursor=cursor)
                report, body, brief = cc.run_check()
            self.assertIsNone(live._selected)
        for name, spy in spies.items():
            spy.assert_not_called()
        self.assertTrue(brief.startswith('ok-sp '))


@unittest.skipUnless(importlib.util.find_spec('PySide6'), '离屏界面测试需要 PySide6')
class DialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_rerun_and_copy_summary(self):
        from PySide6.QtWidgets import QApplication
        runs = []

        def check():
            runs.append(1)
            snapshot = good(candidates=0, process_count=0) if len(runs) == 1 else good()
            report = cc.evaluate(snapshot)
            return report, cc.details(report), cc.summary(report)

        dialog = cc.show_dialog(None, check)
        try:
            self.assertEqual(len(runs), 1)
            self.assertIn('未找到游戏窗口', dialog.text.toPlainText())
            self.assertIn('建议：先打开白银之城', dialog.text.toPlainText())
            dialog.copy.click()
            copied = QApplication.clipboard().text()
            self.assertTrue(copied.startswith('ok-sp '))
            self.assertIn('游戏窗口：异常', copied)
            self.assertNotIn('建议', copied)
            dialog.rerun.click()
            self.assertEqual(len(runs), 2)
            self.assertIn('全部通过', dialog.text.toPlainText())
            dialog.copy.click()
            self.assertIn('游戏窗口：通过', QApplication.clipboard().text())
        finally:
            dialog.deleteLater()

    def test_check_error_shows_no_raw_text(self):
        from PySide6.QtWidgets import QApplication

        def broken():
            raise RuntimeError(SECRET_PATH)
        dialog = cc.show_dialog(None, broken)
        try:
            self.assertNotIn('张三', dialog.text.toPlainText())
            dialog.copy.click()
            self.assertNotIn('张三', QApplication.clipboard().text())
            self.assertIn('自检出错', QApplication.clipboard().text())
        finally:
            dialog.deleteLater()


@unittest.skipUnless(importlib.util.find_spec('ok') and importlib.util.find_spec('PySide6'), '需要 ok-script')
class TaskTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from src.tasks import ConnectionCheckTask as module
        cls.module = module

    @staticmethod
    def capture(hwnd=HWND, session=0, name='WindowsGraphicsCaptureMethod'):
        method = type(name, (), {})()
        if hwnd is not None:
            method.hwnd_window = SimpleNamespace(hwnd=hwnd)
        method.capture_hwnd = session
        return method

    def make_task(self, next_frame, method=None, **flags):
        executor = SimpleNamespace(method=method or self.capture(), exit_after_task=flags.get('executor', False),
                                   exit_event=SimpleNamespace(is_set=lambda: flags.get('exiting', False)))
        return SimpleNamespace(executor=executor, next_frame=next_frame, info_set=Mock(), log_info=Mock(),
                               log_warning=Mock(), exit_after_task=flags.get('task', False),
                               config={'Exit After Task': flags.get('config', False)})

    def run_task(self, next_frame, method=None, task=None):
        shown = []
        task = task or self.make_task(next_frame, method)
        self.shown = shown
        task.check_exit_policy = lambda: self.module.ConnectionCheckTask.check_exit_policy(task)
        original = cc.run_check
        with patch.object(self.module, 'run_check',
                          lambda **kw: original(FakeApi(), templates=lambda: GOOD, **kw)), \
                patch.object(self.module, 'og', SimpleNamespace(my_app=SimpleNamespace(
                    ready=SimpleNamespace(emit=lambda frame, text: shown.append((frame, text)))))):
            self.module.ConnectionCheckTask.run(task)
        self.assertEqual(len(shown), 1)
        self.assertIsNone(shown[0][0])  # 不传整帧画面
        return shown[0][1]

    def test_task_reports_frame_and_redacts_errors(self):
        import numpy as np
        text = self.run_task(lambda: np.zeros((1080, 1920, 3), np.uint8))
        self.assertIn('收到 1920×1080 画面，后端 WGC', text)
        self.assertIn('客户区与截图尺寸：一致', text)
        text = self.run_task(lambda: np.zeros((720, 1280, 3), np.uint8))
        self.assertIn('【异常】客户区与截图尺寸', text)
        text = self.run_task(Mock(side_effect=RuntimeError(SECRET_PATH)))
        self.assertIn('截图出错', text)
        self.assertNotIn('张三', text)
        self.assertIn('没有收到画面', self.run_task(lambda: None))

    def test_task_binds_frame_to_enumerated_window(self):
        import numpy as np
        frame = lambda: np.zeros((1080, 1920, 3), np.uint8)
        # 旧绑定 A 的帧 + 新枚举到的 B，尺寸相同：提示重连，不报一致。
        text = self.run_task(frame, self.capture(hwnd=HWND + 7))
        self.assertIn('未确认绑定，请重新连接', text)
        self.assertNotIn('客户区与截图尺寸：一致', text)
        self.assertNotIn('全部通过', text)
        # WGC 会话目标仍是旧窗口。
        self.assertIn('未确认绑定，请重新连接', self.run_task(frame, self.capture(session=HWND + 7)))
        # 取帧期间 OK 切换了目标。
        method = self.capture()

        def switching():
            method.hwnd_window = SimpleNamespace(hwnd=HWND + 7)
            return frame()
        self.assertIn('未确认绑定，请重新连接', self.run_task(switching, method))
        # 取帧期间从旧窗口切到本次枚举到的窗口：这一帧仍可能来自旧窗口。
        method = self.capture(hwnd=HWND + 7)

        def arriving():
            method.hwnd_window = SimpleNamespace(hwnd=HWND)
            return frame()
        self.assertIn('未确认绑定，请重新连接', self.run_task(arriving, method))
        # 身份读不到。
        text = self.run_task(frame, self.capture(hwnd=None))
        self.assertIn('未确认绑定，请重新连接', text)
        self.assertNotIn('客户区与截图尺寸：一致', text)
        # 同一窗口：一致。
        self.assertIn('客户区与截图尺寸：一致', self.run_task(frame, self.capture(session=HWND)))

    def test_task_flags_non_wgc_backend(self):
        import numpy as np
        text = self.run_task(lambda: np.zeros((1080, 1920, 3), np.uint8), self.capture(name='BitBltCaptureMethod'))
        self.assertIn('未用 WGC 取帧', text)
        self.assertNotIn('全部通过', text)

    def test_task_refuses_exit_after_task(self):
        from ok.task.exceptions import FinishedException, TaskDisabledException
        import numpy as np
        for flag in ('task', 'executor', 'config'):
            with self.subTest(flag):
                grab = Mock(return_value=np.zeros((1080, 1920, 3), np.uint8))
                task = self.make_task(grab, **{flag: True})
                with self.assertRaises(TaskDisabledException):
                    self.run_task(grab, task=task)
                grab.assert_not_called()
                task.log_warning.assert_called()
        # 取帧期间才打开「完成后退出」：完成前再查一次，不显示结果。
        task = self.make_task(None)

        def late():
            task.executor.exit_after_task = True
            return np.zeros((1080, 1920, 3), np.uint8)
        task.next_frame = late
        with self.assertRaises(TaskDisabledException):
            self.run_task(late, task=task)
        self.assertEqual(self.shown, [])
        grab = Mock()
        with self.assertRaises(FinishedException):
            self.run_task(grab, task=self.make_task(grab, exiting=True))
        grab.assert_not_called()

    def test_task_stop_and_finish_propagate(self):
        from ok.task.exceptions import FinishedException, TaskDisabledException
        for error in (TaskDisabledException, FinishedException):
            with self.subTest(error.__name__), self.assertRaises(error):
                self.run_task(Mock(side_effect=error()))

    def test_registered_only_in_read_only_diagnostics(self):
        from src.config import build_config
        entry = ['src.tasks.ConnectionCheckTask', 'ConnectionCheckTask']
        self.assertIn(entry, build_config('test.exe', diagnostics=True)['onetime_tasks'])
        self.assertNotIn(entry, build_config('test.exe')['onetime_tasks'])


if __name__ == '__main__':
    unittest.main()
