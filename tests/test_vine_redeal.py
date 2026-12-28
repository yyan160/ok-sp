"""#78 红藤弃牌后新手牌已发齐：8/8 边缘漏读的交叉核对与有界第二帧确认。

仅合成测试：画面用项目清单内的牌角拼合（tests.test_vine_recog._frame），牌桌标志与按钮数字
用 OK FeatureSet 替身按给定分数和阈值返回，分数取维护者离线测得的量级（size≈.819、
d3≈.81、p4≈.93）。时钟、窗口与截图均为替身，FrameGate 与 run_activity 为真实实现。
"""
from collections import defaultdict
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.modules import vine
from src.daily_flow.modules.vine_recog import card_center_x
from src.daily_flow.modules.vine_rules import RANKS
from tests.test_vine_recog import _frame

SIZE_BOX = (897, 979, 1031, 1048)
SCORE_BOX = (1496, 137, 1896, 181)
H0 = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
DISCARD = (0, 1, 2)
H1 = ('jY', 'tR', '9B', '8G', '7Y', '6R', '5B', '4G')
H2 = ('jY', 'tR', '9B', '8G', '7Y', '6R', '5B', '3G')
NINE = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y', '6R')
TABLE = {'order': .9, 'discard': .9}
# 弃牌前：已抬起 3 张，8/8、弃牌 4、出牌 4 都清晰。
BEFORE = dict(TABLE, size=.9, play=.9, a4=.93, d4=.9)
# 弃牌后新手牌：8/8 模板边缘漏读、弃牌 3 需第二档复核、出牌 4 清晰。
AFTER = dict(TABLE, size=.819, play_off=.9, p4=.93, d3=.81)
AFTER_NO_D = {k: v for k, v in AFTER.items() if k != 'd3'}


class Scene:
    def __init__(self, cards=(), selected=(), marks=None, text=None):
        self.cards, self.selected = tuple(cards), tuple(selected)
        self.marks = dict(marks or {})
        self.text = dict(text or {})
        self.base = _frame(self.cards, self.selected) if self.cards else np.zeros((1080, 1920, 3), np.uint8)

    def score(self, key, box):
        if len(key) == 2 and key[0] in 'rs' and key[1] in RANKS:
            n = len(self.cards)
            for i, card in enumerate(self.cards):
                slot = 546+110*i if n == 8 else 534+98*i
                if box[0]+33 == slot and key == ('s' if i in self.selected else 'r')+card[0]:
                    return .9
            return None
        return self.marks.get(key)


BLANK = Scene()


class Features:
    """OK FeatureSet 替身，只实现 unique_hit 用到的接口；按阈值返回区域内单个命中。"""

    def __init__(self, scene_of):
        self.scene_of = scene_of
        mat = np.tile((np.arange(8, dtype=np.uint8)*30)[None, :, None], (8, 1, 3))
        self.feature_dict = defaultdict(lambda: NS(mat=mat))
        self.log = []

    def check_size(self, frame):
        return True

    def feature_exists(self, name):
        return True

    def find_feature(self, frame, name, threshold=0, x=0, y=0, to_x=1, to_y=1, limit=2, **kw):
        box = (round(x*1920), round(y*1080), round(to_x*1920), round(to_y*1080))
        self.log.append((name.removeprefix('sp_auto_vine_'), threshold))
        score = self.scene_of(frame).score(name.removeprefix('sp_auto_vine_'), box)
        if score is None or score < threshold:
            return []
        cx, cy = (box[0]+box[2])//2, (box[1]+box[3])//2
        return [NS(x=cx-2, y=cy-2, width=4, height=4, center=lambda: (cx, cy))]


def text_of(scene_of):
    def text(frame, task, box):
        scene = scene_of(frame)
        if box[:2] == SCORE_BOX[:2]:
            return scene.text.get('score', '我方1200对方8000' if scene.cards else '')
        if box == SIZE_BOX:
            return scene.text.get('size', '')
        return ''
    return text


