"""#178 红藤任务总时限与牌局停滞分开：跨过第 900 秒继续、到时正常停止、反复切页有限停止。

仅合成测试：从真实 VineTask.run 进入，run_activity、FrameGate、记录均为真实实现，时钟、画面和输入为替身，
不真实等待，不含玩家记录。LongGame 按点击推进整局（真实 vine.Player），用来重现卡片时间线；
States 直接给出页面状态，用来构造切页和交替画面。
"""
from dataclasses import replace
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow import activities, key_runtime
from src.daily_flow.modules import vine, vine_reward, vine_sale, vine_shop
from src.daily_flow.window_retry import WindowTemporarilyBlocked, hard_stop
from tests import test_vine_shop_newgame as shops
from tests.test_stop_outcome import RunCase, TaskDisabledException
from tests.test_vine_receipt import H0, H3, PLAY1, PLAY_KEY, Table
from tests.test_vine_redeal import BLANK, Scene, text_of

TIMEOUT = '总超时（秒）'
WHERE = '高级设置 → 总超时（秒）'
STALL = 300     # 写死：上限变大或变小都应由用例发现
LOSS = {'failed': .9, 'summary_score': .9, 'summary_type': .9, 'summary_blank': .9}
RESULT = {'items': .9, 'failed': .9, 'cost': .95, 'exit': .95, 'again': .9}


class LongGame(Table):
    """games 逐局给出 (打赢的回合数, 最后一回合的出牌数, 结局 win/loss, 最后一次出牌的时刻)。

    每个打赢的回合出 3 手。计分动画按时间表伸缩（不超过 17 秒），最后一手的动画固定 14 秒。"""
    LAST = 14.

    def __init__(self, games):
        super().__init__([H0], {H0: PLAY1, H3: PLAY1}, target=3500, gain=500)
        self.games, self.game = list(games), 0
        self.log = []       # (局, 回合, 本回合第几手, 时刻)
        self.begin(0.)

    def begin(self, now):
        wins, tail, self.outcome, self.last_at = self.games[self.game]
        self.queue = [(r, n, n == 2) for r in range(1, wins+1) for n in range(3)]
        self.queue += [(wins+1, n, n == tail-1) for n in range(tail)]
        self.began, self.total, self.sent = now, len(self.queue)-1, 0
        self.score, self.plays, self.discards = 1200, 4, 4

    def click(self, key, point, guard):
        self.expect(key, point)
        if (key, point) != PLAY_KEY:
            if key in ('activity_loss_summary', 'activity_result'):
                guard()
                self.inputs.append((key, point))
                self.phase = 'result' if key == 'activity_loss_summary' else 'round'
                if key == 'activity_result':
                    self.game += 1
                    self.begin(self.clock.now)
                return
            super().click(key, point, guard)
            if key == 'activity_round':
                self.score = 1200
            return
        guard()
        self.inputs.append((key, point))
        now = self.clock.now
        round_no, number, ends = self.queue[self.sent]
        self.log.append((self.game, round_no, number, now))
        self.sent += 1
        if self.sent == len(self.queue):
            wait, after = self.LAST, 'win' if self.outcome == 'win' else 'loss'
        else:
            # 下一手的抬牌和点击约占 2 秒。
            due = self.began + (self.last_at-self.began)*self.sent/self.total - 2
            wait, after = min(17., max(.5, due-now)), 'win' if ends else 'hand'
        self.plays -= 1
        self.score += self.gain if after != 'loss' else 100
        self.phase, self.ready_at, self.next_phase = 'anim', now+wait, after
        self.cards, self.raised = H3 if self.cards == H0 else H0, ()

    def deal(self, chosen):
        self.next_phase, self.raised = 'hand', ()

    def expect(self, key, point):
        """点击必须对应当前画面；动画期间的任何输入都算错。"""
        pages = {'hand': 'activity_hand', 'win': 'activity_round_win', 'shop': 'activity_shop',
                 'round': 'activity_round', 'loss': 'activity_loss_summary', 'result': 'activity_result'}
        assert pages.get(self.phase) == key, (self.phase, key, point, self.clock.now)

    def table_scene(self):
        if self.game == len(self.games)-1 and self.sent == len(self.queue) and self.phase in ('shop', 'result'):
            return Scene(marks={'notice': .95})
        if self.phase == 'anim' and self.clock.now < self.ready_at:
            return BLANK
        scene = super().table_scene()
        if self.phase in ('loss', 'result'):
            return Scene(marks=LOSS if self.phase == 'loss' else RESULT)
        return scene

    def ocr(self, frame, x=0, y=0, to_x=1, to_y=1, **kwargs):
        size = round((to_x-x)*frame.shape[1]), round((to_y-y)*frame.shape[0])
        return [NS(name='重新挑战')] if size == (220, 68) else []


