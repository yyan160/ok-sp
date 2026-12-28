"""#198 亮色服饰或特效紧贴牌顶，与牌顶连成一片时，用牌底、牌角和牌身判断抬起或落下。

仅合成测试：画面由清单内的牌角和按钮模板拼成（tests.test_vine_discard.table），再在牌顶上方叠不规则亮块。
run_activity、vine.Player、FrameGate 均为真实实现，只有画面来源、文字识别、时钟和输入是替身。
任务卡的停机原图由维护者本地复跑，这里不能代替。

这套规则实机只对 LIVE_REST_COUNTS 中的张数启用。本文件把它对所有张数打开，核对规则本身（即离线试算的结果）；
实机默认状态见 tests/test_vine_raised_live.py。
"""
from contextlib import redirect_stdout
import io
from itertools import product
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import failure
from src.daily_flow.modules import vine, vine_recog as recog
from src.daily_flow.modules.vine_rules import MASKED
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from src.resolution import normalize_frame
from tests.test_vine_discard import FEATURES, bleed_to, hit_on, scene, step, table
from tests.test_vine_duplicate import ELEVEN, KG, NINE, DuplicateTable, deselect, discard, play, read
from tests.test_vine_receipt import DISCARD_KEY, PLAY_KEY, select
from tests.test_vine_recog import _state
from tools import offline_replay as replay

HAND = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
RAISED = (2, 3, 4, 5)                                           # 停机图：第 3～6 张抬起
REPORTED = [808, 809, 742, 729, 742, 742, 809, 809]


def setUpModule():
    trial = patch.object(recog, 'LIVE_REST_COUNTS', new=recog.HAND_COUNTS)
    trial.start()
    unittest.addModuleCleanup(trial.stop)


def tops(frame, count=8):
    return [row['牌顶'] for row in recog.slot_report(frame, count)]


def bright(frame, slot, top, *, rest=742, count=8, seed=0, value=245):
    """亮色衣物：从 top 起接到牌顶 rest，左右边界不规则，越往上越窄。"""
    out, rng = frame.copy(), np.random.default_rng(seed)
    x = recog._slot_x(count, slot)
    for y in range(top, rest):
        lean = (rest-y)//6
        out[y, max(0, x+30-rng.integers(0, 6)+min(lean, 4)):x+70+rng.integers(0, 8)] = value
    return out


def move(frame, slot, dy, *, up, count=8):
    """把一张牌整体挪 dy 像素，模拟抬起或落下途中。"""
    out, x = frame.copy(), recog._slot_x(count, slot)
    y = 742 if up else 809
    card = frame[y:y+165, x-16:x+79].copy()
    out[y:y+165, x-16:x+79] = 0
    out[y+dy:y+dy+165, x-16:x+79] = card
    return out


