"""合成拾取文字和街道，不连接游戏。"""
from contextlib import contextmanager, nullcontext
from importlib.util import find_spec
from itertools import cycle
import json
from math import ceil, dist
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

import cv2
import numpy as np

from src.daily_flow import axis_keys, battle_mode, minimap_lock, reconnect
from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.modules import gather, gather_routes as files, street_hunt as street
from src.daily_flow.modules.bounty import BountyRun
from src.daily_flow.modules.street_ui import SPOTS
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from src.resolution import normalize_frame
from tests.street_walk_sim import Block, stage
from tests.test_street_hunt import Street

GOLD = '金枝槲寄生'
STAMP = '2026-12-27 12:34:56'
STOP = '按下 F10，停止本次前台操作'


def road(spot=SPOTS[0]):
    return dict(巡逻点=str(spot), 日期=STAMP, 轨迹=[dict(位置=[0, y]) for y in range(0, 25, 2)])


def messages(top, *items):
    return [(f'{name}×{count}', (1750, top+i*42)) for i, (name, count) in enumerate(items)]


class Rail(Block):
    """和街道模拟一样，跳起后 .8 秒能越过低栏。"""
    def __init__(self, fences, misses=0):
        super().__init__()
        self.land, self.walls = (0, 160), []
        self.low = [(self.x-3, self.y-y-.5, self.x+3, self.y-y) for y in fences]
        self.misses, self.air = misses, 0
        self.actions = []

    def keys(self, keys, *args, **kwargs):
        if keys in (('space',), ('s',)):
            self.actions.append((keys[0], self.start-self.y, self.yaw))
        if keys == ('space',):
            if self.misses:
                self.misses -= 1
            else:
                self.air = self.now+.8
        super().keys(keys, *args, **kwargs)

    def go(self, far):
        self.walls = self.low if self.now >= self.air else []
        super().go(far)


class Track(unittest.TestCase):
    def test_only_space_and_only_once_per_press(self):
        seen = []
        held = iter((False, True, True, False, True))
        with patch.object(axis_keys, 'threading', MagicMock()):
            watch = gather.SpaceWatch(lambda k, _: seen.append(k), lambda *_: None, read=lambda _: next(held))
            watch._stop.wait.side_effect = [False]*4+[True]
            watch._loop()
        self.assertEqual(seen, ['space', 'space'])
        self.assertNotIn('space', axis_keys.KEYS)

    def test_clean_keeps_pickups_and_jumps_and_original(self):
        points = [dict(位置=[x, 0]) for x in (0, 1, 2, 3, 2, 1, 0, -1)]
        self.assertEqual(files.clean(points), [points[0], points[-1]])
        self.assertEqual(len(points), 8)
        points[2]['拾取'] = [[GOLD, 2]]
        points[4]['空格'] = dict(位置=[2, 0], 朝向=90)
        kept = files.clean(points)
        self.assertEqual([p['拾取'] for p in kept if '拾取' in p], [[[GOLD, 2]]])
        self.assertIn(points[4], kept)
        self.assertEqual(kept[-1], points[-1])

    def test_shortcuts_keep_every_corner_within_one_metre(self):
        route = gather.Trail(None)
        route.origin, route.axis = (0, 0), 0
        route.path = [(0, 0), (0, 1), (0, 2), (1, 2), (2, 2), (3, 2)]
        self.assertLessEqual(route.turn((0, 0, 0)), 30)

    def test_rejoin_is_limited_by_distance_along_the_road(self):
        route = gather.Trail(None)
        route.origin, route.axis = (0, 0), 0
        route.path = [(0, y) for y in range(24)]+[(2, y) for y in reversed(range(24))]
        for _ in range(5):
            self.assertAlmostEqual(route.turn((2, 10, 0)), -90)
            self.assertEqual(route.index, 1)
        route.turn((.2, 10, 0))
        self.assertEqual(route.index, 11)


