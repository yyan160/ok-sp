"""#193 完整的 10/10 手牌数量、牌位、点选、策略和张数变化。

按实机默认规则测试。画面由清单内的模板拼成（tests.test_vine_discard.table），
run_activity、vine.Player、FrameGate、策略均为真实实现，只有画面来源、文字识别、时钟和输入是替身。
"""
from contextlib import redirect_stderr, redirect_stdout
import io
from itertools import product
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import activities
from src.daily_flow.modules import vine, vine_recog as recog, vine_rules as rules
from src.daily_flow.modules.vine_plan import ES_POLICY, LOCAL_POLICY, POLICIES, Strategy
from src.daily_flow.modules.vine_rules import HAND_COUNTS, HAND_TEXTS, MASKED
from src.daily_flow.vine_engine import es_play
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from src.resolution import normalize_frame
from tests import test_vine_discard as pixel
from tests.test_vine_discard import FEATURES, bleed_to, hit_on, scene, step, table
from tests.test_vine_duplicate import DuplicateTable, discard, play, read
from tests.test_vine_raised import bright, move
from tests.test_vine_receipt import DISCARD_KEY, NOTICE, PLAY_KEY
from tests.test_vine_recog import _state
from tools import offline_replay as replay

TEN = ('aR', 'jG', 'jB', '9Y', '7R', '7G', '5B', '4Y', '3R', '2G')      # 任务卡可见的点数，花色为假设
EIGHT = ('kB', 'qR', 'tG', '8B', '6Y', '6R', '4B', '3G')
NINE = ('kB', 'qR', 'tG', '9R', '8B', '6Y', '6R', '4B', '3G')
ELEVEN = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y', '6R', '5B', '4G')
SLOT_X = recog._slot_x


def shifted(offset=0, stretch=0., cards=TEN, raised=(), count=None):
    """实际牌位与预定位置相差 offset 像素、每格再差 stretch 像素的画面，返回 (画面, 各牌实际位置)。"""
    count = count or len(cards)
    def actual(n, i):
        return round(SLOT_X(count, i) + offset + stretch*i) if n == len(cards) else SLOT_X(n, i)
    with patch.object(recog, '_slot_x', new=actual):
        frame = pixel._table.__wrapped__(tuple(cards), tuple(raised), 4, 3, 'discard')
        xs = [actual(len(cards), i) for i in range(len(cards))]
    return frame, xs


def click_slot(xs, x):
    """点击点落在哪张牌的可见部分（到右邻牌左边为止），以及离两侧的余量。"""
    lefts = [v-16 for v in xs] + [xs[-1]-16+(xs[1]-xs[0])]
    i = next((i for i in range(len(xs)) if lefts[i] <= x < lefts[i+1]), None)
    return i, None if i is None else min(x-lefts[i], lefts[i+1]-x)


