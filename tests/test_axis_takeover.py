"""「程序打」时玩家抢手、松手后程序再接着打的整个过程。合成测试，不连接客户端。

真实代码：实时辅助的主循环、打轴任务、战斗循环和按键派发、原始输入的判断、按键轮询、跟着玩家走和程序出招。
只替换时钟、画面读数（谁在场、图标亮没亮）、玩家按键的来源，以及最底层的发送。
"""
from collections import deque
from contextlib import ExitStack, nullcontext
import time
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

try:
    import numpy as np
    import win32api  # noqa: F401
    from src.tasks import AssistTask as assist, AxisTask as module
except ImportError as error:
    raise unittest.SkipTest(f'需要 Windows 和 OK 运行库：{error}')
from src.daily_flow import axis, axis_keys, frame_gate, player_input, reconnect
from src.daily_flow.modules import combat, team_wheel
from tests.test_axis_sender import Scheduled
from tests.test_axis_task import make
from tests.test_combat_parry_timing import Sim

CODES = {**axis_keys.KEYS, 'w': 0x57}
FRAME, CHANGE, SCENE = .1, .15, 2.5  # 两帧相隔；切人后轮盘多久才变；大招演出多长
TWO = '队伍: 灰姑娘, 汀思黎\n灰姑娘 技能, 普攻 3秒\n汀思黎 技能, 普攻 3秒'
THREE = '队伍: 灰姑娘, 汀思黎, 考狄莱\n灰姑娘 技能, 普攻 3秒\n汀思黎 技能, 普攻 3秒\n考狄莱 绝技, 技能, 普攻 3秒'


