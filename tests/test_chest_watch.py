"""#189 与第一张画面比较：镜头没动、位置还和原来一样。画面全部是合成的随机花纹，不代表游戏里的样子。

最怕的是说错：动了说没动，变了说没变。答「不能确认」只是多等一会儿。
"""
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import unittest
from unittest import mock

import cv2
import numpy as np

from src.daily_flow.modules.exploration import chest_watch as cw
from src.daily_flow.modules.exploration.chest_watch import Seen, Watch

ROOT = Path(__file__).resolve().parents[1]
TARGET, OTHER = (900, 640, 180, 150), (1150, 640, 180, 150)
# 镜头没动，另加「还和原来一样」「脚下的地标在原处」
SAME, CHANGED, LOST = Seen(True, (True,), (True,)), Seen(True, (False,), (True,)), Seen(True, (False,), (False,))
UNSURE = Seen(False, (False,), (False,))
EDGE = 130  # 世界比画面四周各多出这么多，平移后仍有内容


def noise(height, width, seed, grain=2):
    """有起伏、不重复的花纹，灰度大致在 60～200。"""
    raw = cv2.GaussianBlur(np.random.default_rng(seed).normal(size=(height, width, 3)).astype(np.float32), (0, 0), grain)
    return np.clip(130 + raw / raw.std() * 30, 0, 255).astype(np.uint8)


GROUND = noise(1080 + 2 * EDGE, 1920 + 2 * EDGE, 1)
CHESTS = {TARGET: noise(150, 180, 2), OTHER: noise(150, 180, 3)}
FIGURE = noise(1080, 1920, 4)


_grounds, _starts, _answers = {}, {}, {}
_alone, _match = cw._alone, cw._match  # 真实函数


@lru_cache(8)
def _draw(ground, gone, dx, dy, zoom, angle):
    """还没加噪点的画面，只读，各用例共用。ground 是 _grounds 里的编号。"""
    world = _grounds[ground].copy()
    for box, look in CHESTS.items():
        if box not in gone:
            x, y, w, h = box
            world[y + EDGE:y + EDGE + h, x + EDGE:x + EDGE + w] = look
    turn = cv2.getRotationMatrix2D((960 + EDGE, 540 + EDGE), angle, zoom)
    turn[:, 2] -= EDGE + dx, EDGE + dy
    view = cv2.warpAffine(world, turn, cw.SIZE, flags=cv2.INTER_LINEAR)
    view.setflags(write=False)
    return view


def _once(key, gray, x, y, size, reach, real):
    """同一块窗口只问真实函数一次，交给它的是整张画面。

    之后别的画面上有同样的窗口，也用第一张的答案：真实函数若还受窗口以外影响，只有第一次看得出来。
    ALIKE、CONTRAST 等常量不在 key 里：改动它们的用例须直接调用真实函数。
    """
    left, top = max(0, x - reach), max(0, y - reach)
    window = gray[top:y + size + reach, left:x + size + reach]
    key += sha256(window.copy()).digest(), window.shape, x - left, y - top
    if key not in _answers:
        _answers[key] = real()
    return _answers[key]


def _alone_once(gray, x, y, *args, **kwargs):
    reach = kwargs.get('reach', args[2] if len(args) > 2 else cw.AWAY)
    return _once((args, *kwargs.items()), gray, x, y, cw.PATCH, reach, lambda: _alone(gray, x, y, *args, **kwargs))


def _match_once(gray, part, x, y, reach):
    return _once((part.tobytes(), reach), gray, x, y, len(part), reach, lambda: _match(gray, part, x, y, reach))


def start(first, boxes):
    """真实的 Watch(first, boxes)，每次给出独立的副本。找地标约占这些用例三分之二的时间，同样的画面只算一次。"""
    key = sha256(first).digest(), tuple(boxes)
    with mock.patch.object(cw, '_alone', _alone_once):
        _starts[key] = _starts.pop(key, None) or Watch(first, boxes)
    if len(_starts) > 12:  # 去掉最久没用的
        del _starts[next(iter(_starts))]
    return deepcopy(_starts[key])


