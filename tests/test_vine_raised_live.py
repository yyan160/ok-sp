"""#198 新增规则的实机范围：牌底位置有实机画面依据的张数（目前是八张和十一张）才启用，其余只在离线对照中试算。

仅合成测试，画面与替身同 tests.test_vine_raised。
"""
from contextlib import redirect_stdout
import io
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import failure
from src.daily_flow.modules import vine_recog as recog
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from tests.test_vine_discard import FEATURES, paste, scene, step, table
from tests.test_vine_duplicate import ELEVEN, DuplicateTable, discard, play, read
from tests.test_vine_raised import AFTER, HAND, RAISED, BrightTable, bright, move
from tests.test_vine_receipt import DISCARD_KEY, PLAY_KEY, select
from tests.test_vine_recog import _state
from tools import offline_replay as replay

NINE = HAND + ('6R',)
OFF = '牌顶不在抬起或落下的位置'
TEXT = {8: '', 9: '9/9', 11: '11/11'}


def main_rules():
    """#198 之前的规则：牌顶超出容差就拒绝，不核对牌角偏移。"""
    return patch.object(recog, 'LIVE_REST_COUNTS', new=())


class LiveScopeTests(unittest.TestCase):
    def test_only_sizes_with_real_pictures_are_enabled(self):
        # 增加张数须先有该张数的实机画面核对牌底位置，见 LIVE_REST_COUNTS 的说明。
        self.assertEqual(recog.LIVE_REST_COUNTS, {8, 11})

    def test_nine_matches_the_old_rules_on_every_frame(self):
        seen = {'read': 0, 'refused': 0}
        for cards in (NINE,):
            n = len(cards)
            frames = []
            for slot, up in product((0, 3, n-1), (True, False)):
                raised = (slot,) if up else ()
                rest = 742 if up else 809
                frames.append(table(cards, raised))
                frames += [bright(table(cards, raised), slot, top, rest=rest, count=n) for top in (722, 729, rest-15)]
                frames += [move(table(cards, raised), slot, dy, up=up, count=n) for dy in (-13, -11, -9, 9, 11, 13)]
            for frame in frames:
                got = [read(frame, n), recog._scan(frame, None, n), step(frame, play(1), size=TEXT[n])[0]]
                with main_rules():
                    old = [read(frame, n), recog._scan(frame, None, n), step(frame, play(1), size=TEXT[n])[0]]
                for state in (got[2], old[2]):
                    state.pop('audit', None)
                self.assertEqual(got, old)
                seen['read' if got[0] else 'refused'] += 1
        self.assertGreater(min(seen.values()), 10)

    def test_top_beyond_tolerance_is_refused_everywhere_for_nine(self):
        for cards in (NINE,):
            n = len(cards)
            frame = bright(table(cards, RAISED), 3, 729, count=n)
            self.assertIsNone(read(frame, n))
            self.assertEqual(recog.unread_reason(frame, n), f'第 4 张：{OFF}')
            state, _ = step(frame, play(*RAISED), size=TEXT[n])
            self.assertEqual((state['page'], state['reason'], state['unread']), ('unknown', '手牌未读全', f'第 4 张：{OFF}'))
            before = _state(cards, (2, 4, 5), RAISED, (recog.card_center_x(n, 3), 965))
            after = _state(cards, RAISED, RAISED, (1117, 692))
            self.assertTrue(recog.selection_matches(table(cards, RAISED), before, after))
            self.assertFalse(recog.selection_matches(frame, before, after))

    def test_eight_and_eleven_use_the_new_rule(self):
        for cards in (HAND, ELEVEN):
            n = len(cards)
            frame = bright(table(cards, RAISED), 3, 729, count=n)
            self.assertEqual(read(frame, n), (cards, RAISED))
            self.assertEqual(step(frame, play(*RAISED), size=TEXT[n])[0]['click'], (1117, 692))
            before = _state(cards, (2, 4, 5), RAISED, (recog.card_center_x(n, 3), 965))
            after = _state(cards, RAISED, RAISED, (1117, 692))
            self.assertTrue(recog.selection_matches(frame, before, after))
            with main_rules():
                self.assertIsNone(read(frame, n))
                self.assertFalse(recog.selection_matches(frame, before, after))

    def test_live_loop_with_eight_cards_goes_on_after_the_bright_lift(self):
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3)
        t.run()
        self.assertEqual(t.inputs, [select(3), PLAY_KEY, select(7)])
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3)
        with main_rules():
            result = t.run()
        self.assertEqual(t.inputs, [select(3)])
        self.assertRegex(result, f'手牌未读全（当前选牌失败）（第 4 张：{OFF}），停止操作')

    def test_receipt_ignores_a_new_hand_that_only_the_offline_rule_can_read(self):
        def glowing(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame <= 5:
                seen.append(t.receipts)
                return scene(bright(table(AFTER, (), t.plays, t.discards), 2, 765, rest=809), AFTER,
                             score=f'我方{t.score}对方{t.target}')
        seen = []
        t = DuplicateTable([HAND, AFTER], {HAND: ('discard', (0,), '弃牌', 0), AFTER: play(7)}, max_inputs=3, fault=glowing)
        with main_rules():      # 模拟的牌桌只有八张牌，这里当作还没有启用的张数
            t.run()
        self.assertEqual((set(seen), t.inputs), ({0}, [select(0), DISCARD_KEY, select(7)]))
        self.assertNotIn(PLAY_KEY, t.inputs)


class LookAgainTests(unittest.TestCase):
    """出牌、弃牌前指针已落位的复核画面：只在手牌没读全时等牌停稳，内容有变化时不发送。"""

    def table(self, make, hover, **kw):
        t = DuplicateTable([HAND, AFTER], {HAND: make, AFTER: play(7)}, max_inputs=3, **kw,
                           hover=lambda t, n, shown: hover(t, n, shown) if t.native.point[1] == 692 else None)
        t.redealt = True
        return t

    def looks(self, t, key):
        return t.hovers.count(key[1])

    @staticmethod
    def moving(t, n, shown):
        return scene(move(shown.base, 3, 14, up=True), HAND, **shown.text)

    def test_wait_for_the_last_card_then_submit_once(self):
        for make, key in ((play(3), PLAY_KEY), (discard(3), DISCARD_KEY)):
            for frames in (1, 3, 8):
                with self.subTest(key=key, frames=frames):
                    def hover(t, n, shown):
                        self.assertEqual(t.player.read_pass, 0)
                        if n <= frames:
                            return self.moving(t, n, shown)
                    t = self.table(make, hover)
                    t.run()
                    self.assertEqual(t.inputs, [select(3), key, select(7)])
                    self.assertEqual((self.looks(t, key), t.receipts), (frames+1, 1))

    def test_wait_before_selecting_the_next_card(self):
        def hover(t, n, shown):
            if t.raised and n <= 8:
                return self.moving(t, n, shown)

        def check():
            # 取图后才会设置这一帧的识别档位，在识别后的检查里核对。
            if t.raised and t.hovered >= 2:
                self.assertEqual(t.player.read_pass, 1 if t.hovered == 2 else 0)

        t = DuplicateTable([HAND], {HAND: play(3, 4)}, max_inputs=2, hover=hover)
        t.task.check_runtime = check
        t.task.vine_retry = {'红藤重新识别次数': 1}
        t.redealt = True
        t.run()
        self.assertEqual(t.inputs, [select(3), select(4)])
        self.assertEqual(self.looks(t, select(4)), 9)
        self.assertEqual(t.player.read_pass, 0)

    def test_a_card_that_never_rests_is_not_submitted(self):
        times = []

        def hover(t, n, shown):
            times.append(t.clock.now)
            return self.moving(t, n, shown)
        t = self.table(play(3), hover)
        with self.assertRaisesRegex(RuntimeError, '等了 1[.]5 秒仍有牌没停稳') as caught:
            t.run()
        self.assertIn('第 4 张', failure.known_cause(str(caught.exception)).reason)
        self.assertEqual(t.inputs, [select(3)])
        self.assertLess(times[-1]-times[0], 1.7)

    def test_slow_computer_still_gets_its_one_more_look(self):
        # 看一张画面就要 1.5 秒：时间已到，但新画面和原决定完全一致，照样提交一次。
        def hover(t, n, shown):
            t.clock.now += 1.5
            if n == 1:
                return self.moving(t, n, shown)
        t = self.table(play(3), hover)
        t.run()
        self.assertEqual(t.inputs, [select(3), PLAY_KEY, select(7)])
        self.assertEqual(self.looks(t, PLAY_KEY), 2)

    def test_the_submission_is_checked_as_the_hand_was_read(self):
        # 抬牌后的画面一直没读全，放宽了才认出来。提交前复核和多等的画面都用同一档，不更严也不更宽。
        levels = []

        def hover(t, n, shown):
            if t.raised:
                levels.append(t.player.read_pass)
                return self.moving(t, n, shown) if n <= 3 else None
        t = self.table(play(3), hover)
        current = t.current

        def blurred():
            shown = current()
            if t.redealt and t.raised and not t.player.read_pass and getattr(t.native, 'point', None) is None:
                return self.moving(t, 0, shown)
            return shown
        t.current = blurred
        t.run()
        self.assertEqual(t.inputs, [select(3), PLAY_KEY, select(7)])
        self.assertTrue(levels[0])
        self.assertEqual(levels, levels[:1]*4)

    def test_stop_focus_loss_and_changed_settings_during_wait(self):
        for cause in ('F10', '失焦', '领取次数已变更'):
            with self.subTest(cause=cause):
                t = self.table(play(3), self.moving)
                def check():
                    if self.looks(t, PLAY_KEY) >= 3:
                        if cause == '失焦':
                            raise WindowTemporarilyBlocked(cause)
                        if cause == 'F10':
                            raise RuntimeError(cause)
                        t.task.config['领取次数'] = 1
                t.task.check_runtime = check
                if cause == '失焦':
                    self.assertIn(cause, t.run())
                else:
                    with self.assertRaisesRegex(RuntimeError, cause):
                        t.run()
                self.assertEqual(t.inputs, [select(3)])

    def test_a_readable_frame_is_not_looked_at_twice(self):
        t = self.table(play(3), lambda *a: None)
        t.run()
        self.assertEqual((t.inputs, self.looks(t, PLAY_KEY)), ([select(3), PLAY_KEY, select(7)], 1))

    def test_change_during_wait_stops_on_that_frame(self):
        for change in ('抬牌', '换牌', '次数', '换页'):
            with self.subTest(change=change):
                def hover(t, n, shown):
                    if n <= 3:
                        return self.moving(t, n, shown)
                    if n == 4:
                        if change == '换页':
                            frame = np.zeros_like(shown.base)
                            paste(frame, 'notice')
                            return scene(frame, ())
                        cards = ('aB',)+HAND[1:] if change == '换牌' else HAND
                        raised = (3, 5) if change == '抬牌' else (3,)
                        plays = t.plays-1 if change == '次数' else t.plays
                        return scene(table(cards, raised, plays, t.discards), cards, **shown.text)
                t = self.table(play(3), hover)
                with self.assertRaisesRegex(RuntimeError, '未提交'):
                    t.run()
                self.assertEqual((t.inputs, self.looks(t, PLAY_KEY)), ([select(3)], 4))

    def test_a_readable_change_stops_at_the_first_look(self):
        t = self.table(play(3), lambda t, n, shown: scene(table(HAND, (3, 5)), HAND, **shown.text))
        with self.assertRaisesRegex(RuntimeError, '未提交'):
            t.run()
        self.assertEqual((t.inputs, self.looks(t, PLAY_KEY)), ([select(3)], 1))


class OfflineTrialTests(unittest.TestCase):
    def report(self, *frames, size=8):
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                cv2.imwrite(str(Path(folder, f'{i}.png')), frame)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder, '--hand-size', str(size)], features=FEATURES), 0)
        return json.loads(out.getvalue())['images']

    def test_nine_is_evaluated_and_marked_offline_only(self):
        for cards in (NINE,):
            n = len(cards)
            row, plain = self.report(bright(table(cards, RAISED), 3, 729, count=n), table(cards, RAISED), size=n)
            self.assertEqual(row['改前']['原因'], '手牌未读全')
            self.assertEqual(row['改后']['判定'], '牌桌已确认（仅离线，实机未启用）')
            slot = row['牌位'][3]
            self.assertEqual((slot['改前'], slot['改后']), (f'拒绝：{OFF}', '已读出（仅离线，实机未启用）'))
            self.assertEqual((slot['抬起'], slot['依据']), (True, '牌底、牌角和牌身'))
            self.assertEqual({s['改后'] for i, s in enumerate(row['牌位']) if i != 3}, {'已读出'})
            self.assertEqual((plain['改前'], plain['改后']['判定']), (plain['改后'], '牌桌已确认'))

    def test_eight_and_eleven_are_not_marked(self):
        for cards in (HAND, ELEVEN):
            n = len(cards)
            row, plain = self.report(bright(table(cards, RAISED), 3, 729, count=n), table(cards), size=n)
            self.assertEqual((row['改后']['判定'], row['牌位'][3]['改后']), ('牌桌已确认', '已读出'))
            self.assertEqual(plain['改后']['判定'], '牌桌已确认')

    def test_hand_with_every_readable_card_raised_does_not_stop_the_batch(self):
        # 五张可读的牌都已抬起，其余都是灰纹牌：没有落下的牌可选，这张和后面的图仍要逐槽列出。
        cards, raised = HAND[:5]+(recog.MASKED,)*3, (0, 1, 2, 3, 4)
        frame = table(HAND, raised)
        y, u = np.indices((154, 83))
        for slot in (5, 6, 7):
            x = recog._slot_x(8, slot)
            frame[790:980, x-16:x+79] = 0
            frame[814:968, x-10:x+73] = (102 + 40*np.sin(u*.35 + 1.5*np.sin(y*.14)))[..., None]
        self.assertEqual(read(frame), (cards, raised))
        rows = self.report(frame, table(HAND, RAISED))
        self.assertEqual([row['改后']['判定'] for row in rows], ['牌桌已确认']*2)
        self.assertEqual([s['改后'] for s in rows[0]['牌位']], ['已读出']*5+['灰纹牌']*3)
        self.assertEqual({s['改后'] for s in rows[1]['牌位']}, {'已读出'})

    def test_offline_rejection_of_a_card_read_live_is_shown(self):
        # 亮底使移动中的牌看似到位：实机沿用原规则，离线新规则不采用，两者都写出。
        frame = move(table(NINE, RAISED), 3, 12, up=True, count=9)
        frame = bright(frame, 3, 735, rest=754, count=9)
        self.assertEqual(read(frame, 9), (NINE, RAISED))
        slot = self.report(frame, size=9)[0]['牌位'][3]
        self.assertEqual(slot['改前'], '已读出')
        self.assertEqual(slot['改后'], '已读出（离线规则不采用：牌顶与牌角位置不一致，实机未启用）')


if __name__ == '__main__':
    unittest.main()