def fixed_choice(*args):
    return ('discard', DISCARD, '弃牌', 0)


class Harness:
    """run_activity 真实循环 + 真实 vine.Player。弃牌后按相对时间给出画面。"""

    def __init__(self, test, after, *, timeout=120, same_object=False, size=(1920, 1080), reuse=False):
        self.test, self.after = test, after
        self.clock = NS(now=0.)
        self.submitted_at = None
        self.inputs = []
        self.frames = {}
        self.same_object = same_object
        # size：客户区尺寸，原始截图按此缩放后由 FrameGate 归一化；reuse：同一 Scene 对象复用同一原始截图对象。
        self.size, self.reuse, self.raws = tuple(size), reuse, {}
        self.last_scene = None
        # 截图前调用，可模拟截图本身耗时（推进假时钟）。
        self.on_capture = None
        # 点击前调用，可模拟指针移动耗时。
        self.before_click = None
        self.window = NS(hwnd=5)
        self.executor = NS(method=NS(hwnd_window=self.window), _last_frame_time=0,
                           feature_set=Features(self.scene_of))
        self.native = NS(hwnd_window=self.window, target=5, size=self.size, check=Mock(),
                         click_client=Mock(side_effect=self.click))
        self.task = NS(executor=self.executor, next_frame=self.capture, info_set=Mock(),
                       sleep=Mock(side_effect=self.sleep), vine_retry={},
                       config={'总超时（秒）': timeout, '末关额外次数': 0, '当前关为末关': False,
                               '通关后进入下一关': False})
        self.player = None
        self.last = None

    def sleep(self, seconds):
        self.clock.now += seconds

    def scene_of(self, frame):
        # 非 1080p 时识别用的是归一化后的新数组；读帧与识别按顺序进行，取最近一次截图的画面。
        entry = self.frames.get(id(frame))
        return entry[1] if entry else self.last_scene

    def current(self):
        if self.submitted_at is None:
            return Scene(H0, DISCARD, BEFORE)
        if len(self.inputs) > 1:
            return Scene(marks={'notice': .95})
        return self.after(self.clock.now - self.submitted_at)

    def capture(self):
        self.executor._last_frame_time += 1
        if self.on_capture:
            self.on_capture(self)
        if self.same_object and self.last is not None and self.submitted_at is not None:
            return self.last
        scene = self.current()
        if self.reuse and id(scene) in self.raws:
            frame = self.raws[id(scene)][1]
        else:
            import cv2
            frame = scene.base.copy() if self.size == (1920, 1080) else cv2.resize(scene.base, self.size)
            if self.reuse:
                self.raws[id(scene)] = (scene, frame)
        self.frames = {k: v for k, v in list(self.frames.items())[-3:]}
        self.frames[id(frame)] = (frame, scene)
        self.last, self.last_scene = frame, scene
        return frame

    def click(self, key, point, guard):
        if self.before_click:
            self.before_click(self)
        guard()
        self.inputs.append((key, point))
        if self.submitted_at is None:
            self.submitted_at = self.clock.now

    def make_player(self):
        self.player = vine.Player()
        self.player.strategy.decide = fixed_choice
        return self.player

    def run(self):
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: self.clock.now), \
                patch.object(vine, '_text', new=text_of(self.scene_of)), \
                acquire_window_lease() as lease:
            return run_activity(self.task, self.native, lease, NS(assert_clear=Mock()), 'vine',
                                self.make_player, ())

    def rereads_seen(self):
        return sum(1 for c in self.task.info_set.call_args_list if c.args[0] == '重新识别')

    def statuses(self):
        return [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == '牌局状态']


DISCARD_CLICK = ('activity_hand', (601, 692))
SELECT_FIRST = ('activity_hand', (card_center_x(8, 0), 965))


def timeline(arrive, scene):
    return lambda t: scene if t >= arrive else BLANK


