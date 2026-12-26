"""#70 离线回放：生成的短帧序列驱动真实 run_activity / vine.Player 与战斗 Player / Decision。

仅合成测试。画面用项目清单内的牌角拼合（tests.test_vine_recog._frame），模板匹配用 OK FeatureSet 替身
按画面右下角的场景编号返回命中，与 tests/test_vine_redeal.py 相同的替身层级。素材时间驱动模拟时钟。
不连接客户端、不发送输入；拟执行动作不代表实机输入或到账。
"""
import csv
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import vine
    from src.daily_flow.modules.vine_plan import Strategy
    from src.daily_flow.modules.vine_recog import card_center_x
    from tests.test_vine_redeal import BLANK, Features, H0, Scene, TABLE, text_of
    from tools import offline_replay as replay
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    replay = None

STAMP = (slice(1056, 1080), slice(1896, 1920))  # 右下角 24×24，红藤与战斗都不读取


def stamp(image, sid):
    image = image.copy()
    image[STAMP] = 40 + 20 * sid
    return image


def scene_id(frame):
    return int(round((float(frame[STAMP].mean()) - 40) / 20))


def video_backend():
    """当前 OpenCV 能否写出并读回一段 MJPG/AVI。Windows CI 的 ok-opencv-minimal 不带视频模块。"""
    if not all(callable(getattr(cv2, n, None)) for n in ('VideoCapture', 'VideoWriter', 'VideoWriter_fourcc')):
        return False
    with tempfile.TemporaryDirectory() as path:
        video = str(Path(path, 'probe.avi'))
        writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*'MJPG'), 10, (64, 64))
        try:
            if not writer.isOpened():
                return False
            for _ in range(2):
                writer.write(np.zeros((64, 64, 3), np.uint8))
        finally:
            writer.release()
        capture = cv2.VideoCapture(video)
        try:
            return bool(capture.isOpened() and capture.read()[0])
        finally:
            capture.release()


def read_rows(path):
    with open(path, encoding='utf-8', newline='') as stream:
        return list(csv.DictReader(stream))


