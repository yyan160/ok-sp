"""时缓化解提示与普攻松键时序（#39）。模拟时钟、计时器与输入后端，不连接客户端。

识别结果按场景逐帧给出，run_combat、Decision、AttackHold、send_action 与 hold_keys 均为真实代码；
只替换取帧、视觉判定和最底层的按下/松开。按键派发不代表实机格挡成功。
"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

try:
    import numpy  # noqa: F401  combat 模块依赖 NumPy
    from src.daily_flow.modules import combat
    from src.daily_flow.axis_sender import Clock
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    combat = None
    Clock = object

DT = .04  # 合成场景的取帧间隔
# 真实 _controller 只接受这些名字；鼠标三键走 pynput，其余走 OK 的 _key_controller。
BUTTONS = {'left', 'right', 'middle', 'shift', 'q', 'e'}


class Sim(Clock):
    def __init__(self):
        super().__init__()
        self.events = []
        self.down = set()

    def press(self, button):
        assert button in BUTTONS, button
        assert button not in self.down, f'{button} 重复按下'
        self.down.add(button)
        self.events.append((round(self.now, 3), 'down', button))

    def release(self, button):
        assert button in BUTTONS, button
        self.down.discard(button)
        self.events.append((round(self.now, 3), 'up', button))


def frames(spec, start=0.):
    """'A' 战斗无提示，'P' 化解提示，'D' 闪避提示，'U' 非战斗或矛盾画面；数字前缀表示重复帧数。"""
    out, t = [], start
    for token in spec.split():
        count, kind = (int(token[:-1]), token[-1]) if len(token) > 1 else (1, token)
        for _ in range(count):
            out.append((round(t, 3), kind))
            t += DT
    return out


def run(sequence, *, parry=True, attack=True, focus_at=None, dodge=False, simple=None, info=None, timed=True,
        qte=None, holder=None, touch_at=None, click_at=None, sender=None):
    """返回 (sim, 结束信息或异常)。sequence 为 [(时间, 种类)]。"""
    sim, clicks = Sim(), [] if click_at is None else [click_at]
    if holder is not None:
        holder.append(sim)
    base = dict(page='combat', label='限时战斗', timed=timed, layout=0, ultimate_ready=False,
                skill_ready=False, skill_dim=False, ultimate_dim=False, lock_hint=False,
                parry=False, dodge=False)
    states = {'A': base, 'P': dict(base, parry=True), 'D': dict(base, dodge=True),
              'U': {'page': 'unknown', 'label': '未确认'},
              'V': {'page': 'unknown', 'label': '未确认', 'clock': True, 'prompts_valid': True},
              'C': {'page': 'cleared', 'label': '敌人已全部击败'}}
    pending = iter(sequence)
    current = [None]
    window = SimpleNamespace(hwnd=7)
    native = SimpleNamespace(hwnd_window=window, target=7, size=(1920, 1080), check=Mock())
    if focus_at is not None:
        def check():
            if sim.now >= focus_at:
                raise RuntimeError('失焦')
        native.check = check
    executor = SimpleNamespace(feature_set=Mock(), method=SimpleNamespace(hwnd_window=window),
                               check_enabled=Mock(), _last_frame_time=1.)
    config = {'总超时（秒）': 90, combat.ATTACK: attack, combat.OPTIONAL['parry']: parry,
              combat.OPTIONAL['dodge']: dodge}
    task = SimpleNamespace(executor=executor, config=config, info_set=info or Mock(), sleep=Mock())

    def next_frame():
        try:
            at, kind = next(pending)
        except StopIteration:
            current[0] = {'page': 'settlement', 'label': '场景结束'}
        else:
            sim.advance(at)  # 派发若耗时超过帧距，下一帧顺延
            current[0] = states[kind]
        executor._last_frame_time += 1
        return SimpleNamespace(shape=(1080, 1920, 3))
    task.next_frame = next_frame

    def controller(native_, guard, on_attempt=None):
        # 与真实 _controller 同样：取得句柄前后各检查一次，派发前回调 on_attempt。
        guard()

        def pair(button):
            assert button in BUTTONS, button
            guard()
            if on_attempt:
                on_attempt()
            return SimpleNamespace(press=sim.press, release=sim.release), button
        return pair

    hold = combat.AttackHold(timer_factory=sim.timer)
    with patch('time.monotonic', side_effect=lambda: sim.now), \
            patch('src.daily_flow.key_runtime.monotonic', side_effect=lambda: sim.now), \
            patch('src.daily_flow.key_runtime.sleep', side_effect=lambda s: sim.advance(sim.now+s)), \
            patch.object(combat, 'AttackHold', return_value=hold), \
            patch.object(combat, '_controller', side_effect=controller), \
            patch.object(combat, 'prompt_regions', return_value={}), \
            patch.object(combat.fight_icon, 'simple_mode', side_effect=lambda _: simple), \
            patch.object(combat.qte, 'find', new=qte or (lambda _: None)), \
            patch.object(combat.Player, 'step', side_effect=lambda *_: current[0]):
        try:
            result = combat.run_combat(task, native, SimpleNamespace(assert_valid=Mock()),
                                       SimpleNamespace(assert_clear=Mock()),
                                       **({} if sender is None else dict(sender=sender, choose_attack=sender.choose)),
                                       **({} if simple is None else dict(
                                           untimed=True, lost_after=8.,
                                           person=SimpleNamespace(
                                               acting=lambda: touch_at is not None and sim.now >= touch_at,
                                               take_click=lambda: bool(clicks and sim.now >= clicks[0] and clicks.pop())))))
        except RuntimeError as error:
            result = error
    sim.advance(sim.now + 1)  # 剩余计时器到点也不得再按下
    return sim, result


def measure(sim, segments, end_of=None, defend='right'):
    """按场景真值统计：漏响应、重复派发、误格挡、左键未松就按防御键、提示结束到恢复左键的耗时。"""
    rights = [t for t, kind, button in sim.events if kind == 'down' and button == defend]
    inside = [[t for t in rights if start <= t < end] for start, end in segments]
    held, overlap = set(), 0
    for _, kind, button in sim.events:
        if kind == 'down':
            overlap += button == defend and 'left' in held
            held.add(button)
        else:
            held.discard(button)
    resume = []
    for _, end in segments:
        later = [t for t, kind, button in sim.events if kind == 'down' and button == 'left' and t >= end]
        resume.append(round(later[0]-end, 3) if later else None)
    lefts = [(t, k) for t, k, button in sim.events if button == 'left']
    gaps = [round(t2-t1, 3) for (t1, k1), (t2, k2) in zip(lefts, lefts[1:]) if (k1, k2) == ('up', 'down')]
    return dict(latency=[round(hits[0]-start, 3) if hits else None
                         for hits, (start, _) in zip(inside, segments)],
                left_gap=max(gaps, default=None),
                missed=sum(not hits for hits in inside),
                duplicates=sum(max(0, len(hits)-1) for hits in inside),
                false=len(rights)-sum(map(len, inside)),
                overlap=overlap, resume=resume, still_down=sorted(sim.down))


def order(sim, start, end):
    names = {'left': 'L', 'right': 'R', 'shift': 'S'}
    return ' '.join(names[b]+('↓' if k == 'down' else '↑')
                    for t, k, b in sim.events if start <= t < end and b in names)


# 名称: (帧序列, 有效提示段 [起, 止) —— 止为首个无提示帧的时间)
SCENARIOS = {
    'prompt_during_attack': ('6A 4P 10A', [(.24, .4)]),
    'detection_flicker': ('4A P A P A P A P 8A', [(.16, .44)]),
    'miss_inside_segment': ('4A 2P A 3P 8A', [(.16, .4)]),
    'late_miss_inside_segment': ('4A 6P A 3P 8A', [(.16, .56)]),
    'two_prompts': ('4A 3P 4A 3P 8A', [(.16, .28), (.44, .56)]),
    'single_flash': ('4A P 10A', []),
    'after_cinematic': ('4A 3P 20U 3P 8A', [(.16, .28), (1.08, 1.2)]),
}


def stall():
    """提示仅在长时间断帧前后各出现一帧，两侧都是旧证据。"""
    return frames('4A P') + frames('P 8A', start=2.2), []


def table():
    rows = []
    for name, case in {**SCENARIOS, 'stall': None}.items():
        sequence, segments = stall() if case is None else (frames(case[0]), case[1])
        sim, _ = run(sequence)
        rows.append((name, order(sim, 0, sequence[-1][0]+1), measure(sim, segments)))
    return rows


@unittest.skipIf(combat is None, '需要 NumPy')
class ParryTimingTests(unittest.TestCase):
    def check(self, name, **expected):
        spec, segments = SCENARIOS[name]
        sim, _ = run(frames(spec))
        result = measure(sim, segments)
        self.assertEqual({k: result[k] for k in expected}, expected, sim.events)
        self.assertEqual(result['overlap'], 0, '左键仍按住时不得派发右键')
        self.assertEqual(result['still_down'], [])
        return sim, result

    def test_prompt_interrupts_held_attack_then_resumes(self):
        sim, result = self.check('prompt_during_attack', missed=0, duplicates=0, false=0)
        self.assertEqual(order(sim, .24, .4), 'L↑ R↓ R↑')
        self.assertIsNotNone(result['resume'][0])
        self.assertLessEqual(result['resume'][0], .16)

    def test_detection_flicker_is_answered_once(self):
        sim, result = self.check('detection_flicker', missed=0, duplicates=0, false=0)
        # 首次看到提示后到派发前不再按回左键。
        self.assertEqual(order(sim, .16, .44), 'L↑ R↓ R↑')

    def test_one_missed_frame_inside_segment_is_not_a_new_prompt(self):
        self.check('miss_inside_segment', missed=0, duplicates=0, false=0)

    def test_attack_waits_until_answered_prompt_is_stably_gone(self):
        sim, result = self.check('late_miss_inside_segment', missed=0, duplicates=0, false=0)
        self.assertEqual(order(sim, .16, .56), 'L↑ R↓ R↑')
        self.assertIsNotNone(result['resume'][0])

    def test_prompt_that_reappears_after_clear_gap_is_answered_again(self):
        self.check('two_prompts', missed=0, duplicates=0, false=0)

    def test_single_flash_is_not_a_parry(self):
        sim, result = self.check('single_flash', false=0)
        later = [t for t, k, b in sim.events if k == 'down' and b == 'left' and t > .16]
        self.assertTrue(later, '单帧闪光后应恢复普攻')
        self.assertLessEqual(later[0]-.16, .2)

    def test_new_prompt_after_long_interruption_is_answered(self):
        self.check('after_cinematic', missed=0, duplicates=0, false=0)

    def test_stale_evidence_across_frame_stall_does_not_parry(self):
        sequence, _ = stall()
        sim, _ = run(sequence)
        rights = [e for e in sim.events if e[2] == 'right']
        self.assertEqual(rights, [])
        self.assertEqual(sim.down, set())

    def test_disabled_options_send_no_such_input(self):
        spec, _ = SCENARIOS['prompt_during_attack']
        sim, _ = run(frames(spec), parry=False)
        self.assertNotIn('right', {b for _, _, b in sim.events})
        sim, _ = run(frames(spec), attack=False)
        self.assertNotIn('left', {b for _, _, b in sim.events})
        self.assertEqual([b for _, k, b in sim.events if k == 'down'], ['right'])

    def test_focus_loss_during_parry_releases_both_buttons(self):
        spec, _ = SCENARIOS['prompt_during_attack']
        sim, result = run(frames(spec), focus_at=.29)
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(sim.down, set())
        self.assertEqual(order(sim, .24, 1), 'L↑ R↓ R↑')

    def test_contradictory_prompts_are_not_evidence(self):
        d = combat.Decision()
        config = {combat.OPTIONAL['parry']: True, combat.OPTIONAL['dodge']: True, combat.ATTACK: True}
        base = dict(page='combat', parry=False, dodge=False, ultimate_ready=False, skill_ready=False)
        both = dict(base, parry=True, dodge=True)
        self.assertIsNone(d.next_action(dict(base, parry=True), config, 0))
        self.assertIsNone(d.next_action(both, config, .04))
        self.assertIsNone(d.next_action(dict(base, parry=True), config, .08))
        self.assertEqual(d.next_action(dict(base, parry=True), config, .12), 'parry')


@unittest.skipIf(combat is None, '需要 NumPy')
class ParryLayoutSwitchTests(unittest.TestCase):
    """HUD 布局 0/60 切换时，旧布局证据不拼接，切换帧作为新布局首个样本。"""

    def actions(self, frames_):
        d = combat.Decision()
        config = {combat.OPTIONAL['parry']: True, combat.ATTACK: True}
        base = dict(page='combat', timed=True, parry=False, dodge=False,
                    ultimate_ready=False, skill_ready=False)
        return [(t, d.next_action(dict(base, layout=layout, parry=parry), config, t))
                for t, layout, parry in frames_]

    def parries(self, frames_):
        return [t for t, action in self.actions(frames_) if action == 'parry']

    def test_two_frame_prompt_on_switch_is_answered_in_both_directions(self):
        for start, other in ((0, 60), (60, 0)):
            with self.subTest(start=start, other=other):
                steady = [(0, start, False), (.04, start, True), (.08, start, True),
                          (.12, start, False), (.4, start, False)]
                self.assertEqual(self.parries(steady), [.08])
                switched = [(0, start, False), (.04, other, True), (.08, other, True),
                            (.12, other, False), (.4, other, False)]
                actions = self.actions(switched)
                self.assertEqual([t for t, a in actions if a == 'parry'], [.08])
                self.assertEqual(actions[-1], (.4, 'attack'))

    def test_flash_only_on_switch_frame_is_not_a_parry(self):
        for start, other in ((0, 60), (60, 0)):
            with self.subTest(start=start, other=other):
                frames_ = [(0, start, False), (.04, other, True), (.08, other, False),
                           (.12, other, False), (.16, other, False), (.4, other, False)]
                self.assertEqual(self.parries(frames_), [])

    def test_prompt_persisting_across_switch_is_answered_once(self):
        # 旧布局只看到一次：不与切换帧拼接，切换后下一帧一致才响应。
        pending = [(0, 0, False), (.04, 0, True), (.08, 60, True), (.12, 60, True),
                   (.16, 60, True), (.2, 60, False), (.24, 60, False), (.28, 60, False)]
        self.assertEqual(self.parries(pending), [.12])
        # 已在旧布局派发：切换后同段提示不重复响应。
        answered = [(0, 0, False), (.04, 0, True), (.08, 0, True), (.12, 60, True),
                    (.16, 60, True), (.2, 60, True), (.24, 60, False), (.28, 60, False)]
        self.assertEqual(self.parries(answered), [.08])


@unittest.skipIf(combat is None, '需要 NumPy')
class DodgeTimingTests(unittest.TestCase):
    """#76：中央 Shift 闪避沿用化解的配对、松键与清除时序。只验证派发顺序，不代表实机闪避成功。"""

    def check(self, name, **expected):
        spec, segments = SCENARIOS[name]
        sim, _ = run(frames(spec.replace('P', 'D')), parry=False, dodge=True)
        result = measure(sim, segments, defend='shift')
        self.assertEqual({k: result[k] for k in expected}, expected, sim.events)
        self.assertEqual(result['overlap'], 0, '左键仍按住时不得按 Shift')
        self.assertEqual(result['still_down'], [])
        self.assertNotIn('right', {b for _, _, b in sim.events})
        return sim, result

    def test_same_scenarios_as_parry(self):
        for name in SCENARIOS:
            with self.subTest(name=name):
                expected = dict(false=0) if name == 'single_flash' else dict(missed=0, duplicates=0, false=0)
                self.check(name, **expected)

    def test_dodge_interrupts_attack_then_resumes(self):
        sim, result = self.check('prompt_during_attack', missed=0, duplicates=0, false=0)
        self.assertEqual(order(sim, .24, .4), 'L↑ S↓ S↑')
        self.assertIsNotNone(result['resume'][0])
        self.assertLessEqual(result['resume'][0], .16)

    def test_stale_evidence_and_disabled_option_send_no_shift(self):
        sequence = frames('4A D') + frames('D 8A', start=2.2)
        sim, _ = run(sequence, parry=False, dodge=True)
        self.assertNotIn('shift', {b for _, _, b in sim.events})
        spec, _ = SCENARIOS['prompt_during_attack']
        sim, _ = run(frames(spec.replace('P', 'D')), parry=True, dodge=False)
        self.assertNotIn('shift', {b for _, _, b in sim.events})
        self.assertNotIn('right', {b for _, _, b in sim.events})

    def test_focus_loss_during_dodge_releases_keys(self):
        spec, _ = SCENARIOS['prompt_during_attack']
        sim, result = run(frames(spec.replace('P', 'D')), parry=False, dodge=True, focus_at=.29)
        self.assertIsInstance(result, RuntimeError)
        self.assertEqual(sim.down, set())
        self.assertEqual(order(sim, .24, 1), 'L↑ S↓ S↑')

    def test_alternating_prompts_are_conflicts(self):
        # 相邻帧交替出现化解与闪避，两种提示都得不到第二次一致的确认。
        sim, _ = run(frames('4A P D P D P D 8A'), parry=True, dodge=True)
        self.assertFalse({'right', 'shift'} & {b for _, _, b in sim.events})
        self.assertEqual(sim.down, set())

    def test_parry_then_separate_dodge_are_each_answered_once(self):
        sim, _ = run(frames('4A 3P 4A 3D 8A'), parry=True, dodge=True)
        presses = [b for _, k, b in sim.events if k == 'down' and b != 'left']
        self.assertEqual(presses, ['right', 'shift'])
        self.assertEqual(sim.down, set())

    def test_axis_keeps_its_plan_over_a_few_unread_pictures(self):
        """打轴：倒计时还在、只是漏认几张，旧计划不停，认回来两张才接着排。

        倒计时也不见了（演出、菜单、打完）、出了提示或太久认不全，第一张就停。"""
        def log(spec, **k):
            holder, seen = [], []

            class Plan:
                until = presses = attacks = 0
                start = check = close = lambda *_: None

                def live(self):
                    return holder[0].now < self.until

                def pause(self):
                    if self.until:
                        seen.append((round(holder[0].now, 2), '停'))
                    self.until = 0

                def choose(self, frame, state, now):
                    self.until = now+.5
                    seen.append((round(now, 2), '排'))
                    return [1]
            run(frames(spec), simple=False, holder=holder, sender=Plan(), **k)
            return seen
        for spec, back in (('4A V 4A', .2), ('4A 3V 4A', .28), ('4A 10V 4A', .56)):
            with self.subTest(spec):
                got = log(spec)
                self.assertNotIn('停', [what for t, what in got if t <= back+.12])
                self.assertNotIn((back, '排'), got)
                self.assertIn((round(back+DT, 2), '排'), got)
        stops = {'4A 16V 4A': .64, '4A U 4A': .16, '4A 2V U 4A': .24, '4A P 4A': .16, '4A D 4A': .16, '4A C': .16}
        for spec, at in stops.items():
            with self.subTest(spec):
                self.assertEqual(next(t for t, what in log(spec, dodge=True) if what == '停'), at)

    def test_untimed_fight_releases_when_all_down_and_ends_soon_after(self):
        info = Mock()
        sim, result = run(frames('20A 30C 200U'), simple=True, info=info)
        lefts = [t for t, kind, button in sim.events if button == 'left' and kind == 'down']
        self.assertTrue(lefts and max(lefts) < 20*DT)  # 数字相同后不再普攻
        self.assertEqual(sim.down, set())
        self.assertIn('战斗画面消失', result)
        self.assertLess(sim.now, 50*DT + combat.CLEARED_LOST + 1.5)  # 不等满 8 秒
        info.assert_any_call('操作模式', '简化模式已开启')

    def test_qte_releases_attack_first_and_only_in_assist(self):
        for simple, expected in ((True, 1), (None, 0)):
            spots, down = iter([None]*5+[(600, 720)]), []
            with patch.object(combat.qte, 'play', side_effect=lambda *a: down.append(set(holder[0].down)) or 'QTE 结束') as play:
                holder = []
                run(frames('60A'), simple=simple, qte=lambda _: next(spots, None), holder=holder)
            self.assertEqual(play.call_count, expected)
            self.assertEqual(down, [set()]*expected)

    def test_unfinished_qte_hands_the_disc_to_the_player(self):
        with patch.object(combat.qte, 'play', return_value=combat.qte.GIVE_UP) as play:
            sim, result = run(frames('60A'), simple=True, qte=lambda _: (600, 720))
        self.assertEqual((play.call_count, result, sim.down), (1, combat.qte.GIVE_UP, set()))

    def test_player_input_during_held_attack_releases_at_once(self):
        touch = 20*DT
        sim, result = run(frames('200A'), simple=True, touch_at=touch)
        self.assertIsInstance(result, RuntimeError)
        self.assertIn('手动', str(result))
        self.assertEqual(sim.down, set())
        ups = [t for t, kind, button in sim.events if (kind, button) == ('up', 'left')]
        self.assertLess(max(ups)-touch, 2*DT)
        self.assertFalse([t for t, kind, _ in sim.events if kind == 'down' and t > touch])

    def test_player_left_click_makes_attack_press_again(self):
        def downs(**k):
            sim, result = run(frames('60A'), simple=True, **k)
            self.assertNotIsInstance(result, RuntimeError)
            return sum(kind == 'down' and button == 'left' for _, kind, button in sim.events)
        self.assertEqual(downs(click_at=20*DT), downs()+1)

    def test_brief_skill_key_waits_and_held_key_still_yields(self):
        import types
        def check(pressed_for, grace):
            now = [0.]
            guard = lambda: None
            guard.tap_grace = grace
            fake = types.SimpleNamespace(GetAsyncKeyState=lambda k: 0x8000 if now[0] < pressed_for else 0)
            with patch.dict('sys.modules', win32api=fake), patch('time.monotonic', lambda: now[0]), \
                    patch('time.sleep', lambda s: now.__setitem__(0, now[0]+s)):
                combat._check_manual_skills(guard)
        check(.2, .6)
        for held, grace in ((5, .6), (.2, 0)):  # 一直按着；历练、旅馆和单场任务没有宽限
            with self.assertRaisesRegex(RuntimeError, '手动技能按键'):
                check(held, grace)

    def test_own_input_does_not_stop_the_fight(self):
        sim, result = run(frames('60A'), simple=True)
        self.assertNotIsInstance(result, RuntimeError)
        self.assertTrue(any(kind == 'down' for _, kind, _ in sim.events))

    def test_next_wave_after_all_down_is_fought(self):
        sim, _ = run(frames('10A 20C 20A'), simple=True)
        self.assertTrue(any(t >= 30*DT for t, kind, button in sim.events if (kind, button) == ('down', 'left')))

    def test_missing_simple_mode_warns_once_without_stopping(self):
        for timed, words in ((False, '没看到简化模式'), (True, '对决强敌')):
            info = Mock()
            sim, _ = run(frames('150A'), simple=False, info=info, timed=timed)
            notes = [c.args[1] for c in info.call_args_list if c.args[0] == '操作模式']
            self.assertEqual(len(notes), 1)
            self.assertIn(words, notes[0])
            self.assertTrue(any(t > combat.MODE_WAIT for t, kind, button in sim.events if button == 'left'))


if __name__ == '__main__':
    for row in table():
        print(*row, sep=' | ')
    unittest.main()