class LiveCase(RunCase):
    def live(self, game, **config):
        """像 OK 一样从 VineTask.run 进入，画面、时钟和输入由 game 提供。"""
        task = self.make('ActivityTask', 'VineTask', **config)
        self.window = game.window
        task.player = game.make_player
        self.bind(task, game.native, game.executor)
        task.next_frame, task.sleep, task.ocr = game.capture, game.sleep, game.ocr
        self.enterContext(patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now))
        self.enterContext(patch.object(vine, '_text', new=text_of(game.scene_of)))
        self.enterContext(patch.object(vine, 'read_round', new=lambda text: '1/14'))
        return task


def card_timeline(reached=10, outcome='win'):
    """卡片时间线：第一局约 494 秒失败，第 1/3 次重挑战，第二局最后一手约在第 893 秒打出。"""
    return LongGame([(reached-1, 4, 'loss', 480.), (reached-1, 1, outcome, 893.5)])


class TimelineTests(LiveCase):
    def check_timeline(self, game):
        lost = next(t for number, _, _, t in reversed(game.log) if number == 0) + game.LAST
        self.assertTrue(470 < lost < 505, lost)
        last = game.log[-1]
        self.assertTrue(last[0] == 1 and 888 < last[3] < 899, last)
        self.assertGreater(last[3]+game.LAST, 900)     # 第 900 秒时仍在计分

    def test_new_default_crosses_900_seconds_and_continues_from_a_fresh_frame(self):
        # 14 回合制第 10 回合为卡片原样；另取较短和较长的局，回合总数只由画面推进决定。
        for reached, outcome in ((10, 'win'), (9, 'loss'), (12, 'win')):
            with self.subTest(reached=reached, outcome=outcome):
                game = card_timeline(reached, outcome)
                task = self.live(game)
                line = self.finish(task)
                self.check_timeline(game)
                self.assertGreater(game.clock.now, 900)
                self.assertIn('出现确认提示', line)         # 走到脚本终点的提示，不是超时
                self.assertEqual(game.sent, len(game.queue))
                self.assertEqual(len(game.log), len(set(entry[:3] for entry in game.log)))
                self.assertEqual(game.inputs.count(PLAY_KEY), len(game.log))
                keys = [key for key, _ in game.inputs]
                self.assertEqual(keys.count('activity_result'), 1)
                self.assertEqual(task.info['失败重挑战'], '1/3')
                self.assertEqual(keys[-1], 'activity_round_win' if outcome == 'win' else 'activity_loss_summary')
                self.assertNotIn('vine_claim', keys)
                self.assertNotIn('总超时提示', task.info)

    def test_explicit_900_stops_during_scoring_with_a_normal_message(self):
        game = card_timeline()
        task = self.live(game, **{TIMEOUT: 900})
        line = self.finish(task)                            # 不抛异常；finish 另核对租约和驱动已释放
        self.check_timeline(game)
        self.assertEqual(game.inputs[-1], PLAY_KEY)         # 最后一手之后没有任何输入
        self.assertTrue(900 <= game.clock.now < 901, game.clock.now)
        self.assertIn('「出牌·散证」之后｜运行停止：本次任务总时限已到：从启动算起已 900 秒，上限 900 秒；'
                      '当前步骤：等待计分与新手牌', line)
        self.assertIn('需要更久时，在「高级设置 → 总超时（秒）」调大', line)
        self.assertNotIn('最大值', line)
        for wrong in ('停滞', '通关', '胜利', '已核验', '已结束', '无需操作'):
            self.assertNotIn(wrong, line)
        self.assertEqual(len(self.shown), 1)
        self.assertIn(WHERE, task.info['总超时提示'])
        self.assertEqual(task.config[TIMEOUT], 900)

    def test_takeover_and_focus_loss_during_scoring_are_unchanged(self):
        def scoring(game):
            return game.sent == len(game.queue)
        for error, expected, raised in ((lambda: hard_stop('按下 F10，停止本次前台操作'), '｜手动接管：按下 F10', RuntimeError),
                                        (lambda: WindowTemporarilyBlocked('窗口失焦'), '｜窗口失焦：', None)):
            with self.subTest(expected):
                game = LongGame([(1, 1, 'win', 30.)])

                def check():
                    if scoring(game):
                        raise error()
                game.native.check = check
                line = self.finish(self.live(game), raised)
                self.assertIn(expected, line)
                self.assertEqual(game.inputs[-1], PLAY_KEY)
                self.assertEqual(game.inputs.count(PLAY_KEY), 4)


HAND = dict(page='hand', label='选择第1张', click=(581, 965), cards=tuple('aR kG qB jY tR 9B 8G 7Y'.split()), hand_size=8,
            selected=(), choice=(0,), action='play', plays=4, discards=4, scores=(0, 8000))