class LayoutTests(unittest.TestCase):
    def test_reported_layout_is_reproduced_and_read(self):
        frame = bright(table(HAND, RAISED), 3, 729)
        got = tops(frame)
        for seen, wanted in zip(got, REPORTED):
            self.assertAlmostEqual(seen, wanted, delta=1)
        self.assertEqual(got[3], 729)
        with patch.object(recog, '_rest_state', new=lambda *a: (None, '')):    # 改动前的规则
            self.assertIsNone(read(frame))
        self.assertEqual(read(frame), (HAND, RAISED))
        self.assertEqual(recog._scan(frame, None, 8), (HAND, RAISED))

    def test_any_slot_any_height_and_neighbours(self):
        for cards in (HAND, KG, NINE, ELEVEN):
            n = len(cards)
            for slot in range(n):
                for top in (722, 726, 731):
                    raised = tuple(sorted({slot, (slot+1) % n}))
                    with self.subTest(count=n, slot=slot, top=top):
                        frame = bright(table(cards, raised), slot, top, count=n, seed=slot)
                        self.assertLess(tops(frame, n)[slot], 732)
                        self.assertEqual(read(frame, n), (cards, raised))
                # 落下的牌同样可能被上方亮块接住。
                for top in (725, 765, 790):
                    frame = bright(table(cards, ()), slot, top, rest=809, count=n, seed=slot)
                    self.assertTrue(recog._top_off(tops(frame, n)[slot]), (n, slot, top))
                    self.assertEqual(read(frame, n), (cards, ()), (n, slot, top))
        for blocks in ((2, 3), (2, 3, 4, 5)):
            frame = table(HAND, RAISED)
            for i, slot in enumerate(blocks):
                frame = bright(frame, slot, 724+2*i, seed=i)
            self.assertEqual(read(frame), (HAND, RAISED))
        # 相邻牌的高度不参与判断：邻牌全落下、全抬起，结果相同。
        for raised in ((3,), (1, 2, 3, 4, 5)):
            self.assertEqual(read(bright(table(HAND, raised), 3, 729)), (HAND, raised))

    def test_grey_card_duplicates_bright_button_and_capture_sizes(self):
        cards = (MASKED,)+HAND[1:]
        frame = table(HAND, RAISED)
        x = recog._slot_x(8, 0)
        frame[790:980, x-16:x+79] = 0
        y, u = np.indices((154, 83))
        frame[814:968, x-10:x+73] = (102 + 40*np.sin(u*.35 + 1.5*np.sin(y*.14)))[..., None]
        self.assertEqual(read(bright(frame, 3, 729)), (cards, RAISED))
        self.assertEqual(read(bright(table(KG, (0, 1)), 1, 729)), (KG, (0, 1)))
        glow = bleed_to(bright(table(HAND, RAISED), 3, 729), .70, 3)
        state, player = step(glow, play(*RAISED))
        self.assertEqual((state['page'], state['click'], player.discard_basis), ('hand', (1117, 692), 'lettering'))
        for size in ((1280, 720), (1600, 900), (2560, 1440), (3840, 2160)):
            scaled = normalize_frame(cv2.resize(bright(table(HAND, RAISED), 3, 727), size))
            self.assertEqual(recog._scan(scaled, None, 8), (HAND, RAISED), size)

    def test_ordinary_hands_never_use_the_fallback(self):
        with patch.object(recog, '_rest_state', new=lambda *a: self.fail('牌顶正常时不应改用其他证据')):
            for cards in (HAND, KG, NINE, ELEVEN):
                for raised in ((), (0, 3), (1, 2, 4)):
                    self.assertEqual(read(table(cards, raised), len(cards)), (cards, raised))


