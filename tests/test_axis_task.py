"""「打轴」这一项：什么时候显示提示条、什么时候让程序接手、两种打法怎么共用进度，以及左下角轮盘的识别。"""
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

try:
    import numpy as np
    import win32api  # noqa: F401
    from src.tasks import AxisTask as module
    from src.tasks.AssistTask import AxisTask, FIGHT_LOST, CombatAssist
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')
from src import axis_overlay
from src.daily_flow import axis
from src.daily_flow.modules import team_wheel

TEXT = '队伍: 灰姑娘, 汀思黎\n灰姑娘 技能, 普攻 3秒\n汀思黎 技能, 普攻 2秒'
FIGHT = dict(page='combat', timed=True, skill_ready=True, skill_dim=False, ultimate_ready=False, ultimate_dim=False)


def make(cls):
    task = cls(executor=MagicMock(scene=None, trigger_tasks=[]), app=None)
    task.config, task.info = dict(task.default_config), {}
    task.info_set, task.log_info = lambda key, value: task.info.update({key: value}), lambda *_: None
    return task


class Case(unittest.TestCase):
    def setUp(self):
        self.now, self.state, self.slot, self.reason, self.simple = 100., dict(FIGHT), 1, '', True
        self.found = axis.parse(TEXT), ''
        player = SimpleNamespace(step=lambda *_: self.state)
        for target, name, value in (
                (module, 'monotonic', lambda: self.now), (module, 'chosen', lambda: self.found),
                (module.combat, 'Player', lambda **_: player), (module.combat, 'frame_hit', lambda *_: None),
                (module.fight_icon, 'simple_mode', lambda _: self.simple),
                (module.axis_keys, 'Watch', lambda *_, **__: MagicMock()),
                (team_wheel, 'active', lambda *_: self.slot), (team_wheel, 'charged', lambda _: False),
                (team_wheel, 'mismatch', lambda *_: self.reason)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(axis_overlay.hide)
        self.task = make(AxisTask)

    def frames(self, seconds, page=None, step=.1):
        """过一段时间，每帧看一次；返回程序想不想接手。"""
        self.state = dict(FIGHT, page=page) if page else dict(FIGHT)
        end, wants = self.now+seconds, []
        while self.now < end-1e-6:
            self.now += step
            wants.append(self.task.seen(None))
        return wants


class ReminderTests(Case):
    def test_opening_ends_without_marks_until_the_next_fight(self):
        self.found = axis.parse('队伍: 灰姑娘\n[启动]\n1 技能, 绝技, 等待 0.2秒'), ''
        for _ in range(2):
            self.frames(.3)
            self.assertEqual(self.task.view().n, 1)
            self.task.pressed('q', self.now)
            self.assertEqual(self.task.view().missed, 1)
            self.now += .3
            for key in ('e', 'shift', '1', 'lmb'):
                self.task.pressed(key, self.now)
                self.task.released(key, self.now+.05)
            self.frames(.2, 'unknown')
            self.frames(.3)
            self.assertEqual(self.task.view(), axis_overlay.View(None, words='启动打完了，后面自己打'))
            self.frames(.2, 'settlement')
            self.assertIsNone(self.task.view())

    def test_only_the_choice_and_program_switches_are_shown_first(self):
        self.assertFalse(self.task.default_config['_enabled'])
        self.assertEqual(self.task.config[module.WHO], module.SELF)  # 默认不发送任何输入
        self.assertEqual(self.task.config_type[module.WHO]['sub_configs'],
                         {module.PROGRAM: [module.combat.OPTIONAL['parry'], module.combat.OPTIONAL['dodge']]})
        self.assertNotIn('大招 Q', self.task.default_config)

    def test_strip_follows_the_player_and_closes_after_the_fight(self):
        self.assertIsNone(self.task.view())
        self.frames(.3)
        self.assertEqual(self.task.view().n, 1)  # 1 号位已经在场
        self.task.pressed('q', self.now)
        self.assertEqual((self.task.view().wrong, self.task.view().words), (self.now, '按错了，该按技能'))
        self.now += module.SHOWN+.01
        self.assertIsNone(self.task.view().wrong)
        self.task.pressed('e', self.now)
        self.assertEqual(self.task.view().n, 2)
        self.frames(5, 'unknown')  # 大招演出
        self.assertEqual(self.task.view().n, 2)
        self.frames(.2, 'cleared')
        self.assertIsNone(self.task.view())
        self.frames(.2)  # 又来一波：接着原来的位置
        self.assertEqual(self.task.view().n, 2)
        self.frames(.2, 'settlement')
        self.assertIsNone(self.task.view())
        self.frames(.2)  # 下一场从头开始
        self.assertEqual(self.task.view().n, 1)
        self.frames(FIGHT_LOST+1, 'unknown')
        self.assertIsNone(self.task.view())

    def test_reconnect_keeps_the_current_step(self):
        self.frames(.3)
        self.task.pressed('e', self.now)
        self.assertEqual(self.task.view().n, 2)
        self.task.on_foreground, self.task.picture = lambda: True, lambda: '画面'
        with (patch.object(module, 'f10_down', return_value=False),
              patch.object(module.reconnect, 'is_reconnecting', side_effect=[True, False, True])):
            self.task.run()
            self.assertIsNone(self.task.view())
            self.now += 10
            self.task.run()
            self.assertEqual(self.task.view().n, 2)
            self.assertFalse(self.task._follow.held)
            self.task.run()
            self.now += 70
            from src.daily_flow.window_retry import INTERRUPTIONS
            self.addCleanup(INTERRUPTIONS.clear)
            with self.assertRaises(module.reconnect.NetworkTimeout):
                self.task.run()

    def test_reminder_never_sends_input(self):
        self.task.on_foreground, self.task.picture = lambda: True, lambda: 'frame'
        self.task.engage = MagicMock()
        with patch.object(win32api, 'GetAsyncKeyState', return_value=1):
            for _ in range(30):
                self.now += .1
                self.task.run()
        self.task.engage.assert_not_called()
        self.task.executor.pause.assert_not_called()
        self.assertEqual(self.task.view().n, 1)

    def test_reconnect_does_not_finish_a_hold_without_the_key(self):
        self.found = axis.parse('队伍: 灰姑娘\n灰姑娘 长按技能 2秒, 普攻 3秒'), ''
        self.frames(.3)
        self.task.pressed('e', self.now)
        self.task.on_foreground, self.task.picture = lambda: True, lambda: '画面'
        with (patch.object(module, 'f10_down', return_value=False),
              patch.object(module.reconnect, 'is_reconnecting', side_effect=[True, False])):
            self.task.run()
            self.now += 10
            self.task.run()
        self.frames(2.1)
        self.assertEqual(self.task.view().n, 1)

    def test_reminder_stops_listening_before_pause_without_reloading_assists(self):
        self.frames(.3)
        self.assertIsNotNone(self.task.view())
        events = []
        self.task._keys.stop.side_effect = lambda: events.append('stop')
        self.task.on_foreground = lambda: True
        self.task.picture = lambda: self.fail('按下 F10 后不应继续读帧')
        self.task.executor.pause.side_effect = lambda: events.append(('pause', self.task.view()))
        with patch.dict(sys.modules, {'src.tasks.AssistTask': None}), \
                patch.object(win32api, 'GetAsyncKeyState', return_value=-32768) as key:
            self.assertFalse(self.task.run())
        key.assert_called_once_with(0x79)
        self.assertEqual(events, ['stop', ('pause', None)])
        self.assertEqual(self.task.info['状态'], '已按 F10 停止实时辅助')

    def test_program_still_checks_f10_once_before_reading_a_frame(self):
        self.task.config[module.WHO] = module.PROGRAM
        self.task.on_foreground = lambda: True
        self.task.picture = lambda: self.fail('按下 F10 后不应继续读帧')
        self.task._hits = 1
        with patch.object(win32api, 'GetAsyncKeyState', return_value=0x8000) as key:
            self.assertFalse(self.task.run())
        key.assert_called_once_with(0x79)
        self.task.executor.pause.assert_called_once_with()
        self.assertEqual(self.task._hits, 0)
        self.assertEqual(self.task.info['状态'], '已按 F10 停止实时辅助')

    def test_losing_focus_breaks_the_pair_of_combat_frames(self):
        self.task.on_foreground = lambda: False
        self.task._hits = 1
        self.task.run()
        self.assertEqual(self.task._hits, 0)

    def test_missing_axis_and_wrong_team_turn_the_strip_grey(self):
        self.found = None, module.NO_AXIS
        self.assertFalse(any(self.frames(3)))
        self.assertEqual((self.task.view().words, self.task.view().off), (module.NO_AXIS, True))
        self.task.finish()
        self.found, self.reason = (axis.parse(TEXT), ''), '2 号位是库拉蒂，轴里写的是汀思黎'
        self.assertFalse(any(self.frames(3)))  # 队伍不对，程序也不接手
        self.assertEqual((self.task.view().words, self.task.view().off), (self.reason, True))
        self.task.pressed('e', self.now)
        self.assertEqual(self.task.view().n, 1)


class ProgramTests(Case):
    def play(self, run_combat, clock=None):
        self.task.config[module.WHO] = module.PROGRAM
        with patch('src.daily_flow.axis_sender.perf_counter', clock or (lambda: self.now)), \
                patch.object(module, 'ActionJournal', lambda: SimpleNamespace(assert_clear=lambda: None)), \
                patch.object(module.axis_keys.Hands, '__enter__', lambda hands: hands), \
                patch.object(module.axis_keys.Hands, '__exit__', lambda *_: None), \
                patch.object(module.combat, 'run_combat', autospec=True, side_effect=run_combat):
            return self.task.engage(None, None)

    def test_program_waits_for_defence_then_takes_the_remaining_taps(self):
        self.found = axis.parse('队伍: 灰姑娘\n1 普攻 4下 0.8秒 第2下起算数, 等待 1秒'), ''
        self.frames(.2)
        for _ in range(2):
            self.task.pressed('lmb', self.now)
            self.task.released('lmb', self.now+.05)
            self.now += .1
        self.task.pressed('rmb', self.now)
        self.assertFalse(any(self.frames(1.2)))
        self.task._listen(False)
        with patch.object(module.axis_keys, 'Watch') as watch:
            self.task._listen(True)
            self.assertEqual(watch.call_args.kwargs, dict(held={'rmb'}, right=True))
        self.task.released('rmb', self.now)
        self.assertTrue(all(self.frames(.2)))

        def fight(*_, choose_attack, **__):
            events = choose_attack(None, self.state, self.now)
            self.assertEqual([e.key for e in events if e.down], ['left', 'left'])
            return '结束'

        self.play(fight)

    def test_last_poll_from_the_reminder_cannot_take_the_program_shift(self):
        self.found = axis.parse('队伍: 灰姑娘\n1 闪避, 普攻 1秒'), ''
        self.frames(.2)

        def fight(*_, **__):
            self.task.pressed('shift', self.now)
            self.task.released('shift', self.now+.05)
            self.assertEqual(self.task.view().n, 1)
            return '结束'

        self.play(fight)

    def test_strip_uses_wall_time_after_network_wait(self):
        self.frames(.3)

        def fight(*_, choose_attack, **kwargs):
            before = self.now
            self.now += 10
            choose_attack(None, self.state, before)
            self.assertIsNotNone(self.task.view())
            return '战斗画面消失'

        self.play(fight)

    def test_only_a_key_sent_for_this_step_counts_after_reconnect(self):
        spent = module.reconnect._spent
        self.addCleanup(spent.reset, spent.set(0.))
        for step, key in ((1, 'e'), (3, '2')):
            for sent in (False, True):
                with self.subTest(key=key, sent=sent):
                    self.task.finish()
                    self.frames(.3)

                    def fight(*_, choose_attack, **kwargs):
                        self.task._play.track.n = step
                        now = module.reconnect.task_clock(module.monotonic)
                        self.task.sleep = lambda seconds: setattr(self, 'now', self.now + seconds)
                        end = self.now + 10
                        module.reconnect.wait(self.task, lambda: True if self.now >= end else None,
                                              lambda: None, clock=module.monotonic)
                        self.now += .1
                        events = choose_attack(None, self.state, now())
                        if key == 'e':
                            self.now += .2  # 等角色站稳
                            events = choose_attack(None, self.state, now())
                        self.assertEqual((events[0].key, events[0].down), (key, True))
                        if sent:
                            self.task._play.reached(events[0])
                        raise RuntimeError('检测到手动操作键盘或鼠标')

                    with self.assertRaisesRegex(RuntimeError, '手动'):
                        self.play(fight)
                    self.assertEqual(self.task.view().n, step + sent)

    def test_dark_skill_at_takeover_is_still_dark_after_reconnect(self):
        self.frames(.3)

        def fight(*_, choose_attack, person, **kwargs):
            before = self.now
            self.now += 10
            choose_attack(None, dict(self.state, skill_ready=False, skill_dim=True), before)
            person.keys.append(('e', True, self.now))
            raise RuntimeError('检测到手动操作键盘或鼠标')

        with self.assertRaisesRegex(RuntimeError, '手动'):
            self.play(fight)
        self.assertEqual(self.task.view().n, 1)
        self.assertIn('还没好', self.task.view().words)

    def test_interrupted_hold_is_not_a_completed_skill_at_takeover(self):
        self.found = axis.parse('队伍: 灰姑娘\n灰姑娘 长按技能 2秒, 普攻 3秒'), ''
        self.frames(.3)

        def fight(*_, choose_attack, sender, **kwargs):
            choose_attack(None, self.state, self.now)
            self.now += .2
            pressed = choose_attack(None, self.state, self.now)[0]
            self.assertEqual((pressed.key, pressed.down), ('e', True))
            self.task._play.reached(pressed)
            sender.pause()
            self.now += 10  # 重连时已松键，玩家在等待中接管
            raise RuntimeError('检测到手动操作键盘或鼠标')

        with self.assertRaisesRegex(RuntimeError, '手动'):
            self.play(fight)
        self.assertEqual(self.task.view().n, 1)

    def test_axis_finisher_has_priority_over_automatic_pursuit(self):
        from tests.test_finisher import FinisherTest
        self.found = axis.parse('队伍: 灰姑娘\n1 处决, 处决, 普攻 3秒'), ''
        self.task.config[module.combat.FINISH] = True
        self.frames(.1)
        red, missing = FinisherTest().prompt(), FinisherTest().prompt(ring=0)

        def run_combat(*_, player, choose_attack, **__):
            self.assertFalse(player().options(self.task)[module.combat.FINISH])
            moves = []
            for n in range(16):
                state = dict(self.state, bridged=n == 3)
                frame = red if n in (3, 4) or n >= 6 else missing
                self.now += .1
                moves.append(choose_attack(frame, state, self.now))
            self.assertEqual([n for n, move in enumerate(moves) if any(e.down and e.key == 'f' for e in move)], [7])
            return '结束'

        self.play(run_combat)
        self.assertTrue(self.task.config[module.combat.FINISH])

    def test_waits_for_the_team_check(self):
        self.assertEqual(self.frames(.3), [False, True, True])
        self.task.finish()
        self.slot = None  # 看不清轮盘：不能一直等下去
        wants = self.frames(module.UNCHECKED+.5)
        self.assertAlmostEqual(wants.index(True)/10, module.UNCHECKED, delta=.15)
        self.state = dict(FIGHT, timed=False)
        self.assertFalse(self.task.seen(None))  # 没有倒计时的战斗不接手

    def test_who_description_mentions_timed_combat_only(self):
        self.assertIn('有倒计时', self.task.config_description[module.WHO])

    def test_untimed_combat_explains_reminder_only_in_program_mode(self):
        self.task.config[module.WHO] = module.PROGRAM
        statuses = []
        original = self.task.info_set
        self.task.info_set = lambda key, value: (original(key, value), key == '状态' and statuses.append(value))

        # 第 1 帧先不提示，避免开场倒计时晚一帧出现时误闪；连续 2 帧无倒计时再提示，且不重复刷日志。
        self.state = dict(FIGHT, timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertEqual((self.task.view().words, self.task.view().off), ('', False))
        self.assertEqual(statuses, [f'看到战斗，按「{self.found[0].name}」打轴'])

        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertEqual((self.task.view().words, self.task.view().off), (module.UNTIMED, False))
        self.assertEqual(len(statuses), 2)
        self.assertIn('无倒计时', statuses[-1])
        self.assertIn('有倒计时', statuses[-1])

        for _ in range(4):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual(len(statuses), 2)
        self.assertEqual(self.task.view().words, module.UNTIMED)

        # 按错键仍先提示按错，过期后恢复无倒计时提示。
        self.task.pressed('q', self.now)
        self.assertEqual((self.task.view().wrong, self.task.view().words), (self.now, '按错了，该按技能'))
        self.now += module.SHOWN+.01
        self.assertEqual((self.task.view().wrong, self.task.view().words), (None, module.UNTIMED))

        # 战斗中途切回只提醒，提示条和状态立即取消无倒计时说明；切回程序打时再恢复。
        self.task.config[module.WHO] = module.SELF
        self.assertEqual(self.task.view().words, '')
        self.now += .1
        self.task.watch(None, self.now)
        self.assertEqual(statuses[-1], f'看到战斗，按「{self.found[0].name}」打轴')

        self.task.config[module.WHO] = module.PROGRAM
        self.assertEqual(self.task.view().words, module.UNTIMED)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertIn('无倒计时', statuses[-1])

        # 后续识别到倒计时后，恢复正常接手；同一场里倒计时再被短暂遮挡或收尾消失，不再误报无倒计时。
        self.state = dict(FIGHT, timed=True)
        self.now += .1
        self.assertTrue(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')
        self.assertEqual(statuses[-1], f'看到战斗，按「{self.found[0].name}」打轴')

        count = len(statuses)
        self.state = dict(FIGHT, timed=False)
        for _ in range(3):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')
        self.assertEqual(len(statuses), count)

        # 结算后新开一场无倒计时战斗，重置计时状态并重新提示（结算帧不保留倒计时证据）。
        self.state = dict(FIGHT, page='settlement', timed=False)
        for _ in range(2):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertIsNone(self.task.view())
        self.state = dict(FIGHT, timed=False)
        for _ in range(2):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual((self.task.view().words, self.task.view().off), (module.UNTIMED, False))

    def test_untimed_notice_keeps_self_mode_clean_and_never_overrides_team_mismatch(self):
        # 「只提醒，我自己打」遇到无倒计时战斗不显示多余提示。
        self.state = dict(FIGHT, timed=False)
        for _ in range(4):
            self.now += .1
            self.task.watch(None, self.now)
        self.assertEqual((self.task.view().words, self.task.view().off), ('', False))
        self.assertEqual(self.task.info['状态'], f'看到战斗，按「{self.found[0].name}」打轴')

        # 队伍不匹配优先于无倒计时提示，状态和灰条都不被覆盖。
        self.task.finish()
        self.task.config[module.WHO] = module.PROGRAM
        self.reason = '2 号位是库拉蒂，轴里写的是汀思黎'
        self.state = dict(FIGHT, timed=False)
        for _ in range(4):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual((self.task.view().words, self.task.view().off), (self.reason, True))
        self.assertEqual(self.task.info['状态'], self.reason)

    def test_non_consecutive_untimed_frames_and_clock_sighting_do_not_false_trigger(self):
        self.task.config[module.WHO] = module.PROGRAM

        # 无倒计时 -> unknown -> 无倒计时：不连续的两帧不算连续两帧，不误报「程序不接手」。
        self.state = dict(FIGHT, timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.state = dict(FIGHT, page='unknown', timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.state = dict(FIGHT, timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')

        # 再来一帧连续无倒计时才触发提示。
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, module.UNTIMED)

        # 失焦时重置尚未满两帧的计数。
        self.task.finish()
        self.state = dict(FIGHT, timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.task.on_foreground = lambda: False
        self.assertFalse(self.task.run())
        self.task.on_foreground = lambda: True
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')

        # unknown 帧里 player.clock=True（已看到倒计时图标）后，不再误报无倒计时。
        self.task._player.clock = True
        self.state = dict(FIGHT, page='unknown', timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.task._player.clock = False
        self.state = dict(FIGHT, timed=False)
        for _ in range(3):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')

        # 开场前紧邻一帧先看到倒计时（unknown + clock=True），随后两帧战斗倒计时被遮挡，不误报无倒计时。
        self.task.finish()
        self.state = dict(FIGHT, page='unknown', timed=False)
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.task._player.clock = True
        self.now += .1
        self.assertFalse(self.task.seen(None))
        self.task._player.clock = False
        self.state = dict(FIGHT, timed=False)
        for _ in range(2):
            self.now += .1
            self.assertFalse(self.task.seen(None))
        self.assertEqual(self.task.view().words, '')

        # 程序打模式下 Assist.run() 因空帧、重连或未完成 QTE 跳过 seen() 时，也清零未满两帧计数。
        from src.tasks import AssistTask as assist
        self.task.on_foreground = lambda: True
        for name, frame_val, reconnecting, qte_busy in (
                ('empty_frame', None, False, False),
                ('reconnecting', 'frame', True, False),
                ('qte_unfinished', 'frame', False, True),
        ):
            with self.subTest(skip=name):
                self.task.finish()
                self.state = dict(FIGHT, timed=False)
                self.now += .1
                self.assertFalse(self.task.seen(None))
                self.task.picture = lambda val=frame_val: val
                with (patch.object(assist, 'f10_down', return_value=False),
                      patch.object(assist.reconnect, 'is_reconnecting', return_value=reconnecting),
                      patch.object(assist.qte, 'unfinished', return_value=qte_busy)):
                    self.assertFalse(self.task.run())
                self.now += .1
                self.assertFalse(self.task.seen(None))
                self.assertEqual(self.task.view().words, '')

    def test_player_takes_over_and_the_program_goes_on_from_the_arrow(self):
        self.frames(.3)
        moves = []
        reports = []
        self.task.log_info = reports.append

        def fight(seconds, error=None):
            def run_combat(*_, choose_attack, allow_manual_skills, **__):
                self.assertFalse(allow_manual_skills)
                for _ in range(round(seconds*10)):
                    self.now += .1
                    events = choose_attack(None, self.state, self.now)
                    moves.append(next((e.key for e in events if e.down and e.at == self.now), None))
                if error:
                    raise RuntimeError(error)
                return '战斗画面消失，已停止。共操作 9 次'
            return run_combat
        with self.assertRaisesRegex(RuntimeError, '手动'):
            self.play(fight(1.5, '检测到手动操作键盘或鼠标'))
        self.assertEqual(reports, [])
        self.assertEqual(moves[:4], [None, None, 'e', None])  # 等人站稳，按一下，再停一下
        self.assertIn('left', moves)
        self.assertEqual(self.task.view().n, 2)
        self.task.pressed('2', self.now)  # 玩家接着打，箭头跟着走
        self.assertEqual(self.task.view().n, 4)
        moves.clear()
        self.slot = 2
        self.assertEqual(self.play(fight(.3)), '战斗结束，继续等下一场')
        self.assertEqual(moves, [None, None, 'e'])
        self.assertIsNone(self.task.view())
        self.assertEqual(len(reports), 1)
        self.assertTrue(reports[0].startswith('打轴计时：'))

    def test_skipped_person_is_explained_on_the_strip(self):
        self.frames(.3)

        def run_combat(*_, choose_attack, allow_manual_skills, **__):
            self.task._play.track.n = 3  # 该切到 2 号位，但怎么也切不过去
            while not self.task.view().words:
                self.now += .1
                choose_attack(None, self.state, self.now)
            self.assertIn('没能切到汀思黎', self.task.view().words)
            return '已识别目标完成，已停止单场任务'
        self.assertIn('目标完成', self.play(run_combat))


    def test_attack_follows_the_control_mode_of_the_game(self):
        """简化模式按住左键就会连招。经典模式按住只出重击：普攻一下一下点，蓄力才一直按住。"""
        self.found = axis.parse('队伍: 灰姑娘\n灰姑娘 普攻 1秒, 长按普攻 1秒'), ''
        from tests.test_axis_sender import Scheduled, Sim
        self.enterContext(patch.object(module, 'Sender', Scheduled))
        self.enterContext(patch.object(module.combat, '_cursor_covered', lambda _: False))

        def run_combat(*_, choose_attack, sender, **__):
            self.assertEqual(self.task.view().words, '' if simple else module.CLASSIC)
            sender.start(lambda: None)
            try:
                for _ in range(60):
                    sim.advance(sim.now+.04)
                    self.now = sim.now
                    choose_attack(None, self.state, self.now)
                    self.simple = False  # 看到过一次就算，后面几帧看不清不影响
            finally:
                sender.close()
            return '已识别目标完成，已停止单场任务'

        for simple in (True, False):
            self.simple = simple
            self.frames(.3)
            sim = Sim()
            sim.now = self.now
            with patch.object(module.combat, '_controller', lambda *a, **k: lambda key: (sim, key)), \
                    patch('src.daily_flow.axis_sender.Timer', sim.timer):
                self.play(run_combat, clock=lambda: sim.now)
            self.assertFalse(sim.down)
            spans = [round(b[0]-a[0], 3) for a, b in zip(sim.events[::2], sim.events[1::2])]
            if simple:
                self.assertEqual(spans[:2], [1., 1.])
            else:
                self.assertEqual(spans[:11], [.05]*10+[1.])
                self.assertEqual([round(t-sim.events[0][0], 2) for t, _, _ in sim.events[:20:2]],
                                 [i/10 for i in range(10)])


class CombatTests(unittest.TestCase):
    def play(self, sequence, moves, apart=1):
        """apart：两帧相隔是平常的几倍。"""
        from tests import test_combat_entries as entries, test_combat_parry_timing as timing
        self.asked = []
        moves = iter(moves)

        def choose(frame, state, now):
            self.asked.append(now)
            attack = module.combat.Attack
            return {'attack': attack('left', '左键普攻', .1), 'tap': attack('left', '左键普攻', .05),
                    'charge': attack('left', '长按左键', .3), 'hold_skill': attack('e', '长按 E', .3),
                    'idle': None, '1': attack('1', '打轴 1'), 'e': attack('e', '打轴 E')}[next(moves, 'hold_skill')]

        config = make(AxisTask).config
        options = dict(choose_attack=choose, allow_manual_skills=False)
        with patch.object(entries, 'call_options', return_value=options), \
                patch.object(timing, 'BUTTONS', timing.BUTTONS | {'1'}):
            return entries.play('独立战斗', [(t*apart, kind) for t, kind in entries.frames(sequence)], config=config)

    def test_axis_replaces_attack_only_and_prompts_come_first(self):
        from tests.test_combat_entries import answers, spans
        sequence = '9A 6P 6A 6D 6A'
        sim, result, info = self.play(sequence, ['attack', 'attack', '1', 'idle', 'e'])
        self.assertIsInstance(result, str)
        self.assertEqual([k for _, k in answers(sim)], ['right', 'shift'])
        for key, start, end in spans(sequence):
            pressed = next(t for t, k in answers(sim) if k == key)
            self.assertFalse([t for t in self.asked if pressed <= t < end])
            self.assertTrue([t for t, kind, k in sim.events if kind == 'up' and k == 'e' and start <= t <= pressed])
        self.assertEqual([k for _, kind, k in sim.events if kind == 'down'][:4], ['left', '1', 'e', 'e'])
        self.assertFalse(sim.down)
        self.assertIn('左键按下 1 次', info['普攻统计'])
        self.assertIn('技能 E：尝试0', info['技能回执'])

    def test_changing_held_key_releases_the_old_one_and_idle_stops(self):
        sim, result, info = self.play('10A', ['attack']*2 + ['hold_skill']*3 + ['attack']*2 + ['idle']*3)
        self.assertIsInstance(result, str)
        self.assertEqual([(kind, k) for _, kind, k in sim.events],
                         [(kind, k) for k in ('left', 'e', 'left') for kind in ('down', 'up')])
        self.assertFalse(sim.down)
        self.assertEqual([v for k, v in info.history if k == '上次操作意图'], ['左键普攻'])  # 按住的键只记第一次

    def test_held_keys_stay_down_between_slow_frames(self):
        """4K 时两眼相隔约 0.16 秒。蓄力和技能长按中途松开就白按了。"""
        for move, key in (('charge', 'left'), ('hold_skill', 'e')):
            sim, result, _ = self.play('12A', [move]*8+['idle']*3, apart=4)
            self.assertIsInstance(result, str)
            self.assertEqual([(kind, k) for _, kind, k in sim.events], [('down', key), ('up', key)])
            self.assertGreater(sim.events[1][0]-sim.events[0][0], 1.)

    def test_taps_are_short_and_separate(self):
        for apart in (1, 4):
            sim, _, _ = self.play('19A', ['tap', 'idle', 'idle']*6, apart=apart)
            down, up = ([t for t, kind, _ in sim.events if kind == name] for name in ('down', 'up'))
            self.assertEqual((len(down), len(up)), (6, 6))
            self.assertLessEqual(max(b-a for a, b in zip(down, up)), .051)


class SwitchTests(unittest.TestCase):
    def test_first_workshop_copy_waits_for_a_choice(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as folder:
            store = axis.Store(folder)
            found = axis.parse(TEXT)
            store.save(found)
            store.use('')
            with patch.object(axis, 'Store', return_value=store):
                self.assertEqual(module.chosen(), (None, module.NO_AXIS))
                store.use(found.name)
                self.assertEqual(module.chosen(), (found, ''))

    def test_unfinished_restore_does_not_start_an_axis(self):
        with patch.object(module.axis_local, 'recover', side_effect=PermissionError):
            self.assertEqual(module.chosen(), (None, module.NO_AXIS))

    def test_running_copy_is_held_until_finish_even_if_choice_changes(self):
        from tempfile import TemporaryDirectory
        from src import axis_local
        with TemporaryDirectory() as folder:
            store = axis.Store(folder)
            name = store.save(axis.parse(TEXT))
            axis_local.mark(store.folder / (name+'.axis'), '1'*32)
            store.use(name)
            task = make(AxisTask)
            with patch.object(axis, 'Store', return_value=store):
                task._start(1)
                store.use('')
                self.assertEqual(axis_local.playing, '1'*32)
                task.finish()
                self.assertEqual(axis_local.playing, '')

    def test_only_one_of_them_is_on(self):
        ours, fight = make(AxisTask), make(CombatAssist)
        for task in (ours, fight):
            task.executor.trigger_tasks = [ours, fight]
        fight.enable()
        ours.enable()
        self.assertEqual((ours.enabled, fight.enabled), (True, False))
        fight.enable()
        self.assertEqual((ours.enabled, fight.enabled), (False, True))


class OverlayTests(unittest.TestCase):
    def test_huginn_uses_his_own_picture_or_text(self):
        from tempfile import TemporaryDirectory
        from PySide6.QtGui import QImage
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(axis_overlay, 'AVATARS', folder))
        axis_overlay.avatar.cache_clear()
        self.addCleanup(axis_overlay.avatar.cache_clear)
        image = QImage(8, 8, QImage.Format_RGB32)
        image.fill(0xff0000)
        image.save(str(folder / 'detective-muninn.png'))
        self.assertIsNone(axis_overlay.avatar('海基'))
        image.fill(0x0000ff)
        image.save(str(folder / 'detective-huginn.png'))
        axis_overlay.avatar.cache_clear()
        found = axis.parse('队伍: 海基\n侦探 普攻 1秒')
        self.assertEqual(axis.parse(axis.dump(found)), found)
        self.assertEqual(axis_overlay.avatar(found.team[0]).toImage().pixelColor(0, 0).blue(), 255)
        self.assertEqual(axis_overlay.avatar('雾宁').toImage().pixelColor(0, 0).red(), 255)
        with self.assertRaisesRegex(axis.AxisError, '重复'):
            axis.parse('队伍: 海基, 雾宁\n侦探 普攻 1秒')

    def test_tile_names_fit_the_editor_and_the_small_strip(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        found = axis.parse('队伍: 灰姑娘\n1 奇袭, 长按技能 9.99秒, 长按普攻 1秒, 普攻到充满')

        class Painter(QPainter):
            def drawText(painter, box, flags, words):
                shown = painter.transform().mapRect(QRectF(box))
                if shown.top() > size/2:
                    labels.append(words)
                    self.assertLessEqual(painter.fontMetrics().horizontalAdvance(words), box.width()+1, words)
                    self.assertGreaterEqual(shown.left(), 0, words)
                    self.assertLessEqual(shown.right(), size, words)
                return super().drawText(box, flags, words)

        for size in (68, 80*axis_overlay.SMALL):
            labels = []
            image = QImage(74, 74, QImage.Format_ARGB32)
            with Painter(image) as painter:
                for step in found.loop:
                    axis_overlay.paint_tile(painter, QRectF(0, 0, size, size), step, 1, found.team)
            self.assertEqual(labels, ['奇袭技', '技能长按9.99秒', '蓄力1秒', '普攻到充满'])
        app.processEvents()

    def test_only_the_current_note_is_drawn_below_the_strip(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        found = axis.parse('队伍: 灰姑娘\n1 奇袭{满环}, 处决{<b>红圈</b>}, 普攻 2秒')

        def draw(view):
            image = QImage(563, 100, QImage.Format_ARGB32)
            image.fill(0)
            with QPainter(image) as painter, patch.object(axis_overlay, 'paint_words', wraps=axis_overlay.paint_words) as words:
                axis_overlay.paint_strip(painter, 563, 80, view)
            return image, [call.args[1] for call in words.call_args_list]

        plain = axis.replace(found, loop=tuple(axis.replace(s, note='') for s in found.loop))
        self.assertEqual(draw(axis_overlay.View(found, 2)), draw(axis_overlay.View(plain, 2)))
        for n in (0, 1):
            image, words = draw(axis_overlay.View(found, n))
            self.assertEqual(words, [axis.how(found.at(n), found.team), found.at(n).note])
            before, _ = draw(axis_overlay.View(plain, n))
            self.assertEqual(image.copy(0, 0, 563, 80), before.copy(0, 0, 563, 80))
            self.assertNotEqual(image, before)
        app.processEvents()

    def test_strip_uses_supported_client_sizes(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        gui = SimpleNamespace(IsWindow=lambda _: True, IsIconic=lambda _: False, IsWindowVisible=lambda _: True,
                              ClientToScreen=lambda _, point: point, WindowFromPoint=lambda _: 7, GetAncestor=lambda h, _: h)
        with patch.dict('sys.modules', win32gui=gui):
            strip = axis_overlay._build_widget(lambda: 7)
            strip.timer.stop()
            for size in ((1280, 720), (1920, 1080), (2560, 1440), (3840, 2160), (1920, 1200), (960, 540)):
                with self.subTest(size=size):
                    gui.GetClientRect = lambda _: (0, 0, *size)
                    self.assertEqual(strip._place() is not None, size not in ((1920, 1200), (960, 540)))
            strip.deleteLater()
            app.processEvents()

    def test_untimed_words_fit_inside_small_high_dpi_strip(self):
        import os
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PySide6.QtGui import QImage, QPainter
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        # 1280x720 客户区在 200% Windows 缩放下的逻辑尺寸约为 282x40。
        long_note = '一二三四五六七八九十一二三四五六七八九十'
        found = axis.parse(
            f'队伍: 灰姑娘, 汀思黎, 馨西亚二世\n'
            f'3 普攻 4下 0.8秒 第2下起算数, 绝技, 普攻 4下 0.8秒 第2下起算数{{{long_note}}}'
        )
        for step, words, width in (
                (0, module.UNTIMED, 282),
                (1, module.UNTIMED, 282),
                (3, module.UNTIMED, 282),
                (3, module.CLASSIC, 282),
                (3, module.CLASSIC, 180),  # 任何字体下第一行都放不下，强制走提示与备注合并省略分支
        ):
            with self.subTest(step=step, words=words, width=width):
                edges = []
                real = axis_overlay.paint_words

                def capture(*args, **kwargs):
                    right = real(*args, **kwargs)
                    edges.append((args[1], right))
                    return right

                image = QImage(width, 50, QImage.Format_ARGB32)
                image.fill(0)
                with QPainter(image) as painter, patch.object(axis_overlay, 'paint_words', side_effect=capture):
                    axis_overlay.paint_strip(painter, width, 40, axis_overlay.View(found, step, words=words))
                self.assertTrue(any(words in text for text, _ in edges))
                for text, right in edges[1:]:
                    self.assertLessEqual(right, width, msg=text)
                if width == 180:
                    self.assertEqual(len(edges), 2)
                    self.assertIn(long_note, edges[-1][0])
        app.processEvents()


class ClassicScreenTests(unittest.TestCase):
    """经典模式的战斗画面：右侧没有「简化模式」一行，其余和简化模式相同。用随包的识别图拼，走真实识别。"""
    ASSETS = Path(__file__).resolve().parents[1]/'assets'

    @classmethod
    def setUpClass(cls):
        from ok.feature.FeatureSet import FeatureSet
        cls.features = FeatureSet(False, str(cls.ASSETS/'features.json'), 0, 0, template_folder=str(cls.ASSETS/'templates'))

    def screen(self, slot, dx, simple=False, skill=True):
        import cv2
        found = np.random.default_rng(7).integers(40, 70, (1080, 1920, 3), np.uint8)
        names = ['combat_clock', 'fight_icon', 'combat_e_key', 'combat_lock_hint', 'combat_guard_hint', 'combat_shift']
        for name in names+['combat_e_lit']*skill+['fight_simple']*simple:
            path = next((self.ASSETS/'templates').glob(f'sp_auto_{name}_1920x1080_*.png'))
            x, y = map(int, re.search(r'_(\d+)_(\d+)\.png$', path.name).groups())
            picture = cv2.imread(str(path))
            x += (0 if x < 1700 else dx-60 if name == 'fight_simple' else dx)  # 这张图取自靠右的那种布局
            found[y:y+picture.shape[0], x:x+picture.shape[1]] = picture
        for other in set(team_wheel.TAGS)-{slot}:
            tag, mask = team_wheel._tags()[other]
            x, y = team_wheel.TAGS[other]
            spot = found[y:y+team_wheel.SIZE, x:x+team_wheel.SIZE]
            spot[mask > 0] = tag[mask > 0][:, None]
        return found

    def test_reminder_follows_the_player_at_every_size(self):
        import cv2
        from src import resolution
        self.addCleanup(axis_overlay.hide)
        self.addCleanup(lambda: resolution._LAST_SOURCE.__setitem__(0, resolution.BASE))
        found = axis.parse('队伍: 灰姑娘, 汀思黎, 库拉蒂, 考狄莱\n库拉蒂 技能, 普攻 3秒\n考狄莱 技能, 普攻 3秒')
        for high in (2160, 1440, 1080, 720):
            for dx in (0, 60):  # 按键栏的两种位置
                with self.subTest(high=high, dx=dx), patch.object(module, 'chosen', lambda: (found, '')), \
                        patch.object(module.axis_keys, 'Watch', lambda *_, **__: MagicMock()):
                    task, now = make(AxisTask), 100.
                    task.executor.feature_set = self.features

                    def look(slot, **more):
                        frame = cv2.resize(self.screen(slot, dx, **more), (high*16//9, high), interpolation=cv2.INTER_CUBIC)
                        frame = resolution.normalize_frame(frame)
                        self.features.check_size(frame)
                        return frame, task.watch(frame, now)
                    for now, slot, key in ((100., 1, '3'), (100.5, 3, 'e'), (101., 3, 'lmb')):
                        frame, state = look(slot)
                        self.assertEqual((state['page'], state['timed'], state['skill_ready']), ('combat', True, True))
                        task.pressed(key, now)
                    self.assertFalse(module.fight_icon.simple_mode(frame))
                    self.assertEqual((task._follow.step.kind, task._follow.slot), ('attack', 3))
                    self.assertTrue(module.fight_icon.simple_mode(look(3, simple=True)[0]))


class WheelTests(unittest.TestCase):
    def frame(self, *slots, shift=(0, 0), disc=(60, 50, 45)):
        found = np.random.default_rng(3).integers(0, 90, (1080, 1920, 3), np.uint8)
        for slot in slots:
            tag, mask = team_wheel._tags()[slot]
            x, y = (a+b for a, b in zip(team_wheel.TAGS[slot], shift))
            spot = found[y:y+team_wheel.SIZE, x:x+team_wheel.SIZE]
            spot[mask > 0] = tag[mask > 0][:, None]
        x, y, r = team_wheel.DISC
        found[y-r:y+r+1, x-r:x+r+1] = disc
        return found

    def test_the_one_without_a_tag_is_on_the_field(self):
        for slot in range(1, 5):
            others = [n for n in range(1, 5) if n != slot]
            self.assertEqual(team_wheel.active(self.frame(*others)), slot)
            self.assertEqual(team_wheel.active(self.frame(*others, shift=(6, -5))), slot)
        self.assertEqual(team_wheel.active(self.frame(1), 2), 2)

    def test_unclear_frames_are_not_guessed(self):
        for slots in ((), (1,), (2, 3), (1, 2, 3, 4)):
            self.assertIsNone(team_wheel.active(self.frame(*slots)))

    def test_full_gauge_is_gold(self):
        self.assertTrue(team_wheel.charged(self.frame(disc=(110, 170, 210))))
        self.assertFalse(team_wheel.charged(self.frame()))
        self.assertFalse(team_wheel.charged(self.frame(disc=(230, 230, 235))))  # 白光


if __name__ == '__main__':
    unittest.main()
