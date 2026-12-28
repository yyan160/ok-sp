"""旅馆战斗子循环。模拟时钟、视觉命中与输入后端，不连接客户端。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import combat, hotel, hotel_fight, reward_ui
from tests.test_combat_entries import combat_clock


class HotelCombatTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        self.events = []
        self.window = SimpleNamespace(hwnd=7)
        self.native = SimpleNamespace(hwnd_window=self.window, target=7, size=(1920, 1080), check=Mock())
        executor = SimpleNamespace(feature_set=Mock(), method=SimpleNamespace(hwnd_window=self.window),
                                   check_enabled=Mock(), _last_frame_time=1.)
        executor.feature_set.check_size = lambda frame: True
        self.task = SimpleNamespace(executor=executor, info_set=Mock(), sleep=Mock(), ocr=Mock(return_value=()),
                                    config={'总超时（秒）': 90, combat.ATTACK: True,
                                            combat.SINGLE: True, '技能 E': True, '大招 Q': True})
        self.image = np.full((1080, 1920, 3), 255, np.uint8)

    def play(self, sequence):
        steps = iter(sequence)
        device = SimpleNamespace(press=lambda k: self.events.append((self.now, 'down', k)),
                                 release=lambda k: self.events.append((self.now, 'up', k)))
        hold = combat.AttackHold(timer_factory=Mock())

        def capture():
            self.now, self.scene = next(steps)
            if self.scene != 'stale':
                self.task.executor._last_frame_time += 1
            if self.scene == 'pause':
                self.task.executor.paused = True
            if self.scene == 'focus':
                self.native.check.side_effect = RuntimeError('失焦')
            if self.scene == 'repeat':
                return self.image
            if self.scene == 'settlement':
                self.image[731:796, 630:950] = 0
            return self.image.copy()  # 真实后端每次采集都分配新缓冲区（#69）

        def hit(frame, features, feature, threshold, *, scale=1.0):
            key = feature.name.removeprefix('sp_auto_combat_')
            self.assertNotIn(key, ('e_lit', 'q_key', 'q_lit', 'q_alt'))
            if self.scene == 'parry' and key == 'parry_bright':
                return 960, 720
            if self.scene in ('combat', 'single', 'dodge', 'parry'):
                if key == 'e_key':
                    return 1768, 897
                if key in ('objective', 'shift', 'e_lit', 'single_active'):
                    return 1, 1
            if self.scene in ('combat', 'clock', 'clock_cards', 'dodge', 'parry') and key == 'clock':
                return 1, 1
            if self.scene == 'cinematic' and key == 'cinematic':
                return 1, 1

        def read(frame, task, *region):
            self.assertIsNone(hold.release_call, '战后 OCR 前应已松键')
            return {('win', (790, 225, 1160, 373)): ('战斗胜利',),
                    ('fail', (815, 207, 1104, 279)): ('战斗失败',),
                    ('clock_cards', (1345, 29, 1479, 87)): ('查看礼宾卡',),
                    ('souvenir', (101, 45, 259, 94)): ('纪念品选择',),
                    ('cards', (1345, 29, 1479, 87)): ('查看催化剂',)}.get((self.scene, region), ())

        self.task.next_frame = capture
        with (combat_clock(lambda: self.now, lambda n: setattr(self, 'now', self.now+n)),
              patch.object(combat, 'AttackHold', return_value=hold),
              patch.object(combat, '_controller', return_value=lambda k: (device, k)),
              patch('src.daily_flow.template_match.unique_hit', new=hit),
              patch.object(hotel_fight, '_read', new=read)):
            return combat.run_combat(self.task, self.native, SimpleNamespace(assert_valid=Mock()),
                                     SimpleNamespace(assert_clear=Mock()), player=hotel_fight.RoomPlayer(task=self.task))

    def prepare_defense(self):
        self.task.executor.feature_set.feature_exists.side_effect = (
            lambda key: key != 'sp_auto_combat_dodge_prompt' and key not in {
                'sp_auto_' + part for part in (*combat.PARRY_PARTS, *combat.DODGE_PARTS)})
        self.task.config.update({hotel_fight.DODGE: True, combat.OPTIONAL['parry']: True})
        self.image[:] = 15
        self.image[694:716,940:980:3] = 220
        self.image[727:745,944:976:3] = 220
        self.words = [SimpleNamespace(name='Shift', y=62, center=lambda: (160, 82)),
                      SimpleNamespace(name='闪避', y=124, center=lambda: (160, 144))]
        self.task.ocr.side_effect = lambda **kw: self.words if self.scene == 'dodge' else ()

    def test_settlement_releases_attack_and_stops_at_once(self):
        from src.daily_flow.window_retry import INTERRUPTIONS
        self.addCleanup(INTERRUPTIONS.clear)
        self.task.ocr = lambda **kw: [SimpleNamespace(name='客房寻珍')]
        with self.assertRaisesRegex(RuntimeError, '这是终止结算确认，未提交，请手动处理'):
            self.play([(0, 'combat'), (.04, 'combat'), (.08, 'settlement'), (.6, 'win')])
        self.assertEqual(self.now, .08)
        self.assertEqual([e[1:] for e in self.events], [('down', 'left'), ('up', 'left')])

    def test_timed_combat_remembers_a_late_simple_mark(self):
        self.native.identity = 7
        with patch.object(combat.fight_icon, 'simple_mode', new=lambda frame: self.now == .04):
            self.play([(0, 'combat'), (.04, 'combat'), (.08, 'win')])
        self.assertTrue(hotel.battle_mode.simple_seen(self.task, self.native))

    def test_hotel_auto_defense_releases_attack_and_sends_once_per_prompt(self):
        self.prepare_defense()
        self.play([(0,'combat'), (.04,'combat'), (.08,'dodge'), (.14,'dodge'), (.20,'dodge'),
                   (.26,'parry'), (.31,'parry'), (.37,'parry'), (.41,'combat'), (.47,'combat'),
                   (.51,'combat'), (.57,'dodge'), (.63,'dodge'), (.7,'win')])
        self.assertEqual([e[1:] for e in self.events],
                         [(op, key) for key in ('left','shift','right','left','shift')
                          for op in ('down','up')])
        self.task.info_set.assert_any_call('Shift 派发次数', 2)
        self.task.info_set.assert_any_call('右键派发次数', 1)
        self.assertAlmostEqual(self.events[3][0] - self.events[2][0], .045)

    def test_stale_frame_releases_then_restarts_attack(self):
        self.play([(0, 'combat'), (.05, 'combat'), (.10, 'stale'),
                   (.15, 'combat'), (.20, 'combat'), (.25, 'win')])
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.10, 'up', 'left'),
                                       (.20, 'down', 'left'), (.25, 'up', 'left')])

    def test_stale_frame_breaks_defence_pair(self):
        for scene, key in (('dodge', 'shift'), ('parry', 'right')):
            with self.subTest(scene=scene):
                self.events.clear()
                self.prepare_defense()
                self.play([(0, scene), (.03, 'stale'), (.06, scene), (.11, scene), (.21, 'win')])
                self.assertEqual([event for event in self.events if event[1] == 'down'], [(.11, 'down', key)])

    def test_brief_prompt_dropout_does_not_restart_attack_or_count_twice(self):
        self.prepare_defense()
        self.play([(0, 'parry'), (.05, 'parry'), (.25, 'parry'), (.30, 'combat'),
                   (.35, 'parry'), (.40, 'combat'), (.45, 'combat'), (.50, 'combat'),
                   (.55, 'win')])
        # 与 main 的 PROMPT_CLEAR 一致：.35 最后一段提示，.40/.45 连续两帧消失且满 0.10 秒后恢复普攻。
        self.assertEqual([(t, k) for t, op, k in self.events if op == 'down'],
                         [(.05, 'right'), (.45, 'left')])
        self.task.info_set.assert_any_call('格挡统计', '提示 1 段，右键派发 1 次，格挡结果未核验')

    def test_defense_needs_two_recent_frames_after_capture_gap(self):
        for scene in ('parry', 'dodge'):
            with self.subTest(scene=scene):
                self.prepare_defense()
                self.play([(0, scene), (.30, scene), (.35, 'win')])
                self.assertEqual(self.events, [])

    def test_repeated_slow_ocr_releases_attack_and_returns_for_hud_recheck(self):
        self.prepare_defense()
        def slow_read(**kwargs):
            if self.scene == 'dodge':
                self.now += .3
                return self.words
            return ()
        self.task.ocr.side_effect = slow_read
        result = self.play([(0, 'combat'), (.05, 'combat'), (.1, 'dodge'), (25., 'dodge')])
        self.assertEqual(result, hotel_fight.HUD_TIMEOUT)
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.4, 'up', 'left')])
        self.task.info_set.assert_any_call('旅馆战斗帧统计', '识别过期 2 帧，连续战斗帧间隔超限 0 次')

    def test_isolated_combat_frames_cannot_extend_wait_indefinitely(self):
        result = self.play([(t, 'combat') for t in range(27)])
        self.assertEqual(result, hotel_fight.HUD_TIMEOUT)
        self.assertEqual(self.events, [])

    def test_single_frame_or_stale_dodge_never_sends_shift(self):
        self.prepare_defense()
        self.play([(0,'combat'), (.05,'dodge'), (.72,'dodge'), (.78,'win')])
        self.assertEqual(self.events, [])

    def test_dodge_requires_aligned_pair_and_ignores_side_hud(self):
        self.prepare_defense()
        self.scene = 'dodge'
        self.assertTrue(hotel_fight.read_dodge(self.image, self.task))
        self.words[1].name = '化解'
        self.assertFalse(hotel_fight.read_dodge(self.image, self.task))
        self.words[1].name = '闪避'
        self.words[1].center = lambda: (196, 144)
        self.assertFalse(hotel_fight.read_dodge(self.image, self.task))
        self.image[:,1700:] = 245
        self.image[:,880:1040] = 0
        self.task.ocr.reset_mock()
        self.assertFalse(hotel_fight.read_dodge(self.image, self.task))
        self.task.ocr.assert_not_called()

    def test_disabled_dodge_ignores_legacy_setting(self):
        self.prepare_defense()
        self.task.config.update({hotel_fight.DODGE: False, combat.OPTIONAL['dodge']: True})
        self.play([(0,'dodge'), (.05,'dodge'), (.1,'win')])
        self.task.ocr.assert_not_called()
        self.assertEqual([e[2] for e in self.events], ['left', 'left'])

    def test_animation_releases_and_requires_two_fresh_combat_frames(self):
        result = self.play([(0, 'combat'), (.05, 'combat'), (.1, 'cinematic'), (7, 'unknown'),
                            (8, 'combat'), (8.05, 'combat'), (8.1, 'win')])
        self.assertIn('胜利横幅', result)
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.1, 'up', 'left'),
                                       (8.05, 'down', 'left'), (8.1, 'up', 'left')])

    def test_clock_alone_extends_wait_without_input_or_authorizing_single_target(self):
        result = self.play([(0, 'combat'), (.05, 'clock'), (13, 'clock'), (14, 'single'),
                            (14.1, 'single'), (14.6, 'combat'), (14.65, 'combat'), (15, 'fail')])
        self.assertIn('失败', result)
        self.assertEqual(self.events, [(14.65, 'down', 'left'), (15, 'up', 'left')])

    def test_handoff_even_when_battle_ended_before_first_capture(self):
        self.assertIn('选卡', self.play([(0, 'cards')]))
        self.assertEqual(self.events, [])

    def test_residual_clock_cannot_mask_card_screen(self):
        result = self.play([(0, 'combat'), (.05, 'combat'), (.1, 'clock'), (.6, 'clock_cards')])
        self.assertIn('选卡', result)
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.1, 'up', 'left')])

    def test_missed_victory_banner_hands_off_souvenir_or_verified_door(self):
        self.assertIn('纪念品', self.play([(0, 'souvenir')]))
        with patch('src.daily_flow.modules.hotel_door._read', side_effect=[
                ('选择一扇门进入下一房间',), ('进度1/8', '辉煌岁月层级难度I'), ('辉煌岁月层级难度I',), ()]):
            self.assertIn('选门', self.play([(0, 'door')]))
        self.assertEqual(self.events, [])

    def test_hotel_does_not_require_manual_skill_icons(self):
        features = self.task.executor.feature_set
        features.feature_exists.side_effect = lambda name: name != 'sp_auto_combat_q_lit'
        self.assertIn('选卡', self.play([(0, 'combat'), (.05, 'combat'), (.1, 'cards')]))
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.1, 'up', 'left')])

    def test_clock_cannot_keep_unknown_battle_alive_forever(self):
        result = self.play([(0, 'combat'), (.05, 'combat'), (.1, 'clock'), (26, 'clock')])
        self.assertIn('未确认战斗结果', result)
        self.assertEqual(self.events, [(.05, 'down', 'left'), (.1, 'up', 'left')])

    def test_pause_and_lost_focus_release_before_any_further_input(self):
        for ending, reason in (('pause', '暂停'), ('focus', '失焦')):
            with self.subTest(ending=ending):
                self.task.executor.paused = False
                self.events.clear()
                with self.assertRaisesRegex(RuntimeError, reason):
                    self.play([(0, 'combat'), (.05, 'combat'), (.1, ending)])
                self.assertEqual(self.events, [(.05, 'down', 'left'), (.1, 'up', 'left')])

    def test_stall_requires_reconfirmation_and_resize_cannot_hide_duplicate(self):
        self.play([(0, 'combat'), (2, 'combat'), (2.1, 'cards')])
        self.assertEqual(self.events, [])
        self.image = self.image[:720, :1280]
        self.native.size = (1280, 720)
        with (patch('src.daily_flow.frame_gate.monotonic', new=lambda: self.now),
              self.assertRaisesRegex(RuntimeError, '重复的画面对象，停止输入')):
            self.play([(0, 'repeat'), (.05, 'repeat'), (2.1, 'repeat')])
        self.assertEqual(self.events, [])

    def test_hotel_reads_center_without_dodge_template_but_non_hotel_stays_strict(self):
        features = self.task.executor.feature_set
        features.feature_exists.side_effect = (
            lambda name: name not in ('sp_auto_combat_dodge_prompt', 'sp_auto_combat_dodge_key'))
        self.task.config = dict(self.task.config, **{combat.OPTIONAL['dodge']: True})
        result = self.play([(0, 'combat'), (.05, 'combat'), (.1, 'cards')])
        self.assertIn('选卡', result)
        self.task.info_set.assert_any_call('闪避提示', '随包模板，文字识别补充')
        with self.assertRaisesRegex(
                RuntimeError, '缺少已核验的预警模板：sp_auto_combat_dodge_prompt'):
            combat.prompt_regions(features, self.task.config)

    def test_boss_objective_accepts_general_hotel_boss_titles(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        for title, expected in (('击败雷可司·督察', True), ('击败暗影公爵', True),
                                ('击败A1-守卫·长名', True), ('', False), ('击败', False),
                                ('选择一扇门进入下一房间', False)):
            with self.subTest(title=title):
                objective = hotel.BossObjective(self.task)
                with (patch.object(hotel, 'monotonic', return_value=10.),
                      patch.object(hotel, '_read', return_value=(title,))):
                    self.assertIs(objective(frame), expected)
