import unittest

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import combat, finisher
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    cv2 = None


@unittest.skipIf(cv2 is None, '需要 NumPy 与 OpenCV')
class FinisherTest(unittest.TestCase):
    def prompt(self, center=(800, 560), *, base=(50, 60, 190), key=True, ring=270, size=26):
        """敌人身上的提示：红底圆盘、白色倒计时环（角度为剩余部分）和 F 键帽。"""
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        cv2.circle(frame, center, 40, base, -1)
        cv2.ellipse(frame, center, (31, 31), 0, 0, ring, (245, 245, 245), 3)
        if key:
            image = cv2.imdecode(np.fromfile(finisher._KEYCAP, np.uint8), cv2.IMREAD_COLOR)[4:32, 4:32]
            x, y = center[0]-size//2, center[1]-size//2
            frame[y:y+size, x:x+size] = cv2.resize(image, (size, size), interpolation=cv2.INTER_AREA)
        return frame

    def test_found_at_any_position_including_half_pixels_and_sizes(self):
        for center in ((800, 560), (801, 561), (801, 560), (300, 200), (1500, 800)):
            for size in (25, 26, 27):
                with self.subTest(center=center, size=size):
                    spot = finisher.find(self.prompt(center, size=size))
                    self.assertIsNotNone(spot)
                    self.assertLessEqual(max(abs(spot[0]-center[0]), abs(spot[1]-center[1])), 3)

    def test_needs_key_red_base_and_ring_together(self):
        for lacks in (dict(key=False), dict(base=(150, 150, 150)), dict(ring=0), dict(center=(800, 1000))):
            with self.subTest(lacks=lacks):
                self.assertIsNone(finisher.find(self.prompt(**lacks)))


@unittest.skipIf(cv2 is None, '需要 NumPy 与 OpenCV')
class FinishDecisionTest(unittest.TestCase):
    def play(self, flags, config=None, step=.1):
        base = dict(page='combat', label='限时战斗', timed=True, layout=0, lock_hint=False, parry=False, dodge=False,
                    ultimate_ready=False, skill_ready=False, ultimate_dim=False, skill_dim=False)
        decision = combat.Decision()
        config = {combat.ATTACK: True, combat.FINISH: True, combat.OPTIONAL['parry']: True, **(config or {})}
        return [decision.next_action(dict(base, **flag), config, i*step) for i, flag in enumerate(flags)]

    def test_two_frames_then_once_per_second(self):
        on = dict(finish=True)
        self.assertNotIn('finish', self.play([{}, {}, on, {}, {}]))  # 只闪一帧
        actions = self.play([{}, {}] + [on]*16)
        presses = [i for i, action in enumerate(actions) if action == 'finish']
        self.assertEqual(len(presses), 2)
        self.assertGreaterEqual((presses[1]-presses[0])*.1, combat.FINISH_GAP)

    def test_parry_comes_first_and_switch_turns_it_off(self):
        actions = self.play([{}, {}] + [dict(finish=True, parry=True)]*3)
        self.assertIn('parry', actions)
        self.assertNotIn('finish', actions)
        self.assertNotIn('finish', self.play([{}, {}] + [dict(finish=True)]*5, {combat.FINISH: False}))


if __name__ == '__main__':
    unittest.main()