class Fight(Sim):
    """一场模拟的战斗，从第 0 秒打到 seconds 秒。player：玩家按的键，(键, 第几秒按下, 按住几秒)。

    stays：技能放完图标仍亮着的位置，其余的人放完变暗 8 秒。打完看 log：(谁按的, 键, 按时谁在场)，不含左键。"""

    simple = True
    f10 = again = None  # 第几秒按住 F10 一下；第几秒重新开始，不写就一直停着

    def __init__(self, text, *player, seconds=9., stays=()):
        super().__init__()
        self.now, self.end, self.stays = 100., 100+seconds, stays
        self.script = deque(sorted((100+at+extra, i, key, not extra) for i, (key, at, held) in enumerate(player)
                                   for extra in (0, held)))
        self.slot, self.wheel, self.scene, self.dark = 1, (0., 1), 0., {}
        self.switched = 0.
        self.mine, self.touched, self.listener = set(), 0., None
        self.log, self.times, self.yields = [], [], 0
        self.task, self.device = make(assist.AxisTask), SimpleNamespace(press=self.press, release=self.release)
        self.task.config[module.WHO] = module.PROGRAM
        self.run(axis.parse(text))

    # 游戏 --------------------------------------------------------------
    def lit(self, key):
        return self.slot in self.stays and key == 'e' or self.now >= self.dark.get((self.slot, key), 0)

    def play(self, who, key):
        """这个键在游戏里的作用。"""
        self.touched = self.now
        if key in ('left', 'lmb', 'rmb', 'w'):
            return
        slot, works = self.slot, True
        if key in '1234':
            works = self.now-self.switched >= axis.SWITCH_APART-1e-6
            if works and int(key) != slot:
                self.slot, self.wheel, self.switched = int(key), (self.now+CHANGE, slot), self.now
        elif key in 'eq':
            works = self.lit(key)
            if works:
                self.dark[slot, key] = self.now+8
                self.scene = self.now+SCENE if key == 'q' else self.scene
        self.log.append((who, key if works else key+'没反应', slot))
        self.times.append(round(self.now-100, 2))

    def shown(self, *_):
        """左下角的轮盘显示谁在场：比真的换人慢一点。"""
        return self.wheel[1] if self.now < self.wheel[0] else self.slot

    def state(self, *_):
        if self.now < self.scene:
            return dict(page='unknown', label='演出')
        e, q = self.lit('e'), self.lit('q')
        return dict(page='combat', label='限时战斗', timed=True, layout=0, lock_hint=False, parry=False, dodge=False, recast=True,
                    skill_ready=e, skill_dim=not e, ultimate_ready=q, ultimate_dim=not q)

    # 按键 --------------------------------------------------------------
    def report(self, key, down, device):
        """系统把一次按键报给原始输入；助手自己按的没有设备句柄。"""
        if self.listener is not None:
            item = player_input._Input()
            item.header.device = device
            if key in ('left', 'lmb', 'rmb'):
                item.data.mouse.buttons = (4 if key == 'rmb' else 1) * (1 if down else 2)
            else:
                item.header.type = 1
                item.data.keyboard.key, item.data.keyboard.flags = CODES[key], not down
            self.listener.feed(item, self.now)

    def press(self, key):
        self.events.append((self.now, 'down', key))
        self.down.add(key)
        self.play('程序', key)
        self.report(key, True, None)

    def release(self, key):
        self.events.append((self.now, 'up', key))
        self.down.discard(key)
        self.touched = self.now
        self.report(key, False, None)

    def advance(self, until):
        while self.script and self.script[0][0] <= until:
            at, _, key, down = self.script.popleft()
            super().advance(at)
            (self.mine.add if down else self.mine.discard)(key)
            self.touched = self.now
            if down:
                self.play('玩家', key)
            self.report(key, down, 1)
            self.poll()
        super().advance(until)
        self.poll()

    def held(self, key):
        return key in self.mine or key in self.down or key == 'lmb' and 'left' in self.down

    def poll(self):
        """按键轮询线程看一遍。"""
        if self.task._keys is not None:
            self.task._keys._stop.wait.side_effect = False, True
            self.task._keys._loop()

    # 过程 --------------------------------------------------------------
    def picture(self):
        if self.now >= self.end:
            raise RuntimeError('活动已暂停，停止按键')
        self.advance(self.now+FRAME)
        self.task.executor._last_frame_time += 1
        return np.zeros((1080, 1920, 3), np.uint8)

    def run(self, found):
        window = SimpleNamespace(hwnd=7, visible_monitors=[])
        native = SimpleNamespace(hwnd_window=window, target=7, size=(1920, 1080), point=None, check=lambda: None,
                                 clickable=lambda: None, _wait_keys_clear=self.wait_clear, get_mouse_button=lambda key: key,
                                 _key_controller=lambda key: (self.device, key))
        self.task._executor = SimpleNamespace(
            feature_set=SimpleNamespace(feature_exists=lambda name: not name.endswith('_prompt'), check_size=lambda _: True),
            method=SimpleNamespace(hwnd_window=window), check_enabled=lambda check_pause=True: self.check(), _last_frame_time=1.,
            paused=False, pause=lambda: setattr(self.task._executor, 'paused', True),
            interaction=SimpleNamespace(on_run=lambda: None, foreground_input=lambda: native), trigger_tasks=[])
        self.task.next_frame = self.task.picture = self.picture
        self.task.sleep, self.task.on_foreground = lambda _: None, lambda: True
        system = {'win32api': SimpleNamespace(GetAsyncKeyState=lambda code: 0x8000 * any(
                      code == CODES[key] and self.held(key) for key in CODES)),
                  'win32gui': SimpleNamespace(GetCursorPos=lambda: (960, 540), ScreenToClient=lambda _, point: point,
                                              WindowFromPoint=lambda _: 7),
                  'pynput': SimpleNamespace(mouse=SimpleNamespace(Controller=lambda: self.device))}
        clock, wait, hold = lambda: self.now, lambda seconds: self.advance(self.now+seconds), combat.AttackHold

        timer = SimpleNamespace(monotonic=clock, sleep=wait)

        def enter(hands):
            self.listener = hands
            return hands

        def leave(*_):
            self.listener, self.yields = None, self.yields+1

        with ExitStack() as stack:
            stack.enter_context(patch.dict('sys.modules', system))
            for target, name, value in (
                    (axis_keys, 'time', timer), (player_input, 'time', timer),
                    (module, 'Sender', Scheduled), ('src.daily_flow.axis_sender', 'Timer', self.timer),
                    ('src.daily_flow.axis_sender', 'perf_counter', clock),
                    (module, 'monotonic', clock), (assist, 'monotonic', clock),
                    ('src.daily_flow.key_runtime', 'monotonic', clock), ('src.daily_flow.key_runtime', 'sleep', wait),
                    (assist, 'player_idle', lambda: self.now-self.touched), (assist, 'f10_down', self.stopping),
                    (assist, 'acquire_window_lease', lambda: nullcontext(SimpleNamespace(assert_valid=lambda: None))),
                    (assist.qte, 'unfinished', lambda _: False), (combat.qte, 'find', lambda _: None),
                    (combat, 'AttackHold', lambda: hold(timer_factory=self.timer)), (combat, 'frame_hit', lambda *_: None),
                    (combat.Player, 'step', lambda *_: self.state()),
                    (combat.fight_icon, 'simple_mode', lambda _: self.simple), (module, 'chosen', lambda: (found, '')),
                    (module, 'ActionJournal', lambda: SimpleNamespace(assert_clear=lambda: None)),
                    (module.axis_overlay, 'show', lambda _: None), (module.axis_overlay, 'hide', lambda: None),
                    (axis_keys, 'threading', MagicMock()), (axis_keys.Watch, '_read', staticmethod(self.held)),
                    (player_input.PlayerInput, '__enter__', enter), (player_input.PlayerInput, '__exit__', leave),
                    (team_wheel, 'active', self.shown), (team_wheel, 'charged', lambda _: False),
                    (team_wheel, 'mismatch', lambda *_: '')):
                stack.enter_context(patch(f'{target}.{name}', value) if isinstance(target, str) else
                                    patch.object(target, name, value))
            while self.now < self.end:
                before = self.now
                if self.task._executor.paused:
                    self.advance(self.now+FRAME)
                    self.task._executor.paused = self.again is None or self.now < 100+self.again
                    continue
                try:
                    self.task.run()
                except RuntimeError as error:
                    if '活动已暂停' not in str(error):
                        raise
                if self.now <= before:
                    self.advance(self.now+FRAME)

    def stopping(self):
        return self.f10 is not None and 0 <= self.now-100-self.f10 < .2

    def check(self):
        """按着 F10 时，正在按键的地方也马上停。"""
        if self.stopping():
            raise RuntimeError('检测到 F10，停止按键')

    def wait_clear(self, guard, **_):
        """和真的一样：玩家按着鼠标或 Shift 时，程序的键先等着。"""
        while self.mine & {'lmb', 'rmb', 'shift'}:
            self.advance(self.now+.08)
            guard()


