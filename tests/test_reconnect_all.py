"""在任务运行中插入合成的重连画面。时钟只推进模拟时间。"""
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np

from src.daily_flow import reconnect
from src.daily_flow.actions import ActionGateway
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.idle_balance import Balance
from src.daily_flow.journal import ActionJournal, NoPendingJournal
from src.daily_flow.modules import (
    bounty, estate, estate_assist, gift, hotel_walk, marker_walk, pc_ui, qte,
    reward_ui, street_hunt, training_run,
)
from src.daily_flow.walk_intent import ARRIVED, WALK, Intent
from src.daily_flow.window_retry import INTERRUPTIONS, hard_stop
from src.gacha import importer
from tests import test_combat_entries as fights
from tests.test_reconnect import STOP, WAIT, dim, words


CASES = ((1, None), (10, None), (70, None), (10, 'F10'))


class Game:
    """第一帧是原页，第二帧开始断线，恢复后换页。每次独立取图。"""
    def __init__(self, seconds, stop=None):
        self.now, self.seconds, self.stop = 100., seconds, stop
        self.reads = 0
        self.start = None
        self.sent, self.messages, self.held = [], [], ()
        window = NS(hwnd=1, visible_monitors=[])
        features = NS(check_size=lambda _: True, feature_exists=lambda _: True)
        self.executor = NS(method=NS(hwnd_window=window), feature_set=features, _last_frame_time=1.,
                           check_enabled=lambda **kw: None, next_frame=self.next_frame)
        self.native = NS(size=(1920, 1080), hwnd_window=window, target=1, check=self.check,
                         activity_keys=self.hold, run=self.hold, click_client=self.click)
        self.lease = NS(assert_valid=lambda: None)
        self.config = {gift.ENABLED: True, estate_assist.ENABLED: True, '总超时（秒）': 10}

    def info_set(self, key, text):
        if key == '网络':
            self.messages.append(text)

    def check_exit_policy(self):
        if self.gateway.expired():
            raise RuntimeError('日常总超时')

    def check(self):
        if self.stop and self.start is not None and self.now >= self.start + .5:
            raise RuntimeError(self.stop)

    def sleep(self, seconds):
        if self.held:
            raise AssertionError('等网络时还没松键')
        self.now += seconds

    def next_frame(self):
        self.reads += 1
        self.executor._last_frame_time += 1
        if self.reads == 1:
            return self.before
        if self.start is None:
            self.start = self.now
        if self.now < self.start + self.seconds:
            return self.dark[self.reads % 2].copy()
        return self.after[self.reads % 2].copy()

    ocr = staticmethod(words)

    def hold(self, keys, seconds, guard, release_when):
        self.sent.append(keys)
        self.held = keys
        try:
            guard()
            release_when()
        finally:
            self.held = ()

    def click(self, action, point, guard):
        guard()
        self.sent.append(action)


class ReconnectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Game.before = np.full((1080, 1920, 3), 200, np.uint8)
        Game.after = [np.full_like(Game.before, 220) for _ in range(2)]
        Game.dark = [dim().base for _ in range(2)]

    def setUp(self):
        self.addCleanup(INTERRUPTIONS.clear)
        self.addCleanup(reconnect._spent.reset, reconnect._spent.set(0.))
        self.enterContext(patch.object(reconnect, 'wall_time', new=lambda: self.game.now))

    def game_at(self, duration, stop=None):
        INTERRUPTIONS.clear()
        reconnect._spent.set(0.)
        self.game = Game(duration, stop)
        self.game.gateway = ActionGateway(self.game, None)
        self.game.gateway.deadline = reconnect.monotonic() + 2
        return self.game

    def outage(self):
        g = self.game
        g.next_frame()
        read_frame(FrameGate(), g, g.native, g.check)
        self.assertIn(WAIT, g.messages)

    def journal(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        return ActionJournal(root/'pending.json', root/'estate.txt')

    def test_training_result_cannot_span_an_outage(self):
        from tests.test_training_run import TrainingRunTest
        g = self.game_at(10)
        case = TrainingRunTest()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.task.sleep = g.sleep
        reads = 0

        def sample(view):
            nonlocal reads
            reads += 1
            if reads == 2:
                self.outage()
            return view if reads <= 2 else training_run.Scene()

        with self.assertRaises(RuntimeError):
            case.play(case.first, result_sample=sample)
        self.assertEqual(case.moves.count('training_confirm'), 1)
        self.assertTrue(case.journal.has_pending())

    def test_potion_needs_a_fresh_pair_after_reconnect(self):
        from src.daily_flow.modules import energy_refill as refill
        g = self.game_at(10)
        journal = self.journal()
        choose = refill.Refill('choose', 10, Balance(10, 240))
        used = refill.Refill('choose', 9, Balance(70, 240))
        views = iter([choose, choose, refill.Refill('amount', 10, Balance(10, 240)), refill.Refill('amount', 10, Balance(10, 240)),
                      used, None])

        def read():
            view = next(views, refill.Refill())
            if view is None:
                self.outage()
                return used
            return view

        with (patch.object(refill, 'read', new=lambda v, _: v), patch.object(refill, '_text', return_value='70/240'),
              self.assertRaises(RuntimeError)):
            refill.refill(g, g.native, journal, read, g.check, (1682, 61), Balance(10, 240), 1)
        self.assertEqual(g.sent, ['energy_plus', 'energy_choose', 'energy_confirm'])
        self.assertTrue(journal.has_pending())

    def test_hotel_requires_fresh_quotes_and_receipts_after_reconnect(self):
        from src.daily_flow.modules import hotel_reward as reward, hotel_special
        for cut in (2, 4, 5):
            with self.subTest(cut=cut):
                g = self.game_at(10)
                g.config[hotel_special.CFG_CLAIM_REWARD] = True
                journal = self.journal()
                reads = 0

                def read():
                    nonlocal reads
                    reads += 1
                    if reads == cut:
                        self.outage()
                    return reads

                offer = reward.Offer(120, 240, 60, (1007, 760))
                with (patch.object(reward, 'read_offer', new=lambda *_: offer),
                      patch.object(reward, 'energy', new=lambda *_: None),
                      patch.object(reward, '_text', new=lambda *_: '已获得')):
                    self.assertEqual(reward.claim_once(g, g.native, journal, read, g.check), (60, ''))
                # 断线后的那张画面算新的第一张，还要再看到一张一样的
                self.assertEqual(reads, {2: 6, 4: 5, 5: 6}[cut])
                self.assertEqual(len(g.sent), 1)
                self.assertFalse(journal.has_pending())

    def test_nested_wait_breaks_a_pair_even_when_the_picture_is_unchanged(self):
        for entry in ('悬赏', '刷狼人', '送礼', '地产协助'):
            with self.subTest(entry=entry):
                g = self.game_at(10)
                gate = FrameGate()
                g.next_frame = lambda: read_frame(gate, g, g.native, g.check, capture=g.executor.next_frame)
                args = g, g.native, g.lease
                run = {'悬赏': bounty.BountyRun(*args, None, None),
                       '刷狼人': street_hunt.HuntRun(*args, None, NS(claims=0), person=NS(acting=lambda: False)),
                       '送礼': gift.GiftRun(*args, g.gateway, None),
                       '地产协助': estate_assist.EstateAssistRun(*args, g.gateway)}[entry]
                seen = []
                self.assertTrue(run.wait(lambda _: seen.append(g.now) or True, 1))
                self.assertEqual(len(seen), 3)
                self.assertIn(WAIT, g.messages)

    def test_bounty_does_not_repeat_after_waiting_for_a_receipt_or_rechecking_the_poster(self):
        for during in ('回执', '原页'):
            with self.subTest(during=during):
                g = self.game_at(10)
                g.gateway.deadline += 10
                run = bounty.BountyRun(g, g.native, g.lease, None, None)
                if during == '原页':
                    def read():
                        if g.now >= 101.5:
                            return g.executor.next_frame()
                        g.executor._last_frame_time += 1
                        return g.before.copy()
                    g.next_frame = read
                with self.assertRaisesRegex(RuntimeError, '没有确认接到'):
                    run.act(lambda: run.click('accept', (1, 2)), lambda _: True, lambda _: False,
                            '没有确认接到', seconds=4)
                self.assertIn(WAIT, g.messages)
                self.assertEqual(g.sent, ['bounty_accept'])

    def test_board_rechecks_the_game_countdown_after_reconnect(self):
        g = self.game_at(10)
        g.gateway.deadline += 10
        run = bounty.BountyRun(g, g.native, g.lease, None, None)
        run.rest(5)
        self.assertEqual(g.now, g.start + 10)

    def test_gift_does_not_select_an_extra_item_after_reconnect(self):
        g = self.game_at(10)
        g.gateway.deadline += 10
        run = gift.GiftRun(g, g.native, g.lease, g.gateway, None)
        with patch.object(gift.ui, 'picked', new=lambda *_: gift.ui.Picked(0, False)), self.assertRaises(RuntimeError):
            run.add(NS(point=(1, 2)), 0)
        self.assertIn(WAIT, g.messages)
        self.assertEqual(g.sent, ['gift_card'])

    def test_lists(self):
        for entry in ('悬赏', '刷狼人', '送礼', '地产协助', '抽卡'):
            for duration, stop in CASES:
                with self.subTest(entry, duration=duration, stop=stop):
                    g = self.game_at(duration, stop)
                    args = g, g.native, g.lease
                    run = {'悬赏': bounty.BountyRun(*args, None, None),
                           '刷狼人': street_hunt.HuntRun(*args, None, NS(claims=0), person=NS(acting=lambda: False)),
                           '送礼': gift.GiftRun(*args, g.gateway, None),
                           '地产协助': estate_assist.EstateAssistRun(*args, g.gateway),
                           '抽卡': importer.GachaRun(*args, None)}[entry]
                    seen = []

                    def check(frame):
                        seen.append(int(frame[0, 0, 0]))
                        return seen[-1] == 220

                    if stop or duration == 70:
                        with self.assertRaisesRegex(RuntimeError, stop or STOP):
                            run.wait(check, 1)
                        self.assertAlmostEqual(g.now - g.start, .5 if stop else 60)
                        self.assertEqual(seen, [200])
                    else:
                        self.assertTrue(run.wait(check, 1))
                        self.assertEqual(seen, [200, 220, 220])
                        self.assertFalse(g.gateway.expired())
                    self.assertEqual(g.sent, [])
                    self.assertEqual(g.messages.count(WAIT), 1)

    def test_walk_and_hold(self):
        for entry in ('走门', '追标记', '长按 F'):
            for duration, stop in (*CASES, (10, '窗口失焦')):
                with self.subTest(entry, duration=duration, stop=stop):
                    g = self.game_at(duration, stop)
                    gate = FrameGate()

                    def read():
                        return read_frame(gate, g, g.native, g.check_exit_policy)

                    def decide(frame, walking=False):
                        if frame is g.before:
                            return Intent('w' if entry == '走门' else WALK, '前进', seconds=2)
                        self.assertEqual(frame[0, 0, 0], 220)
                        return Intent(ARRIVED, '已到')

                    def walk():
                        if entry == '走门':
                            walker = NS(decide=decide, door=None, strange=False, last=NS(picture=None, here=False))
                            return hotel_walk.walk_through(g.native, lambda _: read(), g.check, walker)
                        if entry == '追标记':
                            return marker_walk.follow(g.native, lambda **kw: decide(read(), **kw), g.check, None, None)
                        read()
                        return qte.play(g, g.native, read, g.check, (960, 540))

                    if stop or duration == 70:
                        with self.assertRaisesRegex(RuntimeError, stop or STOP):
                            walk()
                        self.assertEqual(g.now - g.start, .5 if stop else 60)
                    elif entry == '长按 F':
                        self.assertIsNone(walk())
                    else:
                        self.assertEqual(walk().action, ARRIVED)
                    self.assertFalse(g.held)
                    self.assertEqual(g.sent, [('f',) if entry == '长按 F' else ('w',)])
                    self.assertIn(WAIT, g.messages)

    def test_daily_readers(self):
        for mode in ('mail', 'reputation', 'achievement', 'roam', 'detective', 'signin', 'estate', 'training'):
            for duration, stop in CASES:
                with self.subTest(mode, duration=duration, stop=stop):
                    g = self.game_at(duration, stop)
                    driver = reward_ui.NativeRewardDriver(g.native, g, g.lease, g.gateway)
                    if mode == 'training':
                        session = training_run.open_session(g, g.native, g.lease, target=training_run.EXERCISE,
                                                            settings=lambda: None)
                        reader = session.sample
                    elif mode == 'estate':
                        reader = estate.EstateModule._next_image(g, g.native)
                    else:
                        reader = reward_ui.NativeReader(g, driver, reward_ui.Profile(execution_scope=reward_ui.PC), mode)

                    def value(frame, *args, **kw):
                        return int(frame[0, 0, 0])

                    with (patch.object(pc_ui, 'read_pc', new=value),
                          patch.object(training_run, 'recognize', new=value),
                          patch.object(estate, '_read_estate', new=lambda task, f, _: value(f))):
                        self.assertEqual(reader(), 200)
                        if stop or duration == 70:
                            with self.assertRaisesRegex(RuntimeError, stop or STOP):
                                reader()
                        else:
                            self.assertEqual(reader(), 220)
                            self.assertFalse(g.gateway.expired())
                    self.assertIn(WAIT, g.messages)
                    self.assertFalse(g.sent)

    def test_claim_waits_for_receipt_or_leaves_record(self):
        for seconds, stop in CASES:
            with self.subTest(seconds=seconds, stop=stop), TemporaryDirectory() as folder:
                g = self.game_at(seconds, stop)
                journal = g.gateway.journal = ActionJournal(Path(folder)/'pending.json', Path(folder)/'estate.txt')
                run = estate_assist.EstateAssistRun(g, g.native, g.lease, g.gateway)
                run.place = lambda frame: estate_assist.ESTATE

                def submit():
                    return run.submit('assist_claim', estate_assist.ESTATE, '协助奖励已领取', estate_assist.ui.ICON,
                                      lambda frame: frame is g.before,
                                      lambda: run.wait(lambda frame: frame[0, 0, 0] == 220, 1, '没有收到报告'))

                if stop or seconds == 70:
                    with self.assertRaisesRegex(RuntimeError, stop or STOP):
                        submit()
                    self.assertTrue(journal.has_pending())
                else:
                    self.assertTrue(submit())
                    self.assertFalse(journal.has_pending())
                self.assertEqual(g.sent, ['assist_claim'])

    def test_estate_uses_elapsed_time_for_growth_and_cooldown_only(self):
        from src.estate import CITY, ESTATE, HOME, MENU, View
        from src.estate_run import BONUS, INCOME, EstateRun
        from tests.test_daily_flow_estate import FakeDriver, income_boxes, shared_cycle

        ready = View(ESTATE, (12000, 400), (356, 12), (90, 40), True, None, (10, 30), 6, False, False)
        zero = replace(ready, amount=(0, 0), available=False, cooldown=299)
        grown = replace(zero, amount=(222, 6), cooldown=259)
        bonus = replace(ready, milestone_ready=True)
        paid = replace(ready, amount=(12222, 406), balance=(100, 70), milestone=(80, 10))
        for start, first, after, action in (
                (ready, zero, grown, INCOME),
                (ready, zero, replace(grown, amount=(900, 6)), None),
                (bonus, None, paid, BONUS),
                (ready, None, ready, None)):
            with self.subTest(action=action, amount=after.amount):
                g = self.game_at(40)
                driver = FakeDriver()
                flow = EstateRun(reconnect.monotonic(), stop_uncertain=True, income_status_only=True)
                flow.expected = ESTATE
                # 清零时间保留，恢复后另看两张冷却递减的新图才核对自然增长。
                second = replace(after, cooldown=after.cooldown - 1) if first else after
                views = iter([start, start, *([first] if first else []), None, after, second,
                              *([View(CITY)]*2 + [View(MENU)]*2 + [View(HOME)]*2 if action else [])])

                def read():
                    view = next(views, after)
                    g.now += .2
                    if view is None:
                        self.outage()
                        view = next(views)
                    return view, income_boxes() + [NS(name=BONUS, center=lambda: (120, 400))], ()

                cycle, _ = shared_cycle(read, flow, driver)
                self.assertEqual(driver.confirmations, [action] if action else [])
                self.assertEqual(driver.sent.count(INCOME), 1)
                self.assertEqual(cycle.pending, None if action == INCOME else INCOME)
                self.assertEqual(g.messages.count(WAIT), 1)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_boss_title_is_read_again_after_reconnect(self):
        from src.daily_flow.modules import hotel, weekly_review_runner as weekly

        for module, reader, title in ((hotel, hotel.BossObjective, '击败首领'),
                                      (weekly, weekly.WeeklyBossObjective, NS(text='击败首领'))):
            with self.subTest(module=module.__name__):
                g = self.game_at(10)
                check = reader(g)
                frame = g.before.copy()
                frame[250:290, 90:250:2] = 0
                labels = iter([(title,), ()])
                with patch.object(module, '_read', new=lambda *_: next(labels)):
                    self.assertTrue(check(frame))
                    self.outage()
                    self.assertFalse(check(frame.copy()))
                    self.assertIsNone(next(labels, None))

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_combat_does_not_pair_a_weak_frame_across_reconnect(self):
        strong = dict(fights.HUD, combat_single_active=(240, 271, .95))
        weak = dict(strong, **fights.PARRY, combat_objective_light=(144, 270, .65))
        del weak['combat_objective']
        for before, after in (('2A P', 'I P'), ('3S', '2L')):
            with self.subTest(before=before):
                sim = self.game = fights.Sim()
                sequence = fights.frames(before) + [(.12, 'U')] + fights.frames(after + ' 5A 2P', start=10.12)
                states = []
                with (patch.dict(fights.SCENES, S=strong, L=weak, I=fights.PARRY),
                      patch.object(fights, 'Sim', new=lambda: sim),
                      patch.object(reconnect, 'is_reconnecting', new=lambda *_: .12 <= sim.now < 10.12)):
                    _, result, _ = fights.play('独立战斗', sequence, watch=lambda state, now: states.append(state['page']))
                self.assertIsInstance(result, str)
                self.assertEqual(states[3], 'unknown')
                self.assertEqual(fights.answers(sim), [(10.44, 'right')])

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_a_new_prompt_after_an_outage_is_not_the_old_one(self):
        """断线前刚按过一次化解。断得比提示的时限久，恢复后看到的是新的一次，要重新看清两帧再按；断得短还算同一次。"""
        for seconds, again in ((10, True), (.3, False)):
            with self.subTest(seconds=seconds):
                sim = self.game = fights.Sim()
                sequence = fights.frames('2A 2P') + [(.16, 'U')] + fights.frames('5P', start=.16+seconds)
                with (patch.object(fights, 'Sim', new=lambda: sim),
                      patch.object(reconnect, 'is_reconnecting', new=lambda *_: .16 <= sim.now < .16+seconds)):
                    _, result, _ = fights.play('独立战斗', sequence)
                self.assertIsInstance(result, str)
                times = [time for time, key in fights.answers(sim) if key == 'right']
                self.assertEqual(len(times), 1+again)
                if again:
                    self.assertGreater(times[1], .16+seconds)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_a_skill_sent_before_an_outage_is_counted_and_not_sent_again(self):
        """技能刚放出去就断线。恢复后记成回执不明，累计次数还在，也不重放。"""
        combat = fights.combat
        choose, sent = combat.Decision.next_action, []

        def next_action(decision, state, options, now):
            action = choose(decision, state, options, now)
            if action == 'attack' and not sent:
                sent.append(now)
                return 'skill_ready'
            return action

        sim = self.game = fights.Sim()
        sequence = fights.frames('5A') + [(.2, 'U')] + fights.frames('30A', start=10.2)
        with (patch.object(fights, 'Sim', new=lambda: sim), patch.object(combat.Decision, 'next_action', next_action),
              patch.object(reconnect, 'is_reconnecting', new=lambda *_: .2 <= sim.now < 10.2)):
            _, result, info = fights.play('独立战斗', sequence)
        self.assertIsInstance(result, str)
        self.assertEqual([key for _, kind, key in sim.events if kind == 'down'].count('e'), 1)
        self.assertIn('技能 E：尝试1，回执不明1，待核0', info['技能回执'])

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_fight_releases_and_requires_new_pair(self):
        for entry in fights.ENTRIES:
            for duration, stop in CASES:
                with self.subTest(entry, duration=duration, stop=stop):
                    self.game_at(duration)
                    sim = self.game = fights.Sim()
                    sequence = fights.frames('3A') + [(.12 + n*.25, 'U') for n in range(duration*4)]
                    sequence += fights.frames('6A', start=.12+duration)
                    with (patch.object(fights, 'Sim', new=lambda: sim),
                          patch.object(reconnect, 'is_reconnecting', new=lambda *_: .12 <= sim.now < .12+duration)):
                        _, result, _ = fights.play(entry, sequence, event='f10' if stop else None, at=.5)
                    self.assertFalse(sim.down)
                    self.assertEqual(fights.lefts(sim, 'up')[0], .12)
                    if stop or duration == 70:
                        self.assertIn('F10' if stop else STOP, str(result))
                        self.assertEqual(len(fights.lefts(sim)), 1)
                    else:
                        self.assertIsInstance(result, str)
                        self.assertEqual(fights.lefts(sim)[1], round(duration+.16, 2))

    def test_hotel_after_door(self):
        from tests.test_hotel_flow import HotelFlowTests, scene
        case = HotelFlowTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        with (patch.object(reconnect, 'wall_time', new=lambda: case.taken[-1] if case.taken else 0),
              patch.object(reconnect, 'is_reconnecting', new=lambda frame, _: frame[0] == '断线')):
            _, actions = case.simulate([scene('door', (1, 10), 'I'), scene('断线'),
                                        scene('start', (2, 10), 'I'), scene('battle'), scene('paid')])
        case.info.assert_any_call('网络', WAIT)
        self.assertEqual(actions, ['w', 'f', 'combat'])

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_weekly_cards(self):
        from tests import test_weekly_review_runner as weekly
        g = self.game_at(10)
        case = weekly.WeeklyRunnerFlowTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        capture = case.task.next_frame
        case.task.sleep, case.task.ocr, case.task.info_set = g.sleep, words, g.info_set
        g.next_frame()

        def read():
            if case.game.state == 'cards' and (g.start is None or g.now < g.start + 10):
                return g.next_frame()
            return capture()

        case.task.next_frame = read
        with patch.object(weekly.runner.combat, 'run_combat', return_value='战斗画面消失，已停止。共操作 3 次'):
            case._run(重案回顾副本=weekly.wr.DUNGEONS[1], 重案回顾阶段='最高已解锁')
        self.assertIn(WAIT, g.messages)
        self.assertEqual(case._clicks(), ['weekly_category', 'weekly_card', 'weekly_enter', 'weekly_start_battle'])

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_start_rechecks_title(self):
        from src import child_title, launcher, title_readonly
        g = self.game_at(10)
        g.log_info = lambda text: None
        with (patch.object(title_readonly, 'title_entry_snapshot', new=lambda f, _: f is g.before),
              patch.object(title_readonly, 'task_start_page', new=lambda f, _: None if f is g.before else 'home'),
              patch.object(launcher, 'time', NS(monotonic=lambda: g.now))):
            launcher.enter_game(NS(foreground_input=lambda: g.native), g, already_running=False)
        self.assertIn(WAIT, g.messages)
        self.assertFalse(g.sent)
        g = self.game_at(10)
        g.next_frame()
        with (patch.object(child_title, 'time', NS(monotonic=lambda: g.now)),
              patch.object(child_title, 'title_screen', return_value=('game', []))):
            entry = child_title.TitleEntry(NS(_ok_title_started_pid=None, _ok_title_seen_pid=None), g, NS(pressed=False))
            entry.driver = NS(size=g.native.size, identity=NS(pid=1), _probe=g.check,
                              _require_front=lambda *a, **kw: None)
            deadline = entry.deadline
            self.assertEqual(entry.look(), ('game', None))
            self.assertEqual(entry.deadline, deadline+10)
        self.assertIn(WAIT, g.messages)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_story_and_travel_discard_old_target(self):
        from src.tasks import AssistTask, StoryTask
        g = self.game_at(10)
        g.config[StoryTask.MODE] = StoryTask.AUTO
        with (patch.object(qte, 'find', return_value=None), patch.object(qte, 'unfinished', return_value=False),
              patch.object(StoryTask.story, 'skip_button', new=lambda f: (float(f is g.before), (10, 10))),
              patch.object(StoryTask.story, 'auto_button', return_value=('off', (20, 20))),
              patch.object(StoryTask.story, 'option_key', return_value=(0., None))):
            self.assertEqual(StoryTask.StoryTask.run_loop(g, g.native, g.lease, lost_after=.2), 0)
        self.assertIn(WAIT, g.messages)
        self.assertFalse(g.sent)
        g = self.game_at(1)
        g.next_frame()
        g.picture = lambda: g.dark[g.reads % 2] if g.now < g.start + 1 else g.after[g.reads % 2]
        g._next_picture = lambda guard: AssistTask.TravelAssist._next_picture(g, guard)
        g._travel = NS(still=lambda f, name: f is g.before)
        check = AssistTask.TravelAssist._recheck(g, '传送', g.check)
        check()
        with self.assertRaises(AssistTask._Changed):
            check()
        self.assertIn(WAIT, g.messages)
        self.assertFalse(g.sent)

    def test_no_second_navigation_click_on_unknown_page(self):
        g = self.game_at(1)
        run = gift.GiftRun(g, g.native, g.lease, g.gateway, None)
        self.assertIsNone(run.act(lambda: run.click('companions', (10, 10)), lambda _: None, seconds=.5))
        self.assertIn(WAIT, g.messages)
        self.assertEqual(g.sent, ['gift_companions'])

    def test_claim_changed_before_press(self):
        g = self.game_at(10)
        with TemporaryDirectory() as folder:
            journal = g.gateway.journal = ActionJournal(Path(folder)/'pending.json', Path(folder)/'estate.txt')
            run = estate_assist.EstateAssistRun(g, g.native, g.lease, g.gateway)
            run.place = lambda frame: estate_assist.ESTATE
            self.assertIs(run.frame(), g.before)
            with self.assertRaisesRegex(RuntimeError, '动作前页面或目标变化'):
                run.submit('assist_claim', estate_assist.ESTATE, '协助奖励已领取', estate_assist.ui.ICON,
                           lambda frame: frame is g.before, self.fail)
            self.assertFalse(journal.has_pending())
        self.assertIn(WAIT, g.messages)
        self.assertFalse(g.sent)

    def test_stale_frame_during_wait(self):
        g = self.game_at(1)
        driver = reward_ui.NativeRewardDriver(g.native, g, g.lease, g.gateway)
        reader = reward_ui.NativeReader(g, driver, reward_ui.Profile(execution_scope=reward_ui.PC), 'mail')
        with patch.object(pc_ui, 'read_pc', return_value='邮件'):
            self.assertEqual(reader(), '邮件')
            g.next_frame = lambda: g.dark[0]
            g.executor.next_frame = lambda time_out: g.dark[0]
            g.executor._last_frame_time += 1
            with self.assertRaisesRegex(RuntimeError, '无独立新帧证据'):
                reader()
        self.assertEqual(g.messages, [WAIT])
        self.assertFalse(g.sent)

    def weekly_case(self):
        from tests import test_weekly_review_runner as weekly
        g = self.game_at(10)
        case = weekly.WeeklyClaimTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.enterContext(patch.object(reconnect, 'wall_time', new=lambda: g.now + case.clock[0]))
        self.enterContext(patch.object(weekly.runner, 'monotonic', new=reconnect.monotonic))    # 等待和断线都走这一个时钟

        def sleep(seconds):
            self.assertFalse(case.game.walking)
            g.sleep(seconds)

        case.task.sleep, case.task.info_set = sleep, g.info_set
        return case

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_weekly_needs_two_fresh_receipts_after_reconnect(self):
        from tests.test_weekly_review_runner import ModuleStatus
        case = self.weekly_case()
        reads = 0

        def offline(frame, task):
            nonlocal reads
            if frame.state == 'claimed':
                reads += 1
                # 前两帧是领奖面板消失，第三帧开始看结算。重连后只剩一帧结算。
                if reads == 5:
                    case.game.state = 'unknown'
                return reads == 4
            return False

        with patch.object(reconnect, 'is_reconnecting', new=offline):
            result = case._run_claim()
        self.assertIn(WAIT, self.game.messages)
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual((case.game.claim_clicks, case.game.result_clicks), (1, 0))
        self.assertFalse(any(c[:2] == ('click', 'weekly_claim_result_confirm') for c in case.native.calls))
        self.assertTrue(case.gateway.journal.has_pending())

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_weekly_releases_shift_when_panel_opens(self):
        from tests.test_weekly_review_runner import ModuleStatus
        case = self.weekly_case()
        g = self.game
        capture = case.task.next_frame
        g.next_frame()

        def read():
            if case.game.state == 'panel' and (g.start is None or g.now < g.start + 10):
                return g.next_frame()
            return capture()

        case.task.next_frame, case.task.ocr = read, words
        result = case._run_claim()
        self.assertIn(WAIT, g.messages)
        self.assertEqual(result.status, ModuleStatus.COMPLETED, result.note)
        self.assertEqual(len(case._activities('w')), 1)
        self.assertEqual(case.game.claim_clicks, 1)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_roof_walk_resumes_only_the_time_left(self):
        from tests.test_weekly_review_runner import ModuleStatus
        for cuts in ((.05,), (6.,), (11.9,), (.1, 8.)):
            with self.subTest(cuts=cuts):
                case = self.weekly_case()
                pending = list(cuts)

                def offline(frame, task):
                    if pending and case.game.walking and case.game.walked + 1e-6 >= pending[0]:
                        pending.pop(0)
                        return True
                    return False

                with patch.object(reconnect, 'is_reconnecting', new=offline):
                    result = case._run_claim(glow=None, roof=(960, 200), prompt_at=20)
                self.assertEqual(self.game.messages.count(WAIT), len(cuts))
                self.assertEqual([round(c[2], 2) for c in case._activities('w')],
                                 [12., *(round(12.-at, 2) for at in cuts)])
                self.assertAlmostEqual(case.game.walked, 12.)
                self.assertEqual(result.status, ModuleStatus.UNCONFIRMED)
                self.assertFalse(case._confirm_clicks())

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_roof_walk_rechecks_page_and_target_before_moving(self):
        from tests.test_weekly_review_runner import ModuleStatus
        for change in ('白光', '屋顶偏移', '页面变化', '屋顶消失', '次数耗尽'):
            with self.subTest(change=change):
                case = self.weekly_case()
                game = case.game
                turns = []

                def offline(frame, task):
                    if game.walking and not self.game.messages:
                        if change == '白光':
                            game.glow = (1300, 400)
                        elif change == '屋顶偏移':
                            game.roof = (1250, 200)
                        elif change == '屋顶消失':
                            game.roof = None
                        else:
                            game.state = 'exhausted' if change == '次数耗尽' else 'unknown'
                            game.glow = (960, 400)  # 换页后残留的亮点不能带动输入
                        return True
                    return False

                def align(*args, **kwargs):
                    turns.append(args[0])
                    game.glow, game.roof = (960, 400), (960, 200)

                case.native.weekly_scan_turn = case.native.training_turn = align
                with patch.object(reconnect, 'is_reconnecting', new=offline):
                    result = case._run_claim(glow=None, roof=(960, 200))
                if change in ('白光', '屋顶偏移'):
                    self.assertEqual(len(turns), 1)
                    self.assertEqual(turns[0] == 'right_small', change == '屋顶偏移')
                    self.assertEqual(result.status, ModuleStatus.COMPLETED, result.note)
                    self.assertEqual(game.claim_clicks, 1)
                else:
                    self.assertFalse(turns)
                    self.assertEqual(len(case._activities('w')), 1)
                    self.assertEqual(game.during_walk_f, 1)
                    self.assertFalse(case._confirm_clicks())

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_reconnect_on_roof_and_after_claim_never_repeats_the_click(self):
        from tests.test_weekly_review_runner import ModuleStatus
        case = self.weekly_case()

        def offline(frame, task):
            waits = self.game.messages.count(WAIT)
            return (case.game.walking and not waits) or (case.game.claim_clicks and waits == 1)

        with patch.object(reconnect, 'is_reconnecting', new=offline):
            result = case._run_claim(glow=None, roof=(960, 200), claim_closes=False)
        self.assertEqual(self.game.messages.count(WAIT), 2)
        self.assertEqual(len(case._confirm_clicks()), 1)
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertTrue(case.gateway.journal.has_pending())

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_weekly_scan_finishes_only_the_remaining_arc(self):
        from tests.test_weekly_review_runner import ModuleStatus
        for raised, changed in ((False, False), (True, False), (False, True)):
            with self.subTest(raised=raised, changed=changed):
                case = self.weekly_case()
                arcs = []

                def scan(guard, observe, *, max_units, progress):
                    if (('look_up',) in case.native.calls) != raised:
                        return None
                    arcs.append(max_units)
                    if len(arcs) == 1:
                        progress['moved'] = 3500
                        if changed:
                            case.game.state = 'unknown'
                    else:
                        case.game.glow = (960, 400)
                    return observe()

                def offline(frame, task):
                    return bool(arcs and not self.game.messages)

                case.native.weekly_scan_for_glow = scan
                with patch.object(reconnect, 'is_reconnecting', new=offline):
                    result = case._run_claim(glow=None)
                if changed:
                    self.assertEqual(arcs, [12000])
                    self.assertNotIn(('look_up',), case.native.calls)
                    self.assertIn('接近目标时页面变化', result.note)
                else:
                    self.assertEqual(arcs, [12000, 8500])
                    self.assertEqual(result.status, ModuleStatus.COMPLETED, result.note)

    def test_street_resumes_walk_or_stops_on_changed_page(self):
        for key in ('w', 's'):
            for page in ('路上', '到了', '未知'):
                with self.subTest(key=key, page=page):
                    g = self.game_at(10)
                    run = street_hunt.HuntRun(g, g.native, g.lease, None, NS(claims=0), person=NS(acting=lambda: False))
                    run.walkable = lambda frame: page != '未知'
                    run.alarmed = lambda frame: page == '到了'
                    times = []

                    def hold(keys, seconds, guard, release_when):
                        times.append(seconds)
                        g.now += .1
                        if len(times) == 1:
                            g.hold(keys, seconds, guard, release_when)

                    g.native.activity_keys = hold
                    g.next_frame()
                    if key == 'w':
                        walk = lambda: run.ahead(3.)
                    else:
                        run.say = lambda *_: None
                        run.follow = lambda *_: None
                        run.wait = lambda check, seconds: seconds == 5
                        walk = lambda: run.collect('巡逻点')
                    with (patch.object(street_hunt, 'TRIES', 1),
                          patch.object(street_hunt, 'read_ring', new=lambda _: street_hunt.Ring(street_hunt.GOLD)),
                          patch.object(street_hunt.street_ui, 'loot', new=lambda *_: page == '到了')):
                        if page == '未知':
                            with self.assertRaisesRegex(RuntimeError, '大世界画面'):
                                walk()
                        else:
                            walk()
                    expected = [3., 2.9] if key == 'w' else [.3, .2, .3, .3, .3]
                    self.assertEqual([round(t, 2) for t in times], expected if page == '路上' else expected[:1])

    def test_daily_training_stops_during_mode_check(self):
        from src.daily_flow import battle_mode
        from src.daily_flow.modules.daily_training import DailyTraining

        g = self.game_at(180)
        g.config.update({training_run.TARGET: '日常筹备', '日常筹备': training_run.EXERCISE,
                         training_run.ALLOW: True, training_run.RATE: training_run.SINGLE})
        g.gateway.journal = NoPendingJournal()
        g.executor.interaction = NS(foreground_input=lambda: g.native)
        g.prepare_daily = lambda lease, journal: battle_mode.ensure_simple(g, g.native, lease, journal)
        g.next_frame()
        with patch.object(battle_mode, 'available', return_value=True):
            with self.assertRaisesRegex(reconnect.NetworkTimeout, STOP):
                DailyTraining(training_run.EXERCISE).run(g, g.lease, g.gateway)
        self.assertEqual(g.now - g.start, 60)
        self.assertEqual(g.messages, [WAIT, STOP])
        self.assertIsNone(g._training_gateway)
        self.assertEqual(g.sent, [])

    def stop_during_wait(self, reason):
        g = self.game_at(180)

        def check():
            if g.start is not None and g.now >= g.start + .5:
                g.native.check = g.check
                raise hard_stop(reason)

        g.native.check = check
        return g

    def test_mail_does_not_wait_again_after_f10(self):
        from src.daily_flow.modules.mail import MailModule

        g = self.stop_during_wait('按下 F10，停止本次前台操作')
        g.config['自动执行授权'] = True
        g.executor.interaction = NS(foreground_input=lambda: g.native)
        g.gateway.journal = NoPendingJournal()
        result = MailModule(reward_ui.Profile(execution_scope=reward_ui.PC)).run(g, g.lease, g.gateway)
        self.assertFalse(result.returned_home)
        self.assertEqual(g.messages, [WAIT])
        self.assertEqual(g.now - g.start, .5)
        self.assertEqual(g.sent, [])

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_story_qte_does_not_wait_again_after_takeover(self):
        from src.tasks import StoryTask

        g = self.stop_during_wait('窗口失焦时检测到手动按键或鼠标，停止输入。')
        g.config[StoryTask.MODE] = StoryTask.AUTO
        with (patch.object(qte, 'find', new=lambda frame: (960, 540)),
              patch.object(qte, 'unfinished', return_value=False),
              self.assertRaisesRegex(RuntimeError, '窗口失焦')):
            StoryTask.StoryTask.run_loop(g, g.native, g.lease)
        self.assertEqual(g.messages, [WAIT])
        self.assertEqual(g.now - g.start, .5)
        self.assertFalse(g.held)

    def test_daily_budget_and_next_item(self):
        from tests.test_daily_flow import DailyOrchestrator, FakeModule

        class First(FakeModule):
            def run(self, task, lease, gateway, **kw):
                gate = FrameGate()
                for _ in range(2):
                    read_frame(gate, task, task.native, lease.assert_valid)
                return super().run(task, lease, gateway)

        for duration in (10, 70):
            with self.subTest(duration=duration):
                g = self.game_at(duration)
                g.gateway.journal = NoPendingJournal()
                g.config.update({'自动执行授权': True, '总超时（秒）': 2})
                second = FakeModule('b', '成就奖励', 20)
                report = DailyOrchestrator(g, [First('a', '邮件'), second], g.gateway).run()
                self.assertIn(WAIT, g.messages)
                self.assertEqual(second.calls, int(duration == 10))
                if duration == 70:
                    self.assertIn(STOP, ''.join(report.notes))
                else:
                    self.assertEqual(report.overall_status, 'completed')

    def test_hotel_shop_waits_after_purchase(self):
        from tests.test_hotel_shop import Counter, ShopTests, hotel_policy, shop
        g = self.game_at(10)
        g.config[hotel_policy.MODE] = '生存优先'
        g._hotel_team = None
        case = ShopTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        gate, counter = FrameGate(), Counter(200)
        g.next_frame()

        def look():
            if counter.page == 'gained' and g.start is None:
                read_frame(gate, g, g.native, g.check)
            counter.tick(.3)
            g.sleep(.3)
            return counter

        bought, _ = shop.visit(g, look, counter.click, lambda _: None, sleep=g.sleep)
        self.assertIn(WAIT, g.messages)
        self.assertEqual(bought, ['火欧珀'])
        self.assertEqual([name for name, _ in counter.clicks].count('购买'), 1)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_assist_skips_trigger_and_reports_timeout(self):
        from tests.test_assist_task import Probe, module
        task = Probe()
        task.ocr = words
        task.picture = lambda: Game.dark[0]
        with patch.object(module, 'f10_down', return_value=False):
            self.assertFalse(task.run())
            self.assertFalse(task.run())
            self.assertEqual(task.engaged, 0)
        task._pending_mode = 1
        task.config = {module.AUTO_SIMPLE: True}
        with (patch.object(module, 'ActionJournal', return_value=NS(assert_clear=lambda: None)), patch.object(module, 'PlayerInput'),
              patch.object(module, 'player_idle', return_value=100),
              patch.object(module.battle_mode, 'available', return_value=True),
              patch.object(module.battle_mode, 'ensure_simple', side_effect=reconnect.NetworkTimeout(STOP)),
              self.assertRaisesRegex(reconnect.NetworkTimeout, STOP)):
            module.CombatAssist._open_simple(task, NS(identity=1, busy=False), None)

    @unittest.skipUnless(fights.HAS_OK, '需要 ok-script')
    def test_weekly_scan_thread_shares_the_remaining_time(self):
        from contextlib import nullcontext
        from threading import current_thread
        from src import child_session_runtime, estate_live
        g = self.game_at(10)
        gate = FrameGate()
        g.next_frame()
        read_frame(gate, g, g.native, g.check)
        main = current_thread()

        def guard():
            g.check_exit_policy()
            if current_thread() is not main:
                raise RuntimeError('已核对剩余时间')

        scan = NS(size=g.native.size, _guarded=nullcontext, target=1, hwnd_window=g.native.hwnd_window,
                  capture=g.native, _wait_keys_clear=lambda _: None, move=lambda *p: setattr(g, 'pos', p))
        with (patch.object(estate_live, 'win32gui') as gui, patch.object(estate_live, 'win32api'),
              patch.object(estate_live, '_weekly_scan_rotate', new=lambda **kw: kw['guard']())):
            gui.ClientToScreen.side_effect = lambda hwnd, p: p
            gui.WindowFromPoint.return_value = 1
            gui.GetCursorPos.side_effect = lambda: g.pos
            for driver in (estate_live.LiveInput, child_session_runtime.ChildInput):
                with self.subTest(driver=driver), self.assertRaisesRegex(RuntimeError, '已核对剩余时间'):
                    driver.weekly_scan_for_glow(scan, guard, lambda: None)
