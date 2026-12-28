import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

from src.daily import Word
from src.daily_flow.modules import training_goal as tg
from src.daily_flow.modules.training_run import TrainingSkip

FRAME = np.zeros((1080, 1920, 3), np.uint8)


def row(name, y, price='30'):
    return [Word(name, 640/1920, y/1080)] + ([Word(price, 1385/1920, y/1080)] if price else [])


class ReadGoalTests(unittest.TestCase):
    def read(self, words, title=tg.TITLE, heading=True, frame=FRAME):
        def ocr(task, frame, box):
            if box == tg.LIST:
                return [w for w in words if w.x < .6]
            if box == tg.ONLY_LABEL:
                return [Word(tg.ONLY, .7, .3)]
            if box == tg.PRICES:
                return [w for w in words if w.x >= .6]
            return [Word(title if box[0] == 545 else tg.TAB, .3, .3)]
        with patch.object(tg, '_read', ocr):
            return tg.read_goal(frame, None, lambda name, *a: (664, 239) if name == 'training_heading' and heading else None)

    def test_price_crop_excludes_flower_and_keeps_both_digits(self):
        frame = FRAME.copy()
        frame[437:464, 1343:1370] = (230, 100, 200)
        frame[443:460, 1375:1386] = 210
        frame[443:460, 1388:1400] = 210

        def ocr(frame, **kwargs):
            self.assertEqual(frame.shape[0], (866-385)*3)
            self.assertTrue(np.array_equal(frame[:, :, 0], frame[:, :, 1]))
            self.assertEqual((frame[:, :, 0] > 100).any(axis=0).sum(), 23*3)
            return []

        tg._read(SimpleNamespace(ocr=ocr), frame, tg.PRICES)

    def test_only_known_dungeons_with_normal_price(self):
        words = row('告别与焚毁', 450, '60') + row('于采集区获取', 600, None) + row('纯化实验', 740)
        self.assertEqual(self.read(words).rows, (('纯化实验', 740),))

    def test_first_row_wins_and_price_must_share_the_row(self):
        self.assertEqual([r[0] for r in self.read(row('纯化实验', 740)+row('资金筹集', 510)).rows], ['资金筹集', '纯化实验'])
        self.assertEqual(self.read([Word('纯化实验', 640/1920, 740/1080), Word('30', 1385/1920, 600/1080)]).rows, ())

    def test_switch_is_read_from_the_knob(self):
        def frame(*bright):
            f = np.full((1080, 1920, 3), 20, np.uint8)
            for x in bright:
                f[305:328, x-11:x+12] = 105 if x == tg.KNOB_OFF else 180
            return f
        self.assertIs(self.read([], frame=frame(tg.KNOB_ON)).only, True)
        self.assertIs(self.read([], frame=frame(tg.KNOB_OFF)).only, False)
        self.assertIsNone(self.read([], frame=frame()).only)
        self.assertIsNone(self.read([], frame=frame(1619)).only)  # 拨动途中

    def test_other_page(self):
        self.assertEqual(self.read([], title='').page, 'other')
        self.assertEqual(self.read([], heading=False).page, 'unknown')


