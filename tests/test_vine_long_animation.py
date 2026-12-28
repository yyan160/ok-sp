"""#65 红藤出牌或弃牌后长演出：牌桌长时间收起时有限追加只读复核，并在恢复后继续。

仅合成测试：时钟、窗口、截图为替身；run_activity 与 FrameGate 为真实实现。
前半部分用状态替身驱动外层等待；后半部分用真实 vine.Player 与 OK FeatureSet 替身，
让回合胜利的横幅、线索栏和继续提示分批出现。
"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.modules import vine
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests.test_vine_redeal import AFTER, AFTER_NO_D, BLANK, DISCARD_CLICK, H0, H1, Harness, Scene

CARDS = ('aR', 'kG', 'qY', '9B', '8G', '6Y', '4R', '2B')
PLAY = dict(page='hand', action='play', cards=CARDS, selected=(0,), label='出牌·散证',
            click=(1117, 692), plays=4, discards=3)
NEW_HAND = dict(PLAY, cards=('kR',)+CARDS[1:], selected=(), label='选择第1张', click=(581, 965), plays=3)
ROUND_WIN = dict(page='round_win', label='回合胜利继续', click=(962, 972))
HIDDEN = dict(page='unknown')
TRANSITION = dict(page='transition')
PARTIAL = dict(page='unknown', reason='手牌未读全')
DONE = dict(page='stuck', label='已继续')
COUNTERS = dict(page='unknown', reason='出牌或弃牌剩余次数未读全')


class Loop:
    """状态替身驱动 run_activity。views(t) 给出提交后 t 秒的状态；提交前固定为出牌。"""

    def __init__(self, views, *, timeout=120, options=None):
        self.views = views
        self.clock = NS(now=0.)
        self.submitted_at = None
        self.inputs = []
        self.window = NS(hwnd=5)
        self.executor = NS(method=NS(hwnd_window=self.window), feature_set=Mock(), _last_frame_time=0)
        self.native = NS(hwnd_window=self.window, target=5, size=(1920, 1080), check=Mock(),
                         click_client=Mock(side_effect=self.click))
        self.task = NS(executor=self.executor, next_frame=self.capture, info_set=Mock(),
                       sleep=Mock(side_effect=self.sleep), vine_retry=options or {},
                       config={'总超时（秒）': timeout, '末关额外次数': 0, '当前关为末关': False,
                               '通关后进入下一关': False})

    def sleep(self, seconds):
        self.clock.now += seconds

    def capture(self):
        self.executor._last_frame_time += 1
        return NS(shape=(1080, 1920, 3))

    def elapsed(self):
        return self.clock.now - self.submitted_at

    def step(self, *args):
        if self.submitted_at is None:
            return PLAY
        if len(self.inputs) > 1:
            return DONE
        view = self.views(self.elapsed())
        if view.get('page') == 'hand' and view.get('plays') == PLAY['plays'] - 1:
            # 与真实 Player 相同：提交后出牌次数减一的手牌页才说明本手回执已确认（#146），每手只计一次。
            self.player.receipts = 1
        return view

    def click(self, key, point, guard):
        guard()
        self.inputs.append((key, point))
        if self.submitted_at is None:
            self.submitted_at = self.clock.now

    def run(self):
        player = self.player = NS(step=self.step, chapter=(1, 8), receipts=0)
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: self.clock.now), \
                acquire_window_lease() as lease:
            return run_activity(self.task, self.native, lease, NS(assert_clear=Mock()), 'vine',
                                lambda: player, ())

    def infos(self, key):
        return [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == key]


SUBMIT = ('activity_hand', (1117, 692))


class LongAnimationWaitTests(unittest.TestCase):
    def test_hidden_table_stops_at_90_seconds_and_logs_every_15_seconds(self):
        loop = Loop(lambda t: HIDDEN)
        logged = []

        def record(key, msg):
            if key == '牌局状态':
                logged.append((loop.clock.now, msg))

        loop.task.info_set.side_effect = record
        result = loop.run()
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertGreaterEqual(loop.elapsed(), 90)
        self.assertLess(loop.elapsed(), 90.5)
        self.assertIn('画面未恢复', result)
        self.assertIn('已等 90 秒', result)
        self.assertNotIn('追加复核', result)
        times = [t-loop.submitted_at for t, _ in logged]
        self.assertEqual(len(times), 6)
        self.assertTrue(18 <= times[1] < 18.3)
        for i in range(1, len(times)):
            self.assertEqual(logged[i][1], f'计分演出还没完，已等 {times[i]:.0f} 秒，期间不点击')
            self.assertGreaterEqual(times[i]-times[i-1], 15)

    def test_leftover_cards_come_back_before_the_victory_page(self):
        # 实机：出牌后 27.3 秒计分完，剩下的手牌抬回来 2 秒，又收起，32.8 秒才出「竞秘成功」。
        for shown in (27.3, 45.):
            with self.subTest(shown=shown):
                loop = Loop(lambda t, a=shown: ROUND_WIN if t >= a+5.5 else PARTIAL if a <= t < a+2 else HIDDEN)
                self.assertEqual(loop.run(), '已继续')
                self.assertEqual(loop.inputs, [SUBMIT, ('activity_round_win', ROUND_WIN['click'])])

    def test_unreadable_table_after_the_show_stops_12_seconds_later(self):
        loop = Loop(lambda t: PARTIAL if t >= 40 else HIDDEN)
        result = loop.run()
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertIn('停止', result)
        self.assertGreaterEqual(loop.elapsed(), 52)
        self.assertLess(loop.elapsed(), 52.5)

    def test_recovers_at_25_seconds_to_round_win_or_deducted_new_hand(self):
        for name, page, key in (('round_win', ROUND_WIN, 'activity_round_win'),
                                ('new_hand', NEW_HAND, 'activity_hand')):
            with self.subTest(name):
                loop = Loop(lambda t, page=page: page if t >= 25 else HIDDEN)
                self.assertEqual(loop.run(), '已继续')
                self.assertEqual(loop.inputs, [SUBMIT, (key, page['click'])])

    def test_brief_partial_then_transition_then_late_victory_keeps_one_deadline(self):
        # 维护者回归：出牌 → 手牌消失 → 短暂手牌未读全 → 过场 → 18 秒后才出现稳定胜利页。
        def views(t):
            if t < 2:
                return HIDDEN
            if t < 3:
                return PARTIAL
            if t < 17.9:
                return TRANSITION
            if t < 19.5:
                return PARTIAL
            if t < 21:
                return TRANSITION
            return ROUND_WIN if t >= 23 else HIDDEN
        loop = Loop(views)
        self.assertEqual(loop.run(), '已继续')
        self.assertEqual(loop.inputs, [SUBMIT, ('activity_round_win', ROUND_WIN['click'])])
        self.assertEqual(loop.infos('重新识别'), [])
        # 牌桌已出现但手牌未读全，仍在提交后约 30 秒停止。
        cycle = (HIDDEN, PARTIAL, TRANSITION)
        loop = Loop(lambda t: cycle[int(t*5) % 3])
        result = loop.run()
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertGreaterEqual(loop.elapsed(), 30)
        self.assertLess(loop.elapsed(), 30.5)
        self.assertIn('停止', result)
        self.assertEqual(loop.infos('重新识别'), [])

    def test_single_frame_flash_and_undeducted_old_hand_authorize_nothing(self):
        flashes = []

        def flash(t):
            if 20 <= t and not flashes:
                flashes.append(t)
                return ROUND_WIN
            return HIDDEN
        loop = Loop(flash)
        loop.run()
        self.assertEqual(flashes and loop.inputs, [SUBMIT])
        old = dict(PLAY, selected=(), label='选择第1张', click=(581, 965))
        for name, limit, views in (('old_after_hidden', 30, lambda t: old if t >= 20 else HIDDEN),
                                   ('old_lost_near_deadline', 90, lambda t: old if t < 17.9 else HIDDEN)):
            with self.subTest(name):
                loop = Loop(views)
                result = loop.run()
                self.assertEqual(loop.inputs, [SUBMIT])
                self.assertIn('停止', result)
                self.assertGreaterEqual(loop.elapsed(), limit)
                self.assertLess(loop.elapsed(), limit+.5)

    def test_old_hand_during_extra_rounds_waits_without_resubmitting(self):
        # 追加复核期间旧手牌（未扣次数）再现：不当成新手牌、不补点，之后的胜利页照常继续。
        old = dict(PLAY, selected=(), label='选择第1张', click=(581, 965))

        def views(t):
            if 20 <= t < 24:
                return old
            return ROUND_WIN if t >= 25 else HIDDEN
        loop = Loop(views)
        self.assertEqual(loop.run(), '已继续')
        self.assertEqual(loop.inputs, [SUBMIT, ('activity_round_win', ROUND_WIN['click'])])

    def test_occlusion_recovery_user_stop_and_total_timeout(self):
        loop = Loop(lambda t: ROUND_WIN if t >= 25 else HIDDEN)
        blocked = []

        def check():
            if loop.submitted_at is not None and 21 <= loop.elapsed() and len(blocked) < 2:
                blocked.append(loop.elapsed())
                raise WindowTemporarilyBlocked('窗口失焦')
        loop.native.check = Mock(side_effect=check)
        self.assertEqual(loop.run(), '已继续')
        self.assertEqual(len(blocked), 2)
        self.assertEqual(loop.inputs[-1][0], 'activity_round_win')

        loop = Loop(lambda t: HIDDEN)
        loop.native.check = Mock(side_effect=lambda: loop.submitted_at is not None and loop.elapsed() > 20
                                 and (_ for _ in ()).throw(WindowTemporarilyBlocked('遮挡')))
        self.assertIn('窗口遮挡或失焦仍未恢复', loop.run())
        self.assertEqual(loop.inputs, [SUBMIT])

        loop = Loop(lambda t: ROUND_WIN if t >= 25 else HIDDEN)
        loop.task.check_runtime = lambda: (loop.submitted_at is not None and loop.elapsed() > 22
                                           and (_ for _ in ()).throw(RuntimeError('用户停止')))
        with self.assertRaisesRegex(RuntimeError, '用户停止'):
            loop.run()
        self.assertEqual(loop.inputs, [SUBMIT])

        loop = Loop(lambda t: ROUND_WIN if t >= 25 else HIDDEN, timeout=24)
        self.assertIn('本次任务总时限已到', loop.run())
        self.assertEqual(loop.inputs, [SUBMIT])


class ReviewRegressionTests(unittest.TestCase):
    """独立审查（#65）：已见新手牌证据后不得延长 #78 的 20 秒期限；遮挡恢复不重开整段等待。"""

    def test_hidden_frame_after_new_hand_evidence_never_reopens_redeal_deadline(self):
        # 审查 probe2/probe3：17 秒起新手牌已见、只差按钮数字；18 秒后第 k 帧单帧收起，25 秒数字才读出。
        for k in (0, 1, 2, 3):
            with self.subTest(hidden_frame=k):
                seen = []

                def views(t, k=k):
                    late = sum(1 for x in seen if x >= 18)
                    seen.append(t)
                    if t < 17:
                        return HIDDEN
                    if t >= 25:
                        return NEW_HAND
                    return HIDDEN if t >= 18 and late == k else COUNTERS
                loop = Loop(views)
                result = loop.run()
                self.assertEqual(loop.inputs, [SUBMIT])
                self.assertIn('停止', result)
                self.assertLess(loop.elapsed(), 20.5)

    def test_extension_is_not_granted_after_the_redeal_deadline(self):
        # 截图迟滞：17.9 秒之后的下一帧 20.5 秒才到（牌桌仍收起）。#78 的 20 秒已过，不再延长。
        loop = Loop(None)
        slowed = []

        def views(t):
            if 17.9 <= t < 20.5 and not slowed:
                slowed.append(t)
                loop.clock.now = loop.submitted_at + 20.5
            return NEW_HAND if t >= 25 else HIDDEN
        loop.views = views
        result = loop.run()
        self.assertTrue(slowed)
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertIn('画面未恢复', result)
        self.assertLess(loop.elapsed(), 21)

    def test_counters_seen_during_the_extension_cannot_reopen_it(self):
        loop = Loop(lambda t: COUNTERS if 22 <= t < 23 else HIDDEN)
        self.assertIn('画面未恢复', loop.run())
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertGreaterEqual(loop.elapsed(), 30)
        self.assertLess(loop.elapsed(), 30.5)

    def test_real_player_blank_gap_after_counters_does_not_extend(self):
        # 审查 probe4：真实 Player，新手牌已见（只差按钮数字）后牌桌短暂收起，25 秒数字才读出。
        cases = {
            'counters_gap_18.3': lambda t: (BLANK if t < 17.5 or 18.3 <= t < 19.0 else
                                            Scene(H1, (), dict(AFTER, d3=.95)) if t >= 25 else Scene(H1, (), AFTER_NO_D)),
            'counters_gap_19.5': lambda t: (BLANK if t < 17.5 or 19.5 <= t < 20.2 else
                                            Scene(H1, (), dict(AFTER, d3=.95)) if t >= 25 else Scene(H1, (), AFTER_NO_D)),
        }
        for name, after in cases.items():
            with self.subTest(name):
                h = Harness(self, after)
                result = h.run()
                self.assertEqual(h.inputs, [DISCARD_CLICK])
                self.assertIn('停止', result)
                self.assertLess(h.clock.now - h.submitted_at, 21)

    def test_flash_after_hidden_extension_still_needs_two_equal_reads(self):
        # 审查 probe5：牌桌收起到 18 秒已追加复核；19.7 秒单帧新手牌后又收起，21.5 秒起稳定出现。
        # 追加期限内仍须两份相同的独立读数才继续；单帧本身不授权。
        flash = lambda t: Scene(H1, (), dict(AFTER, d3=.95)) if 19.7 <= t < 19.8 else BLANK
        h = Harness(self, flash)
        h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK])
        h = Harness(self, lambda t: Scene(H1, (), dict(AFTER, d3=.95)) if 19.7 <= t < 19.8 or t >= 21.5 else BLANK)
        h.run()
        self.assertEqual(h.inputs, [DISCARD_CLICK, ('activity_hand', (581, 965))])

    def test_occlusion_recovery_keeps_remaining_budget_from_submit(self):
        # 牌桌一直收起，期间 3 次遮挡各暂停一次，只顺延暂停时长。
        loop = Loop(lambda t: HIDDEN)
        blocks = []

        def check():
            if loop.submitted_at is None:
                return
            due = [b for b in (10, 20, 27) if loop.elapsed() >= b and b not in blocks]
            if due:
                blocks.append(due[0])
                raise WindowTemporarilyBlocked('遮挡')
        loop.native.check = Mock(side_effect=check)
        result = loop.run()
        self.assertEqual(blocks, [10, 20, 27])
        self.assertEqual(loop.inputs, [SUBMIT])
        self.assertIn('画面未恢复', result)
        self.assertGreaterEqual(loop.elapsed(), 90 + 3*2)
        self.assertLess(loop.elapsed(), 90 + 3*2 + .5)

    def test_counter_phase_logged_once_while_alternating(self):
        loop = Loop(lambda t: (COUNTERS if int(t*5) % 2 else HIDDEN) if t < 17 else (NEW_HAND if t >= 17 else HIDDEN))
        loop.run()
        logged = [m for m in loop.infos('牌局状态') if '剩余次数未确认' in m]
        self.assertEqual(len(logged), 1)

    def test_discard_wait_does_not_probe_round_victory(self):
        h = Harness(self, lambda t: BLANK if t < 25 else Scene(H1, (), dict(AFTER, d3=.95)))
        h.run()
        looked = {key for key, _ in h.executor.feature_set.log}
        self.assertNotIn('win_clue', looked)