class RedealLoopTests(unittest.TestCase):
    def test_discard_without_a_table_keeps_its_30_second_limit(self):
        h = Harness(self, lambda t: BLANK)
        self.assertIn('画面未恢复', h.run())
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertGreaterEqual(h.clock.now - h.submitted_at, 30)
        self.assertLess(h.clock.now - h.submitted_at, 30.5)

    def test_late_first_full_read_confirms_on_independent_frame_without_rediscard(self):
        # 新手牌 17.65 秒出现，前两次读数弃牌数字未读出；首份有效读数已过 18 秒，由第二帧确认继续。
        # 读数不全由画面给出，不依赖数字阈值档位（与 #37 的阈值调整无关）。
        times = []

        def after(t):
            if t < 17.65:
                return BLANK
            times.append(t)
            return Scene(H1, (), AFTER_NO_D if len(times) <= 2 else dict(AFTER, d3=.9))
        h = Harness(self, after)
        result = h.run()
        self.assertIn('确认提示', result)
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        # 两次不全、首份有效读数、独立第二帧确认、点选前的稳定复读，共 5 帧。
        self.assertEqual(len(times), 5)
        self.assertGreater(times[2], 18)
        self.assertLess(times[3], times[2] + 2)
        statuses = '；'.join(h.statuses())
        self.assertIn('剩余次数未确认', statuses)
        self.assertIn('等待第二帧确认', statuses)
        for secret in ('我方', '1200', 'jY', '8/8'):
            self.assertNotIn(secret, statuses)

    def test_measured_scores_continue_within_original_wait(self):
        # 维护者离线量级：size≈.819、d3≈.81、p4≈.93，新手牌接近 18 秒才出现。
        times = []

        def after(t):
            if t < 17.65:
                return BLANK
            times.append(t)
            return Scene(H1, (), AFTER)
        h = Harness(self, after)
        result = h.run()
        self.assertIn('确认提示', result)
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        # 弃牌数字在原 18 秒等待内逐档复核，第二帧紧随其后，不再追加整轮重识别。
        self.assertLess(times[-1], 18.6)

    def test_old_hand_unchanged_counter_or_flash_never_authorizes_next_input(self):
        cases = {
            'old_cards': Scene(H0, (), dict(AFTER, d3=.9)),
            'counter_not_spent': Scene(H1, (), dict(TABLE, size=.9, play_off=.9, p4=.93, d4=.9)),
            'button_conflict': Scene(H1, (), dict(AFTER, d3=.9, d2=.9)),
        }
        for name, scene in cases.items():
            with self.subTest(name):
                h = Harness(self, timeline(17.65, scene))
                result = h.run()
                self.assertEqual(h.inputs, [DISCARD_CLICK])
                self.assertIn('停止', result)
                # 弃牌没有计分演出，旧牌仍按原期限。只差次数时也不延长。
                limit = 20 if name == 'button_conflict' else 30
                self.assertLess(h.clock.now - h.submitted_at, limit+.5)
        with self.subTest('flash'):
            h = Harness(self, lambda t: Scene(H1, (), dict(AFTER, d3=.9)) if 17.6 <= t < 17.8 else BLANK)
            result = h.run()
            self.assertEqual(h.inputs, [DISCARD_CLICK])
            self.assertIn('画面未恢复', result)
            self.assertIn('过场', result)

    def test_alternating_reads_time_out_as_waiting_for_second_frame(self):
        one, two = Scene(H1, (), dict(AFTER, d3=.9)), Scene(H2, (), dict(AFTER, d3=.9))

        def after(t):
            if t < 17.5:
                return BLANK
            return one if round((t-17.5)/.2) % 2 == 0 else two
        h = Harness(self, after)
        result = h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertIn('等待第二帧确认超时', result)
        # 每份新候选都重新起算，但封顶于 18 秒等待加 2 秒确认（容一个 .2 秒读帧间隔）。
        self.assertLessEqual(h.clock.now - h.submitted_at, 20.25)

    def test_count_phase_timeout_is_reported(self):
        h = Harness(self, timeline(3, Scene(H1, (), dict(AFTER, size=.7))))
        result = h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertIn('手牌数量未确认', result)
        self.assertIn('复核 0 次', result)

    def test_counter_phase_timeout_keeps_reason_and_review_count(self):
        h = Harness(self, timeline(3, Scene(H1, (), dict(AFTER, d3=.7))))
        result = h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertIn('出牌或弃牌剩余次数未读全', result)
        self.assertIn('剩余次数未确认', result)
        self.assertIn('已重新识别 3 次', result)
        self.assertIn('等待中复核 3 次', result)

    def test_stale_picture_breaks_hand_receipt_pair(self):
        h = Harness(self, timeline(0, Scene(H1, (), dict(AFTER, d3=.9, size=.9))))
        reads = []

        def stall(game):
            if game.submitted_at is not None and len(game.inputs) == 1:
                reads.append(game.player.receipts)
                if len(reads) == 2:
                    game.executor._last_frame_time -= 1

        h.on_capture = stall
        h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        self.assertEqual(reads[:4], [0, 0, 0, 0])

    def test_same_cached_frame_stops_reading(self):
        h = Harness(self, timeline(0, Scene(H1, (), AFTER)), same_object=True)
        with self.assertRaisesRegex(RuntimeError, '重复画面'):
            h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])

    def test_total_timeout_takeover_and_focus_loss_still_apply_while_confirming(self):
        one, two = Scene(H1, (), dict(AFTER, d3=.9)), Scene(H2, (), dict(AFTER, d3=.9))

        def after(t):
            if t < 17.5:
                return BLANK
            return one if round((t-17.5)/.2) % 2 == 0 else two
        h = Harness(self, after, timeout=19)
        self.assertIn('本次任务总时限已到', h.run())
        self.assertEqual(h.inputs, [DISCARD_CLICK])

        h = Harness(self, after)
        def takeover():
            if h.submitted_at is not None and h.clock.now - h.submitted_at > 18.2:
                raise RuntimeError('用户接管')
        h.task.check_runtime = takeover
        with self.assertRaisesRegex(RuntimeError, '用户接管'):
            h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])

        from src.daily_flow.window_retry import WindowTemporarilyBlocked
        h = Harness(self, after)
        def blocked():
            if h.submitted_at is not None and h.clock.now - h.submitted_at > 18.2:
                raise WindowTemporarilyBlocked('窗口失焦')
        h.native.check = Mock(side_effect=blocked)
        result = h.run()
        self.assertIn('失焦', result)
        self.assertEqual(h.inputs, [DISCARD_CLICK])


