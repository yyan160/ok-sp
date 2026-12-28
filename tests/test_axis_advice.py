"""参考轴和写轴提醒：每个角色都排得出能用的轴，写得不对的地方说得出来；只能按一次的键不补按。"""
import unittest

from src.daily_flow import axis, axis_advice
from src.daily_flow.axis_play import LANDED, SETTLE, Play, Seen
from src.daily_flow.char_catalog import CHARACTERS

NAMES = [c.zh_name for c in CHARACTERS]


def full(team, opening=()):
    return axis.Axis('试', tuple(team), opening, axis_advice.suggest(team))


class AdviceTests(unittest.TestCase):
    def test_huginn_uses_the_same_skills(self):
        self.assertEqual(full(('海基',)).loop, full(('侦探',)).loop)

    def test_every_character_gets_a_usable_axis(self):
        self.assertEqual(set(axis_advice.USES), set(NAMES))
        teams = [(name,) for name in NAMES] + [tuple(NAMES[i-j] for j in range(4)) for i in range(len(NAMES))]
        for team in (*teams, ('灰姑娘', axis.EMPTY, '新来的人', axis.EMPTY)):
            with self.subTest(team):
                found = full(team)
                self.assertEqual(axis.check(found), [])
                self.assertEqual(axis_advice.tips(found), [])
                self.assertEqual(axis.parse(axis.dump(found)), found)
                self.assertEqual({s.slot for s in found.loop if s.kind == 'switch'},
                                 {n for n, name in enumerate(team, 1) if name != axis.EMPTY})

    def test_order_and_joined_steps(self):
        found = full(('灰姑娘', '汀思黎', '馨西亚二世', '库拉蒂'))
        switches = [(s.slot, s.joined) for s in found.loop if s.kind == 'switch']
        self.assertEqual(switches[0], (3, False))  # 加增益的先上
        self.assertEqual(switches[1][1], True)     # 他按完就能走，下一个人紧跟着切
        self.assertEqual(switches[-1][0], 1)       # 灰姑娘排第一位，最后上场待得最久
        with self.assertRaises(axis.AxisError):
            axis_advice.suggest((axis.EMPTY,)*4)

    def test_sample_is_ready_to_use(self):
        found = axis.parse(axis_advice.SAMPLE)
        self.assertEqual((axis.check(found), axis_advice.tips(found)), ([], []))

    def test_ambush_starts_the_next_characters_turn(self):
        found = axis.parse('队伍: 灰姑娘, 蓝舌\n1 普攻 1秒\n2 奇袭, 技能')
        self.assertIn('蓝舌', axis_advice.tips(found)[0])

    def test_mistakes_are_named(self):
        team = '队伍: 灰姑娘, 汀思黎, 库拉蒂, 蓝舌\n'
        for line, word in (('库拉蒂 技能, 绝技?', '先绝技后技能'), ('蓝舌 技能', '技能长按'),
                           ('灰姑娘 绝技, 普攻 6秒, 绝技, 普攻 12秒', '只放一个绝技'),
                           ('灰姑娘 绝技, 普攻 3秒', '只留了 3 秒'), ('汀思黎 技能, 普攻 1.5秒', '只留了 1.5 秒')):
            with self.subTest(line):
                found = axis_advice.tips(axis.parse(f'{team}{line}\n1 普攻 1秒\n4 长按技能 1秒'))
                self.assertEqual(len(found), 1, found)
                self.assertIn(word, found[0])
        # 整圈只有一个人时不会切走，不用提醒待多久
        self.assertEqual(axis_advice.tips(axis.parse('队伍: 灰姑娘\n灰姑娘 绝技, 普攻 3秒')), [])


class PressOnceTests(unittest.TestCase):
    """放完图标仍亮的角色：按第二下会出别的招，所以每步只按一次；但那一下要等人站稳、图标是他自己的再按。"""

    def presses(self, name, line, key):
        play = Play(axis.parse(f'队伍: {name}, 咯噔队长\n{name} {line}, 普攻 20秒'))
        return [n/20 for n in range(60) if play.next(Seen(1, True, False, True), n/20) == key]

    def test_lit_icon_is_not_pressed_again(self):
        for name, line, key, times in (('考狄莱', '技能', 'e', 1), ('库拉蒂', '技能', 'e', 2),
                                       ('灰姑娘', '绝技', 'q', 1), ('摩戈', '绝技?', 'q', 1), ('库拉蒂', '绝技', 'q', 2),
                                       ('海基', '技能', 'e', 1), ('新来的人', '技能', 'e', 2)):
            with self.subTest(name=name, line=line):
                found = self.presses(name, line, key)
                self.assertEqual(len(found), times)
                self.assertGreaterEqual(found[0], LANDED)

    def test_icons_are_read_only_after_the_new_person_has_landed(self):
        """切人的头一两帧，右下角还是上一个人的图标。"""
        play = Play(axis.parse('队伍: 灰姑娘, 考狄莱\n考狄莱 技能?, 普攻 9秒\n灰姑娘 普攻 9秒'))
        moves = [play.next(Seen(1, True), 0.)]
        for n in range(1, 40):
            now = n/20
            old, ready = now < .05+LANDED, now >= .3
            moves.append(play.next(Seen(2, old or ready, not (old or ready)), now))
        self.assertEqual(moves[0], '2')
        self.assertEqual(moves.count('e'), 1)
        self.assertGreaterEqual(moves.index('e')/20, .3)

    def test_next_step_starts_after_a_short_stop(self):
        play = Play(axis.parse('队伍: 考狄莱\n考狄莱 技能, 普攻 9秒'))
        moves = [play.next(Seen(1, True), n/20) for n in range(40)]
        first = moves.index('e')
        self.assertEqual(set(moves[first+1:first+round(SETTLE*20)]), {'idle'})
        self.assertEqual(set(moves[first+round(SETTLE*20)+1:]), {'attack'})


if __name__ == '__main__':
    unittest.main()
