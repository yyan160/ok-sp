"""#385 同一组标记、米数和中断，分别跑悬赏、狼人巡逻点、历练战后。只模拟画面和输入。
逐帧用例核对按键顺序。连续场地还跑刷狼人的小地图寻路。历练测到按 F 为止。
"""
import ast
from importlib import import_module
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import key_runtime, modules, page_run, turn_rate
from src.daily_flow.modules import bounty, marker_walk as mw, street_hunt as hunt, training_run as tr
from src.daily_flow.modules.marker_vision import screen_bearing
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests.marker_walk_sim import wall
from tests.training_approach_sim import Handoff
from tests.training_walk_sim import RewardWorld


def marker(dx=0, metres=40):
    page = 'reward_walk' if abs(dx) <= 180 else 'reward_right_small' if dx > 0 else 'reward_left_small'
    return tr.Scene(page, reward_marker=(960+dx, 320), reward_distance=metres)


PROMPT = tr.Scene('reward_prompt')
COVERED = tr.Scene('reward_world')


class Road:
    """在首次按 W 后逐张取样，最后一张持续出现。各入口自行决定何时松键、何时再走。"""
    size, target = (1920, 1080), 1
    hwnd_window = NS(hwnd=1)

    def __init__(self, first, frames, event):
        self.first, self.frames, self.event = first, iter(frames), event
        self.t = self.count = self.walked = 0
        self.held, self.calls, self.observed = set(), [], []
        self.durations = []
        self.last = first
        self.executor = NS(method=NS(hwnd_window=self.hwnd_window), check_enabled=lambda **kw: None, feature_set=None)
        self.config = {tr.ALLOW: True, tr.RATE: tr.SINGLE, '总超时（秒）': 600}

    def clock(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def info_set(self, *args):
        pass

    def log_info(self, text):
        pass

    def in_world(self, view, _):
        return view.page == 'reward_walk'

    def check_exit_policy(self):
        pass

    def _check_binding(self):
        # 悬赏等窗口恢复时已经松键。
        assert not self.held
        self.calls.append('等')

    def check(self):
        if self.walked and self.event == '失焦':
            raise WindowTemporarilyBlocked('失焦')
        if self.held and (self.event == 'F10' or self.event == '接管' and self.entry != hunt):
            raise RuntimeError(self.event)

    def press(self, key):
        together = key == 'space' or key in ('a', 'd') and 'w' in self.held
        assert self.held == ({'w'} if together else set())
        self.held.add(key)
        self.walked += key == 'w'
        self.calls.append(key)

    def release(self, key):
        self.held.remove(key)
        self.calls.append('-'+key)

    def activity_keys(self, keys, seconds, guard, release_when=None):
        if keys == ('w',):
            self.durations.append(seconds)
        key_runtime.hold_keys(lambda key: (self, key), keys, seconds, guard, release_when)
        if keys == ('f',):
            raise Handoff

    def view_turn(self, units, guard):
        guard()
        self.calls.append(('微调' if self.held else '转向', units))

    hotel_turn_step = hotel_steer = view_turn

    def frame(self):
        self.count += 1
        self.sleep(.25)
        if not self.walked:
            return marker() if self.calls else self.first
        if self.event == '定位失效':
            # 模拟上游拒绝给出位置。三个入口都还没有接入大地图定位。
            raise RuntimeError('定位失效')
        self.last = next(self.frames, self.last)
        self.observed.append(bool(self.held))
        return self.last

    def see(self):
        self.guard()
        view = self.frame()
        point = view.reward_marker
        angle = screen_bearing(*point, False) if point else None
        return mw.Sight(self.t, self.count, angle, view.reward_distance, picture=view)

    def along(self, side, until):
        assert not self.held
        self.calls.append(('贴墙', side))
        raise Handoff

    def execute(self, entry):
        self.entry = entry
        lease = NS(assert_valid=lambda: None)
        journal = NS(assert_clear=lambda: None)
        if entry == tr:
            session = tr.open_session(self, self, lease, target=tr.EXERCISE, settings=lambda: None)
            self.guard = session.guard
            tr.execute(self, self, lease, journal, lambda reward: self.frame() if reward else tr.Scene('battle'),
                       session.guard, from_restart=True, expected_energy=100, measure_turn=lambda check: True)
        elif entry == bounty:
            run = bounty.BountyRun(self, self, lease, journal, None)
            self.guard = run.guard
            end = run.approach(NS(fight=False))
            return end.action if end.action == mw.ARRIVED else end.reason
        else:
            person = NS(acting=lambda: self.held and self.event == '接管')
            run = hunt.HuntRun(self, self, lease, journal, NS(claims=0), person=person)
            self.guard = run.guard
            return self.patrol(run)

    def patrol(self, run):
        run.wait = lambda *args: True
        run.alarmed = lambda picture: picture == PROMPT
        run.along = self.along
        return run.approach_by_mark(10)


class Playback:
    def run_road(self, road, entry):
        with patch.object(key_runtime, 'monotonic', road.clock), patch.object(key_runtime, 'sleep', road.sleep), \
                patch.object(turn_rate, 'TURN', turn_rate.TurnRate()), patch.object(turn_rate, 'ready', lambda *a: True), \
                patch.object(hunt, 'monotonic', road.clock), patch.object(tr, 'monotonic', road.clock), \
                patch.object(mw.Eyes, '__call__', lambda eyes: road.see()), \
                patch.object(bounty.street_vision, 'watching', lambda frame: None), \
                patch.object(bounty.ui, 'prompt', lambda picture, *a: picture == PROMPT), \
                patch.object(bounty.ui, 'talk_rows', lambda picture, *a: (picture == PROMPT and (1088, 563), None)), \
                patch.object(tr.combat, 'run_combat', autospec=True, return_value=None):
            try:
                road.end = road.execute(entry)
            except Handoff:
                road.end = '交接'
            except RuntimeError as error:
                road.end = str(error)
            finally:
                self.assertFalse(road.held, road.calls)
        return road


class WalkCases(Playback):
    # 31aad27 的悬赏、巡逻点。转向按步数记，历练按鼠标单位记。
    turn, steer = 1241, [('微调', 60)]
    finish, aside, wall, retry = [], ['d', '-d'], [], []
    lost_steps = ['d', '-d']*3 + ['a', '-a']*6
    start, interval = 90, 15
    limit, holds = 240, 41

    def play(self, *frames, first=marker(), event=None):
        road = Road(first, frames, event)
        return self.run_road(road, self.entry)

    def test_turn_steer_and_arrive(self):
        for side in (1, -1):
            with self.subTest(side=side):
                road = self.play(marker(35, 38), marker(70, 36), PROMPT, first=marker(300*side))
                self.assertEqual(road.end, self.arrived)
                self.assertEqual(road.calls, [('转向', side*self.turn), 'w', *self.steer, '-w', *self.finish])

    def test_approach_from_twenty_metres(self):
        road = self.play(*(marker(0, m) for m in range(18, 3, -2)), PROMPT, first=marker(0, 20))
        self.assertEqual(road.end, self.arrived)
        self.assertEqual(road.calls, ['w', '-w']*len(self.steps) + self.finish)
        self.assertEqual([round(s, 2) for s in road.durations], self.steps)
        self.assertEqual(road.observed, self.seen_while_held)

    def test_brief_cover_releases_then_resumes(self):
        road = self.play(*([COVERED]*6 + [marker()]*2 + [PROMPT]))
        self.assertEqual(road.end, self.arrived)
        self.assertEqual(road.calls, ['w', '-w', *self.aside, 'w', '-w', *self.finish])
        self.assertEqual(road.observed[:6], [True]+[False]*5)

    def test_marker_never_returns(self):
        road = self.play(COVERED)
        self.assertIn(self.lost, road.end)
        self.assertEqual(road.calls, ['w', '-w'] + self.lost_steps + self.wall)

    def test_stuck_no_progress_then_no_turn_response(self):
        road = self.play(marker())
        self.assertIn(self.stuck, road.end)
        self.assertEqual(road.calls, self.blocked + self.wall)

    def test_walk_time_limit(self):
        # 在判定受阻之前近一米，始终有进展，走到时限还离得很远。
        road = self.play(*(marker(0, self.start-i//self.interval) for i in range(1200)), first=marker(0, self.start))
        self.assertIn(self.timeout, road.end)
        self.assertAlmostEqual(road.t, self.limit, delta=2)
        self.assertEqual(road.calls, ['w', '-w']*self.holds + self.wall)

    def test_stop_during_w(self):
        for event in ('失焦', 'F10', '接管', '定位失效'):
            with self.subTest(event=event):
                road = self.play(event=event)
                reason = '手动操作' if event == '接管' and self.entry == hunt else event
                self.assertIn(reason, road.end)
                self.assertEqual(road.calls, ['w', '-w'] + (self.retry if event == '失焦' else []))


JUMPS = ['w', 'space', '-space', ('微调', 4032), 'space', '-space', '-w']


class BountyTests(WalkCases, unittest.TestCase):
    entry, arrived = bounty, mw.ARRIVED
    steps = [1.5, .79, .79, .5, .21]
    seen_while_held = [True]*5 + [False]*4   # 看到对话提示
    retry = ['等']*30
    blocked = ['w', '-w'] + JUMPS + [('转向', 1600)]*5
    lost, stuck, timeout = '看不到目标标记', '反复转动', '超过 240 秒'


class HuntTests(WalkCases, unittest.TestCase):
    entry, arrived = hunt, 0
    start, interval, holds = 110, 10, 45    # 2.5 秒近一米，超过 2.7 秒会试跳
    blocked = JUMPS + ['w', '-w'] + [('转向', 1600)]*5
    steps = [1.5, .79, .79, .5]
    seen_while_held = [True]*5 + [False]*3   # 进入 5 米内，没等到外圈变红
    wall = [('贴墙', 1)]
    lost = stuck = timeout = '交接'

    def test_patrol_marker_disappears_within_25_metres(self):
        road = self.play(COVERED, first=marker(0, 25))
        self.assertEqual(road.end, 0)
        self.assertEqual(road.calls, ['w', '-w'])


class TrainingTests(WalkCases, unittest.TestCase):
    entry, arrived = tr, '交接'
    steps = [2.64]
    seen_while_held = [True]*9 + [False]*2   # 第一张提示松键，再核对两张才按 F
    turn, steer = 2915, [('微调', 211)]
    finish, aside, lost_steps = ['f', '-f'], [], []
    lost, stuck, timeout = '未重获', '转向后宝箱', '60 秒'
    limit, holds = 60, 10
    blocked = ['w', '-w']*2 + [('转向', 4032)]*3

    def test_unreadable_distance_ends_long_hold_before_short_steps(self):
        road = self.play(*([marker(0, None)]*6 + [PROMPT]))
        self.assertEqual(road.end, self.arrived)
        self.assertEqual(road.observed[:2], [True, False])
        self.assertGreater(road.durations[0], 1)
        self.assertGreater(len(road.durations), 1)
        self.assertEqual(set(road.durations[1:]), {.12})


class HotelTests(unittest.TestCase):
    def test_hotel_without_map_or_marker_walk(self):
        from tests import hotel_walk_sim as sim
        from tests.test_import_cycles import runtime_imports

        root = Path(modules.__file__).parent
        blocked = {'exploration', 'marker_walk', 'marker_vision', 'street_map', 'street_ground',
                   'street_way', 'street_routes', 'street_hunt', 'bounty', 'training_run', 'training_reward_walk'}
        hotels = {path.stem for path in root.glob('hotel*.py')}
        prefix = modules.__name__ + '.'
        for name in hotels:
            tree = ast.parse((root / (name+'.py')).read_text(encoding='utf-8'))
            for line, target in runtime_imports(tree, modules.__name__):
                direct = target.removeprefix(prefix).split('.')[0]
                self.assertNotIn(direct, blocked, f'{name}:{line} 引用了 {target}')

        # 同一进程里可能已加载过旅馆、退页或探索。清掉旧引用，确保退页也重新导入。
        with patch.dict(sys.modules), patch.dict(vars(modules)):
            for name in hotels | blocked | {'go_home'}:
                vars(modules).pop(name, None)
                sys.modules.pop(prefix+name, None)
            for name in blocked:
                sys.modules[prefix+name] = None
            for name in sorted(hotels):
                import_module(prefix+name)
            with patch.object(sim, 'hw', modules.hotel_walk):
                result = sim.run(sim.hall('空房间直走'))
            self.assertTrue(result.passed, result.reason)
            self.assertEqual(result.violations, 0)


class Course(Road):
    """同一个目标和矮栏。第一下 W 起计时，按各入口的取帧时刻给出位置和读数。"""

    def __init__(self, angle=0, hidden=0, outage='', low=False, event=None, prompt=True, metres=True, distance=40):
        super().__init__(None, (), event)
        self.world = RewardWorld(angle, 1920, lag=.2)
        self.world.target = (0., distance)
        if low:
            self.world.c.low = (wall(-1, 10, 1, 10),)
        self.hidden, self.outage, self.prompt, self.metres = hidden, outage, prompt, metres
        self.start = self.stop = None
        self.trace, self.samples = [], []
        self.notes = []

    def log_info(self, text):
        self.notes.append(text)

    def sleep(self, seconds):
        self.world.down = 'w' in self.held
        if not self.held.intersection(('a', 'd')):
            self.world.advance(seconds)
        elif self.world.down:
            # 只在算位移时加上斜走的角度。下次读图时镜头没动。
            facing = self.world.yaw
            self.world.yaw += 45 if 'd' in self.held else -45
            self.world.advance(seconds)
            self.world.yaw = facing
        self.t += seconds

    def check(self):
        if self.event and self.held and self.stop is None:
            self.stop = len(self.trace)
        super().check()

    run = Road.activity_keys

    def press(self, key):
        super().press(key)
        self.trace.append((self.t, key))
        if key == 'w' and self.start is None:
            self.start = self.t
        if key == 'space':
            self.world.airborne = self.world.t+.5
        if key in ('a', 'd') and 'w' not in self.held:
            self.world.shuffle(1 if key == 'd' else -1)

    def release(self, key):
        super().release(key)
        self.trace.append((self.t, '-'+key))

    def view_turn(self, units, guard):
        super().view_turn(units, guard)
        self.world.yaw += units*turn_rate.START
        self.trace.append((self.t, self.calls[-1]))

    def hotel_turn_step(self, step, guard):
        self.view_turn(2*step, guard)

    hotel_steer = hotel_turn_step

    def in_world(self, view, _):
        return True

    def frame(self):
        self.guard()
        w = self.world
        elapsed = self.t-self.start if self.start is not None else -1
        covered = 0 <= elapsed < self.hidden
        self.no_map = (self.outage == '起步无图' or self.outage == '无图' and elapsed >= 0
                       or self.outage == '切换时丢标' and elapsed >= hunt.LOST)
        lost = self.no_map or self.outage in ('无定位', '切换时丢标') and elapsed >= 0
        self.at = None if lost else (w.x, w.z, w.yaw)
        if self.entry == hunt and (self.no_map or w.distance() <= hunt.AT):
            covered = True     # 巡逻点到跟前会消失。没有小地图时也读不到它的方位。
        angle, far = w.bearing(), round(w.distance())
        if not self.metres:
            far = None
        self.mark = None if covered else NS(bearing=angle, metres=far)
        if covered:
            view = COVERED
        elif w.distance() <= w.c.tip:
            view = PROMPT if self.prompt else marker(0, far)
        elif self.entry == tr:
            # 正后方只给下沿箭头，不能把它当成正前方的宝箱。
            if abs(angle) == 180:
                x, y, _ = w.on_screen()
                view = tr.Scene('reward_left_edge', reward_edge=(round(x), round(y)))
            else:
                view = w.marker()
        else:
            view = marker(0, far)
        self.count += 1
        self.samples.append((self.t, view, 'w' in self.held))
        self.sleep(w.c.lag)
        return view

    def see(self):
        view = self.frame()
        mark = self.mark
        return mw.Sight(self.t, self.count, mark and mark.bearing, mark and mark.metres, picture=view)

    def patrol(self, run):
        run.journal.path = Path(__file__)
        run.frame = self.frame
        ring = lambda f: None if self.no_map else hunt.Ring(hunt.PLAIN)
        with patch.object(bounty, 'monotonic', self.clock), patch.object(page_run, 'monotonic', self.clock), \
                patch.object(hunt, 'watching', lambda f: False), \
                patch.object(hunt, 'read_ring', ring), patch.object(hunt, 'Ground', lambda: lambda f, t: self.at), \
                patch.object(hunt, 'find_marker', lambda *a, **kw: self.mark), \
                patch.object(hunt.street_map, 'read', lambda f: None), \
                patch.object(hunt.street_ui, 'can_climb', lambda *a: self.prompt and bool(self.world.c.low)):
            return run.approach(10)


class CourseTests(Playback, unittest.TestCase):
    entries = (tr, bounty, hunt)

    def walk(self, entry, **scene):
        road = Course(**scene)
        self.run_road(road, entry)
        road.arrived = road.end == {tr: '交接', bounty: mw.ARRIVED, hunt: 0}[entry]
        if road.stop is not None:
            self.assertEqual(road.trace[road.stop:], [(road.start, '-w')])
        if road.arrived:
            views = [view for _, view, _ in road.samples]
            if entry == tr:
                self.assertEqual(views[-3:], [PROMPT]*3)
                self.assertEqual(road.calls[-3:], ['-w', 'f', '-f'])
            elif entry == bounty:
                self.assertEqual(views[-1], PROMPT)
            else:
                self.assertLessEqual(round(road.world.distance()), hunt.AT)
        return road

    def reached(self, entry, **scene):
        road = self.walk(entry, **scene)
        reason = '没走到巡逻点' if entry == hunt and road.end is None else road.end
        self.assertTrue(road.arrived, (reason, road.t, road.trace))
        return road

    def test_same_four_directions(self):
        for angle in (0, -90, 90, 180):
            for entry in self.entries:
                with self.subTest(angle=angle, entry=entry.__name__):
                    road = self.reached(entry, angle=angle)
                    first = road.calls[0]
                    if angle:
                        self.assertEqual(first[0], '转向')
                        if angle != 180:
                            self.assertGreater(first[1]*angle, 0)
                    else:
                        self.assertEqual(first, 'w')
                    self.assertIn('w', road.calls)
                    self.assertLess(abs(mw.wrap(road.world.yaw)), 35)

    def test_cover(self):
        for seconds in (.5, 2, float('inf')):
            for entry in self.entries:
                with self.subTest(seconds=seconds, entry=entry.__name__):
                    road = self.walk(entry, hidden=seconds)
                    hidden = [held for _, view, held in road.samples if view == COVERED]
                    self.assertTrue(hidden[0])
                    if entry == hunt:
                        # 定位仍在，巡逻点有记下的坐标，能继续走到那里。
                        self.assertTrue(hidden[1])
                        self.assertTrue(road.arrived, road.end)
                    else:
                        self.assertFalse(any(hidden[1:]))
                        # 宝箱要等同一标记，悬赏的星标被挡久了可以侧移找回。
                        self.assertEqual('d' in road.calls, entry == bounty and seconds >= 2)
                        if seconds == float('inf'):
                            self.assertIn('未重获' if entry == tr else '看不到目标标记', road.end)
                            self.assertEqual(road.calls.count('w'), 1)
                        else:
                            self.assertTrue(road.arrived, road.end)
                            self.assertGreaterEqual(road.calls.count('w'), 2)

    def test_map_missing(self):
        for outage in ('无定位', '无图'):
            for entry in self.entries:
                with self.subTest(outage=outage, entry=entry.__name__):
                    road = self.walk(entry, outage=outage)
                    if entry != hunt:
                        self.assertTrue(road.arrived, road.end)
                    elif outage == '无图':
                        self.assertIsNone(road.end)
                        self.assertEqual(road.calls, ['w', '-w'])
                    else:
                        # 定位对不上但图标还在，先松键，等定位超时再按标记走。
                        self.assertTrue(road.arrived, road.end)
                        self.assertIn('小地图对不上，照标记的方向走', road.notes)
                        self.assertGreaterEqual(road.trace[2][0]-road.start, hunt.LOST)

    def test_low_rail(self):
        for entry in self.entries:
            with self.subTest(entry=entry.__name__):
                road = self.reached(entry, low=True)
                # 量过转角的历练要把宝箱留在画面里，只小角度绕行。街上有翻越提示，先试跳。
                if entry == tr:
                    self.assertNotIn('space', road.calls)
                    self.assertTrue(any(isinstance(c, tuple) and c[0] == '转向' for c in road.calls))
                else:
                    self.assertEqual(road.calls.count('space'), 1)
                    self.assertEqual(road.calls[road.calls.index('space')+1], '-space')

    def test_low_rail_without_a_climb_prompt(self):
        road = self.reached(hunt, low=True, prompt=False)
        self.assertNotIn('space', road.calls)
        side = next(key for key in road.calls if key in ('a', 'd'))
        i = road.calls.index(side)
        self.assertEqual(road.calls[i-1:i+3], ['w', side, '-'+side, '-w'])

    def test_interruptions(self):
        for event in ('接管', 'F10', '失焦'):
            for entry in self.entries:
                with self.subTest(event=event, entry=entry.__name__):
                    road = self.walk(entry, event=event)
                    reason = '手动操作' if event == '接管' and entry == hunt else event
                    self.assertIn(reason, road.end)
                    self.assertEqual([a for _, a in road.trace], ['w', '-w'])
                    self.assertEqual(road.stop, 1)

    def test_distance_alone_does_not_prove_interaction(self):
        for entry in self.entries:
            with self.subTest(entry=entry.__name__):
                road = self.walk(entry, prompt=False)
                self.assertEqual(road.arrived, entry == hunt, road.end)
                self.assertNotIn('f', road.calls)
                if entry != hunt:
                    self.assertLessEqual(road.world.nearest, road.world.c.tip)

    def test_no_distance_and_map_lost_far_away(self):
        road = self.walk(hunt, metres=False, outage='无图')
        self.assertIsNone(road.end)
        self.assertEqual(road.calls, ['w', '-w'])

    def test_marker_gone_when_switching_to_it(self):
        road = self.walk(hunt, outage='切换时丢标')
        self.assertIn('小地图对不上，照标记的方向走', road.notes)
        self.assertIsNone(road.end)
        self.assertEqual(road.calls, ['w', '-w'])

    def test_no_map_before_departure_is_not_a_nearby_spot(self):
        missing = self.walk(hunt, outage='起步无图')
        self.assertIsNone(missing.end)
        self.assertEqual(missing.calls, [])
        nearby = self.reached(hunt, distance=4)
        self.assertEqual(nearby.calls, [])