class LayoutTests(unittest.TestCase):
    def test_prediction_rule_against_the_known_layouts(self):
        pitch = {n: (SLOT_X(n, n-1)-SLOT_X(n, 0))/(n-1) for n in HAND_COUNTS}
        for n in (8, 9, 11):
            self.assertAlmostEqual(pitch[n]*n, 881, delta=1.5)
        # 只用 8、11 张推 9 张，与已知九张牌位逐格比较。
        rule = (pitch[8]*8 + pitch[11]*11)/2
        errors = [abs(534+rule/9*i - SLOT_X(9, i)) for i in range(9)]
        self.assertLess(max(errors), 2)
        self.assertAlmostEqual(pitch[10], rule/10, delta=.1)
        self.assertEqual([SLOT_X(10, i) for i in (0, 4, 9)], [534, 886, 1327])

    def test_ten_slots_in_order_with_raised_grey_duplicate_and_bright_cards(self):
        for raised in ((), (0,), (4,), (9,), (0, 4, 9), (5, 6, 7, 8, 9)):
            with self.subTest(raised=raised):
                self.assertEqual(read(table(TEN, raised), 10), (TEN, raised))
        twins = TEN[:1]+('jG', 'jG')+TEN[3:]
        self.assertEqual(read(table(twins, (2,)), 10), (twins, (2,)))
        for slot in (0, 4, 9):
            self.assertIsNone(read(bright(table(TEN, (slot,)), slot, 729, count=10), 10))
            self.assertIsNone(read(move(table(TEN, (slot,)), slot, 14, up=True, count=10), 10))
        frame = table(TEN)
        x = SLOT_X(10, 3)
        frame[790:980, x-16:x+72] = 0
        y, u = np.indices((154, 83))
        frame[814:968, x-10:x+72] = (102 + 40*np.sin(u*.35 + 1.5*np.sin(y*.14)))[:, :82, None]
        self.assertEqual(read(frame, 10), (TEN[:3]+(MASKED,)+TEN[4:], ()))
        for size in ((1280, 720), (2560, 1440), (3840, 2160)):
            self.assertEqual(recog._scan(normalize_frame(cv2.resize(table(TEN, (1,)), size)), None, 10), (TEN, (1,)))

    def test_wrong_position_is_refused_or_still_clicks_its_own_card(self):
        accepted, refused = [], []
        for offset, stretch in product(range(-60, 61, 4), (-4., -1.5, 0., 1.5, 4.)):
            frame, xs = shifted(offset, stretch)
            got = read(frame, 10)
            if got is None:
                refused.append((offset, stretch))
                continue
            self.assertEqual(got, (TEN, ()))
            accepted.append((offset, stretch))
            for i in range(10):
                slot, margin = click_slot(xs, recog.card_center_x(10, i))
                self.assertEqual(slot, i, (offset, stretch))
                self.assertGreaterEqual(margin, 15)
        self.assertIn((8, 0.), accepted)
        self.assertIn((24, 0.), refused)
        self.assertTrue(all(abs(o+s*i) <= 20 for o, s in accepted for i in (0, 9)), accepted)
        # 拒绝时写明第几张和偏差，供维护者核对。
        self.assertRegex(recog.unread_reason(shifted(24)[0], 10), r'^第 1 张：.+，最近的牌角横向相差 \+24 像素$')
        self.assertRegex(recog.unread_reason(shifted(0, 4.)[0], 10), r'^第 \d+ 张：.+相差 \+2\d 像素$')
        # 其他张数的停止说明不写偏差。
        frame, _ = shifted(24, cards=NINE)
        self.assertRegex(recog.unread_reason(frame, 9), '^第 1 张：')
        self.assertNotIn('像素', recog.unread_reason(frame, 9))

    def test_other_layouts_never_read_as_ten_and_ten_never_as_others(self):
        for cards in (EIGHT, NINE, ELEVEN):
            self.assertIsNone(read(table(cards), 10))
        for n in (8, 9, 11):
            self.assertIsNone(read(table(TEN), n))

    def test_click_margins_and_bottom_sample(self):
        for n in HAND_COUNTS:
            xs = [SLOT_X(n, i) for i in range(n)]
            for i in range(n):
                slot, margin = click_slot(xs, recog.card_center_x(n, i))
                self.assertEqual(slot, i)
                self.assertGreaterEqual(margin, 25)
                self.assertTrue(activities.point_allowed('vine', 'hand', (recog.card_center_x(n, i), 965)))
            # 牌底取样 x+25～x+54 不被右邻牌盖住。实机右邻牌左边约在下一牌位左侧 20 像素。
            self.assertGreater(min(b-a for a, b in zip(xs, xs[1:]))-20, 54)

    def test_select_and_deselect_first_middle_last(self):
        for i in (0, 4, 9):
            other = (i+1) % 10
            x = recog.card_center_x(10, i)
            before, after = _state(TEN, (), (i,), (x, 965)), _state(TEN, (i,), (i,), (1117, 692))
            self.assertTrue(recog.selection_matches(table(TEN, (i,)), before, after))
            self.assertFalse(recog.selection_matches(table(TEN, (other,)), before, dict(after, selected=(other,))))
            before, after = _state(TEN, (i, other), (other,), (x, 780)), _state(TEN, (other,), (other,), (1117, 692))
            for state in (before, after):
                state['selected'] = tuple(sorted(state['selected']))
            self.assertTrue(recog.selection_matches(table(TEN, (other,)), before, after))
            wrong = dict(before, click=(recog.card_center_x(9, min(i, 8)), 780))
            if wrong['click'] != before['click']:
                self.assertFalse(recog.selection_matches(table(TEN, (other,)), wrong, after))
        # 牌底与抬起状态矛盾时不算点选成功。
        frame = table(TEN, (4,))
        x = SLOT_X(10, 4)
        frame[907:970, x-16:x+72] = 240
        self.assertFalse(recog.selection_matches(frame, _state(TEN, (), (4,), (x+35, 965)),
                                                 _state(TEN, (4,), (4,), (1117, 692))))


