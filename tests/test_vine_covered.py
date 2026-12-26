"""#337 相邻几张牌都抬起时，压在上面的牌盖住另一张的牌角，由两处牌角露出的部分读点数。

仅合成测试：抬起的牌按实机尺寸重画（宽 130、高 199，牌距约 110.4），左上、右下两处牌角都用清单内的抬起牌角，
再按给定的上下顺序叠放。issue 的三张停机图和实机录像在本地复跑，这里不能代替。
"""
from itertools import product
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import vine, vine_recog as recog
from src.daily_flow.modules.vine_rules import RANKS
from src.resolution import normalize_frame
from tests.test_vine_discard import hit_on, scene, table, template
from tests.test_vine_duplicate import ELEVEN, NINE, DuplicateTable, play, read
from tests.test_vine_receipt import PLAY_KEY, select
from tests.test_vine_recog import COLORS, _state

RUN = ('kG', 'tY', '8G', '7Y', '6G', '5G', '4G', '2Y')          # 停机图 A 的手牌
FLUSH = ('jG', 'tB', '9G', '8G', '6G', '5G', '4G', '2G')        # 停机图 B、C 的手牌
AFTER = ('5B', '4R', '3Y', '2R', 'aB', '6B', 'jY', '2G')


def left_edge(slot):
    return recog._slot_x(8, slot) + round(.37*slot) - 28


def matcher(frame):
    hit = hit_on(frame)
    return lambda name, *a, **k: hit('vine_'+name, *a, **k)


def stacked(cards, order, base=None):
    """order 里的牌都抬起，按从下往上的顺序叠放。"""
    frame = table(cards, tuple(sorted(order))) if base is None else base.copy()
    for i in order:
        card = np.full((199, 130, 3), 246, np.uint8)
        card[:3] = card[-3:] = card[:, :3] = card[:, -3:] = 212     # 灰边
        card[80:120, 45:85] = COLORS[cards[i][1]]
        glyph = template('s'+cards[i][0])[0]
        card[8:44, 2:39], card[155:191, 91:128] = glyph, glyph[::-1, ::-1]
        frame[738:937, left_edge(i):left_edge(i)+130] = card
    return frame


def squeezed(rank, slot=3):
    """第 slot+1 张是 rank，被两边抬起的牌同时压住。返回 (画面, 手牌, 抬起的牌位)。"""
    others = [r for r in RANKS if r != rank]
    cards = tuple((rank if i == slot else others[(i*5+slot) % 12])+'GYRB'[i % 4] for i in range(8))
    order = [slot, *(i for i in (slot-1, slot+1) if 0 <= i < 8)]
    return stacked(cards, order), cards, tuple(sorted(order))


