"""「打轴」这一项：什么时候显示提示条、什么时候让程序接手、两种打法怎么共用进度，以及左下角轮盘的识别。"""
import re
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

    def test_reminder_never_sends_input(self):
        self.task.on_foreground, self.task.picture = lambda: True, lambda: 'frame'
        self.task.engage = MagicMock()
        with patch('src.tasks.AssistTask.f10_down', return_value=False):
            for _ in range(30):
                self.now += .1
                self.task.run()
        self.task.engage.assert_not_called()
        self.assertEqual(self.task.view().n, 1)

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
    def play(self, run_combat):
        self.task.config[module.WHO] = module.PROGRAM
        with patch.object(module, 'ActionJournal', lambda: SimpleNamespace(assert_clear=lambda: None)), \
                patch.object(module.axis_keys.Hands, '__enter__', lambda hands: hands), \
                patch.object(module.axis_keys.Hands, '__exit__', lambda *_: None), \
                patch.object(module.combat, 'run_combat', run_combat):
            return self.task.engage(None, None)

    def test_waits_for_the_team_check(self):
        self.assertEqual(self.frames(.3), [False, True, True])
        self.task.finish()
        self.slot = None  # 看不清轮盘：不能一直等下去
        wants = self.frames(module.UNCHECKED+.5)
        self.assertAlmostEqual(wants.index(True)/10, module.UNCHECKED, delta=.15)
        self.state = dict(FIGHT, timed=False)
        self.assertFalse(self.task.seen(None))  # 没有倒计时的战斗不接手

    def test_player_takes_over_and_the_program_goes_on_from_the_arrow(self):
        self.frames(.3)
        moves = []

        def fight(seconds, error=None):
            def run_combat(*_, choose_attack, allow_manual_skills, **__):
                self.assertFalse(allow_manual_skills)
                for _ in range(round(seconds*10)):
                    self.now += .1
                    moves.append(choose_attack(None, self.state, self.now))
                if error:
                    raise RuntimeError(error)
                return '战斗画面消失，已停止。共操作 9 次'
            return run_combat
        with self.assertRaisesRegex(RuntimeError, '手动'):
            self.play(fight(1.5, '检测到手动操作键盘或鼠标'))
        self.assertEqual(moves[:4], [None, None, module.combat.Attack('e', '打轴 E'), None])  # 等人站稳，按一下，再停一下
        self.assertIn(module.MOVES['attack'], moves)
        self.assertEqual(self.task.view().n, 2)
        self.task.pressed('2', self.now)  # 玩家接着打，箭头跟着走
        self.assertEqual(self.task.view().n, 4)
        moves.clear()
        self.slot = 2
        self.assertEqual(self.play(fight(.3)), '战斗结束，继续等下一场')
        self.assertEqual(moves, [None, None, module.combat.Attack('e', '打轴 E')])
        self.assertIsNone(self.task.view())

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
        """简化模式按住左键就会连招。经典模式按住只出重击：普攻一下一下点，长按普攻才一直按住。"""
        self.found = axis.parse('队伍: 灰姑娘\n灰姑娘 普攻 1秒, 长按普攻 1秒'), ''
        moves = []

        def run_combat(*_, choose_attack, **__):
            words.append(self.task.view().words)
            for _ in range(60):
                self.now += .04
                move = choose_attack(None, self.state, self.now)
                moves.append((self.now, self.task._play.track.step.kind, move))
                self.simple = False  # 看到过一次就算，后面几帧看不清不影响
            return '已识别目标完成，已停止单场任务'
        for simple in (True, False):
            self.simple, words = simple, []
            moves.clear()
            self.frames(.3)
            self.play(run_combat)
            used = {kind: {move for _, was, move in moves if was == kind} for kind in ('attack', 'charge')}
            if simple:
                self.assertEqual((words, used), ([''], dict.fromkeys(used, {module.MOVES['attack']})))
                continue
            self.assertEqual(words, [module.CLASSIC])
            self.assertEqual(used['attack'], {module.MOVES['tap'], None})
            self.assertEqual(used['charge'], {module.MOVES['charge']})
            taps = [t for t, _, move in moves if move == module.MOVES['tap']]
            self.assertGreater(len(taps), 7)
            self.assertGreaterEqual(min(b-a for a, b in zip(taps, taps[1:])), module.TAP)
            after = [move for (_, was, _), (_, kind, move) in zip(moves, moves[1:]) if (was, kind) == ('charge', 'attack')]
            self.assertEqual(after, [None])  # 蓄力打完先松开


class CombatTests(unittest.TestCase):
    def play(self, sequence, moves, apart=1):
        """apart：两帧相隔是平常的几倍。"""
        from tests import test_combat_entries as entries, test_combat_parry_timing as timing
        self.asked = []
        moves = iter(moves)

        def choose(frame, state, now):
            self.asked.append(now)
            return module.MOVES[next(moves, 'hold_skill')]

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
        """4K 时两眼相隔约 0.16 秒。蓄力和长按技能中途松开就白按了。"""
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