class ReviewFollowUpTests(unittest.TestCase):
    """独立审查后的回归：原始截图身份、复核只放宽按钮数字且不高于原阈值、候选更换后的确认窗口。"""

    def test_same_raw_capture_is_not_a_second_read_at_any_client_size(self):
        for size in ((1920, 1080), (2560, 1440), (3840, 2160)):
            for reuse in (True, False):
                with self.subTest(size=size, same_raw=reuse):
                    new, gap, calls = Scene(H1, (), dict(AFTER, d3=.9, size=.9)), Scene(), []

                    def after(t):
                        if t < 3:
                            return Scene()
                        if not reuse:
                            return Scene(H1, (), dict(AFTER, d3=.9, size=.9))
                        # 同一原始截图对象 A、空白、再次 A……（时间戳照常前进，FrameGate 只比相邻帧）。
                        calls.append(t)
                        return new if len(calls) % 2 else gap
                    h = Harness(self, after, size=size, reuse=reuse)

                    def hand(frame, hit, count=8):
                        scene = h.last_scene
                        return (scene.cards, scene.selected) if scene.cards and count == len(scene.cards) else None
                    with patch.object(vine, 'read_hand', new=hand):
                        result = h.run()
                    if reuse:
                        # 同一原始截图不能确认弃牌回执；外层也不会点击。
                        self.assertEqual(h.inputs, [DISCARD_CLICK])
                        self.assertIsNotNone(h.player._submitted)
                        self.assertIn('停止', result)
                    else:
                        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])

    def test_in_wait_review_never_raises_a_digit_threshold_above_its_base(self):
        # 模拟按钮数字基准阈值低于重读下限（如 #37 的 .78）：等待内复核不得反而抬高阈值。
        real = vine._one
        seen = []

        def base78(hit, keys, prefix, region, threshold):
            return real(hit, keys, prefix, region, .78)

        def after(t):
            if t < 3:
                return Scene()
            seen.append(t)
            return Scene(H1, (), dict(AFTER, size=.9, d3=.775 if len(seen) == 1 else .785))
        h = Harness(self, after)
        with patch.object(vine, '_one', new=base78):
            h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])

    def test_in_wait_review_relaxes_counter_digits_only(self):
        def after(t):
            return Scene(H1, (), AFTER) if t >= 17.65 else Scene()
        h = Harness(self, after)
        h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        log = h.executor.feature_set.log
        ranks = {th for key, th in log if len(key) == 2 and key[0] in 'rs' and key[1] in RANKS}
        digits = {th for key, th in log if key == 'd3'}
        self.assertEqual(ranks, {.825})
        self.assertLess(min(digits), .84)
        self.assertLessEqual(max(digits), .84)

    def test_new_candidate_rearms_the_bounded_second_frame_window(self):
        good = dict(AFTER, d3=.9)
        for early in (False, True):
            with self.subTest(early_flash=early):
                def after(t):
                    if early and 3 <= t < 3.15:
                        return Scene(H2, (), good)
                    return Scene(H1, (), good) if t >= 17.95 else Scene()
                h = Harness(self, after)
                h.run()
                self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])