class CoveredCornerTests(unittest.TestCase):
    def test_reported_hands_are_read_whichever_card_lies_on_top(self):
        for cards, order in ((RUN, (2, 3, 6, 5, 4)),        # 第 5 张在最上面，盖住右边两张的左上角
                             (FLUSH, (0, 2, 4, 3)),         # 第 4 张压住第 5 张
                             (FLUSH, (0, 2, 4, 3, 5))):     # 第 5 张两边都被压住
            with self.subTest(order=order):
                frame, want = stacked(cards, order), (cards, tuple(sorted(order)))
                frames = [frame, cv2.GaussianBlur(frame, (0, 0), 1)] + [        # 停机图 A 的画面稍软，4 才读不出
                    normalize_frame(cv2.resize(frame, size, interpolation=cv2.INTER_AREA))
                    for size in ((1280, 720), (1600, 900), (2560, 1440), (3840, 2160))]
                with patch.object(recog, '_shown_ranks', new=lambda *a: (None, None)):      # 改动前：读不全，停机
                    self.assertIn(None, [read(f) for f in frames])
                for f in frames:
                    self.assertEqual((read(f), recog._scan(f, None, 8)), (want, want))
                self.assertEqual(recog.unread_reason(frame), '')

    def test_every_rank_covered_on_both_sides(self):
        for rank, slot in product(RANKS, (0, 2, 4, 7)):
            with self.subTest(rank=rank, slot=slot+1):
                frame, cards, raised = squeezed(rank, slot)
                self.assertEqual(read(frame), (cards, raised))

    def test_selection_is_confirmed_with_a_covered_card(self):
        before = _state(FLUSH, (0, 2, 3, 4), (0, 2, 3, 4, 5), (recog.card_center_x(8, 5), 965))
        after = _state(FLUSH, (0, 2, 3, 4, 5), (0, 2, 3, 4, 5), (1117, 692))
        self.assertTrue(recog.selection_matches(stacked(FLUSH, (0, 2, 4, 3, 5)), before, after))
        changed = FLUSH[:4]+('8Y',)+FLUSH[5:]       # 被盖住的牌换了一张，不能算同一手
        self.assertFalse(recog.selection_matches(stacked(changed, (0, 2, 4, 3, 5)), before, after))

    def test_a_neighbour_covering_more_never_makes_another_rank(self):
        # 邻牌还在移动时会多盖几列：可以读不出，不能读成别的牌。整块读法此时会把 4、9、10 等读成 J。
        whole, x = set(), left_edge(3)
        for rank, more, start in product(RANKS, (3, 5, 7, 11, 15, 19), (20, 110)):
            frame, cards, _ = squeezed(rank)
            start = x + (start if start == 20 else start-more)
            frame[738:937, start:start+more] = 246
            face = recog._read_slot(frame, matcher(frame), 8, 3, 742, recog._templates())[0]
            self.assertIn(face, (None, cards[3]), (rank, more, start))
            whole.add((rank, recog._rank(frame, recog._slot_x(8, 3), 764, recog._templates()['s'])))
        self.assertLessEqual({('4', 'j'), ('9', 'j'), ('t', 'j')}, whole)       # 上面的核对确实碰到了这种情况

    def test_both_corners_must_show_the_same_rank(self):
        frame, _, _ = squeezed('6')
        shown, x, other = recog._templates()['shown'], left_edge(3), template('s8')[0]
        self.assertEqual(recog._shown_ranks(frame, 3, shown), ['6', '6'])
        for rows, columns, part, seen in ((slice(746, 782), slice(x+20, x+39), other[:, 18:], ['8', '6']),
                                          (slice(893, 929), slice(x+91, x+110), other[::-1, ::-1][:, :19], ['6', '8'])):
            mixed = frame.copy()
            mixed[rows, columns] = part         # 只换这一处露出来的部分
            self.assertEqual(recog._shown_ranks(mixed, 3, shown), seen)
            self.assertIsNone(read(mixed))
        self.assertEqual(recog.unread_reason(mixed), '第 4 张：点数或花色未读出')
        # 左上角整块读得清楚，右下角却是别的点数：也不采用。
        mixed = table(FLUSH, ())
        mixed = stacked(FLUSH, (3,), mixed)
        self.assertEqual(read(mixed), (FLUSH, (3,)))
        mixed[893:929, x+91:x+128] = template('s6')[0][::-1, ::-1]
        self.assertIsNone(read(mixed))
        self.assertEqual(recog.unread_reason(mixed), '第 4 张：牌角两种读法不一致')

    def test_a_whole_template_hit_on_another_rank_is_a_conflict(self):
        frame, _, _ = squeezed('6')
        real, box = matcher(frame), recog._slot_x(8, 3)-33
        def hit(name, x, *a, **k):
            return (0, 0) if (name, x) == ('sj', box) else real(name, x, *a, **k)
        self.assertIsNone(recog.read_hand(frame, hit))
        self.assertEqual(recog.unread_reason(frame, 8, hit), '第 4 张：牌角两种读法不一致')

    def test_the_same_face_twice_with_one_covered(self):
        cards = ('6G', 'tB', '9G', '8G', '6G', '5G', '4G', '2G')
        frame = stacked(cards, (0, 2, 4, 3, 5))
        self.assertEqual(read(frame), (cards, (0, 2, 3, 4, 5)))
        # 被盖住的那张牌角明暗不对，像移动中的重影：照旧拒绝。
        area = frame[742:784, left_edge(4)+20:left_edge(4)+45]
        area[:] = (area*.84).astype(np.uint8)
        self.assertIsNone(read(frame))
        self.assertEqual(recog.unread_reason(frame), '第 5 张：与第 1 槽牌角明暗不一致')

    def test_only_raised_cards_in_a_hand_of_eight_are_checked_this_way(self):
        with patch.object(recog, '_shown_ranks', new=lambda *a: self.fail('只用于八张牌里抬起的牌')):
            self.assertEqual(read(table(RUN)), (RUN, ()))
            for cards in (NINE, ELEVEN):
                for raised in ((), (0, 3), (1, 2, 4)):
                    self.assertEqual(read(table(cards, raised), len(cards)), (cards, raised))