SUBMIT = dict(HAND, label='出牌·散证', selected=(0,), click=(1117, 692))
UNKNOWN = dict(page='unknown')
ROUND = dict(page='round', label='回合开始', click=(960, 969))
SHOP = dict(page='shop', label='下一回合', click=(1209, 968))
STAGE = dict(page='stage', label='开始竞秘', click=(1668, 990))
CHALLENGE = dict(page='challenge', label='挑战红蔷薇', chapter=(1, 8), chapter_progress=(0, 8), click=(1680, 940))
SUMMARY = dict(page='loss_summary', label='竞秘失败 · 点击空白继续', click=(960, 1004))
LOST = dict(page='result', won=False, again=(965, 988))


class States:
    """页面状态由 states(self) 按时钟和已发输入给出；clicked 在每次点击后调用。"""

    def __init__(self, states, clicked=None):
        self.states, self.clicked = states, clicked
        self.clock = NS(now=0.)
        self.window = NS(hwnd=5)
        self.executor = NS(method=NS(hwnd_window=self.window), _last_frame_time=0,
                           feature_set=NS(check_size=lambda f: True, feature_exists=lambda k: True))
        self.native = NS(hwnd_window=self.window, target=5, size=(1920, 1080), check=lambda: None,
                         click_client=self.click)
        self.inputs, self.reads, self.times = [], 0, []
        self.player = None

    def capture(self):
        self.executor._last_frame_time += 1
        self.reads += 1
        return np.zeros((1080, 1920, 3), np.uint8)

    def sleep(self, seconds):
        self.clock.now += seconds

    def ocr(self, *args, **kwargs):
        return [NS(name='重新挑战')]

    def click(self, key, point, guard):
        guard()
        self.inputs.append((key, point))
        self.times.append(self.clock.now)
        if self.clicked:
            self.clicked(self)

    def make_player(self):
        self.player = vine.Player()
        self.player.step = lambda *a: self.states(self)
        return self.player


class Script(States):
    """逐页推进：steps 为 (状态, 出现前的过场秒数)，点击后进入下一页。receipt 记一手已核实的回执。"""

    def __init__(self, steps):
        self.steps, self.at, self.since, self.shown = list(steps), 0, 0., False
        super().__init__(self.page, Script.advance)

    def advance(self):
        self.at, self.since = self.at+1, self.clock.now

    def page(self, _):
        if self.at >= len(self.steps):
            return dict(page='stuck', label='已到最后一个挑战角色，不重复循环')
        state, delay = self.steps[self.at]
        return state if self.clock.now-self.since >= delay else UNKNOWN


class StateCase(RunCase):
    def drive(self, game, journal=None, **config):
        task = self.make('ActivityTask', 'VineTask', **{vine_shop.OPTION: False, **config})
        self.window = game.window
        task.player = game.make_player
        self.bind(task, game.native, game.executor)
        task.next_frame, task.sleep, task.ocr = game.capture, game.sleep, game.ocr
        self.task = task
        with patch('src.daily_flow.activities.unique_hit', lambda *a: None), \
                patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now), \
                patch('src.daily_flow.modules.activity_nav.observe', lambda *a, **k: None):
            return self.finish(task)

    def assert_stalled(self, line, game, start=0.):
        self.assertIn('｜等待超时：牌局停滞：累计 ', line)
        self.assertIn('秒没有新进展；当前步骤：', line)
        self.assertIn('调大总超时没有用', line)
        self.assertNotIn('总时限', line)
        self.assertNotIn(WHERE, line)
        self.assertTrue(STALL-1 <= game.clock.now-start < STALL+15, game.clock.now-start)