# ---- 真实 vine.Player：回合胜利的横幅、线索栏、继续提示分批出现 ----

BANNER = {'win_banner': .9}
CLUE = {'win_clue': .9}
BLANK_HINT = {'blank': .9}          # 区域中心 (971, 961)，在允许范围内
SHOP = {'shop': .9, 'refresh': .9, 'next': .9}
WIN_CLICK = ('activity_round_win', (962, 972))         # 确认后点提示的原位置，不随命中点移动（#241）
SHOP_CLICK = ('activity_shop', (1197, 969))
PLAY_CLICK = ('activity_hand', (1117, 692))


def play_choice(*args):
    return ('play', (0, 1, 2), '散证', 30)


class PlayHarness(Harness):
    """出牌后按相对时间给出画面；点完回合胜利后由 after_win(t) 给出后续画面。"""

    def __init__(self, test, after, after_win=None, **kw):
        super().__init__(test, after, **kw)
        self.after_win = after_win or (lambda t: Scene(marks=SHOP))
        self.win_at = None

    def current(self):
        if self.submitted_at is None:
            scene = Scene(H0, (0, 1, 2), dict(AFTER, size=.9, play=.9, a4=.93, d3=.9))
            scene.base[675:705, 1101:1141] = 200     # 出牌按钮亮起
            return scene
        if any(k == 'activity_shop' for k, _ in self.inputs):
            return Scene(marks={'notice': .95})
        if self.win_at is not None:
            return self.after_win(self.clock.now - self.win_at)
        return self.after(self.clock.now - self.submitted_at)

    def click(self, key, point, guard):
        # 与 OK 点击相同：指针落位后调用复核，外层据此重读当前页。
        self.native.point = point
        try:
            super().click(key, point, guard)
        finally:
            self.native.point = None
        if key == 'activity_round_win' and self.win_at is None:
            self.win_at = self.clock.now

    def make_player(self):
        self.player = vine.Player()
        self.player.strategy.decide = play_choice
        return self.player