def write_manifest(folder, images, timeline):
    """images：{名称: 图}；timeline：[(名称, 起始秒, 结束秒)]，按 10 帧/秒写清单（同名图片重复引用）。"""
    folder = Path(folder)
    for name, image in images.items():
        assert cv2.imwrite(str(folder / f'{name}.png'), image)
    rows, frame = [], 0
    for name, first, last in timeline:
        for tenth in range(round(first * 10), round(last * 10)):
            rows.append((f'{name}.png', f'{tenth / 10:.1f}'))
            frame += 1
    path = folder / 'frames.csv'
    with open(path, 'w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('file', 't_s'))
        writer.writerows(rows)
    return path


if replay is not None:
    BRIGHT = (slice(675, 705), slice(1101, 1141))  # 出牌按钮亮度检查区

    def hand(selected):
        marks = (dict(TABLE, size=.9, play=.9, a4=.93, d3=.9) if selected
                 else dict(TABLE, size=.9, play_off=.9, p4=.93, d3=.9))
        scene = Scene(H0, selected, marks)
        scene.base[BRIGHT] = 200
        return scene

    VINE = {'blank': BLANK, 'hand0': hand(()), 'hand1': hand((0,)), 'hand2': hand((0, 1)),
            'round_win': Scene(marks={'win_banner': .9, 'win_clue': .9, 'blank': .9}),
            'notice': Scene(marks={'notice': .95})}
    VINE_IDS = {name: i for i, name in enumerate(VINE)}
    VINE_BY_ID = {i: VINE[name] for name, i in VINE_IDS.items()}
    CHOICE = ('play', (0, 1), '对子', 40)

    SELECT_1 = f'选择第1张 @{card_center_x(8, 0)},965'
    SELECT_2 = f'选择第2张 @{card_center_x(8, 1)},965'
    PLAY = '出牌·对子 @1117,692'
    ROUND_WIN = '回合胜利继续 @962,972'


def vine_scene(frame):
    return VINE_BY_ID.get(scene_id(frame), BLANK)


class VineReplay:
    def __init__(self, test, timeline):
        self.test = test
        self.tmp = tempfile.TemporaryDirectory()
        images = {name: stamp(scene.base, VINE_IDS[name]) for name, scene in VINE.items()}
        self.manifest = write_manifest(self.tmp.name, images, timeline)

    def run(self, *extra):
        features = Features(vine_scene)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(Strategy, 'decide', lambda self, *a: CHOICE), redirect_stdout(out), redirect_stderr(err):
            code = replay.main(['vine', str(self.manifest), *extra], features=features, text=text_of(vine_scene))
        self.code, self.err = code, err.getvalue()
        self.result = json.loads(out.getvalue()) if out.getvalue() else None
        return self.result

    def close(self):
        self.tmp.cleanup()


def actions(result):
    return [a['detail'] for a in result['actions']]


@unittest.skipIf(replay is None, '需要 NumPy 和 OpenCV')
class VineReplayTests(unittest.TestCase):
    def replay(self, timeline, *extra):
        case = VineReplay(self, timeline)
        self.addCleanup(case.close)
        return case, case.run(*extra)

    def test_normal_play_through_round_settlement(self):
        case, result = self.replay([('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 3), ('blank', 3, 6),
                                    ('round_win', 6, 8), ('blank', 8, 9)])
        self.assertEqual(case.code, 0, case.err)
        self.assertEqual(actions(result), [SELECT_1, SELECT_2, PLAY, ROUND_WIN])
        frames = [(a['frame'], a['t_s']) for a in result['actions']]
        # 帧号为清单行号（10 帧/秒），时间为素材秒数；动作落在对应画面出现之后。
        self.assertTrue(all(abs(f / 10 - t) < 1e-6 for f, t in frames), frames)
        self.assertLess(frames[0][1], 1)
        self.assertTrue(1 <= frames[1][1] < 2 and 2 <= frames[2][1] < 3 and 6 <= frames[3][1] < 8, frames)
        self.assertEqual(result['outcome']['kind'], 'end')
        self.assertEqual(result['frame_unit'], '解码帧序号，从 0 起')
        self.assertGreater(result['counts']['waiting'], 0)
        self.assertGreater(result['frames_skipped'], 0)  # 等待期间循环跳过的素材帧

    def test_long_animation_waits_without_resending(self):
        _, result = self.replay([('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 3), ('blank', 3, 17.5),
                                 ('round_win', 17.5, 19), ('blank', 19, 20)])
        self.assertEqual(actions(result), [SELECT_1, SELECT_2, PLAY, ROUND_WIN])

    def test_animation_beyond_wait_is_an_explicit_stop(self):
        # #65：牌桌一直收起时追加 3 轮 × 4 秒只读复核，自出牌起约 30 秒停止。
        _, result = self.replay([('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 3), ('blank', 3, 40)])
        self.assertEqual(actions(result), [SELECT_1, SELECT_2, PLAY])
        self.assertEqual(result['outcome']['kind'], 'stop')
        self.assertIn('画面未恢复', result['outcome']['detail'])
        self.assertGreaterEqual(result['outcome']['t_s'] - result['actions'][-1]['t_s'], 30)
        self.assertLessEqual(result['outcome']['t_s'] - result['actions'][-1]['t_s'], 31)

    def test_play_is_not_resent_while_old_hand_still_shows(self):
        case, result = self.replay([('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 6), ('blank', 6, 9),
                                    ('round_win', 9, 11)])
        self.assertEqual(actions(result), [SELECT_1, SELECT_2, PLAY, ROUND_WIN])
        with tempfile.TemporaryDirectory() as path:
            events = Path(path, 'events.csv')
            case.run('--events', str(events))
            rows = read_rows(events)
        # 旧手牌仍抬起时 Player 判为过场，循环只等待，不补点出牌。
        played = next(i for i, r in enumerate(rows) if r['kind'] == 'action' and r['detail'] == PLAY)
        after = rows[played+1:]
        self.assertEqual(after[0]['kind'], 'waiting')
        # #146：等待上一手回执的日志标明「上一手待确认」。
        self.assertIn('牌局状态：上一手待确认，等待演出，已等 0 秒，期间不点击', [r['detail'] for r in after])
        old_hand = [r for r in after if r['page'] == 'transition']
        self.assertGreaterEqual(float(old_hand[-1]['last_t_s']), 5.5)

    def test_repeated_frames_are_new_captures_and_merge_into_one_event(self):
        # 同一张图在清单中重复引用：每次是另一次捕获，FrameGate 不会报重复画面对象。
        case, result = self.replay([('blank', 0, 3), ('round_win', 3, 5), ('blank', 5, 6)])
        self.assertEqual(actions(result), [ROUND_WIN])
        with tempfile.TemporaryDirectory() as path:
            events = Path(path, 'events.csv')
            case.run('--events', str(events))
            rows = read_rows(events)
        first = rows[0]
        self.assertEqual((first['kind'], first['frame'], first['t_s']), ('unrecognised', '0', '0.000000'))
        self.assertGreater(int(first['steps']), 5)
        self.assertEqual(float(first['last_t_s']) < 3, True)

    def test_frozen_frames_allow_only_bounded_card_retries_then_stop(self):
        # 录像不响应回放的点击：画面一直停在未选牌。只允许循环既有的有限重试（避开牌底边），然后明确停止。
        _, result = self.replay([('hand0', 0, 14)])
        retry = SELECT_1.replace(',965', ',938')
        self.assertEqual(actions(result), [SELECT_1, retry, retry, retry])
        gaps = [b['t_s'] - a['t_s'] for a, b in zip(result['actions'], result['actions'][1:])]
        self.assertTrue(all(g >= 2 for g in gaps), gaps)  # 红藤重试间隔默认 2 秒
        self.assertEqual((result['outcome']['kind'], result['outcome']['detail']),
                         ('stop', '「选择第1张」后界面未变化，已停止'))

    def test_page_change_during_pointer_hover_is_not_an_action(self):
        # 第二次看到手牌后才点击；指针落位复核读到下一帧已离开牌局，按真实 click_client 顺序拦截。
        _, result = self.replay([('hand0', 0, .2), ('blank', .2, 2)])
        self.assertEqual(result['actions'], [])
        self.assertEqual(result['outcome']['kind'], 'stop')
        self.assertIn('红藤牌面或选中位置变化，未提交', result['outcome']['detail'])

    def test_wrong_page_never_acts_and_stops(self):
        _, result = self.replay([('blank', 0, 21)])
        self.assertEqual(result['actions'], [])
        self.assertEqual((result['outcome']['kind'], result['outcome']['detail']),
                         ('stop', '未确认活动画面，停止操作'))
        _, result = self.replay([('hand0', 0, 1), ('notice', 1, 2)])
        self.assertEqual(actions(result), [SELECT_1])
        self.assertEqual(result['outcome']['detail'], '出现确认提示，未继续红藤操作，请手动核对')

    def test_start_end_and_every_select_material_time(self):
        timeline = [('blank', 0, 2), ('round_win', 2, 4), ('blank', 4, 5)]
        _, result = self.replay(timeline, '--start', '2.5', '--end', '4.5', '--every', '2')
        self.assertEqual(actions(result), [ROUND_WIN])
        self.assertGreaterEqual(result['actions'][0]['t_s'], 2.5)
        self.assertEqual(result['actions'][0]['frame'] % 2, 1)  # 从第 25 帧起每 2 帧取一帧
        self.assertEqual(result['outcome']['kind'], 'end')
        self.assertLess(result['outcome']['t_s'], 4.5)

    def test_runs_are_repeatable_and_first_difference_is_located(self):
        timeline = [('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 6), ('blank', 6, 9), ('round_win', 9, 11)]
        case = VineReplay(self, timeline)
        self.addCleanup(case.close)
        with tempfile.TemporaryDirectory() as path:
            first, second = Path(path, 'a.csv'), Path(path, 'b.csv')
            one = case.run('--events', str(first))
            two = case.run('--events', str(second), '--expect', str(first))
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(one, {k: v for k, v in two.items() if k not in ('compared', 'matched', 'first_difference')})
            self.assertEqual((case.code, two['matched'], two['first_difference']), (0, True, None))
            # 预期只写动作；把第二个动作改成弃牌，报告指出第 1 个动作不一致及其帧号。
            expect = Path(path, 'expect.csv')
            with expect.open('w', encoding='utf-8', newline='') as stream:
                stream.write('# 预期动作\n')
                csv.writer(stream).writerows([('kind', 'page', 'detail'), ('action', 'hand', SELECT_1),
                                              ('action', 'hand', '弃牌 @601,692'), ('action', 'hand', '*'),
                                              ('action', 'round_win', '')])
            result = case.run('--expect', str(expect), '--compare', 'action', 'stop')
            self.assertEqual(case.code, 1)
            diff = result['first_difference']
            self.assertEqual(diff['index'], 1)
            self.assertEqual(diff['expected']['detail'], '弃牌 @601,692')
            self.assertEqual(diff['actual']['detail'], SELECT_2)
            self.assertEqual(diff['actual']['frame'], result['actions'][1]['frame'])
            # 少写事件同样定位：实际多出的结束事件不在比较类别中，多出的动作会被指出。
            expect.unlink()
            expect.write_text('kind,page,detail\naction,hand,\n', encoding='utf-8')
            result = case.run('--expect', str(expect), '--compare', 'action')
            self.assertEqual((result['first_difference']['index'], result['first_difference']['expected']), (1, None))

    def test_report_has_no_paths_screens_or_ocr(self):
        case, result = self.replay([('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 3), ('blank', 3, 4)])
        text = json.dumps(result, ensure_ascii=False)
        with tempfile.TemporaryDirectory() as path:
            events = Path(path, 'events.csv')
            case.run('--events', str(events))
            text += events.read_text(encoding='utf-8')
            self.assertEqual(sorted(p.name for p in Path(path).iterdir()), ['events.csv'])
        for secret in (case.tmp.name, 'frames.csv', '.png', '我方', '对方', '1200', ',8000', 'jY', 'aR'):
            self.assertNotIn(secret, text)

    def audit(self, root):
        """在 root 的代码上运行 AUDIT_RUNNER；-B 不写字节码，延迟导入的模块也不会被计为写文件。"""
        case = VineReplay(self, [('hand0', 0, 1), ('hand1', 1, 2), ('hand2', 2, 3), ('blank', 3, 4)])
        self.addCleanup(case.close)
        with tempfile.TemporaryDirectory() as out:
            events = Path(out, 'events.csv')
            done = subprocess.run([sys.executable, '-I', '-B', '-c', AUDIT_RUNNER, str(root), case.tmp.name,
                                   str(case.manifest), str(events)],
                                  capture_output=True, text=True, encoding='utf-8', timeout=300)
            self.assertEqual(done.returncode, 0, done.stderr[-3000:])
            report = json.loads(done.stdout.splitlines()[-1])
            self.assertEqual(report['bad'], [])
            self.assertEqual(report['actions'], 3)
            self.assertEqual(sorted(p.name for p in Path(out).iterdir()), ['events.csv'])

    def test_audit_hook_sees_no_input_network_subprocess_or_stray_files(self):
        # 新进程、-I 隔离模式，用 sys.addaudithook 记录真实 I/O：除事件文件外不写文件，不读素材与运行环境以外的路径，
        # 不开套接字、不起子进程、不加载 ctypes 库（键鼠驱动需要）。
        self.audit(replay.ROOT)

    def test_audit_holds_without_any_bytecode_cache(self):
        # 全新检出或 CI 首跑时没有 __pycache__：-I 不认 PYTHONDONTWRITEBYTECODE，延迟导入的 tools.combat_replay
        # 会在审计钩子安装后写 pyc。复制一份不含 __pycache__ 的代码，审计仍须通过，且不产生字节码。
        import shutil
        with tempfile.TemporaryDirectory() as copy:
            for name in ('src', 'tools', 'tests', 'assets'):
                shutil.copytree(replay.ROOT / name, Path(copy, name), ignore=shutil.ignore_patterns('__pycache__'))
            self.audit(copy)
            self.assertEqual(list(Path(copy).rglob('__pycache__')), [])


AUDIT_RUNNER = r"""
import io, json, os, sys
from contextlib import redirect_stdout
root, material, manifest, events = sys.argv[1:5]
sys.path.insert(0, root)
from unittest.mock import patch
from tests.test_offline_replay import CHOICE, Features, Strategy, text_of, vine_scene
from tools import offline_replay as replay
allowed = [os.path.realpath(p) for p in (root, material, sys.prefix, sys.base_prefix)] + [
    '/usr/', '/lib', '/proc/', '/sys/', '/etc/', '/dev/null']
bad, written = [], []
def hook(event, args):
    if event == 'open':
        path, mode, flags = args
        if path is None or isinstance(path, int):
            return
        real = os.path.realpath(os.fsdecode(path))
        writing = (isinstance(mode, str) and any(c in mode for c in 'wax+')) or flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
        if writing:
            written.append(real)
            folder = os.path.dirname(os.path.realpath(events))
            # Linux 的 NamedTemporaryFile 先以 O_TMPFILE 打开目录本身。
            if folder not in (real, os.path.dirname(real)):
                bad.append(('write', real))
        elif not any(real.startswith(a) for a in allowed):
            bad.append(('read', real))
    elif event.startswith(('socket.', 'subprocess.', 'os.system', 'os.exec', 'os.posix_spawn', 'os.fork',
                           'ctypes.dlopen', 'urllib.', 'http.')):
        bad.append((event, repr(args)[:80]))
import tempfile
tempfile.gettempdir()  # 先完成标准库对临时目录的可写探测，以免被计为写文件
sys.addaudithook(hook)
out = io.StringIO()
with patch.object(Strategy, 'decide', lambda self, *a: CHOICE), redirect_stdout(out):
    code = replay.main(['vine', manifest, '--events', events], features=Features(vine_scene), text=text_of(vine_scene))
result = json.loads(out.getvalue())
print(json.dumps(dict(code=code, bad=bad, written=written, actions=len(result['actions']))))
"""


try:
    from ok.feature.FeatureSet import FeatureSet
except Exception:  # ok-script 未安装或其依赖缺失
    FeatureSet = None


@unittest.skipIf(replay is None or FeatureSet is None, '需要 ok-script 的 FeatureSet')
class RealFeatureSetTests(unittest.TestCase):
    def test_cli_loads_packaged_templates_and_prints_only_json(self):
        # 真实 FeatureSet 与随包模板；画面是纯色图，不属于任何已知页面。ok-script 日志不得混入输出。
        with tempfile.TemporaryDirectory() as path:
            manifest = write_manifest(path, {'plain': np.full((1080, 1920, 3), 60, np.uint8)}, [('plain', 0, 20)])
            # 与使用者相同：-I 隔离模式、新进程，工作目录在素材目录。
            done = subprocess.run([sys.executable, '-I', '-B', str(replay.ROOT / 'tools' / 'offline_replay.py'), 'vine',
                                   str(manifest), '--every', '5'], cwd=path, capture_output=True, text=True,
                                  encoding='utf-8', timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        result = json.loads(done.stdout)
        self.assertEqual(result['actions'], [])
        self.assertEqual((result['outcome']['kind'], result['outcome']['detail']), ('stop', '未确认活动画面，停止操作'))
        self.assertNotIn(str(replay.ROOT), done.stdout + done.stderr)
        self.assertNotIn(path, done.stdout + done.stderr)


@unittest.skipIf(replay is None, '需要 NumPy 和 OpenCV')
class MaterialTests(unittest.TestCase):
    def run_main(self, argv, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = replay.main(argv, **kw)
        return code, out.getvalue(), err.getvalue()

    def test_clear_messages_for_bad_material(self):
        with tempfile.TemporaryDirectory() as path:
            folder = Path(path)
            broken = folder / 'broken'
            broken.mkdir()
            (broken / 'broken.png').write_bytes(b'not an image')
            cases = {}
            cases['undecodable image'] = (['vine', str(broken), '--fps', '10'], '无法读取或解码图片：broken.png')
            empty = folder / 'empty'
            empty.mkdir()
            cases['empty folder'] = (['vine', str(empty), '--fps', '10'], '没有 PNG')
            cases['folder without fps'] = (['vine', str(folder)], '--fps')
            manifest = folder / 'm.csv'
            cv2.imwrite(str(folder / 'a.png'), np.zeros((1080, 1920, 3), np.uint8))
            manifest.write_text('file,t_s\na.png,0\na.png,0\n', encoding='utf-8')
            cases['duplicate timestamp'] = (['vine', str(manifest)], '递增')
            outside = folder / 'o.csv'
            outside.write_text('file,t_s\n../x.png,0\n', encoding='utf-8')
            cases['path outside'] = (['vine', str(outside)], '相对路径')
            small = folder / 's.csv'
            cv2.imwrite(str(folder / 'small.png'), np.zeros((720, 1280, 3), np.uint8))
            small.write_text('file,t_s\nsmall.png,0\n', encoding='utf-8')
            cases['wrong size'] = (['vine', str(small)], '1920×1080')
            video = folder / 'v.mp4'
            video.write_bytes(b'\0' * 64)
            # 有视频解码后端时核对 --client 与损坏录像两个分支；没有时（如 Windows CI 的 ok-opencv-minimal）
            # 两种输入都应先给出缺少视频解码功能的提示。
            backend = video_backend()
            cases['video without client'] = (['vine', str(video)],
                                             '--client' if backend else '缺少视频解码功能')
            cases['undecodable video'] = (['vine', str(video), '--client', '0', '0', '1920', '1080'],
                                          '录像无法完整解码' if backend else '缺少视频解码功能')
            cases['other file'] = (['vine', str(folder / 'a.png')], '录像、图片目录或清单')
            cases['range'] = (['vine', str(manifest), '--start', '3', '--end', '2'], '起止时间')
            for name, (argv, message) in cases.items():
                with self.subTest(name):
                    code, out, err = self.run_main(argv, features=Features(vine_scene))
                    self.assertEqual((code, out), (2, ''))
                    self.assertIn(message, err)
                    self.assertNotIn(path, err)
            with patch.object(cv2, 'VideoCapture', None, create=True):
                code, _, err = self.run_main(['vine', str(video), '--client', '0', '0', '1920', '1080'],
                                             features=Features(vine_scene))
            self.assertEqual(code, 2)
            self.assertIn('opencv-python-headless', err)

    def test_missing_ok_script_is_explained(self):
        with tempfile.TemporaryDirectory() as path:
            cv2.imwrite(str(Path(path, 'a.png')), np.zeros((1080, 1920, 3), np.uint8))
            with patch.dict('sys.modules', {'ok': None, 'ok.feature': None, 'ok.feature.FeatureSet': None}):
                code, _, err = self.run_main(['vine', path, '--fps', '10'])
        self.assertEqual(code, 2)
        self.assertIn('缺少 ok-script', err)

    def test_existing_events_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as path:
            cv2.imwrite(str(Path(path, 'a.png')), np.zeros((1080, 1920, 3), np.uint8))
            events = Path(path, 'e.csv')
            events.write_text('keep', encoding='utf-8')
            with self.assertRaises(SystemExit):
                self.run_main(['vine', path, '--fps', '10', '--events', str(events)], features=Features(vine_scene))
            self.assertEqual(events.read_text(encoding='utf-8'), 'keep')

    def test_input_double_rechecks_after_hover_and_logs_every_send(self):
        clock, where, calls = replay.Clock(1), (7, 1.0), []
        recorder = replay.Recorder(lambda: where)
        native = replay.Native(recorder, clock, NS(hwnd=1))

        def guard():
            calls.append((native.point, clock.now))
        for _ in range(2):
            native.click_client('activity_round_win', (971, 961), guard)
        # 先在指针未落位时复核，落位并等待后再复核一次；两次发送各记一条，不合并。
        self.assertEqual(calls[:2], [(None, 1.0), ((971, 961), 1.09)])
        self.assertEqual([(e['kind'], e['page'], e['detail']) for e in recorder.events],
                         [('action', 'round_win', '@971,961')] * 2)
        with self.assertRaises(RuntimeError):
            native.click_client('activity_round_win', (1920, 5), guard)

    def test_clock_follows_material_and_skips_frames_while_sleeping(self):
        executor = NS(_last_frame_time=0)
        frames = [(i, i * .1, np.zeros((2, 2, 3), np.uint8)) for i in range(10)]
        capture = replay.Capture(iter(frames), executor)
        self.assertEqual(capture.clock.now, 0)
        first = capture.next_frame()
        self.assertEqual((capture.current, executor._last_frame_time), ((0, 0), 1.0))
        second = capture.next_frame()  # 未 sleep：紧接的下一帧，是另一次捕获
        self.assertEqual(capture.current, (1, .1))
        self.assertIsNot(first, second)
        capture.clock.sleep(.35)
        capture.next_frame()
        self.assertEqual(capture.current[0], 5)  # 时钟 0.45 秒 → 不早于该时间的第一帧 0.5 秒
        self.assertEqual(capture.skipped, 3)
        capture.clock.sleep(5)
        with self.assertRaises(replay.MaterialEnd):
            capture.next_frame()
        # 不经 select 直接给出重叠时间的帧也会被拒绝，而不是悄悄丢弃。
        same = replay.Capture(iter([(i, 0., np.zeros((2, 2, 3), np.uint8)) for i in range(3)]), executor)
        same.next_frame()
        with self.assertRaisesRegex(replay.ReplayError, '严格递增'):
            same.next_frame()


if replay is not None:
    COMBAT_BASE = {'combat_clock': (934, 177), 'combat_objective': (160, 270), 'combat_e_key': (1768, 897),
                   'combat_shift': (1811, 634)}
    COMBAT = {'outside': {}, 'fight': COMBAT_BASE,
              'parry': dict(COMBAT_BASE, combat_parry_icon=(960, 705), combat_parry_text=(960, 737))}
    COMBAT_IDS = {name: i for i, name in enumerate(COMBAT)}


class CombatFeatures:
    """OK FeatureSet 替身：按场景编号给出命中点，区域外不算；本地 *_prompt 模板视为不存在。"""

    def __init__(self):
        mat = np.tile((np.arange(8, dtype=np.uint8) * 30)[None, :, None], (8, 1, 3))
        self.feature_dict = {}
        self.mat = mat

    def check_size(self, frame):
        return True

    def feature_exists(self, name):
        if name.endswith('_prompt'):
            return False
        self.feature_dict.setdefault(name, NS(mat=self.mat))
        return True

    def find_feature(self, frame, name, threshold=0, x=0, y=0, to_x=1, to_y=1, limit=2, template=None, **kw):
        if template is not None:  # 只在原尺寸给出命中
            return []
        scene = list(COMBAT.values())[scene_id(frame)]
        point = scene.get(name.removeprefix('sp_auto_'))
        if not point or not (x*1920 <= point[0] <= to_x*1920 and y*1080 <= point[1] <= to_y*1080):
            return []
        return [NS(x=point[0]-2, y=point[1]-2, width=4, height=4, center=lambda: point)]


@unittest.skipIf(replay is None, '需要 NumPy 和 OpenCV')
class CombatReplayTests(unittest.TestCase):
    TIMELINE = [('outside', 0, .3), ('fight', .3, .8), ('parry', .8, 1.1), ('fight', 1.1, 1.6), ('outside', 1.6, 1.8)]

    def images(self):
        return {name: stamp(np.full((1080, 1920, 3), 90, np.uint8), i) for name, i in COMBAT_IDS.items()}

    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = replay.main(argv, features=CombatFeatures())
        self.assertEqual(code, 0, err.getvalue())
        return json.loads(out.getvalue())

    def check(self, result, events):
        self.assertEqual([a['detail'] for a in result['actions']], ['parry'])
        self.assertEqual(result['attack_segments'], 2)
        kinds = [(r['kind'], r['detail']) for r in events]
        self.assertEqual(kinds[:4], [('unrecognised', ''), ('recognised', ''), ('action', 'attack'),
                                     ('waiting', 'parry')])
        self.assertEqual(kinds[4], ('action', 'parry'))
        self.assertIn(('action', 'attack'), kinds[5:])
        self.assertEqual(kinds[-2:], [('unrecognised', ''), ('end', '')])
        parry = next(r for r in events if r['detail'] == 'parry' and r['kind'] == 'action')
        # 第一次看到提示（第 8 帧）只等待，第二次（第 9 帧）才拟派发一次。
        self.assertEqual((parry['frame'], parry['t_s']), ('9', '0.900000'))

    def test_existing_parry_sample_from_frame_sequence(self):
        with tempfile.TemporaryDirectory() as path:
            manifest = write_manifest(path, self.images(), self.TIMELINE)
            events = Path(path, 'events.csv')
            result = self.run_main(['combat', str(manifest), '--events', str(events)])
            self.check(result, read_rows(events))

    @unittest.skipUnless(replay is not None and all(hasattr(cv2, n) for n in ('VideoCapture', 'VideoWriter')),
                         '完整视频编解码回归需单独的 opencv-python-headless 环境')
    def test_existing_parry_sample_from_video(self):
        with tempfile.TemporaryDirectory() as path:
            video = Path(path, 'sample.avi')
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (1924, 1084))
            self.assertTrue(writer.isOpened())
            images = self.images()
            try:
                for name, first, last in self.TIMELINE:
                    for _ in range(round(first * 10), round(last * 10)):
                        canvas = np.zeros((1084, 1924, 3), np.uint8)
                        canvas[2:1082, 2:1922] = images[name]
                        writer.write(canvas)
            finally:
                writer.release()
            events = Path(path, 'events.csv')
            result = self.run_main(['combat', str(video), '--client', '2', '2', '1920', '1080',
                                    '--events', str(events)])
            self.assertEqual(result['source'], 'video')
            self.check(result, read_rows(events))
            self.assertNotIn('sample.avi', events.read_text(encoding='utf-8') + json.dumps(result))


@unittest.skipIf(replay is None, '需要 NumPy 和 OpenCV')
class ReviewFollowUpTests(unittest.TestCase):
    """独立审查后的回归：导航按键、缓存上限、退出码与提示、时间戳与路径边界、配置强制、对照规则。"""

    def run_main(self, argv, features=None, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = replay.main(argv, features=features or Features(vine_scene), **kw)
            except SystemExit as stop:
                code = stop.code
        return code, out.getvalue(), err.getvalue()

    def blank_folder(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name, 'mat')
        folder.mkdir()
        cv2.imwrite(str(folder / 'a.png'), np.zeros((1080, 1920, 3), np.uint8))
        return Path(tmp.name), folder

    def test_navigation_keys_are_recorded_with_real_driver_limits_and_advance_the_clock(self):
        from src.daily_flow.modules import vine_nav
        frames = [(i, i / 10, np.zeros((1080, 1920, 3), np.uint8)) for i in range(40)]
        with patch.object(vine_nav, 'step', lambda frame, task, hit: ('approach', 'w')):
            recorder, capture = replay.run_vine(iter(frames), Features(lambda f: BLANK))
        keys = [e for e in recorder.events if e['kind'] == 'action']
        self.assertTrue(keys and all(e['detail'] == 'w 0.12s' for e in keys), recorder.events)
        self.assertEqual(recorder.events[-1]['kind'], 'stop')  # 前进次数用尽后由导航明确停止，不抛异常
        native = replay.Native(replay.Recorder(lambda: (0, 0.)), replay.Clock(5), NS(hwnd=1))
        native.activity_keys(('f',), .06, lambda: None)
        self.assertAlmostEqual(native.clock.now, 5.06)
        for keys, seconds in ((('q',), .1), (('w',), 3), (('f',), .5), (('space',), .2)):
            with self.subTest(keys=keys, seconds=seconds), self.assertRaisesRegex(RuntimeError, '不支持的操作'):
                native.activity_keys(keys, seconds, lambda: None)

    def test_manifest_cache_keeps_only_a_few_decoded_images(self):
        import weakref
        _, folder = self.blank_folder()
        rows = []
        for i in range(12):
            image = np.zeros((1080, 1920, 3), np.uint8)
            image[0, 0, 0] = i
            cv2.imwrite(str(folder / f'{i:02d}.png'), image)
            rows.append(f'{i:02d}.png,{i / 10:.1f}')
        manifest = folder / 'm.csv'
        manifest.write_text('file,t_s\n' + '\n'.join(rows) + '\n', encoding='utf-8')
        alive, real = [], replay._imread

        def tracked(path):
            image = real(path)
            alive.append(weakref.ref(image))
            return image
        with patch.object(replay, '_imread', tracked):
            for _ in replay.manifest_frames(manifest, None):
                pass
            self.assertLessEqual(sum(ref() is not None for ref in alive), replay.MANIFEST_CACHE)

    def test_exit_codes_and_messages_without_paths_or_tracebacks(self):
        base, folder = self.blank_folder()
        nul = folder / 'nul.csv'
        nul.write_text('file,t_s\na\x00.png,0\n', encoding='utf-8')
        manifest = folder / 'ok.csv'
        manifest.write_text('file,t_s\na.png,0\na.png,0.1\n', encoding='utf-8')
        latin = folder / 'expect.csv'
        latin.write_bytes(b'kind,page,detail\n\xff\xfe\n')

        class Boom(Features):
            def find_feature(self, *a, **k):
                raise KeyError(str(base))
        cases = {
            'nul byte': (['vine', str(nul)], None),
            'expect not utf-8': (['vine', str(manifest), '--expect', str(latin)], None),
            'events folder missing': (['vine', str(manifest), '--events', str(base / 'nope' / 'e.csv')], None),
            'unexpected error': (['vine', str(manifest)], Boom(vine_scene)),
        }
        for name, (argv, features) in cases.items():
            with self.subTest(name):
                code, out, err = self.run_main(argv, features)
                self.assertEqual((code, out), (2, ''), err)
                self.assertNotIn('Traceback', err)
                self.assertNotIn(str(base), err)
                self.assertTrue(err.strip(), name)

    def test_non_finite_start_end_and_colliding_or_huge_timestamps_are_rejected(self):
        _, folder = self.blank_folder()
        manifest = folder / 'ok.csv'
        manifest.write_text('file,t_s\na.png,0\na.png,0.1\n', encoding='utf-8')
        tiny = folder / 'tiny.csv'
        tiny.write_text('file,t_s\na.png,0.0000001\na.png,0.0000002\n', encoding='utf-8')
        huge = folder / 'huge.csv'
        huge.write_text('file,t_s\na.png,1e300\na.png,2e300\n', encoding='utf-8')
        cases = {'start nan': ['vine', str(manifest), '--start', 'nan'],
                 'end inf': ['vine', str(manifest), '--end', 'inf'],
                 'sub-microsecond': ['vine', str(tiny)], 'huge': ['vine', str(huge)],
                 'fps collides': ['vine', str(folder), '--fps', '1e8']}
        for name, argv in cases.items():
            with self.subTest(name):
                code, out, err = self.run_main(argv)
                self.assertEqual((code, out), (2, ''), err)

    @unittest.skipUnless(hasattr(__import__('os'), 'mkfifo'), '需要 POSIX FIFO')
    def test_fifo_and_escaping_symlinks_are_refused(self):
        import os
        base, folder = self.blank_folder()
        outside = base / 'secret.png'
        cv2.imwrite(str(outside), np.zeros((1080, 1920, 3), np.uint8))
        os.mkfifo(folder / 'fifo.png')
        fifo = folder / 'fifo.csv'
        fifo.write_text('file,t_s\nfifo.png,0\n', encoding='utf-8')
        # FIFO 读取会永久阻塞，放在子进程里限时运行。
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from tools import offline_replay as r; "
                "from tests.test_vine_redeal import Features, BLANK; "
                "sys.exit(r.main(['vine', sys.argv[2]], features=Features(lambda f: BLANK)))")
        done = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(replay.ROOT), str(fifo)],
                              capture_output=True, text=True, encoding='utf-8', timeout=60)
        self.assertEqual(done.returncode, 2, done.stderr[-2000:])
        (folder / 'fifo.png').unlink()
        os.symlink(outside, folder / 'link.png')
        code, out, err = self.run_main(['vine', str(folder), '--fps', '10'])
        self.assertEqual((code, out), (2, ''), err)
        self.assertNotIn(str(base), err)

    def test_caller_config_cannot_enable_claims_or_shop(self):
        seen = {}

        def fake(task, *args):
            seen.update(task.config)
            return '结束'
        from src.daily_flow import activities
        frames = [(0, 0., np.zeros((1080, 1920, 3), np.uint8))]
        with patch.object(activities, 'run_activity', fake):
            replay.run_vine(iter(frames), Features(lambda f: BLANK),
                            config={'领取次数': 3, '使用秘密线索升级牌型': True})
        self.assertEqual((seen['领取次数'], seen['使用秘密线索升级牌型']), (0, False))

    def test_only_the_missing_template_error_is_reported_as_such(self):
        class Odd(CombatFeatures):
            def find_feature(self, *a, **k):
                raise ValueError('other failure')
        frames = [(0, 0., stamp(np.zeros((1080, 1920, 3), np.uint8), 1))]
        with self.assertRaisesRegex(ValueError, 'other failure'):
            replay.run_combat(iter(frames), Odd(), {})

    def test_previous_events_csv_compares_details_exactly_and_steps_with_tolerance(self):
        events = [dict(kind='waiting', page='transition', detail='', steps=3, frame=0, t_s=0., seq=0),
                  dict(kind='action', page='hand', detail='出牌 @1,2', steps=1, frame=1, t_s=.1, seq=1)]
        with tempfile.TemporaryDirectory() as path:
            previous = Path(path, 'prev.csv')
            with previous.open('w', encoding='utf-8', newline='') as stream:
                writer = csv.DictWriter(stream, replay.EVENT_FIELDS, extrasaction='ignore')
                writer.writeheader()
                writer.writerow(dict(events[0], detail='', steps=5, last_frame=0, last_t_s=0))
                writer.writerow(dict(events[1], detail='', last_frame=1, last_t_s=.1))
            expected = replay.read_expected(previous)
            # 上次输出的空细节就是空，不是通配。
            self.assertEqual(replay.first_difference(events, expected)['index'], 1)
            hand = Path(path, 'hand.csv')
            hand.write_text('kind,page,detail\nwaiting,transition,\naction,hand, \n', encoding='utf-8')
            self.assertIsNone(replay.first_difference(events, replay.read_expected(hand)))
            same = [dict(events[0], steps=5), events[1]]
            exact = replay.read_expected(previous)
            exact[1]['detail'] = '出牌 @1,2'
            self.assertIsNone(replay.first_difference(events, exact))
            self.assertEqual(replay.first_difference(events, exact, steps_tolerance=1)['index'], 0)
            self.assertIsNone(replay.first_difference(events, exact, steps_tolerance=2))
            self.assertIsNone(replay.first_difference(same, exact, steps_tolerance=0))

    @unittest.skipUnless(all(hasattr(cv2, n) for n in ('VideoCapture', 'VideoWriter')),
                         '完整视频编解码回归需单独的 opencv-python-headless 环境')
    def test_vine_from_video(self):
        with tempfile.TemporaryDirectory() as path:
            video = Path(path, 'vine.avi')
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 10, (1920, 1080))
            self.assertTrue(writer.isOpened())
            try:
                for name, first, last in (('blank', 0, 1), ('round_win', 1, 2), ('blank', 2, 3)):
                    image = stamp(VINE[name].base, VINE_IDS[name])
                    for _ in range(round(first * 10), round(last * 10)):
                        writer.write(image)
            finally:
                writer.release()
            code, out, err = self.run_main(['vine', str(video), '--client', '0', '0', '1920', '1080'],
                                           text=text_of(vine_scene))
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertEqual((result['source'], actions(result)), ('video', [ROUND_WIN]))
        self.assertEqual(result['outcome']['kind'], 'end')


@unittest.skipIf(replay is None, '需要 NumPy 和 OpenCV')
class PullRequestReviewTests(unittest.TestCase):
    """PR #111 维护者与 Codex 审查后的回归。"""

    def test_json_reaches_a_non_utf8_console_as_utf8(self):
        # Windows CI：-I 忽略 PYTHONIOENCODING，管道标准输出为 cp1252/cp936，中文 JSON 编码失败；
        # ok-script 又把未捕获异常改记到日志（标准输出），于是退出码 1 且标准错误为空。
        with tempfile.TemporaryDirectory() as path:
            manifest = write_manifest(path, {'plain': stamp(np.zeros((1080, 1920, 3), np.uint8), 0)},
                                      [('plain', 0, 1)])
            code = ("import io, sys; sys.path.insert(0, sys.argv[1]); "
                    "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='cp1252'); "
                    "from tools import offline_replay as r; from tests.test_vine_redeal import Features, BLANK; "
                    "sys.exit(r.main(['vine', sys.argv[2]], features=Features(lambda f: BLANK)))")
            done = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(replay.ROOT), str(manifest)],
                                  capture_output=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf-8', 'replace')[-2000:])
        result = json.loads(done.stdout.decode('utf-8'))
        self.assertEqual(result['frame_unit'], '解码帧序号，从 0 起')

    def test_complete_hand_without_ocr_is_not_played(self):
        # 默认命令行不接 OCR：与实机 OCR 读不出文字时一样，分数未确认的手牌不点选。
        case = VineReplay(self, [('hand0', 0, 8)])
        self.addCleanup(case.close)
        out, err = io.StringIO(), io.StringIO()
        with patch.object(Strategy, 'decide', lambda self, *a: CHOICE), redirect_stdout(out), redirect_stderr(err):
            code = replay.main(['vine', str(case.manifest)], features=Features(vine_scene))
        self.assertEqual(code, 0, err.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(result['actions'], [])
        self.assertIn('我方或对方分数未确认', result['outcome']['detail'])

    def test_click_hold_advances_the_clock_at_60_fps(self):
        executor = NS(_last_frame_time=0)
        frames = [(i, round(i / 60, 6), np.zeros((2, 2, 3), np.uint8)) for i in range(30)]
        capture = replay.Capture(iter(frames), executor)
        native = replay.Native(replay.Recorder(lambda: capture.current), capture.clock, NS(hwnd=1))
        native.click_client('activity_round_win', (971, 961), lambda: capture.next_frame())
        # 落位复核读到 0.1 秒（第 6 帧）后点击；按下 0.06 秒，下一帧不早于 0.16 秒，即第 10 帧。
        self.assertEqual(native.recorder.events[-1]['frame'], 6)
        capture.next_frame()
        self.assertEqual(capture.current[0], 10)

    def test_template_or_size_failures_are_errors_not_baselines(self):
        class Missing(Features):
            def feature_exists(self, name):
                return name != 'sp_auto_vine_notice'

        class BadSize(Features):
            def check_size(self, frame):
                return False

        class Broken(Features):
            def check_size(self, frame):
                raise RuntimeError('FeatureSet 尺寸检查失败')
        case = VineReplay(self, [('hand0', 0, 1)])
        self.addCleanup(case.close)
        for features in (Missing(vine_scene), BadSize(vine_scene), Broken(vine_scene)):
            with self.subTest(type(features).__name__), tempfile.TemporaryDirectory() as path:
                events = Path(path, 'events.csv')
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = replay.main(['vine', str(case.manifest), '--events', str(events)], features=features)
                self.assertEqual((code, out.getvalue()), (2, ''))
                self.assertIn('识别模板', err.getvalue())
                self.assertFalse(events.exists())


if __name__ == '__main__':
    unittest.main()
