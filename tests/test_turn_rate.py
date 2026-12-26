"""把有纹理的全景图投到焦距 960 的画面上，核对转角和原地测量；再用镜头绕着角色转的画面核对近处的东西不影响结果。"""
from math import cos, radians, sin
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import turn_rate as tr


def texture(seed):
    noise = np.random.default_rng(seed).integers(0, 256, (400, 2011), dtype=np.uint8)
    return cv2.resize(noise, (6032, 1200), interpolation=cv2.INTER_CUBIC)


PANORAMA, CALM = texture(1), tr.CALM


def view(yaw, scene=PANORAMA):
    x = np.arange(-960, 960, dtype=np.float32)
    y = np.arange(-540, 540, dtype=np.float32)[:, None]
    u = 3016+960*(np.arctan(x/960)+np.deg2rad(yaw))
    v = 600+y*960/np.hypot(x, 960)
    grey = cv2.remap(scene, np.tile(u.astype('float32'), (1080, 1)), v, cv2.INTER_LINEAR)
    return cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR)


def orbit(yaw, near, far, tilt=0.):
    """角色站着不动，镜头在身后绕着转：四周 near～far 米远处贴着 700 小块不同的花纹。tilt 为镜头往上看多少度。"""
    random = np.random.default_rng(3)
    picture = np.full((1080, 1920, 3), 127, np.uint8)
    s, c, up, ahead = sin(radians(yaw)), cos(radians(yaw)), sin(radians(tilt)), cos(radians(tilt))
    way, away, high = random.uniform(-75, 75, 700), random.uniform(near, far, 700), random.uniform(-.2, .75, 700)
    looks = [cv2.resize(p, (32, 32), interpolation=cv2.INTER_CUBIC) for p in random.integers(0, 256, (700, 8, 8), dtype=np.uint8)]
    for i in np.argsort(-away):
        x, z, y = away[i]*sin(radians(way[i])), away[i]*cos(radians(way[i])), high[i]*away[i]
        x, z = x*c-z*s-tr.SHOULDER, x*s+z*c+tr.BOOM
        y, z = y*ahead-z*up, z*ahead+y*up
        if z < 1:
            continue
        u, v = round(960+960*x/z)-16, round(540-960*y/z)-16
        if 0 <= u <= 1888 and 0 <= v <= 1048:
            picture[v:v+32, u:u+32] = looks[i][:, :, None]
    return picture


