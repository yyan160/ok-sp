"""离线回放（#70）：用本地录像或帧序列驱动真实识别与决策，只记录拟执行动作，不发送输入。

素材时间驱动模拟时钟：循环 sleep 推进时钟，下一次取帧给出时间不早于时钟的第一帧，
未 sleep 的复核读帧给出紧接的下一帧。帧号为解码顺序（从 0 起），时间单位为秒（素材时间戳）。
全程替身：不绑定窗口、不调用键鼠、不读写玩家配置与领取记录；不输出截图、原始 OCR、路径或视频，不联网。

  python -I tools/offline_replay.py vine  素材 [--fps 10] [--events 事件.csv] [--expect 预期.csv]
  python -I tools/offline_replay.py vine-table 图片或图片目录 [--hand-size 9]
  python -I tools/offline_replay.py vine-prompt 图片或图片目录
  python -I tools/offline_replay.py combat 素材.mp4 --client 0 0 1920 1080 [--start 30 --end 60]

vine-table：逐张单帧核对红藤牌桌，给出各项证据得分、逐牌位的读牌结果，
以及「弃牌」局部复核（#187）和重复牌面（#196）、牌顶亮底（#198）改前、改后的判定。
不含动作，也不输出文件名、牌面或分数。
vine-prompt：逐张单帧核对「回合开始」和「竞秘成功」页的标志、「点击空白处继续」的两种证据，以及改前、改后的判定（#241）。

素材：录像文件（.mp4/.mov/.mkv/.avi/.webm），图片目录（按文件名排序，需 --fps），
或清单 CSV（列 file,t_s；file 为清单所在目录内的相对路径，可重复引用同一张图）。

只作命令行工具使用：回放期间会临时替换 activities/activity_nav 的 monotonic、红藤 _text 等模块级函数，
不要在助手进程内导入调用。
"""
import argparse
from contextlib import nullcontext
import csv
import json
import math
import os
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:  # python -I 不把脚本目录或当前目录加入 sys.path
    sys.path.insert(0, str(ROOT))

VIDEO_SUFFIXES = {'.mp4', '.mov', '.mkv', '.avi', '.webm'}
IMAGE_SUFFIXES = {'.png', '.jpg', '.jpeg', '.bmp', '.webp'}
CLIENT = (1080, 1920)
KINDS = {'unrecognised': '未识别', 'waiting': '等待', 'recognised': '已识别', 'action': '拟执行动作',
         'stop': '明确停止', 'end': '素材结束'}
EVENT_FIELDS = ('seq', 'kind', 'page', 'detail', 'frame', 't_s', 'last_frame', 'last_t_s', 'steps')
# 只记录这些固定文案的状态，不记录牌面、分数等 OCR 派生内容。
STATUS_KEYS = ('牌局状态', '重新识别')
VINE_CONFIG = {'总超时（秒）': 7200, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': False,
               '领取次数': 0}
# 不论调用方给出什么配置，回放都不进入领奖与商店购买。
VINE_FORCED = {'领取次数': 0, '使用秘密线索升级牌型': False}
# 素材时间上限（秒）。超出时时间戳精度不足以区分帧，任务总超时也会失效。
MAX_SECONDS = 24 * 3600
# 真实驱动点击的按下时长（child_session_runtime / estate_live 的 down_time）。
CLICK_HOLD = .06
# 清单中最近用过的已解码图片数（1080p 每张约 6 MB）。
MANIFEST_CACHE = 4


class ReplayError(Exception):
    """素材或依赖问题。消息面向使用者，不含完整路径。"""


class MaterialEnd(Exception):
    """素材已读完。不是 RuntimeError，避免被业务代码当作可恢复的识别异常吞掉。"""


# ---------- 素材 ----------

def _imread(path, name=None):
    import cv2
    import numpy as np
    try:
        data = np.fromfile(str(path), np.uint8)
    except OSError:
        data = None
    image = cv2.imdecode(data, cv2.IMREAD_COLOR) if data is not None and data.size else None
    if image is None:
        raise ReplayError(f'无法读取或解码图片：{name or path.name}')
    return image


def _client(image, box, where):
    if box is not None:
        from tools.combat_replay import client_crop
        try:
            return client_crop(image, box)
        except ValueError as error:
            raise ReplayError(f'{where}：{error}') from None
    if image.shape[:2] != CLIENT:
        raise ReplayError(f'{where}：画面 {image.shape[1]}×{image.shape[0]}，需 1920×1080 客户区或用 --client 指定裁切框')
    return image


def video_frames(path, box):
    import cv2
    if not callable(getattr(cv2, 'VideoCapture', None)):
        raise ReplayError('当前 OpenCV 缺少视频解码功能。请在单独安装 opencv-python-headless 的离线环境运行。')
    if box is None:
        raise ReplayError('录像需用 --client X Y W H 指定 1920×1080 客户区')
    from tools.combat_replay import _decoded
    capture = cv2.VideoCapture(str(path))
    try:
        try:
            yield from _decoded(capture, box)
        except ValueError as error:
            raise ReplayError(f'录像无法完整解码：{error}') from None
    finally:
        capture.release()


def _inside(base, target, where):
    """素材文件须是 base 目录内的普通文件；拒绝越出目录的符号链接、FIFO 等。"""
    if base not in target.parents:
        raise ReplayError(f'{where}：须为素材目录内的相对路径，不能经符号链接越出目录')
    if not target.is_file():
        raise ReplayError(f'{where}：须为普通文件（不是目录、管道或设备）')
    return target


def image_frames(folder, fps, box):
    if not (isinstance(fps, (int, float)) and math.isfinite(fps) and 0 < fps <= 1000):
        raise ReplayError('图片目录需用 --fps 给出 0～1000 的帧率（帧/秒）')
    base = folder.resolve()
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    if not files:
        raise ReplayError('图片目录中没有 PNG/JPEG/BMP/WebP 图片')
    for index, path in enumerate(files):
        target = _inside(base, path.resolve(), f'第 {index} 帧')
        yield index, round(index / fps, 6), _client(_imread(target), box, f'第 {index} 帧')