class ConflictTests(unittest.TestCase):
    def rejected(self, frame, slot, why, count=8):
        self.assertIsNone(read(frame, count))
        self.assertIsNone(recog._scan(frame, None, count))
        if why:
            self.assertEqual(recog.unread_reason(frame, count), f'第 {slot+1} 张：{why}')

    def test_moving_cards_with_or_without_a_bright_top(self):
        seen = set()
        for up, start in ((True, table(HAND, RAISED)), (False, table(HAND, ()))):
            for dy in (*range(-34, -10), *range(11, 34)):
                if 731 < (742 if up else 809)+dy < 753 or 798 < (742 if up else 809)+dy < 820:
                    continue
                frame = move(start, 3, dy, up=up)
                self.rejected(frame, 3, None)
                seen.add(recog.unread_reason(frame))
                # 移动中的牌顶再接一块亮底，同样不能当作停稳。
                top = (742 if up else 809)+dy
                if top > 731:
                    self.rejected(bright(frame, 3, 727, rest=top), 3, None)
                    seen.add(recog.unread_reason(bright(frame, 3, 727, rest=top)))
        self.assertLessEqual({'第 4 张：牌顶偏离，牌角也不在停稳位置', '第 4 张：牌顶与牌角位置不一致'}, seen)

    def test_small_drift_beyond_the_corner_limit(self):
        for dy, ok in ((-4, True), (4, True), (-6, False), (6, False), (9, False)):
            frame = move(table(HAND, RAISED), 3, dy, up=True)
            frame = bright(frame, 3, 725, rest=742+dy)
            self.assertEqual(read(frame) is not None, ok, dy)
            if not ok:
                self.rejected(frame, 3, '牌顶偏离，牌角也不在停稳位置')

    def test_ordinary_card_within_the_old_tolerance_is_still_read(self):
        # 牌顶在原 10 像素容差内时，牌角核对不能让原来读得出的牌停手。
        checked = set()
        for up, dy, slot in product((True, False), (-10, -9, -8, 8, 9, 10), (0, 3, 7)):
            frame = move(table(HAND, (slot,) if up else ()), slot, dy, up=up)
            with patch.object(recog, 'CORNER_LIMIT', 99):
                before = read(frame)
            self.assertEqual(read(frame), before, (up, dy, slot))
            if before:
                checked.add((up, dy))
        # 落下的牌再低 8 像素以上时，原来的牌角核对本就读不出。
        self.assertLessEqual({(True, dy) for dy in (-10, -9, -8, 8, 9, 10)} | {(False, dy) for dy in (-10, -9, -8)}, checked)

    def test_each_evidence_is_required(self):
        base = bright(table(HAND, RAISED), 3, 729)
        x = recog._slot_x(8, 3)
        def change(*area, value):
            frame = base.copy()
            frame[area] = value
            return frame
        self.rejected(change(slice(955, 963), slice(x+25, x+40), value=240), 3, '牌顶偏离，牌底位置不明')
        self.rejected(change(slice(955, 963), slice(x+25, x+32), value=240), 3, '牌顶偏离，牌底位置不明')
        self.rejected(change(slice(907, 970), slice(x-16, x+79), value=240), 3, '牌顶偏离，牌底对应的位置没有牌角')
        self.rejected(change(slice(746, 784), slice(x-20, x+20), value=240), 3, '牌顶偏离，牌底对应的位置没有牌角')
        # 亮底又高又宽时，从检测到的牌顶起算仍够白；从停稳位置起算牌身已缺了一半。
        frame = table(HAND, RAISED)
        frame[720:742, x-16:x+79] = 245
        self.assertEqual(read(frame), (HAND, RAISED))
        frame[814:893, x-16:x+79] = 120
        self.rejected(frame, 3, '牌顶偏离，牌头或牌身不完整')
        # 牌身大体完整、牌角清楚，只有牌头右侧被遮。
        frame = table(HAND, RAISED)
        frame[720:742, x-16:x+79] = 245
        frame[760:784, x+20:x+79] = 60
        self.rejected(frame, 3, '牌顶偏离，牌头或牌身不完整')
        frame = base.copy()
        area = frame[742:907, x-16:x+79]
        area[:] = (area*.88).astype(np.uint8)       # 半透明重影：整张变暗
        self.rejected(frame, 3, None)
        # 牌头被遮，检测到的牌顶偏低：不是亮底造成的，不补救。
        frame = table(HAND, ())
        frame[809:822, x-16:x+79] = 0
        self.rejected(frame, 3, None)

    def test_other_height_corner_and_blank_card_shape_stay_rejected(self):
        frame = bright(table(HAND, RAISED), 3, 729)
        lower = table(HAND, ())
        x = recog._slot_x(8, 3)
        frame[812:844, x-17:x+17] = lower[812:844, x-17:x+17]
        self.assertIsNone(read(frame))
        # 上方亮块恰好与抬起的牌同高、同宽：牌顶说抬起，牌角说落下，冲突。
        frame = table(HAND, ())
        frame[742:809, x-16:x+79] = 240
        self.assertIsNone(read(frame))

    def test_limits_are_pinned(self):
        frame = bright(table(HAND, RAISED), 3, 729)
        x, templates = recog._slot_x(8, 3), recog._templates()
        for corner, ok in (((0, 4, 50, 245), True), ((0, 5, 50, 245), False), ((0, -5, 50, 245), False),
                           ((0, 0, 90, 245), True), ((0, 0, 91, 245), False),
                           ((0, 0, 50, 225), True), ((0, 0, 50, 224), False)):
            with self.subTest(corner=corner), patch.object(recog, '_corner', new=lambda *a: corner):
                self.assertEqual(recog._rest_state(frame, x, 729, templates)[0] is True, ok)
        self.assertEqual(recog._rest_state(frame, x, 770, templates), (None, '牌顶偏低，与牌底不符'))
        for top, off in ((731, True), (732, False), (752, False), (753, True), (798, True), (799, False), (819, False),
                         (820, True), (None, False)):
            self.assertEqual(recog._top_off(top), off, top)

    def test_changed_order_or_unplanned_raised_card(self):
        frame = bright(table(HAND, RAISED), 3, 729)
        before = _state(HAND, (2, 3, 4), RAISED, (recog.card_center_x(8, 5), 965))
        after = _state(HAND, RAISED, RAISED, (1117, 692))
        self.assertTrue(recog.selection_matches(frame, before, after))
        swapped = HAND[:3]+('tR', 'jY')+HAND[5:]
        self.assertFalse(recog.selection_matches(bright(table(swapped, RAISED), 3, 729), before, after))
        self.assertFalse(recog.selection_matches(bright(table(HAND, RAISED[:-1]), 3, 729), before, after))
        # 抬起的牌不在计划内：先取消，不提交。
        state, _ = step(frame, play(2, 4, 5))
        self.assertEqual(state['click'], (recog.card_center_x(8, 3), 780))


