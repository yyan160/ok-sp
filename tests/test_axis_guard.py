"""打轴被打断。画面和发键共用模拟时钟，不连接游戏。"""
import json
import unittest
from unittest.mock import patch

from src import workshop_axis
from src.daily_flow import axis, axis_sender
from src.daily_flow.axis_follow import Follow
from src.daily_flow.axis_play import Play, Seen
from src.daily_flow.axis_sender import Replay, Sender, Timing

TEAM = '队伍: 灰姑娘, 汀思黎, 库拉蒂\n'
STRING = '1 普攻 2下 0.4秒, 普攻 2下 0.4秒{}, 等待 3秒'


class GuardTests(unittest.TestCase):
    def begin(self, text):
        self.sender = Replay(Play(axis.parse(TEAM+text)))
        self.addCleanup(self.sender.close)
        self.clock = self.sender.clock
        self.track = self.sender.play.track

    def frame(self, t, slot=1, simple=False, **icons):
        self.clock.advance(t)
        self.sender.fill(Seen(slot, **icons), simple, False)
        self.sender.check()

    def downs(self):
        return [round(e.at, 3) for e in self.sender.events if e.down and e.key == 'left']

    def test_workshop_and_text(self):
        for text in (STRING.format(' 第3下起算数'), '1 普攻 1秒 第4下起算数{等一等}'):
            found = axis.parse(TEAM+text)
            doc = json.loads(workshop_axis.export(found))
            self.assertEqual(doc['schema'], 2)
            self.assertEqual(workshop_axis.read(doc['data']), found)
            self.assertIn('下起算数', workshop_axis.preview(doc['data']))
        for text in ('技能 第3下起算数', '普攻 3下 1秒 第4下起算数', '普攻 第0下起算数',
                     '普攻 第3下起算数, 普攻 第2下起算数'):
            with self.subTest(text), self.assertRaises(ValueError):
                workshop_axis.read({'text': TEAM+'1 '+text})

    def test_defence_before_and_after_the_third_tap_across_cells(self):
        for simple in (True, False):
            for at, counts, left in ((.08, '', 4), (.68, '', 0), (.28, ' 第3下起算数', 4),
                                     (.48, ' 第3下起算数', 1), (.68, ' 第3下起算数', 0)):
                with self.subTest(simple=simple, at=at, counts=counts):
                    self.begin(STRING.format(counts))
                    for i in range(int(at*10)+1):
                        self.frame(i/10, simple=simple)
                    self.clock.advance(at)
                    self.sender.reaction(True)
                    self.assertFalse(self.sender.keys)
                    self.assertFalse(self.sender.queue)
                    before = len(self.downs())
                    self.frame(at+.2, simple=simple)
                    self.sender.reaction(False)
                    self.frame(at+.29, simple=simple, skill=True)
                    self.assertEqual(len(self.downs()), before)
                    for i in range(11):
                        self.frame(at+.3+i/10, simple=simple)
                    self.assertEqual(len(self.downs())-before, left)
                    self.assertEqual(self.track.step.kind, 'wait')
                    self.assertFalse(self.sender.keys)

    def test_no_plan_from_a_picture_taken_while_defending(self):
        self.begin('1 普攻 4下 0.8秒 第1下起算数, 等待 1秒')
        self.frame(0.)
        self.clock.advance(.03)
        self.sender.reaction(True)
        self.assertFalse(self.sender.keys)
        self.clock.advance(.2)
        self.sender.reaction(False)
        self.clock.advance(.4)
        self.assertEqual(self.sender.fill(Seen(1), False, False, .25), [])
        self.frame(.43, slot=None)
        self.frame(.47, slot=2)
        self.assertEqual(self.downs(), [0.])
        self.frame(.5)
        self.frame(.9)
        self.frame(1.3)
        self.assertEqual(len(self.downs()), 4)  # 主线的暂停松键也计一次

    def test_wrong_person_after_defence_is_switched_back(self):
        for simple in (True, False):
            with self.subTest(simple=simple):
                self.begin('1 普攻 4下 0.8秒 第1下起算数, 等待 1秒')
                self.frame(0., simple=simple)
                self.clock.advance(.03)
                self.sender.reaction(True)
                self.clock.advance(.2)
                self.sender.reaction(False)
                keys = lambda: [(e.key, round(e.at, 2)) for e in self.sender.events if e.down]
                t = .3
                while t < 1.2 and self.track.step.kind == 'attack':
                    self.frame(t, slot=2, simple=simple)
                    t += .1
                self.assertEqual(keys()[0], ('left', 0.))
                self.assertEqual([key for key, _ in keys()[1:]], ['1'], '不向错误的人出招，只切回来')
                self.assertAlmostEqual(keys()[1][1], .9, delta=.11)
                for i in range(12):
                    self.frame(t+i/10, simple=simple)
                self.assertEqual(sum(key == 'left' for key, _ in keys()), 5, '切回来后从头打满四下')

    def test_unreadable_wheel_after_defence_does_not_wait_for_ever(self):
        self.begin('1 普攻 4下 0.8秒 第1下起算数, 等待 1秒')
        self.frame(0.)
        self.clock.advance(.03)
        self.sender.reaction(True)
        self.clock.advance(.2)
        self.sender.reaction(False)
        for i in range(3, 20):
            self.frame(i/10, slot=None)
        self.assertEqual(len(self.downs()), 4)

    def test_defence_key_let_go_during_an_outage_adds_no_wait(self):
        clock, lost = [100.], [0.]
        with patch.object(axis_sender, 'perf_counter', lambda: clock[0]), patch.object(axis_sender, 'offline', lambda: lost[0]):
            sender = Sender(Play(axis.parse(TEAM+'1 普攻 1秒')), None, None, Timing())
            clock[0] = 110.
            sender.defended()
            clock[0], lost[0] = 120., 15.  # 105 秒起断线，120 秒恢复
            sender.reconnected()
            self.assertEqual((sender.now(), sender.released), (105., 105.))

    def test_auto_taps_are_counted_only_in_classic_mode(self):
        for simple in (False, True):
            self.begin('1 普攻 0.4秒 第2下起算数, 等待 2秒')
            self.frame(0., simple=simple)
            self.frame(.1, simple=simple)
            self.clock.advance(.18)
            self.sender.reaction(True)
            self.sender.reaction(False)
            self.frame(.3, simple=simple)
            self.frame(.6, simple=simple)
            self.assertEqual(self.track.step.kind, 'attack' if simple else 'wait')

    def test_auto_tap_cut_off_by_defence_is_counted_once(self):
        """连点按到一半被防御松开，这一下也算，已经松开的不多算。简化模式按住时不猜打了几下。"""
        for simple, at, counts, goes_on in ((False, .12, 2, True), (False, .12, 3, False), (False, .18, 2, True),
                                            (False, .18, 3, False), (True, .12, 1, False)):
            with self.subTest(simple=simple, at=at, counts=counts):
                self.begin(f'1 普攻 0.4秒 第{counts}下起算数, 等待 2秒')
                self.frame(0., simple=simple)
                self.frame(.1, simple=simple)
                self.clock.advance(at)
                self.sender.reaction(True)
                self.assertFalse(self.sender.keys)
                self.sender.reaction(False)
                self.frame(.3, simple=simple)
                self.frame(.6, simple=simple)  # 接着打已经打满，重打还差 0.1 秒
                self.assertEqual(self.track.step.kind, 'wait' if goes_on else 'attack')

    def test_auto_tap_still_down_at_the_end_belongs_to_its_own_cell(self):
        self.begin('1 普攻 0.12秒, 普攻 0.4秒 第3下起算数, 等待 2秒')
        self.frame(0.)
        self.clock.advance(.11)
        self.clock.now = .13  # 发送线程醒晚了，新帧先到
        self.sender.fill(Seen(1), False, False)
        self.clock.advance(.131)
        self.assertEqual((self.track.before, self.sender.play.hits), (2, 0))

    def test_hand_over_after_the_last_tap_moves_on(self):
        """次数打满、只差时间没到时玩家接手，提醒走到下一格。没打满的照旧等他打完。"""
        for at, hits, kind in ((.7, 4, 'skill'), (.5, 3, 'attack')):
            with self.subTest(hits=hits):
                self.begin('1 普攻 4下 0.8秒, 技能, 等待 1秒')
                for i in range(int(at*10)+1):
                    self.frame(i/10)
                self.sender.pause()
                self.assertEqual((self.track.step.kind, self.sender.play.hits), ('attack', hits))
                follow = Follow(self.track.axis, self.track)
                follow.take(self.sender.play, False, at)
                self.assertEqual(follow.step.kind, kind)
                follow.press('lmb', at+.1)
                follow.release('lmb', at+.15)
                self.assertEqual(follow.step.kind, 'skill')

    def test_charge_restarts_without_losing_the_completed_prefix(self):
        self.begin('1 普攻 2下 0.4秒 第2下起算数, 长按普攻 0.6秒, 等待 2秒')
        for t in (0., .2, .4):
            self.frame(t)
        for t in (.5, .9):
            self.clock.advance(t)
            self.sender.reaction(True)
            self.sender.reaction(False)
            self.frame(t+.2)
        self.frame(1.4)
        self.frame(1.71)
        self.assertEqual(self.downs(), [0., .2, .4, .7, 1.1])
        self.assertFalse(self.sender.keys)

    def test_reminder_counts_released_taps_and_ignores_a_planned_shift(self):
        for counts, n in (('', 1), (' 第3下起算数', 2)):
            follow = Follow(axis.parse(TEAM+STRING.format(counts)))
            follow.look(1, 0.)
            for i in range(3):
                follow.press('lmb', i*.2)
                follow.release('lmb', i*.2+.05)
            follow.press('rmb', .46)
            follow.tick(1.)
            follow.release('rmb', 1.1)
            follow.look(1, 1.2)
            self.assertEqual(follow.track.n, n)
        follow = Follow(axis.parse(TEAM+'1 闪避, 等待 1秒'))
        follow.look(1, 0.)
        follow.press('shift', .1)
        follow.release('shift', .3)
        self.assertAlmostEqual(follow.tick(.6), .5)