class CountTests(unittest.TestCase):
    def test_shared_definition(self):
        self.assertEqual(HAND_TEXTS, {'8/8': 8, '9/9': 9, '10/10': 10, '11/11': 11})
        self.assertIs(recog.HAND_COUNTS, rules.HAND_COUNTS)
        self.assertIs(activities.vine_rules, rules)
        self.assertEqual(rules.LIVE_HAND_COUNTS, tuple(range(1, 12)))

    def test_only_the_whole_text_counts(self):
        state, _ = step(table(TEN), play(4), size='10/10')
        self.assertEqual((state['page'], state['hand_size'], state['cards'], state['click']),
                         ('hand', 10, TEN, (recog.card_center_x(10, 4), 965)))
        for text in ('1/10', '0/10', '7/10', '9/10', '10/11', '11/10', '10/1', '10/', '/10', '110/10', '10/100',
                     '1O/10', '10', '', '7/7', '12/12', '8/8'):
            with self.subTest(text=text):
                self.assertNotIn('click', step(table(TEN), play(4), size=text)[0])

    def test_eight_without_the_template_needs_text_and_layout(self):
        frame = table(EIGHT)
        real = hit_on(frame)
        def hit(name, *a, threshold=.90):
            return None if name == 'vine_size' else real(name, *a, threshold=threshold)
        self.assertEqual(step(frame, play(4))[0]['page'], 'hand')
        self.assertNotIn('click', step(frame, play(4), hit=hit)[0])
        self.assertEqual(step(frame, play(4), size='8/8', hit=hit)[0].get('cards'), EIGHT)

    def test_count_and_layout_must_agree(self):
        for cards, text in ((TEN, '9/9'), (TEN, '11/11'), (NINE, '10/10'), (ELEVEN, '10/10')):
            with self.subTest(cards=len(cards), text=text):
                state, _ = step(table(cards), play(4), size=text)
                self.assertEqual((state['page'], state['reason']), ('unknown', '手牌未读全'))
                self.assertNotIn('click', state)
        # 数量已是 10/10，但最后几张还没到位。
        for missing in (1, 3):
            frame = table(TEN)
            frame[790:980, SLOT_X(10, 10-missing)-16:SLOT_X(10, 9)+90] = 0
            self.assertNotIn('click', step(frame, play(4), size='10/10')[0])

    def test_eight_card_template_edge_does_not_accept_ten(self):
        # 8/8 模板仅达边缘得分而 OCR 没有给出数字时，十张布局不能当作八张。
        frame = table(TEN)
        real = hit_on(frame)
        def hit(name, *a, threshold=.90):
            return (960, 1010) if name == 'vine_size' and threshold <= vine.SIZE_EDGE else real(name, *a, threshold=threshold)
        self.assertNotIn('click', step(frame, play(4), hit=hit)[0])

    def test_eight_card_edge_is_refused_when_ten_also_reads(self):
        frame = table(EIGHT)
        real_hit, real_read = hit_on(frame), vine.read_hand
        def hit(name, *a, threshold=.90):
            if name == 'vine_size':
                return (960, 1010) if threshold <= vine.SIZE_EDGE else None
            return real_hit(name, *a, threshold=threshold)
        self.assertEqual(step(frame, play(4), hit=hit)[0]['page'], 'hand')
        for other in (9, 10, 11):
            def read_both(frame, match, n=8):
                return (TEN[:1]*other, ()) if n == other else real_read(frame, match, n)
            with self.subTest(other=other), patch.object(vine, 'read_hand', new=read_both):
                self.assertEqual(step(frame, play(4), hit=hit)[0]['page'], 'unknown')

    def test_number_cache_keeps_full_counts_except_eight(self):
        frame, box = table(TEN), (897, 979, 1031, 1048)
        for text, kept in (('9/9', True), ('10/10', True), ('11/11', True), ('8/8', False), ('10/11', False), ('', False)):
            with self.subTest(text=text):
                calls = []
                player = vine.Player()
                player._selecting = {'page': 'hand'}
                with patch.object(vine, '_text', new=lambda *a: calls.append(1) or text):
                    self.assertEqual([player._number_text(frame, None, box) for _ in range(3)], [text]*3)
                self.assertEqual(len(calls), 1 if kept else 3)

    def test_bright_discard_button_with_ten_cards(self):
        state, player = step(bleed_to(table(TEN), .70, 3), play(4), size='10/10')
        self.assertEqual((state['page'], state['cards'], player.discard_basis), ('hand', TEN, 'lettering'))


