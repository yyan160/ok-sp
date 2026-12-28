"""#168 目标行在泛红画面中短暂读不清时的战斗页面确认。

逐帧证据取自已脱敏录像，只有匹配分，不含画面；其余为合成反例。拟派发不代表实机格挡或闪避成功。
"""
import csv
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import numpy as np
    from src.daily_flow.modules import combat, hotel_fight
    from tests import test_combat_entries as entries
    from tests.test_combat_entries import DODGE, ENTRIES, HAS_OK, HUD, PARRY, answers, frames, lefts, play
    from tests.test_combat_parry_timing import DT
except ModuleNotFoundError as error:
    if error.name != 'numpy':
        raise
    combat = None
    HAS_OK = False

ROOT = Path(__file__).resolve().parents[1]
CENTERS = {'clock': (930, 177), 'objective': (160, 270)}
RIGHT = {'shift': (1811, 634), 'shift_key': (1824, 634), 'guard_hint': (1819, 592), 'lock_hint': (1819, 549)}


def evidence():
    with open(ROOT/'tests/combat_page_evidence.csv', encoding='utf-8', newline='') as stream:
        return {int(row['frame']): row for row in csv.DictReader(line for line in stream if not line.startswith('#'))}


def scene(row):
    """一行匹配分 -> test_combat_entries.play 可用的场景。"""
    found = {'combat_'+name: (*at, float(row[name])) for name, at in CENTERS.items()}
    x, y = int(row['line_x']), int(row['line_y'])
    found['combat_objective_light'] = (x, y, float(row['objective_light']))
    found.update({'combat_single_'+name: (x+96, y+1, float(row[name])) for name in ('active', 'done')})
    x, y = int(row['e_x']), int(row['e_y'])
    found['combat_e_key'] = (x, y, float(row['e_key']))
    found.update({'combat_'+name: (cx+x-1768, cy+y-897, float(row[name])) for name, (cx, cy) in RIGHT.items()})
    for flag, parts in (('parry', PARRY), ('dodge', DODGE)):
        found.update(parts if row[flag] == '1' else {})
    return found


def dim(*, light=.70, active=.55, done=.36, dx=0, drop=(), extra=()):
    """倒计时、E 键、右侧说明都在，只有目标行低于正常门槛的画面。active/done：计数像 0/1、1/1 的匹配分。"""
    found = {name: (x+(dx if x > 1700 else 0), y) for name, (x, y) in HUD.items()}
    del found['combat_objective']
    found.update({'combat_objective_light': (144, 270, light), 'combat_single_active': (240, 271, active), 'combat_single_done': (240, 271, done)})
    found.update(extra)
    return {name: at for name, at in found.items() if name not in drop}


if combat is not None:
    CLEAR = {**HUD, 'combat_single_active': (240, 271, .95)}              # 目标行清楚，总数为 1
    BOTH = {**PARRY, **DODGE}
    DIM = {
        'A': CLEAR, 'P': {**CLEAR, **PARRY}, 'D': {**CLEAR, **DODGE}, 'B': {**CLEAR, **BOTH},
        'n': HUD,                                                     # 目标行清楚，但总数不是 1
        'd': dim(), 'p': dim(extra=PARRY), 'v': dim(extra=DODGE), 'b': dim(extra=BOTH),
        'k': dim(extra={'combat_parry_icon': (960, 705)}),            # 只有普通右键图标
        'c': dim(extra=PARRY, drop=('combat_clock',)),                # 没有倒计时
        'e': dim(extra=PARRY, drop=('combat_e_key',)),                # 没有 E 键
        'h': dim(extra=PARRY, drop=('combat_shift_key',)),            # 没有右侧常驻说明（教程等）
        'm': dim(extra=PARRY, dx=60),                                 # HUD 布局与确认时不同
        'o': dim(extra=PARRY, light=.55),                             # 目标行几乎看不到
        'z': dim(extra=PARRY, active=.42, done=.54),                  # 1/1，取改字画面中最接近 0/1 的分数
        'w': dim(extra=PARRY, active=.55, done=.45),                  # 0/1 与 1/1 分不清
        'f': dim(extra=PARRY, active=.40, done=.20),                  # 计数看不清
        'g': dim(extra=PARRY, drop=('combat_single_active', 'combat_single_done')),  # 读不到计数（其他总数）
        'M': {name: (at[0]+(60 if at[0] > 1700 else 0), *at[1:]) for name, at in CLEAR.items()},  # 另一种布局，证据完整
        'q': {**dim(extra=PARRY), 'combat_single_active': (250, 271, .79)},  # 10/10：「0/1」出现在后一位
        't': {'combat_clock': HUD['combat_clock'], **PARRY},          # 只有倒计时和中央提示
    }


