"""任务标记和悬赏标记识别的合成测试。图形按 12-23、12-24 本机录像和截图量得的尺寸在 4K 画布上画出，再缩到各种客户区大小；

不含游戏截图，不能代替实机画面。实际画面上的核对结果见 marker_vision 里各数值旁的说明。
"""
from functools import lru_cache
from math import atan2, cos, degrees, radians, sin
from types import SimpleNamespace as NS
import unittest

import cv2
import numpy as np

from src.daily_flow.modules import marker_vision as mv
from src.daily_flow.modules.marker_walk import Eyes
from src.resolution import normalize_frame

SIZES = ((3840, 2160), (2560, 1440), (1920, 1080))
CREAM, CYAN, PINK = (232, 248, 252), (248, 246, 205), (225, 208, 250)   # BGR：主线、支线、对决强敌
ROW = 254.3, 425.3                                                      # 任务栏第一、二条图标


@lru_cache(maxsize=1)
def scenery():
    """4K 的假街景：明暗渐变、砖块和白色斜线。"""
    rng = np.random.default_rng(1)
    y, x = np.mgrid[0:2160:8, 0:3840:8]
    base = 90+50*np.sin(x/900)+40*np.cos(y/500)
    image = cv2.resize(np.dstack([base, base*.95, base*.9]).astype(np.uint8), (3840, 2160))
    for _ in range(260):
        px, py, w, h = rng.integers(0, 3800), rng.integers(0, 2100), rng.integers(20, 260), rng.integers(20, 200)
        shade = int(rng.integers(20, 245))
        cv2.rectangle(image, (int(px), int(py)), (int(px+w), int(py+h)), (shade, shade, int(shade*.9)), -1)
    for _ in range(80):
        a, b = rng.integers(0, 3840, 2), rng.integers(0, 2160, 2)
        cv2.line(image, (int(a[0]), int(b[0])), (int(a[1]), int(b[1])), (235, 235, 235), int(rng.integers(2, 9)))
    return image


def draw(image, x, y, scale, colour, kind):
    """在 1920×1080 坐标 (x, y) 处画标记。kind：house 主线，gem 支线和强敌，ask 未接取的问号。"""
    half, fine = 60, 4
    cx, cy = round(x*2), round(y*2)
    axis = (np.arange(2*half*fine)+.5)/fine-half
    dx, dy = np.meshgrid((axis+cx-x*2)/2/scale, (axis+cy-y*2)/2/scale)
    far = abs(dx)+abs(dy)
    line = (far >= 12) & (far <= 16.6) | (far >= 19.2) & (far <= 22.8) & (dy >= 6.8)
    if kind == 'house':        # 与外框共用下角的小方块，中间镂空一颗四角星
        line |= (abs(dx)+abs(dy-5.9) <= 10.6) & (abs(dx)**.6+abs(dy-5)**.6 > 1.9)
    elif kind == 'gem':
        line |= far <= 7.7
    else:
        ring = np.hypot(dx, dy+2)
        line |= (ring >= 2.6) & (ring <= 5) & ((dy < -2) | (dx > 0)) | (abs(dx) <= 1.2) & (dy >= 2) & (dy <= 7)

    def cover(mask):
        return mask.astype('float32').reshape(2*half, fine, 2*half, fine).mean((1, 3))[..., None]
    area = image[cy-half:cy+half, cx-half:cx+half]
    patch, ink = area.astype('float32'), cover(line)
    halo = cv2.GaussianBlur(ink, (0, 0), 5*scale)[..., None]
    patch *= (1-.4*cover(far <= 15))*(1-.35*np.minimum(1, 1.5*halo))    # 框内半透明暗底，线条外一圈软阴影
    area[:] = np.round(patch*(1-ink)+np.float32(colour)*ink)


