"""#589：没买付费行令时，领完行令弹出的「获得道具」只点「确认」，左边的购买按钮永远点不到。

真的一键日常任务、总调度、领奖流程、页面识别、网关、记录文件和点击范围，只替换模板匹配、文字识别和键鼠。合成测试，不连接游戏。"""
import importlib.util
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src import child_session_runtime as child
from src.daily_flow import click_policy, daily_order, reconnect
from src.daily_flow.actions import ActionGateway
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules import pc_ui
from src.daily_flow.modules.reward_types import (
    CLOSE, ESC, HOME, MENU, OVERLAY, PASS_CONFIRM, ROAM, TASKS, TRACK, Target,
)
from src.daily_flow.modules.reward_ui import NativeRewardDriver
from src.daily_flow.window_retry import INTERRUPTIONS, blocked, hard_stop
from tests import test_roam_pending as base
from tests.test_child_session_runtime import make_adapter
from tests.test_pending_records import Fixture

RECORD = 'daily-pending-detective.json'
BUY, OK = (643, 950, 942, 1005), (980, 950, 1275, 1005)   # 截图上量出的两个按钮
UNLOCK, CONFIRM = ('解锁「真理的信标」', 784, 976), ('确认', 1127, 977)
TASKS_CLAIM, TRACK_CLAIM = 'pass_tasks_claim', 'pass_track_claim'
ONE = [ESC, 'pass_entry', TASKS_CLAIM]                    # 纪事领取为止
FULL = [*ONE, PASS_CONFIRM, 'pass_track_tab', TRACK_CLAIM, PASS_CONFIRM, ESC]
OFFLINE = '网络一直在重新连接，已停下'
# 断线从哪次按键后的第几张画面开始。第 1、2 张连续两张一致才算数，点「确认」前再复读第 3 张。
SPOTS = {'看到弹窗前': (TASKS_CLAIM, 1), '弹窗两张之间': (TASKS_CLAIM, 2), '点确认前': (TASKS_CLAIM, 3),
         '点确认后': (PASS_CONFIRM, 1), '核验两张之间': (PASS_CONFIRM, 2)}


def inside(spot, area):
    return area[0] <= spot[0] < area[2] and area[1] <= spot[1] < area[3]