class BrightTable(DuplicateTable):
    """已抬起的牌上方一直有亮色衣物；画面其余部分与原牌桌相同。"""
    slots = (0, 1, 2, 3, 4)

    def hand_scene(self):
        shown = super().hand_scene()
        frame = shown.base
        for i in self.raised:
            if i in self.slots:
                frame = bright(frame, i, 729, seed=i)
        return scene(frame, self.cards, **shown.text)


AFTER = ('5B', '4G', '3Y', '2R', 'aB', '6B', '6G', '2Y')


class LoopTests(unittest.TestCase):
    def both(self, make, **kw):
        runs = []
        for kind in (DuplicateTable, BrightTable):
            t = kind([HAND, AFTER], {HAND: make, AFTER: play(7)}, **kw)
            t.raised = kw.pop('raised', ()) if 'raised' in kw else t.raised
            runs.append((t, t.run()))
        return runs

    def test_select_play_and_discard_match_the_plain_background(self):
        for make, key in ((play(0, 3), PLAY_KEY), (discard(1, 3, 4), DISCARD_KEY)):
            with self.subTest(key=key):
                (plain, one), (glow, two) = self.both(make, max_inputs=len(make[1])+2)
                self.assertEqual(plain.inputs, [*map(select, make[1]), key, select(7)])
                self.assertEqual((glow.inputs, glow.clock.now, glow.receipts, two),
                                 (plain.inputs, plain.clock.now, 1, one))

    def test_deselect_under_a_bright_block(self):
        t = BrightTable([HAND, AFTER], {HAND: play(0), AFTER: play(7)}, max_inputs=2)
        t.raised = (0, 3)
        t.run()
        self.assertEqual(t.inputs, [deselect(3), PLAY_KEY])

    def test_card_still_moving_at_submit_is_not_sent_and_reason_is_given(self):
        for change in (lambda f: move(bright(f, 3, 727, rest=742), 3, 14, up=True),):
            t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=2,
                            fault=lambda t: scene(change(table(HAND, t.raised)), HAND, score='我方1200对方8000')
                            if t.raised else None)
            result = t.run()
            self.assertEqual(t.inputs, [select(3)])
            self.assertRegex(result, r'手牌未读全.*（第 4 张：.+），停止操作')

    def test_bright_discard_button_still_names_the_unread_card(self):
        def both(frame):
            return bleed_to(move(bright(frame, 3, 727), 3, 14, up=True), .70, 3)
        frame = both(table(HAND, RAISED))
        state, _ = step(frame, play(*RAISED))
        self.assertEqual(state['missing'], '手牌')
        self.assertRegex(state['unread'], '^第 4 张：')
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=2,
                        fault=lambda t: scene(both(table(HAND, t.raised)), HAND, score='我方1200对方8000') if t.raised else None)
        result = t.run()
        self.assertEqual(t.inputs, [select(3)])
        self.assertRegex(result, r'（缺少：手牌，第 4 张：.+）')
        # 点击前复核时才读不出：同样写明是哪一张，停止文字仍能归类。
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=2,
                        hover=lambda t, n, shown: scene(both(table(HAND, t.raised)), HAND, **shown.text) if t.raised else None)
        t.redealt = True
        with self.assertRaises(RuntimeError) as caught:
            t.run()
        text = str(caught.exception)
        self.assertRegex(text, r'^红藤等了 1[.]5 秒仍有牌没停稳，未提交（出牌.*：第 4 张：.+）$')
        self.assertIn('第 4 张', failure.known_cause(text).reason)
        self.assertEqual(t.inputs, [select(3)])

    def test_takeover_focus_loss_and_unclear_submit_never_resend(self):
        def takeover(t, n, shown):
            if t.native.point[1] == 692:
                return scene(bright(table(HAND, (3, 5)), 3, 729), HAND, **shown.text)
        def hidden(t, n, shown):
            if t.native.point[1] == 692:
                return scene(move(shown.base, 3, 20, up=True), HAND, **shown.text)
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3, hover=takeover)
        t.redealt = True
        with self.assertRaisesRegex(RuntimeError, '未提交'):
            t.run()
        self.assertEqual(t.inputs, [select(3)])
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3, hover=hidden)
        t.redealt = True
        with self.assertRaisesRegex(RuntimeError, '未提交.*第 4 张'):
            t.run()
        self.assertEqual(t.inputs, [select(3)])

        lost = []
        def blur(h):
            if (getattr(h.native, 'point', None) or (0, 0))[1] == 692 and not lost:
                lost.append(1)
                raise WindowTemporarilyBlocked('游戏不在前台')
        t = BrightTable([HAND, AFTER], {HAND: play(3), AFTER: play(7)}, max_inputs=3)
        t.on_capture = blur
        t.run()
        self.assertEqual((lost, t.submits()), ([1], [PLAY_KEY]))

        # 提交后牌桌一直不变：不补发。
        t = BrightTable([HAND, HAND], {HAND: play(3)}, max_inputs=3)
        result = t.run()
        self.assertEqual((t.inputs, t.receipts), ([select(3), PLAY_KEY], 0))
        self.assertIn('停止', result)