def draw_badge(image, x, y, scale=1., glyph='star'):
    """在 1920×1080 坐标 (x, y) 处画悬赏那种不透明的灰蓝底牌。glyph：star 悬赏目标，book 同底牌的别的图标。"""
    fine, half = 8, 48
    cx, cy = int(x*2), int(y*2)
    big = np.zeros((2*half*fine, 2*half*fine, 3), np.float32)
    mask = np.zeros(big.shape[:2], np.float32)

    def fill(points, colour, where=big):
        at = (np.array(points, float)*scale+(half+x*2-cx, half+y*2-cy))*fine
        cv2.fillPoly(where, [np.round(at*16).astype(np.int32)], colour, shift=4)

    def around(*points):
        """依次转四个 90 度。"""
        turned = []
        for _ in range(4):
            turned += points
            points = [(-b, a) for a, b in points]
        return turned
    side = [(2, -26), (2, -22), (11, -14), (14, -14), (14, -10), (24, -1), (26, -1), (26, 10), (3.5, 32)]
    badge = side+[(-a, b) for a, b in reversed(side)]
    fill(badge, (124, 88, 76))
    fill(badge, 1, mask)
    fill([(0, 23), (4, 30), (-4, 30)], (227, 156, 132))
    if glyph == 'star':
        spike = around((0, -22.5), (4.8, -10), (2.3, -9.5), (0, -14), (-2.3, -9.5), (-4.8, -10))
        for n in range(4):
            fill(spike[6*n:6*n+6], (255, 255, 255))
        fill(around((-12.5, -12.5), (0, -6)), (255, 255, 255))
        fill(around((-4.3, -4.3), (0, -2.5)), (124, 88, 76))
    else:
        for a in (-1, 1):
            fill([(a*2, -10), (a*14, -13), (a*14, 9), (a*2, 12)], (255, 255, 255))
            fill([(a*4, -6), (a*11, -8), (a*11, 5), (a*4, 7)], (124, 88, 76))

    def shrink(canvas):
        return canvas.reshape(2*half, fine, 2*half, fine, -1).mean((1, 3))
    cover, area = shrink(mask), image[cy-half:cy+half, cx-half:cx+half]
    area[:] = np.round(area*(1-cover)+cv2.GaussianBlur(shrink(big), (0, 0), .65)*(cover > 0))


def draw_patrol(image, x, y, scale):
    """在 1920×1080 坐标 (x, y) 处画巡逻点：白边的菱形，里面是深浅不一的头像，下方有柔和的投影。"""
    half, fine = 60, 4
    cx, cy = round(x*2), round(y*2)
    axis = (np.arange(2*half*fine)+.5)/fine-half
    dx, dy = np.meshgrid((axis+cx-x*2)/2/scale, (axis+cy-y*2)/2/scale)
    far = abs(dx)+abs(dy)

    def cover(mask):
        return mask.astype('float32').reshape(2*half, fine, 2*half, fine).mean((1, 3))[..., None]
    area = image[cy-half:cy+half, cx-half:cx+half]
    shadow = cv2.GaussianBlur(cover(abs(dx-1)+abs(dy-3) <= 15.7), (0, 0), 3*scale)[..., None]
    patch = area.astype('float32')*(1-.5*shadow)
    for mask, shade in ((far <= 13, 110), (np.hypot(dx, dy+1) <= 5, 160), ((far >= 12.2) & (far <= 15.7), 235)):
        patch = patch*(1-cover(mask))+shade*cover(mask)
    area[:] = np.round(patch)


def scene(markers=(), panel=((0, CREAM, 'house'),), maps=(), size=(1920, 1080), badges=(), patrols=()):
    image = scenery().copy()
    for row, colour, kind in panel:
        draw(image, mv.ICON_X, ROW[row], 1., colour, kind)
    for x, y, colour, kind in markers:
        draw(image, x, y, mv.WORLD, colour, kind)
    for angle, colour, kind in maps:
        cx, cy, rim = mv.MAP_AT
        draw(image, cx+rim*sin(radians(angle)), cy-rim*cos(radians(angle)), mv.MAP, colour, kind)
    for badge in badges:
        draw_badge(image, *badge)
    for patrol in patrols:
        draw_patrol(image, *patrol)
    if size != (3840, 2160):
        image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
    return normalize_frame(image)


class Reader:
    """按顺序返回每次局部读字的结果。"""

    def __init__(self, *answers):
        self.answers, self.sizes = list(answers), []

    def ocr(self, frame, **_):
        self.sizes.append(frame.shape[:2])
        return [NS(name=word) for word in self.answers.pop(0)]


