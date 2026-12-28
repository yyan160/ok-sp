"""历练信号统计工具的合成回归。图形全部由代码绘制，不含游戏画面；录像成绩见任务交接。"""
import csv
from pathlib import Path
import tempfile
import unittest

import cv2
import numpy as np

from tools import training_signals as signals

LABELS = Path(__file__).parents[1] / 'tasks/25-training-combat-nav/signal_labels.csv'


def scene(shade=110):
    return np.full((1080, 1920, 3), shade, np.uint8)


def draw_marker(frame, x, y, start=-60, arcs=True, dot=True):
    cv2.circle(frame, (x, y), 9, (60, 60, 60), -1, cv2.LINE_AA)
    if dot:
        cv2.circle(frame, (x, y), 4, (255, 255, 255), -1, cv2.LINE_AA)
    if arcs:
        for turn in (0, 180):
            cv2.ellipse(frame, (x, y), (11, 11), turn, start, start+120, (255, 255, 255), 1, cv2.LINE_AA)
    return frame


def draw_bar(frame, white, gold):
    x0, x1 = signals.BAR_X
    for y in (72, 86, 92):
        frame[y, x0:x1] = 190
    frame[74:84, x0:x1] = 50
    frame[74:84, x0:white] = 220
    frame[94:98, x0:x1] = 50
    frame[94:98, x0:gold] = (160, 220, 250)
    return frame


class MarkerTests(unittest.TestCase):
    def test_marker_is_located_on_both_sides_and_while_rotating(self):
        for shade in (40, 110, 190):
            for x in (400, 960, 1520):
                for start in (-60, 0, 30, 90):
                    with self.subTest(shade=shade, x=x, start=start):
                        found, _ = signals.markers(draw_marker(scene(shade), x, 400, start))
                        self.assertIsNotNone(found)
                        self.assertLessEqual(max(abs(found[0]-x), abs(found[1]-400)), 2)
                        self.assertEqual(signals.side(found[0]),
                                         {400: 'left', 960: 'front', 1520: 'right'}[x])

    def test_look_alikes_are_not_the_marker(self):
        ring_only = draw_marker(scene(), 700, 400, dot=False)
        one_arc = draw_marker(scene(), 700, 400, arcs=False)
        cv2.ellipse(one_arc, (700, 400), (11, 11), 0, -60, 60, (255, 255, 255), 1, cv2.LINE_AA)
        reward = scene()     # 领奖提示的大致形状：大圆环、菱形和边上的箭头
        cv2.circle(reward, (320, 640), 26, (230, 230, 230), 2, cv2.LINE_AA)
        cv2.polylines(reward, [np.array([(320, 626), (334, 640), (320, 654), (306, 640)])], True,
                      (255, 255, 255), 2, cv2.LINE_AA)
        cv2.polylines(reward, [np.array([(290, 632), (282, 640), (290, 648)])], False,
                      (255, 255, 255), 2, cv2.LINE_AA)
        for name, frame in dict(empty=scene(), ring_only=ring_only, one_arc=one_arc, reward=reward,
                                dot=draw_marker(scene(), 700, 400, arcs=False)).items():
            with self.subTest(name=name):
                self.assertIsNone(signals.markers(frame)[0])
        # 只有白点时单独记为候选，不算锁定标记。
        self.assertIsNotNone(signals.markers(draw_marker(scene(), 700, 400, arcs=False))[1])

    def test_fixed_hud_icons_are_ignored(self):
        for x, y in ((1838, 510), (914, 177), (1819, 886)):
            with self.subTest(x=x, y=y):
                self.assertIsNone(signals.markers(draw_marker(scene(), x, y))[0])

    def test_arcs_on_one_side_or_a_dot_that_is_not_round_do_not_count(self):
        wide = draw_marker(scene(), 700, 400, arcs=False)      # 单侧半圈弧（下方），总量够但不是两段
        cv2.ellipse(wide, (700, 400), (11, 11), 90, -90, 90, (255, 255, 255), 1, cv2.LINE_AA)
        streak = draw_marker(scene(), 700, 400, start=30)      # 亮条穿过暗圈
        cv2.line(streak, (691, 400), (709, 400), (255, 255, 255), 3)
        for name, frame in dict(wide=wide, streak=streak).items():
            with self.subTest(name=name):
                self.assertIsNone(signals.markers(frame)[0])

    def test_hud_mask_covers_only_the_icons(self):
        for x, y in ((1200, 177), (1600, 510), (1600, 886), (960, 250)):
            with self.subTest(x=x, y=y):
                self.assertIsNotNone(signals.markers(draw_marker(scene(), x, y))[0])


class BarTests(unittest.TestCase):
    def test_edges_are_read_and_absence_is_not_a_zero(self):
        shown, hp, gauge = signals.boss_bar(draw_bar(scene(), 1100, 900))
        self.assertTrue(shown)
        self.assertLessEqual(abs(hp-1100), 1)
        self.assertLessEqual(abs(gauge-900), 1)
        self.assertEqual(signals.boss_bar(draw_bar(scene(), 826, 826)), (True, None, None))
        self.assertEqual(signals.boss_bar(scene()), (False, None, None))

    def test_small_gaps_are_bridged_but_a_real_end_is_not_skipped(self):
        for gap, expected in ((3, 1100), (12, 1000)):
            frame = draw_bar(scene(), 1100, 900)
            frame[74:84, 1000:1000+gap] = 50
            with self.subTest(gap=gap):
                self.assertLessEqual(abs(signals.boss_bar(frame)[1]-expected), 1)

    def test_change_needs_a_direction_and_enough_readings(self):
        falling = {i: dict(hp_edge=1100-(i > 20)*8) for i in range(31)}
        self.assertTrue(signals.changed(falling, 30, 'hp_edge', -1))
        self.assertFalse(signals.changed(falling, 30, 'hp_edge', 1))
        self.assertFalse(signals.changed({i: dict(hp_edge=1100) for i in range(31)}, 30, 'hp_edge', -1))
        for frame, value in ((0, 1200), (28, 900), (30, 900)):   # 单帧跳变，含首尾两帧
            glitch = {i: dict(hp_edge=value if i == frame else 1100) for i in range(31)}
            with self.subTest(frame=frame):
                self.assertFalse(signals.changed(glitch, 30, 'hp_edge', -1))
        self.assertIsNone(signals.changed({i: dict(hp_edge=None) for i in range(31)}, 30, 'hp_edge', -1))


