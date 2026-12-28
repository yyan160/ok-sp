"""#189 单个宝箱的目标跟踪、一次操作和结果核验。

网关、待核验记录、租约、取帧检查和持键都是真实实现；只替换画面识别结果和键盘。
画面内容全部是假设的输入，不代表游戏里的样子。
"""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import key_runtime
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import ActionJournal, PendingOperationError, list_pending_records
from src.daily_flow.modules.exploration import chest_open as co
from src.daily_flow.modules.exploration.chest_open import Chest, Prompt, State, View, open_once
from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked, blocked, hard_stop

ROOT = Path(__file__).resolve().parents[1]
XS = (300, 420, 540)  # 三个相邻目标，间距 120、宽 100
MIDDLE = (470, 440)


class Stopped(Exception):
    """模拟 OK 停止任务时抛出的异常。"""


def view(*states, owner=1, dx=0, xs=XS, page=co.WORLD, reward=co.NONE, reward_owner=None, still=True, **prompt):
    chests = tuple(Chest((x + dx, 400, 100, 80), state) for x, state in zip(xs, states or (State.UNOPENED,) * 3))
    fields = {'owner': owner, 'opens_chest': True, 'key': 'f', 'free': True, **prompt}
    return View(page, chests, Prompt(**fields), reward, reward_owner, still)


U, O, R, X = State.UNOPENED, State.OPENED, State.RESTRICTED, State.UNKNOWN
READY = view()
PANS = (10, 60, 81, 100, 110, 115, 125, 140, 159, 165)  # 间距 120


def after(*states, reward=co.NONE, owner=1, **kwargs):
    """操作后的画面：没有提示，默认已确认镜头没有动。"""
    still = kwargs.pop('still', True)
    seen = view(*(states or (U, O, U)), reward=reward, reward_owner=owner, **kwargs)
    return View(seen.page, seen.chests, None, seen.reward, seen.reward_owner, still)


def panned(pixels, *states, **kwargs):
    """镜头平移 pixels，同时一个箱子移出、另一个移入：画面里仍是三个，序号 1 已是旁边那个。

    默认当作识别层误报镜头没有动，这时位置仍须拦得住；如实报告时写 still=False。"""
    return view(*states, xs=tuple(x - pixels + 120 for x in XS), **kwargs)


SPOT = (420, 400, 100, 80)  # 目标原来的框


def gone(states=(U, U), xs=(300, 540), reward=co.NONE, owner=SPOT, **fields):
    """目标不见了，其余两个还在；默认给齐能给的旁证，用例逐项拿掉。"""
    chests = tuple(Chest((x, 400, 100, 80), state) for x, state in zip(xs, states))
    return View(**{'page': co.WORLD, 'chests': chests, 'reward': reward, 'reward_owner': owner,
                   'still': True, 'empty': (SPOT,), 'no_prompt': True, **fields})


def layer(reward=co.RECEIVED, owner=SPOT):
    """奖励弹层盖住画面：看不到箱子，也看不到地标。"""
    return View(page=co.REWARD, reward=reward, reward_owner=owner)


class Keyboard:
    def __init__(self):
        self.events, self.on_press = [], None

    def press(self, code):
        self.events.append(('down', code))
        if self.on_press:
            self.on_press()

    def release(self, code):
        self.events.append(('up', code))


class Driver:
    """用真实 hold_keys 按键；guard 与实机输入一样在持键期间反复检查。"""
    pending = None
    size = (1920, 1080)

    def __init__(self, scene):
        self.scene, self.boxes = scene, []

    def send(self, action, boxes):
        self.scene.record_at_send = json.loads(self.scene.journal.path.read_text(encoding='utf8'))
        self.boxes.append(tuple(boxes))
        self.scene.sent = True
        with patch.object(key_runtime, 'sleep', new=lambda seconds: None):
            key_runtime.hold_keys(lambda key: (self.scene.keyboard, key), (action,), .001, self.scene.check)


class Scene(unittest.TestCase):
    def setUp(self):
        INTERRUPTIONS.clear()
        self.addCleanup(INTERRUPTIONS.clear)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = ActionJournal(Path(folder.name) / 'daily-pending.json', Path(folder.name) / 'estate-pending.txt')
        self.journal = self.root.for_module('exploration')
        self.leases = WindowLeaseManager()
        self.lease = self.leases.acquire()
        self.addCleanup(self.lease.release)
        self.keyboard, self.sent, self.fault, self.record_at_send = Keyboard(), False, None, None
        self.reads = self.reads_after = 0
        self.sleeps, self.shape, self.done = [], (1080, 1920, 3), set()

    def check(self):
        if self.fault:
            raise self.fault()

    def play(self, before, afterwards=(), *, target_id='box-2', at=MIDDLE, key='f', on_read=None, repeat=False, done=()):
        """before 为操作前的画面，afterwards 为操作后的画面，各自放完后停在最后一张。"""
        queues = {False: list(before), True: list(afterwards)}
        executor = NS(_last_frame_time=100.0)
        self.done = set() if done == () else done
        self.sent, cached = False, NS(shape=self.shape)

        def next_frame():
            executor._last_frame_time += 1
            return cached if repeat else NS(shape=self.shape)

        def recognise(frame):
            self.reads += 1
            self.reads_after += self.sent
            queue = queues[self.sent]
            seen = queue.pop(0) if len(queue) > 1 else queue[0]
            if on_read:
                on_read(self)
            return seen
        task = NS(next_frame=next_frame, executor=executor, sleep=self.sleeps.append,
                  check_runtime=lambda: None)
        self.driver = Driver(self)
        self.gateway = ActionGateway(task, self.root)
        return open_once(task, self.gateway, self.lease, self.driver, recognise,
                         target_id=target_id, at=at, key=key, check=self.check, done=self.done)

    @property
    def presses(self):
        return [code for kind, code in self.keyboard.events if kind == 'down']

    def assert_released(self):
        self.assertEqual(self.keyboard.events, [('down', 'f'), ('up', 'f')])

    def assert_untouched(self, result):
        self.assertEqual(self.keyboard.events, [])
        self.assertFalse(result.pressed or result.opened or result.pending)
        self.assertFalse(self.journal.has_pending())