def item(key, down=True, device=1):
    found = player_input._Input()
    found.header.type, found.header.device = 1, device
    found.data.keyboard.key, found.data.keyboard.flags = CODES[key], not down
    return found


def held(fight, start, end):
    """这段时间左键是不是一直按着。"""
    down = None
    for at, way, key in fight.events:
        if key == 'left':
            if way == 'down':
                down = at
            elif down is not None:
                if down <= start and end <= at:
                    return True
                down = None
    return down is not None and down <= start


class TakeOverTests(unittest.TestCase):
    def setUp(self):
        # 战斗函数在调用时才导入 time。只让它们用模拟时钟，免得小窗快捷键线程的等待也推进战斗。
        original = __import__

        def load(name, globals=None, locals=None, fromlist=(), level=0):
            if name == 'time' and globals is vars(combat):
                return axis_keys.time
            return original(name, globals, locals, fromlist, level)

        self.enterContext(patch('builtins.__import__', load))

    def test_background_wait_uses_real_clock(self):
        sleep, monotonic = time.sleep, time.monotonic

        class CheckClock(Fight):
            def picture(fight):
                self.assertIs(time.sleep, sleep)
                self.assertIs(time.monotonic, monotonic)
                return super().picture()

        CheckClock(TWO, seconds=.2)

    def test_last_switch_hands_off_to_normal_attack_once_per_fight(self):
        notices = []

        class Twice(Fight):
            def run(fight, found):
                def notice(key, words):
                    if key == '状态' and words == '启动打完了，接着普攻':
                        notices.append(fight.task.view())
                fight.task.info_set = notice
                super().run(found)

            def state(fight):
                if 103 < fight.now < 104 or fight.now > 107:
                    return dict(page='settlement', label='结算')
                return super().state()

        fight = Twice('队伍: 灰姑娘, 汀思黎\n[启动]\n1 等待 0.2秒\n2', seconds=7.5)
        self.assertEqual(fight.log, [('程序', '2', 1), ('程序', '1', 2), ('程序', '2', 1)])
        self.assertEqual(notices, [module.axis_overlay.View(None, words='启动打完了，接着普攻')]*2)
        self.assertTrue(held(fight, 101, 103))
        self.assertTrue(held(fight, 106, 107))
        self.assertFalse(fight.down)
        self.assertIsNone(fight.task.view())

    def test_a_stale_picture_after_the_opening_only_restarts_the_attack(self):
        """启动打完、接着普攻时画面停了一下：马上松键，重新看到战斗再按，不重打启动。"""
        class Stale(Fight):
            at = 0.

            def picture(fight):
                image = super().picture()
                if not fight.at and fight.now >= 104:
                    fight.at = fight.now
                    fight.task.executor._last_frame_time -= 1
                return image

            def run(fight, found):
                with patch.object(frame_gate, 'monotonic', lambda: fight.now), patch.object(frame_gate, 'sleep', lambda _: None):
                    super().run(found)

        class Classic(Stale):
            simple = False

        for kind in (Stale, Classic):
            with self.subTest(simple=kind.simple):
                fight = kind('队伍: 灰姑娘, 汀思黎\n[启动]\n1 技能\n2 绝技', seconds=7.)
                self.assertTrue(fight.at)
                self.assertEqual([key for _, key, _ in fight.log], ['e', '2', 'q'])
                left = [(t, way) for t, way, key in fight.events if key == 'left']
                self.assertFalse([t for t, way in left if way == 'down' and fight.at <= t < fight.at+2*FRAME-1e-6])
                self.assertTrue([t for t, way in left if way == 'down' and fight.at < t < fight.at+1])
                self.assertFalse(fight.down)

    def test_f10_after_the_opening_lets_go_and_stays_stopped(self):
        """启动打完、接着普攻时按 F10：马上松键，自己不会再开始；玩家重新开始后接着普攻，不重打启动。"""
        class Stopped(Fight):
            f10 = 6.

        class Resumed(Stopped):
            again = 7.

        for simple in (True, False):
            for kind in (Stopped, Resumed):
                with self.subTest(simple=simple, kind=kind.__name__), patch.object(kind, 'simple', simple, create=True):
                    fight = kind('队伍: 灰姑娘, 汀思黎\n[启动]\n1 技能\n2 绝技', seconds=10.)
                    self.assertEqual([key for _, key, _ in fight.log], ['e', '2', 'q'])
                    left = [(t-100, way) for t, way, key in fight.events if key == 'left']
                    self.assertTrue(any(way == 'down' for t, way in left if t < 6))
                    self.assertLess(max(t for t, way in left if t < 7), 6.1)
                    self.assertEqual(any(way == 'down' for t, way in left if t >= 7), kind is Resumed)
                    self.assertFalse(fight.down)

    def test_last_ultimate_and_manual_takeover_never_restart_the_opening(self):
        fight = Fight('队伍: 灰姑娘, 汀思黎\n[启动]\n1 绝技', ('2', 4., .1), ('shift', 6., .2), seconds=7.)
        self.assertEqual(fight.log, [('程序', 'q', 1), ('玩家', '2', 1), ('玩家', 'shift', 2)])
        self.assertTrue(held(fight, 106.3, 106.9))
        self.assertFalse(fight.down)

    def test_defence_after_the_opening_goes_back_to_normal_attack(self):
        """启动打完、后面没有格子时防御：马上松键，松开后接着普攻，不算接管，也不回到启动。"""
        class Classic(Fight):
            simple = False

        for kind in (Fight, Classic):
            for text, keys in (('队伍: 灰姑娘\n[启动]\n1 技能', ['e']), ('队伍: 灰姑娘, 汀思黎\n[启动]\n1 技能\n2', ['e', '2'])):
                for guard in ('rmb', 'shift'):
                    with self.subTest(simple=kind.simple, text=text, guard=guard):
                        fight = kind(text, (guard, 4.03, .6), seconds=6.)
                        self.assertEqual([k for who, k, _ in fight.log if who == '程序'], keys)
                        left = [(round(t-100, 2), way) for t, way, k in fight.events if k == 'left']
                        self.assertFalse([t for t, way in left if way == 'down' and 4.03 <= t < 4.7])
                        self.assertTrue([t for t, way in left if way == 'down' and 4.7 <= t < 5.])
                        self.assertTrue(any(way == 'up' and 3.9 < t <= 4.03 for t, way in left))
                        self.assertEqual(fight.yields, 1)
                        self.assertFalse(fight.down)

    def test_player_shift_before_or_during_the_program_dodge_counts_once(self):
        for at in (.45, .52):
            with self.subTest(at=at):
                fight = Fight('队伍: 灰姑娘\n1 闪避, 等待 2秒, 技能, 等待 5秒', ('shift', at, .08), seconds=3.5)
                expected = [('程序', 'shift', 1)] if at > .5 else []
                self.assertEqual(fight.log, expected+[('玩家', 'shift', 1), ('程序', 'e', 1)])
                self.assertAlmostEqual(fight.times[-1]-at, 2+2*FRAME)
                self.assertFalse(fight.down)

    def test_classic_defence_releases_immediately_without_takeover(self):
        class Classic(Fight):
            simple = False

        for gap in (.05, .1, .2):
            with self.subTest(gap=gap), patch(__name__+'.FRAME', gap):
                fight = Classic('队伍: 灰姑娘\n1 长按普攻 2秒, 等待 5秒',
                                ('rmb', 1.31, .6), ('shift', 2.37, .7), seconds=6.)
                times = [round(t-100, 2) for t, _, key in fight.events if key == 'left']
                self.assertEqual(times[1::2][:2], [1.31, 2.37])
                for release, resume in ((1.91, times[2]), (3.07, times[4])):
                    self.assertGreaterEqual(resume, release+.1-1e-7)
                    self.assertLess(resume, release+.1+gap+1e-7)
                self.assertAlmostEqual(times[5]-times[4], 2.)
                self.assertEqual(fight.yields, 1)
                self.assertFalse(fight.down)

    def test_shift_still_defends_while_the_last_step_is_ending(self):
        """原始输入线程正在判断 Shift 时，发送线程走完了启动的最后一格。"""
        for kind in ('attack', 'dodge'):
            with self.subTest(kind=kind):
                steps, states = [axis.make(kind)], []

                class Track:
                    step = property(lambda _: steps.pop() if steps else None)  # 第二次再读已经没有下一格

                hands = axis_keys.Hands(Track(), states.append)
                hands.feed(item('shift'), 1.)
                hands.feed(item('shift', False), 1.1)
                # 轮到闪避格时这一下算在轴里，松开已经在轴外，不会多报一次。
                self.assertEqual(states, [True, False] if kind == 'attack' else [])
                self.assertFalse(hands.defending)

    def test_turning_the_mouse_still_takes_over_while_defending(self):
        hands = axis_keys.Hands()
        hands.feed(item('shift'), 1.)
        self.assertFalse(hands.acting(2.))
        for i in range(4):
            move = player_input._Input()
            move.header.device = 1
            move.data.mouse.x = 80
            hands.feed(move, 2.+i*.1)
        self.assertTrue(hands.acting(2.4))

    def test_defence_ends_only_when_all_keys_are_up(self):
        states = []
        hands = axis_keys.Hands(reaction=states.append)
        hands.feed(item('shift', device=None), .1)  # 程序自己的按键
        self.assertFalse(states)
        keys = (('key', 0xa0), ('mouse', 4), ('key', 0xa1))
        for key in keys:
            hands._press(key, True, .2)
            hands._press(key, True, .3)
        for key in keys:
            self.assertEqual(states, [True])
            hands._press(key, False, .4)
        self.assertEqual(states, [True, False])

    def test_defence_releases_the_hold_before_pressing_then_finishes_the_wait(self):
        class Defence(Fight):
            def state(fight, *_):
                return dict(super().state(), **{flag: 101.05 < fight.now < 101.38})

            def press(fight, key):
                if key in ('right', 'shift'):
                    self.assertFalse(fight.down)
                    Sim.press(fight, key)
                else:
                    super().press(key)

            def release(fight, key):
                if key in ('right', 'shift'):
                    Sim.release(fight, key)
                else:
                    super().release(key)

        for flag, key in (('parry', 'right'), ('dodge', 'shift')):
            with self.subTest(flag):
                fight = Defence('队伍: 灰姑娘\n1 按住普攻, 等待 0.9秒, 松开普攻, 等待 5秒', seconds=3)
                self.assertEqual([(way, k) for _, way, k in fight.events],
                                 [(way, k) for k in ('left', key, 'left') for way in ('down', 'up')])
                times = [t for t, _, k in fight.events if k == 'left']
                self.assertAlmostEqual(times[1]-times[0]+times[3]-times[2], .9)
                self.assertFalse(fight.down)
                fight = Defence('队伍: 灰姑娘\n[启动]\n1', seconds=3)
                keys = [k for _, way, k in fight.events if way == 'down']
                self.assertEqual([k for k in keys if k != 'left'], [key])
                self.assertEqual((keys[0], keys[-1]), ('left', 'left'))
                self.assertFalse(fight.down)

    def test_prompt_restarts_only_before_the_third_attack(self):
        class Defence(Fight):
            def state(fight):
                return dict(super().state(), **{flag: start <= fight.now < start+.09})

            def release(fight, key):
                if key in ('right', 'shift'):
                    fight.advance(fight.now+.08)  # 模拟松键回调来晚
                    Sim.release(fight, key)
                else:
                    super().release(key)

            def report(fight, key, down, device):
                super().report('rmb' if key == 'right' else key, down, device)

        text = '队伍: 灰姑娘\n1 普攻 6下 1.8秒 第3下起算数, 等待 5秒'
        for flag, key in (('parry', 'right'), ('dodge', 'shift')):
            for hits in (2, 3):
                with self.subTest(flag=flag, hits=hits), patch(__name__+'.FRAME', .04):
                    start = 100.2+.3*(hits-1)+.1
                    fight = Defence(text, seconds=4.)
                    actions = [(op, k) for _, op, k in fight.events]
                    self.assertEqual(actions, [('down', 'left'), ('up', 'left')]*hits
                                     + [('down', key), ('up', key)]
                                     + [('down', 'left'), ('up', 'left')]*(6 if hits == 2 else 3))
                    released, resumed = fight.events[2*hits+1:2*hits+3]
                    self.assertAlmostEqual(resumed[0]-released[0], .12, places=3)
                    self.assertFalse(fight.down)

    def outage(self, text, start, seconds, length):
        """第 start 秒起断线 seconds 秒，打到第 length 秒。返回这场战斗和每个键的 (键, 按下, 松开)。"""
        class Offline(Fight):
            def offline(fight, *_):
                return 100+start <= fight.now < 100+start+seconds

            def run(fight, found):
                with (patch.object(reconnect, 'wall_time', lambda: fight.now),
                      patch.object(reconnect, 'is_reconnecting', fight.offline)):
                    super().run(found)

            def press(fight, key):
                self.assertFalse(fight.offline())
                super().press(key)

        fight = Offline(text, seconds=length)
        self.assertFalse(fight.down)
        spans, down = [], {}
        for time, way, key in fight.events:
            if way == 'down':
                down[key] = round(time-100, 2)
            else:
                spans.append((key, down.pop(key), round(time-100, 2)))
                self.assertFalse(spans[-1][1] < start and spans[-1][2] > start+FRAME+.01, spans)  # 看到断线就松开
        return fight, spans

    def test_outage_lets_go_and_waits_only_the_time_left(self):
        _, spans = self.outage('队伍: 灰姑娘\n1 按住普攻, 等待 0.9秒, 松开普攻, 等待 5秒', 1., 10, 14)
        self.assertEqual([key for key, *_ in spans], ['left', 'left'])
        self.assertAlmostEqual(sum(up-down for _, down, up in spans), .9)

    def test_outage_starts_a_cut_hold_over_unless_the_skill_is_used_up(self):
        for seconds, holds in ((10, 2), (4, 1)):  # 技能放完暗 8 秒
            with self.subTest(seconds):
                fight, spans = self.outage('队伍: 灰姑娘\n1 长按技能 2秒, 普攻 9秒', 1.5, seconds, seconds+5)
                skills = [up-down for key, down, up in spans if key == 'e']
                self.assertEqual(len(skills), holds)
                self.assertLess(skills[0], 2)
                if holds == 2:
                    self.assertAlmostEqual(skills[1], 2)
                self.assertGreater(spans[-1][1], 1.5+seconds)  # 接着往下打

    def test_outage_after_a_switch_or_a_skill_does_not_press_it_again(self):
        whole = Fight(TWO, seconds=6)
        for at in whole.times[:3]:
            with self.subTest(at):
                fight, _ = self.outage(TWO, at+.01, 10, 20)
                self.assertEqual(fight.log[:4], [('程序', 'e', 1), ('程序', '2', 1), ('程序', 'e', 2), ('程序', '1', 2)])

    def test_outage_does_not_change_how_long_later_steps_last(self):
        text = '队伍: 灰姑娘, 汀思黎\n1 普攻 1秒\n2 普攻 2秒'
        whole, (fight, _) = Fight(text, seconds=8), self.outage(text, .85, 10, 18)
        self.assertEqual(fight.log[:4], whole.log[:4])
        for a, b, c, d in zip(whole.times[:3], whole.times[1:], fight.times[:3], fight.times[1:]):
            self.assertAlmostEqual(d-c, b-a, delta=FRAME)

    def test_switch_while_holding_excludes_only_our_left_button(self):
        from src import estate_live as live
        native = live.LiveInput.__new__(live.LiveInput)
        native.check = lambda: None
        down = {1}
        with patch.object(live.win32api, 'GetAsyncKeyState', lambda k: 0x8000 if k in down else 0):
            with self.assertRaisesRegex(RuntimeError, '鼠标左键'):
                native._wait_keys_clear(retries=0)
            self.assertFalse(native._wait_keys_clear(retries=0, ours=1))
            down.add(16)
            with self.assertRaisesRegex(RuntimeError, 'Shift'):
                native._wait_keys_clear(retries=0, ours=1)

    def check(self, text, *player, wants, **more):
        """wants：头几下依次是谁按的什么、按时谁在场。"""
        fight = Fight(text, *player, **more)
        self.assertEqual([f'{who}{key}@{slot}' for who, key, slot in fight.log][:len(wants)], wants)
        return fight

    def test_finish_and_ambush_use_the_combat_loop_and_allow_takeover(self):
        text = '队伍: 灰姑娘, 汀思黎\n1 处决\n2 奇袭, 普攻 5秒'
        self.assertEqual(axis_keys.KEYS['f'], 0x46)
        with patch.object(module.finisher, 'find', lambda _: (10, 20)):
            self.check(text, wants=['程序f@1', '程序2@1'], seconds=3)
        with patch.object(module.finisher, 'find', lambda _: None):
            self.check(text, ('f', 1., .08), wants=['玩家f@1', '程序2@1'], seconds=4)

    def test_first_switch_counts_and_the_program_does_not_switch_back(self):
        self.check(TWO, ('2', 3., .08), wants=['程序e@1', '玩家2@1', '程序e@2', '程序1@2'])

    def test_first_skill_counts_and_is_not_pressed_again(self):
        for stays in ((1, 2), ()):  # 放完图标仍亮着的，和变暗的
            with self.subTest(stays):
                self.check(TWO, ('e', .45, .08), stays=stays, wants=['玩家e@1', '程序2@1', '程序e@2'])
                for gap in (.1, .2, .4):  # 紧接着按技能时，轮盘可能还没变，上一个人的图标是暗的
                    self.check(TWO, ('2', 3., .08), ('e', 3+gap, .08), stays=stays,
                               wants=['程序e@1', '玩家2@1', '玩家e@2', '程序1@2'])

    def test_order_holds_whenever_the_player_steps_in(self):
        order = [('e', 1), ('2', 1), ('e', 2), ('1', 2)]

        class Next(Fight):
            """玩家按「下一个」：轴上接下来该按的那一下。"""
            def play(self, who, key):
                if key == 'next':
                    key = CODES['next'] = order[len(self.log) % 4][0]
                super().play(who, key)

            def report(self, key, down, device):
                super().report(CODES['next'] if key == 'next' else key, down, device)

            def held(self, key):
                return super().held(key) or 'next' in self.mine and key == CODES['next']
        self.addCleanup(CODES.pop, 'next', None)
        for name, player in (('按一下', lambda t: [('next', t, .08)]),
                             ('连按两下', lambda t: [('next', t, .08), ('next', t+.3, .08)]),
                             ('按住走位', lambda t: [('w', t, .5)]), ('按住左键', lambda t: [('lmb', t, .5)])):
            for n in range(45):
                with self.subTest(name, at=.35+n*.15):
                    CODES['next'] = ''
                    log = Next(TWO, *player(.35+n*.15), seconds=11., stays=(1, 2)).log
                    self.assertGreater(len(log), 4)
                    self.assertEqual([row[1:] for row in log], [order[i % 4] for i in range(len(log))])

    def test_out_of_order_switch_goes_on_from_that_person(self):
        self.check(THREE, ('3', 3., .08), wants=['程序e@1', '玩家3@1', '程序q@3', '程序e@3', '程序1@3'], seconds=14.)
        # 他放过的技能也算，中间隔着大招演出也一样
        self.check(THREE, ('3', 3., .08), ('q', 3.5, .08), wants=['程序e@1', '玩家3@1', '玩家q@3', '程序e@3', '程序1@3'], seconds=14.)
        # 切回上一个人也从他那里接着走，不当成没切成
        self.check(THREE, ('1', 6., .08), stays=(1, 2), wants=['程序e@1', '程序2@1', '程序e@2', '玩家1@2', '程序e@1', '程序2@1'],
                   seconds=14.)

    def test_skill_that_did_nothing_does_not_count(self):
        text = TWO.replace('灰姑娘 技能, 普攻 3秒', '灰姑娘 技能, 普攻 3秒, 技能, 普攻 1秒')
        self.check(text, ('e', 3., .08), wants=['程序e@1', '玩家e没反应@1', '程序e@1', '程序2@1'], seconds=12.)
        # 切回上一个人再按，他的还没好：等好了由程序补上
        self.check(THREE, ('1', 6., .08), ('e', 6.4, .08), seconds=16.,
                   wants=['程序e@1', '程序2@1', '程序e@2', '玩家1@2', '玩家e没反应@1', '程序e@1', '程序2@1'])

    def test_what_the_program_pressed_last_is_neither_repeated_nor_skipped(self):
        for key, at in (('w', .55), ('w', .6)):  # 刚按出去就被抢手
            self.check(TWO, (key, at, .55), stays=(1, 2), wants=['程序e@1', '程序2@1', '程序e@2'])
        blocked = self.check(TWO, ('lmb', .6, .6), wants=['程序e@1', '程序2@1', '程序e@2'])  # 正要按时玩家按着左键，没按出去
        self.assertGreater(blocked.times[0], 2)

    def test_time_of_the_step_goes_on(self):
        self.assertLess(self.check(TWO, ('w', 3., .5), wants=['程序e@1', '程序2@1']).times[1], 5)

    def test_one_step_click_or_dodge_does_not_stop_the_program(self):
        self.assertEqual(Fight(TWO, ('w', 2., .08), ('shift', 3.6, .08), ('rmb', 4.5, .08), ('lmb', 5.5, .08)).yields, 1)  # 只有最后结束那一次

    def test_one_press_only_counts_here(self):
        for watch, wants in ((player_input.PlayerInput(), False), (axis_keys.Hands(), True)):  # 前一个是自动战斗用的
            watch.feed(item('2'), 1.)
            self.assertIs(watch.acting(1.1), wants)
        ours = axis_keys.Hands()
        ours.feed(item('e', device=None), 1.)
        self.assertEqual((ours.acting(1.1), list(ours.keys), ours.sent), (False, [], {'e': 1.}))

    def test_nothing_is_lost_between_the_two_listeners(self):
        seen = []
        with patch.object(axis_keys, 'threading', MagicMock()):
            watch = axis_keys.Watch(lambda key, _: seen.append(('按下', key)), lambda key, _: seen.append(('松开', key)),
                                    read=lambda key: key == 'e', held={'2'})  # 换手那一瞬间松开了 2、按下了 E
            watch._stop.wait.side_effect = False, True
            watch._loop()
        self.assertEqual(seen, [('松开', '2'), ('按下', 'e')])


if __name__ == '__main__':
    unittest.main()