class LateConfirmationTests(unittest.TestCase):
    """维护者复核：新手牌确认总期限（提交后 18 秒 + 2 秒）不能因识别成功而失效。"""

    def late_run(self, first_candidate_at, confirm_at=None):
        """17.7 秒起不同候选逐帧交替（每份都重新起算确认窗口），first_candidate_at 起才是稳定的新手牌；
        confirm_at 给出时，首份稳定候选之后的下一次截图拖到该时刻才返回。"""
        good = dict(AFTER, d3=.9)
        others, served = [], []

        def after(t):
            if t < 17.7:
                return Scene()
            if t < first_candidate_at:
                others.append(t)
                return Scene(H2 if len(others) % 2 else H0[3:]+('6R', '5B', '2G'), (), good)
            served.append(t)
            return Scene(H1, (), good)
        h = Harness(self, after)

        def slow(h):
            if confirm_at is not None and len(served) == 1 and h.clock.now - h.submitted_at < confirm_at:
                h.clock.now = h.submitted_at + confirm_at
        h.on_capture = slow
        return h, h.run(), served

    def test_confirmation_arriving_after_deadline_is_not_accepted(self):
        h, result, served = self.late_run(19.8, confirm_at=20.2)
        self.assertGreaterEqual(len(served), 2, result)
        self.assertGreaterEqual(served[0], 19.8)
        self.assertGreaterEqual(served[1], 20.2)
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertIn('停止', result)

    def test_confirmation_inside_deadline_still_continues(self):
        h, result, served = self.late_run(19.0)
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        self.assertLess(served[-1], 20)

    def test_click_after_confirmation_inside_deadline_is_not_judged_by_old_deadline(self):
        # #146：新手牌已在 20 秒期限内由两张新帧确认，回执即被消费；之后指针移动越过 20 秒，
        # 选牌仍经发送前新帧复核，不再按上一手的期限停止。期限内未确认的情况见上面两项。
        def after(t):
            return Scene(H1, (), dict(AFTER, d3=.9)) if t >= 19.0 else (Scene() if t < 17.7 else Scene(H2, (), dict(AFTER, d3=.9)))
        h = Harness(self, after)

        def slow(h):
            if h.submitted_at is not None and h.clock.now - h.submitted_at < 20.05:
                h.clock.now = h.submitted_at + 20.05
        h.before_click = lambda h: h.submitted_at is not None and slow(h)
        try:
            result = h.run()
        except RuntimeError as error:
            result = str(error)
        self.assertIn('确认提示', result)
        self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])
        self.assertTrue(any(s.startswith('新手牌已确认') for s in h.statuses()))

    def test_generic_reread_cannot_accept_a_late_frame(self):
        # 数字持续读不出，从原等待落入通用重读；重读中首次读全，下一次截图 20.2 秒才返回。
        for late in (True, False):
            with self.subTest(late=late):
                readable = []

                def after(t):
                    if t < 3:
                        return Scene()
                    if t >= 19.3:
                        readable.append(t)
                        return Scene(H1, (), dict(AFTER, d3=.9))
                    return Scene(H1, (), AFTER_NO_D)
                h = Harness(self, after)

                def slow(h):
                    if late and len(readable) == 1 and h.clock.now - h.submitted_at < 20.2:
                        h.clock.now = h.submitted_at + 20.2
                h.on_capture = slow
                result = h.run()
                self.assertGreater(len(readable), 1)
                self.assertGreater(h.rereads_seen(), 0)
                if late:
                    self.assertEqual(h.inputs, [DISCARD_CLICK])
                    self.assertIn('停止', result)
                else:
                    self.assertEqual(h.inputs, [DISCARD_CLICK, SELECT_FIRST])

    def test_generic_reread_stops_at_deadline_even_with_rereads_left(self):
        # 数字一直读不出，且重识别次数设为 5：过了提交后 20 秒不再继续重读。
        h = Harness(self, lambda t: Scene() if t < 3 else Scene(H1, (), AFTER_NO_D))
        h.task.vine_retry = {'红藤重新识别次数': 5}
        result = h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        self.assertIn('超过提交后 20 秒', result)
        self.assertLess(h.clock.now - h.submitted_at, 20.7)

    def test_reached_counter_review_does_not_blur_a_clear_counter(self):
        # 等待中复核已到第 3 档后，清晰的 d3 .90 与错误的 d2 .80 仍按原阈值唯一读出 3。
        # 原阈值固定为主线的 .84，使本用例不随 #37 的阈值调整改变含义。
        real = vine._one
        checker = SizeCrossCheckTests()

        def read(marks):
            player = vine.Player()
            player.counter_pass = 3
            with patch.object(vine, '_one', new=lambda hit, keys, prefix, region, threshold:
                              real(hit, keys, prefix, region, .84)):
                return checker.step(Scene(H1, (), marks), player)
        state = read(dict(AFTER, d3=.9, d2=.8))
        self.assertEqual((state.get('page'), state.get('discards')), ('hand', 3))
        # 原阈值读不出时仍可用复核档位；两档都含多个数字时拒绝。
        self.assertEqual(read(AFTER).get('discards'), 3)
        self.assertEqual(read(dict(AFTER, d3=.81, d2=.80)).get('reason'), '出牌或弃牌剩余次数未读全')


