"""合成街道。直接运行本文件，按场景统计 30 个起点的到达时间和最长停顿。"""
from math import cos, dist, radians, sin
from pathlib import Path
from random import Random
from statistics import mean
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.daily_flow import turn_rate
from src.daily_flow.modules import street_hunt as hunt, street_map
from src.daily_flow.modules.street_routes import Route
from src.daily_flow.modules.street_way import Way, ahead
from tests.test_street_hunt import SPEED, Street, stage
from tests.test_street_map import blank


def box(a, b, c, d):
    return [(a, b), (a, d), (c, d), (c, b)]


# 坐标从起点往右、往前量。碰撞范围已算上角色宽度，小地图上看不出这些障碍。
SCENES = {
    '房角': [[(4, 8), (-10, 34), (4, 40), (18, 16)]],
    '围栏石柱': [box(-.9, 24, .9, 26), box(.9, 25, 16, 26)],
    '花箱': [box(-1.2, 19, 1.2, 20)],
    '死胡同': [box(-8, 27, 8, 29), box(-8, 16, -3, 27), box(3, 16, 8, 27)],
    '夹角': [[(-8, 15), (0, 27), (0, 30), (-10, 15)], [(8, 15), (0, 27), (0, 30), (10, 15)]],
}


class Alley(Street):
    def __init__(self, scene, interval, seed):
        super().__init__()
        rng = Random(seed)
        self.speed = rng.uniform(5.7, 6.3)
        self.lag, self.swing = interval-.02, turn_rate.SETTLE  # 持键循环每次另走 .02 秒
        self.x, self.y = self.tracked.x+rng.uniform(-.8, .8), self.tracked.y+65
        self.yaw = rng.uniform(-3, 3)
        self.blocks = [np.float32(points) for points in SCENES[scene]]
        self.moves = []
        self.started = self.anchor = None
        self.longest = 0.

    @property
    def here(self):
        return self.x-self.tracked.x, self.tracked.y+65-self.y

    def keys(self, keys, seconds, guard, release_when=None):
        if keys[0] == 'w' and self.started is None:
            self.started = self.moved = self.now
            self.anchor = self.here
        if keys[-1] in ('a', 'd', 's'):
            self.moves.append(keys[-1])
        super().keys(keys, seconds, guard, release_when)

    def go(self, far):
        if self.started is None:
            return
        x, y = self.here
        dx, dy = ahead(self.yaw+self.strafe, far*self.speed/SPEED)
        for wall in self.blocks:
            if cv2.pointPolygonTest(wall, (x+dx, y+dy), False) <= 0:
                continue
            # 一步最多 .32 米。投影到碰到的墙边，越是正撞，沿墙那一份越小。
            for (a, b), (c, d) in zip(wall, np.roll(wall, 1, axis=0)):
                u, v = float(c-a), float(d-b)
                gap = (x-float(a))*v-(y-float(b))*u
                if gap*(gap+dx*v-dy*u) <= 0:
                    scale = (dx*u+dy*v)/(u*u+v*v)
                    dx, dy = scale*u, scale*v
                    break
        if not any(cv2.pointPolygonTest(w, (x+dx, y+dy), False) > 0 for w in self.blocks):
            self.x += dx
            self.y -= dy
        if dist(self.anchor, self.here) > .3:
            self.moved, self.anchor = self.now, self.here
        self.longest = max(self.longest, self.now-self.moved)


def approach(city, climb=False):
    task = NS(info_set=lambda *_: None, sleep=city.sleep, log_info=lambda _: None, in_world=lambda frame, _: frame.page == 'world')
    with stage(city) as native, patch.object(hunt.street_ui, 'can_climb', lambda *_: climb):
        run = hunt.HuntRun(task, native, None, NS(path=Path(__file__)), hunt.settings({}), person=city)
        result = run.approach(10)
    assert city.held is None and not city.strafe
    return result


def walk(city):
    arrived = approach(city) == 0 and dist(city.here, (0, 65)) <= 5.5
    return arrived, city.now-city.started, city.longest


def measure(scene, interval):
    rows = [walk(Alley(scene, interval, seed)) for seed in range(30)]
    times = [t for ok, t, _ in rows if ok]
    return len(times), mean(times) if times else float('inf'), max(r[2] for r in rows)


