"""#189 画面比较、文字识别和一次操作接在一起。画面、文字和数量全部是编的，不代表游戏里的样子。

Watch、read_prompt、read_items、open_once、网关、待核验记录和持键都是真实实现；只替换画面来源、识别引擎和键盘。
"""
from dataclasses import replace
from pathlib import Path
import unittest
from types import SimpleNamespace as NS
from unittest import mock

from src.daily_flow.actions import ActionGateway
from src.daily_flow.journal import PendingOperationError
from src.daily_flow.modules.exploration import chest_open as co, chest_view
from src.daily_flow.modules.exploration.chest_view import Eyes
from tests import test_chest_open as opens, test_chest_watch as watches
from tests.test_chest_read import CHEST, KEY, Task, row, word

ROOT = Path(__file__).resolve().parents[1]
TARGET, OTHER = watches.TARGET, watches.OTHER
ASK, LIST = (KEY, CHEST), tuple(row('编号甲', 7) + row('编号乙', 45, 1))


class JoinTests(opens.Scene):
    """一步是 (画面参数, 画面上的文字)；操作后放完就停在最后一步。"""
    frame, ground = watches.WatchCase.frame, watches.GROUND

    def setUp(self):
        super().setUp()
        watches.WatchCase.setUp(self)
        self.enterContext(mock.patch.object(chest_view, 'Watch', watches.start))  # 仍是真实的 Watch，同样的第一张只算一次

    def run_once(self, after, before=(({}, ASK),), *, boxes=(TARGET, OTHER), target=0, alone=True, free=True,
                 page=lambda frame: co.WORLD, cost=.5, target_id='box-1'):
        # cost 是每张画面用掉的秒数。取 .5 只是少看几张一样的；要数时间的用例自己给。
        self.grain = watches.np.random.default_rng(9)  # 噪点从头开始，第一张就和别的用例相同
        steps, clock = {False: list(before), True: list(after)}, [100.]
        self.keyboard, self.sent, self.done = opens.Keyboard(), False, set()
        executor, reader = NS(_last_frame_time=1.), Task()

        def next_frame():
            clock[0] += cost
            executor._last_frame_time += 1
            queue = steps[self.sent]
            shown, words = queue.pop(0) if len(queue) > 1 else queue[0]
            reader.words = words
            return self.frame(**shown)
        task = NS(next_frame=next_frame, executor=executor, check_runtime=lambda: None, ocr=reader.ocr,
                  sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
        self.driver, self.gateway = opens.Driver(self), ActionGateway(task, self.root)
        self.gateway.clock = lambda: clock[0]
        x, y, w, h = boxes[target]
        result = co.open_once(task, self.gateway, self.lease, self.driver, Eyes(task, boxes, target, page=page, alone=alone, free=free),
                              target_id=target_id, at=(x + w // 2, y + h // 2), key='f', check=self.check, done=self.done)
        self.seconds, self.strips = clock[0] - 100, len(reader.calls)
        return result

    def unknown(self, *args, **kwargs):
        """按过一次，没有算成功，保留记录。"""
        result = self.run_once(*args, **kwargs)
        self.assert_released()
        self.assertEqual((result.pressed, result.opened, result.pending, self.journal.has_pending(), self.done),
                         (True, False, True, True, set()))
        self.assertNotIn('变了、有新列表', result.reason)
        self.journal.path.unlink()
        return result

    def candidate(self, *args, **kwargs):
        """目标变了、也有新列表：最好的情况也只是候选，不算打开，不清除记录，不记入已处理。"""
        result = self.run_once(*args, **kwargs)
        self.assert_released()
        self.assertEqual((result.opened, result.reward, result.pending, self.journal.has_pending(), self.done),
                         (False, co.SHOWN, True, True, set()))
        self.assertIn('变了、有新列表', result.reason)
        self.journal.path.unlink()

    def untouched(self, *args, **kwargs):
        result = self.run_once(*args, **kwargs)
        self.assert_untouched(result)
        return result

    def test_changed_chest_with_a_new_list_is_only_a_candidate(self):
        gone = {'gone': (TARGET,)}
        self.candidate([({}, ()), (gone, ()), (gone, ()), (gone, LIST)])
        self.candidate([(gone, ()), (gone, LIST)], boxes=(TARGET,))  # 只有一个箱子，没有旁边可以对照

    def test_covered_chest_and_a_pickup_never_clear_the_record(self):
        # 没按上，目标被挡住，提示没了，又捡到旁边的东西：和真的打开看不出差别。
        x, y, w, h = TARGET

        def cover(view):
            view[y:y + h, x:x + w] = watches.FIGURE[y:y + h, x:x + w]
        self.candidate([({'paint': cover}, ()), ({'paint': cover}, LIST)])
        with self.subTest('记录还在，不再按'):
            self.run_once([({'paint': cover}, LIST)])
            with self.assertRaises(PendingOperationError):
                self.run_once([({}, ())])
            self.assertEqual(self.keyboard.events, [])

    def test_second_list_is_not_the_first(self):
        # 第一份 3 秒内出现又没了，另一份到 3 秒后才出现。
        gone = {'gone': (TARGET,)}
        self.assertEqual(self.unknown([(gone, LIST)] + [(gone, ())] * 13 + [(gone, LIST)], cost=.1).reward, co.UNKNOWN)
        # 中间只是没读准，不算没有；都在 3 秒内也行。
        torn = (word('编号甲', 1674, 408),)
        self.candidate([(gone, LIST)] + [(gone, torn)] * 13 + [(gone, LIST)], cost=.1)
        self.candidate([(gone, LIST), (gone, ()), (gone, LIST)])

    def test_each_missing_proof_leaves_the_result_unknown(self):
        gone, neither, moved = {'gone': (TARGET,)}, {'gone': (TARGET, OTHER)}, {'gone': (TARGET,), 'dx': 30}
        for name, after in {
                '没有列表': [(gone, ())], '列表读不全': [(gone, (word('编号甲', 1674, 408),))],
                '目标还是原样': [({}, LIST)], '旁边的也变了': [(neither, LIST)], '变的是旁边那个': [({'gone': (OTHER,)}, LIST)],
                '镜头动了': [(moved, LIST)], '提示还在': [(gone, (*ASK, *LIST))], '提示换成别的': [(gone, (KEY, word('交谈', 1058, 563), *LIST))],
                '列表只出现一次': [(gone, LIST), (gone, ())], '只在镜头动时看到列表': [(gone, ())] * 2 + [(moved, LIST)] * 3 + [(gone, ())], '变样只出现一次': [(gone, LIST), ({}, LIST)]}.items():
            with self.subTest(name):
                self.unknown(after)

    def test_sidestep_with_a_pickup_is_not_an_opening(self):
        # 没按上，人又横移了：远处的墙没动，提示没了，还捡到了旁边的东西。
        plain = self.frame

        def layered(dx=0, **kwargs):
            view = plain(dx=dx, **kwargs)
            view[:640] = watches.FIGURE[:640]  # 远处
            return view

        def low(dx=0, **kwargs):
            view = plain(dx=dx, **kwargs)
            view[:700] = watches.FIGURE[:700]  # 远处占得更多，镜头判断看不出来
            return view
        for make in (layered, low):
            self.frame = make
            for step in (8, 20, 60):
                with self.subTest(make.__name__, step=step):
                    aside = {'dx': step}
                    self.unknown([(aside, ()), (aside, ()), (aside, LIST)])
            gone = {'gone': (TARGET,)}  # 对照：同样的远处，人没动、箱子真的没了
            self.candidate([(gone, ()), (gone, LIST)])

    def test_ground_only_matters_while_the_chest_changes(self):
        # 箱子变样后脚下被光影打断，不影响之后等列表。
        gone = {'gone': (TARGET,)}

        def lit(view):
            x, y, w, h = TARGET
            view[y + h + 5:, x - 330:x + w + 600] = watches.FIGURE[y + h + 5:, x - 330:x + w + 600]
        dark = {**gone, 'paint': lit}
        self.candidate([(gone, ()), (gone, ()), (dark, ()), (dark, LIST)], boxes=(TARGET,))
        self.unknown([(gone, ()), (dark, ()), (dark, LIST)], boxes=(TARGET,))

    def test_list_must_appear_soon_after_the_press(self):
        gone = {'gone': (TARGET,)}
        self.candidate([(gone, ())] * 10 + [(gone, LIST)], cost=.1)  # 约 2.7 秒
        # 识别很慢时，第一次看到在 3 秒内就算，第二次可以晚一点。
        self.candidate([(gone, ())] * 2 + [(gone, LIST)], cost=.75)
        self.assertEqual(self.unknown([(gone, ())] * 14 + [(gone, LIST)], cost=.1).reward, co.UNKNOWN)  # 约 3.7 秒：不是这次的

    def test_list_already_there_blocks_the_press(self):
        self.untouched([({}, ())], before=[({}, (*ASK, *LIST))])
        with self.assertRaisesRegex(RuntimeError, '本次未发送'):  # 发送前复读时才出现
            self.run_once([({}, ())], before=[({}, ASK), ({}, ASK), ({}, (*ASK, *LIST))])
        self.assertEqual((self.keyboard.events, self.journal.has_pending()), ([], False))

    def test_chest_that_comes_back_was_not_opened(self):
        gone = {'gone': (TARGET,)}
        self.unknown([(gone, ()), (gone, ()), ({}, ()), (gone, LIST)])
        self.unknown([(gone, ()), (gone, ()), ({}, ASK), (gone, LIST)])

    def test_nothing_is_pressed_without_every_fact(self):
        self.untouched([({}, ())], alone=False)  # 不知道提示属于哪个箱子
        self.untouched([({}, ())], free=False)  # 读到「开启宝箱」不等于免费
        self.untouched([({}, ())], page=lambda frame: 'menu')
        self.assertEqual(self.strips, 0)  # 不是大世界就不读字
        for name, words in {'没有提示': (), '别的提示': (KEY, word('交谈', 1058, 563)), '带价格': (*ASK, word('30', 1220, 563)),
                            '没读到按键': (CHEST,), '按键不是要按的': (word('G', 937, 564, 953), CHEST), '列表读不全': (*ASK, word('编号甲', 1674, 408))}.items():
            with self.subTest(name):
                self.untouched([({}, ())], before=[({}, words)])
        self.untouched([({}, ())], before=[({}, ASK), ({'dx': 40}, ASK)])  # 镜头在动
        self.untouched([({}, ())], before=[({}, ASK), ({'gone': (TARGET,)}, ASK)])  # 按之前就不一样了
        self.ground = watches.np.full_like(watches.GROUND, 120)  # 没有地标，没有基准
        self.assertIn('地标', self.untouched([({}, ())]).reason)

    def test_check_is_bounded_in_time_and_never_presses_again(self):
        for cost in (.02, .75):  # 很快和测得最慢的识别
            with self.subTest(cost):
                self.unknown([({}, ())], cost=cost)
                self.assertLess(self.seconds, 2.5 * (cost + co.INTERVAL) + co.VERIFY_SECONDS + 2 * (cost + co.INTERVAL))
        gone = {'gone': (TARGET,)}
        self.candidate([(gone, ()), (gone, LIST)], cost=.75)  # 最慢时仍来得及

    def test_too_slow_to_trust_the_last_look(self):
        with self.assertRaisesRegex(RuntimeError, '动作超时，未发送'):
            self.run_once([({}, ())], cost=1.1)
        self.assertEqual(self.keyboard.events, [])

    def test_unknown_result_blocks_the_next_chest(self):
        self.run_once([({}, ())])
        with self.assertRaises(PendingOperationError):
            self.run_once([({}, ())], target=1, target_id='box-2')


class EyesTests(opens.Scene):
    frame, ground, setUp = watches.WatchCase.frame, watches.GROUND, watches.WatchCase.setUp

    def test_what_is_reported_and_what_stays_unknown(self):
        reader = Task(*ASK)
        self.enterContext(mock.patch.object(chest_view, 'Watch', watches.start))
        eyes = Eyes(NS(ocr=reader.ocr), (TARGET, OTHER), 0, page=lambda frame: co.WORLD)
        state = co.State
        for shown, words, states in (({}, ASK, (state.UNOPENED, state.UNKNOWN)), ({}, ASK, (state.UNOPENED, state.UNKNOWN)),
                                     ({}, (), (state.UNKNOWN, state.UNKNOWN)),  # 和第一张一样，不等于未开
                                     ({'gone': (TARGET,)}, (), (state.CHANGED, state.UNKNOWN)),
                                     ({'gone': (OTHER,)}, (), (state.UNKNOWN, state.CHANGED)),
                                     ({'dx': 30}, (), ())):  # 镜头不能确认时，一个都不报
            with self.subTest(shown, words=len(words)):
                reader.words = words
                view = eyes(self.frame(**shown))
                self.assertEqual(tuple(chest.state for chest in view.chests), states)
                self.assertEqual((view.still, view.ground, view.no_prompt, view.empty), (bool(states), bool(states), not words, ()))
                self.assertEqual(view.prompt, co.Prompt(None, True, 'f', False) if words else None)

        # 物品列表只作候选，不能说成已到账。
        for words, expected in ((LIST, (co.SHOWN, co.LISTED)), ((), (co.NONE, None))):
            reader.words = words
            view = eyes(self.frame())
            self.assertEqual((view.reward, view.reward_owner), expected)

        # 脚下只看目标自己的，旁边箱子的不能代替。
        for feet, expected in (((False, True), False), ((True, False), True)):
            eyes.watch = NS(look=lambda frame: watches.Seen(True, (False, False), feet))
            self.assertIs(eyes(self.frame()).ground, expected)


class UpgradeTests(opens.Scene):
    """候选怎样才能升为到账：同一目标另外确认已开或消失，而且列表是这次的。现在的识别给不出前一项。"""

    def seen(self, state=co.State.CHANGED, others=(co.State.UNOPENED,) * 2, **fields):
        states = (others[0], *([state] if state else []), others[1])
        xs = opens.XS if state else (opens.XS[0], opens.XS[2])
        chests = tuple(co.Chest((x, 400, 100, 80), one) for x, one in zip(xs, states))
        return co.View(**{'page': co.WORLD, 'chests': chests, 'reward': co.SHOWN, 'reward_owner': co.LISTED, 'still': True,
                          'no_prompt': True, 'ground': True, **fields})

    def finish(self, *frames):
        result = self.play([opens.READY], frames)
        self.assert_released()
        self.assertEqual((result.pending, self.journal.has_pending(), self.done), (result.pending, result.pending, set() if result.pending else {'box-2'}))
        self.journal.path.unlink(missing_ok=True)
        self.keyboard.events.clear()
        return result.opened, result.reward, result.pending

    def test_opened_or_gone_plus_the_new_list(self):
        none = {'reward': co.NONE, 'reward_owner': None}
        opened, gone = self.seen(co.State.OPENED), self.seen(None, empty=(opens.SPOT,))
        self.assertEqual(self.finish(opened), (True, co.RECEIVED, False))
        self.assertEqual(self.finish(gone), (True, co.RECEIVED, False))
        self.assertEqual(self.finish(self.seen(), self.seen(), opened), (True, co.RECEIVED, False))
        self.assertEqual(self.finish(replace(opened, **none)), (True, co.UNKNOWN, True))  # 没有列表
        self.assertEqual(self.finish(replace(opened, reward_owner=None)), (True, co.UNKNOWN, True))  # 列表没有归属
        self.assertEqual(self.finish(replace(opened, reward_owner=1)), (True, co.SHOWN, True))  # 别的奖励只是显示了，不是列表
        # 连续确认消失后，原位又出现箱子：前后矛盾，之后的列表也不算
        self.assertEqual(self.finish(*[replace(gone, **none)] * 4, self.seen(**none), gone), (False, co.UNKNOWN, True))

    def test_changed_alone_never_upgrades_even_if_called_received(self):
        for level in (co.SHOWN, co.RECEIVED):
            self.assertEqual(self.finish(self.seen(reward=level)), (False, co.SHOWN, True))

    def test_candidate_needs_everything_else_unchanged(self):
        U, X, C = co.State.UNOPENED, co.State.UNKNOWN, co.State.CHANGED
        for name, frames in {'脚下未知': [self.seen(ground=False)], '脚下不是明确的真': [self.seen(ground='unknown')],
                             '镜头未知': [self.seen(still=False)], '菜单': [self.seen(page='menu')], '旁边的变了': [self.seen(others=(C, U))],
                             '目标没变': [self.seen(X)], '还有提示': [self.seen(prompt=co.Prompt(1))],
                             '没有提示未确认': [self.seen(no_prompt=False)], '只有一次': [self.seen(), self.seen(no_prompt=False)],
                             '旁边的变了又变回来': [self.seen(others=(C, U))] * 2 + [self.seen(no_prompt=False)],
                             '镜头未知时才变': [self.seen(still=False)] * 2 + [self.seen(no_prompt=False)],
                             '已开和变样各一次': [self.seen(co.State.OPENED), self.seen(), self.seen(no_prompt=False)],
                             '又变回原样': [self.seen()] * 3 + [self.seen(X)]}.items():
            with self.subTest(name):
                result = self.play([opens.READY], frames)
                self.assertTrue(result.pressed and result.pending and not result.opened)
                self.assertNotIn('目标变了', result.reason)
                self.journal.path.unlink()


class NotWiredTests(unittest.TestCase):
    def test_nothing_in_the_app_refers_to_the_module(self):
        self.assertEqual(opens.NotWiredTests.mentions('chest_view'), set())
        self.assertIn('chest_view', chest_view.__name__)


if __name__ == '__main__':
    unittest.main()