class StallTests(StateCase):
    """新默认 7200 秒。原分段等待管不到的反复画面都要在停滞上限停下。"""

    def test_unstable_pages_without_input_stop(self):
        cases = {
            '手牌与未知交替': lambda g: HAND if g.reads % 2 else UNKNOWN,
            '按钮文字闪动': lambda g: dict(ROUND, label=f'回合开始{g.reads % 2}'),
            '两页来回': lambda g: SHOP if g.reads % 2 else ROUND,
            '数字闪动': lambda g: dict(HAND, scores=(g.reads, 8000)),
        }
        for name, states in cases.items():
            with self.subTest(name):
                game = States(states)
                self.assert_stalled(self.drive(game), game)
                self.assertEqual(game.inputs, [])

    def test_clicks_that_only_flip_pages_are_not_progress(self):
        # 每次点击都换页，刷新原来的「界面未变化」计时，但没有任何一手牌的回执。
        cycles = {'挑战与关卡页': (CHALLENGE, STAGE), '商店与回合页': (SHOP, ROUND), '回合页与手牌': (ROUND, HAND),
                  '选牌与取消': (HAND, dict(HAND, label='取消第1张', selected=(0,), click=(581, 780)))}
        for name, pages in cycles.items():
            with self.subTest(name):
                game = States(lambda g, pages=pages: pages[len(g.inputs) % len(pages)])
                line = self.drive(game)
                # 只有首次确认活动画面和首个回合首手各清零一次。
                start = next((t for t, (key, _) in zip(game.times, game.inputs) if key == 'activity_round'), 0.)
                self.assert_stalled(line, game, start)
                self.assertGreater(len(game.inputs), 20)
                self.assertNotIn(PLAY_KEY, game.inputs)

    def test_unknown_page_and_unchanged_hand_keep_their_shorter_waits(self):
        for name, after in {'持续未知': UNKNOWN, '旧手牌未更新': SUBMIT, '次数未扣': HAND}.items():
            with self.subTest(name):
                game = States(lambda g, after=after: after if g.inputs else SUBMIT)
                line = self.drive(game)
                self.assertEqual(game.inputs, [PLAY_KEY])
                self.assertNotIn('停滞', line)
                limit = 90 if after is UNKNOWN else 18
                self.assertGreaterEqual(game.clock.now, limit)
                self.assertLess(game.clock.now, limit + .5)
        game = States(lambda g: UNKNOWN)
        self.assertIn('启动后未认出活动画面', self.drive(game))
        self.assertLess(game.clock.now, 20)

    def slow_retry(self):
        """最长的无进展段：选五张、提交、各页都在原等待上限前才出现。"""
        picks = [(dict(HAND, label=f'选择第{i+1}张', selected=tuple(range(i)), click=(581+110*i, 965)), 6.) for i in range(5)]
        return [*picks, (dict(SUBMIT, selected=tuple(range(5))), 6.), (SUMMARY, 89.), (LOST, 17.), (ROUND, 17.), (HAND, 17.)]

    def test_the_longest_staged_path_is_not_cut(self):
        game = Script(self.slow_retry()*2)
        line = self.drive(game)
        self.assertIn('已到最后一个挑战角色', line)
        self.assertEqual(len(game.inputs), 20)
        first = game.times[9]
        self.assertTrue(100 < first < STALL, first)
        self.assertGreater(game.clock.now, 230)

    def test_paused_time_is_not_a_stall(self):
        # OK 暂停或窗口不在前台时，task.sleep 会一直等到恢复才返回。
        game = Script([(HAND, 0.), (dict(HAND, label='选择第2张', selected=(0,), click=(691, 965)), 1.)])
        real, paused = game.sleep, []

        def sleep(seconds):
            real(seconds)
            if game.inputs and not paused:
                paused.append(1)
                game.clock.now += 3000
        game.sleep = sleep
        self.assertIn('已到最后一个挑战角色', self.drive(game))
        self.assertEqual(len(game.inputs), 2)


class LimitTextTests(StateCase):
    def test_at_the_maximum_the_advice_is_to_start_again(self):
        # 最大值取自设置项本身，改小它即可触发，不依赖 7200 这个数字。
        for limit, longest, at_top in ((60, 60, True), (60, 90, False), (90, 60, True)):
            with self.subTest(limit=limit, longest=longest):
                real = self.make

                def make(*args, **config):
                    task = real(*args, **config)
                    task.config_type[TIMEOUT]['max'] = longest
                    return task
                with patch.object(self, 'make', make):
                    line = self.drive(States(lambda g: dict(HAND, scores=(g.reads, 8000))), **{TIMEOUT: limit})
                self.assertIn(f'上限 {limit} 秒' + ('（已是最大值）' if at_top else '；'), line)
                self.assertEqual('重新启动任务' in line, at_top)
                self.assertEqual('调大' in line, not at_top)

    def test_the_new_default_is_the_maximum(self):
        line = self.drive(self.paused(0., 7300))
        self.assertIn('上限 7200 秒（已是最大值）', line)
        self.assertNotIn('调大', line)

    @staticmethod
    def paused(at, seconds):
        """第一次点击后，一次 sleep 内等了 seconds 秒，相当于暂停。"""
        game = Script([(HAND, at), (dict(HAND, label='选择第2张', selected=(0,), click=(691, 965)), 5.)])
        real, done = game.sleep, []

        def sleep(wait):
            real(wait)
            if game.inputs and not done:
                done.append(1)
                game.clock.now += seconds
        game.sleep = sleep
        return game

    def test_elapsed_is_real_time_since_start_not_the_limit(self):
        game = self.paused(0., 3000)
        line = self.drive(game, **{TIMEOUT: 600})
        self.assertIn(f'从启动算起已 {game.clock.now:.0f} 秒，上限 600 秒；', line)
        self.assertGreater(game.clock.now, 3000)
        self.assertEqual(len(game.inputs), 1)

    def test_limit_reached_while_hovering_does_not_press(self):
        # 真实驱动移动指针后再调用一次 guard 才按下。
        for page in (HAND, SUBMIT, ROUND, CHALLENGE, SUMMARY):
            with self.subTest(page['label']):
                game, moved = States(lambda g, page=page: page), []

                def click(key, point, guard):
                    guard()
                    game.native.point = point
                    moved.append(key)
                    game.clock.now = 60.
                    try:
                        guard()
                    finally:
                        game.native.point = None
                    game.inputs.append((key, point))
                game.native.click_client = click
                line = self.drive(game, **{TIMEOUT: 60})
                self.assertEqual((len(moved), game.inputs), (1, []))
                self.assertIn('本次任务总时限已到', line)

    def test_both_stops_save_one_diagnostic_frame(self):
        saved = []
        for config, count in (({TIMEOUT: 60}, 1), ({}, 1)):
            saved.clear()
            real = self.make

            def make(*args, **options):
                task = real(*args, **options)
                task.screenshot = lambda name, frame: saved.append((name, frame.shape))
                return task
            with self.subTest(config), patch.object(self, 'make', make):
                self.drive(States(lambda g: dict(HAND, scores=(g.reads, 8000))), **config)
                self.assertEqual(saved, [('红藤停止', (1080, 1920, 3))]*count)