class WallTest(unittest.TestCase):
    def test_street(self):
        # 主线 7d4364b，同一批起点的到达次数和到达平均用时。
        for interval, baseline in (
            (.1, ((30, 11.71), (29, 14.85), (30, 12.35), (26, 38.07), (29, 32.79))),
            (.35, ((30, 12.19), (30, 16.64), (30, 13.54), (30, 41.09), (23, 50.34))),
        ):
            for scene, (arrivals, seconds) in zip(SCENES, baseline, strict=True):
                with self.subTest(interval=interval, scene=scene):
                    count, average, still = measure(scene, interval)
                    self.assertGreaterEqual(count, arrivals)
                    self.assertLessEqual(average, seconds*1.02)
                    if scene in ('围栏石柱', '花箱'):
                        self.assertLessEqual(still, 1.2 if interval == .1 else 1.8)
                    if scene == '房角':
                        self.assertLess(still, .2)

    def test_diagonal_moves_on_the_next_picture_and_slides_along_the_fence(self):
        for key, sign in (('a', -1), ('d', 1)):
            for front in (0, 24):
                city = Alley('围栏石柱', .1, 6)
                city.x, city.y, city.yaw = city.tracked.x, city.tracked.y+65-front, 0
                frames = []

                def read():
                    frames.append(city.here)
                    city.pass_time(city.lag)
                    return len(frames) == 2
                city.run(('w', key), .6, city.check, read)
                self.assertEqual(frames[0], (0, front))
                step = city.speed*.1/2**.5
                self.assertAlmostEqual(frames[1][0], step*sign)
                self.assertAlmostEqual(frames[1][1], front or step)
                self.assertEqual(city.yaw, 0)
                self.assertEqual(city.strafe, 0)

    def test_side_key_alone_moves_at_right_angles(self):
        city = Alley('围栏石柱', .1, 6)
        city.yaw = 0
        city.keys(('w',), .12, city.check)
        start = city.now
        x, y = city.here
        city.keys(('a',), .12, city.check)
        self.assertAlmostEqual(city.here[0], x-(city.now-start)*city.speed)
        self.assertEqual(city.here[1], y)
        self.assertEqual(city.strafe, 0)

    def test_both_sides_then_back_out_of_a_corner(self):
        for scene in ('死胡同', '夹角'):
            city = Alley(scene, .35, 6)
            self.assertTrue(walk(city)[0])
            self.assertEqual(city.moves[:3], ['a', 'd', 's'])

    def test_new_picture_before_another_step(self):
        city = Alley('围栏石柱', .1, 6)
        look = city.look

        def alarm():
            frame = look()
            if city.moves:
                frame.ring = hunt.Ring(hunt.RED)
            return frame
        city.look = alarm
        self.assertEqual(approach(city), 0)
        self.assertEqual(city.moves, ['a'])

    def test_takeover_after_the_first_step(self):
        city = Alley('围栏石柱', .1, 6)
        city.acting = lambda: bool(city.moves)
        with self.assertRaisesRegex(RuntimeError, '手动操作'):
            approach(city)
        self.assertIsNone(city.held)
        self.assertEqual(city.strafe, 0)
        self.assertEqual(city.moves, ['a'])

    def test_map_loss_cancels_the_diagonal_before_resuming(self):
        city = Alley('花箱', .1, 6)
        look, paused = city.look, []

        def blur():
            city.unmapped = bool(city.strafe and not paused)
            if city.unmapped or paused and len(paused) < 3:
                paused.append((city.held, city.strafe))
            return look()
        city.look = blur
        self.assertTrue(walk(city)[0])
        self.assertEqual(paused, [('w', -45), (None, 0), ('w', 0)])

    def test_stop_while_backing_does_not_send_a_turn(self):
        city = Alley('夹角', .1, 6)
        look = city.look

        def alarm():
            frame = look()
            if city.held == 's':
                frame.ring = hunt.Ring(hunt.RED)
            return frame
        city.look = alarm
        yaw = city.yaw
        self.assertEqual(approach(city), 0)
        self.assertEqual(city.moves, ['a', 'd', 's'])
        self.assertAlmostEqual(city.yaw, yaw)
        self.assertFalse(city.log)

    def test_w_expires_during_jump_and_ring_turns_red(self):
        city = Alley('围栏石柱', .1, 6)
        city.ring = lambda: hunt.Ring(hunt.RED if 'space' in city.log else hunt.PLAIN)
        with patch.object(hunt, 'LEG', 4.3):
            self.assertEqual(approach(city, climb=True), 0)
        self.assertIn('space', city.log)
        self.assertFalse(city.moves)

    def test_timeout_with_a_visible_marker_is_not_arrival(self):
        city = Alley('花箱', .1, 6)
        city.mark = lambda: NS(metres=24, bearing=0, seen=24)
        with patch.object(hunt, 'NEARER', (1., 140.)):
            self.assertIsNone(approach(city))

    def test_progress_and_the_free_side(self):
        # 标记在右边，但当前路段在左边。往右滑时才该往右挪。
        route = Route(None, None, None)
        for heading, drift, side in ((-20, 0, -1), (0, 0, 1), (-20, 3, 1)):
            way = Way()
            way.mark((0, 0, 0), 40, 45)
            way.steer((0, 0, 0), heading, route.room)
            for i in range(6):
                self.assertIsNone(way.jump(i/10, (drift*i/10, 0, 0), True))
                self.assertEqual(way.dodge, 0)
            self.assertIsNone(way.jump(.6, (drift*.6, 0, 0), True))
            self.assertEqual(way.dodge, side)
            self.assertFalse(way.walls)

    def test_change_side_after_four_tenths_and_stop_at_the_road_edge(self):
        route = Route(None, None, None)
        route.origin, route.axis = (0, 0), 0
        route.path = [(0, 0), (0, 30)]
        for x in (0, 3.5):
            way = Way()
            at = x, 10, 0
            way.mark(at, 20, 30)
            way.steer(at, 0, route.room)
            way.jump(0, at, True)
            way.jump(.6, at, True)
            way.step(.6, at, route.room)
            if x:
                self.assertEqual(way.dodge, -1)
                for i in range(1, 17):
                    way.step(.6+i/10, (x-i*.4, 10, 0), route.room)
                    if not way.dodge:
                        break
                self.assertTrue(way.retry)
                self.assertEqual(way.dodge, 0)
            else:
                way.step(.99, at, route.room)
                self.assertEqual(way.dodge, 1)
                way.step(1, at, route.room)
                self.assertEqual(way.dodge, -1)
                way.step(1.4, at, route.room)
                self.assertEqual(way.dodge, 0)
                self.assertTrue(way.back)

    def test_forward_progress_alone_is_enough_to_release_the_side_key(self):
        route = Route(None, None, None)
        at = 0, 0, 0
        way = Way()
        way.steer(at, 0, route.room)
        way.jump(0, at, True)
        way.jump(.6, at, True)
        way.step(.6, at, route.room)
        way.step(1., (0, 1.5, 0), route.room)
        self.assertEqual(way.dodge, 0)
        self.assertFalse(way.back or way.retry)

    def test_only_the_point_is_remembered_after_passing_a_pillar(self):
        route = Route(None, None, None)
        way = Way()
        at = 0, 0, 0
        way.mark(at, -10, 40)
        way.steer(at, 0, route.room)
        for i in range(11):
            way.blocked(i/10, (0, i*.6, 0))
        way.rest()
        way.jump(1., at, True)
        way.jump(1.6, (0, .96, 0), True)  # 每秒 1.6 米，不到实测 6 米的三成
        for i in range(10):
            way.step(1.6+i/10, (-.4*i, .96, 0), route.room)
            self.assertEqual(way.dodge, -1)
        way.step(2.9, (-5.2, 2.56, 0), route.room)
        self.assertEqual(way.dodge, 0)
        self.assertFalse(way.walls or way.stops)
        self.assertEqual(way.aside(at, 15), 15)
        for x, side in ((.9, -1), (1.1, 1)):
            here = x, .96, 0
            way.rest()
            way.mark(here, 10, 40)
            way.steer(here, 0, route.room)
            way.jump(4., here, True)
            way.jump(4.6, here, True)
            self.assertEqual(way.dodge, side)

    def test_slide_turns_away_then_returns_at_normal_speed(self):
        route = Route(None, None, None)
        for side in (-1, 1):
            way = Way()
            for i in range(11):
                way.blocked(i/10, (0, i*.6, 0))
            way.rest()
            for i in range(16):
                at = side*.16*i, .42*i, 0
                self.assertFalse(way.blocked(1+i/10, at))
                angle = way.steer(at, 0, route.room)
                if i < 15:
                    self.assertEqual(angle, 0)
            self.assertAlmostEqual(angle, side*16)
            self.assertEqual(way.steer(at, -angle, route.room), angle)
            for i in range(1, 11):
                x, y = ahead(angle, .6*i)
                now = at[0]+x, at[1]+y, angle
                self.assertFalse(way.blocked(2.5+i/10, now))
            self.assertEqual(way.steer(now, -angle, route.room), -angle)

    def test_corner_and_room_on_the_recorded_road(self):
        route = Route(None, None, None)
        route.origin, route.axis = (0, 0), 0
        route.path = [(0, 0), (0, 20), (20, 20)]
        self.assertLess(route.turn((0, 18.5, 0)), 0)
        self.assertEqual(route.index, 1)
        self.assertGreater(route.turn((-.7, 20.7, 0)), 80)
        at = 10, 23.5, 90
        self.assertFalse(route.room(at, -90, 1.3))
        self.assertTrue(route.room(at, 90, 1.3))
        way = Way()
        way.veer = 74
        self.assertEqual(way.steer(at, 12, route.room), 12)

    def test_shortcut_to_a_marker_keeps_a_metre_at_the_corner(self):
        c = street_map.RADIUS
        grid = blank()
        grid[c-16:c-7, c-2:c+20] = street_map.BLOCKED
        angle = radians(-street_map.plan(grid, 0, 26).heading)
        self.assertGreaterEqual((8*sin(angle)-2*cos(angle))*street_map.CELL, 1.)


if __name__ == '__main__':
    for interval in (.1, .35):
        for scene in SCENES:
            count, seconds, still = measure(scene, interval)
            print(interval, scene, count, round(seconds, 2), round(still, 2), flush=True)