def batches(start):
    """start 秒后先横幅、再线索栏、最后继续提示；之前牌桌收起。"""
    def after(t):
        if t < start:
            return Scene()
        if t < start + 1:
            return Scene(marks=BANNER)
        if t < start + 2:
            return Scene(marks=BANNER | CLUE)
        return Scene(marks=BANNER | CLUE | BLANK_HINT)
    return after


class RoundWinBatchTests(unittest.TestCase):
    def test_45_second_show_ends_in_round_win(self):
        h = PlayHarness(self, batches(45))
        h.run()
        self.assertEqual(h.inputs, [PLAY_CLICK, WIN_CLICK, SHOP_CLICK])
        self.assertGreaterEqual(h.win_at - h.submitted_at, 47)

    def test_45_second_show_ends_in_a_confirmed_new_hand(self):
        seen = []

        def after(t):
            if t < 45:
                return BLANK
            if len(h.inputs) > 1:
                return Scene(marks={'notice': .95})
            seen.append(t)
            return Scene(H1, (), dict(AFTER, size=.9, p4=0, p3=.93, d3=.9), {'score': '我方1500对方8000'})

        h = PlayHarness(self, after)
        h.run()
        self.assertEqual(h.inputs, [PLAY_CLICK, ('activity_hand', (581, 965))])
        self.assertEqual(h.player.receipts, 1)
        self.assertGreaterEqual(len(seen), 2)
        self.assertLess(seen[-1], 47)

    def test_late_counter_or_second_frame_cannot_extend_the_show(self):
        for name, marks in (('counters', AFTER_NO_D), ('second_frame', dict(AFTER, d3=.9))):
            with self.subTest(name):
                def after(t):
                    if t < 45:
                        return BLANK
                    cards = H1 if int(t*5) % 2 else H0[3:]+('6R', '5B', '2G')
                    return Scene(cards, (), dict(marks, size=.9, p4=0, p3=.93), {'score': '我方1500对方8000'})

                h = PlayHarness(self, after)
                result = h.run()
                self.assertEqual(h.inputs, [PLAY_CLICK])
                self.assertIn('停止', result)
                self.assertGreaterEqual(h.clock.now-h.submitted_at, 47)
                self.assertLess(h.clock.now-h.submitted_at, 47.5)

    def test_late_first_read_does_not_add_two_seconds_to_the_cap(self):
        hand = Scene(H1, (), dict(AFTER, size=.9, p4=0, p3=.93, d3=.9), {'score': '我方1500对方8000'})
        h = PlayHarness(self, lambda t: BLANK if t < 89.8 else hand)
        self.assertIn('超过提交后 90 秒', h.run())
        self.assertEqual(h.inputs, [PLAY_CLICK])

    def test_round_win_arriving_after_90_seconds_is_not_clicked(self):
        loop = Loop(lambda t: ROUND_WIN if t >= 90 else HIDDEN)
        self.assertIn('超过提交后 90 秒', loop.run())
        self.assertEqual(loop.inputs, [SUBMIT])

    def test_round_win_recheck_cannot_cross_the_deadline(self):
        win = Scene(marks=BANNER | CLUE | BLANK_HINT)
        for hover in (False, True):
            with self.subTest(hover=hover):
                h = PlayHarness(self, lambda t: BLANK if t < 45 else win)

                def delay(h):
                    if h.submitted_at is not None and h.native.point is not None:
                        h.clock.now = h.submitted_at + 90

                if hover:
                    h.on_capture = delay
                else:
                    h.before_click = delay
                with self.assertRaisesRegex(RuntimeError, '超过提交后 90 秒'):
                    h.run()
                self.assertEqual(h.inputs, [PLAY_CLICK])

    def test_batched_victory_clicks_blank_once_then_reaches_shop(self):
        for start in (3, 21):
            with self.subTest(start=start):
                h = PlayHarness(self, batches(start))
                h.run()
                self.assertEqual(h.inputs, [PLAY_CLICK, WIN_CLICK, SHOP_CLICK])
                stages = '；'.join(h.statuses())
                self.assertIn('横幅或线索未齐', stages)
                self.assertIn('继续提示未确认', stages)
                for secret in ('我方', '1200', 'aR'):
                    self.assertNotIn(secret, stages)

    def test_round_number_and_total_are_not_triggers(self):
        # 6/12、第 8 回合、不同总回合数：回合文字不同，点击行为一致。
        for label in ('回合6/12', '回合8/10', '回合8/14', ''):
            with self.subTest(label=label):
                h = PlayHarness(self, batches(21))
                real = h.run

                def run_with_round():
                    from tests import test_vine_redeal as redeal
                    text = redeal.text_of(h.scene_of)

                    def with_round(frame, task, box):
                        return label if box == (1627, 63, 1741, 107) else text(frame, task, box)
                    with patch.object(redeal, 'text_of', return_value=with_round):
                        return real()
                run_with_round()
                self.assertEqual(h.inputs, [PLAY_CLICK, WIN_CLICK, SHOP_CLICK])

    def test_still_on_victory_page_rechecks_and_retries_a_limited_number_of_times(self):
        win = Scene(marks=BANNER | CLUE | BLANK_HINT)
        h = PlayHarness(self, batches(3), after_win=lambda t: Scene(marks=SHOP) if t >= 3 else
                        Scene(marks=win.marks))
        h.run()
        self.assertEqual(h.inputs, [PLAY_CLICK, WIN_CLICK, WIN_CLICK, SHOP_CLICK])
        self.assertIn('已点但未换页', '；'.join(h.statuses()))

        h = PlayHarness(self, batches(3), after_win=lambda t: Scene(marks=win.marks))
        result = h.run()
        clicks = [k for k, _ in h.inputs if k == 'activity_round_win']
        self.assertGreater(len(clicks), 1)
        self.assertLessEqual(len(clicks), 1 + 3)
        self.assertIn('已点但未换页', result)

    def test_page_change_during_recheck_is_never_clicked(self):
        # 发送前复核时已换成商店：不向新页面补点回合胜利。
        h = PlayHarness(self, batches(3))
        seen = []

        def after(t):
            scene = batches(3)(t)
            if BLANK_HINT.keys() <= scene.marks.keys():
                seen.append(t)
                if len(seen) > 2:
                    return Scene(marks=SHOP)
            return scene
        h.after = after
        with self.assertRaises(RuntimeError):
            h.run()
        self.assertNotIn(WIN_CLICK, h.inputs)

    def test_recheck_flicker_skips_the_click_and_keeps_observing(self):
        # 发送前复核帧提示闪掉或未定：本次不点，继续观察；稳定后只点一次。
        rechecks = []
        h = PlayHarness(self, batches(3))
        real = h.current

        def current():
            scene = real()
            if (h.native.point is not None and h.win_at is None
                    and BLANK_HINT.keys() <= scene.marks.keys() and len(rechecks) < 2):
                rechecks.append(h.clock.now)
                return Scene(marks=BANNER | CLUE) if not rechecks[1:] else Scene()
            return scene
        h.current = current
        h.native.point = None
        try:
            h.run()
        except RuntimeError as error:      # 旧行为：复核帧一闪即整任务报错停止
            self.fail(f'复核帧闪动导致停止：{error}')
        self.assertEqual(len(rechecks), 2)
        self.assertEqual(h.inputs, [PLAY_CLICK, WIN_CLICK, SHOP_CLICK])

        # 复核一直不过：有限次数后停止，不点击。
        h = PlayHarness(self, batches(3))
        real2 = h.current
        h.current = lambda: (Scene(marks=BANNER | CLUE) if h.native.point is not None and h.win_at is None
                             and h.submitted_at is not None else real2())
        h.native.point = None
        try:
            result = h.run()
        except RuntimeError as error:
            result = f'异常：{error}'
        self.assertEqual(h.inputs, [PLAY_CLICK])
        self.assertIn('发送前复核', result)
        self.assertNotIn('异常', result)

    def test_hint_not_ready_final_choice_and_settlement_never_click_round_blank(self):
        h = PlayHarness(self, lambda t: Scene() if t < 3 else Scene(marks=BANNER | CLUE))
        result = h.run()
        self.assertEqual(h.inputs, [PLAY_CLICK])
        self.assertIn('继续提示未确认', result)
        # 末回合双选项：只走桌边「结算」，不点普通空白。
        h = PlayHarness(self, lambda t: Scene() if t < 3 else Scene(marks=BANNER | CLUE))
        real = h.run

        def settle(frame, task, box):
            return {602: '结算', 1100: '红藤尽头'}.get(box[0], '')
        with patch('tests.test_vine_redeal.text_of', return_value=settle):
            real()
        self.assertNotIn(WIN_CLICK, h.inputs)
        self.assertIn(('activity_win_settle', (700, 970)), h.inputs)

    def test_occlusion_and_takeover_before_round_blank(self):
        h = PlayHarness(self, batches(21))
        blocked = []

        def check():
            # 第一次发送回合胜利前遮挡一次，恢复后重新核对再点。
            if h.submitted_at is not None and h.clock.now - h.submitted_at >= 23.0 and not blocked:
                blocked.append(h.clock.now)
                raise WindowTemporarilyBlocked('遮挡')
        h.native.check = Mock(side_effect=check)
        h.run()
        self.assertEqual(blocked and h.inputs, [PLAY_CLICK, WIN_CLICK, SHOP_CLICK])

        h = PlayHarness(self, batches(21))
        h.task.check_runtime = lambda: (h.submitted_at is not None and h.clock.now - h.submitted_at >= 23.0
                                        and (_ for _ in ()).throw(RuntimeError('用户接管')))
        with self.assertRaisesRegex(RuntimeError, '用户接管'):
            h.run()
        self.assertEqual(h.inputs, [PLAY_CLICK])