class Reading(unittest.TestCase):
    def test_new_rows_and_fading_at_four_sizes(self):
        # 把字块画成不同灰度的小方块，替身只读裁出来的方块。
        names = ['金枝', '槲寄生', 'x1', '叶', '×12', '图标', 'x', '2']
        def ocr(*, frame, **_):
            boxes = []
            _, _, areas, centres = cv2.connectedComponentsWithStats((frame[:, :, 0] > 15).astype(np.uint8))
            for (x, y), area in zip(centres[1:], areas[1:]):
                if area[4] >= 20:
                    i = round(frame[round(y), round(x), 0]/25)
                    boxes.append(NS(name=names[i-1], x=x-2, y=y-2, width=4, height=4))
            return boxes[::-1]

        for size in (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160):
            picks = gather.Pickups()

            def show(*rows):
                image = np.zeros((1080, 1920, 3), np.uint8)
                for y, words in rows:
                    for x, word in zip((1655, 1686, 1735, 1795), (6, *words)):
                        image[y-5:y+5, x-6:x+6] = word*25
                return picks.see(normalize_frame(cv2.resize(image, size)), NS(ocr=ocr))

            with self.subTest(size=size):
                self.assertEqual(show(), [])
                self.assertEqual(show((397, [1, 2, 3])), [(GOLD, 1)])
                self.assertEqual(show((409, [1, 2, 3])), [])
                self.assertEqual(show((409, [4, 5]), (451, [1, 2, 3])), [('叶', 12)])
                self.assertEqual(show((409, [4, 5])), [])
                self.assertEqual(show((409, [4, 7, 8])), [('叶', 2)])
                self.assertEqual(show((397, [4, 7]), (439, [3])), [])
                self.assertEqual(show((397, [1, 2, 3]), (439, [1, 2, 3])), [(GOLD, 1)]*2)
                self.assertEqual(picks.total, {GOLD: 3, '叶': 14})


class PickupRows(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(gather, 'read', lambda frame, *args, **kw: frame))
        self.picks = gather.Pickups()

    def show(self, top, count):
        return self.picks.see(messages(top, *[(GOLD, 1)]*count), None)

    def test_equal_lines_are_separate_and_stay_once(self):
        for n, expected in ((1, 1), (2, 2), (2, 2), (1, 2), (0, 2), (2, 4)):
            self.show(409, n)
            self.assertEqual(self.picks.total[GOLD], expected)

    def test_fifth_and_sixth_equal_rows_then_only_fading(self):
        for n in range(1, 7):
            self.assertEqual(self.show(397, min(n, 4)), [(GOLD, 1)])
            for top in (401, 409, 407, 410, 409):
                self.assertEqual(self.show(top, min(n, 4)), [])
        for n in (3, 3, 2, 1, 0):
            self.assertEqual(self.show(409, n), [])
        self.assertEqual(self.picks.total, {GOLD: 6})

    def test_late_frames_can_miss_the_start_or_end_of_a_slide(self):
        # 第五次只看到旧行下移，第六次只看到新行入场。中途停下，最下面两行淡出。
        for top, count, new in ((409, 4, 4), (431, 4, 0), (409, 4, 1), (409, 4, 0),
                                (409, 2, 0), (399, 2, 1), (409, 2, 0), (409, 1, 0), (409, 2, 1)):
            self.assertEqual(self.show(top, count), [(GOLD, 1)]*new)
        self.assertEqual(self.picks.total, {GOLD: 7})

    def test_two_new_equal_rows_between_pictures(self):
        # 第一行还没读全。再看到时，上面已经有两行，最下面一行已消失。
        self.assertEqual(self.show(451, 3), [(GOLD, 1)]*3)
        self.assertEqual(self.show(397, 4), [(GOLD, 1)]*2)
        self.assertEqual(self.show(409, 4), [])
        self.assertEqual(self.picks.total, {GOLD: 5})

    def test_fading_words_can_be_unreadable_for_one_picture(self):
        rows = messages(409, (GOLD, 1), ('叶', 2), ('花', 3), ('草', 4))
        self.picks.see(rows, None)
        for faded in (rows[:2]+rows[3:], rows, rows[:2], rows[:1], []):
            self.assertEqual(self.picks.see(faded, None), [])
        self.assertEqual(self.picks.total, {GOLD: 1, '叶': 2, '花': 3, '草': 4})


