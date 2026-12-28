"""用色块和笔画复现支援轮盘，不保存游戏画面。"""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import combat, hotel_support
from tests import test_hotel_combat_regression as rooms


# 按文件名排序，每张只记人工读数、键帽是否可见和两侧蓝色百分比。0 表示没有数字。
PRESS = (
    '2222222222221111111111111100000000000000000000000',
    '1111111111111111111111111100000000000000000000000',
    [95, 93, 93, 93, 93, 93, 92, 92, 92, 92, 91, 92, 41, 77, 77, 77, 76, 76, 77, 80, 81, 77, 76, 81, 81, 85,
     0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 3, 6, 7, 8, 7, 6])
RUN = (
    '00000000000000100000001111110000000011100000000000000000001111000000011222200000000000000000022202000000',
    '00000000000001100000001111110000000011100000000000000000001111000000011111100000000000000000011101000000',
    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 2, 2, 44, 0, 1, 2, 2, 1, 3, 2, 46, 50, 53, 53, 56, 50, 0, 2,
     0, 0, 0, 0, 0, 7, 59, 63, 66, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 73, 88, 94, 95,
     0, 0, 0, 0, 0, 3, 0, 84, 91, 91, 91, 93, 95, 0, 0, 0, 4, 4, 3, 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
     88, 85, 89, 0, 79, 0, 0, 0, 0, 0, 0])


def draw(frame, level, fill, keys=True):
    disc = np.full((80, 80, 3), 30, np.uint8)
    if not level and keys:
        disc[40:] = (126, 123, 100)
    if fill:
        disc[66-round(fill*.52):] = (190, 145, 60)
    for x in ((), (40,), (33, 47))[level]:
        disc[20:60, x-3:x+3] = 231
    frame[854:934, 169:249] = cv2.warpAffine(disc, cv2.getRotationMatrix2D((40, 40), 10, 1), (80, 80))
    for x, y in ((107, 937), (211, 1011), (284, 909)):
        frame[y-10:y+10, x-10:x+10] = 20
        if keys:
            frame[y-6:y+6, x-2:x+2] = 165