class WatchCase(unittest.TestCase):
    ground = GROUND

    def setUp(self):
        self.grain = np.random.default_rng(9)
        self.enterContext(mock.patch.object(cw, '_match', _match_once))

    def frame(self, gone=(), dx=0., dy=0., zoom=1., angle=0., paint=None):
        self.ground.setflags(write=False)  # 画过的地面不能再改，否则共用的画面就不对了
        if id(self.ground) not in _grounds and len(_grounds) >= 4:  # 每张约 9 MB，不多留；编号可能重用，画面要一起清掉
            _grounds.clear()
            _draw.cache_clear()
        _grounds[id(self.ground)] = self.ground
        view = _draw(id(self.ground), tuple(gone), dx, dy, zoom, angle)
        if paint:
            view = view.copy()
            paint(view)
        speck = cv2.resize(self.grain.integers(-2, 3, (54, 96, 1), dtype=np.int16), cw.SIZE, interpolation=cv2.INTER_NEAREST)
        return cv2.add(view, cv2.merge([speck] * 3), dtype=cv2.CV_8U)  # 画面不会一模一样

    def look(self, frame=None, **kwargs):
        return self.watch.look(self.frame(**kwargs) if frame is None else frame)

    def begin(self, boxes=(TARGET,), looks=cw.LOOKS, **kwargs):
        self.grain = np.random.default_rng(9)  # 每次从同样的噪点开始，第一张相同时可以共用
        self.watch = start(self.frame(**kwargs), boxes)
        return [self.look(**kwargs) for _ in range(looks)]


class SharedTests(WatchCase):
    def test_shared_baseline_equals_a_fresh_one(self):
        """共用的结果和重新算的完全一样，用过、改过也不影响下一个用例。"""
        first, boxes = self.frame(), (TARGET, OTHER)
        fresh, used = Watch(first, boxes), start(first, boxes)
        for part in (used.marks, *used.tiles, *used.ground):
            self.assertTrue(part)
            part.clear()
        for shown in ({}, {'gone': (OTHER,)}, {'dx': 1}, {'dx': 9}, {'angle': .5}):
            view = self.frame(**shown)
            with mock.patch.object(cw, '_match', _match):
                expected = deepcopy(fresh).look(view)
            for _ in range(2):
                self.assertEqual(start(first, boxes).look(view), expected, shown)
        again = start(first, boxes)
        for name in ('marks', 'tiles', 'ground', 'enough', 'looks', 'boxes'):
            self.assertEqual(getattr(again, name), getattr(fresh, name), name)
        self.assertTrue(np.array_equal(again.gray, fresh.gray) and np.array_equal(again.last, fresh.last))

    def test_two_watches_do_not_share_what_they_leave_out(self):
        """start() 总是给副本，看不出两个 Watch 之间有没有共用的东西，所以这里直接建两个。"""
        x, y, w, h = TARGET

        def cover(view):  # 箱子的左边和脚下右边一带
            view[y:y + h, x:x + 60] = view[y + h:, x + 100:x + 500] = 0
        first = self.frame()
        with mock.patch.object(cw, '_alone', _alone_once):
            used = Watch(first, (TARGET,))
            clean = deepcopy(used)
            for _ in range(cw.LOOKS):
                self.assertTrue(used.look(self.frame(paint=cover)).still)
            second = Watch(first, (TARGET,))
        for name in ('tiles', 'ground'):
            self.assertLess(len(getattr(used, name)[0]), len(getattr(clean, name)[0]), name)  # 对照：第一个确实去掉了一些
            self.assertEqual(getattr(second, name), getattr(clean, name), name)
        for shown, expected in (({}, SAME), ({'gone': (TARGET,)}, CHANGED)):
            view = self.frame(**shown)
            self.assertEqual((second.look(view), clean.look(view)), (expected, expected))