class StrategyTests(unittest.TestCase):
    def test_every_entry_returns_valid_distinct_slots(self):
        twins = TEN[:1]+('jG', 'jG')+TEN[3:]
        grey = (MASKED,)+TEN[1:]
        paths = set()
        with patch.object(es_play, 'N', 32):
            for policy, cards, (plays, discards, needed) in product(
                    POLICIES, (TEN, twins, grey), ((4, 4, 8000), (4, 0, 900), (1, 2, 700), (1, 0, 5000), (3, 3, None))):
                with self.subTest(policy=policy, cards=cards, plays=plays, discards=discards, needed=needed):
                    s = Strategy()
                    s.policy, s.role, s.round, s.target = policy, 1, '2/12', needed
                    action, chosen, kind, points = s.decide(cards, discards, plays, needed, {})
                    paths.add(s.decision_trace['path'])
                    self.assertTrue(1 <= len(chosen) <= 5 and len(set(chosen)) == len(chosen))
                    self.assertTrue(all(0 <= i < 10 and cards[i] != MASKED for i in chosen))
                    self.assertTrue(action == 'play' or discards)
                    if action == 'play':
                        self.assertEqual(rules.score([cards[i] for i in chosen])[0], kind)
        # 十张牌没有单独的退路：E_s 走新策略，有灰纹时按原规则改走经典，读不到比分时走原版。
        self.assertLessEqual({'upstream_es', 'upstream_classic', 'high_target_heuristic', 'legacy_no_score'}, paths)

    def test_last_slot_is_usable(self):
        cards = ('kB', 'qR', 'jG', 'tB', '9Y', '8R', '4B', '3G', '2R', '2G')
        self.assertEqual(rules.choose(('aR', 'qG', 'tB', '9Y', '7G', '6R', '4B', '3Y', '2R', '2G'), 0, 1, 40)[1], (8, 9))
        self.assertEqual(rules.choose(cards, 0, 1)[:3], ('play', (0, 1, 2, 3, 4), '连环'))


class SizedTable(DuplicateTable):
    """手牌张数可变的牌桌替身：数量文字、牌位和点击都按当前张数。"""

    def hand_scene(self):
        shown = super().hand_scene()
        n = len(self.cards)
        if n != 8:
            shown.text['size'] = f'{n}/{n}'
        return shown

    ignored = 0
    PAGES = {'win': ('win_banner', 'win_clue', 'blank'), 'shop': ('shop', 'refresh', 'next'),
             'round': ('start', 'goal', 'blank')}

    def table_scene(self):
        shown = super().table_scene()
        if shown is NOTICE or self.phase not in self.PAGES:
            return shown
        frame = np.zeros((1080, 1920, 3), np.uint8)
        for key in self.PAGES[self.phase]:
            pixel.paste(frame, key)
        return scene(frame, ())

    def click(self, key, point, guard):
        n = len(self.cards)
        if key != 'activity_hand' or point[1] not in (780, 938, 965):
            return super().click(key, point, guard)
        self.hovered = 0
        self.native.point = point
        try:
            if self.before_click:
                self.before_click(self)
            guard()
        finally:
            self.native.point = None
        self.inputs.append((key, point))
        i = next(i for i in range(n) if recog.card_center_x(n, i) == point[0])      # 点在别的牌位即报错
        if self.ignored:
            self.ignored -= 1       # 这次点击没有生效，画面不变
            return
        self.raised = tuple(sorted(set(self.raised) ^ {i}))


def pick(n, i, y=965):
    return ('activity_hand', (recog.card_center_x(n, i), y))