class ChooseTests(unittest.TestCase):
    def choose(self, views, scroll=2, skipped=(), config={}, start='list'):
        views = iter(views)
        last = [None]

        def read(*_):
            last[0] = next(views, last[0])
            return last[0]
        native = Mock(goal_scroll=Mock(side_effect=scroll) if callable(scroll) else Mock(return_value=scroll))
        task = SimpleNamespace(config={tg.GOAL: True, **config}, sleep=lambda s: None, info_set=Mock(), next_frame=Mock(),
                               executor=SimpleNamespace(feature_set=None))
        session = SimpleNamespace(guard=Mock(), sample=Mock(return_value=SimpleNamespace(page=start)))

        def prepare(task, native, lease, journal, sample, guard):
            sample()
        with (patch.object(tg, 'open_session', return_value=session), patch.object(tg, 'read_goal', read),
              patch.object(tg, 'FrameGate')):
            try:
                return tg.choose(task, native, None, None, prepare, skipped), native
            except TrainingSkip as error:
                return error, native

    def test_opens_tab_then_picks(self):
        other, goal = tg.Goal('other', (352, 326)), tg.Goal('goal', None, (('纯化实验', 740),), only=False)
        name, native = self.choose([other, other, goal, goal])
        self.assertEqual(name, '纯化实验')
        native.click_client.assert_called_once()
        native.goal_scroll.assert_not_called()

    def test_switch_follows_the_setting_and_defaults_to_off(self):
        on = tg.Goal('goal', None, (('纯化实验', 740),), only=True)
        off = tg.Goal('goal', None, (('资金筹集', 448),), only=False)
        for views, config, name, clicks in (([off]*2, {}, '资金筹集', 0), ([on, on, off, off], {}, '资金筹集', 1),
                                            ([off, off, on, on], {tg.ONLY: True}, '纯化实验', 1),
                                            ([on]*2, {tg.ONLY: True}, '纯化实验', 0),
                                            ([on]*4+[off]*2, {}, '资金筹集', 2)):
            got, native = self.choose(views, config=config)
            self.assertEqual((got, native.click_client.call_count), (name, clicks))
            self.assertTrue(all(c.args[1] == tg.ONLY_POINT for c in native.click_client.call_args_list))

    def test_switch_that_cannot_be_set_stops(self):
        on = tg.Goal('goal', None, (('资金筹集', 448),), only=True)
        error, native = self.choose([on]*8)
        self.assertIn(tg.ONLY, str(error))
        self.assertEqual(native.click_client.call_count, 2)
        self.assertIn(tg.ONLY, str(self.choose([tg.Goal('goal', None, on.rows)]*2)[0]))  # 看不清开关

    def test_scrolls_to_later_row(self):
        top, low = tg.Goal('goal', texts=(('于采集区获取', 60),), only=False), tg.Goal('goal', None, (('凶手的执意', 700),), only=False)
        name, native = self.choose([top, top, low, low])
        self.assertEqual((name, native.goal_scroll.call_count), ('凶手的执意', 1))

    def test_long_list_is_read_to_the_end_at_every_resolution(self):
        """滚轮一格在 4K 下只挪二十像素，别的分辨率可能挪得多。都要翻得到底，中间一行也不漏。"""
        names = [f'第{c}种材料' for c in '一二三四五六七八九十甲乙']
        for last, notch in ((last, notch) for last in ('凶手的执意', '大世界击败敌人') for notch in (19.5, 39, 78, 120)):
            rows, at, read = [*names, last], [0.], set()

            def pages():
                while True:
                    shown = tuple((name, y) for i, name in enumerate(rows) if 402 <= (y := round(448+144*i-at[0])) <= 780)
                    read.update(name for name, _ in shown)
                    yield tg.Goal('goal', None, tuple(r for r in shown if r[0] in tg.TARGETS), shown, False)

            def scroll(guard, n, still):
                self.assertTrue(1 <= n <= 16)
                at[0] = min(144*len(rows)-400, at[0]+n*notch)
                return n
            got, native = self.choose(pages(), scroll)
            self.assertEqual(read, set(rows), notch)
            if last in tg.TARGETS:
                self.assertEqual(got, last)
            else:
                self.assertIsInstance(got, tg.NoGoal)
            self.assertLessEqual(native.goal_scroll.call_count, tg.SCROLL_CAP)

    def test_skipped_dungeon_is_not_chosen_again(self):
        goal = tg.Goal('goal', None, (('资金筹集', 448), ('纯化实验', 646)), (('资金筹集', 448),), False)
        self.assertEqual(self.choose([goal, goal], skipped=['资金筹集'])[0], '纯化实验')
        error, _ = self.choose([goal]*4, skipped=['资金筹集', '纯化实验'])
        self.assertIn('还不能快速移动', str(error))
        self.assertIsInstance(error, tg.NoGoal)

    def test_bottom_without_dungeon_stops(self):
        top = tg.Goal('goal', texts=(('告别与焚毁', 60),), only=False)
        error, native = self.choose([top]*4)
        self.assertIn('告别与焚毁', str(error))
        self.assertIsInstance(error, tg.NoGoal)
        self.assertEqual(native.goal_scroll.call_count, 1)

    def test_no_list_after_opening_tab_or_started_in_battle(self):
        error, native = self.choose([tg.Goal('other', (352, 326))]*6)
        self.assertIsInstance(error, tg.NoGoal)
        self.assertEqual(native.click_client.call_count, 2)
        for start in ('battle', 'enter'):
            error, native = self.choose([], start=start)
            self.assertIsInstance(error, tg.NoGoal)
            native.click_client.assert_not_called()

    def test_unreadable_page_is_not_no_goal(self):
        with patch.object(tg, 'monotonic', Mock(side_effect=range(0, 100, 3))):
            error, native = self.choose([tg.Goal()]*9)
        self.assertIsInstance(error, TrainingSkip)
        self.assertNotIsInstance(error, tg.NoGoal)