class MarkerTest(unittest.TestCase):
    def test_marker_on_screen_at_every_source_size(self):
        for size in SIZES:
            for colour, kind in ((CREAM, 'house'), (CYAN, 'gem'), (PINK, 'gem')):
                for x, y in ((960, 300), (1311.5, 402.5), (640.3, 610.7)):
                    with self.subTest(size=size, kind=kind, x=x):
                        frame = scene([(x, y, colour, kind)], [(0, colour, kind)], size=size)
                        found = mv.find_marker(frame, Reader(('前往货运码头', '618m')))
                        self.assertIsNotNone(found)
                        self.assertLessEqual(max(abs(found.x-x), abs(found.y-y)), 1.6)
                        self.assertFalse(found.edge or found.rough)
                        self.assertAlmostEqual(found.bearing, degrees(atan2(x-960, mv.FOCAL)), delta=.2)
                        self.assertEqual(found.metres, 618)

    def test_edge_marker_takes_its_bearing_from_the_minimap(self):
        cx, cy, rx, ry = mv.RING
        for size in SIZES:
            for angle, at in ((75, 5), (-120, 160), (172, 100)):
                with self.subTest(size=size, angle=angle):
                    x, y = cx+rx*cos(radians(at)), cy+ry*sin(radians(at))
                    frame = scene([(x, y, CREAM, 'house')], maps=[(angle, CREAM, 'house')], size=size)
                    found = mv.find_marker(frame)
                    self.assertTrue(found.edge)
                    self.assertFalse(found.rough)
                    self.assertAlmostEqual(found.bearing, angle, delta=1.5)
                    self.assertIsNone(found.metres)

    def test_edge_marker_without_minimap_icon_is_only_a_rough_direction(self):
        cx, cy, rx, ry = mv.RING
        right = mv.find_marker(scene([(cx+rx, cy, PINK, 'gem')], [(0, PINK, 'gem')]))
        behind = mv.find_marker(scene([(cx-60, cy+ry*.996, PINK, 'gem')], [(0, PINK, 'gem')]))
        self.assertTrue(right.edge and right.rough and behind.rough)
        self.assertAlmostEqual(right.bearing, 90, delta=5)
        self.assertLess(behind.bearing, -150)

    def test_nothing_without_the_quest_panel(self):
        self.assertIsNone(mv.find_marker(scene([(960, 300, CREAM, 'house')], panel=())))
        self.assertEqual(mv.tracked(scene(panel=())), [])

    def test_other_markers_are_not_taken_for_the_target(self):
        for name, marker in {'别的任务': (960, 300, PINK, 'gem'), '同色问号': (960, 300, CREAM, 'ask'),
                             '同形异色': (960, 300, CYAN, 'house')}.items():
            with self.subTest(name):
                self.assertIsNone(mv.find_marker(scene([marker])))
        found = mv.find_marker(scene([(700, 300, PINK, 'gem'), (1200, 420, CREAM, 'house')]))
        self.assertAlmostEqual(found.x, 1200, delta=1.6)

    def test_two_identical_markers_are_ambiguous(self):
        self.assertIsNone(mv.find_marker(scene([(700, 300, CYAN, 'gem'), (1200, 420, CYAN, 'gem')],
                                               [(0, CYAN, 'gem')])))

    def test_several_tracked_targets_need_a_name(self):
        frame = scene([(700, 300, CREAM, 'house'), (1200, 420, PINK, 'gem')],
                      [(0, CREAM, 'house'), (1, PINK, 'gem')])
        self.assertEqual([round(y/10) for y in mv.tracked(frame)], [25, 42])
        self.assertIsNone(mv.find_marker(frame))
        words = ('脱轨', '前往货运码头'), ('对决强敌', '进入指定区域并战胜敌人')
        found = mv.find_marker(frame, Reader(*words, ('15m',)), name='对决强敌')
        self.assertAlmostEqual(found.x, 1200, delta=1.6)
        self.assertEqual(found.metres, 15)
        self.assertIsNone(mv.find_marker(frame, Reader(*words), name='没有这一条'))

    def test_distance_must_be_one_clear_number(self):
        frame = scene([(960, 300, CREAM, 'house')])
        for words, metres in {('618m',): 618, ('前往码头', '3m'): 3, (): None, ('618',): None, ('6l8m',): None,
                              ('.618m',): None, ('12m', '34m'): None, ('12345m',): None, ('1.2km',): None}.items():
            with self.subTest(words=words):
                self.assertEqual(mv.find_marker(frame, Reader(words)).metres, metres)

    def test_bad_frames(self):
        for frame in (None, np.zeros((720, 1280, 3), np.uint8), np.zeros((1080, 1920, 3), np.uint8),
                      np.full((1080, 1920, 3), 255, np.uint8)):
            self.assertIsNone(mv.find_marker(frame))