class BeforePressTests(Scene):
    def test_confirmed_target_is_pressed_once_with_record_written_first(self):
        result = self.play([READY], [after(reward=co.RECEIVED)])
        self.assert_released()
        self.assertEqual((result.target_id, result.pressed, result.opened, result.reward, result.pending),
                         ('box-2', True, True, co.RECEIVED, False))
        self.assertEqual(self.record_at_send['action_id'], 'open-box-2')
        self.assertEqual(self.driver.boxes, [((420, 400, 100, 80),)])
        self.assertFalse(self.journal.has_pending())

    def test_each_missing_or_conflicting_fact_blocks_the_press(self):
        cases = {
            '默认全部未知': View(),
            '目标状态未知': view(U, X, U),
            '提示归属未知': view(owner=None),
            '提示属于左邻': view(owner=0),
            '提示属于右邻': view(owner=2),
            '归属序号越界': view(owner=7),
            '通用提示、NPC、采集物、传送点或解谜': view(opens_chest=False),
            '没有提示': after(U, U, U),
            '按键不符': view(key='e'),
            '付费或费用未知': view(free=False),
            '战斗': view(page='battle'),
            '误开菜单': view(page='menu'),
            '页面未知': view(page='unknown'),
            '已有奖励反馈': view(reward=co.SHOWN),
            '奖励反馈读不出': view(reward=co.UNKNOWN),
        }
        for name, seen in cases.items():
            with self.subTest(name):
                self.assert_untouched(self.play([seen], [after(reward=co.RECEIVED)]))
                if seen.chests:  # 对照：同一画面补齐证据后确实会按
                    self.play([seen, READY], [after(reward=co.RECEIVED)])
                    self.assert_released()
                    self.keyboard.events.clear()

    def test_defaults_are_unknown(self):
        self.assertEqual(Chest((0, 0, 1, 1)).state, State.UNKNOWN)
        self.assertEqual(Prompt(), Prompt(None, False, '', False))
        self.assertEqual(View(), View('unknown', (), None, co.UNKNOWN, None, False, (), False, False))

    def test_opened_or_restricted_target_is_reported_without_press(self):
        self.assertIn('已开', self.play([view(U, O, U)]).reason)
        self.assertIn('受限', self.play([view(U, R, U)]).reason)
        self.assertEqual(self.keyboard.events, [])

    def test_flickering_evidence_never_reaches_two_frames_in_a_row(self):
        flicker = [READY, view(owner=None)] * co.CONFIRM_BUDGET
        self.assert_untouched(self.play(flicker))

    def test_position_must_match_exactly_one_target(self):
        self.assert_untouched(self.play([READY], at=(10, 10)))
        for owner in (0, 1):
            self.assert_untouched(self.play([view(xs=(300, 380, 540), owner=owner)], at=(390, 440)))

    def test_boxes_that_almost_coincide_are_never_pressed(self):
        """指定位置只落在其中一个框里，但两个框差不到两倍抖动，之后分不清：不操作，也不留记录。"""
        for shift, pressed in ((1, False), (4, False), (8, False), (9, True)):
            with self.subTest(shift=shift):
                xs = (420, 420 + shift)
                result = self.play([view(U, U, xs=xs)],
                                   [after(U, O, xs=xs)] * 2 + [after(U, U, xs=xs, reward=co.RECEIVED)] * 4,
                                   at=(519 + shift, 440))
                self.assertEqual((result.pressed, result.opened, self.done), (pressed, False, set()))
                if pressed:  # 分得清时，读成已开后又读成未开仍是矛盾，保留记录
                    self.assertTrue(result.pending)

    def test_box_too_small_to_track_is_never_pressed(self):
        # 小到抖动后可能与原位不重叠的框：读成已开又读成未开会漏掉，所以不操作。
        for size, pressed in (((4, 80), False), ((80, 4), False), ((8, 80), False), ((80, 8), False), ((9, 9), True)):
            def scene(state, dx=0, dw=0, **kwargs):
                seen = after(state, xs=(420 + dx,), owner=0, **kwargs)
                return replace(seen, chests=(Chest((420 + dx, 400, size[0] + dw, size[1]), state),))
            ready = replace(scene(U), prompt=replace(READY.prompt, owner=0))
            for shift in ({'dx': 4}, {'dx': -4, 'dw': -4}):
                with self.subTest(size, **shift):
                    result = self.play([ready], [scene(O, **shift)] * 2 + [scene(U, reward=co.RECEIVED, **shift)] * 2,
                                       at=(421, 401))
                    self.assertEqual((result.pressed, result.opened, self.done), (pressed, False, set()))
                    self.assertEqual(result.pending, pressed)
                    self.journal.path.unlink(missing_ok=True)
            if pressed:  # 对照：证据齐全时照常成功
                self.assertFalse(self.play([ready], [scene(O, reward=co.RECEIVED, dx=4)], at=(421, 401)).pending)

    def test_target_lost_while_confirming_does_not_fall_back_to_a_neighbour(self):
        for pixels in PANS:
            with self.subTest(pixels):
                seen = panned(pixels)
                self.assert_untouched(self.play([READY, seen, seen, seen], [after(reward=co.RECEIVED)]))

    def test_camera_must_stay_within_a_few_pixels_of_the_first_frame(self):
        self.assert_untouched(self.play([READY, view(owner=None, dx=3), view(owner=None, dx=6), view(dx=6)]))
        self.assert_untouched(self.play([READY, replace(READY, chests=tuple(
            Chest((x, 400, 100, 90), U) for x in XS))]))
        self.assertTrue(self.play([READY, view(dx=4)], [after(reward=co.RECEIVED)]).opened)

    def test_any_change_around_the_target_means_lost(self):
        for name, seen in {'少了一个': view(U, U, xs=XS[:2]), '多了一个': view(U, U, U, U, xs=XS + (900,)),
                           '次序变了': view(xs=(420, 300, 540)), '旁边变成已开': view(U, U, O),
                           '旁边读不出': view(X, U, U)}.items():
            with self.subTest(name):
                self.assert_untouched(self.play([READY, seen, READY]))

    def test_pan_by_exactly_one_spacing_is_never_pressed(self):
        # 位置、大小和状态都与原来相同，只有镜头证据能分清。
        for still in (False, 'unknown', 1):
            moved = panned(120, still=still)
            with self.subTest(still):
                self.assert_untouched(self.play([READY, moved], [after(reward=co.RECEIVED)]))
                with self.assertRaisesRegex(RuntimeError, '本次未发送'):
                    self.play([READY, READY, moved], [after(reward=co.RECEIVED)])
                self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def test_camera_must_be_confirmed_on_every_counted_frame(self):
        unsure, got = view(still=False), [after(reward=co.RECEIVED)]
        self.assert_untouched(self.play([READY, unsure] * co.CONFIRM_BUDGET, got))
        self.assertIn('未连续确认', self.play([READY, view(U, O, U, still=False)]).reason)  # 已开、受限的说法也不采信
        # 第一张是基准：它没有看清地标，之后说「没有动」也没有依据。
        self.assertIn('地标', self.play([unsure, READY, READY], got).reason)
        self.assertEqual(self.keyboard.events, [])
        # 对照：中间有一张没看清，重新连续确认后照常操作。
        self.assertFalse(self.play([READY, unsure, READY], got).pending)
        self.assert_released()

    def test_known_limit_exact_pan_reported_as_still(self):
        # 识别层在操作前误报镜头没有动时仍会按错；操作后如实报告就不会算成功。
        result = self.play([READY, panned(120)],
                           [panned(120, U, O, U, reward=co.RECEIVED, reward_owner=1, still=False)])
        self.assertEqual((result.pressed, result.opened, result.pending), (True, False, True))
        self.journal.path.unlink()
        self.keyboard.events.clear()
        self.assert_untouched(self.play([view(O, U, U), panned(120, U, U, U)]))

    def test_last_fresh_frame_must_still_show_the_same_target_and_prompt(self):
        for name, last in {'提示换到旁边': view(owner=2), '提示消失': after(U, U, U), '平移到旁边': panned(100), '旁边变了': view(U, U, O),
                           '少了一个': view(U, U, xs=XS[:2]), '误开菜单': view(page='menu'), '刚变成已开': view(U, O, U),
                           '内容变了': view(opens_chest=False), '按键变了': view(key='e')}.items():
            with self.subTest(name):
                with self.assertRaisesRegex(RuntimeError, '本次未发送'):
                    self.play([READY, READY, last], [after(reward=co.RECEIVED)])
                self.assertEqual(self.keyboard.events, [])
                self.assertFalse(self.journal.has_pending())

    def test_pan_between_confirmation_and_the_last_frame_is_refused(self):
        for pixels in PANS:
            with self.subTest(pixels), self.assertRaisesRegex(RuntimeError, '本次未发送'):
                self.play([READY, READY, panned(pixels)], [after(reward=co.RECEIVED)])
            self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def slow(self, seconds):
        now = [0.]

        def on_read(scene):
            scene.gateway.clock = lambda: now[0]
            now[0] += seconds if scene.reads == 3 else 0
        self.reads = 0
        return self.play([READY], [after(reward=co.RECEIVED)], on_read=on_read)

    def test_stale_last_frame_is_not_acted_on(self):
        with self.assertRaisesRegex(RuntimeError, '动作超时，未发送'):
            self.slow(1.2)
        self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))
        self.assertTrue(self.slow(.5).opened)

    def test_two_confirmations_and_one_last_frame_spaced_in_time(self):
        self.play([READY], [after(reward=co.RECEIVED)])
        self.assertEqual(self.reads - self.reads_after, 3)
        self.assertEqual(self.sleeps, [.15] * 3)  # 两张确认之间一次，核验两次

    def test_position_on_the_edge(self):
        self.assert_untouched(self.play([READY], at=(520, 440)))
        self.assert_untouched(self.play([READY], at=(470, 480)))
        self.assertTrue(self.play([READY], [after(reward=co.RECEIVED)], at=(420, 400)).pressed)

    def test_empty_or_non_text_key_is_refused(self):
        for bad in ('', ' ', None, 70):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.play([view(key=bad)], key=bad)
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))

    def test_only_true_counts_as_a_confirmed_fact(self):
        for bad in ('unknown', 1, None):
            for fact in ('free', 'opens_chest'):
                with self.subTest(fact, value=bad):
                    self.assert_untouched(self.play([view(**{fact: bad})]))

    def test_frame_must_match_the_bound_client_size(self):
        self.shape = (720, 1280, 3)
        with self.assertRaisesRegex(RuntimeError, '与绑定客户区'):
            self.play([READY])
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))

    def test_repeated_frame_object_is_not_a_second_confirmation(self):
        with self.assertRaisesRegex(RuntimeError, '重复画面对象'):
            self.play([READY], repeat=True)
        self.assertEqual(self.keyboard.events, [])

    def test_identifier_that_could_not_be_reviewed_later_is_refused(self):
        for bad in ('', '宝箱', 'a' * 40, 'box-123456', 'a/b'):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.play([READY], target_id=bad)
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))


