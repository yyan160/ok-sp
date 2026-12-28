"""轴的文字格式、保存，以及提醒和程序打怎么一步步往下走。"""
import tempfile
import unittest
from pathlib import Path

from src import axis_overlay
from src.daily_flow import axis
from src.daily_flow.axis_follow import BLIND, Follow
from src.daily_flow.axis_play import ABSENT, JOINED, LIT_WAIT, RECOVER, STRAY, SWITCH_GAP, SWITCH_WAIT, Play, Seen

TEXT = """名称: 测试队
队伍: 灰姑娘, 汀思黎, 库拉蒂
[启动]
库拉蒂 技能, 绝技?
[循环]
灰姑娘 技能, 普攻 3秒
汀思黎 绝技, 普攻 1.5秒
"""


def kinds(steps):
    return [(s.kind, s.slot or s.seconds or s.optional) for s in steps]


class TextTests(unittest.TestCase):
    def test_new_names_display_but_old_names_are_saved(self):
        old = '名称: 练习\n队伍: 灰姑娘\n[循环]\n+灰姑娘 奇袭{满环}, 长按技能 1.5秒?+长按普攻 2秒{蓄力}\n'
        new = '+灰姑娘 奇袭技{满环}, 技能长按 1.5秒?+蓄力 2秒{蓄力}'
        found = axis.parse(old)
        self.assertEqual(axis.parse('名称: 练习\n队伍: 灰姑娘\n'+new), found)
        self.assertEqual(axis.dump(found), old)
        self.assertEqual([axis.describe(step, found.team) for step in found.loop],
                         ['用奇袭技换上灰姑娘', '技能长按 1.5秒', '蓄力 2秒'])
        for name in ('重击', '长按A', '长按普攻'):
            self.assertEqual(axis.parse('队伍: 灰姑娘\n1 长按E, '+name).steps,
                             axis.parse('队伍: 灰姑娘\n1 技能长按, 蓄力').steps)
        for name in ('奇袭', '奇袭技', '化解'):
            with self.assertRaisesRegex(axis.AxisError, '不认识的动作'):
                axis.parse('队伍: 灰姑娘\n1 普攻, '+name)

    def test_opening_can_end_after_a_joined_step(self):
        text = '名称: 起手\n队伍: 灰姑娘\n[启动]\n灰姑娘 技能+长按普攻 1秒\n'
        found = axis.parse(text+'[循环]\n')
        self.assertEqual(axis.dump(found), text)
        self.assertEqual(found.group(2), (1, 2))
        self.assertEqual(set(axis_overlay.places(found, 1, 90)), {0, 1, 2})
        self.assertIsNone(found.at(3))
        self.assertIsNone(found.entry(3))
        with self.assertRaisesRegex(axis.AxisError, '启动和循环都没有步骤'):
            axis.parse('队伍: 灰姑娘\n[启动]\n[循环]')

    def test_hold_and_release_are_paired_in_the_same_section(self):
        team = '队伍: 灰姑娘, 汀思黎\n'
        text = '1 按住普攻{别松手}\n2 奇袭, 等待 0.07秒\n1 松开普攻'
        found = axis.parse(team+text)
        self.assertEqual(axis.parse(axis.dump(found)), found)
        self.assertEqual(axis.number(.05), '0.05')
        self.assertEqual(axis.how(found.at(3), holding=True), '继续按住左键 0.07 秒')
        self.assertEqual([found.holding(n) for n in range(7)], [False, False, True, True, True, True, False])
        for line, error in (('1 松开普攻, 普攻', '先按住'), ('1 普攻, 按住普攻', '结束前'),
                            ('[启动]\n1 按住普攻\n[循环]\n1 松开普攻, 普攻', '启动'),
                            ('1 按住普攻, 等待 0.1秒, 按住普攻, 松开普攻', '只能'),
                            ('1 按住普攻, 技能, 松开普攻', '只能')):
            with self.subTest(line=line), self.assertRaisesRegex(axis.AxisError, error):
                axis.parse(team+line)
        with self.assertRaisesRegex(axis.AxisError, '两位'):
            axis.parse(team+'1 等待 0.001秒', draft=True)

    def test_reads_and_writes_the_same(self):
        found = axis.parse(TEXT)
        self.assertEqual(found.team, ('灰姑娘', '汀思黎', '库拉蒂'))
        self.assertEqual(kinds(found.opening), [('switch', 3), ('skill', False), ('ultimate', True)])
        self.assertEqual(kinds(found.loop), [('switch', 1), ('skill', False), ('attack', 3.),
                                             ('switch', 2), ('ultimate', False), ('attack', 1.5)])
        self.assertEqual(axis.parse(axis.dump(found)), found)

    def test_notes_belong_to_one_cell_and_survive_saving(self):
        self.assertEqual(axis.dump(axis.parse(TEXT)), TEXT)
        text = ('名称: 练习\n队伍: 灰姑娘, 汀思黎\n[循环]\n'
                '灰姑娘 切人{开场}, 长按技能 1.5秒?{等黄圈再按}+处决?{等?？+＋,，、;；2秒: Q}\n'
                '+汀思黎 奇袭{等满环}+普攻 3秒{' + '等'*20 + '}\n')
        found = axis.parse(text)
        self.assertEqual([s.note for s in found.steps], ['开场', '等黄圈再按', '等?？+＋,，、;；2秒: Q', '等满环', '等'*20])
        self.assertEqual(kinds(found.steps), [('switch', 1), ('hold_skill', 1.5), ('finish', True),
                                              ('ambush', 2), ('attack', 3.)])
        self.assertTrue(found.at(1).optional)
        self.assertEqual(found.group(4), (1, 4))
        self.assertEqual(found.slot(4), 2)
        self.assertEqual(axis.dump(found), text)
        store = axis.Store(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertEqual(store.load(store.save(found)), found)

    def test_invalid_notes_never_drop_the_next_step(self):
        for note in ('字'*21, '换\n行', '多{层}', '没}了', '忽略#后面', '制\t表'):
            with self.subTest(note=note):
                with self.assertRaisesRegex(axis.AxisError, '第 2 行：备注'):
                    axis.parse('队伍: 灰姑娘\n1 技能{'+note+'}, 绝技', draft=True)
                with self.assertRaisesRegex(axis.AxisError, '备注'):
                    axis.dump(axis.Axis(loop=(axis.Step('skill', note=note),)))
        old = axis.parse('队伍: 奇袭, 新{人}\n奇袭 技能 # {注释}\n新{人} 绝技')
        self.assertEqual(axis.parse(axis.dump(old)), old)

    def test_everyday_spellings(self):
        found = axis.parse('队伍：厄什栗、tinsley\n厄什栗：E，Q？，平A 2s；闪避、等待0.5\n2 长按技能 2秒，重击')
        self.assertEqual(found.team, ('灰姑娘', '汀思黎'))
        self.assertEqual(kinds(found.loop), [('switch', 1), ('skill', False), ('ultimate', True), ('attack', 2.),
                                             ('dodge', False), ('wait', .5), ('switch', 2), ('hold_skill', 2.),
                                             ('charge', 1.)])

    def test_every_problem_is_listed_with_its_line(self):
        with self.assertRaises(axis.AxisError) as raised:
            axis.parse('队伍: 灰姑娘\n[爆发]\n灰姑娘 飞天\n张三 技能\n')
        self.assertEqual([p.split('：')[0] for p in raised.exception.problems], ['第 2 行', '第 3 行', '第 4 行'])

    def test_unfinished_axis_can_be_kept_but_not_used(self):
        blank = axis.Axis('空的', ('灰姑娘', axis.EMPTY, '库拉蒂'), (), (axis.make('switch', 2), axis.make('skill')))
        text = axis.dump(blank)
        self.assertEqual(axis.parse(text, draft=True), blank)
        with self.assertRaisesRegex(axis.AxisError, '没有 2 号位'):
            axis.parse(text)

    def test_loop_must_take_time(self):
        self.assertTrue(axis.check(axis.Axis(team=('灰姑娘',), loop=(axis.make('switch', 1), axis.make('dodge')))))

    def test_new_character_is_kept_as_typed(self):
        found = axis.parse('队伍: 灰姑娘, 新角色 甲\n2 技能')
        self.assertEqual(found.team[1], '新角色 甲')
        self.assertEqual(axis.parse(axis.dump(found)).loop, found.loop)

    def test_joined_steps(self):
        """「+」可以写在人名前，也可以写在动作前；写出去再读回来不变。"""
        found = axis.parse('队伍: 灰姑娘, 汀思黎\n灰姑娘 技能+绝技?, 普攻 2秒\n+汀思黎 +技能, 普攻 1秒')
        self.assertEqual([s.joined for s in found.loop], [False, False, True, False, True, True, False])
        self.assertEqual(axis.parse(axis.dump(found)), found)
        self.assertEqual([found.group(n) for n in range(7)], [(0, 0), (1, 2), (1, 2), (3, 5), (3, 5), (3, 5), (6, 6)])
        ring = axis.Axis(team=('灰姑娘',), loop=tuple(axis.replace(axis.make(k, 1), joined=True) for k in ('switch', 'attack')))
        self.assertLess(ring.group(5)[1], 9)  # 一整圈都连着时也不会没完没了

    def test_steps_before_anyone_is_chosen(self):
        draft = axis.Axis('半成品', ('灰姑娘',), (axis.make('skill'), axis.make('attack')), (axis.make('ultimate'),))
        self.assertEqual(axis.parse(axis.dump(draft), draft=True), draft)
        self.assertIn('「启动」的第一步要先选谁上场', axis.check(draft))

    def test_store(self):
        with tempfile.TemporaryDirectory() as folder:
            store = axis.Store(Path(folder)/'axes')
            self.assertEqual((store.names(), store.using()), ([], ''))
            store.save(axis.parse(TEXT))
            self.assertEqual(store.using(), '测试队')
            self.assertEqual(store.load('测试队'), axis.parse(TEXT))
            self.assertEqual(store.free('测试队'), '测试队 2')
            store.save(axis.Axis('../坏:名'))
            self.assertEqual([p.parent.name for p in Path(folder).rglob('*.axis')], ['axes']*2)


class FollowTests(unittest.TestCase):
    def test_only_the_players_release_advances_the_release_tile(self):
        follow = Follow(axis.parse('队伍: 灰姑娘, 汀思黎\n1 按住普攻\n2 奇袭, 松开普攻, 等待 1秒'))
        follow.look(1, 0.)
        follow.press('lmb', .1)
        self.assertEqual(follow.step.kind, 'ambush')
        follow.press('2', .3)
        follow.look(2, .5)
        follow.press('lmb', .6)
        self.assertEqual(follow.step.kind, 'release')
        self.assertIn('松开左键', axis.how(follow.step))
        follow.release('lmb', .7)
        self.assertEqual(follow.step.kind, 'wait')

    def test_a_wait_that_is_over_ends_at_the_key_not_at_the_next_frame(self):
        """等 0.07 秒，0.071 秒就松手，下一张画面还没来：这一下算松开那格。早一点松也不卡在那格。"""
        text = '队伍: 灰姑娘\n1 按住普攻, 等待 0.07秒, 松开普攻, 等待 1秒, 按住普攻, 等待 0.07秒, 松开普攻'
        for late, ticks in ((.071, 0), (.071, 1), (.05, 1), (.3, 0)):
            with self.subTest(late=late, ticks=ticks):
                follow = Follow(axis.parse(text))
                follow.look(1, 0.)
                follow.press('lmb', .1)
                self.assertEqual(follow.step.kind, 'wait')
                follow.release('lmb', .1+late)
                if ticks:
                    follow.tick(.2)
                self.assertEqual((follow.track.n, follow.step.seconds), (4, 1.))
                follow.press('lmb', 1.42)       # 一秒过了就按住，也不用等画面
                self.assertEqual((follow.track.n, follow.step.kind), (6, 'wait'))
                self.assertIsNone(follow.slip)
        follow = Follow(axis.parse(text))
        follow.look(1, 0.)
        follow.press('lmb', .1)
        follow.tick(.5)
        self.assertEqual(follow.step.kind, 'release')       # 还按着，就等他松

    def setUp(self):
        self.follow = Follow(axis.parse(TEXT))

    def at(self):
        step = self.follow.step
        return step.kind, step.slot

    def test_f_and_ambush_follow_the_player(self):
        follow = Follow(axis.parse('队伍: 灰姑娘, 汀思黎\n1 处决\n2 奇袭, 绝技'))
        follow.look(1, 0)
        follow.look(1, .1, finish=False)
        follow.press('f', .2)
        self.assertEqual((follow.step.kind, follow.step.key), ('ambush', '2'))
        follow.press('2', .5)
        self.assertEqual((follow.step.kind, follow.slip), ('ultimate', None))
        follow.look(1, .6)
        follow.look(1, 1.2)
        self.assertEqual(follow.step.kind, 'ambush')  # 没切成
        self.follow.press('f', 0)
        self.assertIsNone(self.follow.slip)  # 老轴不把 F 算作按错

    def test_optional_finish_skips_only_without_the_prompt(self):
        follow = Follow(axis.parse('队伍: 灰姑娘\n1 处决?, 技能'))
        for t in (0, .1, .6):
            follow.look(1, t, finish=True)
        self.assertEqual(follow.step.kind, 'finish')
        for t in (.7, 1.2):
            follow.look(1, t, finish=False)
        self.assertEqual(follow.step.kind, 'skill')

    def test_right_keys_move_the_arrow(self):
        self.assertEqual(self.at(), ('switch', 3))
        self.follow.press('3', 0)
        self.follow.press('e', .5)
        self.assertEqual(self.at(), ('ultimate', 0))
        self.follow.press('q', 1)
        self.follow.press('1', 5)
        self.follow.press('e', 5.5)
        self.assertEqual(self.at(), ('attack', 0))

    def test_attack_counts_from_the_first_click(self):
        self.follow.press('3', 0), self.follow.press('1', 1), self.follow.press('e', 2)
        self.assertEqual(self.follow.tick(9), 0)
        self.follow.press('lmb', 10), self.follow.release('lmb', 10.1), self.follow.press('lmb', 10.4)
        self.assertAlmostEqual(self.follow.tick(11.5), .5)
        self.follow.tick(13.1)
        self.assertEqual(self.at(), ('switch', 2))

    def test_button_held_from_the_step_before(self):
        self.follow.press('3', 0), self.follow.press('1', 1)
        self.follow.press('lmb', 1.2)
        self.follow.press('e', 2)
        self.assertAlmostEqual(self.follow.tick(3.5), .5)

    def test_skipping_ahead_and_unrelated_keys(self):
        self.follow.press('shift', 0), self.follow.press('lmb', 0)
        self.assertIsNone(self.follow.slip)  # 闪避和普攻随时能按
        for key in 'q2':  # 该切到 3 号位
            self.follow.press(key, 1)
            self.assertEqual((self.at(), self.follow.slip.words), (('switch', 3), '按错了，该切到库拉蒂'))
        self.follow.press('3', 2), self.follow.press('e', 2.1), self.follow.press('q', 2.2)
        self.follow.look(3, 2.3)
        self.follow.press('2', 3)  # 该切到 1 号位
        self.assertEqual(self.at(), ('switch', 1))
        for t in (3.2, 3.8, 4.3):  # 真的换了人并一直打着，箭头才跟过去
            self.follow.look(2, t)
        self.assertEqual((self.at(), self.follow.axis.slot(self.follow.track.n)), (('ultimate', 0), 2))
        self.assertEqual(self.follow.slip.missed, 5)

    def test_missed_steps_are_marked(self):
        self.follow.press('3', 0), self.follow.press('1', 1)
        self.assertEqual((self.at(), self.follow.slip.words, self.follow.slip.missed), (('skill', 0), '漏了「技能」', 1))
        self.follow.press('2', 2)  # 普攻还没开始就切走，和技能一起算漏
        self.assertEqual((self.at(), self.follow.slip.words, self.follow.slip.missed), (('ultimate', 0), '漏了 2 步', 5))

    def test_pressing_a_skipped_skill_later_is_not_a_mistake(self):
        follow = Follow(axis.parse('队伍: 灰姑娘\n灰姑娘 绝技?, 普攻 9秒'))
        for t in (0, .3, .8):
            follow.look(1, t, ultimate=False)
        self.assertEqual(follow.step.kind, 'attack')
        follow.press('q', 2)
        self.assertEqual((follow.step.kind, follow.slip), ('attack', None))
        follow.press('e', 3)
        self.assertEqual((follow.step.kind, follow.slip.words, follow.slip.missed), ('attack', '按错了，该按普攻', None))

    def test_unreadable_team_is_explained(self):
        self.follow.look(3, 0)
        self.follow.look(None, 1)
        self.assertEqual(self.follow.unclear(1+BLIND-.1), '')
        self.assertIn('看不清', self.follow.unclear(1+BLIND))
        self.follow.away()  # 大招演出：没有战斗界面，不算看不清
        self.assertEqual(self.follow.unclear(9), '')

    def test_dark_skill_does_not_count(self):
        self.follow.press('3', 0)
        self.follow.look(3, .1, skill=False)
        self.follow.press('e', .2)
        self.assertEqual(self.at(), ('skill', 0))
        self.assertEqual((self.follow.slip.time, self.follow.slip.words), (.2, '技能还没好'))
        self.follow.look(3, .3, skill=True)
        self.follow.press('e', .4)
        self.assertEqual(self.at(), ('ultimate', 0))

    def test_optional_step_is_skipped_when_dark(self):
        self.follow.press('3', 0), self.follow.press('e', .2)
        for t in (.3, .5, .8):
            self.follow.look(3, t, ultimate=False)
        self.assertEqual(self.at(), ('switch', 1))

    def test_switch_that_did_not_work_comes_back(self):
        self.follow.look(3, 0)
        self.follow.press('e', .1), self.follow.press('1', .5)
        self.assertEqual(self.at(), ('skill', 0))
        self.follow.look(3, .6), self.follow.press('1', .9)
        self.assertEqual((self.at(), self.follow.slip), (('skill', 0), None))  # 没反应就再按一次，不算按错
        self.follow.look(3, 1.1)
        self.assertEqual((self.at(), self.follow.slip.words), (('switch', 1), '没切成，再按一次 1'))
        self.follow.press('1', 1.4), self.follow.look(1, 1.6)
        self.assertEqual((self.at(), self.follow.slip), (('skill', 0), None))  # 按对了就不再标红

    def test_switching_again_too_soon_is_explained(self):
        """游戏里两次切人至少隔 0.4 秒，按早了没反应：箭头不走，提示再按一次。"""
        self.follow = Follow(axis.parse('队伍: 灰姑娘, 汀思黎, 库拉蒂\n灰姑娘 普攻 1秒\n汀思黎 闪避\n+库拉蒂 普攻 1秒'))
        self.follow.track.n = 2
        self.follow.press('2', 5.)
        self.follow.press('shift', 5.1)
        self.follow.press('3', 5.2)
        self.assertEqual((self.follow.track.n, self.follow.slip.words), (4, '切得太快，游戏没认，再按一次 3'))
        self.follow.press('3', 5.45)
        self.assertEqual(self.follow.track.n, 5)

    def test_somebody_else_first_moves_the_arrow_to_them(self):
        """第一步就换成了别人（入场时按 3 没反应，接着按了 4）：跟过去，不会一直停在第一步。"""
        follow = Follow(axis.parse('队伍: 灰姑娘, 汀思黎, 库拉蒂, 考狄莱\n库拉蒂 技能\n考狄莱 普攻 2秒\n灰姑娘 普攻 2秒'))
        for n in range(20):
            follow.look(1, n/10)
        self.assertEqual((follow.track.n, follow.slip), (0, None))  # 还没切，正常等着
        follow.press('4', 2.)
        for n in range(20):
            follow.look(4, 2.1+n/10)
        self.assertEqual((follow.step.kind, follow.axis.slot(follow.track.n)), ('attack', 4))
        self.assertIn('漏了', follow.slip.words)

    def test_blind_frames_change_nothing(self):
        self.follow.press('3', 0)
        for t in range(1, 9):
            self.follow.look(None, t)
        self.assertEqual(self.at(), ('skill', 0))


class Game:
    """够用的假战斗：换人、技能冷却、大招演出。"""

    def __init__(self, slot=1, dead=(), cooldown=6.):
        self.slot, self.dead, self.cooldown = slot, dead, cooldown
        self.ready = dict.fromkeys((1, 2, 3), 0.)
        self.full = dict.fromkeys((1, 2, 3), True)
        self.keys, self.now, self.held = [], 0., None

    def seen(self):
        lit, full = self.now >= self.ready[self.slot], self.full[self.slot]
        return Seen(self.slot, lit, not lit, full, not full)

    def run(self, play, seconds, step=.1):
        end = self.now + seconds
        while self.now < end:
            move = play.next(self.seen(), self.now)
            self.held = move
            if move not in ('attack', 'idle', 'hold_skill'):
                self.keys.append((round(self.now, 1), move))
                if move.isdigit() and int(move) not in self.dead:
                    self.slot = int(move)
                elif move == 'e' and self.now >= self.ready[self.slot]:
                    self.ready[self.slot] = self.now + self.cooldown
                elif move == 'q' and self.full[self.slot]:
                    self.full[self.slot] = False
                    self.now += 3.  # 演出期间没有战斗画面，不会来问
            self.now += step


class PlayTests(unittest.TestCase):
    def test_missing_finish_waits_or_skips_and_ambush_uses_slot(self):
        for mark, limit in (('?', RECOVER), ('', LIT_WAIT)):
            play = Play(axis.parse(f'队伍: 灰姑娘, 汀思黎\n1 处决{mark}\n2 奇袭, 普攻 3秒'))
            moves = [play.next(Seen(1, skill=True, ultimate=True, finish=False), n/10)
                     for n in range(round(limit*10)+3)]
            self.assertNotIn('f', moves)
            self.assertAlmostEqual(moves.index('2')/10, limit, delta=.11)
            self.assertEqual(play.next(Seen(2), limit+.4), 'attack')
            self.assertEqual(bool(play.notes), not mark)

    def test_plays_in_order(self):
        game, play = Game(), Play(axis.parse(TEXT))
        game.run(play, 13)
        self.assertEqual([k for _, k in game.keys], ['3', 'e', 'q', '1', 'e', '2', 'q', '1', 'e'])
        self.assertEqual(play.track.n, len(play.axis.steps)+2)  # 技能按满 0.3 秒就接普攻

    def test_attack_time_counts_only_while_fighting(self):
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 普攻 3秒, 闪避'))
        seen, now, moves = Seen(1), 0., []
        for _ in range(20):
            moves.append(play.next(seen, now))
            now += .1
        now += 30  # 玩家接管了半分钟
        for _ in range(12):
            moves.append(play.next(seen, now))
            now += .1
        self.assertEqual(moves[:29], ['attack']*29)
        self.assertIn('shift', moves[29:])

    def test_dead_teammate_is_skipped_for_a_while(self):
        game, play = Game(dead=(2,)), Play(axis.parse(TEXT))
        game.run(play, 20)
        tried = [t for t, k in game.keys if k == '2']
        self.assertAlmostEqual(tried[-1]-tried[0], SWITCH_WAIT, delta=.5)
        self.assertLessEqual(max(b-a for a, b in zip(tried, tried[1:])), SWITCH_GAP+.15)
        self.assertIn('切到汀思黎', play.notes[0])
        game.run(play, ABSENT+8)
        self.assertGreater(len([1 for _, k in game.keys if k == '2']), len(tried))
        self.assertGreater(len([1 for _, k in game.keys if k == 'e']), 3)  # 其余的人照常轮

    def test_slow_motion_does_not_use_up_a_step(self):
        """普攻 2 秒里来了一次闪避，游戏慢下来 0.9 秒：这段几乎不算，后面的技能才赶得上转好。"""
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 普攻 2秒, 技能?'))
        times = [n/20 for n in range(21)] + [1.9+n/20 for n in range(60)]
        ends = next(t for t in times if play.next(Seen(1), t) and play.track.step.kind == 'skill')
        self.assertAlmostEqual(ends, 2.65, delta=.06)

    def test_grey_icons_right_after_being_hit_are_not_skipped(self):
        """没化解好被打中，两个图标都会灰一会儿：先打着等，不当作没转好。"""
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 绝技?, 普攻 9秒'))
        for t in (0, .05, .1, .15, .2, 5.4, 5.5, 5.6, 5.7, 5.8, 5.9, 6.):  # 中间 5 秒是没应对好的提示
            play.next(Seen(1, ultimate_dark=True), t)
        self.assertEqual(play.next(Seen(1, ultimate=True), 6.1), 'q')
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 绝技?, 普攻 9秒'))
        ends = next(n/20 for n in range(99) if play.next(Seen(1, ultimate_dark=True), n/20) and play.track.step.kind == 'attack')
        self.assertAlmostEqual(ends, RECOVER, delta=.06)

    def test_long_recovery_after_a_cutscene_is_not_a_dead_teammate(self):
        """灰姑娘爆发结束时自动放第二段绝技：演出加收势有六七秒切不了人。"""
        play = Play(axis.parse('队伍: 灰姑娘, 汀思黎\n灰姑娘 普攻 1秒\n汀思黎 普攻 9秒'))
        times = [n/10 for n in range(25)] + [6+n/10 for n in range(30)]  # 中间 3.6 秒没有战斗画面
        moves = [play.next(Seen(1), t) for t in times]
        self.assertGreater(moves.count('2'), 8)
        self.assertEqual((play.notes, play.track.step.kind), ([], 'switch'))
        play.next(Seen(2), 9.)
        self.assertEqual(play.track.step.kind, 'attack')

    def test_required_skill_waits_then_gives_up(self):
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 技能, 普攻 1秒'))
        now, moves = 0., []
        while not play.notes and now < LIT_WAIT+5:
            moves.append(play.next(Seen(1, False, True), now))
            now += .1
        self.assertEqual(set(moves[2:]), {'attack'})
        self.assertAlmostEqual(now, LIT_WAIT, delta=.5)

    def test_press_that_did_nothing_is_repeated_once(self):
        play = Play(axis.parse('队伍: 库拉蒂\n库拉蒂 技能, 普攻 5秒'))
        moves = [play.next(Seen(1, True), n/10) for n in range(40)]
        self.assertEqual(moves.count('e'), 2)

    def test_hold_skill(self):
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 长按技能 2秒, 普攻 5秒'))
        moves = [play.next(Seen(1, True), n/10) for n in range(40)]
        self.assertEqual(moves[2:22], ['hold_skill']*20)
        self.assertEqual(set(moves[23:]), {'attack'})

    def test_a_hold_cut_by_an_outage_is_not_added_up(self):
        """按到 0.8 秒断线松了键。还亮着就从头按满；已经暗了不再按，也不等满十二秒。"""
        def cut(text, seen, first=1.):
            play = Play(axis.parse(f'队伍: 灰姑娘\n灰姑娘 {text}, 普攻 9秒'))
            for n in range(round(first*10)):
                play.next(Seen(1, True), n/10)
            play.reconnected()  # 任务时钟不含断线时间，下一眼紧接着上一眼
            return play, [play.next(seen, first+n/10) for n in range(40)]

        play, moves = cut('长按技能 2秒', Seen(1, True))
        self.assertEqual(moves[:20], ['hold_skill']*20)
        self.assertEqual((set(moves[21:]), play.notes), ({'attack'}, []))
        play, moves = cut('长按技能 2秒', Seen(1, False, True))
        self.assertEqual(set(moves), {'attack'})
        self.assertEqual(play.track.step.kind, 'attack')
        self.assertIn('断线时没按满', play.notes[0])
        moves = cut('长按普攻 2秒', Seen(1))[1]
        self.assertEqual((moves[:19], set(moves[21:])), (['charge']*19, {'attack'}))
        # 已经按满的长按、按过一次的技能都不重来
        self.assertNotIn('hold_skill', cut('长按技能 1秒', Seen(1, True), 1.3)[1])
        self.assertNotIn('e', cut('技能', Seen(1, False, True), .3)[1])

    def test_heavy_attack_is_told_apart_from_normal_attacks(self):
        play = Play(axis.parse('队伍: 灰姑娘\n灰姑娘 普攻 1秒, 长按普攻 1.2秒, 普攻 5秒'))
        moves = [play.next(Seen(1), n/10) for n in range(40)]
        self.assertEqual(moves, ['attack']*10+['charge']*12+['attack']*18)

    def test_attack_until_the_gauge_is_full(self):
        play = Play(axis.parse('队伍: 灰姑娘, 汀思黎\n灰姑娘 普攻到充满\n汀思黎 技能'))
        self.assertEqual([play.next(Seen(1), n/10) for n in range(30)], ['attack']*30)
        self.assertEqual(play.next(Seen(1, full=True), 3.), '2')

    def test_joined_steps_follow_at_once(self):
        """合轴：前一步按完只停一下就按下一步，不等技能放完。"""
        def wait(mark):
            game = Game(cooldown=0.)  # 放完马上又亮：不是合轴时会以为没按出来
            game.run(Play(axis.parse(f'队伍: 库拉蒂, 汀思黎\n库拉蒂 技能\n{mark}汀思黎 普攻 9秒')), 4, .05)
            times = [t for t, _ in game.keys]
            self.assertEqual(game.keys[-1][1], '2')
            return times[-1]-times[0]
        self.assertAlmostEqual(wait('+'), JOINED, delta=.11)
        self.assertGreater(wait(''), .8)

    def test_two_switches_are_far_enough_apart(self):
        play, slot, now, pressed = Play(axis.parse('队伍: 灰姑娘, 汀思黎, 库拉蒂\n灰姑娘 普攻 0.1秒\n+汀思黎 闪避\n+库拉蒂 闪避')), 3, 0., []
        while len(pressed) < 6:
            move = play.next(Seen(slot), now)
            if move in ('1', '2', '3'):
                pressed.append(now)
                slot = int(move)
            now += .03
        self.assertGreaterEqual(min(b-a for a, b in zip(pressed, pressed[1:])), axis.SWITCH_APART)
        self.assertLess(max(b-a for a, b in zip(pressed, pressed[1:])), axis.SWITCH_APART+.1)

    def test_wrong_person_on_the_field_is_switched_again(self):
        play = Play(axis.parse('队伍: 灰姑娘, 汀思黎\n灰姑娘 普攻 9秒\n汀思黎 普攻 9秒'))
        moves = [play.next(Seen(1 if n < 10 else 2), n/10) for n in range(10+int(STRAY*10)+2)]
        self.assertEqual(moves.index('1'), 9+round(STRAY*10))

    def test_unreadable_wheel_does_not_confirm_the_switch(self):
        play = Play(axis.parse(TEXT))
        moves = [play.next(Seen(None, True, False, True), n/10) for n in range(30)]
        self.assertEqual(moves.count('3'), 1)
        self.assertNotIn('e', moves)
        self.assertEqual(play.track.n, 0)
        self.assertEqual(play.next(Seen(3, skill=True), 3.), 'idle')
        self.assertEqual(play.next(Seen(3, skill=True), 3.2), 'e')


class StripTests(unittest.TestCase):
    def test_current_step_always_stands_at_the_same_place(self):
        found = axis.parse(TEXT)
        spots = [axis_overlay.places(found, n, 100) for n in range(20)]
        self.assertEqual(len({spot[n] for n, spot in enumerate(spots)}), 1)
        for n, spot in enumerate(spots):
            shown = list(range(max(0, n-axis_overlay.KEEP), n+axis_overlay.AHEAD+1))
            self.assertEqual(sorted(spot), shown)
            for left, right in zip(shown, shown[1:]):  # 从左到右排，互不重叠
                self.assertLess(spot[left][0]+spot[left][2], spot[right][0])

    def test_missed_step_stays_visible(self):
        spot = axis_overlay.places(axis.parse(TEXT), 9, 100, missed=4)
        self.assertEqual(min(spot, key=lambda i: spot[i][0]), 4)

    def test_joined_steps_stand_closer(self):
        spot = axis_overlay.places(axis.parse('队伍: 灰姑娘, 汀思黎\n灰姑娘 技能, 普攻 1秒\n+汀思黎 绝技'), 0, 100)
        gaps = [spot[i+1][0]-spot[i][0]-spot[i][2] for i in range(4)]
        self.assertLess(gaps[2], min(gaps[0], gaps[1], gaps[3]))

    def test_one_sentence_says_which_key_and_how(self):
        found = axis.parse('队伍: 灰姑娘, 库拉蒂\n库拉蒂 技能, 技能长按 1.8秒, 绝技, 普攻 4秒, 蓄力 1秒, 普攻到充满, 闪避, 等待 0.5秒')
        self.assertEqual([axis.how(step, found.team) for step in found.loop], [
            '按 2 · 换库拉蒂', '按 E · 技能', '按住 E 1.8 秒 · 技能长按', '按 Q · 绝技', '连点左键 4 秒 · 普攻', '按住左键 1 秒 · 蓄力',
            '连点左键 · 打到圆盘变金色', '按 Shift · 闪避', '先停手 0.5 秒'])


if __name__ == '__main__':
    unittest.main()
