"""小地图定位、状态规则和离线评估（#188）。地图和小地图都由代码画出，数字不代表游戏内效果。"""
import contextlib
import csv
import io
import json
from math import hypot
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules.exploration import locate
from src.daily_flow.modules.exploration.geo import angle_diff
from src.daily_flow.modules.exploration.locate import (GROUND, REASONS, Fix, Match, Matcher, MinimapSpec, Rules,
                                                       Tracker, verdict)
from src.daily_flow.modules.exploration.replay import Look, Sample, evaluate, render, scenario, synthetic_map
from tests.test_explore_map import write_pack
from tools import explore_replay

FIXED = MinimapSpec(1.5, 50, 6, False)
TURNING = MinimapSpec(1.5, 50, 6, True)
PLACES = ((400, 300), (256, 384), (640.4, 511.7), (850, 200), (120, 640))


class MatcherTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ground = synthetic_map(1)
        cls.fixed = Matcher(cls.ground, FIXED)

    def near(self, match, place, limit=1.0):
        self.assertEqual(match.reason, 'ok')
        self.assertLess(hypot(match.position[0] - place[0], match.position[1] - place[1]), limit)

    def test_fixed_map_global_search(self):
        rng = np.random.default_rng(3)
        for place in PLACES:
            with self.subTest(place):
                match = self.fixed.locate(render(self.ground, FIXED, (*place, 0), rng=rng))
                self.near(match, place)
                self.assertEqual(match.rotation, 0)
                self.assertGreater(match.confidence, 0.4)

    def test_turning_map_gives_position_and_rotation(self):
        matcher, rng = Matcher(self.ground, TURNING), np.random.default_rng(4)
        for place, turn in zip(PLACES, (0, 47, 133.3, 260, 359)):
            with self.subTest(turn=turn):
                match = matcher.locate(render(self.ground, TURNING, (*place, turn), rng=rng))
                self.near(match, place)
                self.assertLess(angle_diff(match.rotation, turn), 1.5)

    def test_color_crop_and_inputs_are_not_modified(self):
        crop = render(self.ground, FIXED, (400, 300, 0))
        color = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
        before = color.copy(), self.ground.copy()
        self.near(self.fixed.locate(color), (400, 300))
        self.assertTrue((color == before[0]).all() and (self.ground == before[1]).all())

    def test_black_flat_menu_and_cover_are_not_accepted(self):
        crop = render(self.ground, FIXED, (400, 300, 0))
        self.assertEqual(self.fixed.locate(np.zeros_like(crop)).reason, 'flat')
        self.assertEqual(self.fixed.locate(np.full_like(crop, 130)).reason, 'flat')
        rng = np.random.default_rng(5)
        for _ in range(6):
            page = cv2.resize(rng.integers(0, 255, (9, 9), np.uint8), crop.shape, interpolation=cv2.INTER_NEAREST)
            self.assertEqual(self.fixed.locate(page).reason, 'no_match')
        for side in range(4):
            covered = np.rot90(crop, side).copy()
            covered[:, :int(crop.shape[1] * .42)] = 90
            covered = np.rot90(covered, -side).copy()
            self.assertIn(self.fixed.locate(covered).reason, ('covered', 'ambiguous', 'no_match'))

    def test_small_cover_with_high_score_is_still_reported(self):
        # 只盖住两个扇区时整体分数仍过线，靠扇区核对拦下。
        crop = render(self.ground, FIXED, (400, 300, 0), Look(noise=0, icons=0))
        half = crop.shape[0] // 2
        crop[:half, half:] = 110
        match = self.fixed.locate(crop)
        self.assertGreater(match.score, Rules().score_min)
        self.assertEqual(match.reason, 'covered')

    def test_lookalike_streets_are_ambiguous(self):
        ground = self.ground.copy()
        ground[500:700, 700:900] = ground[200:400, 300:500]
        matcher = Matcher(ground, FIXED)
        for place in ((400, 300), (800, 600)):
            self.assertEqual(matcher.locate(render(ground, FIXED, (*place, 0))).reason, 'ambiguous')
        self.near(matcher.locate(render(ground, FIXED, (640, 200, 0))), (640, 200))

    def test_quick_first_pass_agrees_with_the_full_search(self):
        # 全图先在更小的地图上初筛；结论须与逐个方向搜完整个粗级别相同，包括相似街区。
        alike = self.ground.copy()
        alike[450:680, 650:880] = np.rot90(alike[185:415, 285:515])
        rng = np.random.default_rng(10)
        reasons = set()
        for ground, spec, places in ((self.ground, TURNING, PLACES), (alike, TURNING, ((400, 300), (765, 565), (640, 200))),
                                     (street(80), FIXED, ((420, 300), (900, 500)))):
            quick, full = Matcher(ground, spec), Matcher(ground, spec)
            self.assertGreater(quick.scout, quick.coarse)
            full.scout = full.coarse
            for place in places:
                crop = render(ground, spec, (*place, 75.0 if spec.rotates else 0.0), rng=rng)
                peaks = quick._coarse(crop.astype(np.float32), None, None)
                best = full._coarse(crop.astype(np.float32), None, None)[0]
                self.assertAlmostEqual(peaks[0][0], best[0], delta=.001)
                a, b = quick.locate(crop), full.locate(crop)
                self.assertEqual(a.reason, b.reason)
                self.assertAlmostEqual(a.score, b.score, delta=.02)
                self.assertAlmostEqual(a.runner_up, b.runner_up, delta=.05)
                if a.ok:  # 分不清时，几处一样好，选中哪一处都可以
                    self.assertLess(hypot(a.position[0] - b.position[0], a.position[1] - b.position[1]), 1)
                reasons.add(a.reason)
        self.assertEqual(reasons, {'ok', 'ambiguous'})

    def test_first_pass_keeps_enough_candidates(self):
        # 18 处缩小后几乎一样、细看不同的街区，排在真正的相似街区前面。候选留得太少就会漏掉它，误以为只有一处。
        rng = np.random.default_rng(3)
        ground = synthetic_map(3, 1200, 900).astype(np.float32)
        grain = cv2.GaussianBlur(rng.normal(0, 1, (170, 170)), (0, 0), 1.6)
        block = np.clip(ground[100:270, 100:270] * .7 + 30 + 35 * grain / grain.std(), 0, 255)
        wave = cv2.resize(rng.uniform(-35, 35, (4, 4)), (170, 170), interpolation=cv2.INTER_CUBIC)
        places = [(x, y) for y in (100, 300, 500, 700) for x in (100, 300, 500, 700, 900)]
        for x, y in places:
            ground[y:y + 170, x:x + 170] = cv2.GaussianBlur(block, (0, 0), 6) + rng.normal(0, 1, block.shape)
        ground[100:270, 100:270], ground[700:870, 900:1070] = block, block + wave
        ground = np.clip(ground, 0, 255).astype(np.uint8)
        matcher = Matcher(ground, FIXED)
        crop = render(ground, FIXED, (185, 185, 0), Look(noise=1, icons=0, blur=.3))
        self.assertEqual(matcher.locate(crop).reason, 'ambiguous')
        with patch.object(locate, 'SCOUTED', 16):  # 说明这个例子确实有难度
            self.assertTrue(matcher.locate(crop).ok)

    def test_places_near_every_border_are_seen_by_the_first_pass(self):
        # 小地图范围越大，初筛的格子越大。贴边的位置和地图中间的相似街区须同时被看到。
        for scale, outer in ((4, 60), (2, 40)):
            spec = MinimapSpec(scale, outer, 6, False)
            radius = scale * outer
            width, height = 6 * radius + 71, 5 * radius + 47
            for side in range(4):
                for inside in (4, 9):
                    ground = synthetic_map(20 + side, width, height)
                    r = radius + inside
                    u, v = ((r, height // 2), (width - r, height // 2), (width // 2, r), (width // 2, height - r))[side]
                    x, y = (width // 2, height // 2) if side < 2 else (width // 2 + 2 * r + 4, height // 2)
                    ground[y - r:y + r, x - r:x + r] = ground[v - r:v + r, u - r:u + r]
                    quick, full = Matcher(ground, spec), Matcher(ground, spec)
                    self.assertGreater(quick.scout, quick.coarse)
                    full.scout = full.coarse
                    for place in ((u, v, 0), (x, y, 0)):
                        crop = render(ground, spec, place, Look(icons=2), np.random.default_rng(side))
                        with self.subTest(radius=radius, side=side, inside=inside, place=place):
                            a = quick.locate(crop)
                            self.assertFalse(a.ok)
                            self.assertEqual(a.reason, full.locate(crop).reason)
                            seen = [p[1] for p in quick._coarse(crop.astype(np.float32), None, None)]
                            for at in ((u, v), (x, y)):
                                self.assertLess(min(hypot(p[0] - at[0], p[1] - at[1]) for p in seen), 2 * quick.coarse)

    def test_rival_whose_first_pass_peak_is_past_the_border(self):
        # 玩家贴近边缘、圆形区域伸出地图几个像素，地图内另有八成相似的街区。初筛的最高点落在延长部分，
        # 仍须细查到边缘那一处；漏掉它就会把另一处当成唯一位置。
        for seed, outer, width, height, past, rival, u, v in (
                (5001, 36, 239, 201, 4, (82, 122), 207, 100), (1291, 36, 228, 239, 5, (131, 43), 114, 208),
                (4310, 45, 306, 285, 5, (76, 124), 40, 245), (4735, 36, 208, 215, 5, (75, 171), 177, 184)):
            ground, r = synthetic_map(seed, width, height), outer + past + 2

            def wide():
                return cv2.copyMakeBorder(ground, r, r, r, r, cv2.BORDER_REFLECT)
            x, y = rival
            near = wide()[v:v + 2 * r, u:u + 2 * r].astype(np.float32)
            ground[y - r:y + r, x - r:x + r] = near * .8 + ground[y - r:y + r, x - r:x + r] * .2
            for turn in range(4):  # 旋转整张地图，四边四角都查到
                spec = MinimapSpec(1, outer, 4, False)
                crop = render(wide(), spec, (u + r, v + r, 0), Look(icons=0, noise=3), np.random.default_rng(seed))
                quick = Matcher(np.rot90(ground, turn).copy(), spec)
                with self.subTest(seed=seed, turn=turn):
                    self.assertGreater(quick.scout, quick.coarse)
                    self.assertIn(quick.locate(np.rot90(crop, turn).copy()).reason, ('ambiguous', 'edge'))

    def test_first_pass_candidate_in_the_extension_is_moved_to_the_border(self):
        # 初筛的格子落在延长部分最外一格时，离可用范围超过细查半径。四边都要移回来，否则这个候选会丢掉。
        spec = MinimapSpec(1, 65, 6, False)  # 这个大小时，差距连取整都补不上
        matcher = Matcher(self.ground, spec)
        height, width = self.ground.shape
        edge = matcher.masks[matcher.coarse].shape[0] / 2 * matcher.coarse
        outmost = matcher.masks[matcher.scout].shape[0] / 2 * matcher.scout - matcher.margin
        self.assertGreater(edge - outmost, matcher.scout + matcher.coarse)
        real = matcher._peaks
        for spot, border in (((outmost, 300), (edge, 300)), ((width - outmost, 300), (width - edge, 300)),
                             ((500, outmost), (500, edge)), ((500, height - outmost), (500, height - edge)),
                             ((outmost, outmost), (edge, edge))):
            first = [[(.9, (spot[0] + matcher.margin, spot[1] + matcher.margin), 0.0)]]

            def peaks(*args, **kw):
                return first.pop() if first else real(*args, **kw)
            crop = render(self.ground, spec, (*border, 0)).astype(np.float32)
            with self.subTest(border=border), patch.object(matcher, '_peaks', peaks):
                (_, found, _), = matcher._coarse(crop, None, None)
                self.assertLess(hypot(found[0] - border[0], found[1] - border[1]), 3)

    def test_low_contrast_place_is_not_dropped_by_the_first_pass(self):
        # 真实位置在大地图上对比度很低，初筛里排名靠后；丢掉它就会把另一处当成唯一位置。
        spec, r = MinimapSpec(1, 80, 6, False), 86
        ground = synthetic_map(102, 640, 480).astype(np.float32)
        block = ground[240 - r:240 + r, 160 - r:160 + r].copy()
        ground[240 - r:240 + r, 160 - r:160 + r] = 125 + (block - 125) * .071
        ground[240 - r:240 + r, 480 - r:480 + r] = block * .93 + ground[240 - r:240 + r, 480 - r:480 + r] * .07
        ground = np.clip(ground, 0, 255).astype(np.uint8)
        crop = render(ground, spec, (160.5, 240.5, 0), Look(gain=2, bias=-20, noise=2, icons=0),
                      np.random.default_rng(102))
        self.assertEqual(Matcher(ground, spec).locate(crop).reason, 'ambiguous')

    def test_player_at_the_border_is_not_taken_for_a_similar_place(self):
        # 圆形区域伸出地图，真实位置不能给出；地图内另有一处很像。原来会确认那一处。
        def scene(spec, u, v, seed, outside):
            ground, r = synthetic_map(seed, 620, 500), 78
            ground[:, :170 if u > 310 else 0] = 90  # 部分边缘是水面，比较时会跳过
            ground[:170 if v > 250 else 0] = 90
            wide = cv2.copyMakeBorder(ground, 160, 160, 160, 160, outside, value=70)
            here = wide[v + 160 - r:v + 160 + r, u + 160 - r:u + 160 + r].astype(np.float32)
            x, y = (400, 340) if u < 310 and v < 250 or v == 0 else (190, 160)
            ground[y - r:y + r, x - r:x + r] = here * .85 + ground[y - r:y + r, x - r:x + r] * .15
            wide[160:660, 160:780] = ground
            return ground, render(wide, spec, (u + 160, v + 160, 70.0 if spec.rotates else 0.0),
                                  Look(icons=2, noise=4), np.random.default_rng(seed)), (x, y)
        places = ((45, 230), (575, 260), (300, 40), (330, 465), (50, 50), (580, 455), (0, 240), (630, 270), (300, -14), (300, -28), (50, 300))
        for spec in (FIXED, TURNING):
            for i, (u, v) in enumerate(places):
                ground, crop, rival = scene(spec, u, v, 30 + i, (cv2.BORDER_REFLECT, cv2.BORDER_CONSTANT)[i % 2 if i < 7 else 0])
                matcher = Matcher(ground, spec)
                with self.subTest(rotates=spec.rotates, place=(u, v)):
                    with patch.object(matcher, '_border_rival', return_value=False):
                        self.near(matcher.locate(crop), rival, 3)  # 没有这条规则时会误认
                    match = matcher.locate(crop)
                    self.assertEqual((match.reason, match.rotation is None), ('ambiguous', spec.rotates))
                    if (u, v) == (50, 300):  # 已锁定在相似的那一处、只查附近时同样要发现
                        with patch.object(matcher, '_border_rival', return_value=False):
                            self.near(matcher.locate(crop, rival, 20), rival, 3)
                        self.assertEqual(matcher.locate(crop, rival, 20).reason, 'ambiguous')

    def test_border_rival_limits(self):
        # 初筛、粗比、细比的分数与同一块画面在接受位置上的分数，决定是否算相似。
        matcher, spot = Matcher(self.ground, FIXED), (30.0, 300.0)
        for scout, coarse, fine, same, rival in ((.5, .5, .72, .7, True), (.5, .5, .66, .7, True), (.5, .5, .64, .7, False),
                                                 (.36, .5, .7, .6, True), (.34, .5, .7, .6, False), (.5, .46, .7, .6, True),
                                                 (.5, .44, .7, .6, False), (.9, .71, .9, .9, True), (.9, .69, .9, .9, False)):
            with self.subTest(scout=scout, coarse=coarse, fine=fine, same=same), \
                    patch.object(matcher, '_partial', side_effect=[[(v, spot, 0.0)] for v in (scout, coarse, fine)]), \
                    patch.object(matcher, '_same_part', return_value=same):
                self.assertIs(matcher._border_rival(None, (400, 300), 0.0, None, None), rival)

    def test_ordinary_places_near_the_border_are_still_found(self):
        rng = np.random.default_rng(12)
        for spec in (FIXED, TURNING):
            matcher = Matcher(self.ground, spec)
            for place in ((82, 300), (940, 420), (500, 84), (610, 684), (84, 86), (512, 384)):
                with self.subTest(rotates=spec.rotates, place=place):
                    crop = render(self.ground, spec, (*place, 200.0 if spec.rotates else 0.0), rng=rng)
                    self.near(matcher.locate(crop), place)

    def test_border_comparison_uses_the_same_part_of_the_picture(self):
        # 画面左半来自 (400, 300)，右半是别处。边缘位置只露出左半（或转过来后的左半）时，只拿左半比较。
        crop = render(self.ground, TURNING, (400, 300, 0), Look(noise=0, icons=0)).astype(np.float32)
        other = render(self.ground, TURNING, (700, 500, 0), Look(noise=0, icons=0)).astype(np.float32)
        middle = crop.shape[1] // 2
        crop[:, middle:] = other[:, middle:]
        matcher = Matcher(self.ground, TURNING)
        # 圆心在右边界、朝向 0：地图内是左半。朝向 90：画面左方对应地图上方，圆心在下边界时地图内是左半。
        for spot, turn in (((1024.0, 300.0), 0.0), ((400.0, 768.0), 90.0), ((0.0, 300.0), 180.0), ((400.0, 0.0), 270.0)):
            self.assertGreater(matcher._same_part(crop, (400, 300), 0.0, spot, turn), .95, (spot, turn))
        for spot, turn in (((0.0, 300.0), 0.0), ((400.0, 0.0), 90.0)):
            self.assertLess(matcher._same_part(crop, (400, 300), 0.0, spot, turn), .4, (spot, turn))

    def test_minimap_covering_almost_the_whole_map(self):
        for size, scale, outer in ((256, 1, 124), (300, 4, 36)):
            ground, spec = synthetic_map(3, size, size), MinimapSpec(scale, outer, 5, False)
            place = size / 2 + .3, size / 2 - .4
            self.near(Matcher(ground, spec).locate(render(ground, spec, (*place, 0))), place, 2)

    def test_extended_border_never_becomes_a_position(self):
        # 初筛把地图四周延长了；即使画面正好像延长出来的部分，候选和结果也只能落在原地图的可用范围内。
        ground = synthetic_map(2, 700, 600)
        wide = cv2.copyMakeBorder(ground, 200, 200, 200, 200, cv2.BORDER_REPLICATE)
        for spec in (MinimapSpec(2, 60, 6, False), MinimapSpec(2, 60, 6, True)):
            matcher = Matcher(ground, spec)
            limit = matcher.radius - 1
            for u, v in ((60, 300), (110, 300), (650, 300), (592, 300), (350, 60), (350, 108), (350, 540), (590, 490)):
                crop = render(wide, spec, (u + 200, v + 200, 0))
                for _, (x, y), _ in matcher._coarse(crop.astype(np.float32), None, None):
                    self.assertTrue(limit <= x <= 700 - limit and limit <= y <= 600 - limit, (u, v, x, y))
                self.assertFalse(matcher.locate(crop).ok, (u, v))

    def test_first_pass_keeps_one_candidate_per_place(self):
        # 初筛的相邻候选细查后常落到同一处；只留一个，否则会挤掉相似街区的名额。
        real, calls = self.fixed._peaks, []

        def peaks(*args, **kw):
            calls.append(args)
            return [(.9, (404.0, 300.0), 0.0), (.8, (396.0, 300.0), 0.0)] if len(calls) == 1 else real(*args, **kw)
        crop = render(self.ground, FIXED, (400, 300, 0)).astype(np.float32)
        with patch.object(self.fixed, '_peaks', peaks):
            found = self.fixed._coarse(crop, None, None)
        self.assertEqual((len(calls), len(found)), (3, 1))

    def test_position_that_can_slide_along_a_road_is_ambiguous(self):
        ground = self.ground.copy()
        rows = np.random.default_rng(6).integers(40, 220, 300, np.uint8)
        ground[200:500, 200:800] = cv2.GaussianBlur(rows[:, None].repeat(600, 1), (0, 0), 1.5)
        crop = render(ground, FIXED, (500, 350, 0), Look(noise=3, icons=0))
        matcher = Matcher(ground, FIXED)
        self.assertEqual(matcher.locate(crop).reason, 'ambiguous')

    def test_local_search_notices_a_weakly_marked_road(self):
        # 路上只有很淡的纹理：最高点是对的，但沿路滑动分数几乎不变。跟踪范围小于 exclusion 时也要发现。
        ground, rng = self.ground.copy(), np.random.default_rng(6)
        rows = rng.integers(40, 220, 300).astype(np.float32)[:, None].repeat(600, 1)
        road = cv2.GaussianBlur(rows + rng.normal(0, 30, rows.shape).astype(np.float32), (0, 0), 1.5)
        ground[200:500, 200:800] = np.clip(road, 0, 255)
        matcher = Matcher(ground, FIXED)
        match = matcher.locate(render(ground, FIXED, (500, 350, 0), Look(noise=1, icons=0)), (500, 350), 12)
        self.assertLess(abs(match.position[0] - 500), 2)
        self.assertEqual(match.reason, 'ambiguous')

    def test_texture_in_only_part_of_the_view_is_not_enough(self):
        ground = self.ground.copy()
        ground[200:400, 300:500] = 100
        ground[225:300, 400:475] = self.ground[225:300, 400:475]  # 只有右上角有内容
        match = Matcher(ground, FIXED).locate(render(ground, FIXED, (400, 300, 0), Look(noise=2, icons=0)))
        self.assertGreater(match.score, Rules().score_min)
        self.assertEqual((match.agree, match.reason), (1, 'ambiguous'))

    def test_round_plaza_has_position_but_no_direction(self):
        ground = self.ground.copy()
        yy, xx = np.mgrid[-100:100, -100:100]
        ground[250:450, 400:600] = (128 + 80 * np.sin(np.hypot(xx + .5, yy + .5) / 5)).astype(np.uint8)
        match = Matcher(ground, TURNING).locate(render(ground, TURNING, (500, 350, 70), Look(noise=2, icons=0)))
        self.near(match, (500, 350), 2)
        self.assertIsNone(match.rotation)

    def test_map_border_is_not_clamped_to_a_wrong_position(self):
        # 圆形区域伸出地图几个像素时，最相似的可选位置停在边界上。
        ground = synthetic_map(2)
        padded = cv2.copyMakeBorder(ground, 60, 60, 60, 60, cv2.BORDER_REFLECT)
        matcher = Matcher(ground, FIXED)
        for u in (70, 72, 74):
            match = matcher.locate(render(padded, FIXED, (u + 60, 360, 0)))
            self.assertNotEqual(match.reason, 'ok')
        self.near(matcher.locate(render(padded, FIXED, (80 + 60, 300 + 60, 0))), (80, 300))

    def test_wrong_scale_or_rotation_setting_never_confirms_a_wrong_place(self):
        for spec in (MinimapSpec(1.95, 50, 6, False), MinimapSpec(1.0, 50, 6, False), TURNING):
            for place in PLACES[:4]:
                match = self.fixed.locate(render(self.ground, spec, (*place, 120)))
                self.assertNotEqual(match.reason, 'ok')

    def test_local_search_stays_inside_its_radius(self):
        crop = render(self.ground, FIXED, (400, 300, 0))
        self.near(self.fixed.locate(crop, (404, 298), 12), (400, 300))
        self.assertFalse(self.fixed.locate(crop, (400, 420), 12).ok)
        self.assertFalse(self.fixed.locate(crop, (412, 300), 8).ok)

    def test_parameters_have_no_defaults_and_are_checked(self):
        with self.assertRaises(TypeError):
            MinimapSpec()
        for args in ((0, 50, 6, False), (1, 50, 60, False), (float('nan'), 50, 6, False), (1, 50, 6, 1),
                     (1, 50, 6, True, 'north'), (1, 50, 6, False, 'camera')):
            with self.subTest(args), self.assertRaises(ValueError):
                MinimapSpec(*args)
        with self.assertRaises(ValueError):
            Rules(confirm_frames=1)
        with self.assertRaises(ValueError):
            Matcher(self.ground, MinimapSpec(1, 15, 2, False))
        with self.assertRaises(ValueError):
            Matcher(self.ground, MinimapSpec(20, 50, 2, False))
        with self.assertRaises(ValueError):
            Matcher(self.ground.astype(np.float32), FIXED)


def frame():
    return np.zeros((101, 101), np.uint8)


class ThresholdTest(unittest.TestCase):
    """默认阈值的边界。放宽任何一项都须先有录像依据，再改这里。"""

    def test_single_frame_verdict(self):
        good = dict(score=.9, runner_up=.5, used=6, agree=.86)
        cases = [({}, 'ok'), ({'score': .601, 'runner_up': 0}, 'ok'), ({'score': .599, 'runner_up': -1}, 'no_match'),
                 ({'used': 5}, 'ambiguous'), ({'agree': .84}, 'covered'),
                 ({'score': .99, 'runner_up': .885}, 'ok'), ({'score': .99, 'runner_up': .895}, 'ambiguous'),
                 ({'runner_up': .74}, 'ok'), ({'runner_up': .76}, 'ambiguous')]
        for change, reason in cases:
            with self.subTest(change):
                self.assertEqual(verdict(Rules(), **{**good, **change}), reason)

    def test_weakly_similar_sector_does_not_count_as_matching(self):
        # 右下一个扇区换成与地图相关系数约 0.25 的内容。
        ground = synthetic_map(1)
        crop = render(ground, FIXED, (400, 300, 0), Look(noise=0, icons=0)).astype(np.float32)
        yy, xx = np.mgrid[:crop.shape[0], :crop.shape[1]] - crop.shape[0] // 2
        part = (yy > 0) & (xx > yy) & (np.hypot(xx, yy) <= FIXED.outer)
        other = cv2.GaussianBlur(np.random.default_rng(3).normal(0, 1, crop.shape), (0, 0), 2)[part]
        own = crop[part] - crop[part].mean()
        other -= other.mean() + own * (other @ own) / (own @ own)
        crop[part] = 120 + 25 * (.25 * own / own.std() + .97 * other / other.std())
        crop = np.clip(crop, 0, 255)
        self.assertEqual(Matcher(ground, FIXED)._sectors(crop, (400, 300), 0), (8, 7 / 8))
        self.assertEqual(Matcher(ground, FIXED, Rules(sector_score=.15))._sectors(crop, (400, 300), 0), (8, 1))

    def test_direction_needs_a_clear_lead(self):
        ground = synthetic_map(1)
        matcher, crop = Matcher(ground, TURNING), render(ground, TURNING, (400, 300, 47))
        for gap, known in ((.081, True), (.079, False)):
            with patch.object(matcher, '_rotation_gap', return_value=gap):
                match = matcher.locate(crop)
            self.assertEqual((match.ok, match.rotation is not None), (True, known))

    def test_place_repeated_a_few_pixels_away_counts_as_another_place(self):
        ground = synthetic_map(1)
        for x in range(350, 500):  # 在 24 像素外重复，更远处不再完全相同
            ground[200:400, x] = ground[200:400, x - 24]
        matcher = Matcher(ground, FIXED)
        crop = render(ground, FIXED, (401, 300, 0), Look(noise=2, icons=0))
        self.assertEqual(matcher.locate(crop).reason, 'ambiguous')
        # 粗搜索只给出一个候选时，仍须在它周围的细级别上发现另一处。
        with patch.object(matcher, '_coarse', return_value=[(.9, (401.0, 300.0), 0.0)]):
            self.assertEqual(matcher.locate(crop).reason, 'ambiguous')

    def test_flat_ground_has_no_score(self):
        matcher = Matcher(synthetic_map(1), FIXED)
        mask = matcher.masks[matcher.fine]
        faint = np.random.default_rng(1).normal(0, 1, (200, 200)).astype(np.float32)
        self.assertTrue(np.isinf(matcher._spread(faint, mask)).all())
        self.assertTrue(np.isfinite(matcher._spread(faint * 8, mask)).all())


class Scripted:
    """按剧本返回匹配结果，并记录每次搜索范围。用于单独核对状态规则。"""

    def __init__(self, spec=FIXED, rules=Rules()):
        self.spec, self.rules, self.script, self.calls = spec, rules, [], []

    def locate(self, crop, near=None, radius=None):
        self.calls.append((near, radius))
        return self.script.pop(0)


def hit(u, v=0.0, turn=10.0):
    return Match('ok', (float(u), float(v)), turn, .9, .3, 1.0)


MISS = Match('no_match', (5.0, 5.0), None, .3)


class TrackerTest(unittest.TestCase):
    def setUp(self):
        self.matcher = Scripted()
        self.tracker = Tracker(self.matcher)
        self.now = 0.0

    def see(self, *script, dt=.1, floor=GROUND):
        self.matcher.script[:] = script
        self.now += dt
        fix = self.tracker.observe(frame(), self.now, floor)
        self.assertEqual(self.matcher.script, [])
        self.assertIn(fix.reason, REASONS)
        if not fix.confirmed:
            self.assertEqual((fix.position, fix.map_rotation, fix.camera_heading, fix.character_heading), (None,) * 4)
        return fix

    def lock(self, u=0.0):
        fixes = [self.see(hit(u)) for _ in range(3)]
        self.assertEqual([f.confirmed for f in fixes], [False, False, True])
        return fixes[-1]

    def test_needs_three_new_frames_each_searched_globally(self):
        fix = self.lock()
        self.assertEqual(self.matcher.calls, [(None, None)] * 3)
        self.assertTrue(self.tracker.is_current(fix, self.now))
        self.assertEqual(self.see(hit(1)).position, (1, 0))
        near, radius = self.matcher.calls[-1]
        self.assertEqual(near, (0, 0))
        self.assertAlmostEqual(radius, 6 + 60 * .1)

    def test_repeated_frames_are_not_evidence_and_change_nothing(self):
        first, other = frame(), frame()
        self.matcher.script[:] = [hit(0)]
        self.tracker.observe(first, 1.0, GROUND)
        for crop, stamp in ((first, 1.1), (first[:], 1.2), (other, 1.0), (other, .5)):
            fix = self.tracker.observe(crop, stamp, GROUND)
            self.assertEqual((fix.confirmed, fix.reason), (False, 'stale'))
        self.assertEqual(len(self.matcher.calls), 1)
        self.now = 1.0
        self.assertFalse(self.see(hit(0)).confirmed)
        fix = self.see(hit(0))
        self.assertTrue(fix.confirmed)
        self.assertEqual(self.tracker.observe(first, self.now, GROUND).reason, 'stale')
        self.assertTrue(self.tracker.is_current(fix, self.now))

    def test_invalid_frame_voids_the_position_and_the_count(self):
        good = frame()
        cases = {'没有画面': (None, 0), '太小': (good[:60, :60].copy(), 0), '空': (np.zeros((0, 0), np.uint8), 0),
                 '单通道三维': (good[..., None].copy(), 0), '两通道': (np.zeros((101, 101, 2), np.uint8), 0),
                 '五通道': (np.zeros((101, 101, 5), np.uint8), 0),
                 '不是正方形': (np.zeros((101, 103), np.uint8), 0), '浮点': (np.zeros((101, 101)), 0),
                 '没有时间': (good, None), '时间非数': (good, float('nan')), '无效画面带旧时间': (None, -9)}
        for name, (crop, offset) in cases.items():
            for ready in (3, 2):
                with self.subTest(name, frames=ready):
                    self.setUp()
                    fixes = [self.see(hit(0)) for _ in range(ready)]
                    epoch, calls = self.tracker.epoch, len(self.matcher.calls)
                    stamp = self.now + .1 + offset if offset is not None and offset == offset else offset
                    fix = self.tracker.observe(crop, stamp, GROUND)
                    self.assertEqual((fix.confirmed, fix.reason, fix.position), (False, 'invalid', None))
                    self.assertEqual(len(self.matcher.calls), calls)
                    self.assertFalse(self.tracker.is_current(fixes[-1], self.now))
                    self.assertEqual(self.tracker.epoch, epoch + (ready == 3))
                    self.now += .1
                    self.lock()  # 须重新连续三帧

    def test_error_while_matching_voids_the_position(self):
        old = self.lock()
        with patch.object(self.matcher, 'locate', side_effect=cv2.error('坏了')), self.assertRaises(cv2.error):
            self.tracker.observe(frame(), self.now + .1, GROUND)
        self.assertFalse(self.tracker.is_current(old, self.now))
        self.now += .1
        self.lock()

    def test_whole_map_is_checked_after_a_pause_and_at_intervals(self):
        self.lock()  # 第三帧为全图核对
        self.assertTrue(self.see(hit(0), dt=.25).confirmed)
        self.assertNotEqual(self.matcher.calls[-1], (None, None))
        self.assertTrue(self.see(hit(0), dt=.26).confirmed)
        self.assertEqual(self.matcher.calls[-1], (None, None))
        for _ in range(9):
            self.assertTrue(self.see(hit(0)).confirmed)
            self.assertNotEqual(self.matcher.calls[-1], (None, None))
        self.see(hit(0), dt=.11)  # 距上次全图核对满 1 秒
        self.assertEqual(self.matcher.calls[-1], (None, None))

    def test_whole_map_check_can_void_the_position(self):
        for match, reason in ((Match('ambiguous', (0.0, 0.0), None, .9, .9), 'ambiguous'), (hit(40), 'jump')):
            with self.subTest(reason):
                old = self.lock()
                calls = len(self.matcher.calls)
                fix = self.see(match, dt=.3)  # 0.3 秒内上限为 24
                self.assertEqual((fix.confirmed, fix.reason), (False, reason))
                self.assertEqual(len(self.matcher.calls), calls + 1)  # 同一帧不重复全图搜索
                self.assertFalse(self.tracker.is_current(old, self.now))
                self.tracker.lose()

    def test_one_bad_frame_during_recovery_restarts_the_count(self):
        self.see(hit(0)), self.see(hit(0)), self.see(MISS)
        self.lock()

    def test_moving_too_far_between_candidates_restarts_the_count(self):
        self.see(hit(0)), self.see(hit(0))
        self.assertEqual(self.see(hit(13)).reason, 'jump')  # 0.1 秒内上限为 12
        self.assertFalse(self.see(hit(13)).confirmed)
        self.assertTrue(self.see(hit(24)).confirmed)

    def test_every_loss_voids_the_old_position(self):
        for reason in ('flat', 'no_match', 'covered', 'ambiguous', 'edge'):
            with self.subTest(reason):
                old, epoch, bad = self.lock(), self.tracker.epoch, Match(reason, (3.0, 3.0), None, .5)
                fix = self.see(bad, bad)
                self.assertEqual((fix.confirmed, fix.reason, fix.epoch), (False, reason, epoch + 1))
                self.assertFalse(self.tracker.is_current(old, old.stamp))
                self.assertFalse(self.tracker.locked)
                calls = len(self.matcher.calls)
                self.lock()  # 恢复须重新连续三帧，且不在旧位置附近搜索
                self.assertEqual(self.matcher.calls[calls:], [(None, None)] * 3)
                self.assertFalse(self.tracker.is_current(old, old.stamp))
                self.tracker.lose()

    def test_sudden_jump_needs_fresh_confirmation(self):
        old = self.lock()
        fix = self.see(MISS, hit(500))
        self.assertEqual((fix.confirmed, fix.reason, fix.candidate), (False, 'jump', (500, 0)))
        self.assertFalse(self.tracker.is_current(old, self.now))
        self.assertFalse(self.see(hit(500)).confirmed)
        self.assertEqual(self.see(hit(500)).position, (500, 0))

    def test_unknown_floor_is_never_located(self):
        old = self.lock()
        calls = len(self.matcher.calls)
        for floor in (None, 'unknown', 'indoor', 2, True, ''):
            self.assertEqual(self.see(floor=floor).reason, 'floor')
        self.assertEqual(len(self.matcher.calls), calls)
        self.assertFalse(self.tracker.is_current(old, old.stamp))
        self.lock()

    def test_unknown_floor_also_restarts_recovery(self):
        self.see(hit(0)), self.see(hit(0)), self.see(floor=None)
        self.lock()

    def test_long_gap_restarts(self):
        self.lock()
        self.now = 2.0  # 避开浮点误差
        self.tracker._stamp = 1.0
        self.assertTrue(self.see(hit(0), dt=0).confirmed)
        fix = self.see(hit(0), dt=1.002)
        self.assertEqual((fix.confirmed, fix.reason), (False, 'gap'))
        self.assertEqual(self.matcher.calls[-1], (None, None))
        self.see(hit(0))
        self.assertTrue(self.see(hit(0)).confirmed)

    def test_position_expires_and_only_the_latest_is_current(self):
        first = self.lock()
        self.assertTrue(self.tracker.is_current(first, first.stamp + .5))
        self.assertFalse(self.tracker.is_current(first, first.stamp + .501))
        self.assertFalse(self.tracker.is_current(first, first.stamp - .01))
        second = self.see(hit(1))
        self.assertFalse(self.tracker.is_current(first, self.now))
        self.assertTrue(self.tracker.is_current(second, self.now))
        for fake in (None, self.see(MISS, MISS), Fix(True, 'ok', self.now, self.tracker.epoch, (1, 0))):
            self.assertFalse(self.tracker.is_current(fake, self.now))

    def test_caller_can_void_the_position(self):
        old = self.lock()
        self.assertEqual(self.tracker.lose().reason, 'external')
        self.assertFalse(self.tracker.is_current(old, old.stamp))
        self.lock()

    def test_headings_stay_unknown_unless_the_meaning_is_given(self):
        for means, camera, character in (('unknown', None, None), ('camera', 10.0, None), ('character', None, 10.0)):
            self.matcher = Scripted(MinimapSpec(1.5, 50, 6, True, means))
            self.tracker = Tracker(self.matcher)
            fix = self.lock()
            self.assertEqual((fix.map_rotation, fix.camera_heading, fix.character_heading), (10.0, camera, character))
            fix = self.see(hit(0, turn=None))
            self.assertTrue(fix.confirmed)
            self.assertEqual((fix.map_rotation, fix.camera_heading, fix.character_heading), (None,) * 3)


def street(period, copies=6):
    """普通街区中有一段每隔 period 像素重复一次的街道，从 u=300 开始。"""
    ground = synthetic_map(1)
    for k in range(1, copies):
        x = 300 + period * k
        ground[200:400, x:x + period] = ground[200:400, 300:300 + period]
    return ground


class RepeatingStreetTest(unittest.TestCase):
    def test_moving_one_period_per_frame_is_never_confirmed_at_the_old_place(self):
        # 画面每帧都一样，只看附近会以为没有移动。
        for period in (60, 80, 100):
            ground = street(period)
            matcher = Matcher(ground, FIXED)
            for dt in (.1, .5, .9):
                with self.subTest(period=period, dt=dt):
                    rng, tracker, u, now = np.random.default_rng(9), Tracker(matcher), 240.0, 1.0
                    entered = 300 + 1.6 * period
                    while u < entered:
                        tracker.observe(render(ground, FIXED, (u, 300, 0), rng=rng), now, GROUND)
                        u, now = u + 5, now + .1
                    for _ in range(2):
                        u, now = u + period, now + dt
                        fix = tracker.observe(render(ground, FIXED, (u, 300, 0), rng=rng), now, GROUND)
                        self.assertFalse(fix.confirmed and abs(fix.position[0] - u) > 8, (u, fix))

    def test_local_search_reports_similar_places_beyond_the_possible_move(self):
        ground = street(100)
        crop = render(ground, FIXED, (500, 300, 0))
        matcher = Matcher(ground, FIXED)
        self.assertEqual(matcher.locate(crop, (500, 300), 12).reason, 'ambiguous')
        with self.assertRaises(ValueError):
            Rules(surround=20)


class ReplayTest(unittest.TestCase):
    def test_scenario_end_to_end(self):
        ground = synthetic_map(1)
        for spec in (FIXED, TURNING):
            with self.subTest(rotates=spec.rotates):
                result = evaluate(Tracker(Matcher(ground, spec)), scenario(ground, spec, (400, 300), (700, 500)))
                kinds = result['kinds']
                for kind in ('菜单', '遮挡', '黑屏', '楼层不明'):
                    self.assertEqual(kinds[kind]['confirmed'], 0, kind)
                self.assertEqual(result['wrong_fixes'], 0)
                self.assertEqual(kinds['突变后恢复']['reasons'], {'jump': 1, 'confirming': 1, 'ok': 8})
                # 首次定位和五次恢复各花 3 帧，其中 2 帧未确认。
                self.assertEqual((result['expected_frames'], result['valid_ratio']), (88, round(76 / 88, 4)))
                self.assertEqual(result['relock_seconds']['count'], 6)
                self.assertAlmostEqual(result['relock_seconds']['max'], .2)
                self.assertLess(result['position_error_px']['max'], 1.5)
                self.assertLess(result['rotation_error_deg']['max'], 1.5)

    def test_lookalike_sequence_never_confirms(self):
        ground = synthetic_map(1)
        ground[500:700, 700:900] = ground[200:400, 300:500]
        rng, tracker = np.random.default_rng(8), Tracker(Matcher(ground, FIXED))
        for i in range(8):
            fix = tracker.observe(render(ground, FIXED, (400, 300, 0), rng=rng), 1 + i / 10, GROUND)
            self.assertEqual((fix.confirmed, fix.reason), (False, 'ambiguous'))

    def test_metrics_count_wrong_and_unreferenced_fixes(self):
        fixes = [Fix(False, 'confirming', 1, 0), Fix(True, 'ok', 2, 0, (3.0, 4.0), 350.0),
                 Fix(True, 'ok', 3, 0, (9.0, 0.0), None), Fix(True, 'ok', 4, 0, (0.0, 0.0)),
                 Fix(True, 'ok', 5, 0, (0.0, 0.0)), Fix(False, 'no_match', 6, 0)]
        truths = [((0, 0, 10), True)] * 3 + [(None, True), (None, False), ((0, 0, None), True)]
        samples = [Sample(float(i + 1), None, 'x' if known else '无参考', truth, referenced=known)
                   for i, (truth, known) in enumerate(truths)]

        class Fake:
            def observe(self, crop, stamp, floor):
                return fixes[int(stamp) - 1]
        result = evaluate(Fake(), samples)
        self.assertEqual(result['wrong_fixes'], 2)  # 误差 9 超限，以及不应确认时确认
        self.assertEqual((result['expected_frames'], result['valid_ratio']), (4, .25))
        self.assertEqual(result['position_error_px'], {'count': 2, 'median': 7.0, 'p95': 8.8, 'max': 9.0})
        self.assertEqual(result['rotation_error_deg'], {'count': 1, 'median': 20.0, 'p95': 20.0, 'max': 20.0})
        self.assertEqual(result['relock_seconds'], {'count': 1, 'median': 1.0, 'p95': 1.0, 'max': 1.0})
        self.assertTrue(result['relock_pending'])

    def test_sparse_references_do_not_invent_recovery_times(self):
        class Scripted:
            def __init__(self, first):
                self.first = first

            def observe(self, crop, stamp, floor):
                good = self.first <= stamp and stamp not in (8.0, 9.0)
                return Fix(good, 'ok' if good else 'no_match', stamp, 0, (0.0, 0.0) if good else None)

        def run(first, known, last=6):
            return evaluate(Scripted(first), [Sample(float(i), None, 'x', (0, 0, None) if i in known else None,
                                                     referenced=i in known) for i in range(1, last + 1)])
        for name, first, known, last, seconds, unmeasured, pending in (
                ('逐帧都有参考', 3, range(1, 7), 6, [2.0], 0, False),
                ('首帧和确认后才有参考', 3, (1, 4), 6, [], 1, False),
                ('一直锁定，只有零星参考', 1, (2, 4, 6), 6, [], 0, False),
                ('无参考期间失锁又恢复', 1, (2, 4, 10), 10, [], 0, False),
                ('失锁时有参考，恢复时没有', 1, (2, 7, 8, 11), 11, [], 1, False),
                ('失锁到恢复都有参考', 1, (2, 7, 8, 9, 10), 10, [2.0], 0, False),
                ('进入参考时已失锁，起点不明', 1, (2, 9, 10), 10, [], 1, False),
                ('到最后都没恢复', 1, (2, 7, 8, 9), 9, [], 0, True)):
            with self.subTest(name):
                result = run(first, set(known), last)
                got = result['relock_seconds']
                self.assertEqual((got or {}).get('count', 0), len(seconds))
                if seconds:
                    self.assertEqual(got['max'], seconds[0])
                self.assertEqual((result['relock_unmeasured'], result['relock_pending']), (unmeasured, pending))
                self.assertEqual(result['wrong_fixes'], 0)

    def test_recovery_time_includes_the_wrongly_confirmed_part(self):
        # 位置 0 为正确，99 为错误，None 为未确认；参考点位置恒为 0。
        def run(positions, unknown=()):
            class Scripted:
                def observe(self, crop, stamp, floor):
                    u = positions[round(stamp * 10) - 1]
                    return Fix(u is not None, 'ok' if u is not None else 'jump', stamp, 0, None if u is None else (u, 0.0))
            return evaluate(Scripted(), [Sample((i + 1) / 10, None, 'x', None if i in unknown else (0, 0, None),
                                                referenced=i not in unknown) for i in range(len(positions))])
        # 0.4 秒传送，1.3 秒才发现，1.5 秒重新确认：1.1 秒，不是 0.2 秒。
        teleport = [0, 0, 0] + [99] * 9 + [None, None, 0]
        for name, positions, unknown, seconds, pending, unmeasured, wrong in (
                ('传送后先误认', teleport, (), [0, 1.1], False, 0, 9),
                ('到最后仍误认', [0, 0, 99, 99], (), [0], True, 0, 2),
                ('误认后直接变正确', [0, 99, 99, 0], (), [0, .2], False, 0, 2),
                ('首次就误认', [99, None, 0], (), [.2], False, 0, 1),
                ('误认的起点没有参考', [0, 0, 99, 99, 0], (1, 2), [0], False, 1, 1),
                ('失锁前一帧没有参考', [0, 0, None, 0], (1,), [0, .1], False, 0, 0)):
            with self.subTest(name):
                result = run(positions, unknown)
                got = result['relock_seconds']
                self.assertEqual((got['count'], got['max']), (len(seconds), max(seconds)))
                self.assertEqual((result['relock_pending'], result['relock_unmeasured'], result['wrong_fixes']),
                                 (pending, unmeasured, wrong))


class ToolTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = explore_replay.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def test_check_reports_pack_and_clear_errors(self):
        code, out, _ = self.call('check', write_pack(self.tmp))
        self.assertEqual((code, json.loads(out)['map_size_px']), (0, [192, 64]))
        code, out, err = self.call('check', self.tmp / '没有')
        self.assertEqual((code, out), (2, ''))
        self.assertIn('没有找到地图数据包', err)
        other = write_pack(self.tmp, '其他')
        self.assertEqual(self.call('check', other)[0], 2)
        self.assertEqual(self.call('check', other, '--any-version')[0], 0)

    def test_unexpected_errors_are_short_and_without_paths(self):
        for error in (PermissionError(13, 'Permission denied', str(self.tmp)), cv2.error(f'bad {self.tmp}'),
                      RuntimeError(f'Symlink loop from {self.tmp}')):
            with patch.object(explore_replay.packs, 'load_pack', side_effect=error):
                code, out, err = self.call('check', self.tmp)
            self.assertEqual((code, out), (2, ''))
            self.assertIn('可能过大或已损坏' if isinstance(error, cv2.error) else '意外错误', err)
            self.assertNotIn(self.tmp.name, err)
        with patch.object(explore_replay.packs.os, 'scandir', side_effect=PermissionError(13, 'x', str(self.tmp))):
            code, _, err = self.call('check', write_pack(self.tmp))
        self.assertEqual(code, 2)
        self.assertIn('无法访问', err)
        self.assertNotIn(self.tmp.name, err)

    def test_run_replays_frames_with_reference_points(self):
        ground = synthetic_map(7, 384, 256)
        root = write_pack(self.tmp, map_row={'TileSize': ['V', '128', '128']})
        folder = root.joinpath(*explore_replay.packs.IMAGES)
        for i, number in enumerate((11, 12, 13, 21, 22, 23)):
            y, x = i // 3 * 128, i % 3 * 128
            (folder / f'Part_{number}__0a1b_0.png').write_bytes(
                cv2.imencode('.png', ground[y:y + 128, x:x + 128])[1].tobytes())
        frames, rng = self.tmp / 'frames', np.random.default_rng(2)
        frames.mkdir()
        spec = MinimapSpec(1.0, 40, 5, False)
        for i in range(5):
            frame = np.zeros((1080, 1920, 3), np.uint8)
            if i < 4:
                crop = render(ground, spec, (200 + i, 128, 0), rng=rng)
                half = crop.shape[0] // 2
                frame[150 - half:151 + half, 160 - half:161 + half] = crop[..., None]
            (frames / f'{i}.png').write_bytes(cv2.imencode('.png', frame)[1].tobytes())
        truth = self.tmp / 'truth.csv'
        with truth.open('w', encoding='utf-8', newline='') as stream:
            csv.writer(stream).writerows([('t_s', 'u', 'v', 'rotation'), *((i / 10, 200 + i, 128, '') for i in range(4)),
                                          (.4, '', '', '')])
        args = ('run', frames, '--pack', root, '--fps', 10, '--center', 160, 150, '--scale', 1, '--outer', 40,
                '--inner', 5, '--truth', truth)
        code, out, err = self.call(*args, '--assume-ground')
        self.assertEqual((code, err), (0, ''))
        result = json.loads(out)
        self.assertEqual((result['frames'], result['valid_ratio'], result['wrong_fixes']), (5, .5, 0))
        self.assertLess(result['position_error_px']['max'], 1.5)
        self.assertNotIn(str(self.tmp), out)
        result = json.loads(self.call(*args)[1])  # 没有说明在地面时一律未确认
        self.assertEqual((result['valid_ratio'], result['kinds']['有参考']['reasons']), (0, {'floor': 5}))
        for text in ('t_s,x,y\n0,1,2\n', 't_s,u\n0,1\n', 'u,v\n1,2\n', 't_s,u,v\n0\n'):  # 缺列不能当成留空
            truth.write_text(text, encoding='utf-8')
            with self.subTest(text=text), self.assertRaisesRegex(explore_replay.ReplayError, 't_s,u,v'):
                explore_replay.read_truth(truth)
        truth.write_text('t_s,u,v\n0,,\n1,2,3\n', encoding='utf-8')
        self.assertEqual(explore_replay.read_truth(truth), [(0.0, None), (1.0, (2.0, 3.0, None))])
        truth.write_text('t_s,u,v\n0,1,\n', encoding='utf-8')
        code, _, err = self.call(*args)
        self.assertEqual(code, 2)
        self.assertIn('参考点', err)
        self.assertNotIn(str(self.tmp), err)

    def test_synth_states_what_the_numbers_mean(self):
        code, out, _ = self.call('synth', '--scale', 1.5, '--outer', 50, '--inner', 6)
        result = json.loads(out)
        self.assertEqual((code, result['wrong_fixes']), (0, 0))
        self.assertIn('不代表游戏内', result['note'])
        self.assertEqual(self.call('synth', '--scale', 0, '--outer', 50, '--inner', 6)[0], 2)


if __name__ == '__main__':
    unittest.main()