class BountyTest(unittest.TestCase):
    def test_star_and_its_distance_at_every_source_size(self):
        for size in SIZES:
            for x, y in ((876.5, 551.5), (697.7, 585.7), (1098, 582.5), (1311.5, 402.5)):
                with self.subTest(size=size, x=x):
                    task = Reader(('12m',))
                    found = mv.find_marker(scene(badges=[(x, y)], size=size), task, kind=mv.BOUNTY)
                    self.assertIsNotNone(found)
                    self.assertLessEqual(max(abs(found.x-x), abs(found.y-y)), 1.6)
                    self.assertFalse(found.edge or found.rough)
                    self.assertAlmostEqual(found.bearing, degrees(atan2(x-960, mv.FOCAL)), delta=.2)
                    self.assertEqual((found.metres, len(task.sizes)), (12, 1))

    def test_caller_chooses_which_of_two_visible_markers(self):
        frame = scene([(1395, 571, CREAM, 'house'), (1224, 560, CREAM, 'ask')], badges=[(876, 551)])
        self.assertAlmostEqual(mv.find_marker(frame).x, 1395, delta=1.6)
        self.assertAlmostEqual(mv.find_marker(frame, kind=mv.BOUNTY).x, 876, delta=1.6)

    def test_star_does_not_need_the_quest_panel_and_quest_does_not_take_the_star(self):
        frame = scene(panel=(), badges=[(876, 551)])
        self.assertIsNotNone(mv.find_marker(frame, kind=mv.BOUNTY))
        self.assertIsNone(mv.find_marker(frame))
        self.assertIsNone(mv.find_marker(scene([(960, 300, CREAM, 'house')]), kind=mv.BOUNTY))

    def test_lookalikes_and_two_stars_are_refused(self):
        for name, badges in {'同底牌的别的图标': [(876, 551, 1., 'book')], '大地图上大一号的同款图标': [(960, 536, 1.12)],
                             '两颗星': [(700, 500), (1100, 560)], '没有': []}.items():
            for size in SIZES:
                with self.subTest(name, size=size):
                    self.assertIsNone(mv.find_marker(scene(badges=badges, size=size), kind=mv.BOUNTY))

    def test_star_at_the_edge_uses_the_minimap_when_it_can(self):
        """画面外的悬赏目标是否也这样贴边，还没有实机画面；这里只核对若是这样会怎么处理。"""
        cx, cy, rim = mv.MAP_AT
        x, y = mv.RING[0]+mv.RING[2], mv.RING[1]
        small = cx+rim*sin(radians(120)), cy-rim*cos(radians(120)), mv.STAR_MAP/mv.STAR
        found = mv.find_marker(scene(badges=[(x, y), small]), kind=mv.BOUNTY)
        self.assertTrue(found.edge and not found.rough)
        self.assertAlmostEqual(found.bearing, 120, delta=1.5)
        alone = mv.find_marker(scene(badges=[(x, y)]), Reader(()), kind=mv.BOUNTY)
        self.assertTrue(alone.edge and alone.rough)
        self.assertEqual((round(alone.bearing), alone.metres), (90, None))


def on_map(angle, far):
    """小地图上相对正前方 angle 度、离中心 far 像素的巡逻点图标。"""
    cx, cy, _ = mv.MAP_AT
    return cx+far*sin(radians(angle)), cy-far*cos(radians(angle)), mv.BORDER_MAP


