import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import qte
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None


def disc(center=(600, 720), color=None, ring=True, key=True):
    frame = np.full((1080, 1920, 3), 60, np.uint8)
    if ring:
        cv2.circle(frame, center, 72, color or (150, 150, 150), -1)
    if key:
        cap = cv2.imdecode(np.fromfile(qte._KEYCAP, np.uint8), cv2.IMREAD_COLOR)[4:32, 4:32]
        x, y = center[0]-14, center[1]-14
        frame[y:y+28, x:x+28] = cap
    return frame


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class QteTest(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, qte, '_left', None)  # 放弃标记不留给其它测试

    def test_find_needs_key_and_disc(self):
        for center in ((600, 720), (1050, 330), (1440, 720)):
            spot = qte.find(disc(center))
            self.assertIsNotNone(spot)
            self.assertLessEqual(max(abs(spot[0]-center[0]), abs(spot[1]-center[1])), 2)
        self.assertIsNone(qte.find(disc(ring=False)))
        self.assertIsNone(qte.find(disc(key=False)))

    def test_yellow(self):
        self.assertTrue(qte.yellow(disc(color=(70, 200, 200)), (600, 720)))
        self.assertFalse(qte.yellow(disc(), (600, 720)))
        self.assertFalse(qte.yellow(disc(color=(40, 110, 230)), (600, 720)))  # 火光

    def play(self, frame_at, error=None):
        """假时钟：每取一帧过 0.02 秒，frame_at(时间) 给出画面。"""
        now, calls = [0.], []

        def read():
            now[0] += .02
            return frame_at(now[0])

        def keys(names, seconds, guard, release_when=None):
            if error:
                raise RuntimeError(error)
            start = now[0]
            while release_when and now[0]-start < seconds and not release_when():
                pass
            if not release_when:
                now[0] += seconds
            calls.append((names, seconds, now[0]-start))

        task = SimpleNamespace(info_set=lambda *a: None)
        with patch.object(qte, 'monotonic', lambda: now[0]):
            note = qte.play(task, SimpleNamespace(activity_keys=keys), read, lambda: None, (600, 720))
        return note, calls

    def test_hold_until_disc_disappears(self):
        note, calls = self.play(lambda t: disc() if t < 1.3 else disc(ring=False, key=False))
        self.assertEqual(note, 'QTE 结束')
        self.assertEqual(len(calls), 1)
        self.assertGreater(calls[0][2], 1.3)

    def test_yellow_flash_switches_to_tapping(self):
        def frame(t):
            if t > 2:
                return disc(ring=False, key=False)
            return disc(color=(70, 200, 200)) if t > .1 else disc()
        note, calls = self.play(frame)
        self.assertIn('连按', note)
        self.assertLess(calls[0][2], .3)
        self.assertGreater(len(calls), 10)
        self.assertTrue(all(c[1] == .06 for c in calls[1:]))

    def test_never_ending_disc_gives_up(self):
        self.assertIn('请自己按', self.play(lambda t: disc())[0])

    def test_player_keys_take_priority(self):
        self.assertIsNone(self.play(lambda t: disc(), '检测到手动按键，停止活动输入')[0])
        with self.assertRaises(RuntimeError):
            self.play(lambda t: disc(), '窗口不在前台')


if __name__ == '__main__':
    unittest.main()
