"""#189 与第一张画面比较：镜头没动、位置原样或已变样。画面全部是合成的随机花纹，不代表游戏里的样子。

最怕的是说错：动了说没动，还在或被挡住说成空了。答「不知道」只是多等一会儿。
"""
from pathlib import Path
import unittest

import cv2
import numpy as np

from src.daily_flow.modules.exploration import chest_watch as cw
from src.daily_flow.modules.exploration.chest_watch import GONE, SAME, UNKNOWN, Seen, Watch

ROOT = Path(__file__).resolve().parents[1]
TARGET, OTHER = (900, 640, 180, 150), (1150, 640, 180, 150)
STEP = .15
WAIT = 7  # 每 .15 秒看一次，要这么多次才够稳定一秒
EDGE = 130  # 世界比画面四周各多出这么多，平移后仍有内容


def noise(height, width, seed, grain=2):
    """有起伏、不重复的花纹，灰度大致在 60～200。"""
    raw = cv2.GaussianBlur(np.random.default_rng(seed).normal(size=(height, width, 3)).astype(np.float32), (0, 0), grain)
    return np.clip(130 + raw / raw.std() * 30, 0, 255).astype(np.uint8)


GROUND = noise(1080 + 2 * EDGE, 1920 + 2 * EDGE, 1)
CHESTS = {TARGET: noise(150, 180, 2), OTHER: noise(150, 180, 3)}
FIGURE = noise(1080, 1920, 4)


class WatchCase(unittest.TestCase):
    ground = GROUND

    def setUp(self):
        self.grain = np.random.default_rng(9)
        self.clock = 0.

    def frame(self, gone=(), dx=0., dy=0., zoom=1., angle=0., paint=None):
        world = self.ground.copy()
        for box, look in CHESTS.items():
            if box not in gone:
                x, y, w, h = box
                world[y + EDGE:y + EDGE + h, x + EDGE:x + EDGE + w] = look
        turn = cv2.getRotationMatrix2D((960 + EDGE, 540 + EDGE), angle, zoom)
        turn[:, 2] -= EDGE + dx, EDGE + dy
        view = cv2.warpAffine(world, turn, cw.SIZE, flags=cv2.INTER_LINEAR)
        if paint:
            paint(view)
        speck = self.grain.integers(-2, 3, (54, 96, 1), dtype=np.int16).repeat(20, 0).repeat(20, 1)
        return np.clip(view + speck, 0, 255).astype(np.uint8)  # 画面不会一模一样

    def look(self, frame=None, step=STEP, **kwargs):
        self.clock += step
        return self.watch.look(self.frame(**kwargs) if frame is None else frame, self.clock)

    def begin(self, boxes=(TARGET,), looks=cw.LOOKS, **kwargs):
        self.watch, self.clock = Watch(self.frame(**kwargs), boxes), 0.
        return [self.look(**kwargs) for _ in range(looks)]


