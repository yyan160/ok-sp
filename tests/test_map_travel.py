import unittest
from itertools import chain, repeat
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import cv2
    import numpy as np
    from src.daily_flow.modules import map_travel as travel
except ModuleNotFoundError as error:
    if error.name not in ('numpy', 'cv2'):
        raise
    np = None


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class MapTravelTests(unittest.TestCase):
    def setUp(self):
        self.travel, self.now = travel.Travel(), 0.

    def world(self):
        return np.full((1080, 1920, 3), 90, np.uint8)

    def stamp(self, image, name, center, inverted=False):
        mark = travel._mark(name)
        height, width = mark.shape
        x, y = center[0] - width//2, center[1] - height//2
        image[y:y+height, x:x+width] = (255 - mark if inverted else mark)[..., None]
        return image

    def panel(self, place=0, button='前往', **kwargs):
        image = self.world()
        image[:, 1323:] = 28
        image[:, 1322:1324] = (70, 130, 160)
        image[60:80, 1400+place*60:1440+place*60] = 230
        if button:
            self.stamp(image, button, {'前往': (1491, 988), '快速移动': (1620, 988)}[button], **kwargs)
        return image

    def dialog(self, question=True):
        image = np.full((1080, 1920, 3), 25, np.uint8)
        image[612:668, 990:1290] = (200, 230, 242)
        return self.stamp(image, '提示', (1048, 530)) if question else image

    def look(self, image, seconds=.2):
        self.now += seconds
        return self.travel.look(image, self.now)

    def click(self, image, name):
        hit = self.look(image)
        self.assertEqual(hit and hit[0], name)
        self.travel.clicked(self.now)
        return hit[1]

    def test_panel_is_recognised_at_every_resolution(self):
        for height in (1080, 1440, 2160):
            image = cv2.resize(self.panel(), (height*16//9, height), interpolation=cv2.INTER_LINEAR)
            self.assertTrue(travel.panel_open(cv2.resize(image, (1920, 1080), interpolation=cv2.INTER_AREA)))
        for image in (self.world(), np.zeros((1080, 1920, 3), np.uint8), self.dialog()):
            self.assertFalse(travel.panel_open(image))
        self.assertIsNone(self.look(self.world()))

    def test_buttons_in_both_colours_at_every_resolution(self):
        for name in ('快速移动', '前往'):
            for inverted in (False, True):
                for height in (1080, 1440, 2160):
                    image = cv2.resize(self.panel(button=name, inverted=inverted), (height*16//9, height),
                                       interpolation=cv2.INTER_LINEAR)
                    hit = travel.panel_button(cv2.resize(image, (1920, 1080), interpolation=cv2.INTER_AREA))
                    self.assertEqual(hit and hit[0], name)
        self.assertIsNone(travel.panel_button(self.panel(button=None)))

    def test_other_prompts_are_never_confirmed(self):
        self.assertEqual(travel.confirm_button(self.dialog()), ('确认', travel.CONFIRM_POINT))
        other = self.dialog(question=False)
        self.assertIsNone(travel.confirm_button(other))

    def test_goto_is_followed_by_one_confirm(self):
        self.click(self.panel(), '前往')
        self.assertIsNone(self.look(self.panel(), .05))  # 等确认框弹出来
        self.click(self.dialog(), '确认')
        self.assertIsNone(self.look(self.dialog(), .05))

    def test_cancelled_place_is_left_alone_until_another_is_opened(self):
        self.click(self.panel(), '前往')
        self.look(self.dialog())
        for fading in (.4, .7, 1., 1., 1., 1.):  # 详情栏淡入，标题由暗变亮
            image = self.panel()
            image[60:80, 1400:1440] = int(230*fading)
            self.assertIsNone(self.look(image))
        for _ in range(20):
            self.assertIsNone(self.look(self.panel()))
        self.click(self.panel(place=2), '前往')

    def test_target_must_still_be_there_before_pressing(self):
        self.assertEqual(self.look(self.panel())[0], '前往')
        self.assertTrue(self.travel.still(self.panel(), '前往'))
        for changed in (self.world(), self.dialog(), self.panel(place=2), self.panel(button='快速移动'),
                        self.panel(button=None)):
            self.assertFalse(self.travel.still(changed, '前往'))
        self.assertTrue(self.travel.still(self.dialog(), '确认'))
        for changed in (self.world(), self.panel(), self.dialog(question=False)):
            self.assertFalse(self.travel.still(changed, '确认'))

    def test_no_response_is_retried_a_few_times(self):
        clicks = 0
        for _ in range(60):
            if self.look(self.panel()):
                self.travel.clicked(self.now)
                clicks += 1
        self.assertEqual(clicks, travel.TRIES)
        for _ in range(8):  # 关掉地图再打开同一个地点
            self.look(self.world())
        self.click(self.panel(), '前往')


@unittest.skipIf(np is None, '需要 NumPy 和 OpenCV')
class TravelAssistTests(unittest.TestCase):
    def setUp(self):
        try:
            import win32api  # noqa: F401
            from src.tasks import AssistTask
        except ImportError as error:
            self.skipTest(f'需要 Windows 和 OK 运行库：{error}')
        self.module = AssistTask

    def test_travel_keeps_assist_trigger_and_shared_page_checks(self):
        from src.tasks.BaseSPTask import BaseSPTask
        self.assertTrue(issubclass(self.module.TravelAssist, BaseSPTask))
        self.assertIs(self.module.TravelAssist.run, self.module.Assist.run)

    def task(self, click):
        module, info = self.module, {}
        native = SimpleNamespace(hwnd_window=SimpleNamespace(visible_monitors=[]), click_client=click, check=lambda: None)
        executor = SimpleNamespace(interaction=SimpleNamespace(on_run=lambda: None, foreground_input=lambda: native),
                                   pause=MagicMock())

        class Task(module.TravelAssist):
            __init__ = lambda self: None
            executor = property(lambda self: globals_executor)
            on_foreground = picture = lambda self: True
            next_frame = lambda self: None
            info_set = lambda self, key, value: info.update({key: value})
        globals_executor = executor
        task = Task()
        task._target, task._travel = None, SimpleNamespace(
            look=MagicMock(), clicked=MagicMock(), still=MagicMock(return_value=True))
        return task, info

    def run_task(self, task, looks):
        with patch.object(self.module, 'player_idle', return_value=0.), \
                patch.object(self.module, 'f10_down', return_value=False), \
                patch.object(self.module, 'check_task_runtime'), patch.object(self.module, 'FOLLOW', .01):
            for hit in looks:
                task._travel.look.side_effect = chain([hit], repeat(None))
                task.run()

    def test_clicks_at_once_without_waiting_for_the_mouse_to_rest(self):
        clicks = []
        task, info = self.task(lambda name, point, guard: (guard(), clicks.append((name, point))))
        self.run_task(task, [None])
        self.assertEqual(clicks, [])
        self.run_task(task, [('前往', (91, 10))])
        self.assertEqual((clicks, info['状态']), ([('map_travel', (91, 10))], '已点「前往」'))
        task._travel.clicked.assert_called_once()

    def test_nothing_is_pressed_when_the_screen_changed_while_waiting(self):
        """识别后玩家还按着键，等松手期间取消、关地图或换地点：旧坐标作废，不算点过，也不关开关。"""
        for looks in ([False], [True, True, False]):
            clicks = []

            def click(name, point, guard):
                for _ in range(1 + len(looks)):  # 开始、等松手、按下前
                    guard()
                clicks.append(point)
            task, info = self.task(click)
            task._travel.still.side_effect = looks
            self.run_task(task, [('前往', (91, 10))])
            self.assertEqual((clicks, info), ([], {}))
            task._travel.clicked.assert_not_called()

    def test_window_is_checked_again_only_after_an_error(self):
        fail = []

        def click(*_):
            if fail:
                raise RuntimeError('点击目标被遮挡，停止点击。')
        task, _ = self.task(click)
        task.executor.interaction.on_run = MagicMock()
        for broken, checks in ((False, 1), (False, 1), (True, 1), (False, 2)):
            fail[:] = [1]*broken
            self.run_task(task, [('前往', (10, 10))])
            self.assertEqual(task.executor.interaction.on_run.call_count, checks)

    def test_failed_click_keeps_the_switch_on_but_a_stuck_button_stops(self):
        def click(*_):
            raise RuntimeError(reason)
        reason = '点击目标被遮挡，停止点击。'
        task, info = self.task(click)
        self.run_task(task, [('前往', (10, 10))])
        self.assertIn('没点上', info['状态'])
        reason = '鼠标释放失败'
        with self.assertRaisesRegex(RuntimeError, '释放'):
            self.run_task(task, [('前往', (10, 10))])


if __name__ == '__main__':
    unittest.main()