class DiscTests(unittest.TestCase):
    def test_both_sequences(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        for samples in (PRESS, RUN):
            for i, (digit, keys, fill) in enumerate(zip(*samples, strict=True)):
                with self.subTest(series='按键' if samples is PRESS else '全程', index=i):
                    draw(frame, int(digit), fill, keys == '1')
                    reading = hotel_support.read(frame)
                    self.assertEqual(reading[0] if reading else None, int(digit) if keys == '1' else None)
                    if reading:
                        self.assertAlmostEqual(reading[1], fill/100, delta=.05)

    def test_missing_keys_flash_and_contradictory_readings(self):
        frame = np.full((1080, 1920, 3), 240, np.uint8)
        for level, fill, keys in ((1, 60, False), (0, 80, True), (2, 40, True), (1, 0, True)):
            draw(frame, level, fill, keys)
            self.assertIsNone(hotel_support.read(frame))
        draw(frame, 1, 80)
        for light in (255, 0):
            frame[854:934, 169:249] = light
            self.assertIsNone(hotel_support.read(frame))

    def test_scaled_strokes_and_shifted_wheel(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        for level, fill in ((1, 46), (2, 91)):
            draw(frame, level, fill)
            wheel = frame[744:1044, 60:360].copy()
            for size in (200, 300, 400, 600):
                small = cv2.resize(wheel, (size, size), interpolation=cv2.INTER_AREA)
                frame[742:1042, 63:363] = cv2.resize(small, (300, 300), interpolation=cv2.INTER_CUBIC)
                self.assertEqual(hotel_support.read(frame)[0], level)


class SupportTests(unittest.TestCase):
    def setUp(self):
        self.logs = []
        self.task = SimpleNamespace(info_set=lambda *_: None, log_info=self.logs.append)

    def test_turns_and_fixed_slot_wait_for_a_drop_and_a_second(self):
        for order, keys in zip(hotel_support.ORDERS, ('2342', '2222', '3333', '4444')):
            support = hotel_support.Support({hotel_support.ORDER: order})
            for i, expected in enumerate(keys):
                ready = (2, .95) if i % 2 == 0 else (1, .85)
                self.assertEqual(support.observe(self.task, i, ready), expected)
                support.sent(self.task, i, ready)
                self.assertIsNone(support.observe(self.task, i+.1, None))
                self.assertIsNone(support.observe(self.task, i+.2, (1, .75 if i % 2 == 0 else .42)))
                self.assertIsNone(support.observe(self.task, i+.99, ready))
            self.assertEqual(support.count, 4)
        self.assertFalse(self.logs)

    def test_next_room_goes_on_with_the_next_helper(self):
        first = hotel_support.Support({})
        first.sent(self.task, 0, (1, .9))
        first.observe(self.task, .4, (0, .1))
        second = hotel_support.Support({}, first)
        self.assertEqual((second.observe(self.task, 9, (1, .9)), second.count), ('3', 0))
        fixed = {hotel_support.ORDER: hotel_support.ORDERS[1]}
        self.assertEqual(hotel_support.Support(fixed, second).observe(self.task, 20, (1, .9)), '2')

    def test_unknown_and_small_changes_are_not_receipts(self):
        support = hotel_support.Support({})
        for t in (0., 1.3):
            self.assertEqual(support.observe(self.task, t, (1, .55)), '2')
            support.sent(self.task, t, (1, .55))
            self.assertIsNone(support.observe(self.task, t+.4, None))
            self.assertIsNone(support.observe(self.task, t+1.1, (1, .51)))
        for t in (2.6, 4., 9.):
            self.assertIsNone(support.observe(self.task, t, (1, .55)))
        self.assertEqual(len(self.logs), 1)
        self.assertIn('这间房', self.logs[0])
        self.assertEqual(hotel_support.Support({}).observe(self.task, 10, (1, .55)), '2')

    def test_late_drop_does_not_rotate_but_next_success_clears_failure(self):
        support = hotel_support.Support({})
        support.sent(self.task, 0, (2, .95))
        self.assertEqual(support.observe(self.task, 1.3, (1, .5)), '2')
        support.sent(self.task, 1.3, (1, .5))
        self.assertIsNone(support.observe(self.task, 1.6, (0, .12)))
        self.assertEqual(support.observe(self.task, 3., (1, .6)), '3')
        support.sent(self.task, 3., (1, .6))
        self.assertEqual(support.observe(self.task, 4.3, (1, .6)), '3')


class RoomTests(unittest.TestCase):
    def setUp(self):
        rooms.HotelCombatTests.setUp(self)
        self.task.config.update({'大招 Q': False, '技能 E': False})
        draw(self.image, 2, 92)

    def play(self, sequence):
        rooms.HotelCombatTests.play(self, sequence)
        return [key for _, op, key in self.events if op == 'down']

    def test_support_interrupts_attack_for_one_tap_only(self):
        def reading(frame):
            return (1, .55) if self.now >= .24 else (2, .95) if self.now >= .10 else None
        with patch.object(hotel_support, 'read', new=reading):
            self.play([(0,'combat'), (.05,'combat'), (.10,'combat'), (.15,'combat'), (.24,'combat'), (.3,'win')])
        self.assertEqual(self.events, [(.05,'down','left'), (.15,'up','left'), (.15,'down','2'),
                                       (.20,'up','2'), (.24,'down','left'), (.3,'up','left')])
        self.task.info_set.assert_any_call('支援技次数', 1)

    def test_no_basic_attack_and_two_failed_presses(self):
        self.task.config[combat.ATTACK] = False
        logs = []
        self.task.log_info = logs.append
        self.assertEqual(self.play([(i/10, 'combat') for i in range(45)]+[(4.5, 'cards')]), ['2','2'])
        self.assertEqual(len(logs), 1)
        self.task.info_set.assert_any_call('支援技次数', 2)

    def test_disabled_and_unknown_order(self):
        for config in ({'自动放支援技': False}, {'自动放支援技': True, '支援技顺序': '5 号优先'}):
            self.task.config.update(config)
            self.events.clear()
            self.assertEqual(self.play([(0,'combat'), (.1,'combat'), (.2,'cards')]), ['left'])

    def test_wave_gap_stale_frame_and_lingering_wheel_cannot_pair(self):
        self.task.config[combat.ATTACK] = False
        self.assertEqual(self.play([(0,'combat'), (.05,'clock'), (.1,'combat'), (.4,'combat'), (.5,'win')]), [])

    def test_prompts_and_completed_counter_take_priority(self):
        rooms.HotelCombatTests.prepare_defense(self)
        draw(self.image, 2, 92)
        self.task.config[combat.ATTACK] = False
        self.assertEqual(self.play([(0,'combat'), (.1,'parry'), (.2,'parry'), (.3,'dodge'), (.4,'dodge'),
                                    (.5,'combat'), (.6,'win')]), ['right','shift'])
        for module, method in ((combat.finisher, 'find'), (combat.fight_icon, 'cleared')):
            self.events.clear()
            with patch.object(module, method, new=lambda frame: True):
                self.assertEqual(self.play([(0,'combat'), (.1,'combat'), (.2,'win')]), [])

    def test_disabled_parry_still_blocks_support(self):
        self.task.config[combat.ATTACK] = False
        self.assertEqual(self.play([(0,'combat'), (.1,'parry'), (.2,'parry'), (.3,'win')]), [])

    def test_dodge_words_block_support_even_if_auto_dodge_is_off(self):
        rooms.HotelCombatTests.prepare_defense(self)
        draw(self.image, 2, 92)
        self.task.config.update({combat.ATTACK: False, rooms.hotel_fight.DODGE: False})
        self.assertEqual(self.play([(0,'combat'), (.1,'dodge'), (.2,'dodge'), (.3,'win')]), [])

    def test_each_skill_switch_works_on_its_own(self):
        for option, key in (('大招 Q', 'q'), ('技能 E', 'e')):
            self.events.clear()
            self.task.config.update({'大招 Q': False, '技能 E': False, option: True, combat.ATTACK: False,
                                     '自动放支援技': False})
            with (patch.object(combat, 'any_ultimate', new=lambda *_: (True, False)),
                  patch.object(combat, 'any_skill', new=lambda *_: (True, False))):
                self.assertEqual(self.play([(0,'combat'), (.1,'combat'), (.2,'win')]), [key])

    def test_manual_skills_through_room_player(self):
        self.task.config.update({'大招 Q': True, '技能 E': True, '自动放支援技': False})
        with (patch.object(combat, 'any_ultimate', new=lambda *_: (True, False)),
              patch.object(combat, 'any_skill', new=lambda *_: (True, False))):
            self.assertEqual(self.play([(i/10,'combat') for i in range(10)]+[(1.,'win')]), ['q','e','left'])

    def test_held_digit_is_not_pressed_or_released(self):
        api = SimpleNamespace(GetAsyncKeyState=lambda vk: 0x8000 if vk == 52 else 0)
        native = SimpleNamespace(clickable=lambda: None)
        with patch.dict('sys.modules', win32api=api, win32gui=SimpleNamespace()):
            with self.assertRaisesRegex(RuntimeError, '手动技能'):
                combat.send_action(native, combat.Attack('4', '4 号支援技'), lambda: None)