class ExitAfterTaskTests(StateCase):
    """OK 把正常返回当作完成并关闭游戏（TaskExecutor.execute）；TaskDisabledException 不会。"""

    def run_with_exit(self, states, flag, **config):
        real = self.make

        def make(*args, **options):
            task = real(*args, **options)
            if flag == 'cli':
                task.exit_after_task = True
            elif flag == 'config':
                task.config['Exit After Task'] = True
            self.task = task
            return task
        with patch.object(self, 'make', make):
            try:
                self.drive(states, **config)
            except TaskDisabledException:
                return True
            return False

    def test_only_the_two_early_stops_cancel_the_exit(self):
        flicker = lambda g: dict(HAND, scores=(g.reads, 8000))  # noqa: E731
        for flag in ('cli', 'config', None):
            for name, states, config, text in (
                    ('总时限', flicker, {TIMEOUT: 60}, '｜运行停止：本次任务总时限已到'),
                    ('停滞', flicker, {}, '｜等待超时：牌局停滞'),
                    ('打完', lambda g: dict(page='stuck', label='已到最后一个挑战角色，不重复循环'), {}, '｜已结束：')):
                with self.subTest(flag=flag, stop=name):
                    cancelled = self.run_with_exit(States(states), flag, **config)
                    self.assertEqual(cancelled, flag is not None and name != '打完')
                    self.assertIn(text, self.task.info['结果'])      # 说明不会被「手动停止」盖掉
        self.leases.acquire().release()


