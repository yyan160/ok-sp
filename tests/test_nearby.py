"""#875 停稳在普通宝箱提示前才答一次。画面用代码和随包模板拼出，文字识别的结果由用例给出，不代表真实画面里的效果。"""
from pathlib import Path
import unittest
from unittest import mock

try:
    import cv2
    import numpy as np
except ImportError:
    raise unittest.SkipTest('需要 OpenCV 和 NumPy')

from src.daily_flow.modules.exploration import chest_watch, nearby
from src.daily_flow.modules.exploration.nearby import Answer, Nearby
from src.daily_flow.modules.exploration.step_scene import StepScene
from tests.test_chest_read import CHEST, KEY, picture, word
from tests.test_step_scene import OTHER, Task, put, world

ROOT = Path(__file__).resolve().parents[1]
STREET = cv2.resize(np.random.default_rng(8).integers(40, 130, (100, 160, 3), dtype=np.uint8), (2560, 1600),
                    interpolation=cv2.INTER_CUBIC)
HERE, THERE = (300, 250, 90), (340, 250, 90)
WORLDS = {}
STEP = .2


def scene(shown=True, pose=HERE, move=0, key=True, icon=True, dim=1.):
    """站在 pose 处的大世界；move 是街景平移的像素；shown 为有开箱提示。"""
    if pose not in WORLDS:
        WORLDS[pose] = world(pose)
    frame = (STREET[move:move + 1080, move:move + 1920] * dim).astype(np.uint8)
    for x, y, r, b in chest_watch.FIXED:  # 不随镜头移动的界面
        frame[y:b, x:r] = WORLDS[pose][y:b, x:r]
    if shown:
        frame[530:600, 920:1160] = 60
        if icon:
            frame[540:590, 1000:1056] = picture()[540:590, 1000:1056]
        if key:
            put(frame, 'training_reward_f')
    return frame