def manifest_frames(path, box):
    """清单 CSV：file,t_s。同一图片可多次引用（重复帧），每次取得独立的新数组。"""
    from collections import OrderedDict
    base = path.resolve().parent
    rows = _read_csv(path, '清单')
    if not rows or any(k not in rows[0] for k in ('file', 't_s')):
        raise ReplayError('清单需含 file,t_s 两列且至少一行')
    cache, previous = OrderedDict(), None
    for index, row in enumerate(rows):
        name = (row['file'] or '').strip()
        where = f'清单第 {index} 行'
        if not name or '\0' in name or Path(name).is_absolute():
            raise ReplayError(f'{where}：file 须为清单目录内的相对路径')
        target = _inside(base, (base / name).resolve(), where)
        try:
            stamp = round(float(row['t_s']), 6)
        except (TypeError, ValueError):
            stamp = math.nan
        if not 0 <= stamp <= MAX_SECONDS or (previous is not None and stamp <= previous):
            raise ReplayError(f'{where}：t_s 须为递增的非负秒数（精确到微秒，不超过 {MAX_SECONDS} 秒）')
        previous = stamp
        if target in cache:
            cache.move_to_end(target)
        else:
            cache[target] = _client(_imread(target), box, where)
            while len(cache) > MANIFEST_CACHE:
                cache.popitem(last=False)
        # 重复引用同一张图时仍是另一次「捕获」：给出副本，不复用数组对象。
        yield index, stamp, cache[target].copy()


def _read_csv(path, what):
    try:
        with open(path, encoding='utf-8-sig', newline='') as stream:
            return list(csv.DictReader(line for line in stream if not line.startswith('#')))
    except UnicodeDecodeError:
        raise ReplayError(f'{what} CSV 须为 UTF-8 编码') from None
    except csv.Error as error:
        raise ReplayError(f'{what} CSV 格式错误：{error}') from None


def open_material(source, *, fps=None, box=None):
    source = Path(source)
    if source.is_dir():
        return 'frames', image_frames(source, fps, box)
    if source.is_file() and source.suffix.lower() == '.csv':
        return 'manifest', manifest_frames(source, box)
    if source.is_file() and source.suffix.lower() in VIDEO_SUFFIXES:
        return 'video', video_frames(source, box)
    raise ReplayError('素材须为本地录像、图片目录或清单 CSV')


def select(frames, start=0.0, end=None, every=1):
    """[start, end) 秒内每 every 帧取一帧，帧号保持解码序号。"""
    if type(every) is not int or every < 1:
        raise ReplayError('--every 须为正整数')
    if not math.isfinite(start) or start < 0 or (end is not None and (not math.isfinite(end) or end <= start)):
        raise ReplayError('起止时间须为有限值，且 0 ≤ start < end（秒）')
    kept, previous = 0, None
    for index, stamp, image in frames:
        # 所有素材统一复核：取整后的时间须递增且有限，否则帧会重叠、任务总超时失效。
        if not (math.isfinite(stamp) and 0 <= stamp <= MAX_SECONDS) or (previous is not None and stamp <= previous):
            raise ReplayError(f'第 {index} 帧：时间戳须递增、非负且不超过 {MAX_SECONDS} 秒')
        previous = stamp
        if stamp < start:
            continue
        if end is not None and stamp >= end:
            return
        if kept % every == 0:
            yield index, stamp, image
        kept += 1


# ---------- 模拟时钟与取帧 ----------

class Clock:
    def __init__(self, now=0.0):
        self.now = float(now)

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(0.0, float(seconds))


class Capture:
    """task.next_frame 替身：按模拟时钟从素材中取下一帧，同时更新 OK 捕获时间。"""

    def __init__(self, frames, executor):
        self._frames = iter(frames)
        self.executor = executor
        self._pending = next(self._frames, None)
        if self._pending is None:
            raise ReplayError('所选时间段内没有可用帧')
        self.clock = Clock(self._pending[1])
        self.first_image = self._pending[2]
        self.current = (self._pending[0], self._pending[1])
        self.read = self.skipped = 0
        self._last = self._pending[1]

    def next_frame(self):
        while True:
            item, self._pending = self._pending, None
            if item is None:
                item = next(self._frames, None)
                if item is not None and not item[1] > self._last:
                    # 直接调用 run_vine 时不经 select，这里再核一次，避免帧时间重叠被悄悄丢弃。
                    raise ReplayError(f'第 {item[0]} 帧：时间戳须严格递增')
            if item is None:
                raise MaterialEnd()
            self._last = item[1]
            if item[1] + 1e-9 >= self.clock.now:
                break
            self.skipped += 1  # 循环在等待期间错过的帧
        index, stamp, image = item
        self.clock.now = max(self.clock.now, stamp)
        self.current = (index, stamp)
        self.read += 1
        # FrameGate 要求捕获时间为正且递增。
        self.executor._last_frame_time = stamp + 1.0
        return image


# ---------- 事件 ----------

class Recorder:
    def __init__(self, where):
        self.where = where  # () -> (帧号, 秒)
        self.events = []

    def add(self, kind, page='', detail='', *, merge=True):
        frame, stamp = self.where()
        last = self.events[-1] if self.events else None
        if (merge and last and last['merge'] and (last['kind'], last['page'], last['detail']) == (kind, page, detail)):
            last.update(last_frame=frame, last_t_s=stamp, steps=last['steps'] + 1)
            return last
        event = dict(seq=len(self.events), kind=kind, page=page, detail=detail, frame=frame, t_s=stamp,
                     last_frame=frame, last_t_s=stamp, steps=1, merge=merge)
        self.events.append(event)
        return event

    def rows(self):
        return [{k: (f'{e[k]:.6f}' if k in ('t_s', 'last_t_s') else e[k]) for k in EVENT_FIELDS}
                for e in self.events]