class ProgressTests(StateCase):
    """逐项确认哪些事件清零停滞计时：把上限缩到 40 秒，事件前后各放约 25 秒没有进展的等待。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(activities, 'VINE_STALL_SECONDS', 40, create=True))

    IDLE = [(CHALLENGE, 14.), (STAGE, 14.)]     # 约 30 秒

    def outcome(self, steps, **config):
        game = Script(steps)
        return self.drive(game, **config), game

    def test_waiting_alone_reaches_the_limit(self):
        line, _ = self.outcome(self.IDLE*2)
        self.assertIn('牌局停滞：累计 40 秒', line)

    def test_first_hand_of_a_round_counts_once(self):
        line, _ = self.outcome([*self.IDLE, (ROUND, 1.), (HAND, 1.), *self.IDLE])
        self.assertNotIn('停滞', line)
        # 没有新的回执时，再次看到回合首手不算。
        line, _ = self.outcome([(ROUND, 1.), (HAND, 1.), *self.IDLE, (ROUND, 1.), (HAND, 1.), *self.IDLE])
        self.assertIn('牌局停滞', line)

    def receipts(self, page):
        """提交后出现 page；真实 Player 只在回合胜利页点击后确认这一手。"""
        return [(SUBMIT, 1.), (page, 12.), *self.IDLE[:1]]

    def test_round_win_receipt_counts_but_a_lost_hand_does_not(self):
        won = dict(page='round_win', label='回合胜利继续', click=(960, 969))
        line, game = self.outcome([(CHALLENGE, 14.), *self.receipts(won), (STAGE, 14.)])
        self.assertNotIn('停滞', line, game.clock.now)
        line, _ = self.outcome([(CHALLENGE, 14.), *self.receipts(SUMMARY), (STAGE, 14.)])
        self.assertIn('牌局停滞', line)

    def test_only_a_verified_purchase_counts(self):
        def trade(verified):
            def handle(task, native, lease, journal, read, guard, *, strategy=None, levels=None, on_verified=lambda: None):
                if verified:
                    on_verified()
                return {}
            return handle
        steps = [*self.IDLE, (SHOP, 1.), *self.IDLE]
        for verified in (True, False):
            with self.subTest(verified=verified), patch.object(vine_shop, 'handle_shop', trade(verified)):
                line, _ = self.outcome(steps, **{vine_shop.OPTION: True})
                self.assertIs('牌局停滞' in line, not verified, line)

    def test_a_confirmed_role_switch_counts(self):
        done = dict(CHALLENGE, chapter_progress=(8, 8))
        afu = dict(CHALLENGE, label='挑战阿芙', chapter=(2, 3), chapter_progress=(0, 3))
        with patch('src.daily_flow.modules.vine_roles.next_role_arrow', return_value=(1848, 533)), \
                patch('src.daily_flow.modules.vine_progress.next_stage_ready', return_value=True):
            line, game = self.outcome([
                (dict(CHALLENGE, chapter_progress=(7, 8)), 0.),
                (dict(page='skip_reward', label='跳过行程奖励', click=(799, 989)), 14.),
                (dict(page='exit_win', label='退出结算，前往下一关', click=(799, 989)), 8.), (done, 1.), (afu, 7.),
                (dict(STAGE, chapter=(2, 3)), 14.), (ROUND, 14.)])
        self.assertEqual([key for key, _ in game.inputs][3:5], ['vine_next_role', 'activity_challenge'])
        self.assertIn('已到最后一个挑战角色', line)

    def test_a_replay_click_is_not_progress(self):
        # 换新局会换 Player，回执数从 1 回到 0；这不是新的回执。
        won = dict(page='round_win', label='回合胜利继续', click=(960, 969))
        line, game = self.outcome([(SUBMIT, 0.), (won, 1.), (CHALLENGE, 14.), (SUMMARY, 10.), (LOST, 3.), *self.IDLE])
        self.assertIn('activity_result', [key for key, _ in game.inputs])
        self.assertIn('牌局停滞', line)

    def test_a_verified_claim_counts(self):
        paid = dict(page='result', won=False, again=(1213, 989))
        steps = [(CHALLENGE, 14.), (ROUND, 14.), (paid, 5.), *self.IDLE]
        with patch.object(vine_reward, 'claim_once', lambda *a, **k: vine_reward.COST):
            line, game = self.outcome(steps, 领取次数=2)
        self.assertNotIn('停滞', line)
        self.assertIn('activity_result', [key for key, _ in game.inputs])


class RealShopTests(shops.NewGameCase):
    """真实 handle_shop、_buy_one、execute_sale 与记录文件。"""

    def game(self, script, **kw):
        return shops.Game(self.open(), script, **kw)

    def test_on_verified_follows_each_confirmed_purchase_only(self):
        for outcome, expected in (('ok', 1), ('unknown', 0), (None, 0)):
            with self.subTest(outcome):
                calls, real = [], vine_shop.handle_shop

                def handle(*args, on_verified, **kwargs):
                    return real(*args, on_verified=lambda: (calls.append(1), on_verified()), **kwargs)
                with patch.object(vine_shop, 'handle_shop', handle):
                    game = self.game(['round', 'hand', 'round_win', 'shop'], shops=[outcome])
                    game.run()
                self.assertEqual(len(calls), expected)
                upgrades = [value for key, value in game.infos if key == '本局升级']
                self.assertEqual(upgrades, [str({'同族': (65, 9)})] if expected else [])
                self.path.unlink(missing_ok=True)

    def test_refused_purchase_is_not_verified_and_a_sale_with_its_replacement_is(self):
        calls = []
        offer = vine_shop.Offer('甲', (0, 0), 9, (0, 0), (894, 475), category='white', name='甲', owned=2, capacity=2)
        config = {vine_shop.OPTION: True, vine_sale.SALE_OPTION: True}
        task = NS(config=config, sleep=lambda seconds: None, info_set=lambda *a: None)

        def shop(offers, bought, strategy=None):
            calls.clear()
            pending = list(offers)
            with patch.object(vine_shop, '_offer', lambda *a: pending[0] if pending and not a[3] else None), \
                    patch.object(vine_shop, '_refusal_texts', lambda *a: set()), \
                    patch.object(vine_shop, '_full_notice', lambda *a: False), \
                    patch.object(vine_shop, '_lit', lambda *a: True), \
                    patch.object(vine_shop, '_all_offers', lambda *a, **k: [replace(offer, clues=11, owned=1)]), \
                    patch.object(vine_sale, 'execute_sale', lambda *a, **k: 11), \
                    patch.object(vine_shop, '_buy_one', lambda *a, **k: (bought, {})):
                vine_shop.handle_shop(task, None, NS(assert_valid=lambda: None), NS(assert_clear=lambda: None),
                                      lambda: (None, None), lambda: None, strategy=strategy,
                                      on_verified=lambda: calls.append(1))
            return len(calls)
        self.assertEqual(shop([offer], False), 0)
        strategy = NS(knowers=[{}, {}], money=9, bought=lambda o: None, sell_pair=lambda options: (offer, 0, 2))
        self.assertEqual(shop([], True, strategy), 2)

    def test_total_limit_is_never_extended_by_progress(self):
        # 每圈都有回执、核验购物、换回合、失败重开，停滞计时一直清零；总时限仍按启动时刻计。
        script = [*shops.GAME, 'round', 'hand', 'loss', *shops.GAME*30]
        for limit in (30, 60):
            game = self.game(script, shops=['ok']*31, **{TIMEOUT: limit})
            result = game.run()
            with self.subTest(limit):
                self.assertIn(f'本次任务总时限已到：从启动算起已 {limit} 秒，上限 {limit} 秒', result)
                self.assertTrue(limit <= game.now < limit+2, game.now)
                self.assertGreater(len(game.sales), 1)
                self.assertIn(('loss', 'activity_result'), game.inputs)

    def test_limit_inside_a_purchase_keeps_the_record_and_never_resends(self):
        probe = self.game(['round', 'hand', 'round_win', 'shop'], shops=['unknown'])
        real, sent = probe.native.click_client, []

        def click(key, point, guard):
            real(key, point, guard)
            if key == 'vine_upgrade':
                sent.append(probe.now)
        probe.native.click_client = click
        probe.run()
        self.path.unlink()

        limit = int(sent[0]) + 1                    # 点击之后、等待回执期间到时
        game = self.game(['round', 'hand', 'round_win', 'shop'], shops=['unknown'], **{TIMEOUT: limit})
        result = game.run()
        self.assertIn('本次任务总时限已到', result)
        self.assertLess(game.now, sent[0]+3)
        self.assertEqual(game.sales, ['unknown'])   # 只买过一次
        self.assertEqual(game.inputs[-1], ('shop', 'vine_upgrade'))
        self.assertTrue(self.path.exists())
        self.assertTrue(self.open().vine_shop().has_pending())


class LimitReportTests(StateCase):
    def test_limit_during_a_sale_is_raised_with_its_record(self):
        # 出售不包装异常：到时后须原样抛出，才能按「局内商店结果不明」说明。
        def sell(task, native, lease, journal, read, guard, *, strategy=None, levels=None, on_verified=None):
            offer = NS(capacity=2, clues=9, matches=lambda other: True)
            task.ocr = lambda **k: [NS(name='知情者', center=lambda: (300, 230))]
            with patch.object(vine_sale, 'stock', lambda *a: (2, 2)), \
                    patch.object(vine_sale, 'read_sale', lambda *a: vine_sale.Sale((900, 480), 2)):
                vine_sale.execute_sale(task, native, lease, journal, read, guard, offer=offer, index=0,
                                       held=[{'name': '甲'}, {'name': '乙'}], all_offers=lambda *a, **k: [offer],
                                       shop=lambda *a: True, clues=lambda *a: 9, refund=2)
        game = Script([(SHOP, 0.)]*2)
        real = game.native.click_client

        def click(key, point, guard):
            game.native.point = point
            real(key, point, guard)
            game.native.point = None
            if key == 'vine_sell':
                game.clock.now += 100
        game.native.click_client = click
        with patch.object(vine_shop, 'handle_shop', sell):
            task = self.make('ActivityTask', 'VineTask', **{TIMEOUT: 60})
            task.player = game.make_player
            self.bind(task, game.native, game.executor)
            task.next_frame, task.sleep, task.ocr = game.capture, game.sleep, game.ocr
            with patch('src.daily_flow.activities.unique_hit', lambda *a: None), \
                    patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now):
                line = self.finish(task, activities.VineStop)
        self.assertIn('红藤秘弈 · 局内商店｜提交结果不明：', line)
        self.assertEqual([key for key, _ in game.inputs].count('vine_sell'), 1)
        self.assertEqual(self.shown[-1].record, 'daily-pending-vine-shop.json')
        self.assertIn('本次任务总时限已到', self.shown[-1].detail)

    def test_limit_during_a_purchase_ends_normally_with_the_record_kept(self):
        # 与出售不同：_buy_one 把到时转成「购买结果不明」，流程不再购物，下一次取帧时按普通结果停止。
        def buy(task, native, lease, journal, read, guard, **kwargs):
            offer = vine_shop.Offer('甲', (0, 0), 9, (0, 0), (894, 475), category='white', name='甲', owned=1)
            with patch.object(vine_shop, '_shop', lambda hit: False), patch.object(vine_shop, '_clues', lambda *a: None):
                vine_shop._buy_one(task, native, lease, journal, read, guard, offer, set())
        game = States(lambda g: SHOP)
        real = game.native.click_client

        def click(key, point, guard):
            real(key, point, guard)
            game.clock.now += 100
        game.native.click_client = click
        with patch.object(vine_shop, 'handle_shop', buy):
            line = self.drive(game, **{TIMEOUT: 60, vine_shop.OPTION: True})
        self.assertEqual([key for key, _ in game.inputs], ['vine_upgrade'])
        self.assertTrue(self.journal.vine_shop().has_pending())
        self.assertIn('｜运行停止：本次任务总时限已到', line)
        self.assertIn('当前步骤：局内商店｜另需先核对：「局内商店」提交结果不明｜建议：先核对「局内商店」', line)
        self.assertEqual(self.shown[-1].record, 'daily-pending-vine-shop.json')

    def test_limit_after_a_claim_click_stays_uncertain(self):
        before = vine_reward.Reward('ready', '竞秘失败', 50, 300, (1306, 989))
        game = Script([(ROUND, 0.), (LOST, 1.)])
        real = game.native.click_client

        def click(key, point, guard):
            real(key, point, guard)
            if key == 'vine_claim':
                game.clock.now += 100
        game.native.click_client = click
        with patch.object(vine_reward, 'read_reward', lambda *a, **k: before), \
                self.assertRaises(vine_reward.RewardUncertain):
            self.drive(game, 领取次数=1, **{TIMEOUT: 60})
        line = self.task.info['结果']
        self.assertIn('红藤秘弈 · 结算领奖｜已提交待核验：', line)
        self.assertTrue(self.journal.for_module('vine').has_pending())
        self.assertEqual([key for key, _ in game.inputs].count('vine_claim'), 1)

    def test_limit_while_a_key_is_held_releases_it(self):
        # 导航前进键按住期间到时：真实 hold_keys 先松键，再按正常停止返回。
        down, events = set(), []
        control = NS(press=lambda code: (down.add(code), events.append('press')),
                     release=lambda code: (down.discard(code), events.append('release')))
        game = States(lambda g: UNKNOWN)
        game.native.activity_keys = lambda keys, seconds, guard, **k: key_runtime.hold_keys(
            lambda key: (control, key), keys, seconds, guard)

        def navigate(mode, first, task, native, journal, guard, read_frame, matcher):
            game.clock.now = 59.95
            native.activity_keys(('w',), .12, lambda: guard(holding=True))
            raise AssertionError('不应走到这里')
        task = self.make('ActivityTask', 'VineTask', **{TIMEOUT: 60})
        task.player = game.make_player
        self.bind(task, game.native, game.executor)
        game.executor.check_enabled = lambda check_pause=True: None
        task.next_frame, task.sleep, task.ocr = game.capture, game.sleep, game.ocr
        with patch('src.daily_flow.activities.unique_hit', lambda *a: None), \
                patch('src.daily_flow.activities.monotonic', new=lambda: game.clock.now), \
                patch('src.daily_flow.key_runtime.monotonic', new=lambda: game.clock.now), \
                patch('src.daily_flow.key_runtime.sleep', new=game.sleep), \
                patch('src.daily_flow.modules.activity_nav.observe', lambda *a, **k: ('near', 'w')), \
                patch('src.daily_flow.modules.activity_nav.navigate', navigate):
            line = self.finish(task)
        self.assertEqual((down, events), (set(), ['press', 'release']))
        self.assertIn('本次任务总时限已到：从启动算起已 60 秒，上限 60 秒；当前步骤：启动与导航', line)

    def test_other_errors_at_the_limit_are_not_swallowed(self):
        def states(game):
            game.clock.now = 7300.
            raise RuntimeError('红藤结算按钮变化，未重开')
        with self.assertRaisesRegex(RuntimeError, '未重开'):
            self.drive(States(states))

    def test_coffee_keeps_its_own_limit_and_message(self):
        coffee = self.make('ActivityTask', 'CoffeeTask')
        self.assertEqual(coffee.default_config[TIMEOUT], 1800)
        self.assertNotIn(TIMEOUT, coffee.config_description)
        game = States(lambda g: UNKNOWN)
        now = iter([0., 0.])
        task = NS(executor=game.executor, next_frame=game.capture, sleep=game.sleep, info_set=Mock(),
                  config={TIMEOUT: 30, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': True, '领取次数': 0})
        with patch('src.daily_flow.activities.monotonic', new=lambda: next(now, 30.)), \
                self.leases.acquire() as lease, self.assertRaises(RuntimeError) as caught:
            activities.run_activity(task, game.native, lease, self.journal, 'coffee', game.make_player, ())
        self.assertEqual(str(caught.exception), '达到活动总超时')


if __name__ == '__main__':
    unittest.main()