class StillTests(WatchCase):
    def test_nothing_changes(self):
        for seen in self.begin((TARGET, OTHER), looks=6):
            self.assertEqual(seen, Seen(True, (True, True), (True, True)))
        self.assertLessEqual(len(self.watch.marks), 80)

    def test_any_real_camera_move_is_never_still(self):
        self.begin()
        for move in (*({'dx': d} for d in (2, 3, 5, 10, 24, 48, 96, 120)), *({'dy': d} for d in (-2, -3, -48, 96)),
                     {'dx': 1.6, 'dy': 1.6}, {'zoom': 1.01}, {'zoom': .99}, {'angle': .5}, {'angle': -.5}):
            with self.subTest(move):
                self.assertEqual(self.look(**move), UNSURE)
                self.assertTrue(self.look().still)  # 对照：回到原处

    def test_slow_pan_adds_up(self):
        self.begin()
        for step in range(1, 13):
            shift = step * .5
            seen = self.look(dx=shift)
            if shift >= 2:
                self.assertFalse(seen.still, shift)

    def test_far_wall_staying_put_does_not_hide_a_step_sideways(self):
        # 人横移时远处几乎不动，脚下和箱子动得多。
        def scene(shift, horizon):
            view = self.frame(dx=shift)
            view[:horizon] = FIGURE[:horizon]
            return view
        for horizon in (450, 640, 700):
            with self.subTest(horizon):
                self.grain = np.random.default_rng(9)
                self.watch = start(scene(0, horizon), (TARGET,))
                self.assertEqual([self.look(scene(0, horizon)) for _ in range(2)], [SAME] * 2)
                for shift in (3, 8, 20, 60):
                    seen = self.look(scene(shift, horizon))
                    self.assertEqual((seen.same, seen.ground), ((False,), (False,)), shift)
                    if horizon <= 640:
                        self.assertFalse(seen.still, shift)

    def test_tiled_floor_moving_by_one_tile_under_a_still_wall(self):
        self.ground = np.tile(noise(96, 96, 5, 2), (15, 23, 1))[:GROUND.shape[0], :GROUND.shape[1]]

        def scene(shift):
            view = self.frame(dx=shift, gone=(OTHER,))
            view[:700] = FIGURE[:700]
            return view
        self.watch = Watch(scene(0), (TARGET,))
        for shift in (0, 0, 96, 96):
            self.assertEqual(self.look(scene(shift)), LOST)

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
                self.assertEqual(seen, SAME)

    def test_black_or_faded_frame_is_unknown(self):
        self.begin()
        for gain in (0, .02, .15):
            for _ in range(2):
                self.assertEqual(self.look(cv2.convertScaleAbs(self.frame(gone=(TARGET,)), alpha=gain)), UNSURE)

    def test_picture_that_does_not_change_at_all_is_unsure(self):
        self.begin()
        stuck = self.frame()
        self.assertEqual(self.look(stuck), SAME)
        for _ in range(3):
            self.assertEqual(self.look(stuck.copy()), UNSURE)
        self.assertEqual(self.look(), SAME)

    def test_wrong_picture_is_refused(self):
        self.begin()
        for bad in (None, np.zeros((720, 1280, 3), np.uint8), np.zeros((1080, 1920), np.uint8)):
            with self.assertRaises(ValueError):
                self.watch.look(bad)
            with self.assertRaises(ValueError):
                Watch(bad, (TARGET,))