def classify_vine(state):
    page = state.get('page', 'unknown')
    if page == 'unknown':
        return 'unrecognised', page, state.get('reason', '')
    if page == 'transition':
        return 'waiting', page, ''
    return 'recognised', page, state.get('label', '')


class Native:
    """键鼠替身：照真实 click_client 的顺序先复核、落位、再复核，然后只登记拟执行动作。"""

    def __init__(self, recorder, clock, window):
        self.recorder, self.clock = recorder, clock
        self.hwnd_window, self.target, self.size = window, window.hwnd, (1920, 1080)
        self.point = None
        self.last_action = None

    def check(self):
        pass

    def click_client(self, action, point, guard):
        x, y = point
        if not (0 <= x < 1920 and 0 <= y < 1080):
            raise RuntimeError('目标超出客户区')
        self.point = None
        guard()
        self.point = point
        self.clock.sleep(.045 if action == 'activity_hand' and y in (780, 938, 965) else .09)
        guard()
        self.last_action = self.recorder.add('action', action.removeprefix('activity_'), f'@{x},{y}', merge=False)
        self.clock.sleep(CLICK_HOLD)  # 两种真实驱动都按住 0.06 秒再松开
        return True

    def activity_keys(self, keys, seconds, guard, release_when=None):
        # 复用真实驱动的按键与时长白名单（ChildInputBase.activity_keys）；不在其中的组合按真实驱动一样拒绝。
        from src.child_session_runtime import ChildInputBase
        return ChildInputBase.activity_keys(self, tuple(keys), seconds, guard, release_when)

    def _guarded_activity_keys(self, keys, seconds, guard, release_when):
        self.point = None
        guard()
        # 按住期间时钟前进；release_when 依赖实时画面，回放无法求值，按满时长计。
        self.clock.sleep(seconds)
        guard()
        self.last_action = self.recorder.add('action', 'keys', f"{'+'.join(keys)} {seconds:g}s", merge=False)

    def send_reward_esc(self, guard):
        guard()
        self.last_action = self.recorder.add('action', 'keys', 'esc', merge=False)


def run_vine(frames, features, *, config=None, text=None):
    """红藤：真实 run_activity 循环 + 真实 vine.Player，输入、窗口、记录均为替身。"""
    from unittest.mock import patch
    from src.daily_flow import activities
    from src.daily_flow.actions import acquire_window_lease
    from src.daily_flow.modules import activity_nav, vine

    NS = SimpleNamespace
    window = NS(hwnd=1)
    # check_enabled：持键期间 check_key_runtime 调用的 OK 检查；回放没有暂停或禁用。
    executor = NS(method=NS(hwnd_window=window), _last_frame_time=0, feature_set=features,
                  check_enabled=lambda check_pause=True: None)
    capture = Capture(frames, executor)
    recorder = Recorder(lambda: capture.current)
    native = Native(recorder, capture.clock, window)

    def info_set(key, value):
        if key in STATUS_KEYS:
            recorder.add('waiting', 'status', f'{key}：{value}')
        elif key == '当前操作' and native.last_action is not None:
            native.last_action['detail'] = f"{value} {native.last_action['detail']}"
            native.last_action = None

    # 回放不加载 OCR 模型。给出「读不到文字」的 ocr，使业务代码按实机 OCR 无结果时的规则处理
    # （如手牌分数未确认时不出牌），而不是走无 OCR 的离线兼容分支。
    task = NS(executor=executor, next_frame=capture.next_frame, info_set=info_set, sleep=capture.clock.sleep,
              ocr=lambda *args, **kwargs: [],
              vine_retry={}, config={**VINE_CONFIG, **(config or {}), **VINE_FORCED})

    def make_player():
        player = vine.Player()
        real = player.step

        def step(frame, task, hit):
            state = real(frame, task, hit)
            recorder.add(*classify_vine(state))
            return state
        player.step = step
        return player

    # 领取与商店记录只用内存替身；领取次数固定为 0，不会进入领奖。
    journal = NS(assert_clear=lambda: None, has_pending=lambda: False)
    templates = ['sp_auto_'+k for k in vine.NEEDS]
    _check_templates(features, capture.first_image, templates)
    with acquire_window_lease() as lease, \
            patch.object(activities, 'monotonic', capture.clock.monotonic), \
            patch.object(activity_nav, 'monotonic', capture.clock.monotonic), \
            (patch.object(vine, '_text', side_effect=text) if text else nullcontext()):
        try:
            status = activities.run_activity(task, native, lease, journal, 'vine', make_player, templates)
            recorder.add('stop', 'result', str(status), merge=False)
        except MaterialEnd:
            recorder.add('end', '', '', merge=False)
        except RuntimeError as error:
            if str(error).startswith('缺少活动识别模板'):
                raise ReplayError('识别模板不可用：' + str(error)) from None
            recorder.add('stop', 'error', str(error), merge=False)
    return recorder, capture


TABLE_SCORES = {  # 名称: (模板, 区域, 正常阈值)，与 vine.Player.step 相同
    '手牌数 8/8': ('size', (897, 979, 1031, 1048), .83), '排序按钮': ('order', (282, 853, 431, 946), .82),
    '弃牌按钮整块': ('discard', (623, 653, 719, 725), .81), '规则弹窗': ('rule', (831, 187, 1095, 326), .90),
    '出牌按钮（未激活）': ('play_off', (1164, 657, 1255, 726), .81),
    '出牌按钮（已激活）': ('play', (1164, 657, 1255, 726), .81),
    **{f'弃牌次数 {n}': (f'd{n}', (693, 657, 734, 726), .78) for n in range(5)},
    **{f'出牌次数 {n}（{state}）': (f'{key}{n}', (1228, 657, 1275, 726), .78)
       for key, state in (('p', '未选牌'), ('a', '已选牌')) for n in range(1, 5)}}