class LoopTests(unittest.TestCase):
    def run_table(self, hands, plan, **kw):
        t = SizedTable(hands, plan, **kw)
        return t, t.run()

    def test_first_middle_last_play_discard_once(self):
        for make, key in ((play(0, 4, 9), PLAY_KEY), (discard(0, 4, 9), DISCARD_KEY)):
            with self.subTest(key=key):
                t, result = self.run_table([TEN, ELEVEN[1:]], {TEN: make, ELEVEN[1:]: play(9)}, max_inputs=5)
                self.assertIn('确认提示', result)
                self.assertEqual(t.inputs, [pick(10, 0), pick(10, 4), pick(10, 9), key, pick(10, 9)])
                self.assertEqual((t.receipts, t.task.vine_hand_count), (1, 10))

    def test_card_click_without_effect_is_retried_on_the_same_card(self):
        for i in (0, 4, 9):
            t = SizedTable([TEN, EIGHT], {TEN: play(i), EIGHT: play(0)}, max_inputs=3)
            t.ignored = 1
            t.run()
            self.assertEqual(t.inputs, [pick(10, i), pick(10, i, 938), PLAY_KEY])

    def test_cancel_first_middle_last(self):
        for i in (0, 4, 9):
            t = SizedTable([TEN, EIGHT], {TEN: play(2), EIGHT: play(0)}, max_inputs=2)
            t.raised = tuple(sorted((2, i)))
            t.run()
            self.assertEqual(t.inputs, [pick(10, i, 780), PLAY_KEY])

    def test_hand_size_changes_between_hands_never_reuse_old_coordinates(self):
        order = [EIGHT, TEN, NINE, TEN, ELEVEN, TEN, EIGHT]
        for make, key in ((play, PLAY_KEY), (discard, DISCARD_KEY)):
            for old, new in zip(order, order[1:]):
                last = len(old)-1
                # 出掉的牌不能还在新手牌里，否则按 #146 继续等待。
                kept = tuple(c for c in new if c != old[last])
                self.assertEqual(len(kept), len(new))
                with self.subTest(sizes=(len(old), len(new)), key=key):
                    t, result = self.run_table([old, new], {old: make(last), new: play(len(new)-1)}, max_inputs=3)
                    self.assertIn('确认提示', result)
                    self.assertEqual(t.inputs, [pick(len(old), last), key, pick(len(new), len(new)-1)])
                    self.assertEqual((t.receipts, t.task.vine_hand_count), (1, len(new)))

    def test_new_round_from_eight_to_ten(self):
        t, result = self.run_table([EIGHT, TEN], {EIGHT: play(0), TEN: play(9)}, gain=9000, max_inputs=6)
        self.assertIn('确认提示', result)
        self.assertEqual([k for k, _ in t.inputs], ['activity_hand', 'activity_hand', 'activity_round_win',
                                                    'activity_shop', 'activity_round', 'activity_hand'])
        self.assertEqual(t.inputs[-1], pick(10, 9))

    def test_dealing_and_count_conflicts_never_click(self):
        def partial(t):         # 先出现数量，牌还没发齐；随后数量与布局矛盾
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame <= 6:
                frame = table(TEN, (), t.plays, t.discards)
                size = '10/10'
                if t.hand_frame <= 3:
                    frame[790:980, SLOT_X(10, 7)-16:1460] = 0
                else:
                    size = '9/9'
                seen.append(len(t.inputs))
                return scene(frame, TEN, size=size, score=f'我方{t.score}对方{t.target}')
        seen = []
        t, result = self.run_table([EIGHT, TEN], {EIGHT: discard(0), TEN: play(9)}, max_inputs=3, fault=partial)
        self.assertIn('确认提示', result)
        self.assertEqual((set(seen), t.inputs), ({2}, [pick(8, 0), DISCARD_KEY, pick(10, 9)]))

    def test_unexpected_layout_stops_with_the_measured_offset(self):
        def off(t):
            frame, _ = shifted(26)
            return scene(frame, TEN, size='10/10', score='我方1200对方8000')
        t, result = self.run_table([TEN], {TEN: play(0)}, fault=off)
        self.assertEqual(t.inputs, [])
        self.assertRegex(result, r'手牌未读全（第 1 张：.+相差 \+26 像素），停止操作')

    def test_takeover_focus_loss_and_f10(self):
        def other(t, n, shown):
            return scene(table(TEN, (3,)), TEN, size='10/10', **{k: v for k, v in shown.text.items() if k != 'size'})
        t = SizedTable([TEN, EIGHT], {TEN: play(9), EIGHT: play(0)}, max_inputs=3, hover=other)
        t.redealt = True
        with self.assertRaisesRegex(RuntimeError, '未提交'):
            t.run()
        self.assertEqual(t.inputs, [])

        lost = []
        def blur(h):
            if getattr(h.native, 'point', None) and not lost:
                lost.append(1)
                raise WindowTemporarilyBlocked('游戏不在前台')
        t = SizedTable([TEN, EIGHT], {TEN: play(9), EIGHT: play(0)}, max_inputs=3)
        t.on_capture = blur
        t.run()
        self.assertEqual((lost, t.inputs), ([1], [pick(10, 9), PLAY_KEY, pick(8, 0)]))

        t = SizedTable([TEN, EIGHT], {TEN: play(9), EIGHT: play(0)}, max_inputs=3)
        def stop(h):
            if h.inputs:
                raise RuntimeError('按下 F10，停止本次前台操作')
        t.before_click = stop
        with self.assertRaisesRegex(RuntimeError, 'F10'):
            t.run()
        self.assertEqual(t.inputs, [pick(10, 9)])