def read_all(rows, times=None, options=(True, True)):
    """真实 Player 与 Decision，按录像原始时间。返回 [(帧, 状态, 动作)]。"""
    config = {combat.OPTIONAL['parry']: options[0], combat.OPTIONAL['dodge']: options[1], combat.ATTACK: True}
    task, image = SimpleNamespace(config=config), np.zeros((1080, 1920, 3), np.uint8)
    player, decision, out = combat.Player(), combat.Decision(), []
    # 证据里没有画面，每帧传入的都是同一张黑图：战斗图标真查一次，后面用同一个结果，不重复匹配。
    look = combat.fight_icon.visible
    seen = look(image)
    with patch.object(combat.fight_icon, 'visible', lambda frame: seen if frame is image else look(frame)):
        for index, (frame, row) in enumerate(rows):
            now = times[index] if times else float(row['t_s'])
            state = player.step(image, task, scored_hit(scene(row)), now)
            out.append((frame, state, decision.next_action(state, config, now)))
    return out


def scored_hit(found):
    def hit(name, x, y, r, b, threshold=.90, scale=1.0):
        at = found.get(name) if scale == 1.0 else None
        inside = at and x <= at[0] < r and y <= at[1] < b
        return at[:2] if inside and (len(at) < 3 or at[2] >= threshold) else None
    hit.scaled = True
    hit.score = entries.scene_score(found)
    return hit


@unittest.skipIf(combat is None, '需要 NumPy')
class RecordedEvidenceTests(unittest.TestCase):
    # 帧: 动作。383、999、1168 在改动前整段不响应；1121、1324 提前；1068、1285 与改动前相同。
    WINDOWS = {(365, 400): {383: 'parry'},
               (945, 1345): {999: 'parry', 1068: 'parry', 1121: 'parry', 1168: 'dodge', 1285: 'parry', 1324: 'parry'},
               (2600, 2640): {2609: 'parry'}}

    def rows(self, first, last):
        """片段前接同一场第 78–80 帧（清楚读到 0/1），时间改到片段前 1 秒：相隔过久，不算片段内的完整确认。"""
        found = evidence()
        start = float(found[first]['t_s'])
        lead = [(n, dict(found[n], t_s=f'{start-1+(n-78)/30:.6f}')) for n in (78, 79, 80)]
        return lead + [(n, row) for n, row in found.items() if first <= n <= last]

    def test_each_recorded_prompt_is_answered_once(self):
        for window, expected in self.WINDOWS.items():
            with self.subTest(window=window):
                found = {n: action for n, _, action in read_all(self.rows(*window)) if action in combat.OPTIONAL}
                self.assertEqual(found, expected)

    def test_bridged_frames_only_carry_a_prompt(self):
        bridged = 0
        for window in self.WINDOWS:
            for n, state, action in read_all(self.rows(*window)):
                if state.get('bridged'):
                    bridged += 1
                    self.assertNotEqual(state['parry'], state['dodge'], n)
                    self.assertFalse(state['ultimate_ready'] or state['skill_ready'], n)
                    self.assertIn(action, (None, *combat.OPTIONAL), n)
        self.assertGreaterEqual(bridged, 9)

    def test_starting_inside_the_dim_stretch_is_not_answered(self):
        # 从 1128 起目标行一直读不清：没有先确认过战斗，1167 起的闪避不响应。
        out = read_all(self.rows(1128, 1173))
        self.assertEqual({state['page'] for n, state, _ in out if n >= 1128}, {'unknown'})
        self.assertEqual([action for n, _, action in out if n >= 1128 and action], [])

    def test_other_frame_rates_never_repeat_or_mix(self):
        rows = self.rows(945, 1345)
        labels = [(998, 1003, 'parry'), (1061, 1086, 'parry'), (1119, 1134, 'parry'), (1166, 1175, 'dodge'),
                  (1278, 1293, 'parry'), (1319, 1330, 'parry')]
        for every in (2, 3):
            for start in range(every):
                with self.subTest(every=every, start=start):
                    acts = [(n, a) for n, _, a in read_all(rows[:3] + rows[3+start::every]) if a in combat.OPTIONAL]
                    for first, last, kind in labels:
                        inside = [a for n, a in acts if first <= n <= last]
                        self.assertIn(inside, ([], [kind]))
                        acts = [(n, a) for n, a in acts if not first <= n <= last]
                    self.assertEqual(acts, [])

    def test_completed_count_on_the_same_dim_frames_is_not_answered(self):
        # 把泛红段的计数换成 1/1（分数取改字画面中最接近 0/1 的一组），其余证据不变。
        rows = self.rows(945, 1345)
        done = [(n, dict(row, active='0.42', done='0.48') if n >= 1128 else row) for n, row in rows]
        self.assertEqual([n for n, state, _ in read_all(done) if n >= 1128 and state.get('bridged')], [])
        self.assertNotIn(1168, [n for n, _, action in read_all(done) if action])

    def test_one_continuous_prompt_anywhere_is_answered_at_most_once(self):
        # 在录像的泛红段里移动一段持续提示：起点、长度、帧距的组合。
        rows = self.rows(975, 1345)
        for every in (1, 2, 3):
            for length in (10, 26, 45, 60):
                for start in range(985, 1290, 6):
                    moved = [(n, dict(row, parry=str(int(start <= n < start+length)), dodge='0')) for n, row in rows]
                    actions = [n for n, _, action in read_all(moved[:3] + moved[3::every]) if action == 'parry']
                    self.assertLessEqual(len(actions), 1, (every, length, start, actions))

    @unittest.skipUnless(HAS_OK, '需要 ok-script')
    def test_four_entries_press_once_per_recorded_prompt(self):
        rows = self.rows(945, 1345)
        start = float(rows[0][1]['t_s'])
        sequence = [(round(float(row['t_s'])-start, 4), n) for n, row in rows]
        with patch.dict(entries.SCENES, {n: scene(row) for n, row in rows}):
            for entry in ENTRIES:
                with self.subTest(entry=entry):
                    sim, result, _ = play(entry, sequence)
                    self.assertNotIsInstance(result, Exception, result)
                    self.assertEqual([key for _, key in answers(sim)],
                                     ['right', 'right', 'right', 'shift', 'right', 'right'])
                    self.assertEqual(sim.down, set())