class ResultTests(Scene):
    def assert_kept(self, result, *, opened, reward):
        self.assertEqual((result.pressed, result.opened, result.reward, result.pending), (True, opened, reward, True))
        self.assert_released()
        record, = list_pending_records(self.root)
        self.assertEqual(record.kind, 'exploration')
        self.assertEqual(record.operation, 'exploration:open-box-2')
        self.assertTrue(record.archivable)
        self.assertIn('结果不明', record.status)

    def test_nothing_weaker_than_the_same_target_opened_counts(self):
        gone = View(co.WORLD, tuple(Chest((x, 400, 100, 80), U) for x in (300, 540)), None, co.NONE, None)
        for name, seen in {'只有提示消失': after(U, U, U), '目标状态读不出': after(U, X, U),
                           '旁边的变成已开': after(O, U, O), '目标消失': gone, '误开菜单': after(page='menu'),
                           '奖励归属未知': after(U, X, U, reward=co.RECEIVED, owner=None),
                           '奖励属于旁边': after(U, X, U, reward=co.RECEIVED, owner=0),
                           '误开的页面上出现奖励': after(U, X, U, page='reward', reward=co.RECEIVED),
                           '全部未知': View()}.items():
            with self.subTest(name):
                self.assert_kept(self.play([READY], [seen]), opened=False, reward=co.UNKNOWN)
                self.keyboard.events.clear()
                self.journal.path.unlink()

    def test_opened_and_reward_are_reported_separately(self):
        for name, seen, opened, reward in (
                ('已开，没有奖励证据', after(), True, co.UNKNOWN),
                ('已开，只看到奖励展示', after(reward=co.SHOWN), True, co.SHOWN),
                ('奖励到账，箱子读不出', after(U, X, U, reward=co.RECEIVED), False, co.RECEIVED)):
            with self.subTest(name):
                self.assert_kept(self.play([READY], [seen]), opened=opened, reward=reward)
                self.keyboard.events.clear()
                self.journal.path.unlink()

    def test_pan_onto_an_open_neighbour_after_the_press_is_not_success(self):
        for pixels in (*PANS, 120):
            for still in (False, True):  # 识别层误报镜头没有动时，位置和旁边的箱子仍须对得上
                with self.subTest(pixels, still=still):
                    seen = replace(panned(pixels, U, O, U, reward=co.RECEIVED, reward_owner=1), still=still)
                    self.assert_kept(self.play([view(U, U, O)], [seen]), opened=False, reward=co.UNKNOWN)
                    self.assert_kept_and_reset()

    def test_staying_chest_needs_a_camera_confirmed_still(self):
        for still in (False, 'unknown', 1):
            with self.subTest(still):
                self.assert_kept(self.play([READY], [after(reward=co.RECEIVED, still=still)]), opened=False,
                                 reward=co.UNKNOWN)
                self.assert_kept_and_reset()

    def test_neighbour_that_was_already_open_proves_nothing(self):
        self.assert_kept(self.play([view(O, U, U)], [after(O, X, U)]), opened=False, reward=co.UNKNOWN)

    def test_changed_surroundings_after_the_press_are_not_success(self):
        for name, seen in {'旁边也变了': after(U, O, O, reward=co.RECEIVED),
                           '正好平移一个间距': panned(120, U, O, U, reward=co.RECEIVED, reward_owner=1)}.items():
            with self.subTest(name):
                self.assert_kept(self.play([view(U, U, O) if '平移' in name else READY], [seen]),
                                 opened=False, reward=co.UNKNOWN)
                self.assert_kept_and_reset()

    def assert_kept_and_reset(self):
        self.keyboard.events.clear()
        self.journal.path.unlink()

    def test_received_is_not_downgraded_by_a_later_display(self):
        got, shown = after(U, X, U, reward=co.RECEIVED), after(U, X, U, reward=co.SHOWN)
        self.assert_kept(self.play([READY], [got, got, shown]), opened=False, reward=co.RECEIVED)

    def test_single_frame_of_evidence_is_not_enough(self):
        self.assert_kept(self.play([READY], [after(reward=co.RECEIVED), after(U, X, U)]), opened=False,
                         reward=co.UNKNOWN)

    def test_evidence_must_be_consecutive(self):
        flicker = [after(reward=co.RECEIVED), after(U, X, U)] * co.VERIFY_BUDGET
        self.assert_kept(self.play([READY], flicker), opened=False, reward=co.UNKNOWN)

    def test_opened_then_unopened_is_a_contradiction(self):
        self.assert_kept(self.play([READY], [after(), after(), after(U, U, U)]), opened=False, reward=co.UNKNOWN)

    def test_contradiction_does_not_need_a_confirmed_camera(self):
        # 镜头未知时读成已开不算证据，但之后又读成未开仍是矛盾。只读到一次时算误读，不影响之后的核验。
        unsure, good = after(still=False), after(reward=co.RECEIVED)
        for between in ([], [View()], [layer(owner=None)] * 3):  # 中间隔着挡住的画面也不忘记
            result = self.play([READY], [unsure, unsure, *between, after(U, U, U), good])
            self.assert_kept(result, opened=False, reward=co.UNKNOWN)
            self.assert_kept_and_reset()
        self.assertFalse(self.play([READY], [unsure, after(U, U, U), good]).pending)

    def test_restricted_after_the_press_is_a_contradiction(self):
        # 操作前确认是可直接打开的箱子，操作后却读成受限：读数互相矛盾，不能清除记录。
        got = dict(reward=co.RECEIVED)
        for name, frames in {
                '看似已开之后': [after(), after(), after(U, R, U, **got), after(U, R, U, **got)],
                '已开之前': [after(U, R, U), after(**got), after(**got)],
                '只出现一帧': [after(), after(), after(U, R, U), after(**got), after(**got)]}.items():
            with self.subTest(name):
                self.keyboard = Keyboard()
                self.journal.path.unlink(missing_ok=True)
                result = self.play([READY], frames)
                self.assert_released()
                self.assertEqual((result.opened, result.pending), (False, True))
                self.assertTrue(self.journal.has_pending())

    def test_opened_survives_later_loss_of_tracking(self):
        self.assert_kept(self.play([READY], [after(), after(), View()]), opened=True, reward=co.UNKNOWN)

    def test_verification_is_bounded_and_never_resends(self):
        self.play([READY], [view()])  # 提示一直还在，也不再按
        self.assertEqual(self.reads_after, co.VERIFY_BUDGET)
        self.assert_released()

    def test_unknown_result_blocks_every_later_target(self):
        self.play([READY], [after(U, X, U)])
        kept = self.journal.path.read_bytes()
        for target, at in (('box-2', MIDDLE), ('box-3', (590, 440))):
            with self.assertRaises(PendingOperationError):
                self.play([view(owner=2)], target_id=target, at=at)
        self.assert_released()
        self.assertEqual(self.journal.path.read_bytes(), kept)

    def test_pending_chest_locks_only_exploration(self):
        self.play([READY], [after(U, X, U)])
        self.assertIs(self.gateway.journal, self.root)  # 运行后换回原来的记录
        for other in ('mail', 'training', 'coffee'):
            self.root.for_module(other).assert_clear()
        with self.assertRaises(PendingOperationError):
            self.root.for_module('exploration').assert_clear()
        # 反过来，其他项目待核验也不挡开箱。
        self.journal.path.unlink()
        self.root.for_module('mail').begin(ActionPlan('mail', 'mail-1', 'reward_mail', 'mail_all', '邮件已领取', mutating=True))
        self.assertFalse(self.play([READY], [after(reward=co.RECEIVED)]).pending)

    def test_three_neighbours_one_after_another(self):
        states = [U, U, U]
        for index, x in enumerate(XS):
            before = view(*states, owner=index)
            states[index] = O
            result = self.play([before], [after(*states, reward=co.RECEIVED, owner=index)],
                               target_id=f'box-{index}', at=(x + 50, 440))
            self.assertEqual((result.target_id, result.opened, result.pending), (f'box-{index}', True, False))
            self.assertEqual(self.driver.boxes, [((x, 400, 100, 80),)])
        self.assertEqual(self.presses, ['f'] * 3)
        # 已处理的那个：提示还指着它也不再按。
        self.assertIn('已开', self.play([view(*states)]).reason)
        self.assertEqual(self.presses, ['f'] * 3)