def table_images(source, box):
    """单张图片或图片目录，按文件名排序。只用序号指代，不输出文件名。读不出的一张给出 ReplayError，其余照常。"""
    from src.resolution import normalize_frame, unsupported_reason
    source = Path(source)
    if source.is_dir():
        files = sorted(p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    else:
        files = [source] if source.is_file() and source.suffix.lower() in IMAGE_SUFFIXES else []
    if not files:
        raise ReplayError('素材须为图片，或含 PNG/JPEG/BMP/WebP 图片的目录')
    for index, path in enumerate(files):
        where = f'第 {index} 张'
        try:
            base = source.resolve() if source.is_dir() else source.resolve().parent
            image = _imread(_inside(base, path.resolve(), where), where)
            if box is None and image.shape[:2] != CLIENT and not unsupported_reason(image.shape[:2][::-1]):
                image = normalize_frame(image)      # 与任务读帧时相同的归一化
            item = _client(image, box, where)
        except ReplayError as error:
            item = error
        except Exception as error:      # 解码库的报错可能带文件名，只给类型
            item = ReplayError(f'{where}：无法读取（{type(error).__name__}）')
        yield index, item


OFFLINE_ONLY = '（仅离线，实机未启用）'


def table_slots(image, hand_size, hit):
    """逐牌位的读牌结果，不含牌面。改前：牌顶超出容差（#198 之前）或同牌面的牌
    出现第二次（#196 之前）时整手拒绝。"""
    from unittest.mock import patch
    from src.daily_flow.modules import vine_recog, vine_rules
    read = ('已读出', '灰纹牌')
    live = [row['结果'] for row in vine_recog.slot_report(image, hand_size, hit) or ()]
    with patch.object(vine_recog, 'LIVE_REST_COUNTS', new=vine_recog.HAND_COUNTS):
        rows, stopped = vine_recog.slot_report(image, hand_size, hit, measure=True), False
    if hand_size not in vine_rules.LIVE_HAND_COUNTS:
        live = ['实机未启用'] * len(live)
    for row, now in zip(rows or (), live):
        after = row.pop('结果')
        before = '未读到（整手已拒绝）' if stopped else after
        if not stopped and after == '牌顶与牌角位置不一致':
            before = '已读出'
        elif not stopped and row['依据'] == '牌底、牌角和牌身':
            before = '拒绝：牌顶不在抬起或落下的位置'
        elif not stopped and '同牌面' in row:
            before = f"拒绝：与第 {row['同牌面']} 槽牌面相同"
        if hand_size == 10:
            before = '未读（改前不支持 10 张）'
        stopped = stopped or before not in read
        if after in read and now not in read:
            after += OFFLINE_ONLY
        elif after not in read and now in read:
            after = f'{now}（离线规则不采用：{after}，实机未启用）'
        row |= {'改前': before, '改后': after}
    return rows


def table_report(images, features, hand_size=8):
    """逐张给出牌桌证据得分和改前、改后判定。每张都是新的 Player，不沿用上一张。

    改前指 #187、#196、#198 之前：没有弃牌按钮局部复核，手牌中有两张牌面相同或一张牌顶超出容差时整手拒绝。
    #198 的规则对所有张数都试算；实机未启用的张数，读得出时标明「仅离线」。
    10 张手牌在 #193 之前不支持，牌位是推算的，实机也未启用。"""
    from unittest.mock import patch
    from src.daily_flow.activities import Feature, unique_hit
    from src.daily_flow.modules import vine, vine_recog, vine_rules

    def matcher(image, prefix='sp_auto_vine_'):
        def hit(name, x, y, r, b, threshold=.90):
            return unique_hit(image, features, Feature(prefix+name, (x/1920, y/1080, r/1920, b/1080)), threshold)
        return hit

    def judge(image, review, trial=False):
        if hand_size == 10 and not review:
            return {'判定': 'unknown', '原因': '改前不支持 10 张手牌', '弃牌依据': '未确认'}
        hit = matcher(image, 'sp_auto_')

        # 没有 OCR：8 张由模板确认，其余按 --hand-size；分数不核对。
        def text(frame, task, box):
            return f'{hand_size}/{hand_size}' if hand_size != 8 and box[:2] == (897, 979) else ''
        def unique_only(*args):
            data = vine_recog.read_hand(*args)
            known = [c for c in data[0] if c != vine_recog.MASKED] if data else []
            return data if len(set(known)) == len(known) else None
        def pick_unraised(cards, *args):
            # 只核对识别，不评价出牌：不走策略，它在没有比分时不收十一张。
            up = {i for i, y in enumerate(tops) if y is not None and y < 794}
            known = [i for i, c in enumerate(cards) if c != vine_recog.MASKED]
            # 读得出的牌可能都已抬起，此时用其中一张。
            return 'play', tuple(([i for i in known if i not in up] or known)[:1]), '', 0
        started = vine_recog._start(image, hand_size)
        tops = started[0] if started else ()
        player = vine.Player()
        player.strategy.decide = pick_unraised
        # 单帧没有上一次确认的次数。这里取笔画读数本身，实机还须与应有次数一致。
        known = vine_recog.discard_count(image)
        with patch.object(vine, '_text', new=text), \
                patch.object(vine.Player, '_known_discards', new=lambda self: known), \
                (nullcontext() if review else patch.object(vine.Player, '_review_table', new=lambda *args: None)), \
                (nullcontext() if review else patch.object(vine, 'read_hand', new=unique_only)), \
                patch.object(vine_recog, 'LIVE_REST_COUNTS', new=(
                    vine_recog.HAND_COUNTS if trial else vine_recog.LIVE_REST_COUNTS if review else ())), \
                patch.object(vine_rules, 'LIVE_HAND_COUNTS', new=(
                    vine_rules.HAND_COUNTS if trial else vine_rules.LIVE_HAND_COUNTS)):
            try:
                state = player.step(image, SimpleNamespace(), hit)
            except RuntimeError as error:
                state = {'page': 'unknown', 'reason': str(error)}
        return {'判定': '牌桌已确认' if state['page'] == 'hand' else state['page'],
                '原因': state.get('reason') or (f"缺少 {state['missing']}" if state.get('missing') else
                                             '' if state['page'] == 'hand' else '无原因'),
                '弃牌依据': {'template': '整块模板', 'lettering': '局部字样'}.get(player.discard_basis, '未确认')}

    rows, checked = [], False
    for index, image in images:
        if isinstance(image, ReplayError):
            rows.append({'序号': index, '错误': str(image)})
            continue
        if not checked:
            checked = True
            _check_templates(features, image, ['sp_auto_'+k for k in vine.NEEDS])
        scores = {}
        for name, (key, (x, y, r, b), needed) in TABLE_SCORES.items():
            found = features.find_feature(image, 'sp_auto_vine_'+key, threshold=-1, limit=1,
                                          x=x/1920, y=y/1080, to_x=r/1920, to_y=b/1080)
            scores[name] = {'得分': round(float(found[0].confidence), 4) if found else None, '阈值': needed}
        letters = vine_recog.discard_lettering(image)
        scores['弃牌字样边缘'] = {'得分': letters and round(float(letters[0]), 4), '阈值': vine_recog.DISCARD_EDGE}
        scores['弃牌字样对比度'] = {'得分': letters and round(float(letters[1]), 4), '阈值': vine_recog.DISCARD_CONTRAST}
        digit = vine_recog.discard_digit(image)
        scores['弃牌次数笔画'] = {'读数': digit and digit[0], '得分': digit and round(float(digit[1]), 4),
                            '阈值': vine_recog.DIGIT_EDGE, '领先': digit and round(float(digit[2]), 4),
                            '领先阈值': vine_recog.DIGIT_MARGIN, '采用': vine_recog.discard_count(image) is not None}
        after, trial = judge(image, True), judge(image, True, trial=True)
        if after['判定'] != trial['判定'] == '牌桌已确认':
            after = dict(trial, 判定=trial['判定']+OFFLINE_ONLY)
        elif hand_size not in vine_rules.LIVE_HAND_COUNTS:
            after = trial
        row = vine_recog.corner_row(image)
        hints, shown = [], scores['手牌数 8/8']
        eight = shown['得分'] is not None and shown['得分'] >= shown['阈值']
        if eight != (hand_size == 8):
            hints.append(f"画面的手牌数{'像是' if eight else '不像'} 8/8，与 --hand-size {hand_size} 不符，请核对张数后重跑")
        if row and row['牌角位置'] and len(row['牌角位置']) != hand_size:
            hints.append(f"整排找到 {len(row['牌角位置'])} 个牌角，与 --hand-size {hand_size} 不同。"
                         '可能是张数不对、有灰纹牌或遮挡，也可能是牌的大小与模板不同；有缺时，列出的第一个不一定是第 1 张')
        rows.append({'序号': index, '改前': judge(image, False), '改后': after, '提示': hints, **(row or {}),
                     '牌位': table_slots(image, hand_size, matcher(image)), '证据': scores})
    if not checked:
        raise ReplayError('没有一张图片可以读取：' + '；'.join(row['错误'] for row in rows))
    return {'mode': 'vine-table', 'note': '单帧识别对照；分数需 OCR，这里不核对；弃牌次数笔画读数在实机还须与上次确认的次数一致；'
                                          '不代表实机点击', 'images': rows}


# 整块得分低于门槛时，用这些大小逐一重找文字，区分「字号不同」「底图不同」「没有字」。
FIT_SCALES = tuple(round(.85+.01*n, 2) for n in range(31))


def fit_line(image, line, key, limit):
    """在 .85～1.15 倍内找文字笔画最像的大小，再把整块模板缩放到该大小重比。返回 (各项数字, 哪种解释相符)。"""
    import cv2
    from src.daily_flow.modules import vine_prompt
    from src.daily_flow.modules.vine_recog import template_image
    x, y, r, b = line.region
    area = image[y:b, x:r, :3]
    whole = template_image(*key)
    found = [(seen[0], scale) for scale in FIT_SCALES if (seen := vine_prompt.lettering(image, line, (scale,)))]
    if not found or whole is None:
        return None, '模板不可用'
    # 相邻几档得分接近，最高的一档不稳定：取得分接近最高值的各档的平均。
    edge = max(found)[0]
    near = [scale for value, scale in found if value >= edge-.10]
    scale = round(sum(near)/len(near), 3)

    def score(scale):
        size = round(whole.shape[1]*scale), round(whole.shape[0]*scale)
        resized = cv2.resize(whole, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
        return float(cv2.matchTemplate(area, resized, cv2.TM_CCOEFF_NORMED).max())
    now, resized = score(1.), score(scale)
    numbers = {'最像的大小': scale, '该大小的最差一字边缘': round(float(edge), 4), '整块按该大小重比': round(resized, 4)}
    if now >= limit:
        return numbers, '整块已达标'
    if edge < line.edge:
        return numbers, '没有找到这行字（没显示、被挡住、大小超出 .85～1.15 倍或字体不同）'
    if abs(scale-1) <= .01:
        return numbers, '字在且大小相同，底图或颜色不同'
    if resized >= limit:
        return numbers, f'字号不同（约 {scale:g} 倍），按该大小重比即达标'
    return numbers, f'字在，字号约 {scale:g} 倍，按该大小重比仍不达标，底图或颜色也不同'


def prompt_report(images, features):
    """逐张核对「回合开始」「竞秘成功」两种提示页（#241）。每张都是新的 Player；没有接 OCR，区域文字一项不核对。

    改前指只有整块模板；改后加上逐字笔画边缘。"""
    from unittest.mock import patch
    from src.daily_flow.activities import Feature, unique_hit
    from src.daily_flow.modules import vine, vine_prompt
    pages = {'round': '回合开始页', 'round_win': '回合胜利页'}
    start, blank = vine_prompt.START, vine_prompt.BLANK
    needed = {'胜利横幅': vine.WIN_BANNER, '线索栏': vine.WIN_CLUE, '回合开始标题': ('start', start.region, .90),
              '对手得分': vine.ROUND_GOAL, '继续提示': vine.WIN_PROMPT}

    def matcher(image, prefix='sp_auto_'):
        def hit(name, x, y, r, b, threshold=.90):
            return unique_hit(image, features, Feature(prefix+name, (x/1920, y/1080, r/1920, b/1080)), threshold)
        return hit

    def second_proof(image, key, line):
        """直接问实机所用的 Player._reads：成立时返回空，否则返回不采用的原因。不受页面其他标志影响。"""
        player = vine.Player()
        with patch.object(vine, '_text', new=lambda *args: ''):
            try:
                player._reads(image, SimpleNamespace(), matcher(image, 'sp_auto_vine_'), key, line)
            except RuntimeError as error:
                return str(error)
        return player.prompt_refused.get(line.text, '')

    def judge(image, second):
        hit, player = matcher(image), vine.Player()
        with patch.object(vine, '_text', new=lambda *args: ''), \
                (nullcontext() if second else patch.object(vine, 'lettering_confirmed', new=lambda *args: False)):
            try:
                state = player.step(image, SimpleNamespace(), hit)
            except RuntimeError as error:
                return {'判定': 'unknown', '原因': str(error)}
        gap = state.get('gap')
        return {'判定': pages.get(state['page'], state['page']), '原因': '像{}，缺少{}'.format(*gap) if gap else ''}

    rows, checked = [], False
    for index, image in images:
        if isinstance(image, ReplayError):
            rows.append({'序号': index, '错误': str(image)})
            continue
        if not checked:
            checked = True
            _check_templates(features, image, ['sp_auto_'+k for k in vine.NEEDS])
        scores = {}
        for name, (key, (x, y, r, b), limit) in needed.items():
            found = features.find_feature(image, 'sp_auto_vine_'+key, threshold=-1, limit=1,
                                          x=x/1920, y=y/1080, to_x=r/1920, to_y=b/1080)
            scores[name] = {'得分': round(float(found[0].confidence), 4) if found else None, '阈值': limit}
        for name, line in (('回合开始字样', start), ('继续提示字样', blank)):
            seen = vine_prompt.lettering(image, line)
            scores[name] = {'最差一字边缘': seen and round(float(seen[0]), 4), '阈值': line.edge,
                            '最差一字对比度': seen and round(seen[1], 4), '对比度阈值': vine_prompt.CONTRAST,
                            '位置偏差': seen and [seen[2][i]-line.centre[i] for i in (0, 1)],
                            '整块得分下限': line.near, '成立': vine_prompt.lettering_confirmed(image, line)}
        before, after = judge(image, False), judge(image, True)
        marks = {name: scores[name]['得分'] is not None and scores[name]['得分'] >= scores[name]['阈值'] for name in needed}
        looks = {'胜利页': marks['胜利横幅'] or marks['线索栏'], '回合开始页': marks['对手得分']}
        said = []
        for name, line, key, limit in (('继续提示', blank, ('blank', (858, 949), (45, 209, 3)), vine.WIN_PROMPT[2]),
                                       ('回合开始', start, start.template, .90)):
            scores[name+'字样']['大小'], why = fit_line(image, line, key, limit)
            size = scores[name+'字样']['大小']
            if name == '继续提示' and size and size['该大小的最差一字边缘'] < line.edge:
                scores[name]['备注'] = '没有认出文字'       # 字没显示、被挡住、大小差太多或是另一句话
            if name == '继续提示' and any(looks.values()) or looks['回合开始页']:
                said.append(f'{name}：{why}')
        if after['判定'] == 'unknown':
            why_not = {name: '' if marks[name] else second_proof(image, key, line)
                       for name, key, line in (('回合开始标题', 'start', start), ('继续提示', 'blank', blank))}
            shown = marks | {name: not why for name, why in why_not.items()}

            def shortfall(name):
                got, why = scores[name]['得分'], why_not.get(name)
                line = {'回合开始标题': start, '继续提示': blank}.get(name)
                if why == 'floor' and scores[{start: '回合开始字样', blank: '继续提示字样'}[line]]['成立']:
                    return f'{name}整块 {got}/{line.near:.2f}（字样已核对，低于下限）'
                note = '有规则弹窗' if why == 'rule' else scores[name].get('备注')
                return f"{name} {got}/{scores[name]['阈值']}" + (f'（{note}）' if note else '')
            wanted = {'回合胜利页': ('胜利横幅', '线索栏', '继续提示'), '回合开始页': ('回合开始标题', '对手得分', '继续提示')}
            like = [names for (name, names), seen in zip(wanted.items(), looks.values()) if seen] or wanted.values()
            lacking = [shortfall(name) for name in dict.fromkeys(n for names in like for n in names) if not shown[name]]
            if lacking:
                said = (said or ['没有这两页的标志']) + ['未达标：' + '、'.join(lacking)]
                after['原因'] = after['原因'] or said[-1]
        rows.append({'序号': index, '说明': '；'.join(said) or '没有这两页的标志', '改前': before, '改后': after, '证据': scores})
    if not checked:
        raise ReplayError('没有一张图片可以读取：' + '；'.join(row['错误'] for row in rows))
    return {'mode': 'vine-prompt', 'note': '单帧识别对照；没有接 OCR，实机还会在字样不成立时复读整句文字；不代表实机点击',
            'images': rows}


def _check_templates(features, image, templates):
    """回放开始前核对模板与画面尺寸。失败属于环境问题（退出码 2），不是业务上的停止，不能当作对照基线。"""
    try:
        ready = bool(features.check_size(image)) and all(features.feature_exists(k) for k in templates)
    except Exception as error:
        raise ReplayError(f'识别模板不可用：检查模板时出错（{type(error).__name__}）') from None
    if not ready:
        raise ReplayError('识别模板不可用：缺少红藤模板或画面尺寸不符，请用完整的仓库或安装目录运行')


def run_combat(frames, features, config):
    """战斗：逐帧调用真实 Player.step 与 Decision（tools/combat_replay.prompt_steps），只记拟派发。"""
    from tools.combat_replay import prompt_steps
    holder = {'at': (None, None)}
    recorder = Recorder(lambda: holder['at'])
    count = 0
    rows = prompt_steps(frames, features, config)
    while True:
        try:
            row = next(rows, None)
        except ValueError as error:
            if str(error) != 'templates not loaded':  # combat_replay.prompt_steps 的模板未加载
                raise
            raise ReplayError('战斗识别模板不可用：templates not loaded') from None
        if row is None:
            break
        count += 1
        holder['at'] = (row['frame'], float(row['t_s']))
        action, page = row['action'], row['page']
        if row['error']:
            # 实机中该异常会停止战斗任务；回放记为明确停止后继续，便于统计。
            recorder.add('stop', 'error', row['error'])
        elif action:
            # 普攻是持续按住，连续帧合并为一段；其他动作每次单独记录，重复派发可见。
            recorder.add('action', page, action, merge=action == 'attack')
        elif page == 'unknown':
            recorder.add('unrecognised', page, '')
        elif row['parry'] or row['dodge']:
            recorder.add('waiting', page, 'parry' if row['parry'] else 'dodge')
        else:
            recorder.add('recognised', page, '')
    if not count:
        raise ReplayError('所选时间段内没有可用帧')
    recorder.add('end', '', '', merge=False)
    return recorder, SimpleNamespace(read=count, skipped=0)


# ---------- 预期与差异 ----------

def read_expected(path):
    """预期事件 CSV。手写文件只需 kind,page,detail，page/detail 为空或 * 时不比；
    上次输出的事件 CSV（表头含 seq 和 steps）逐项精确比较，空值也是一个值。"""
    rows = _read_csv(path, '预期事件')
    if rows and 'kind' not in rows[0]:
        raise ReplayError('预期事件 CSV 需含 kind 列')
    recorded = bool(rows) and all(k in rows[0] for k in ('seq', 'steps'))
    expected = []
    for number, row in enumerate(rows):
        kind = (row.get('kind') or '').strip()
        if kind not in KINDS:
            raise ReplayError(f'预期事件第 {number} 行：kind 须为 {"/".join(KINDS)}')
        item = dict(kind=kind, page=(row.get('page') or '').strip(), detail=(row.get('detail') or '').strip(),
                    exact=recorded)
        if recorded:
            try:
                item['steps'] = int(row['steps'])
            except (TypeError, ValueError):
                raise ReplayError(f'预期事件第 {number} 行：steps 须为整数') from None
        expected.append(item)
    return expected


def _same(actual, wanted, steps_tolerance=None):
    def field(name):
        value = wanted[name]
        return (not wanted.get('exact') and value in ('', '*')) or actual[name].strip() == value
    if actual['kind'] != wanted['kind'] or not field('page') or not field('detail'):
        return False
    return (steps_tolerance is None or 'steps' not in wanted
            or abs(actual['steps'] - wanted['steps']) <= steps_tolerance)


def first_difference(events, expected, kinds=None, steps_tolerance=None):
    """按顺序比较（只比 kinds 中的类别）。全部一致返回 None，否则给出首个不一致的位置。
    steps_tolerance 给出时，与上次输出的事件比较合并读帧次数，允许相差不超过该值。"""
    kinds = set(kinds or KINDS)
    actual = [e for e in events if e['kind'] in kinds]
    wanted = [e for e in expected if e['kind'] in kinds]
    for i in range(max(len(actual), len(wanted))):
        a = actual[i] if i < len(actual) else None
        w = wanted[i] if i < len(wanted) else None
        if a is None or w is None or not _same(a, w, steps_tolerance):
            out = dict(index=i, expected=w and {k: w[k] for k in ('kind', 'page', 'detail', 'steps') if k in w})
            out['actual'] = a and {k: a[k] for k in ('kind', 'page', 'detail', 'steps', 'frame', 't_s', 'seq')}
            return out
    return None


def summary(mode, source_type, recorder, capture, *, start, end, every, expected=None, kinds=None,
            steps_tolerance=None):
    events = recorder.events
    counts = {k: sum(1 for e in events if e['kind'] == k) for k in KINDS}
    final = events[-1] if events else None
    result = dict(
        mode=mode, source=source_type, frame_unit='解码帧序号，从 0 起', time_unit='秒（素材时间戳）',
        start_s=start, end_s=end, every=every, frames_read=capture.read, frames_skipped=capture.skipped,
        events=len(events), counts=counts,
        actions=[dict(frame=e['frame'], t_s=e['t_s'], page=e['page'], detail=e['detail'])
                 for e in events if e['kind'] == 'action' and e['detail'] != 'attack'],
        outcome=final and dict(kind=final['kind'], page=final['page'], detail=final['detail'],
                               frame=final['frame'], t_s=final['t_s']),
    )
    if mode == 'combat':
        result['attack_segments'] = sum(1 for e in events if e['kind'] == 'action' and e['detail'] == 'attack')
    if expected is not None:
        diff = first_difference(events, expected, kinds, steps_tolerance)
        result.update(compared=sorted(set(kinds or KINDS)), matched=diff is None, first_difference=diff)
    return result


# ---------- 命令行 ----------

def _features():
    try:
        from tools.combat_replay import load_features
        return load_features(ROOT)
    except ImportError as error:
        raise ReplayError(f'缺少 ok-script（FeatureSet）：{error.name or error}。请在装有 ok-script 3.0.26 的环境运行。') from None


def main(argv=None, *, features=None, text=None):
    """退出码：0 完成（或与预期一致），1 与预期不一致，2 素材、依赖、参数或其他错误。"""
    from src.daily_flow.modules.vine_rules import HAND_COUNTS
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('mode', choices=('vine', 'vine-table', 'vine-prompt', 'combat'))
    parser.add_argument('source', type=Path, help='录像、图片目录或清单 CSV')
    parser.add_argument('--client', nargs=4, type=int, metavar=('X', 'Y', 'W', 'H'),
                        help='1920×1080 客户区裁切框；录像必填')
    parser.add_argument('--fps', type=float, help='图片目录的帧率（帧/秒）')
    parser.add_argument('--hand-size', type=int, choices=HAND_COUNTS, default=8, help='vine-table：手牌数（默认 8）')
    parser.add_argument('--start', type=float, default=0.0, help='起始时间（秒，含）')
    parser.add_argument('--end', type=float, help='结束时间（秒，不含）')
    parser.add_argument('--every', type=int, default=1, help='时间段内每 N 帧取一帧')
    parser.add_argument('--events', type=Path, help='写出事件 CSV（新文件，不覆盖）')
    parser.add_argument('--expect', type=Path, help='预期事件 CSV；输出首个不一致位置')
    parser.add_argument('--compare', nargs='+', choices=tuple(KINDS), help='只比较这些类别（默认全部）')
    parser.add_argument('--steps-tolerance', type=int, metavar='N',
                        help='预期为上次输出的事件 CSV 时，合并读帧次数允许相差 N 以内（默认不比较）')
    parser.add_argument('--debug', action='store_true', help='意外错误时显示完整回溯（可能含本机路径）')
    parser.add_argument('--enable', nargs='+', choices=('parry', 'dodge', 'attack'),
                        default=['parry', 'dodge', 'attack'], help='combat：开启的选项')
    args = parser.parse_args(argv)
    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
    except ImportError as error:
        parser.error(f'缺少依赖 {error.name}：请在装有 numpy 与 opencv-python-headless 的 Python 3.12 环境运行')
    if args.events and os.path.lexists(args.events):
        parser.error('事件文件已存在，不覆盖；请换一个新文件名')
    if args.events and not args.events.parent.resolve().is_dir():
        parser.error('事件文件所在目录不存在，请先创建')
    if args.steps_tolerance is not None and args.steps_tolerance < 0:
        parser.error('--steps-tolerance 须为非负整数')
    # ok-script 默认把日志（含模板目录的完整路径）写到标准输出。回放期间停用 ok 日志器，只输出 JSON 摘要。
    import logging
    ok_log = logging.getLogger('ok')
    was_disabled, ok_log.disabled = ok_log.disabled, True
    try:
        if args.mode == 'vine-table':
            _emit(json.dumps(table_report(table_images(args.source, args.client), features or _features(),
                                          args.hand_size), ensure_ascii=False, indent=1))
            return 0
        if args.mode == 'vine-prompt':
            _emit(json.dumps(prompt_report(table_images(args.source, args.client), features or _features()),
                             ensure_ascii=False, indent=1))
            return 0
        expected = read_expected(args.expect) if args.expect else None
        source_type, frames = open_material(args.source, fps=args.fps, box=args.client)
        frames = select(frames, args.start, args.end, args.every)
        if features is None:
            features = _features()
        if args.mode == 'vine':
            recorder, capture = run_vine(frames, features, text=text)
        else:
            from src.daily_flow.modules import combat
            config = {combat.OPTIONAL['parry']: 'parry' in args.enable,
                      combat.OPTIONAL['dodge']: 'dodge' in args.enable,
                      combat.ATTACK: 'attack' in args.enable, '大招 Q': False, '技能 E': False}
            recorder, capture = run_combat(frames, features, config)
        result = summary(args.mode, source_type, recorder, capture, start=args.start, end=args.end,
                         every=args.every, expected=expected, kinds=args.compare,
                         steps_tolerance=args.steps_tolerance)
        if args.events:
            from tools.combat_replay import _export
            _export(args.events, recorder.rows(), EVENT_FIELDS)
    except ReplayError as error:
        print(f'错误：{error}', file=sys.stderr)
        return 2
    except FileNotFoundError:
        print('错误：找不到素材或预期事件文件', file=sys.stderr)
        return 2
    except FileExistsError:
        print('错误：事件文件已被其他程序创建，未覆盖', file=sys.stderr)
        return 2
    except Exception as error:
        if args.debug:
            raise
        # 异常文本可能含本机路径，默认只给类型；需要回溯时加 --debug。
        print(f'错误：回放意外中止（{type(error).__name__}），未输出结果。加 --debug 可查看回溯。', file=sys.stderr)
        return 2
    finally:
        ok_log.disabled = was_disabled
    _emit(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if expected is not None and not result['matched'] else 0


def _emit(text):
    """摘要一律以 UTF-8 写出。Windows 管道的标准输出常为 cp1252/cp936，-I 下 PYTHONIOENCODING 不生效，
    直接 print 中文会 UnicodeEncodeError；ok-script 又把未捕获异常写进日志，表现为退出码 1、标准错误为空。"""
    stream = sys.stdout
    buffer = getattr(stream, 'buffer', None)
    if buffer is None:  # StringIO 等文本流
        stream.write(text + '\n')
        return
    stream.flush()
    buffer.write((text + '\n').encode('utf-8'))
    buffer.flush()


if __name__ == '__main__':
    sys.exit(main())