class RunGoalTests(unittest.TestCase):
    def run_goal(self, results, left=True, **config):
        from src.tasks.TrainingTask import TrainingTask
        task = SimpleNamespace(_run_target=Mock(side_effect=results), _refuse=Mock(), info_set=Mock(),
                               show_outcome=Mock(), config={'领取倍率': '单倍（30精力）', '允许消耗精力领奖': True, **config})
        picks = []

        def choose(*args):
            picks.append(list(args[-1]))
            return ('资金筹集', '纯化实验')[len(args[-1])]
        with patch.object(tg, 'choose', choose), patch.object(tg, 'leave', return_value=left):
            self.done = TrainingTask._run_goal(task, None, None, None)
        return picks, task

    def test_moves_on_only_after_confirmed_return(self):
        self.assertEqual(self.run_goal(['没有副本直达按钮', None])[0], [[], ['资金筹集']])
        picks, task = self.run_goal(['没有副本直达按钮'], left=False)
        self.assertEqual(len(picks), 1)
        self.assertIn('已停止', task.show_outcome.call_args.args[1])

    def test_every_dungeon_of_one_run_shares_the_potion_count(self):
        from src.tasks import TrainingTask as module
        seen, potions = [], []

        def run_training(task, *args, potions, target, **kwargs):
            seen.append((target, potions))
            raise module.training_run.TargetUnavailable('没有副本直达按钮')
        task = SimpleNamespace(_potions=potions, config={}, check_exit_policy=Mock(), show_outcome=Mock())
        with patch.object(module.training_run, 'run_training', run_training):
            for target in ('资金筹集', '纯化实验'):
                module.TrainingTask._run_target(task, None, None, Mock(has_pending=lambda: False), target, goal=True)
        self.assertEqual([t for t, _ in seen], ['资金筹集', '纯化实验'])
        self.assertTrue(all(p is potions for _, p in seen))

    def test_without_permission_nothing_is_read_or_clicked(self):
        picks, task = self.run_goal([None], **{'允许消耗精力领奖': False})
        self.assertEqual(picks, [])
        task._refuse.assert_called_once()

    def test_falls_back_only_when_nothing_is_playable(self):
        for error, done, refused in ((tg.NoGoal('没有'), False, 0), (TrainingSkip('没看清'), True, 1)):
            from src.tasks.TrainingTask import TrainingTask
            task = SimpleNamespace(_run_target=Mock(), _refuse=Mock(), info_set=Mock(), show_outcome=Mock(),
                                   config={'领取倍率': '单倍（30精力）', '允许消耗精力领奖': True})
            with patch.object(tg, 'choose', side_effect=error):
                self.assertIs(TrainingTask._run_goal(task, None, None, None), done)
            self.assertEqual(task._refuse.call_count, refused)
            task._run_target.assert_not_called()

    def test_old_choice_survives_the_new_default(self):
        from src.tasks.TrainingTask import TrainingTask
        task = object.__new__(TrainingTask)
        fresh = {tg.GOAL: True, '历练目标': '日常筹备', '日常筹备': '实战锻炼', '潜质探索': '燃烧实验', '启用历练队列': False}
        for raw, goal in (({'历练目标': '日常筹备', '日常筹备': '实战锻炼'}, True), ({'历练目标': '潜质探索'}, False),
                          ({'启用历练队列': True}, False), ({'历练目标': '潜质探索', tg.GOAL: True}, True)):
            config = {**fresh, **raw}
            notes = task.migrate_config(raw, config)
            self.assertEqual((config[tg.GOAL], bool(notes)), (goal, not goal))

    def test_unavailable_after_entry_or_submission_does_not_switch(self):
        from src.tasks import TrainingTask as module
        for flag in ('entered', 'submitted'):
            def run(*args, receipt, **kwargs):
                setattr(receipt, flag, True)
                raise module.training_run.TargetUnavailable('没有副本直达按钮')

            task = SimpleNamespace(_potions=[], config={}, check_exit_policy=Mock(), show_outcome=Mock(),
                                   _show_rounds=Mock())
            with patch.object(module.training_run, 'run_training', run):
                result = module.TrainingTask._run_target(task, None, None, Mock(has_pending=lambda: False),
                                                         '资金筹集', goal=True)
            self.assertIsNone(result)
            task.show_outcome.assert_called_once()

    def test_finished_run_does_not_pick_again(self):
        self.assertEqual(len(self.run_goal([None])[0]), 1)


if __name__ == '__main__':
    unittest.main()
