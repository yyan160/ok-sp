import unittest

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import story
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class StoryReadTests(unittest.TestCase):
    def frame(self, ground=60):
        return np.full((1080, 1920, 3), ground, np.uint8)

    def through(self, image, height):
        """缩到指定高度再放回 1080p，模拟其他分辨率。"""
        if height == 1080:
            return image
        small = cv2.resize(image, (height*16//9, height), interpolation=cv2.INTER_AREA)
        return cv2.resize(small, (1920, 1080), interpolation=cv2.INTER_LINEAR)

    def test_skip_button_by_shape_on_any_background(self):
        for ground in (0, 90, 180):
            image = self.frame(ground)
            self.assertLess(story.skip_button(image)[0], story.SKIP_SCORE)
            image[62:94, 1820:1860][story.SKIP_MASK > 0] = 255
            for height in (1080, 1440, 720):
                score, center = story.skip_button(self.through(image, height))
                self.assertGreaterEqual(score, story.SKIP_SCORE)
                self.assertLessEqual(max(abs(center[0]-1840), abs(center[1]-78)), 3)

    def test_auto_button_tells_play_from_pause(self):
        for state, holes in (('off', 1), ('on', 2)):
            image = self.frame()
            cv2.circle(image, (1735, 78), 15, (255,)*3, -1)
            if holes == 1:
                cv2.fillPoly(image, [np.array([(1731, 70), (1731, 86), (1743, 78)])], (60,)*3)
            else:
                image[71:86, 1729:1733] = image[71:86, 1737:1741] = 60
            found, center = story.auto_button(image)
            self.assertEqual(found, state)
            self.assertLessEqual(max(abs(center[0]-1735), abs(center[1]-78)), 2)
        self.assertEqual(story.auto_button(self.frame()), (None, None))

    def test_control_needs_task_icon_or_esc_key(self):
        self.assertFalse(story.in_control(self.frame()))
        for name, (x0, y0, _, _) in story.CONTROL_MARKS:
            image, mark = self.frame(), story._control_mark(name)
            image[y0+8:y0+8+mark.shape[0], x0+8:x0+8+mark.shape[1]] = mark[..., None]
            self.assertTrue(story.in_control(image))


if __name__ == '__main__':
    unittest.main()