class SizeCrossCheckTests(unittest.TestCase):
    def step(self, scene, player=None, frame=None):
        frame = scene.base.copy() if frame is None else frame
        player = player or vine.Player()
        player.strategy.decide = fixed_choice
        hit_features = Features(lambda f: scene)

        def hit(name, x, y, r, b, threshold=.90):
            found = hit_features.find_feature(frame, 'sp_auto_'+name, threshold, x/1920, y/1080, r/1920, b/1080)
            return (found[0].x+2, found[0].y+2) if found else None
        with patch.object(vine, '_text', new=text_of(lambda f: scene)):
            return player.step(frame, None, hit)

    def test_eight_of_eight_edge_miss_is_cross_checked(self):
        state = self.step(Scene(H1, (), AFTER | {'d3': .9}))
        self.assertEqual((state['page'], state.get('hand_size'), state.get('cards')), ('hand', 8, H1))
        self.assertEqual(state.get('click'), SELECT_FIRST[1])
        self.assertEqual(self.step(Scene(H1, (), AFTER | {'d3': .9}, {'size': '8/8'}))['page'], 'hand')

    def test_edge_read_rejects_residual_blurred_or_conflicting_count(self):
        base = AFTER | {'d3': .9}
        rejected = {
            'blurred': Scene(H1, (), base | {'size': .75}),
            'no_order': Scene(H1, (), {k: v for k, v in base.items() if k != 'order'}),
            'rule_overlay': Scene(H1, (), base | {'rule': .95}),
            'ocr_other_count': Scene(H1, (), base, {'size': '7/8'}),
            'ocr_nine': Scene(H1, (), base, {'size': '9/9'}),
            'nine_cards': Scene(NINE, (), base),
        }
        residual = Scene(H1, (), base)
        residual.base[800:1000, 546+110*7-20:546+110*7+90] = 0
        rejected['residual'] = residual
        for name, scene in rejected.items():
            with self.subTest(name):
                self.assertNotIn('click', self.step(scene))
        with self.subTest('nine_layout_also_reads'):
            real = vine.read_hand
            def both(frame, hit, count=8):
                return real(frame, hit, 8) if count == 9 else real(frame, hit, count)
            with patch.object(vine, 'read_hand', new=both):
                self.assertNotIn('click', self.step(Scene(H1, (), base)))

    def test_nine_and_eleven_ocr_fallback_kept(self):
        state = self.step(Scene(NINE, (), dict(TABLE, size=.5, play_off=.9, p4=.93, d3=.9), {'size': '9/9'}))
        self.assertEqual((state['page'], state['hand_size']), ('hand', 9))
        eleven = tuple('aR kG qB jY tR 9B 8G 7Y 6R 5B 4G'.split())
        with patch.object(vine, 'read_hand', return_value=(eleven, ())) as read:
            state = self.step(Scene(H1, (), dict(TABLE, size=.5, play_off=.9, p4=.93, d3=.9), {'size': '11/11'}))
        self.assertEqual(state['hand_size'], 11)
        self.assertEqual(read.call_args.args[2], 11)

    def submitted(self):
        player = vine.Player()
        before = self.step(Scene(H0, DISCARD, BEFORE), player)
        self.assertEqual(before['click'], DISCARD_CLICK[1])
        player.after_click(before)
        return player

    def test_second_read_must_come_from_another_capture(self):
        # 8/8 清晰，只核对「同一次捕获不能作第二份读数」。
        scene = Scene(H1, (), AFTER | {'d3': .9, 'size': .9})
        player = self.submitted()
        frame = scene.base.copy()
        self.assertEqual(self.step(scene, player, frame), {'page': 'transition'})
        self.assertEqual(self.step(scene, player, frame), {'page': 'transition'})
        self.assertEqual(self.step(scene, player, frame[:]), {'page': 'transition'})
        self.assertEqual(getattr(player, 'wait_phase', None), 'second_frame')
        state = self.step(scene, player, frame.copy())
        self.assertEqual((state['page'], state['discards'], state['plays']), ('hand', 3, 4))
        self.assertIsNone(getattr(player, 'wait_phase', None))

    def test_wait_phases_after_submit(self):
        player = self.submitted()
        self.step(BLANK, player)
        self.assertEqual(getattr(player, 'wait_phase', None), 'transition')
        self.step(Scene(H1, (), AFTER | {'size': .7}), player)
        self.assertEqual(getattr(player, 'wait_phase', None), 'count')
        self.assertEqual(self.step(Scene(H1, (), AFTER_NO_D), player).get('reason'), '出牌或弃牌剩余次数未读全')
        self.step(Scene(H0, (), AFTER | {'d3': .9}), player)
        self.assertEqual(player.wait_phase, 'table')
        # 分数在弃牌后变化也不是新手牌。
        self.step(Scene(H1, (), AFTER | {'d3': .9}, {'score': '我方1300对方8000'}), player)
        self.assertEqual(player.wait_phase, 'table')


if __name__ == '__main__':
    unittest.main()