class StillTests(WatchCase):
    def test_nothing_changes(self):
        for seen in self.begin((TARGET, OTHER), looks=6):
            self.assertEqual(seen, Seen(True, (SAME, SAME)))
        self.assertLessEqual(len(self.watch.marks), 200)

    def test_any_real_camera_move_is_never_still(self):
        self.begin()
        for move in (*({'dx': d} for d in (2, 3, 5, 10, 24, 48, 96, 120)), *({'dy': d} for d in (-2, -3, -48, 96)),
                     {'dx': 1.6, 'dy': 1.6}, {'zoom': 1.01}, {'zoom': .99}, {'angle': .5}, {'angle': -.5}):
            with self.subTest(move):
                self.assertEqual(self.look(**move), Seen(False, (UNKNOWN,)))
                self.assertTrue(self.look().still)  # 对照：回到原处

    def test_slow_pan_adds_up(self):
        self.begin()
        for step in range(1, 13):
            shift = step * .5
            seen = self.look(dx=shift)
            if shift >= 2:
                self.assertFalse(seen.still, shift)

    def test_people_and_animals_moving_do_not_matter(self):
        self.begin()

        def crowd(view, step):
            for i in range(6):
                x, y = 380 + i * 160 + step * 9, 300 + (i % 2) * 330
                if i != 3:
                    view[y:y + 200, x:x + 70] = FIGURE[y:y + 200, step * 13:step * 13 + 70]
        for step in range(8):
            self.assertTrue(self.look(paint=lambda view: crowd(view, step)).still)

    def test_interface_that_stays_put_does_not_hide_a_pan(self):
        def interface(view):
            for a, b, c, d in cw.FIXED:
                view[b:d, a:c] = FIGURE[b:d, a:c]
            for x in range(400, 1360, 192):  # 不在已知区域里的界面，占不多的几块
                view[960:1056, x:x + 96] = FIGURE[960:1056, x:x + 96]
        for seen in self.begin(paint=interface):
            self.assertTrue(seen.still)
        for dx in (2, 4, 30, 100):
            self.assertFalse(self.look(dx=dx, paint=interface).still, dx)

    def test_unknown_interface_over_much_of_the_picture_does_not_hide_a_pan(self):
        # 不认识的界面留在原处，其余画面在动。
        def strips(width):
            return lambda view: [view.__setitem__((slice(None), slice(x, x + width)), FIGURE[:, x:x + width])
                                 for x in range(0, 1920, 240)]

        def left_half(view):
            view[:, :960] = FIGURE[:, :960]
        # 占到近一半时只拦得住小幅平移：大幅平移后其余地标都找不到了，与被挡住分不清。菜单由调用方按页面排除。
        for name, paint, moves in (('一部分', strips(84), (3, 60)), ('近一半', strips(130), (3,)), ('左半边', left_half, (3, 60))):
            with self.subTest(name):
                self.begin(paint=paint)
                self.assertTrue(self.look(paint=paint).still)
                for dx in moves:
                    self.assertFalse(self.look(dx=dx, paint=paint).still, dx)

    def test_lighting_alone_changes_nothing(self):
        self.begin()
        for gain, offset in ((.6, 0), (1.25, 0), (1, 35), (.8, -20)):
            for _ in range(3):
                seen = self.look(cv2.convertScaleAbs(self.frame(), alpha=gain, beta=offset))
                self.assertEqual(seen, Seen(True, (SAME,)))

    def test_black_or_faded_frame_is_unknown(self):
        self.begin()
        for gain in (0, .02, .15):
            for _ in range(2):
                self.assertEqual(self.look(cv2.convertScaleAbs(self.frame(gone=(TARGET,)), alpha=gain)), Seen(False, (UNKNOWN,)))

    def test_identical_or_hurried_frames_are_unknown(self):
        self.begin()
        same = self.frame()
        self.assertTrue(self.look(same).still)
        self.assertEqual(self.look(same.copy()), Seen(False, (UNKNOWN,)))
        self.look()
        self.assertEqual(self.look(step=.05), Seen(False, (UNKNOWN,)))
        self.assertTrue(self.look().still)

    def test_wrong_picture_is_refused(self):
        self.begin()
        for bad in (None, np.zeros((720, 1280, 3), np.uint8), np.zeros((1080, 1920), np.uint8)):
            with self.assertRaises(ValueError):
                self.watch.look(bad, 99)
            with self.assertRaises(ValueError):
                Watch(bad, (TARGET,))