class ReplayTests(unittest.TestCase):
    def test_table_shows_which_slot_and_evidence(self):
        frames = (bright(table(HAND, RAISED), 3, 729), move(table(HAND, RAISED), 3, 14, up=True), table(HAND, RAISED))
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                cv2.imwrite(str(Path(folder, f'private-{i}.png')), frame)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder], features=FEATURES), 0)
        for secret in ('private', folder, *HAND):
            self.assertNotIn(secret, out.getvalue())
        rows = json.loads(out.getvalue())['images']
        fixed = rows[0]['牌位'][3]
        self.assertEqual((fixed['牌顶'], fixed['牌底'], fixed['抬起'], fixed['依据']), (729, '抬起', True, '牌底、牌角和牌身'))
        self.assertEqual((fixed['改前'], fixed['改后']), ('拒绝：牌顶不在抬起或落下的位置', '已读出'))
        self.assertLessEqual(abs(fixed['牌角']['抬起']['纵偏']), 1)
        self.assertEqual((rows[0]['改前']['原因'], rows[0]['改后']['判定']), ('手牌未读全', '牌桌已确认'))
        self.assertEqual({s['依据'] for i, s in enumerate(rows[0]['牌位']) if i != 3}, {'牌顶'})
        self.assertNotIn(rows[1]['牌位'][3]['改后'], ('已读出', '灰纹牌'))
        self.assertEqual((rows[1]['牌位'][3]['依据'], rows[1]['牌位'][3]['抬起']), ('未采用', None))
        self.assertEqual(rows[1]['改后']['原因'], '手牌未读全')
        self.assertEqual(rows[2]['改前'], rows[2]['改后'])


if __name__ == '__main__':
    unittest.main()