class ScoreTests(unittest.TestCase):
    ROW = dict(lock_x=None, lock_y=None, dot_x=None, dot_y=None, bar=False, hp_edge=None, gauge_edge=None)

    def score(self, label, **row):
        base = dict(frame=5, enemy='yes', marker='locked', x=400, y=400, hit='no', scene='fight', split='s')
        return signals.score([dict(self.ROW, frame=5, **row)], [dict(base, **label)])['s']

    def test_hits_misses_and_false_hits_are_separate(self):
        def tally(result, meaning='marker_itself'):
            t = result['signals']['lock_marker'][meaning]
            return t['hits'], t['misses'], t['false_hits'], t['correct_absent']
        hit = self.score({}, lock_x=405, lock_y=398)
        self.assertEqual(tally(hit), (1, 0, 0, 0))
        self.assertEqual(hit['lock_marker_direction'], dict(correct=1, wrong=0, by_side={'left': [1, 1]}))
        self.assertEqual(tally(self.score({})), (0, 1, 0, 0))
        elsewhere = self.score({}, lock_x=1500, lock_y=400)   # 找到了别处：漏检且误报
        self.assertEqual(tally(elsewhere), (0, 1, 1, 0))
        self.assertEqual(elsewhere['lock_marker_direction']['correct'], 0)

        self.assertEqual(tally(elsewhere, 'enemy_seen'), (0, 1, 0, 0))   # 认到别处不算看见敌人

    def test_match_radius_and_wrong_side(self):
        table = self.score({}, lock_x=420, lock_y=400)['signals']['lock_marker']
        self.assertEqual(table['marker_itself']['hits'], 1)
        table = self.score({}, lock_x=421, lock_y=400)['signals']['lock_marker']
        self.assertEqual((table['marker_itself']['hits'], table['marker_itself']['misses']), (0, 1))
        # 距离够近但跨过左侧与正前方的分界：算找到标记，方向记错。
        wrong = self.score(dict(x=820), lock_x=810, lock_y=400)
        self.assertEqual(wrong['signals']['lock_marker']['marker_itself']['hits'], 1)
        self.assertEqual(wrong['lock_marker_direction'], dict(correct=0, wrong=1, by_side={'front': [0, 1]}))

    def test_unclear_and_hidden_labels_are_left_out(self):
        table = self.score(dict(marker='unclear', hit='unclear'), lock_x=400, lock_y=400)['signals']
        self.assertNotIn('marker_itself', table['lock_marker'])
        self.assertNotIn('hp_drop', table)
        table = self.score(dict(enemy='hidden'), lock_x=400, lock_y=400)['signals']
        self.assertEqual(table['lock_marker']['marker_itself']['hits'], 1)
        self.assertNotIn('enemy_seen', table['lock_marker'])

    def test_any_enemy_signal_on_a_reward_frame_is_a_false_hit(self):
        reward = dict(enemy='no', marker='none', x=None, y=None, scene='reward')
        clean = self.score(reward)['signals']
        bad = self.score(reward, lock_x=320, lock_y=640, bar=True)['signals']
        for name in ('lock_marker', 'boss_bar'):
            self.assertEqual(clean[name]['reward_negative']['false_hits'], 0)
            self.assertEqual(bad[name]['reward_negative']['false_hits'], 1)

    def test_unreadable_bar_is_reported_as_unusable(self):
        table = self.score(dict(hit='yes'))['signals']
        self.assertEqual(table['hp_drop']['hit_landed']['unusable'], 1)
        self.assertEqual(table['hp_drop']['hit_landed']['misses'], 0)


class LabelTests(unittest.TestCase):
    def test_committed_labels_are_consistent(self):
        labels = signals.read_labels(LABELS)
        self.assertEqual([r['frame'] for r in labels], [*range(0, 2640, 30), *range(2700, 2804)])
        for row in labels:
            self.assertIn(row['enemy'], ('yes', 'no', 'hidden'))
            self.assertIn(row['marker'], ('locked', 'dot', 'none', 'unclear'))
            self.assertEqual(row['x'] is None, row['marker'] == 'none')
        reward = [r for r in labels if r['scene'] == 'reward']
        self.assertTrue(reward)
        self.assertEqual({(r['enemy'], r['marker']) for r in reward}, {('no', 'none')})

    def test_duplicate_frames_are_rejected(self):
        fields = ['frame', 'frame_end', 'enemy', 'marker', 'x', 'y', 'hit', 'scene', 'split']
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'labels.csv'
            with open(path, 'w', encoding='utf-8', newline='') as handle:
                writer = csv.writer(handle)
                writer.writerows([fields, [3, 6, 'no', 'none', '', '', 'no', 'after', 's'],
                                  [5, '', 'no', 'none', '', '', 'no', 'after', 's']])
            with self.assertRaises(ValueError):
                signals.read_labels(path)


if __name__ == '__main__':
    unittest.main()
