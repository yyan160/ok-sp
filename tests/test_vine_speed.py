"""真实活动循环和红藤 Player。用清单里的数字和牌角拼出牌桌，窗口和点击用替身。"""
import unittest
from unittest.mock import patch

from src.daily_flow.modules import vine_speed
from src.daily_flow.modules.vine_recog import card_center_x, template_image
from src.daily_flow.window_retry import hard_stop
from tests.test_vine_redeal import BEFORE, DISCARD, DISCARD_CLICK, H0, H1, SELECT_FIRST, TABLE, Harness, Scene


SPEED = ('vine_speed', (206, 57))
SELECT = [('activity_hand', (card_center_x(8, i), 965)) for i in DISCARD]
READY = dict(TABLE, size=.9, play_off=.9, p4=.9, d4=.9)


def show(scene, speed):
    if speed:
        scene.base[53:65, 195:212] = template_image(f'speed{speed}', (195, 53), (12, 17, 3))
    return scene


class Table(Harness):
    def __init__(self, test, speed=1, ignored=0):
        super().__init__(test, None)
        self.speed = speed
        self.ignored = ignored
        self.hover = None
        self.selected = 0
        self.native.point = None

    def current(self):
        if self.selected == 3:
            return Scene(marks={'notice': .95})
        return show(Scene(H0, DISCARD[:self.selected], BEFORE if self.selected else READY), self.speed)

    def click(self, key, point, guard):
        guard()
        self.native.point = point
        try:
            if self.hover and key == 'vine_speed':
                self.hover()
            guard()
        finally:
            self.native.point = None
        self.inputs.append((key, point))
        if key == 'vine_speed':
            if self.inputs.count(SPEED) > self.ignored:
                self.speed = 3-self.speed
        else:
            self.selected += 1

    def messages(self):
        return [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] == '红藤倍速']


class SpeedTests(unittest.TestCase):
    def test_confirm_switch_before_selecting_even_if_first_click_is_ignored(self):
        for ignored in (0, 1, 2):
            with self.subTest(ignored=ignored):
                game = Table(self, ignored=ignored)
                game.run()
                self.assertEqual(game.inputs, [SPEED]*min(ignored+1, 2) + SELECT)
                self.assertEqual(game.messages(), ['已切换到两倍速'] if ignored < 2 else [])
                self.assertEqual(game.player.receipts, 0)
                self.assertIsNone(game.player._submitted)

    def test_already_fast(self):
        game = Table(self, 2)
        game.run()
        self.assertEqual(game.inputs, SELECT)
        self.assertEqual(game.messages(), [])
        self.assertTrue(game.player.before_card.done)

    def test_unreadable_twice(self):
        game = Table(self, None)
        game.run()
        self.assertEqual(game.inputs, SELECT)
        self.assertEqual(game.messages(), ['两次没看清倍速，按当前速度继续出牌'])

    def test_off_never_reads_or_clicks(self):
        game = Table(self)
        game.task.config['两倍速出牌'] = False
        with patch.object(vine_speed, 'read_speed', side_effect=AssertionError):
            game.run()
        self.assertEqual(game.inputs, SELECT)
        self.assertEqual(game.messages(), [])

    def test_recheck_after_hover(self):
        for speed in (None, 2):
            with self.subTest(speed=speed):
                game = Table(self)
                game.hover = lambda: setattr(game, 'speed', speed)
                game.run()
                self.assertEqual(game.inputs, SELECT)
                self.assertEqual(len(game.messages()), int(speed is None))

    def test_takeover_during_hover_and_after_click(self):
        for event, expected in [('检测到按键或鼠标按下，停止输入。', []), ('按下 F10，停止本次前台操作', [SPEED])]:
            with self.subTest(event=event):
                game = Table(self)

                def check():
                    if game.inputs == expected and (game.native.point or game.inputs):
                        raise hard_stop(event)

                game.native.check = check
                with self.assertRaisesRegex(RuntimeError, event):
                    game.run()
                self.assertEqual(game.inputs, expected)
                self.assertEqual(game.messages(), [])

    def test_only_after_discard_receipt(self):
        old = show(Scene(H0, DISCARD, BEFORE), 1)
        new = show(Scene(H1, (), dict(READY, d4=0, d3=.9)), 1)
        game = Harness(self, None)
        original = game.click

        def current():
            if SELECT_FIRST in game.inputs:
                return Scene(marks={'notice': .95})
            if game.submitted_at is None or game.clock.now-game.submitted_at < 1:
                return old
            return new

        def click(key, point, guard):
            if key == 'vine_speed':
                self.assertEqual(game.player.receipts, 1)
                guard()
                game.inputs.append((key, point))
                show(new, 2)
            else:
                original(key, point, guard)

        game.native.click_client = click
        game.current = current
        game.run()
        self.assertEqual(game.inputs, [DISCARD_CLICK, SPEED, SELECT_FIRST])
        self.assertEqual(game.player.receipts, 1)

    def test_new_round_keeps_limit_new_table_resets_it(self):
        game = Table(self, ignored=2)
        game.run()
        game.player.new_round()
        self.assertEqual(game.player.before_card.clicks, 2)
        game.player.after_click({'page': 'stage', 'label': '开始竞秘'})
        self.assertEqual(game.player.before_card.clicks, 0)

    def test_covered_digits_are_not_a_button(self):
        frame = show(Scene(), 1).base
        frame[53:65, 195:212] //= 2
        self.assertIsNone(vine_speed.read_speed(frame))