class Flow(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / files.FILE
        self.routes = files.Routes(self.path)
        self.info, self.log = {}, []

    @contextmanager
    def visit(self, city, config, words=lambda _: []):
        def say(key, text):
            self.info[key] = text
            self.log.append(text)
        task = NS(config=config, sleep=city.sleep, info_set=say, log_info=self.log.append, executor=NS(),
                  main_page=lambda frame, _: {'world': street.HOME, 'menu': street.MENU}.get(frame.page),
                  in_world=lambda frame, _: frame.page == 'world')
        with (stage(city) as native, patch.object(gather, 'read', lambda frame, *args, **kw: words(frame)),
              patch.object(street.street_ui, 'can_climb', lambda *_: False)):
            run = gather.GatherRun(task, native, None, NS(path=self.path), street.settings({}), person=city)
            run.check_settings(self.routes)
            try:
                yield run
            finally:
                self.assertIsNone(city.held)
                self.assertNotIn('f', city.log)

    def record(self, stop, jump=False, loop=False, repeated=False, outage=None):
        """outage：录到第几张时断线十秒。"""
        city = Street(land=(-50, 0))
        back = 0.
        config = {gather.RECORD: True, gather.START: str(SPOTS[1])}
        count = 0

        def step():
            nonlocal count, outage, back
            self.assertIn(gather.READY, self.log)
            city.taken = 0
            if count == outage:
                outage, back = None, city.now+10
            if city.now < back:
                return city.look()
            count += 1
            city.pass_time((.1, .5, .2)[count % 3] if repeated else .25)
            if jump and count in (4, 7):
                # 在两帧之间按下又松开。一次贴近前帧，一次贴近后帧。
                watch.call_args.args[0]('space', city.now-(.24 if count == 4 else .01))
            if count > 8:
                if stop:
                    raise stop
                city.unmapped = True
            if loop:
                city.x = SPOTS[1].x-50+(1, 2, 3, 4, 5, 3, 3.6, 3.9)[count-1]
            else:
                city.x += 1
                city.y += .5
            return city.look()

        def read(frame):
            if repeated:
                return messages(397 if count == 5 else 409, *[(GOLD, 1)]*4)
            return messages(409, (GOLD, 1), (GOLD, 1)) if count in (3, 4) else []

        with (self.visit(city, config, read) as run, patch.object(gather, 'SpaceWatch') as watch,
              patch.object(street.street_ui, 'can_climb', lambda frame, _: frame.place[0] == SPOTS[1].x-47)):
            run.task.next_frame = lambda: self.fail('录制时不能自动处理弹窗')
            run.task.executor.next_frame = step
            run.gate = NS(accept=lambda frame, *_args, **_kw: frame, resumed=False)
            run.native.check = lambda: None
            try:
                with (patch.object(reconnect, 'wall_time', lambda: city.now),
                      patch.object(street, 'monotonic', reconnect.monotonic),
                      patch.object(reconnect, 'is_reconnecting', lambda *_: city.now < back)):
                    result = run.run(self.routes)
            finally:
                watch.return_value.stop.assert_called_once()
            self.assertEqual(city.visited, [SPOTS[1]])
            self.assertLessEqual(count, 21)
            self.assertEqual(city.yaw, 0)
            self.assertTrue(city.acting())
            with self.assertRaisesRegex(RuntimeError, '手动操作'):
                run.guard()
        return result

    def test_repeated_material_keeps_the_detour(self):
        result = self.record(RuntimeError(STOP), loop=True, repeated=True)
        self.assertIn('捡到金枝槲寄生 5 个', result)
        saved, = files.Routes(self.path).saved.values()
        self.assertIn(dict(位置=[0, 5], 拾取=[[GOLD, 1]]), saved['轨迹'])

    def test_record_marks_on_nearest_frame_with_relative_heading(self):
        self.record(RuntimeError(STOP), jump=True)
        saved, = files.Routes(self.path).saved.values()
        points = saved['轨迹']
        self.assertEqual(saved['原始轨迹'], points)
        self.assertAlmostEqual(saved['录制秒数'], 2.25)
        self.assertEqual([i for i, p in enumerate(points) if '空格' in p], [3, 7])
        self.assertEqual(points[3]['空格'], dict(位置=[1.5, 3], 朝向=-90, 翻越=True))
        self.assertFalse(points[7]['空格']['翻越'])
        self.assertIn('拾取', points[3])

    def test_an_outage_while_recording_changes_nothing(self):
        self.addCleanup(reconnect._spent.set, 0.)
        saved = []
        for outage in (None, 2, 5):
            reconnect._spent.set(0.)
            self.path.unlink(missing_ok=True)
            self.routes = files.Routes(self.path)
            self.record(RuntimeError(STOP), jump=True, outage=outage)
            (road,) = files.Routes(self.path).saved.values()
            self.assertEqual(round(reconnect.offline()), 10 if outage else 0)
            saved.append({key: road[key] for key in ('轨迹', '原始轨迹', '录制秒数')})
        for after in saved[1:]:
            self.assertAlmostEqual(after.pop('录制秒数'), 2.25, delta=.3)      # 断线那十秒不算
            self.assertEqual(after, {key: saved[0][key] for key in after})

    def test_loop_saved_both_ways_and_press_nearer_the_following_point(self):
        self.record(RuntimeError(STOP), jump=True, loop=True)
        saved, = files.Routes(self.path).saved.values()
        raw, short = saved['原始轨迹'], saved['轨迹']
        self.assertEqual([p['位置'][1] for p in raw], [0, 1, 2, 3, 4, 5, 3, 3.9])
        self.assertEqual(short, files.clean(raw))
        self.assertLess(len(short), len(raw))
        self.assertEqual(short[-1]['空格']['位置'], [0, 3.6])
        self.assertEqual(short[3]['拾取'], [[GOLD, 1]]*2)

    def test_old_file_and_bad_new_fields(self):
        self.routes.saved['旧路'] = road()
        self.routes.save()
        self.assertEqual(files.Routes(self.path).saved, self.routes.saved)
        for bad in [dict(录制秒数=-1), dict(原始轨迹=[]),
                    dict(轨迹=[dict(位置=[0, 0]), dict(位置=[1, 0], 空格=dict(位置=[1, 0], 朝向=400))])]:
            self.routes.saved['坏路'] = road() | bad
            self.routes.save()
            with self.assertRaisesRegex(RuntimeError, '损坏'):
                files.Routes(self.path)

    def test_record_own_keys_and_f10_then_load(self):
        result = self.record(RuntimeError(STOP))
        self.assertEqual(known_cause(result).kind, Kind.FINISHED)
        self.assertIn('捡到金枝槲寄生 2 个', result)
        saved = files.Routes(self.path).all
        name, = saved
        self.assertIn(name, result)
        track = saved[name]['轨迹']
        self.assertEqual(track[-1]['位置'], [4, 8])
        self.assertEqual(track[3]['拾取'], [[GOLD, 1]]*2)
        self.assertNotIn('拾取', track[4])

    def test_lost_position_saves_only_known_part(self):
        result = self.record(None)
        self.assertEqual(known_cause(result).kind, Kind.PARTIAL)
        self.assertIn('定位丢失', result)
        saved, = files.Routes(self.path).all.values()
        self.assertEqual(saved['轨迹'][-1]['位置'], [4, 8])

    def test_focus_loss_is_not_f10(self):
        with self.assertRaises(WindowTemporarilyBlocked):
            self.record(WindowTemporarilyBlocked('失焦'))
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(find_spec('ok'), '需要 OK')
    def test_stop_from_quick_toggle_also_saves(self):
        from ok.task.exceptions import TaskDisabledException
        self.assertIn('已录好路线', self.record(TaskDisabledException()))
        self.assertEqual(len(files.Routes(self.path).saved), 1)

    def test_broken_file_is_never_replaced(self):
        for raw in (b'{', b'{}', b'\xff', json.dumps(dict(版本=1, 路线={'坏路': road() | {'轨迹': [
                dict(位置=[0, 0]), dict(位置=[0, 80])]}}, 上次走完={})).encode()):
            self.path.write_bytes(raw)
            with self.assertRaisesRegex(RuntimeError, '损坏'):
                files.Routes(self.path)
            with self.assertRaisesRegex(RuntimeError, '变动'):
                self.routes.save()
            self.assertEqual(self.path.read_bytes(), raw)

    def test_multiple_routes_and_rounds_with_one_empty(self):
        city = Street(land=(0, 50))
        self.routes.saved['小路'] = road()
        def words(frame):
            if city.tracked == SPOTS[0] and city.tracked.y+8 < city.y < city.tracked.y+45:
                return messages(409, (GOLD, 11), ('叶', 1))
            return []
        with (patch.dict(files.BUILTIN, {'桥头': road(SPOTS[1])}),
              self.visit(city, {gather.ROADS: ['小路', '桥头'], gather.ROUNDS: 2}, words) as run):
            text = run.run(self.routes)
            self.assertEqual(text, '走完 4 条路线，捡到金枝槲寄生 22 个、叶 2 个')
            self.assertEqual(known_cause(text).kind, Kind.FINISHED)
            self.assertEqual(city.visited, list(SPOTS[:2])*2)
            self.assertIn('桥头，没有捡到材料，回走', self.info['第 2 条路线'])
            saved = files.Routes(self.path)
            self.assertEqual(list(saved.saved), ['小路'])
            self.assertEqual(set(saved.last), {'桥头', '小路'})
            self.assertTrue(any('桥头，上次走完时间为20' in line for line in self.log))

    def test_travel_even_when_near_and_count_last_step(self):
        city = Street(land=(0, 50))
        city.near_already = True
        confirm = city.on_confirm

        def agree(point):
            if city.page == 'nearer':
                city.near_already = False
            confirm(point)

        def words(frame):
            if city.held is None and city.y < city.tracked.y+30:
                return messages(409, (GOLD, 1))
            return []

        city.on_confirm = agree
        self.routes.saved['小路'] = road()
        with self.visit(city, {gather.ROADS: ['小路']}, words) as run:
            self.assertRegex(run.run(self.routes), r'^走完 1 条路线，捡到金枝槲寄生 1 个，回走 [\d.]+ 秒，录制用时未知$')
        self.assertEqual(city.visited, [SPOTS[0]])
        self.assertNotIn('cancel', city.log)

    def test_block_and_pickup_corners(self):
        city = Block()
        city.land = (0, 160)
        path = [(0, 0), (88, 16), (88, 106), (0, 135), (0, 156)]
        points = [dict(位置=[0, 0])]
        for a, b in zip(path, path[1:]):
            steps = ceil(dist(a, b))
            for i in range(1, steps+1):
                points.append(dict(位置=[x+(y-x)*i/steps for x, y in zip(a, b)]))
            points[-1]['拾取'] = [[GOLD, 1]]
        self.routes.saved['绕房子'] = road() | {'轨迹': points}
        with self.visit(city, {gather.ROADS: ['绕房子']}) as run:
            self.assertIn('走完 1 条路线，没有捡到材料，回走', run.run(self.routes))
        for target in path:
            self.assertLessEqual(min(dist(target, p) for p in city.positions), 1)
        self.assertEqual(files.Routes(self.path).saved, self.routes.saved)

    def replay(self, city, marks, prompt=False):
        item = road() | dict(录制秒数=10)
        for y in marks:
            point = item['轨迹'][y//2]
            point['空格'] = dict(位置=point['位置'], 朝向=80, 翻越=prompt)
        self.routes.saved['路'] = item
        with (self.visit(city, {gather.ROADS: ['路']}) as run,
              patch.object(street.street_ui, 'can_climb', lambda *_: prompt)):
            text = run.run(self.routes)
        self.assertLessEqual(dist(city.positions[-1], (0, 24)), 1)
        self.assertIn('走完 1 条路线', text)
        self.assertIn(f'回走 {run.elapsed:.1f} 秒，录制 10.0 秒', text)
        self.assertAlmostEqual(sum(t for _, _, t in run.stretches), run.elapsed)
        return text

    def test_close_marks_jump_in_the_next_direction_with_or_without_prompt(self):
        for prompt in (True, False):
            city = Rail([6, 10])
            self.replay(city, [6, 10], prompt)
            self.assertEqual([k for k, _, _ in city.actions], ['space', 'space'])
            for (_, y, yaw), expected in zip(city.actions, (6, 10)):
                self.assertLessEqual(abs(y-expected), 1)
                self.assertLess(abs(yaw), street.STRAIGHT)

    def test_ordinary_obstacle_then_mark_within_five_metres(self):
        city = Rail([6, 10])
        self.assertIn('受阻点', self.replay(city, [10]))
        self.assertEqual([k for k, _, _ in city.actions], ['space', 'space'])

    def test_step_back_before_second_attempt(self):
        city = Rail([6], misses=1)
        self.assertIn('受阻点 3', self.replay(city, [6]))
        self.assertEqual([k for k, _, _ in city.actions], ['space', 's', 'space'])
        self.assertLess(city.actions[-1][1], city.actions[1][1])

    def test_a_jump_cut_by_an_outage_is_done_again(self):
        """跳到一半断线十秒：先松开 W 等恢复，重新跳，不算翻不过去。"""
        city, waited = Rail([6], misses=1), []

        def frame(run):
            run.guard()
            if 'space' in city.log and not waited:
                waited.append(city.now)
                back = city.now+10
                reconnect.wait(run.task, lambda: city.look() if city.now >= back else None, lambda: None,
                               clock=lambda: city.now)
            seen = city.look()
            city.pass_time(city.lag)
            return seen

        self.addCleanup(reconnect._spent.set, 0.)
        self.routes.saved['路'] = item = road()
        item['轨迹'][3]['空格'] = dict(位置=[0, 6], 朝向=0)
        with (self.visit(city, {gather.ROADS: ['路']}) as run, patch.object(BountyRun, 'frame', frame)):
            text = run.run(self.routes)
        self.assertEqual(len(waited), 1)
        self.assertNotIn('受阻点', text)
        self.assertEqual([k for k, _, _ in city.actions], ['space', 'space'])      # 不用后退，也没有绕路
        self.assertLess(max(abs(x) for x, _ in city.positions), 1)

    def test_two_misses_leave_the_wall_to_the_detour(self):
        city = Rail([6], misses=20)
        self.routes.saved['路'] = item = road()
        item['轨迹'][3]['空格'] = dict(位置=[0, 6], 朝向=0)
        with self.visit(city, {gather.ROADS: ['路']}) as run:
            text = run.run(self.routes)
        self.assertIn('受阻点 3', text)
        self.assertEqual([k for k, _, _ in city.actions], ['space', 's', 'space'])
        self.assertGreater(max(abs(x) for x, _ in city.positions), 3)
        self.assertLess(dist(city.positions[-1], (0, 24)), 1)

    def test_lost_map_after_space_releases_w_instead_of_retrying(self):
        city = Rail([6], misses=1)
        self.routes.saved['路'] = item = road()
        item['轨迹'][3]['空格'] = dict(位置=[0, 6], 朝向=0)
        look = city.look
        def lose():
            if 'space' in city.log:
                city.unmapped = True
            return look()
        city.look = lose
        with self.visit(city, {gather.ROADS: ['路']}) as run:
            with self.assertRaisesRegex(RuntimeError, '定位丢失'):
                run.run(self.routes)
        self.assertEqual([k for k, _, _ in city.actions], ['space'])
        self.assertFalse(self.routes.last)

    def test_pushed_past_pickup_returns_for_it(self):
        city = Rail([])
        item = self.routes.saved['路'] = road()
        item['轨迹'][4]['拾取'] = [[GOLD, 1]]
        look = city.look
        pushed = None

        def push():
            nonlocal pushed
            if city.held == 'w' and not pushed and city.start-city.y > 3:
                pushed = len(city.positions)
                city.x += 2
                city.y -= 10
            return look()

        city.look = push
        with self.visit(city, {gather.ROADS: ['路']}) as run:
            self.assertIn('走完 1 条路线', run.run(self.routes))
        self.assertTrue(pushed)
        self.assertLess(min(dist(p, (0, 8)) for p in city.positions[pushed:]), 1)
        self.assertLess(dist(city.positions[-1], (0, 24)), 1)

    def test_timeout_continues_to_next_pickup(self):
        city = Rail([])
        item = self.routes.saved['路'] = road()
        item['轨迹'][7]['拾取'] = [[GOLD, 1]]
        go = city.go
        began = None

        def stuck(far):
            nonlocal began
            if city.held == 'w' and began is None:
                began = city.now
            if began is None or city.now-began > 12:
                go(far)

        city.go = stuck
        with self.visit(city, {gather.ROADS: ['路']}) as run:
            say = run.say
            def progress(text):
                if '跳过' in text:
                    self.assertAlmostEqual(city.now-began, 12, delta=.5)
                say(text)
            run.say = progress
            text = run.run(self.routes)
        self.assertEqual(known_cause(text).kind, Kind.PARTIAL)
        self.assertIn('跳过第 0 到 1 点', text)
        self.assertEqual([b for a, b, t in run.stretches], [1, 7, 8, 9, 10, 11, 12])
        self.assertLess(dist(city.positions[-1], (0, 24)), 1)
        self.assertFalse(self.routes.last)

    def test_player_stop_and_lost_map_release_w(self):
        for why in ('F10', '手动操作', '定位丢失'):
            city = Block()
            city.walls, city.land = [], (0, 160)
            self.routes.saved['小路'] = road()
            look = city.look
            def step():
                if city.held == 'w':
                    if why == 'F10':
                        raise RuntimeError(STOP)
                    if why == '手动操作':
                        city.taken = 0
                    city.unmapped = True
                return look()
            city.look = step
            with self.subTest(why=why), self.visit(city, {gather.ROADS: ['小路']}) as run:
                with self.assertRaisesRegex(RuntimeError, why):
                    run.run(self.routes)
                self.assertFalse(self.routes.last)
                self.assertLess(city.now, 30)

    def test_ambush_resumes_same_road(self):
        city = Street(land=(0, 50))
        city.ambush = 0
        self.routes.saved['小路'] = road()
        with self.visit(city, {gather.ROADS: ['小路']}) as run:
            self.assertIn('走完 1 条', run.run(self.routes))
        self.assertIn('有敌人扑上来，先打完', self.log)
        self.assertEqual(len(city.visited), 1)

    def test_no_route_or_no_marker_does_not_start_walking(self):
        for config in ({}, {gather.ROADS: ['未知']}, {gather.ROADS: ['小路'], gather.ROUNDS: 0}):
            city = Street()
            self.routes.saved['小路'] = road()
            with self.assertRaises(RuntimeError), self.visit(city, config):
                self.fail()
            self.assertEqual(city.log, [])
        city = Street(land=(0, 5))
        with self.visit(city, {gather.ROADS: ['小路']}) as run:
            with self.assertRaisesRegex(RuntimeError, '落点'):
                run.run(self.routes)
        self.assertFalse(self.routes.last)

    def test_conflicting_directions_do_not_start_recording(self):
        city = Street()
        mark, angles = city.mark, cycle((90, -90))
        def changing():
            target = mark()
            if target:
                target.bearing = next(angles)
            return target
        city.mark = changing
        with self.visit(city, {gather.RECORD: True, gather.START: str(SPOTS[0])}) as run:
            with self.assertRaisesRegex(RuntimeError, '落点'):
                run.run(self.routes)
        self.assertNotIn(gather.READY, self.log)

    def test_stuck_on_all_sides_does_not_finish(self):
        city = Block()
        x, y = city.x, city.y
        city.land = (0, 160)
        city.walls = [(x-5, y-5, x+5, y+5)]
        self.routes.saved['小路'] = road()
        with self.visit(city, {gather.ROADS: ['小路']}) as run:
            text = run.run(self.routes)
            self.assertEqual(known_cause(text).kind, Kind.PARTIAL)
            self.assertIn('跳过第 0 到 1 点', text)
            self.assertLess(run.elapsed, 26)
            self.assertIn('space', city.log)
            self.assertFalse(self.routes.last)

    @unittest.skipUnless(find_spec('ok'), '需要 OK')
    def test_task_walks_recording_and_refuses_background(self):
        from src.tasks import GatherTask as entry, CombatTask
        from src.daily_flow.journal import ActionJournal
        self.record(RuntimeError(STOP))
        name, = self.routes.saved
        journal = ActionJournal(self.path.with_name('daily-pending.json'), self.path.with_name('estate-pending.txt'))
        city = Street(land=(-50, 0))
        with (stage(city) as native, patch.object(gather, 'lines', lambda *_: []),
              patch.object(CombatTask, 'ActionJournal', lambda: journal),
              patch.object(entry, 'PlayerInput', lambda: nullcontext(city)),
              patch.object(minimap_lock, 'rotating', lambda _: True),
              patch.object(battle_mode, 'available', lambda: True),
              patch.object(battle_mode, 'ensure_simple') as check):
            native.hwnd_window = NS(visible_monitors=[])
            executor = NS(scene=None, feature_set=None, interaction=NS(foreground_input=lambda: native))
            task = entry.GatherTask(executor=executor, app=None)
            task.route_file = self.path
            task.config = {**task.default_config, gather.ROADS: [name]}
            task.sleep = city.sleep
            native.is_child_session = True
            with self.assertRaisesRegex(RuntimeError, '不支持子会话'):
                task.run()
            self.assertEqual(city.log, [])
            native.is_child_session = False
            task.run()
            check.assert_called_once()
            self.assertIn('走完 1 条路线，没有捡到材料', task.info['结果'])
            self.assertLess(dist((city.x, city.y), (SPOTS[1].x-42, SPOTS[1].y+4)), 1.6)
            self.assertIn(files.Routes(self.path).last[name], task.instructions)