@unittest.skipUnless(HAS_OK, '需要 NumPy 与 ok-script')
class BridgeTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(entries.SCENES, DIM)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_all(self, spec, **options):
        sequence = frames(spec) if isinstance(spec, str) else spec
        for entry in ENTRIES:
            sim, result, _ = play(entry, sequence, **options)
            self.assertEqual(sim.down, set(), entry)
            yield entry, sim, result

    def expect(self, spec, keys, **options):
        for entry, sim, result in self.run_all(spec, **options):
            with self.subTest(entry=entry, spec=str(spec)[:60]):
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual([key for _, key in answers(sim)], keys, sim.events)

    def test_prompt_in_a_dim_stretch_is_answered_once(self):
        for spec, keys in (('6A 6d 5p 6d 10A', ['right']), ('6A 6d 5v 6d 10A', ['shift']),
                           ('6A 5p 10A', ['right']), ('6A 6d 40p 10A', ['right']),
                           ('6A 3p 3P 3p 10A', ['right']),              # 同一段在清楚与变暗之间切换
                           ('6A 6d 4p 6d 4v 10A', ['right', 'shift']),
                           ('6A 6d 4p d 4p 10A', ['right'])):           # 段内漏检
            self.expect(spec, keys)

    def test_answer_comes_on_the_second_fresh_sighting(self):
        for entry, sim, _ in self.run_all('6A 6d 5p 10A'):
            with self.subTest(entry=entry):
                self.assertEqual(answers(sim), [(round(13*DT, 3), 'right')])
        self.expect('6A 6d p 6d 10A', [])  # 只看到一帧不响应

    def test_attack_stays_released_until_the_objective_is_readable(self):
        for entry, sim, _ in self.run_all('6A 6d 5p 6d 10A'):
            with self.subTest(entry=entry):
                dark, bright = 6*DT, 23*DT
                self.assertAlmostEqual(lefts(sim, 'up')[0], dark)
                self.assertEqual([t for t in lefts(sim) if dark <= t <= bright+1e-6], [])
                self.assertTrue([t for t in lefts(sim) if t > bright])

    def test_every_piece_of_evidence_is_required_in_the_same_frame(self):
        for kind in 'cehmoztwfgq':
            self.expect(f'6A 3d 6{kind} 10A', [])
        self.expect('6n 3d 6p 10n', [])      # 本场没有清楚读到过 0/1
        self.expect('6A 3d 6b 10A', [])      # 两种提示同时出现
        self.expect('6A 3d 6k 10A', [])      # 没有「化解」二字
        self.expect('6A 3d 6N 10A', [])      # 没有任何战斗 HUD，只有中央提示

    def test_thresholds_of_the_faint_objective_line(self):
        for given, keys in (({'light': .61}, ['right']), ({'light': .59}, []),
                            ({'active': .46, 'done': .33}, ['right']), ({'active': .44, 'done': .20}, []),
                            ({'active': .60, 'done': .47}, ['right']), ({'active': .60, 'done': .49}, [])):
            with patch.dict(entries.SCENES, {'x': dim(extra=PARRY, **given)}):
                self.expect('6A 3d 6x 10A', keys)

    def test_one_continuous_prompt_is_answered_once_across_page_changes(self):
        # 衔接到期、画面读不清或短暂没有 HUD，提示一直在：恢复后不再按。
        for spec in ('6A 30d 30p 6P 10A', '6A 30d 40p 6P 10A', '6A 5P 40p 6P 10A', '6A 5P 16o 6P 10A',
                     '6A 5P 16h 6P 10A', '6A 5P 20B 6P 10A', '6A 5P 16t 6P 10A'):
            self.expect(spec, ['right'])
        self.expect('6A 5D 45v 6D 10A', ['shift'])

    def test_visible_prompt_on_unconfirmed_pages_never_earns_an_answer(self):
        for spec in ('6A 3d 20o 10A', '6U 20p 10A', '6A 40d 20p 10A'):
            self.expect(spec, [])
        self.expect('6A 40d 20p 6P 10A', ['right'])  # 只在读清后响应

    def test_new_prompt_after_page_changes_is_still_answered(self):
        for spec, keys in (('6A 5P 14d 6P 10A', ['right', 'right']),      # 丢失超过 0.5 秒且期间没有提示
                           ('6A 5P 4A 6p 10A', ['right', 'right']),       # 已确认消失，新提示在泛红时出现
                           ('6A 5P 4A 10o 6P 10A', ['right', 'right']),   # 新提示先出现在不能响应的画面
                           ('6A 5P 3A 20o 6P 10A', ['right', 'right']),   # 闪断后重现已久，读清后补响应
                           ('6A 6d 4p 4v 4p 10A', ['right', 'shift', 'right'])):
            self.expect(spec, keys)

    def test_ambiguous_read_used_only_for_bridging_does_not_end_the_fight(self):
        # 只为衔接而做的读取出现多处匹配：不衔接，战斗照常继续。
        for message in ('视觉目标存在多个匹配', '无效视觉模板'):
            twice = RuntimeError(message)
            scenes = {'x': {**CLEAR, 'combat_single_active': twice}, 'y': {**CLEAR, **PARRY, 'combat_single_active': twice}}
            with patch.dict(entries.SCENES, scenes):
                self.expect('6x 5y 6x', ['right'])
                self.expect('6x 3d 6p 10x', [])  # 没有清楚读到 0/1
            # 目标行读不清时 main 不会读到这些项目。目标行自身的冲突见 PlayerBoundaryTests。
            for name in ('combat_e_key', 'combat_lock_hint', 'combat_parry_icon', 'combat_dodge_key',
                         'combat_shift_key'):
                with patch.dict(entries.SCENES, {'x': {**DIM['p'], name: twice}}):
                    self.expect('6A 3d 6x 10A', [])

    def test_other_errors_while_bridging_still_stop(self):
        with patch.dict(entries.SCENES, {'x': {**CLEAR, 'combat_single_active': RuntimeError('其他错误')},
                                         'y': {**DIM['p'], 'combat_e_key': RuntimeError('其他错误')}}):
            for spec in ('6x', '6A 3d 6y'):
                for entry, sim, result in self.run_all(spec):
                    with self.subTest(entry=entry, spec=spec):
                        self.assertIn('其他错误', str(result))
                        self.assertIsInstance(result, RuntimeError)

    def test_unknown_or_single_confirmation_start_is_not_bridged(self):
        for spec in ('12p', '6d 6p', '6U 6p', 'A 6p', '6U A 6d 6p', '6U A 40d A 6p'):
            self.expect(spec, [])
        self.expect('6U A 6d A 6d 6p 4A', ['right'])  # 间隔内两次完整确认
        self.expect('6A M 3d 6m', [])                 # 换布局后只确认过一次
        self.expect('6A 2M 3d 6m', ['right'])

    def test_bridge_is_bounded_and_never_extends_itself(self):
        # 最后一次完整确认在 0.20 秒，上限 1.5 秒。
        self.expect('6A 33d 6p 10A', ['right'])
        self.expect('6A 38d 6p 10A', [])
        self.expect('6A 6d 4p 26d 6v 10A', ['right'])  # 衔接期间响应过的提示不续期

    def test_lost_clock_or_other_page_needs_confirmation_again(self):
        for lost in 'UCNc':  # 演出、暂停菜单、选卡、非战斗页都看不到倒计时
            if lost == 'C':
                continue
            self.expect(f'6A 3d {lost} 6p 4d', [])
            self.expect(f'6A 3d 2{lost} A 6p 4d', [])
            self.expect(f'6A 3d 2{lost} 3A 6p 4d', ['right'])

    def test_unknown_page_says_whether_the_countdown_is_still_shown(self):
        """打轴凭它决定漏认时照排好的接着按，还是马上停手。"""
        task = SimpleNamespace(config=dict.fromkeys(combat.OPTIONAL.values(), True))
        for found, clock in ((DIM['t'], True), (DIM['d'], True), (DIM['c'], False), ({}, False)):
            state = combat.Player().step(np.zeros((1080, 1920, 3), np.uint8), task, scored_hit(found), 1.)
            self.assertEqual((state['page'], state['clock']), ('unknown', clock))

    def test_fight_that_ends_while_dim_gets_no_input(self):
        for ending in ('4z 6U', '6U', '2z 10N'):
            for entry, sim, result in self.run_all(f'6A 6d {ending}'):
                with self.subTest(entry=entry, ending=ending):
                    self.assertNotIsInstance(result, Exception, result)
                    self.assertEqual([e for e in sim.events if e[1] == 'down' and e[0] > .24], [])

    def test_dropped_frames_drop_the_confirmation(self):
        self.expect(frames('6A 2d') + frames('6p 6d', start=.9), [])   # 相隔 0.62 秒
        self.expect(frames('6A 2d') + frames('6p 6d', start=.7), ['right'])

    def test_stop_conditions_release_and_send_nothing_more(self):
        for event, reason in (('focus', '失焦'), ('f10', 'F10'), ('takeover', '按键或鼠标'), ('pause', '暂停'),
                              ('identity', '发生变化'), ('error', '异常')):
            for at in (.45, .50):  # 看到提示前后；0.52 秒本应响应
                for entry, sim, result in self.run_all('6A 6d 20p', event=event, at=at):
                    with self.subTest(entry=entry, event=event, at=at):
                        self.assertIsInstance(result, RuntimeError)
                        self.assertIn(reason, str(result))
                        self.assertEqual(answers(sim), [])

    def test_cover_during_the_dim_stretch_waits_and_reconfirms(self):
        for entry, sim, result in self.run_all('6A 6d 80p 6A 5p 10A', covers=[(.45, 1.)]):
            with self.subTest(entry=entry):
                self.assertNotIsInstance(result, Exception, result)
                self.assertEqual([key for _, key in answers(sim)], ['right'])
                self.assertGreater(answers(sim)[0][0], 98*DT)

    def test_switches_still_decide(self):
        for entry in ENTRIES:
            for off, kind in (('parry', 'p'), ('dodge', 'v')):
                with self.subTest(entry=entry, off=off):
                    sim, _, _ = play(entry, frames(f'6A 6d 6{kind} 10A'),
                                     config=entries.settings(entry, **{off: False}))
                    self.assertEqual(answers(sim), [])