class LoosenedRereadTests(unittest.TestCase):
    """不是 1080p 的窗口里模板会缩放着比，3 的牌角上 J 有 .80：原阈值 .825 分得开，重新识别放宽以后两个都够分。"""
    CARDS = ('kB', '6G', '4Y', '4B', '4G', '3B', '3G', '2B')        # 实机停下时的手牌

    def reader(self, frame, loosened, *, before=False, faint=None):
        real = matcher(frame)
        threes = {recog._slot_x(8, i)-33 for i, card in enumerate(self.CARDS) if card[0] == '3'}

        def hit(name, x, *a, threshold, strict=False, **k):
            if not strict:
                threshold = max(.785, threshold - .015*loosened)
            if name[1:] == 'j' and x in threes:
                return (0, 0) if threshold <= .80 else None
            if faint == (name, x) and threshold > .81:
                return None
            return real(name, x, *a, threshold=threshold, **k)
        if not before:
            hit.read_relax = bool(loosened)
        return hit

    def test_a_clear_three_is_still_read_when_rereading(self):
        for raised in ((), (2, 3, 4, 5), (5, 6)):
            frame = table(self.CARDS, raised)
            for loosened in range(4):
                with self.subTest(raised=raised, loosened=loosened):
                    self.assertEqual(recog.read_hand(frame, self.reader(frame, loosened)), (self.CARDS, raised))
            self.assertIsNone(recog.read_hand(frame, self.reader(frame, 2, before=True)))      # 改动前每次重读都读不全

    def test_loosening_still_reads_what_the_original_threshold_cannot(self):
        frame = table(self.CARDS, (2,))
        faint = 's4', recog._slot_x(8, 2)-33
        self.assertIsNone(recog.read_hand(frame, self.reader(frame, 0, faint=faint)))
        self.assertEqual(recog.read_hand(frame, self.reader(frame, 1, faint=faint)), (self.CARDS, (2,)))

    def test_player_loosens_ranks_only_when_not_asked_to_be_strict(self):
        asked, shape = [], type('Frame', (), {'shape': (1080, 1920, 3)})()

        def hit(name, *_box, threshold=.9):
            asked.append((name, round(threshold, 3)))
            return (1, 1) if name in ('vine_size', 'vine_order', 'vine_discard') else None

        def look(_frame, match, *_):
            asked.clear()
            match('s3', 0, 0, 1, 1, threshold=.825, strict=True)
            match('s3', 0, 0, 1, 1, threshold=.825)
            seen.append((match.read_relax, [value for _, value in asked]))
        for loosened, want in ((0, (False, [.825, .825])), (2, (True, [.825, .795]))):
            seen, player = [], vine.Player()
            player.read_pass = loosened
            with patch.object(vine, 'read_hand', side_effect=look), patch.object(vine, 'unread_reason', return_value=''):
                player.step(shape, None, hit)
            self.assertEqual(seen, [want])


class StackedTable(DuplicateTable):
    """抬起的牌以第 4 张为最高，向两边依次压在下面。"""

    def hand_scene(self):
        shown = super().hand_scene()
        order = sorted(self.raised, key=lambda i: -abs(i-3))
        return scene(stacked(self.cards, order, shown.base), self.cards, **shown.text)


class LoopTests(unittest.TestCase):
    def test_five_neighbours_are_selected_and_played_once(self):
        t = StackedTable([FLUSH, AFTER], {FLUSH: play(2, 3, 4, 5, 6), AFTER: play(7)}, max_inputs=7)
        t.run()
        self.assertEqual(t.inputs, [*map(select, (2, 3, 4, 5, 6)), PLAY_KEY, select(7)])
        self.assertEqual(t.receipts, 1)


if __name__ == '__main__':
    unittest.main()