class TurnTest(unittest.TestCase):
    def test_near_things(self):
        """近处的东西在画面里只挪了实际转角的一半左右，量出来的仍要是实际转角。"""
        for near, far, tilt in ((3, 5, 0), (3, 25, -6), (4, 8, 25)):
            before = orbit(0, near, far, tilt)
            for angle in (1.5, -4, 12, -25):
                with self.subTest(near=near, far=far, tilt=tilt, angle=angle):
                    self.assertAlmostEqual(tr.turned(before, orbit(angle, near, far, tilt)), angle, delta=.1+.03*abs(angle))

    def test_angles(self):
        before = view(0)
        for angle in (.5, -1, 3, -10, 20, -25, 30):
            with self.subTest(angle=angle):
                self.assertAlmostEqual(tr.turned(before, view(angle)), angle, delta=.03*abs(angle))

    def test_overlay_and_moving_object(self):
        before, after = view(0), view(12)
        for frame, x in ((before, 800), (after, 1100)):
            frame[80:180, 400:740] = PANORAMA[:100, :340, None]
            frame[230:440, x:x+180] = PANORAMA[300:510, :180, None]
        self.assertAlmostEqual(tr.turned(before, after), 12, delta=.36)

    def test_no_match(self):
        before = view(0)
        for after in (np.zeros_like(before), view(0, texture(2)), view(40)):
            self.assertIsNone(tr.turned(before, after))

    def test_calm_stays_in_place(self):
        steps, waits = [], []
        self.view_turn = lambda units, guard: steps.append(units)
        tr.calm(self, lambda: None, waits.append)
        self.assertEqual((sum(steps), {abs(s) for s in steps}, tuple(waits)), (0, {2}, tr.CALM))

    def test_still_amplified_calms_again(self):
        """第几次恢复成功：一次就好、第三次才好、一直不好。不管哪种，最后记下的都是现在真实的比例。"""
        for works, tries in ((1, 1), (3, 3), (9, 3)):
            with self.subTest(works=works), patch.object(tr, 'TURN', tr.TurnRate()):
                self.yaw, steps = 0., []

                def move(units, guard):
                    steps.append(units)
                    calmed = sum(abs(s) == 2 for s in steps)//len(CALM) >= works
                    self.yaw += units*(.0064 if calmed else .027)

                self.view_turn = move
                self.assertTrue(tr.measure(self, lambda: view(self.yaw), lambda: None, lambda t: None))
                self.assertEqual(steps.count(tr.PROBE), tries)
                self.assertAlmostEqual(tr.TURN.value, .0064 if works <= 3 else .027, delta=.0006)

    def test_fastest_setting_is_not_amplified(self):
        with patch.object(tr, 'TURN', tr.TurnRate()):
            self.yaw, steps = 0., []

            def move(units, guard):
                steps.append(units)
                self.yaw += units*.0128

            self.view_turn = move
            self.assertTrue(tr.measure(self, lambda: view(self.yaw), lambda: None, lambda t: None))
            self.assertEqual(steps.count(tr.PROBE), 1)

    def test_settled_rates(self):
        """记着的是量定过的比例：先只量一下，还是量定过的某一种就不恢复。记着的不是，或量出来都不像，才去恢复。"""
        for value, now, calms in ((.0064, .0064, 0), (.0064, .027, 0), (.015, .027, 3), (.0064, .054, 3)):
            with self.subTest(value=value, now=now), patch.object(tr, 'TURN', tr.TurnRate()):
                tr.TURN.settled = [.0064, .027]
                tr.TURN.learn(1, value)
                self.yaw, steps = 0., []

                def move(units, guard):
                    steps.append(units)
                    self.yaw += units*now

                self.view_turn = move
                self.assertTrue(tr.measure(self, lambda: view(self.yaw), lambda: None, lambda t: None))
                self.assertAlmostEqual(tr.TURN.value, now, delta=.03*now)
                self.assertEqual(sum(abs(s) == 2 for s in steps)//len(CALM), calms if now == .054 else min(calms, 1))
                self.assertEqual(len(tr.TURN.settled), 3 if now == .054 else 2)

    def test_measure_what_just_happened(self):
        steps = []
        self.view_turn = lambda units, guard: steps.append(units)
        with patch.object(tr, 'TURN', tr.TurnRate()):
            tr.measure(self, lambda: view(0), lambda: None, lambda t: None, steady=False)
        self.assertEqual(steps[0], tr.PROBE)

    def test_measure(self):
        for rate in (.00128, .0064, .027, .054):
            with self.subTest(rate=rate), patch.object(tr, 'TURN', tr.TurnRate()):
                self.yaw = 0.

                def move(units, guard):
                    self.yaw += units*rate

                self.view_turn = move
                self.assertTrue(tr.measure(self, lambda: view(self.yaw), lambda: None, lambda t: None))
                self.assertAlmostEqual(tr.TURN.value, rate, delta=.03*rate)
                self.assertTrue(tr.TURN.known)
                self.assertEqual(self.yaw, 0)

    def test_scene_moves_by_itself(self):
        with patch.object(tr, 'TURN', tr.TurnRate()):
            self.view_turn = lambda units, guard: None
            angles = iter(range(10))
            self.assertFalse(tr.measure(self, lambda: view(next(angles)), lambda: None, lambda t: None))
            self.assertEqual((tr.TURN.known, tr.TURN.value), (False, tr.START))

    def test_covered_during_probe(self):
        steps = []
        self.view_turn = lambda units, guard: steps.append(units)
        frames = iter((view(0), None))
        self.assertFalse(tr.measure(self, lambda: next(frames), lambda: None, lambda t: None))
        self.assertEqual(steps[len(CALM):], [tr.PROBE])


class ReadyTest(unittest.TestCase):
    """任务开始转视角前站着核对一次。game() 为现在每个单位真的转多少度。"""
    def check(self, game, known, blind=(), settled=()):
        """返回结果、发过的单位。第 blind 次取画面时页面被挡住；settled 是以前量定过的比例。"""
        self.yaw, self.steps, asked = 0., [], []

        def move(units, guard):
            self.steps.append(units)
            self.yaw += units*game()

        def picture():
            asked.append(1)
            return None if len(asked)-1 in blind else view(self.yaw)

        self.view_turn, self.rate = move, tr.TurnRate()
        self.rate.settled = list(settled)
        if known:
            self.rate.learn(1000, known*1000)
        with patch.object(tr, 'TURN', self.rate):
            return tr.ready(self, picture, lambda: None, lambda t: None)

    def test_known_rate_that_still_holds(self):
        """记着的比例还对：转 3 度、转回来就够了，不恢复也不重新量。"""
        for rate in (.00128, .0062, .0261):
            with self.subTest(rate=rate):
                self.assertTrue(self.check(lambda: rate, rate))
                self.assertEqual(self.steps, [round(3/rate), -round(3/rate)])
                self.assertEqual(self.rate.value, rate)

    def test_player_moved_the_mouse_since(self):
        """玩家动过鼠标：同样的单位转了 4.2 倍，恢复以后重新量，不照着错的比例转。"""
        self.assertTrue(self.check(lambda: .0062 if sum(abs(s) == 2 for s in self.steps) >= len(CALM) else .0261, .0062))
        self.assertEqual(self.steps.count(tr.PROBE), 1)
        self.assertAlmostEqual(self.rate.value, .0062, delta=.0003)
        self.assertAlmostEqual(self.yaw, 0, delta=.06)

    def test_rate_settled_before_is_used_at_once(self):
        """30 帧时比例在两种之间变来变去。两种都量定过，转这 3 度就认得出，不去恢复：恢复反而可能把好的弄坏。"""
        for known, now in ((.0062, .0261), (.0261, .0062)):
            with self.subTest(known=known):
                self.assertTrue(self.check(lambda: now, known, settled=(.0062, .0261)))
                self.assertEqual(self.steps, [round(3/known), -round(3/known)])
                self.assertAlmostEqual(self.rate.value, now, delta=.1*now)
                self.assertTrue(self.rate.known)

    def test_player_changed_the_sensitivity_since(self):
        self.assertTrue(self.check(lambda: .0124, .0062))
        self.assertAlmostEqual(self.rate.value, .0124, delta=.0004)

    def test_never_measured(self):
        self.assertTrue(self.check(lambda: .0124, None))
        self.assertEqual(self.steps[:len(CALM)], [-2, 2]*(len(CALM)//2))
        self.assertAlmostEqual(self.rate.value, .0124, delta=.0004)

    def test_covered_page(self):
        """随时被挡住都安静停下：比例不变，已经转出去的转回来。"""
        for known, blind, sent in ((.0062, 0, 0), (.0062, 1, 2), (None, 0, 0), (None, 1, len(CALM)), (None, 2, len(CALM)+2)):
            with self.subTest(known=known, blind=blind):
                self.assertFalse(self.check(lambda: .0062, known, {blind}))
                self.assertEqual((len(self.steps), sum(self.steps)), (sent, 0))
                self.assertEqual((self.rate.value, self.rate.known), (.0062, bool(known)))

    def test_nothing_to_compare(self):
        """夜里、白墙前两张画面对不上：不猜，比例不变，视角仍在原处。"""
        with patch.object(tr, 'turned', return_value=None):
            self.assertFalse(self.check(lambda: .0124, .0062))
        self.assertEqual((sum(self.steps), self.rate.value), (0, .0062))