@unittest.skipIf(combat is None, '需要 NumPy')
class PlayerBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.image = np.zeros((1080, 1920, 3), np.uint8)
        self.task = SimpleNamespace(config={option: True for option in combat.OPTIONAL.values()})

    def test_callers_without_a_clock_keep_full_evidence(self):
        # 旅馆选门等调用方不给时间。
        player = combat.Player()
        for found in (CLEAR, CLEAR, CLEAR):
            self.assertEqual(player.step(self.image, self.task, scored_hit(found))['page'], 'combat')
        self.assertEqual(player.step(self.image, self.task, scored_hit(DIM['p']))['page'], 'unknown')
        self.assertEqual(player.reject, '目标行')

    def test_training_entry_check_is_unchanged(self):
        self.assertTrue(combat.training_visible(self.image, scored_hit(CLEAR)))
        for kind in 'dpv':
            self.assertFalse(combat.training_visible(self.image, scored_hit(DIM[kind])))

    def test_ambiguous_faint_match_is_unknown_instead_of_stopping(self):
        player, now = combat.Player(), 0
        for now in (0, .04, .08):
            player.step(self.image, self.task, scored_hit(CLEAR), now)
        base = scored_hit(DIM['p'])

        def hit(name, *box, threshold=.90, scale=1.0):
            if name == 'combat_objective_light' and threshold < .78:
                raise RuntimeError('视觉目标存在多个匹配')
            return base(name, *box, threshold=threshold, scale=scale)
        hit.scaled = True
        self.assertEqual(player.step(self.image, self.task, hit, .12)['page'], 'unknown')

    def confirmed(self, player, image):
        for now in (0, .04, .08):
            self.assertEqual(player.step(image, self.task, scored_hit(CLEAR), now)['page'], 'combat')

    def test_bridged_frame_never_reports_a_ready_skill(self):
        image, player = self.image + 255, combat.Player()
        lit = {**DIM['p'], 'combat_e_lit': (1809, 871)}
        self.confirmed(player, image)
        self.assertTrue(player.step(image, self.task, scored_hit({**CLEAR, 'combat_e_lit': (1809, 871)}), .12)['skill_ready'])
        state = player.step(image, self.task, scored_hit(lit), .16)
        self.assertTrue(state['bridged'] and state['parry'])
        self.assertFalse(state['skill_ready'] or state['ultimate_ready'])

    def test_hotel_text_reading_is_not_used_while_bridging(self):
        # 衔接只认随包模板；较慢的文字识别仍用于目标行清楚的画面。
        calls = []
        self.task.ocr = lambda **_: calls.append(1) or ()
        self.image[694:716, 940:980:3] = self.image[727:745, 944:976:3] = 220
        player = hotel_fight.RoomPlayer()
        player.dodge = True
        self.confirmed(player, self.image)
        self.assertEqual(len(calls), 3)
        self.assertEqual(player.step(self.image, self.task, scored_hit(DIM['d']), .12)['page'], 'unknown')
        self.assertEqual(len(calls), 3)

    def test_bridged_frame_does_not_confirm_that_the_other_prompt_ended(self):
        # 66 毫秒一帧：化解后只有一帧衔接的闪避和一帧完整画面，不够两帧完整确认，化解仍是同一段。
        base = dict(page='combat', timed=True, layout=0, parry=False, dodge=False,
                    ultimate_ready=False, skill_ready=False)
        parry, faint = dict(base, parry=True), dict(base, dodge=True, bridged=True)
        decision, config = combat.Decision(), {**self.task.config, combat.ATTACK: True}
        sent = [decision.next_action(state, config, n*.066) for n, state in enumerate(
            (base, base, parry, parry, faint, base, parry, parry))]
        self.assertEqual([action for action in sent if action in combat.OPTIONAL], ['parry'])

    def test_ambiguous_prompt_on_an_unconfirmed_page_is_ignored(self):
        def hit(name, *box, threshold=.90, scale=1.0):
            if name in PARRY:
                raise RuntimeError('视觉目标存在多个匹配')
        hit.scaled = True
        state = combat.Player().step(self.image, self.task, hit, 0)
        self.assertEqual((state['page'], state['sighted']), ('unknown', ()))

    def test_missing_count_template_or_plain_matcher_is_not_bridged(self):
        for missing in combat.SINGLE_MARKS:
            player, hit = combat.Player(), scored_hit(DIM['p'])
            self.confirmed(player, self.image)
            score = hit.score
            hit.score = lambda name, *box: None if name == 'combat_'+missing else score(name, *box)
            self.assertEqual(player.step(self.image, self.task, hit, .12)['page'], 'unknown', missing)
        player, hit = combat.Player(), scored_hit(DIM['p'])
        self.confirmed(player, self.image)
        del hit.score  # 旅馆选门等只给命中结果的调用方
        self.assertEqual(player.step(self.image, self.task, hit, .12)['page'], 'unknown')

    def test_untimed_fight_is_not_bridged(self):
        self.task.config[combat.SINGLE] = True
        single = {k: v for k, v in CLEAR.items() if k != 'combat_clock'}
        player = combat.Player()
        for now in (0, .04, .08):
            self.assertEqual(player.step(self.image, self.task, scored_hit(single), now)['page'], 'combat')
        self.assertEqual(player.step(self.image, self.task, scored_hit(DIM['p']), .12)['page'], 'unknown')


if __name__ == '__main__':
    unittest.main()