class VanishTests(Scene):
    """目标在操作后消失。消失本身从不算成功。"""

    def result(self, *frames, before=READY, **kwargs):
        self.keyboard = Keyboard()
        self.journal.path.unlink(missing_ok=True)
        self.reads_after = 0
        result = self.play([before], frames, **kwargs)
        self.assert_released()
        self.assertEqual(result.pending, self.journal.has_pending())
        self.assertEqual(self.done, set() if result.pending else {'box-2'})
        return result.opened, result.reward, result.pending

    def test_complete_evidence_counts_as_opened(self):
        got = gone(reward=co.RECEIVED)
        self.assertEqual(self.result(got), (True, co.RECEIVED, False))
        self.assertEqual(self.reads_after, co.GONE_FRAMES)
        self.assertGreater(co.GONE_FRAMES, co.CONFIRM_FRAMES)
        # 先出现已开外观再消失；中间有几帧特效挡住原位；提示换到旁边的箱子。
        self.assertEqual(self.result(after(), after(), gone(empty=()), got), (True, co.RECEIVED, False))
        self.assertEqual(self.result(View(), gone(empty=()), got), (True, co.RECEIVED, False))
        self.assertEqual(self.result(gone(reward=co.RECEIVED, no_prompt=False, prompt=Prompt(owner=1))),
                         (True, co.RECEIVED, False))

    def test_single_chest_without_neighbours(self):
        alone = view(U, xs=(420,), owner=0)
        self.assertEqual(self.result(gone((), (), reward=co.RECEIVED), before=alone), (True, co.RECEIVED, False))
        self.assertEqual(self.result(View(co.WORLD), before=alone), (False, co.UNKNOWN, True))

    def test_opened_and_received_stay_separate(self):
        self.assertEqual(self.result(gone(reward=co.SHOWN)), (True, co.SHOWN, True))
        self.assertEqual(self.result(gone()), (False, co.UNKNOWN, True))
        self.assertIn('没有奖励证据', self.journal.path.read_text(encoding='utf8'))

    def test_look_alikes_are_not_an_opening(self):
        got = dict(reward=co.RECEIVED)
        for name, seen in {
                '原位被挡或没认出，不能确认是空的': gone(empty=(), **got),
                '确认为空的是旁边的位置': gone(empty=((300, 400, 100, 80),), **got),
                '原位只对上一部分': gone(empty=((425, 400, 100, 80),), **got),
                '镜头是否移动未知': gone(still=False, **got),
                '镜头证据不是明确的真': gone(still='unknown', **got),
                '走远，全都看不到': gone((), (), **got),
                '旁边的箱子移到原位': gone(xs=(300, 420), **got),
                '旁边的箱子也变了': gone((U, O), **got),
                '旁边又少了一个': gone((U,), (300,), **got),
                '旁边多出一个': gone((U, U, U), (300, 540, 660), **got),
                '次序变了': gone(xs=(540, 300), **got),
                '菜单盖住': gone(page='menu', **got),
                '页面未知': gone(page='unknown', **got),
                '有没有提示未知': gone(no_prompt=False, **got),
                '提示还在，归属未知': gone(prompt=Prompt(), **got),
                '提示归属越界': gone(prompt=Prompt(owner=2), **got),
                '没有奖励': gone(),
                '奖励归属未知': gone(owner=None, **got),
                '奖励属于旁边的箱子': gone(owner=1, **got),
                '奖励属于旁边位置上的采集物': gone(owner=(540, 400, 100, 80), **got)}.items():
            with self.subTest(name):
                opened, _, pending = self.result(seen)
                self.assertEqual((opened, pending), (False, True))
                self.assertEqual(self.reads_after, co.VERIFY_BUDGET)

    def test_evidence_must_last_several_frames_in_a_row(self):
        got = gone(reward=co.RECEIVED)
        short = [got] * (co.GONE_FRAMES - 1) + [gone(empty=(), reward=co.RECEIVED)]
        self.assertEqual(self.result(*short * co.VERIFY_BUDGET)[::2], (False, True))

    def test_chest_that_comes_back_was_not_opened(self):
        # 识别漏了几帧：箱子又出现在原位，哪怕这时读不出状态，也推翻之前的「消失」。
        missed = [gone(reward=co.SHOWN)] * co.GONE_FRAMES
        for name, back in {'未开': after(U, U, U), '读不出': after(U, X, U)}.items():
            for frames in (missed, [gone()] * co.GONE_FRAMES):
                with self.subTest(name):
                    later = [back] + [gone(reward=co.RECEIVED)] * co.GONE_FRAMES
                    self.assertEqual(self.result(*frames, *later)[::2], (False, True))

    def test_target_back_in_place_counts_whatever_the_others_look_like(self):
        def scene(state, box=SPOT, others=((300, U), (540, U)), **fields):
            left, right = (tuple(Chest((x, 400, 100, 80), kind) for x, kind in others if (x < 420) == side)
                           for side in (True, False))
            return View(**{'page': co.WORLD, 'chests': (*left, Chest(box, state), *right), 'still': True, **fields})
        places = {'旁边也对得上': {}, '旁边误读': {'others': ((300, X), (540, U))}, '旁边变成已开': {'others': ((300, O), (540, U))},
                  '旁边少一个': {'others': ((300, U),)}, '旁边全没了': {'others': ()},
                  '偏 5 像素': {'box': (425, 400, 100, 80)}, '偏半个箱子': {'box': (460, 430, 100, 80)},
                  '框变大': {'box': (410, 380, 120, 110)}, '镜头未知': {'still': False}, '页面未知': {'page': 'unknown'}}
        end = [layer()] * 2 + [gone(reward=co.RECEIVED)] * co.GONE_FRAMES
        starts = {'消失后': ([gone()] * co.GONE_FRAMES, (U, X, O, R)), '已开后': ([after()] * 2, (U, R)), '一开始': ([], (R,))}
        for start, (frames, states) in starts.items():
            for name, place in places.items():
                for state in states:
                    with self.subTest(start, place=name, state=state):
                        self.assertEqual(self.result(*frames, scene(state, **place), *end)[::2], (False, True))
            # 对照：没有又出现时会成功
            self.assertEqual(self.result(*frames, *end), (True, co.RECEIVED, False))

    def test_neighbour_overlapping_the_place_is_not_the_target(self):
        xs = (340, 420, 540)  # 左边那个的框与目标重叠，但一直在自己的位置
        got = dict(reward=co.RECEIVED)
        self.assertEqual(self.result(after(), after(**got), before=view())[2], False)
        self.assertEqual(self.result(after(xs=xs), after(xs=xs), after(xs=xs, **got), before=view(xs=xs)),
                         (True, co.RECEIVED, False))
        self.assertEqual(self.result(*[gone(xs=(340, 540))] * 5, gone(xs=(340, 540), **got), before=view(xs=xs)),
                         (True, co.RECEIVED, False))
        # 只是贴着边、没有重叠的，也不算目标又出现。
        for box in ((520, 400, 20, 80), (420, 480, 100, 80), (400, 400, 20, 80), (420, 320, 100, 80)):
            touching = replace(gone(), chests=(*gone().chests, Chest(box, U)))
            self.assertEqual(self.result(*[gone()] * 4, touching, gone(**got)), (True, co.RECEIVED, False))

    def test_vanished_stays_true_when_the_place_is_covered_later(self):
        covered = gone(empty=(), reward=co.RECEIVED)
        self.assertEqual(self.result(*[gone()] * co.GONE_FRAMES, covered), (True, co.RECEIVED, False))
        self.assertEqual(self.reads_after, co.GONE_FRAMES + co.CONFIRM_FRAMES)

    def test_success_needs_a_last_look_at_the_same_scene(self):
        for start in ([gone()] * co.GONE_FRAMES, [after()] * 2):
            for name, last in {'停在弹层': layer(), '什么都没认出': View(), '菜单': gone(page='menu'), '镜头未知': gone(still=False),
                               '旁边变了': gone((U, O)), '旁边少了一个': gone((U,), (300,))}.items():
                with self.subTest(name):
                    self.assertEqual(self.result(*start, *[layer()] * 2, last), (True, co.RECEIVED, True))
                    self.assertIn('没有回到', self.journal.path.read_text(encoding='utf8'))
            self.assertEqual(self.result(*start, *[layer()] * 2, gone(empty=())), (True, co.RECEIVED, False))

    def test_vanished_before_the_press_is_never_pressed(self):
        self.assert_untouched(self.play([READY, gone(prompt=READY.prompt)], [gone(reward=co.RECEIVED)]))
        with self.assertRaisesRegex(RuntimeError, '本次未发送'):
            self.play([READY, READY, gone(prompt=READY.prompt)], [gone(reward=co.RECEIVED)])
        self.assertEqual((self.keyboard.events, self.journal.has_pending(), self.done), ([], False, set()))

    def test_reward_layer_does_not_end_the_check(self):
        cover = [layer()] * 8
        self.assertEqual(self.result(*cover, gone()), (True, co.RECEIVED, False))
        self.assertEqual(self.result(*cover, after(still=True)), (True, co.RECEIVED, False))

    def test_after_a_layer_the_camera_must_be_confirmed_still(self):
        # 弹层期间镜头可能动过：只看位置相同不够。
        for name, seen in {'原位已开，镜头未知': after(still=False), '不见了，镜头未知': gone(still=False),
                           '原位已开，镜头证据不是明确的真': after(still='unknown'),
                           '不见了，镜头证据不是明确的真': gone(still='unknown'),
                           '不见了，但在菜单里': gone(page='menu'),
                           '不见了，原位写得不完整': gone(empty=(SPOT[:2],)),
                           '弹层一直不关': layer(), '回来后什么都没认出': View()}.items():
            with self.subTest(name):
                self.assertEqual(self.result(*[layer()] * 3, seen), (False, co.RECEIVED, True))
                self.assertEqual(self.reads_after, co.VERIFY_BUDGET)

    def test_reward_seen_with_an_unknown_camera_is_not_ours(self):
        by_index = after(U, X, U, reward=co.RECEIVED, still=False)
        self.assertEqual(self.result(View(), by_index), (False, co.UNKNOWN, True))
        self.assertEqual(self.result(*[gone(still=False, reward=co.RECEIVED)] * 3, gone()), (False, co.UNKNOWN, True))

    def test_target_is_done_only_after_the_record_is_cleared(self):
        with patch.object(ActionJournal, 'confirm', side_effect=OSError), self.assertRaises(OSError):
            self.play([READY], [gone(reward=co.RECEIVED)])
        self.assertEqual((self.done, self.journal.has_pending()), (set(), True))

    def test_layer_of_something_else_is_not_our_reward(self):
        for owner in (None, 1, (540, 400, 100, 80)):
            with self.subTest(owner):
                self.assertEqual(self.result(*[layer(owner=owner)] * 3, gone()), (False, co.UNKNOWN, True))
        other = View(page='menu', reward=co.RECEIVED, reward_owner=SPOT)
        self.assertEqual(self.result(*[other] * 3, gone()), (False, co.UNKNOWN, True))

    def test_done_target_is_refused_and_the_neighbour_keeps_its_own_id(self):
        self.play([READY], [gone(reward=co.RECEIVED)])
        self.assertEqual(self.done, {'box-2'})
        reads = self.reads
        # 同一编号不再处理，哪怕给的是旁边箱子的位置；没有取画面，也没有按键。
        rest = View(co.WORLD, gone().chests, Prompt(1, True, 'f', True), co.NONE, still=True)
        self.assertIn('已处理', self.play([rest], [rest], at=(590, 440), done=self.done).reason)
        self.assertEqual((self.presses, self.reads), (['f'], reads))
        # 旁边的箱子用自己的编号照常处理，序号已经变了也不混淆。
        last = View(co.WORLD, gone().chests[:1], None, co.RECEIVED, (540, 400, 100, 80), True,
                    (SPOT, (540, 400, 100, 80)), True)
        self.assertTrue(self.play([rest], [last], target_id='box-3', at=(590, 440), done=self.done).opened)
        self.assertEqual((self.presses, self.done), (['f', 'f'], {'box-2', 'box-3'}))

    def test_target_id_and_done_must_have_the_right_type(self):
        for target_id, done in ((5, set()), (None, set()), (b'box', set()), ('box-2', ['box-2']), ('box-2', 'box-2'),
                                ('box-2', frozenset()), ('box-2', {}), ('box-2', None)):
            with self.subTest(target_id, done=done), self.assertRaises(ValueError):
                self.play([READY], [gone(reward=co.RECEIVED)], target_id=target_id, done=done)
        self.assertEqual((self.keyboard.events, self.reads), ([], 0))
        self.assertTrue(self.play([READY], [gone(reward=co.RECEIVED)], done={'BOX-2'}).pressed)  # 按原样比较

    def test_unconfirmed_target_is_not_marked_done(self):
        for seen in (gone(), gone(reward=co.SHOWN), after()):
            self.result(seen)  # result 核对 done 仍为空
        self.journal.path.unlink()
        self.play([view(U, O, U)])
        self.assertEqual(self.done, set())