class NearbyTests(unittest.TestCase):
    def setUp(self):
        self.task = Task()
        self.nearby = Nearby(self.task)
        self.now, self.count = 100., 0

    def look(self, frame=None, *words, after=STEP, hold=False, **changes):
        """送一张新画面。没给文字时，有提示就是正常的「F 开启宝箱」。"""
        shown = changes.get('shown', True)
        frame = scene(**changes) if frame is None else frame
        self.task.words = words or ((KEY, CHEST) if shown else ())
        self.now += after
        self.count += 1
        frame[0, 8 * (self.count % 200)] ^= 1  # 真实画面不会一个像素都不变
        found = self.nearby.look(frame, self.now, hold=hold)
        self.assertEqual(found.stopped_at_chest_price_unknown, not found.reason)
        return found

    def ready(self, times=1, **changes):
        return [self.look(**changes).stopped_at_chest_price_unknown for _ in range(times)]

    def answered(self):
        self.assertEqual(self.ready(5), [False] * 4 + [True])

    def refuse(self, reason, *words, frame=None, **changes):
        """正在核对时来这么一张，要写明原因并从头数起。"""
        self.setUp()
        self.ready(4)
        self.assertIn(reason, self.look(frame, *words, **changes).reason)
        self.answered()

    # 停稳

    def test_answers_once_after_standing_still(self):
        self.answered()
        self.assertEqual(self.ready(20), [False] * 20)
        self.assertIn('已经答过', self.look().reason)

    def test_needs_both_time_and_frames(self):
        self.assertEqual(self.ready(7, after=.09), [False] * 7)
        self.assertEqual(self.ready(1, after=.09), [True])
        self.setUp()
        self.assertEqual(self.ready(4, after=.9), [False, False, False, True])

    def test_moving_never_counts(self):
        for step in (3, 40):
            self.setUp()
            for i in range(12):
                self.assertIn('还没停稳', self.look(move=step * i).reason)
            self.assertEqual(self.ready(4, move=step * 11), [False] * 3 + [True])

    def test_slow_drift_is_measured_from_the_first_frame(self):
        self.assertFalse(any(self.ready(move=i)[0] for i in range(20)))

    def test_unreadable_street_is_not_still(self):
        for _ in range(8):
            self.assertIn('还没停稳', self.look(dim=.1).reason)

    def test_most_of_the_street_must_hold(self):
        """只有半边画面不动不算，例如贴着墙横走。"""
        for i in range(8):
            frame, other = scene(), scene(move=9 * i)
            frame[:, 960:] = other[:, 960:]
            frame[470:660, 880:1400] = scene()[470:660, 880:1400]
            self.assertIn('还没停稳', self.look(frame).reason)

    def test_many_places_moving_a_little(self):
        """每个四分之一画面都有不少留在原位，但也有不少挪了几个像素。"""
        for i in range(8):
            frame, other = scene(), scene(move=3 * (i % 2))
            for x in (340, 960):
                frame[:, x:x + 400] = other[:, x:x + 400]
            frame[470:660, 880:1400] = scene()[470:660, 880:1400]
            self.assertIn('还没停稳', self.look(frame).reason)

    def test_most_of_the_street_moving_far(self):
        """散在全画面的小块每张挪 9 像素，超出搜索范围而对不上：过半就不算停稳，小半被挡住仍可以。"""
        for kept, still in ((2, False), (4, True)):  # 每五块留几块不动
            with self.subTest(kept=kept):
                self.setUp()
                found = []
                for i in range(8):
                    frame, other = scene(), scene(move=9 * i)
                    for n, (x, y) in enumerate(nearby.PATCHES):
                        if n % 5 >= kept:
                            frame[y:y + 48, x:x + 48] = other[y:y + 48, x:x + 48]
                    found.append(self.look(frame).stopped_at_chest_price_unknown)
                self.assertEqual(found.count(True), still)

    def test_time_starts_at_the_first_readable_frame(self):
        """只作基准的那一张没有核对过提示，它到第一张读清之间不计时。"""
        self.look(None, KEY, OTHER)
        self.assertEqual(self.ready(1, after=.9) + self.ready(4, after=.01), [False] * 5)
        self.assertEqual(self.ready(1, after=.5), [True])

    def test_too_few_marks(self):
        """画面大多是平的，每个四分之一只有几块花纹，不下结论。"""
        few, gray = {}, cv2.cvtColor(scene(), cv2.COLOR_BGR2GRAY)
        for x, y in sorted(nearby.PATCHES, key=lambda spot: -gray[spot[1]:spot[1] + 48, spot[0]:spot[0] + 48].std()):
            few.setdefault((x > 936, y > 516), []).append((x, y))
        self.assertEqual(len(few), 4)
        for _ in range(8):
            frame = scene()
            for x, y in (spot for spots in few.values() for spot in spots[5:]):
                frame[y:y + 48, x:x + 48] = 90
            self.assertIn('还没停稳', self.look(frame).reason)

    def test_repeated_frames_do_not_count(self):
        self.ready(3)
        frame = scene()
        self.nearby = Nearby(self.task)
        self.nearby.look(frame, 1.)
        for i in range(1, 20):  # 同一张、它的副本、原地没有更新的缓存
            self.assertIn('没有更新', self.nearby.look(frame if i % 2 else frame.copy(), 1 + i / 10).reason)

    def test_repeats_do_not_break_the_run_and_time_must_advance(self):
        self.ready(4)
        for now in (self.now, self.now - 50, float('nan')):
            self.assertIn('没有更新', self.nearby.look(scene(move=30), now).reason)
        self.assertEqual(self.ready(), [True])

    def test_reused_buffer(self):
        buffer = scene()
        for i in range(5):
            buffer[...] = scene()
            buffer[0, 8 * i] ^= 1
            self.task.words = KEY, CHEST
            found = self.nearby.look(buffer, 1 + i * STEP)
        self.assertTrue(found.stopped_at_chest_price_unknown)
        moving = Nearby(self.task)
        for i in range(8):
            buffer[...] = scene(move=9 * i)
            self.assertIn('还没停稳', moving.look(buffer, 1 + i * STEP).reason)

    def test_long_gap_starts_over(self):
        self.ready(4)
        self.assertEqual(self.ready(1, after=1.5), [False])
        self.assertEqual(self.ready(4), [False] * 3 + [True])

    # 提示

    def test_only_the_exact_chest_prompt(self):
        self.refuse('别的交互提示', KEY, OTHER)
        self.refuse('不在预期内', word('G', 937, 564, 953), CHEST)
        for words in ((KEY, CHEST, word('拾取', 1058, 606)), (KEY, CHEST, word('20', 1200, 563)), (CHEST,),
                      (KEY, word('开启宝箱', 1058, 563, sure=.5)), (KEY, word('开启宝箱20', 1058, 563))):
            self.refuse('读不准', *words)

    def test_icon_and_key_must_be_seen(self):
        self.refuse('图标', icon=False)
        self.refuse('F 键', key=False)
        frame = scene()
        frame[541:547, 1034:1044] = 0, 0, 235  # 图标边上有角标
        self.refuse('图标', frame=frame)
        self.refuse('图标', shown=False)

    def test_anything_in_the_way(self):
        fight, dialog, riding = scene(), scene(), scene()
        put(fight, 'fight_icon')
        dialog[696:756, 660:920], dialog[696:756, 1004:1260] = 20, (110, 190, 220)
        riding[1008:1069, 1780:1895] = 60
        self.refuse('战斗', frame=fight)
        self.refuse('弹窗', frame=dialog)
        self.refuse('常驻按键', frame=riding)
        for bad in (None, 'x', np.zeros((720, 1280, 3), np.uint8), scene().astype(np.float32), scene()[..., 0]):
            self.setUp()
            self.ready(3)
            self.assertIn('尺寸或格式', self.nearby.look(bad, self.now + STEP).reason)
            self.answered()

    def test_scene_must_be_clear_and_have_the_prompt(self):
        for found in (StepScene(clear=True), StepScene(clear=True, target='别的'), StepScene(target=nearby.STOP, reason='弹窗')):
            with mock.patch.object(nearby.step_scene, 'read_scene', return_value=found):
                self.assertEqual(self.ready(6), [False] * 6)

    def test_minimap_that_cannot_prove_leaving_later(self):
        blank = scene()
        cv2.circle(blank, (190, 143), 74, (90, 90, 90), -1)
        noise = np.random.default_rng(4)
        for grain in (0, 3, 12):
            self.setUp()
            for _ in range(8):
                frame = blank.copy()
                if grain:
                    disc = np.hypot(*np.mgrid[-74:75, -74:75]) <= 73
                    frame[69:218, 116:265][disc] = (90 + noise.normal(0, grain, (disc.sum(), 1))).astype(np.uint8)
                found = self.look(frame)
                self.assertFalse(found.stopped_at_chest_price_unknown)
            self.assertNotIn('正在核对', found.reason)

    def test_failed_recognition_is_raised_and_starts_over(self):
        self.ready(3)
        with mock.patch.object(nearby.step_scene, 'read_scene', side_effect=ZeroDivisionError):
            with self.assertRaises(ZeroDivisionError):
                self.look()
        self.answered()

    def test_no_text_is_read_without_a_prompt_or_while_moving(self):
        with mock.patch.object(nearby.step_scene, 'read_scene', side_effect=AssertionError):
            for i in range(5):
                self.look(shown=False)
                self.look(move=20 * i)
        self.answered()
        with mock.patch.object(nearby.step_scene, 'read_scene', side_effect=AssertionError):
            self.ready(5)  # 答过后站着不走，也不识别
            self.look(shown=False)

    def test_hold_keeps_the_answer(self):
        for _ in range(8):
            found = self.look(hold=True)
        self.assertIn('暂时不能动手', found.reason)
        self.assertEqual(self.ready(2), [True, False])

    # 离开以后才再答

    def leave(self, times=4, **changes):
        for _ in range(times):
            found = self.look(**{'shown': False, 'pose': THERE, 'move': 200, **changes})
        return found

    def test_leaving_and_coming_back(self):
        self.answered()
        self.assertIn('没有开箱提示', self.leave().reason)
        self.answered()

    def test_standing_there_is_not_leaving(self):
        """提示消失、转镜头、街景变了都不算，小地图对得上就还在原处。"""
        self.answered()
        for turn in range(0, 360, 45):
            found = self.leave(1, pose=(300, 250, turn), move=turn)
            self.assertIn('还没离开', found.reason)
        rough = np.random.default_rng(6).normal(0, 25, (149, 149, 1))  # 真实小地图转过来只剩 .82
        disc = np.hypot(*np.mgrid[-74:75, -74:75]) <= 73
        for turn in (0, 90, 200):
            for _ in range(4):
                frame = scene(False, (300, 250, turn))
                frame[69:218, 116:265][disc] = np.clip(frame[69:218, 116:265] + rough, 0, 255)[disc]
                self.assertIn('还没离开', self.look(frame, shown=False).reason)
        self.assertEqual(self.ready(8), [False] * 8)

    def test_prompt_seen_all_along_is_not_leaving(self):
        self.answered()
        for _ in range(10):
            self.assertIn('不能确认离开', self.look(pose=THERE, move=200).reason)
        self.assertEqual(self.ready(6), [False] * 6)

    def test_leaving_needs_time_and_an_unbroken_run(self):
        self.answered()
        self.leave(3)
        self.assertEqual(self.ready(6), [False] * 6)
        fight = scene(shown=False, pose=THERE)
        put(fight, 'fight_icon')
        for words, frame in (((KEY, CHEST), None), ((CHEST,), None), ((), fight),
                             ((), np.zeros((1080, 1920, 3), np.uint8))):  # 闪现、读不清、战斗、黑屏
            for _ in range(3):
                self.leave(2)
                self.look(None if frame is None else frame.copy(), *words, shown=False, pose=THERE)
            self.assertEqual(self.ready(5), [False] * 5)
        self.leave(1)
        self.leave(1, after=5.)  # 中间没有画面，不能连着算
        self.assertEqual(self.ready(5), [False] * 5)
        self.leave()
        self.answered()

    def test_blank_minimap_is_not_leaving(self):
        """人没动、提示没了、小地图内容暂时空白：对不上原处，但也不能说明离开。"""
        for grey in (0, 40, 90, 200):
            with self.subTest(grey=grey):
                self.setUp()
                self.answered()
                for _ in range(6):
                    frame = scene(shown=False)
                    cv2.circle(frame, (190, 143), 70, (grey,) * 3, -1)
                    self.look(frame, shown=False)
                self.assertEqual(self.ready(6), [False] * 6)

    def test_leaving_needs_three_frames(self):
        self.answered()
        self.assertIn('正在确认离开', self.leave(2, after=.9).reason)
        self.assertEqual(self.ready(6), [False] * 6)
        self.leave(3, after=.9)
        self.answered()

    def test_unreadable_frames_never_count_as_leaving(self):
        self.answered()
        for _ in range(8):
            self.look(np.zeros((1080, 1920, 3), np.uint8), shown=False)
            self.look(shown=False, pose=THERE, frame=(scene(False, THERE) * .5).astype(np.uint8))
        self.assertEqual(self.ready(6), [False] * 6)

    # 认字很慢，不能一直认

    def reads(self, times, *words, after=.2, **changes):
        real = nearby.step_scene.read_scene
        with mock.patch.object(nearby.step_scene, 'read_scene', side_effect=real) as read:
            for _ in range(times):
                self.look(None, *words, after=after, **changes)
        return read.call_count

    def test_standing_at_another_prompt_does_not_keep_reading(self):
        self.answered()
        self.assertEqual(self.reads(50, KEY, OTHER, pose=THERE, move=200, icon=False), 0)
        self.assertEqual(self.ready(6), [False] * 6)

    def test_unclear_text_is_read_less_often(self):
        price = word('100', 1230, 564)
        self.assertLessEqual(self.reads(50, KEY, CHEST, price), 12)     # 10 秒
        self.assertEqual(sum(self.ready(11)), 1)      # 看清后至多多等一秒
        self.assertIn('已经答过', self.look().reason)
        self.assertLessEqual(self.reads(50, OTHER, pose=THERE, move=200, shown=False), 12)
        self.now += 1.
        self.leave()
        self.leave()
        self.assertFalse(self.nearby.answered)

    # 接口

    def test_answer_cannot_be_misread(self):
        self.assertFalse(Answer().stopped_at_chest_price_unknown)
        for value in (Answer(), Answer(True)):
            with self.assertRaises(TypeError):
                bool(value)

    def test_frame_is_not_changed_and_only_one_entry(self):
        frame = scene()
        before = frame.copy()
        self.nearby.look(frame, 1.)
        np.testing.assert_array_equal(frame, before)
        users = {p.name for p in (ROOT / 'src').rglob('*.py') if 'Nearby(' in p.read_text(encoding='utf8')}
        self.assertEqual(users, {'AssistTask.py'})


if __name__ == '__main__':
    unittest.main()