class Game(base.Game):
    """行令两页和领取后的弹窗。弹窗上点哪里算哪里，不看动作名。"""

    def __init__(self, *ready, popup='new'):
        super().__init__()
        self.ready, self.popup, self.tab = set(ready or (TASKS, TRACK)), popup, TASKS
        self.title, self.buttons = ['获得道具'], [UNLOCK, CONFIRM]
        self.bought, self.spots, self.spot = False, [], None
        self.ocr_error, self.shown = None, 1.     # 弹窗显示了几成

    def hit(self, frame, features, spec, *args, **options):
        name = spec.name[len('sp_auto_'):]
        x, y, right, bottom = (round(v*n) for v, n in zip(spec.region, (1920, 1080)*2))
        tasks = self.page == TASKS
        shown = {'pass_title', 'pass_guard'} | (
            {'pass_tasks_title', 'pass_tasks_on', 'pass_daily', 'pass_track_tab'} if tasks else
            {'pass_track_title', 'pass_track_on', 'pass_lane', 'pass_tasks_tab'}) | (
            {'pass_collect'} if self.page in self.ready else set())
        if self.page in (TASKS, TRACK) and not self.blank:
            return ((x+right)//2, (y+bottom)//2) if name in shown else None
        if self.page == OVERLAY and self.popup == 'new':
            return None                                   # 旧弹层的两个模板在这张画面上都不够分
        return super().hit(frame, features, spec, *args, **options)

    def look(self):
        return ((self.page, self.page in self.ready) if self.page in (TASKS, TRACK) else
                (self.page, self.shown) if self.page == OVERLAY and self.popup == 'new' else super().look())

    def paint(self, frame):
        if self.page in (TASKS, TRACK):
            frame[960:1020, 1280:1520] = 5 if self.page in self.ready else 230
        elif self.page == OVERLAY and self.popup == 'new':     # 截图上左按钮文字两侧的底色
            frame[950:1005, 643:793] = [round(v*self.shown) for v in (220, 241, 246)]
            frame[950:1005, 793:942] = [round(v*self.shown) for v in (158, 207, 222)]
        else:
            super().paint(frame)

    def words(self, frame, **options):
        if self.page != OVERLAY or self.popup != 'new' or self.blank:
            return super().words(frame, **options) if self.page == ROAM else []
        if self.ocr_error:
            raise self.ocr_error

        def one(text, x, y):    # 和 OK 的 Box 一样给左上角和宽高
            return SimpleNamespace(name=text, x=x-20, y=y-10, width=40, height=20)
        if frame.shape[:2] == (102, 344):
            return [one(text, 172, 51) for text in self.title]
        if frame.shape[:2] == (95, 910):
            return [one(text, x-480, y-930) for text, x, y in self.buttons]
        return []

    def press(self, key):
        if self.page == OVERLAY and key != ESC:
            self.spots.append(self.where())
        super().press(key)

    def where(self):
        return self.spot() if callable(self.spot) else self.spot

    def act(self, key):
        if self.page == OVERLAY:
            if key != ESC and self.popup == 'new':
                self.bought |= inside(self.where(), BUY)
                if inside(self.where(), OK):
                    self.page = self.back
            elif key != ESC:
                self.page = self.back
        elif key in (TASKS_CLAIM, TRACK_CLAIM):
            self.back, self.page = self.page, OVERLAY
            self.ready.discard(self.back)
        elif key == 'pass_entry':
            self.page = self.tab
        elif key in ('pass_tasks_tab', 'pass_track_tab'):
            self.page = key[:-4]
        elif key == ESC and self.page in (TASKS, TRACK):
            self.page = MENU
        elif key == 'footprint_claim':
            super().act(key)
            self.back = ROAM
        else:
            super().act(key)


class Outage(Game):
    """领取途中断线一次。每张画面过 0.25 秒，断线时整屏压暗并显示重连提示。"""

    def __init__(self, spot, seconds, back=lambda game: None):
        super().__init__()
        self.after, self.seconds, self.on_back = spot, seconds, back
        self.now, self.since, self.start, self.online = 100., 0, None, True
        self.fresh = []             # 恢复后每张画面取得时：发过几次按键，记录还在不在
        self.on_shot = self.tick

    def tick(self, _):
        self.now += .25
        self.since += 1
        if self.start is None and self.sent and (self.sent[-1], self.since) == self.after:
            self.start = self.now
        online = self.start is None or self.now >= self.start + self.seconds
        if online and not self.online:
            self.on_back(self)
        self.online = online
        if online and self.start is not None:
            self.fresh.append((len(self.sent), self.path.exists()))

    def press(self, key):
        if not self.online:
            raise AssertionError('断线时不该按键')
        self.since = 0
        super().press(key)

    def act(self, key):
        if key == 'roam_entry':
            self.popup = 'old'
        super().act(key)

    def look(self):
        return super().look() if self.online else 'offline'

    def paint(self, frame):
        if self.online:
            return super().paint(frame)
        frame[:] = 20
        frame[630:653, 865:1055:5] = frame[630:653, 866:1055:5] = 180

    def words(self, frame, **options):
        if self.online:
            return super().words(frame, **options)
        return [SimpleNamespace(name='网络重新连接中…')] if frame.shape[:2] == (96, 476) else []


class Native(base.Native):
    """点击范围用真的 click_policy，并记下落点。"""

    def send_reward_point(self, action, point, guard):
        self.game.spot = click_policy.check_reward(action, point)
        self.send(action, guard)


class Cases:
    """用简单驱动和真的 LiveInput 各跑一遍。"""

    def setUp(self):
        super().setUp()
        self.addCleanup(INTERRUPTIONS.clear)
        self.path = self.dir / RECORD

    def play(self, game, **config):
        game.native = game.native or Native(game)
        return base.play(game, self.dir, **{'城中漫游/足迹': False, '侦探行令': True, **config})

    def clear(self):
        for item in sorted(self.dir.rglob('*'), reverse=True):
            item.unlink() if item.is_file() else item.rmdir()

    def stopped(self, game, report, confirms):
        """停手并保留本次领取的记录。没有再领，没有点到购买，没有按 Esc。"""
        self.assertEqual(game.sent, [*ONE, *[PASS_CONFIRM]*confirms])
        self.assertFalse(game.bought)
        self.assertTrue(report.pending)
        record = json.loads(self.path.read_bytes())
        self.assertEqual((record['module_id'], record['target_key']), ('detective', TASKS_CLAIM))
        self.assertEqual(bool(record.get('overlay_close_attempted')), bool(confirms))
        self.assertEqual(report.verified_count, 0)

    def outage(self, spot, seconds, back=lambda game: None, late=None):
        """断线一次，后面还排着漫游。返回（游戏，日报）。"""
        self.clear()
        game = Outage(SPOTS[spot], seconds, back)
        game.path, game.late = self.path, late or {}
        with patch.object(reconnect, 'wall_time', lambda: game.now), patch.object(daily_order, 'shown', True):
            spent = reconnect._spent.set(0.)
            try:
                report = self.play(game, **{'城中漫游/足迹': True, daily_order.KEY: ['侦探行令', '城中漫游/足迹']})
            finally:
                reconnect._spent.reset(spent)
        self.assertIsNotNone(game.start)
        self.assertFalse(game.bought)
        self.assertLessEqual(set(game.spots), {(1127, 977), (960, 910)})     # 后一处是漫游的旧弹层
        return game, report

    def test_short_outage_goes_on_with_one_claim_and_one_confirm(self):
        for spot in SPOTS:
            for seconds in (2, 10, 59):
                with self.subTest(spot=spot, seconds=seconds):
                    game, report = self.outage(spot, seconds)
                    self.assertEqual(game.sent[:len(FULL)], FULL)
                    self.assertEqual(game.sent[len(FULL):][:3], ['roam_entry', 'footprint_claim', CLOSE])
                    self.assertEqual((report.pending, report.verified_count), (False, 3))
                    # 恢复后到点「确认」或销掉记录，各看了几张新画面
                    looks = [pending for sent, pending in game.fresh if sent == len(ONE) + (spot in ('点确认后', '核验两张之间'))]
                    self.assertEqual(looks.count(True), {'点确认前': 1, '点确认后': 2, '核验两张之间': 2}.get(spot, 3))

    def test_long_outage_stops_the_round_and_keeps_the_record(self):
        for spot in SPOTS:
            with self.subTest(spot=spot):
                game, report = self.outage(spot, 70)
                self.stopped(game, report, spot in ('点确认后', '核验两张之间'))
                self.assertEqual(game.fresh, [])
                self.assertTrue(report.round_stopped)
                self.assertIn(OFFLINE, '\n'.join(report.notes))

    def test_click_lost_in_the_outage_is_not_repeated(self):
        for spot, number in (('看到弹窗前', 3), ('点确认后', 4)):      # 领取、「确认」没有送到
            with self.subTest(spot=spot):
                game, report = self.outage(spot, 10, late={number: None})
                self.stopped(game, report, number == 4)
                self.assertGreater(len(game.fresh), 2)

    def test_popup_not_the_same_after_the_outage_is_left_alone(self):
        def swap(game):
            game.buttons = [('确认', *UNLOCK[1:]), (UNLOCK[0], *CONFIRM[1:])]

        def dim(game):
            game.shown = .35
        for spot in ('看到弹窗前', '弹窗两张之间', '点确认前'):
            for back in (swap, dim):
                with self.subTest(spot=spot, back=back.__name__):
                    self.stopped(*self.outage(spot, 10, back), 0)

    def test_result_unread_after_the_outage_keeps_the_record(self):
        def unread(game):
            game.blank = True

        def unclaimed(game):
            game.ready.add(TASKS)
        for spot in ('点确认后', '核验两张之间'):
            for back in (unread, unclaimed):
                with self.subTest(spot=spot, back=back.__name__):
                    self.stopped(*self.outage(spot, 10, back), 1)

    def test_both_claims_close_the_popup_with_confirm_only(self):
        game, seen = Game(), []
        game.on_click = lambda key: seen.append((key, self.path.exists()))
        report = self.play(game)
        self.assertEqual(game.sent, FULL)
        self.assertEqual(game.spots, [(1127, 977)]*2)
        self.assertEqual([exists for key, exists in seen if key == PASS_CONFIRM], [True, True])   # 关弹窗时记录还在
        self.assertEqual((report.pending, report.verified_count, game.bought), (False, 2, False))
        self.assertFalse(self.path.exists())

    def test_old_popup_is_closed_as_before(self):
        game = Game(popup='old')
        report = self.play(game)
        self.assertEqual(game.sent, [CLOSE if key == PASS_CONFIRM else key for key in FULL])
        self.assertEqual(game.spots, [(960, 910)]*2)
        self.assertEqual((report.pending, report.verified_count), (False, 2))

    def test_late_confirm_is_waited_for_and_not_repeated(self):
        for shots in (1, 8, 30):
            with self.subTest(shots=shots):
                game = Game()
                game.late = {4: shots}
                report = self.play(game)
                self.assertEqual(game.sent, FULL)
                self.assertEqual((report.pending, report.verified_count), (False, 2))
                self.clear()

    def test_lost_confirm_leaves_the_popup_open_and_keeps_the_record(self):
        game = Game()
        game.late = {4: None}
        self.stopped(game, self.play(game), 1)
        self.assertEqual(game.page, OVERLAY)

    def test_send_error_after_the_press_is_not_repeated(self):
        game = Game()
        game.fail = base.Refused(4, base.released_badly)
        self.stopped(game, self.play(game), 1)

    def test_refused_press_is_not_repeated_even_if_the_window_comes_back(self):
        for error in (base.lost_focus, lambda: hard_stop('按下 F10，停止本次前台操作')):
            for recovers in (False, True):
                with self.subTest(error=str(error()), recovers=recovers):
                    game = Game()
                    game.recovers, stop = recovers, base.Refused(4, error)
                    self.refuse(game, stop)
                    report = self.play(game)
                    self.assertEqual(stop.hits, 1)
                    self.assertEqual((game.sent, game.bought, report.pending), (ONE, False, True))
                    self.assertTrue(json.loads(self.path.read_bytes())['overlay_close_attempted'])
                    self.clear()

    def refuse(self, game, stop):
        game.refuse = stop

    def test_f10_or_focus_loss_while_the_popup_is_read(self):
        for signal in (lambda: hard_stop('按下 F10，停止本次前台操作'), lambda: blocked('窗口被遮挡')):
            for look in (1, 2, 3):          # 头两张、点击前复读
                with self.subTest(str(signal()), look=look):
                    game, shown = Game(), []

                    def shot(_):
                        if game.page == OVERLAY:
                            shown.append(1)
                            if len(shown) == look:
                                raise signal()
                    game.on_shot = shot
                    self.stopped(game, self.play(game), 0)
                    self.clear()

    def test_flicker_needs_two_equal_frames_and_a_matching_recheck(self):
        def run(pattern):
            game, shown = Game(TASKS), []

            def shot(_):
                game.blank = False
                if game.page == OVERLAY:
                    game.blank = not pattern(len(shown))
                    shown.append(1)
            game.on_shot = shot
            return game, self.play(game), shown
        # 单帧闪现不算，从第三张起重新取得两张
        game, report, shown = run(lambda n: n == 1 or n > 2)
        self.assertEqual(game.sent, [*ONE, PASS_CONFIRM, 'pass_track_tab', ESC])
        self.assertEqual((report.pending, report.verified_count), (False, 1))
        self.assertEqual(len(shown), 6)
        self.clear()
        # 一直隔帧闪，或点击前复读那一张没读到：不点，记录保留（和旧弹层同一规则）
        for pattern in (lambda n: n % 2, lambda n: n != 2):
            game, report, _ = run(pattern)
            self.stopped(game, report, 0)
            self.clear()

    def test_unclear_popup_is_never_clicked(self):
        views = {
            '标题不同': dict(title=['获得物品']), '没有标题': dict(title=[]), '标题多一行': dict(title=['获得道具', '道具']),
            '没有确认': dict(buttons=[UNLOCK]), '没有解锁': dict(buttons=[CONFIRM]), '都没有': dict(buttons=[]),
            '左右对调': dict(buttons=[('确认', *UNLOCK[1:]), (UNLOCK[0], *CONFIRM[1:])]),
            '左右对调且倒着读出': dict(buttons=[(UNLOCK[0], *CONFIRM[1:]), ('确认', *UNLOCK[1:])]),
            '两个确认': dict(buttons=[('确认', *UNLOCK[1:]), CONFIRM]),
            '两个解锁': dict(buttons=[UNLOCK, (UNLOCK[0], *CONFIRM[1:])]),
            '多一个按钮': dict(buttons=[UNLOCK, ('返回', 955, 977), CONFIRM]),
            '最右多一个': dict(buttons=[UNLOCK, CONFIRM, ('返回', 1340, 977)]),
            '最左多一个': dict(buttons=[('返回', 560, 977), UNLOCK, CONFIRM]),
            '确认没读全': dict(buttons=[UNLOCK, ('确', 1127, 977)]), '确认粘字': dict(buttons=[UNLOCK, ('确认购买', 1127, 977)]),
            '左边不是解锁': dict(buttons=[('购买', 784, 976), CONFIRM]),
            '确认右移': dict(buttons=[UNLOCK, ('确认', 1140, 977)]), '确认左移': dict(buttons=[UNLOCK, ('确认', 1114, 977)]),
            '整排下移': dict(buttons=[('解锁', 784, 989), ('确认', 1127, 990)]), '解锁左移': dict(buttons=[('解锁', 771, 976), CONFIRM]),
        }
        for name, view in views.items():
            with self.subTest(name):
                game = Game()
                vars(game).update(view)
                self.stopped(game, self.play(game), 0)
                self.clear()

    def test_reading_order_does_not_matter(self):
        game = Game()
        game.buttons = [CONFIRM, UNLOCK]
        self.assertFalse(self.play(game).pending)
        self.assertEqual((game.sent, game.bought), (FULL, False))

    def test_fade_in_gets_one_click_once_fully_shown(self):
        steps, game, clicked = (.1, .1, .1, .35, .35, .35, .6, .6, .6, .75, .75, .75), Game(TASKS), []
        frames = []

        def shot(_):
            if game.page == OVERLAY:
                game.shown = steps[len(frames)] if len(frames) < len(steps) else 1.
                frames.append(game.shown)
        game.on_shot = shot
        game.on_click = lambda key: key == PASS_CONFIRM and clicked.append((game.shown, len(frames)))
        report = self.play(game)
        self.assertEqual(clicked, [(1., len(steps)+3)])      # 全亮的两张加点击前复读
        self.assertEqual((report.pending, report.verified_count, game.bought), (False, 1, False))

    def test_dimmed_popup_is_never_clicked(self):
        for shown in (.1, .35, .6, .75):
            with self.subTest(shown=shown):
                game = Game()
                game.shown = shown
                self.stopped(game, self.play(game), 0)
                self.clear()

    def test_a_darker_display_is_still_accepted(self):
        game = Game(TASKS)
        game.shown = .87           # 金底约 204，相当于截图按伽马 2.6 变暗
        self.assertEqual((self.play(game).pending, game.spots), (False, [(1127, 977)]))

    def test_popup_dimmed_just_before_the_click_is_left_alone(self):
        game, frames = Game(), []

        def shot(_):
            if game.page == OVERLAY:
                frames.append(1)
                game.shown = 1. if len(frames) < 3 else .35
        game.on_shot = shot
        self.stopped(game, self.play(game), 0)

    def test_popup_that_changes_before_the_click_is_left_alone(self):
        """连续两张都对，点击前那一张左右对调了，之后一直如此。"""
        game, shown = Game(), []

        def shot(_):
            if game.page == OVERLAY:
                shown.append(1)
                if len(shown) == 3:
                    game.buttons = [('确认', *UNLOCK[1:]), (UNLOCK[0], *CONFIRM[1:])]
        game.on_shot = shot
        self.stopped(game, self.play(game), 0)

    def test_text_error_stops_without_a_click(self):
        game = Game()
        game.ocr_error = RuntimeError('识别引擎异常')
        self.stopped(game, self.play(game), 0)

    def test_popup_without_a_claim_is_not_touched(self):
        """开始时就开着，或进行令时弹出来：不是本次领取带来的，不点。"""
        game = Game()
        game.page, game.back = OVERLAY, TASKS
        self.play(game)
        self.assertEqual((game.sent, game.bought, game.page), ([], False, OVERLAY))
        game = Game()
        game.tab, game.back = OVERLAY, TASKS
        self.play(game)
        self.assertEqual((game.sent, game.bought, game.page), (ONE[:2], False, OVERLAY))
        self.assertFalse(self.path.exists())

    def test_next_item_starts_on_a_confirmed_menu_with_nothing_pending(self):
        self.enterContext(patch.object(daily_order, 'shown', True))
        for popup, late in (('new', {}), ('old', {}), ('new', {4: 20, 7: 20})):
            with self.subTest(popup=popup, late=late):
                game = Game(popup=popup)
                game.late, begun = late, []

                def click(key):
                    if key == 'roam_entry':
                        begun.append((game.page, list(game.queue), self.path.exists()))
                        game.popup = 'old'
                game.on_click = click
                report = self.play(game, **{'城中漫游/足迹': True, daily_order.KEY: ['侦探行令', '城中漫游/足迹']})
                close = PASS_CONFIRM if popup == 'new' else CLOSE
                self.assertEqual(game.sent[:len(FULL)], [close if key == PASS_CONFIRM else key for key in FULL])
                self.assertEqual(game.sent[len(FULL):][:3], ['roam_entry', 'footprint_claim', CLOSE])
                self.assertEqual(begun, [(MENU, [], False)])
                self.assertEqual((report.pending, report.verified_count), (False, 3))
                self.clear()

    def test_the_same_popup_after_another_items_claim_is_left_alone(self):
        game = Game()
        self.play(game, **{'城中漫游/足迹': True, '侦探行令': False})
        self.assertEqual(game.sent, [ESC, 'roam_entry', 'footprint_claim'])
        self.assertTrue((self.dir / base.RECORD).exists())
        self.assertEqual((game.page, game.bought), (OVERLAY, False))

    def test_only_the_pass_reader_reports_it(self):
        game = Game()
        game.page = OVERLAY
        task, frame = SimpleNamespace(ocr=game.words, info_set=lambda *_: None), base.picture(game)
        with patch.object(pc_ui, 'unique_hit', game.hit), patch.object(pc_ui, 'hud_key', lambda *_: None), \
                patch.object(pc_ui, '_estate_home', lambda *_: False):
            seen = {mode: pc_ui.read_pc(frame, task, None, mode).targets for mode in pc_ui.ENTRY}
            leaving = pc_ui.read_pc(frame, task, None, 'detective', exit_page=lambda *_: None).targets
        self.assertEqual({mode: found for mode, found in seen.items() if found},
                         {'detective': (Target(PASS_CONFIRM, (1127, 977)),)})
        self.assertEqual(leaving, ())


@unittest.skipIf(base.np is None, '需要 NumPy')
class PassPopupTests(Cases, Fixture):
    pass


@unittest.skipIf(base.np is None or not importlib.util.find_spec('ok'), '需要 NumPy 和 OK 输入库')
class RealDriverTests(base.RealDriver, Cases, Fixture):
    """LiveInput 真的算落点，光标停在哪里就算点在哪里。"""

    def play(self, game, **config):
        game.spot = lambda: self.pad.spot
        return super().play(game, **config)

    def refuse(self, game, stop):
        self.lose = lambda: False
        game.on_check = lambda: game.native.point and game.native.acting and stop(len(game.sent)+1)


class RangeTests(Fixture):
    """「确认」的点击范围，与识别结果无关。"""
    SIZES = (1280, 720), (1366, 768), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160)

    def allowed(self):
        for y in range(1080):
            for x in range(1920):
                try:
                    yield click_policy.check_reward(PASS_CONFIRM, (x, y), full_frame_as_area=True)
                except RuntimeError:
                    pass

    def test_every_allowed_point_is_inside_confirm_at_every_size(self):
        spots = list(self.allowed())
        self.assertIn((1127, 977), spots)
        corners = [(x, y) for x in (min(s[0] for s in spots), max(s[0] for s in spots))
                   for y in (min(s[1] for s in spots), max(s[1] for s in spots))]
        for size in self.SIZES:
            for spot in corners:
                x, y = click_policy.to_client(spot, size)
                # 光标允许偏几个像素，四周都留 3 个客户区像素以上
                for dx, dy in ((-3, -3), (3, 3)):
                    self.assertTrue(inside(((x+dx)*1920/size[0], (y+dy)*1080/size[1]), OK), (size, spot))

    @unittest.skipUnless(importlib.util.find_spec('ok'), '需要 OK 运行环境')
    def test_child_session_clicks_confirm_and_refuses_everything_else(self):
        task = SimpleNamespace(check_runtime=lambda: None, config={'自动执行授权': True})
        lease, gateway = SimpleNamespace(assert_valid=lambda: None), SimpleNamespace(expired=lambda: False)
        for size in self.SIZES:
            adapter, client, _ = make_adapter()
            self.addCleanup(adapter.on_destroy)
            client.state.update(width=size[0], height=size[1])
            native = adapter.foreground_input()
            native.size = size
            driver = NativeRewardDriver(native, task, lease, gateway)
            with patch.object(child, 'time', SimpleNamespace(sleep=lambda _: None)), \
                    patch.object(child, '_f10_pressed', return_value=False):
                driver.send(PASS_CONFIRM, (Target(PASS_CONFIRM, (1127, 977)),))
                for spot in ((784, 976), (643, 950), (941, 1004), (960, 977), (1127, 940), (1404, 989)):
                    with self.assertRaisesRegex(RuntimeError, '超出允许区域'):
                        driver.send(PASS_CONFIRM, (Target(PASS_CONFIRM, spot),))
            clicks = [args for cmd, args in client.calls if cmd == 'click']
            self.assertEqual([(c['x'], c['y']) for c in clicks], [(round(1127*size[0]/1920), round(977*size[1]/1080))])

    def gateway(self):
        return ActionGateway(SimpleNamespace(check_runtime=lambda: None), ActionJournal(
            self.dir / 'daily-pending.json', self.dir / 'estate-pending.txt'))

    def dispatch(self, gateway, plan, token=None):
        driver = Mock(pending=None)
        with self.leases.acquire() as lease:
            receipt = gateway.dispatch(plan, lease, driver=driver, target_ok=lambda *_: True, continuation_token=token,
                                       observe_fresh=lambda: (SimpleNamespace(page=plan.expected_page), ()))
        driver.send.assert_called_once()
        return receipt.token

    def claim(self, gateway, module='detective', page=TRACK, key=TRACK_CLAIM, **options):
        return self.dispatch(gateway, ActionPlan(module, 'claim', page, key, '', mutating=True, **options))

    def close(self, gateway, token, module='detective', key=PASS_CONFIRM, page=OVERLAY, **options):
        self.dispatch(gateway, ActionPlan(module, 'close', page, key, '关闭', **options), token)

    def test_declared_close_is_accepted_once(self):
        for key in (CLOSE, PASS_CONFIRM):
            with self.subTest(key=key):
                gateway = self.gateway()
                token = self.claim(gateway, closes=(CLOSE, PASS_CONFIRM))
                path = self.dir / 'daily-pending.json'
                self.assertEqual(list(json.loads(path.read_bytes())), [
                    'token', 'module_id', 'action_id', 'target_key', 'expected_page', 'expected_effect',
                    'created_at', 'uncertain'])       # 声明不写进记录
                self.close(gateway, token, key=key)
                raw = path.read_bytes()
                for again in (CLOSE, PASS_CONFIRM):
                    with self.assertRaises(PendingOperationError):
                        self.close(gateway, token, key=again)
                self.assertEqual(path.read_bytes(), raw)
                path.unlink()

    def test_undeclared_or_foreign_close_is_refused(self):
        plain = self.gateway()
        token = self.claim(plain)
        raw = (self.dir / 'daily-pending.json').read_bytes()
        with self.assertRaisesRegex(RuntimeError, '非法待核验续步'):
            self.close(plain, token)                  # 没有声明
        self.assertEqual((self.dir / 'daily-pending.json').read_bytes(), raw)
        self.close(plain, token, key=CLOSE)
        (self.dir / 'daily-pending.json').unlink()
        gateway = self.gateway()
        token = self.claim(gateway, closes=(CLOSE, PASS_CONFIRM))
        raw = (self.dir / 'daily-pending.json').read_bytes()
        for options in (dict(token='other'), dict(token=''), dict(key='pass_track_tab'), dict(page=TRACK),
                        dict(mutating=True)):
            with self.subTest(options), self.assertRaisesRegex(RuntimeError, '非法待核验续步'):
                self.close(gateway, **{'token': token, **options})
        with self.assertRaises(PendingOperationError):
            self.close(gateway, token, module='signin')
        # 重启后不记得声明，只剩原来的「点击空白区域关闭」
        with self.assertRaisesRegex(RuntimeError, '非法待核验续步'):
            self.close(self.gateway(), token)
        self.assertEqual((self.dir / 'daily-pending.json').read_bytes(), raw)
        self.close(self.gateway(), token, key=CLOSE)

    def test_later_claim_replaces_the_declaration(self):
        gateway = self.gateway()
        self.claim(gateway, closes=(CLOSE, PASS_CONFIRM))
        (self.dir / 'daily-pending.json').unlink()
        gateway.journal = self.gateway().journal
        token = self.claim(gateway, 'signin', 'reward_sign', 'signin_claim')
        with self.assertRaisesRegex(RuntimeError, '非法待核验续步'):
            self.close(gateway, token, module='signin')

    def test_declared_close_needs_a_fixed_area(self):
        for key in ('mail_all', 'roam_entry', 'unknown'):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, '没有固定的点击范围'):
                self.claim(self.gateway(), closes=(CLOSE, key))
        self.assertFalse((self.dir / 'daily-pending.json').exists())


if __name__ == '__main__':
    unittest.main()