if __name__ == '__main__':
    unittest.main()


class WinStageThresholdTests(unittest.TestCase):
    """Codex（#133）：诊断须与 vine.Player.step 的回合胜利判断用同一区域和阈值。"""

    @staticmethod
    def scored(scores, log=None):
        def hit(name, x, y, r, b, threshold=.90):
            if log is not None:
                log.append((name, (x, y, r, b), threshold))
            score = scores.get(name.removeprefix('vine_'))
            return (960, 540) if score is not None and score >= threshold else None
        return hit

    def test_clue_accepted_by_player_is_reported_as_hint_unconfirmed(self):
        from src.daily_flow.activities import _vine_win_stage
        self.assertEqual(_vine_win_stage(self.scored({'win_banner': .9, 'win_clue': .75})), '继续提示未确认')

    def test_regions_and_thresholds_match_player_round_win_check(self):
        from src.daily_flow.activities import _vine_win_stage
        scores = {'win_banner': .99, 'win_clue': .99}
        player_log, stage_log = [], []
        frame = NS(shape=(1080, 1920, 3))
        with patch.object(vine, '_text', return_value=''):
            vine.Player().step(frame, None, self.scored(scores, player_log))
        _vine_win_stage(self.scored(scores, stage_log))
        used = {name: (box, th) for name, box, th in player_log}
        for name, box, threshold in stage_log:
            self.assertEqual(used[name], (box, threshold), name)
        self.assertEqual({n for n, _, _ in stage_log}, {'vine_win_banner', 'vine_win_clue'})