class LandmarkTests(WatchCase):
    def check_never_ready(self, **moves):
        for seen in self.begin(looks=2) + [self.look(**moves)]:
            self.assertEqual(seen, Seen(False, (UNKNOWN,)))
        self.assertFalse(self.watch.ready)

    def test_flat_ground_has_no_landmarks(self):
        self.ground = np.full_like(GROUND, 120)
        self.check_never_ready(dx=50)

    def test_blurry_ground_cannot_prove_the_camera_is_still(self):
        # 太平滑的花纹挪两三个像素仍然很像，不能用来说镜头没动。
        self.ground = noise(*GROUND.shape[:2], 7, grain=9)
        self.check_never_ready(dx=2)

    def test_repeating_pattern_cannot_prove_the_camera_is_still(self):
        # 栏杆、地砖：正好平移一个周期就完全重合。
        for tile in (noise(20, 20, 5, 2), noise(1, 24, 6, 2).repeat(24, 0)):
            high, wide = GROUND.shape[:2]
            with self.subTest(tile.shape):
                self.ground = np.tile(tile, (high // len(tile) + 1, wide // len(tile) + 1, 1))[:high, :wide]
                self.check_never_ready(dx=len(tile))

    def test_repeating_pattern_among_real_landmarks_does_not_hide_a_pan(self):
        tile, self.ground = noise(24, 24, 5, 2), GROUND.copy()
        self.ground[:, :1500] = np.tile(tile, (60, 70, 1))[:GROUND.shape[0], :1500]
        self.begin()
        self.assertFalse(self.look(dx=24).still)

    def test_a_handful_of_landmarks_is_not_enough(self):
        self.ground = np.full_like(GROUND, 120)
        for x, y in ((500, 300), (1300, 300), (500, 850)):
            area = slice(y + EDGE, y + EDGE + 56), slice(x + EDGE, x + EDGE + 56)
            self.ground[area] = GROUND[area]
        self.assertEqual(self.begin(gone=(OTHER,)), [Seen(False, (UNKNOWN,))] * cw.LOOKS)
        self.assertFalse(self.watch.ready)
        self.assertGreater(len(self.watch.marks), 9)

    def test_landmarks_in_one_corner_are_not_enough(self):
        self.ground = np.full_like(GROUND, 120)
        self.ground[:EDGE + 520, EDGE + 380:EDGE + 940] = GROUND[:EDGE + 520, EDGE + 380:EDGE + 940]
        self.check_never_ready()


class SpotTests(WatchCase):
    def spots(self, count, **kwargs):
        return [self.look(**kwargs).spots[0] for _ in range(count)]

    def test_vanished_only_after_it_has_settled(self):
        self.begin()
        self.assertEqual(self.spots(WAIT + 3, gone=(TARGET,)), [UNKNOWN] * WAIT + [GONE] * 3)
        self.assertEqual(self.spots(1), [SAME])  # 又回来了

    def test_neighbour_vanishing_is_told_apart(self):
        self.begin((TARGET, OTHER))
        for _ in range(WAIT):
            self.look(gone=(OTHER,))
        self.assertEqual(self.look(gone=(OTHER,)).spots, (SAME, GONE))
        # 紧挨着、互相重叠的位置：旁边那个没了，不算在目标头上。
        near = (TARGET[0] + 90, TARGET[1], 180, 150)
        self.begin((TARGET, near))
        self.assertTrue(all(tile[0] + cw.TILE <= near[0] for tile in self.watch.tiles[0][0]))

    def test_half_gone_is_not_gone(self):
        self.begin()

        def rest(view, left):
            x, y, w, h = TARGET
            view[y + h - left:y + h, x:x + w] = CHESTS[TARGET][h - left:]
        for left, expected in ((120, SAME), (60, UNKNOWN)):
            self.assertEqual(set(self.spots(WAIT + 3, gone=(TARGET,), paint=lambda view: rest(view, left))), {expected})
        self.assertEqual(self.spots(WAIT + 1, gone=(TARGET,))[-1], GONE)

    def test_dissolving_is_not_gone_until_it_ends(self):
        self.begin()
        x, y, w, h = TARGET

        def melt(view, left):
            view[y + h - left:y + h, x:x + w] = CHESTS[TARGET][h - left:]
            view[y + h - left - 6:y + h - left, x:x + w] = 255
        for left in range(150, 6, -12):  # 从上到下约两秒
            self.assertNotEqual(self.look(gone=(TARGET,), paint=lambda view: melt(view, left)).spots[0], GONE, left)

    def test_moving_things_over_the_spot_are_not_gone(self):
        x, y, w, h = TARGET

        def walker(view, step):  # 比箱子高，慢慢走过
            left = x - 150 + step * 14
            view[y - 120:y + h + 60, left:left + 150] = FIGURE[y - 120:y + h + 60, 700:850]

        def flames(view, step):  # 每次都不一样，盖住位置的大半
            view[y:y + h, x:x + int(w * .8)] = noise(h, int(w * .8), 100 + step)
        for paint in (walker, flames):
            for gone in ((), (TARGET,)):
                with self.subTest(paint.__name__, gone=gone):
                    self.begin()
                    for step in range(26):
                        seen = self.look(gone=gone, paint=lambda view: paint(view, step))
                        covered = paint is flames or 2 <= step <= 23
                        if covered or not gone:
                            self.assertNotEqual(seen.spots[0], GONE, step)

    def test_someone_standing_in_front_is_not_gone(self):
        x, y, w, h = TARGET
        self.begin()

        def person(view):
            view[y - 200:y + h + 80, x - 10:x + w + 10] = FIGURE[y - 200:y + h + 80, x - 10:x + w + 10]
        self.assertEqual(self.spots(WAIT + 6, paint=person), [UNKNOWN] * (WAIT + 6))

    def test_known_limit_low_motionless_cover_looks_like_gone(self):
        x, y, w, h = TARGET
        self.begin()

        def crate(view):
            view[y:y + h, x:x + w] = FIGURE[y:y + h, x:x + w]
        self.assertEqual(self.spots(WAIT + 1, paint=crate)[-1], GONE)

    def test_picture_frozen_half_way_is_unknown(self):
        self.begin()
        stuck = self.frame(gone=(TARGET,))
        self.look(stuck)
        for _ in range(WAIT + 3):
            self.assertEqual(self.look(stuck.copy()), Seen(False, (UNKNOWN,)))

    def test_moving_away_and_back_starts_settling_again(self):
        self.begin()
        self.assertEqual(self.spots(WAIT + 1, gone=(TARGET,))[-1], GONE)
        self.assertFalse(self.look(gone=(TARGET,), dx=30).still)
        self.assertEqual(self.spots(WAIT + 1, gone=(TARGET,)), [UNKNOWN] * WAIT + [GONE])

    def test_part_that_keeps_moving_is_left_out(self):
        x, y, w, h = TARGET

        def flicker(view):
            view[y - 60:y + h, x:x + 60] = noise(h + 60, 60, int(self.clock * 1000))
        self.assertTrue(all(seen.spots == (SAME,) for seen in self.begin(paint=flicker)))
        self.assertTrue(all(tile[0] >= x + 60 for tile in self.watch.tiles[0][0]))
        self.assertEqual(self.spots(WAIT + 1, gone=(TARGET,), paint=flicker)[-1], GONE)

    def test_spot_without_enough_to_compare_is_unknown(self):
        x, y, w, h = TARGET
        for name, box in {'太小': (x, y, 60, 60), '在界面下': (20, 20, 180, 150), '在画面外': (1900, 1000, 180, 150)}.items():
            with self.subTest(name):
                self.assertEqual({seen.spots for seen in self.begin((box,), looks=5)}, {(UNKNOWN,)})
        with self.subTest('正上方没有可比的'):
            self.ground = GROUND.copy()
            self.ground[y + EDGE - 70:y + EDGE, x + EDGE - 5:x + EDGE + w + 5] = 120
            self.assertEqual(self.begin()[-1].spots, (SAME,))
            self.assertEqual(self.spots(WAIT + 3, gone=(TARGET,)), [UNKNOWN] * (WAIT + 3))


class NotWiredTests(unittest.TestCase):
    def test_nothing_in_the_app_refers_to_the_module(self):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]

        def mentions(word):
            return {path.name for path in files if word in path.read_text(encoding='utf8')} - {word + '.py'}
        self.assertTrue(mentions('frame_gate'))  # 对照
        self.assertEqual(mentions('chest_watch'), set())


if __name__ == '__main__':
    unittest.main()