class ReplayTests(unittest.TestCase):
    def report(self, *frames, size=10):
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                cv2.imwrite(str(Path(folder, f'private-{i}.png')), frame)
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(replay.main(['vine-table', folder, '--hand-size', str(size)], features=FEATURES), 0)
        for secret in ('private', folder, *TEN):
            self.assertNotIn(secret, out.getvalue())
        return json.loads(out.getvalue())['images']

    def test_nearest_corner_per_slot(self):
        rows = self.report(table(TEN), shifted(24)[0], shifted(0, 3.)[0])
        self.assertEqual((rows[0]['改前']['原因'], rows[0]['改后']['判定']), ('改前不支持 10 张手牌', '牌桌已确认'))
        self.assertEqual({s['改前'] for s in rows[0]['牌位']}, {'未读（改前不支持 10 张）'})
        self.assertEqual({s['改后'] for s in rows[0]['牌位']}, {'已读出'})
        def drift(row):
            return [s['最近牌角'] and s['最近牌角']['横偏'] for s in row['牌位']]
        self.assertTrue(all(abs(v) <= 1 for v in drift(rows[0])), drift(rows[0]))
        self.assertEqual(rows[1]['改后']['原因'], '手牌未读全')
        self.assertTrue(all(abs(v-24) <= 1 for v in drift(rows[1])), drift(rows[1]))
        self.assertTrue(all(abs(v-3*i) <= 1 for i, v in enumerate(drift(rows[2]))), drift(rows[2]))
        self.assertTrue(all(s['最近牌角']['得分'] >= .8 for r in rows for s in r['牌位']))

    def test_row_positions_do_not_depend_on_the_prediction(self):
        for offset, stretch, raised in ((0, 0., (0, 4)), (30, 0., ()), (88, 0., ()), (-88, 0., ()), (10, 6., (9,))):
            with self.subTest(offset=offset, stretch=stretch):
                frame, xs = shifted(offset, stretch, raised=raised)
                row, = self.report(frame)
                corners = row['牌角位置']
                self.assertEqual(len(corners), 10)
                self.assertTrue(all(abs(c['x']-x) <= 1 for c, x in zip(corners, xs)), (corners, xs))
                self.assertEqual([i for i, c in enumerate(corners) if c['高度'] == '抬起'], list(raised))
                self.assertTrue(abs(row['亮牌行'][0]-(xs[0]-16)) <= 1 and abs(row['亮牌行'][1]-(xs[-1]+78)) <= 1)
        # 整排正好差一张：逐槽只会找到相邻的牌，整排位置仍能看出。
        row, = self.report(shifted(88)[0])
        self.assertTrue(all(abs(s['最近牌角']['横偏']) <= 1 for s in row['牌位'][1:]))
        self.assertGreater(row['牌角位置'][0]['x'] - SLOT_X(10, 0), 80)

    def test_smaller_cards_give_no_corner_but_the_bright_row(self):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        small = cv2.resize(table(TEN)[800:980, 500:1440], None, fx=.7, fy=.7, interpolation=cv2.INTER_AREA)
        frame[809:809+small.shape[0], 600:600+small.shape[1]] = small
        row, = self.report(frame)
        self.assertEqual(row['牌角位置'], [])
        self.assertTrue(600 <= row['亮牌行'][0] < 640 and 1180 < row['亮牌行'][1] <= 1260, row['亮牌行'])
        self.assertEqual([s['最近牌角'] for s in row['牌位']], [None]*10)

    def test_hand_size_mismatch_is_reported(self):
        self.assertEqual(self.report(table(TEN))[0]['提示'], [])
        self.assertEqual(self.report(table(EIGHT), size=8)[0]['提示'], [])
        for cards, size, wanted in ((TEN, 8, '不像 8/8'), (TEN, 9, '找到 10 个牌角'), (TEN, 11, '找到 10 个牌角'),
                                    (EIGHT, 10, '像是 8/8'), (NINE, 10, '找到 9 个牌角')):
            with self.subTest(cards=len(cards), size=size):
                hints = '；'.join(self.report(table(cards), size=size)[0]['提示'])
                self.assertIn(wanted, hints)
                self.assertIn(f'--hand-size {size}', hints)
                if '个牌角' in wanted:
                    self.assertIn('牌的大小与模板不同', hints)
                    self.assertIn('第一个不一定是第 1 张', hints)


if __name__ == '__main__':
    unittest.main()