class LandmarkTests(WatchCase):
    def check_never_ready(self, **moves):
        for seen in self.begin(looks=2) + [self.look(**moves)]:
            self.assertEqual(seen, UNSURE)
        self.assertFalse(self.watch.ready)

    def test_flat_ground_has_no_landmarks(self):
        self.ground = np.full_like(GROUND, 120)
        self.check_never_ready(dx=50)

    def test_blurry_ground_cannot_prove_the_camera_is_still(self):
        # 太平滑的花纹挪两三个像素仍然很像，不能用来说镜头没动。
        self.ground = noise(*GROUND.shape[:2], 7, grain=9)
        self.check_never_ready(dx=2)

    def test_repeating_pattern_cannot_prove_the_camera_is_still(self):
        # 栏杆、地砖：正好平移一个周期就完全重合。周期从很密到大块地砖。
        for tile in (noise(1, 24, 6, 2).repeat(24, 0), *(noise(size, size, 5, 2) for size in (20, 30, 48, 60, 96, 150)),
                     noise(191, 191, 5, .7), noise(233, 233, 5, .7)):  # 最后两种又细又大
            high, wide = GROUND.shape[:2]
            with self.subTest(tile.shape):
                self.ground = np.tile(tile, (high // len(tile) + 1, wide // len(tile) + 1, 1))[:high, :wide]
                self.check_never_ready(dx=len(tile))

    def test_repeating_pattern_among_real_landmarks_does_not_hide_a_pan(self):
        for size in (24, 48, 96, 150):
            with self.subTest(size):
                self.ground = GROUND.copy()
                self.ground[:, :1500] = np.tile(noise(size, size, 5, 2), (1400 // size, 1500 // size + 1, 1))[:GROUND.shape[0], :1500]
                self.begin()
                self.assertFalse(self.look(dx=size).still)

    def test_fine_grained_copy_far_away_is_found(self):
        # 细密花纹的副本落在奇数像素外：先缩小再找会漏掉。副本可以略亮、略有噪声。
        ground = noise(1080, 1920, 1)[:, :, 0]
        for grain in (.5, .8, 1.2, 2):
            for dx, dy in ((191, 0), (-233, 97), (75, -151)):
                with self.subTest(grain=grain, away=(dx, dy)):
                    gray, own = ground.copy(), noise(48, 48, 21, grain)[:, :, 0]
                    gray[500:548, 800:848] = own
                    self.assertTrue(cw._alone(gray, 800, 500, reach=cw.WIDE))
                    copy = own * .9 + 12 + np.random.default_rng(5).normal(0, 3, (48, 48))
                    gray[500 + dy:548 + dy, 800 + dx:848 + dx] = np.clip(copy, 0, 255)
                    self.assertTrue(cw._alone(gray, 800, 500))  # 近处确实没有
                    self.assertFalse(cw._alone(gray, 800, 500, reach=cw.WIDE))

    def test_looking_far_for_repeats_is_bounded(self):
        # 只核对往远处找的次数，不计时，免得在慢机器上误报。
        self.ground = np.tile(noise(96, 96, 5, 2), (15, 23, 1))[:GROUND.shape[0], :GROUND.shape[1]]
        tried, real = [], cw._alone
        self.addCleanup(setattr, cw, '_alone', real)
        self.addCleanup(setattr, cw, 'MAX_TRIED', cw.MAX_TRIED)

        def count(*args, **kwargs):
            tried.append('reach' in kwargs or len(args) == 6)
            return real(*args, **kwargs)
        cw._alone, cw.MAX_TRIED = count, 40
        Watch(self.frame(), (TARGET,))
        self.assertLessEqual(sum(tried), 40 + cw.MAX_NEAR)
        self.assertGreaterEqual(sum(tried), 40)

    def test_a_handful_of_landmarks_is_not_enough(self):
        self.ground = np.full_like(GROUND, 120)
        for x, y in ((500, 300), (1300, 300), (500, 850)):
            area = slice(y + EDGE, y + EDGE + 56), slice(x + EDGE, x + EDGE + 56)
            self.ground[area] = GROUND[area]
        self.assertEqual(self.begin(gone=(OTHER,)), [UNSURE] * cw.LOOKS)
        self.assertFalse(self.watch.ready)
        self.assertGreater(len(self.watch.marks), 9)

    def test_landmarks_in_one_corner_are_not_enough(self):
        self.ground = np.full_like(GROUND, 120)
        self.ground[:EDGE + 520, EDGE + 380:EDGE + 940] = GROUND[:EDGE + 520, EDGE + 380:EDGE + 940]
        self.check_never_ready()


class SameTests(WatchCase):
    """位置不一样时只说「不能确认」，不说是没了、打开了还是被挡住。"""

    def test_whatever_happened_to_the_chest_it_is_not_the_same(self):
        x, y, w, h = TARGET

        def put(top, left, bottom, right, seed=700):
            return lambda view: view.__setitem__((slice(top, bottom), slice(left, right)), noise(bottom - top, right - left, seed))
        for name, change in {
                '没了': {'gone': (TARGET,)},
                '没了，露出没有花纹的地面': {'paint': lambda view: view.__setitem__((slice(y, y + h), slice(x, x + w)), 120)},
                '只剩下面一小半': {'paint': put(y, x, y + 90, x + w)},
                '只有上面三成变了': {'paint': put(y, x, y + 45, x + w)},
                '有人站在前面': {'paint': put(y - 200, x - 10, y + h + 20, x + w + 10)},
                '低矮的东西挡住': {'paint': put(y, x, y + h, x + w)}}.items():
            with self.subTest(name):
                self.begin()
                self.assertEqual(self.look(**change), CHANGED)
                self.assertEqual(self.look(), SAME)  # 对照：恢复原样

    def test_neighbour_vanishing_is_told_apart(self):
        self.begin((TARGET, OTHER))
        self.assertEqual(self.look(gone=(OTHER,)), Seen(True, (True, False), (True, True)))
        # 紧挨着、互相重叠的位置：旁边那个没了，不算在目标头上。
        near = (TARGET[0] + 90, TARGET[1], 180, 150)
        self.begin((TARGET, near))
        self.assertTrue(all(tile[0] + cw.TILE <= near[0] for tile in self.watch.tiles[0]))

    def test_dark_or_washed_out_chest_is_not_confirmed(self):
        x, y, w, h = TARGET

        def glow(view):
            view[y:y + h, x:x + w] = np.clip(view[y:y + h, x:x + w] * .1 + 225, 0, 255)
        self.begin()
        self.assertEqual(self.look(paint=glow), CHANGED)
        self.assertEqual(self.look(paint=lambda view: view.__setitem__(slice(None), (view * .7).astype(np.uint8))), SAME)

    def test_ground_around_must_be_seen(self):
        # 箱子四周的地面没有花纹，或全被盖住：说不出它有没有动。
        x, y, w, h = TARGET
        self.ground = GROUND.copy()
        self.ground[y + EDGE + 90:, x + EDGE - 330:x + EDGE + w + 330] = 120
        self.assertEqual(self.begin(gone=(OTHER,)), [LOST] * cw.LOOKS)
        self.ground = GROUND
        self.begin()

        def carpet(view):
            view[y + h + 5:, x - 330:x + w + 330] = FIGURE[y + h + 5:, x - 330:x + w + 330]
        self.assertEqual(self.look(paint=carpet), LOST)

    def test_part_that_keeps_moving_is_left_out(self):
        x, y, w, h = TARGET

        def busy(top, left, bottom, right):  # 每次都不一样
            def paint(view):
                view[top:bottom, left:right] = noise(bottom - top, right - left, int(self.grain.integers(1000, 9999)))
            return paint
        # 盖住位置的三分之一：一开始就在变的不用；之后再盖住剩下的，就不能确认。
        self.assertEqual(self.begin(paint=busy(y, x, y + h, x + 60), looks=4), [SAME] * 4)
        self.assertTrue(all(tile[0] >= x + 60 for tile in self.watch.tiles[0]))
        self.assertEqual(self.look(paint=busy(y, x, y + h, x + w - 30)), CHANGED)
        # 脚下的地面大半一直在变，剩下的仍可作准。
        self.assertEqual(self.begin(paint=busy(y + h - 20, x - 330, 1080, x + w + 170), looks=5), [SAME] * 5)

    def test_spot_mostly_changing_from_the_start_is_not_used(self):
        # 剩下的小格一直没变，也说明不了整个箱子没变。
        x, y, w, h = TARGET
        self.watch = start(self.frame(), (TARGET,))
        for step in range(5):
            seen = self.look(paint=lambda view: view.__setitem__((slice(y, y + h), slice(x, x + 90)), noise(h, 90, 800 + step)))
            self.assertFalse(seen.same[0] and step)
        self.assertEqual(self.look(), CHANGED)

    def test_known_limit_cover_that_was_there_from_the_start(self):
        # 位置里大半是一直不动的别的东西：箱子没了也还是「一样」。调用方只能框看得见的箱子。
        x, y, w, h = TARGET

        def cover(view):
            view[y:y + h, x:x + 150] = FIGURE[y:y + h, x:x + 150]
        self.begin(paint=cover)
        self.assertEqual(self.look(gone=(TARGET,), paint=cover), SAME)

    def test_spot_without_enough_to_compare_is_not_confirmed(self):
        x, y, w, h = TARGET
        boxes = (x, y, 60, 60), (20, 20, 180, 150), (1900, 1000, 180, 150)  # 太小、在界面下、在画面外，互不相干
        self.assertEqual([(seen.still, seen.same) for seen in self.begin(boxes, looks=3)], [(True, (False,) * 3)] * 3)


class NotWiredTests(unittest.TestCase):
    def test_nothing_in_the_app_refers_to_the_module(self):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]

        def mentions(word):
            return {path.name for path in files if word in path.read_text(encoding='utf8')} - {word + '.py'}
        self.assertTrue(mentions('frame_gate'))  # 对照
        self.assertEqual(mentions('chest_watch'), {'chest_view.py'})


if __name__ == '__main__':
    unittest.main()