class InterruptionTests(Scene):
    FAULTS = {'F10 或用户接管': (lambda: hard_stop('按下 F10，停止本次前台操作'), RuntimeError),
              '失焦': (lambda: blocked('所选窗口不在前台，已停止输入。'), WindowTemporarilyBlocked),
              '任务停止': (lambda: Stopped('停止'), Stopped)}

    def each(self):
        for name, (fault, kind) in self.FAULTS.items():
            with self.subTest(name):
                self.fault = None
                self.keyboard = Keyboard()
                self.journal.path.unlink(missing_ok=True)
                yield fault, kind

    def test_before_the_press_nothing_is_sent_or_recorded(self):
        for fault, kind in self.each():
            for stop_at in (1, 2, 3):  # 首次读取、连续确认、发送前复读
                self.fault, self.reads = None, 0
                with self.assertRaises(kind):
                    self.play([READY], on_read=lambda s: setattr(s, 'fault', fault if s.reads == stop_at else None))
                self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def test_while_holding_the_key_is_released_and_the_record_kept(self):
        for fault, kind in self.each():
            self.keyboard.on_press = lambda: setattr(self, 'fault', fault)
            with self.assertRaises(kind):
                self.play([READY], [after(reward=co.RECEIVED)])
            self.assert_released()
            self.assertEqual(self.reads_after, 0)
            self.assertIn('发送异常', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_while_verifying_the_record_is_kept_and_evidence_not_used(self):
        for fault, kind in self.each():
            with self.assertRaises(kind):
                self.play([READY], [after(reward=co.RECEIVED)],
                          on_read=lambda s: setattr(s, 'fault', fault if s.sent else None))
            self.assert_released()
            self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_stop_before_the_first_frame_reads_nothing(self):
        self.fault = Stopped
        with self.assertRaises(Stopped):
            self.play([READY])
        self.assertEqual((self.reads, self.keyboard.events), (0, []))

    def test_run_ending_after_the_press_keeps_the_record(self):
        def cancel():
            raise Stopped
        for name, end in {'总超时': lambda s: setattr(s.gateway, 'deadline', 0),
                          '租约失效': lambda s: s.lease.release(),
                          '任务停止': lambda s: setattr(s.gateway.task, 'check_runtime', cancel)}.items():
            with self.subTest(name):
                self.keyboard, self.reads_after = Keyboard(), 0
                self.lease.release()
                self.lease = self.leases.acquire()
                self.addCleanup(self.lease.release)
                self.journal.path.unlink(missing_ok=True)
                with self.assertRaises((RuntimeError, Stopped)):
                    self.play([READY], [after(reward=co.RECEIVED)], on_read=lambda s: s.sent and end(s))
                self.assert_released()
                self.assertEqual(self.reads_after, 1)
                self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_run_ending_while_the_deciding_frame_is_recognised_keeps_the_record(self):
        # 第二张证据帧还在识别时任务停止、租约失效或超时：这张证据不能用来清除记录。
        def cancel():
            raise Stopped
        for name, end in {'总超时': lambda s: setattr(s.gateway, 'deadline', 0),
                          '租约失效': lambda s: s.lease.release(),
                          '任务停止': lambda s: setattr(s.gateway.task, 'check_runtime', cancel)}.items():
            with self.subTest(name):
                self.keyboard, self.reads_after = Keyboard(), 0
                self.lease.release()
                self.lease = self.leases.acquire()
                self.addCleanup(self.lease.release)
                self.journal.path.unlink(missing_ok=True)
                with self.assertRaises((RuntimeError, Stopped)):
                    self.play([READY], [after(reward=co.RECEIVED)], on_read=lambda s: s.reads_after == 2 and end(s))
                self.assert_released()
                self.assertEqual(self.reads_after, 2)
                self.assertIn('核验中断', json.loads(self.journal.path.read_text(encoding='utf8'))['uncertain'])

    def test_lost_lease_or_expired_run_stops_before_the_press(self):
        self.lease.release()
        with self.assertRaisesRegex(RuntimeError, '租约已失效'):
            self.play([READY])
        self.lease = self.leases.acquire()
        self.addCleanup(self.lease.release)
        with self.assertRaisesRegex(RuntimeError, '总超时'):
            self.play([READY], on_read=lambda s: setattr(s.gateway, 'deadline', 0))
        self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))


class NotWiredTests(unittest.TestCase):
    @staticmethod
    def mentions(word):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]
        return {path.name for path in files if word in path.read_text(encoding='utf8')} - {word + '.py'}

    def test_nothing_in_the_app_refers_to_the_module(self):
        self.assertIn('pc_cycle.py', self.mentions('roam_paging'))  # 对照：同样的查找能发现已接入的模块
        self.assertEqual(self.mentions('chest_open'), {'chest_view.py'})


if __name__ == '__main__':
    unittest.main()