class PatrolTest(unittest.TestCase):
    """路上跟着正在追踪的高危人员巡逻点走。"""

    def find(self, frame, *words):
        return mv.find_marker(frame, Reader(*words) if words else None, kind=mv.PATROL)

    def test_near_point_is_measured_on_the_minimap_alone(self):
        for size in SIZES:
            for angle, far in ((0, 34), (75, 45), (-150, 50)):
                with self.subTest(size=size, angle=angle):
                    found = self.find(scene(patrols=[on_map(angle, far)], size=size))
                    self.assertAlmostEqual(found.bearing, angle, delta=2)
                    self.assertAlmostEqual(found.metres, far*mv.MAP_METRES, delta=1)
                    self.assertFalse(found.edge or found.rough)

    def test_far_point_reads_its_distance_under_the_mark_in_the_scene(self):
        for size in SIZES:
            with self.subTest(size=size):
                frame = scene(patrols=[on_map(20, 67), (1315, 420, mv.BORDER)], size=size)
                found = self.find(frame, ('195m',))
                self.assertAlmostEqual(found.bearing, 20, delta=2)
                self.assertEqual(found.metres, 195)

    def test_far_point_behind_the_back_has_only_a_direction(self):
        for size in SIZES:
            with self.subTest(size=size):
                found = self.find(scene(patrols=[on_map(130, 67)], size=size), ())
                self.assertAlmostEqual(found.bearing, 130, delta=2)
                self.assertIsNone(found.metres)

    def test_the_mark_in_the_scene_tells_the_tracked_one_from_another_on_the_minimap(self):
        """路过别的巡逻点时，小地图上同时有两个同样的图标。"""
        cx, cy, rx, ry = mv.RING
        for size in SIZES:
            for target, other, at in ((25, -100, (1415, 420)), (-140, 60, (cx-rx*sin(radians(55)), cy+ry*cos(radians(55))))):
                with self.subTest(size=size, target=target):
                    frame = scene(patrols=[on_map(target, 67), on_map(other, 40), (*at, mv.BORDER)], size=size)
                    self.assertAlmostEqual(self.find(frame, ()).bearing, target, delta=2)
        self.assertIsNone(self.find(scene(patrols=[on_map(25, 67), on_map(-100, 40)])))

    def test_other_marks_are_not_patrol_points(self):
        for name, frame in {
                '任务': dict(markers=[(960, 300, CREAM, 'house')], maps=[(30, CREAM, 'house')]),
                '支线': dict(markers=[(960, 300, CYAN, 'gem')], maps=[(30, CYAN, 'gem')]),
                '未接取': dict(markers=[(960, 300, CREAM, 'ask')], maps=[(-60, CREAM, 'ask')]),
                '悬赏': dict(badges=[(876, 551)]), '没有': {}}.items():
            for size in SIZES:
                with self.subTest(name, size=size):
                    self.assertIsNone(self.find(scene(size=size, **frame)))
        self.assertIsNone(mv.find_marker(scene(patrols=[on_map(30, 40)])))
        self.assertIsNone(mv.find_marker(scene(patrols=[on_map(30, 40)]), kind=mv.BOUNTY))


class StillnessTest(unittest.TestCase):
    def test_same_view_is_still_and_a_moved_view_is_not(self):
        still, view = mv.Stillness(), scene()
        self.assertFalse(still(view))                       # 第一张没有可比的
        self.assertTrue(still(view.copy()))
        self.assertFalse(still(np.roll(view, 12, axis=1)))
        self.assertTrue(still(np.roll(view, 12, axis=1)))

    def test_own_running_and_passers_by_do_not_hide_a_standstill(self):
        still, view = mv.Stillness(), scene()
        still(view)
        busy = view.copy()
        busy[300:1000, 560:820] = 40                        # 角色原地跑步
        busy[420:560, 1200:1290] = 200                      # 路人
        noise = np.random.default_rng(2).normal(0, 6, busy.shape)
        self.assertTrue(still(np.clip(busy+noise, 0, 255).astype(np.uint8)))

    def test_blank_picture_proves_nothing(self):
        still, dark = mv.Stillness(), np.full((1080, 1920, 3), 6, np.uint8)
        self.assertFalse(still(dark) or still(dark.copy()))


class EyesTest(unittest.TestCase):
    def test_pictures_become_sights(self):
        shown = [scene(badges=[(876, 551)]), scene(badges=[(876, 551)]), scene()]
        clock = iter((10., 10.4, 10.8))
        eyes = Eyes(lambda: shown[eyes.count], Reader(('12m',), ()), mv.BOUNTY, clock=lambda: next(clock))
        first, second, third = eyes(), eyes(), eyes()
        self.assertEqual((first.t, first.frame, first.metres, first.still), (10., 1, 12, False))
        self.assertAlmostEqual(first.bearing, -4.9, delta=.3)
        self.assertIs(first.picture, shown[0])
        self.assertEqual((second.frame, second.metres, second.still), (2, None, True))
        self.assertEqual((third.frame, third.bearing, third.metres), (3, None, None))

    def test_capture_failure_is_not_swallowed(self):
        def capture():
            raise RuntimeError('重复画面对象，停止读取。')
        with self.assertRaisesRegex(RuntimeError, '重复画面'):
            Eyes(capture, None)()


if __name__ == '__main__':
    unittest.main()
