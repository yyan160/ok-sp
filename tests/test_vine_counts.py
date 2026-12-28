"""2560×1440 窗口里「8/8」只到边缘分时，弃牌按钮被背景盖住也要读得出次数。

「8/8」的三个字在这种窗口里各偏约一个像素，缩回 1080p 后整块模板只有 .80，此前这时不用弃牌按钮的局部复核
（#187）和次数的文字兜底（#332）。仅合成测试：牌桌同 tests.test_vine_discard，「8/8」按偏一个像素重画，
文字识别是替身。现场截图和实机录像在本地复跑，这里不能代替。
"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.failure import known_cause
from src.daily_flow.modules import vine
from src.resolution import normalize_frame
from tests import test_vine_redeal as redeal
from tests.test_vine_discard import bleed, bleed_to, cloth, hit_on, scene, table, template, template_score
from tests.test_vine_duplicate import NINE, DuplicateTable, discard, play
from tests.test_vine_receipt import DISCARD_KEY, H0, H1, H2, PLAY_KEY, select

SIZE, DISCARD, PLAY = (897, 979, 1031, 1048), (570, 653, 760, 725), (1120, 653, 1310, 725)
RAISED = (1, 2, 3, 6, 7)
SIZES = (1280, 720), (2560, 1440), (3840, 2160)


def score(frame, key, x, y, r, b):
    return float(cv2.matchTemplate(frame[y:b, x:r, :3], template(key)[0], cv2.TM_CCOEFF_NORMED).max())


def shifted(frame):
    """斜杠和右边的 8 上移一个像素，右边的 8 再右移一个像素。"""
    out, (mark, x, y) = frame.copy(), template('size')
    for left, right, dx in ((27, 35, 0), (35, 47, 1)):
        out[y:y+33, x+left+dx:x+right+dx] = mark[1:, left:right]
    return out


def glove(frame):
    """暗着的弃牌按钮透出一道亮边，正好在次数后面；「弃牌」两字没有盖到。"""
    out = frame.copy()
    y, x = np.indices((72, 40))
    out[653:725, 700:740] = np.clip(out[653:725, 700:740] + 70*np.exp(-((x-y*.4)/7.)**2)[..., None], 0, 255)
    return out


def look(frame, choice=play(*RAISED), *, size='8/8', known=None, hit=None, score='我方1200对方8000', **labels):
    """单帧判定。known：此前由整块模板确认的弃牌次数；labels：两个按钮上整句读出的文字。"""
    player = vine.Player()
    player.strategy.decide = lambda *args: choice
    if known is not None:
        player._key = None, known
    texts = {SIZE: size, DISCARD: labels.get('discard', ''), PLAY: labels.get('play', '')}
    with patch.object(vine, '_text', new=lambda f, task, box: score if box[0] == 1496 else texts.get(box, '')):
        return player.step(frame, NS(ocr=lambda **kw: []), hit or hit_on(frame)), player


class SizeMarkTests(unittest.TestCase):
    def setUp(self):
        self.zero = glove(shifted(table(raised=RAISED, plays=2, discards=0)))      # 选第 8 张后停下的样子：0 被盖住
        self.button = shifted(bleed_to(table(), .66, 1))                           # 弃牌后停下的样子：整个弃牌按钮被盖住

    def test_the_drawn_tables_match_the_report(self):
        for frame in (self.zero, self.button):
            self.assertTrue(vine.SIZE_EDGE < score(frame, 'size', *SIZE) < .83)
        self.assertLess(score(self.zero, 'd0', 693, 657, 734, 726), .78)
        self.assertGreater(score(self.zero, 'discard', 623, 653, 719, 725), .81)

    def test_covered_zero_is_read_by_its_label(self):
        for frame in [self.zero] + [normalize_frame(cv2.resize(self.zero, size)) for size in SIZES]:
            state, _ = look(frame, discard='弃牌(0)')
            self.assertEqual((state['page'], state.get('plays'), state.get('discards'), state.get('click')),
                             ('hand', 2, 0, (1117, 692)))

    def test_covered_button_is_read_by_its_strokes(self):
        for frame in [self.button] + [normalize_frame(cv2.resize(self.button, size)) for size in SIZES]:
            state, player = look(frame, play(1), known=3)
            self.assertEqual((state['page'], state.get('plays'), state.get('discards'), player.discard_basis),
                             ('hand', 4, 3, 'lettering'))

    def test_without_the_text_the_size_stays_an_edge_reading(self):
        for text in ('', 'B/B'):
            state, _ = look(self.zero, size=text, discard='弃牌(0)')
            self.assertEqual(state, {'page': 'unknown', 'reason': vine.COUNTER_REASON})
            self.assertEqual(look(self.button, size=text, known=3)[0], {'page': 'unknown'})

    def test_another_number_is_refused_but_exact_text_can_confirm_a_faint_mark(self):
        plain = shifted(table(raised=RAISED))
        self.assertEqual(look(plain)[0]['page'], 'hand')
        for text in ('7/8', '6/8', '0/8', '8/9', '9/9', '88', '8／8', '18/8'):
            with self.subTest(text=text):
                self.assertNotIn('click', look(plain, size=text)[0])
        faint = plain.copy()
        faint[992:1026, 929:989] = cv2.GaussianBlur(faint[992:1026, 929:989], (0, 0), 2)
        self.assertLess(score(faint, 'size', *SIZE), vine.SIZE_EDGE)
        self.assertEqual(look(faint)[0]['page'], 'hand')

    def test_the_eight_cards_must_all_be_read(self):
        flying = shifted(table(H1))
        flying[790:980, 1300:1420] = 0          # 最后一张还没到位
        state, _ = look(flying)
        self.assertEqual((state['page'], state['reason']), ('unknown', '手牌未读全'))
        nine = table(NINE)
        nine[992:1026, 929:989] = shifted(table())[992:1026, 929:989]
        self.assertNotIn('click', look(nine)[0])


class SmallTableTests(unittest.TestCase):
    def test_only_eight_slots_may_read(self):
        frame = table()
        frame[979:1048, 897:1031] = 0
        self.assertEqual(look(frame)[0].get('cards'), H1)
        read = vine.read_hand
        for other in (9, 10, 11):
            def both(frame, hit, count=8):
                return (H1, ()) if count == other else read(frame, hit, count)
            with self.subTest(other=other), patch.object(vine, 'read_hand', new=both):
                self.assertEqual(look(frame)[0], {'page': 'unknown', 'reason': '手牌数量未读出'})
        self.assertNotIn('click', look(table(NINE))[0])
        frame[790:979, 1300:1420] = 0
        self.assertEqual(look(frame)[0].get('reason'), '手牌未读全')

    def test_reread_keeps_normal_rank_limits(self):
        frame = table()
        frame[979:1048, 897:1031] = 0
        real = hit_on(frame)
        def hit(name, *args, threshold=.90):
            if name == 'vine_rj' and threshold > .81:
                return None
            return real(name, *args, threshold=threshold)
        player = vine.Player()
        player.read_pass = 3
        with patch.object(vine, '_text', new=lambda f, t, box: '8/8' if box == SIZE else ''):
            self.assertEqual(player.step(frame, None, hit).get('reason'), '手牌未读全')

    def test_count_must_be_exact(self):
        frame = table()
        frame[979:1048, 897:1031] = 0
        for size in ('', 'B/B', '7/8', '8／8', '88', '18/8', '8/8张'):
            with self.subTest(size=size):
                self.assertEqual(look(frame, size=size)[0], {'page': 'unknown', 'reason': '手牌数量未读出'})
        self.assertNotIn('click', look(frame, size='9/9')[0])

    def test_stop_explains_the_missing_count(self):
        frame = table()
        frame[979:1048, 897:1031] = 0
        t = DuplicateTable([H1], {H1: play(0)}, fault=lambda t: scene(frame))
        result = t.run()
        self.assertEqual(t.inputs, [])
        self.assertIn('手牌数量未读出', result)
        self.assertEqual(known_cause(result).reason, '重新识别后仍不清楚：手牌数量未读出')

    def small(self, raised, size):
        frame = table(raised=raised, discards=4)
        frame[979:1048, 897:1031] = 0
        return normalize_frame(cv2.resize(frame, size))

    def missed(self, frame, *extra):
        # 模拟小窗整块字样和次数模板都未过线，括号内仍用画面实读。
        real = hit_on(frame)
        def hit(name, *args, **kw):
            key = name.removeprefix('vine_')
            if key in extra:
                return (1, 1)
            if key not in ('play', 'play_off', 'discard', 'a4', 'p4', 'd4'):
                return real(name, *args, **kw)
        return hit

    def test_buttons_need_the_labels_and_matching_digits(self):
        for size in ((1280, 720), (1360, 765)):
            for raised in ((), (0,)):
                with self.subTest(size=size, raised=raised):
                    frame = self.small(raised, size)
                    hit = self.missed(frame)
                    state, _ = look(frame, hit=hit, discard='弃牌(4)', play='出牌(4)')
                    self.assertEqual((state['page'], state.get('selected'), state.get('discards'), state.get('plays')),
                                     ('hand', raised, 4, 4))
                    for d, p in (('弃牌(3)', '出牌(4)'), ('弃牌(4)', '出牌(2)'), ('', '出牌(4)'), ('弃牌(4)', '')):
                        self.assertNotIn('click', look(frame, hit=hit, discard=d, play=p)[0])
                    frame[675:705, 1101:1141] = 27 if raised else 220
                    self.assertNotIn('click', look(frame, hit=hit, discard='弃牌(4)', play='出牌(4)')[0])

    def test_clear_count_but_both_buttons_missed(self):
        frame = table(raised=(0,), discards=4)
        hit = self.missed(frame)
        labels = dict(discard='弃牌(4)', play='出牌(4)')
        self.assertEqual(look(frame, hit=hit, **labels)[0]['page'], 'hand')
        state, _ = look(frame, discard(0), hit=hit, **labels)
        self.assertEqual(state.get('missing'), '弃牌按钮整块模板')
        self.assertNotIn('click', state)

    def test_conflicting_templates_or_missing_digit_stop(self):
        frame = self.small((0,), (1360, 765))
        labels = dict(discard='弃牌(4)', play='出牌(4)')
        self.assertEqual(look(frame, hit=self.missed(frame, 'discard'), **labels)[0]['page'], 'hand')
        for hits in (('d3', 'd4'), ('a3', 'a4'), ('discard', 'a3', 'a4'), ('play_off',)):
            with self.subTest(hits=hits):
                self.assertNotIn('click', look(frame, hit=self.missed(frame, *hits), **labels)[0])
        frame[675:710, 1236:1265] = 220
        self.assertNotIn('click', look(frame, hit=self.missed(frame), **labels)[0])


class ShiftedTable(DuplicateTable):
    """「8/8」一直偏一个像素；glow 从第一手起就盖着弃牌按钮。"""

    def __init__(self, *args, discards=4, **kw):
        super().__init__(*args, **kw)
        self.discards, self.redealt = discards, True
        self.task.ocr = lambda **kw: []

    def hand_scene(self):
        shown = super().hand_scene()
        return scene(shifted(shown.base), self.cards, size='8/8', **shown.text)

    def run(self):
        plain = redeal.text_of

        def text_of(scene_of):
            read = plain(scene_of)
            return lambda frame, task, box: f'弃牌({self.discards})' if box == DISCARD else read(frame, task, box)
        with patch.object(redeal, 'text_of', new=text_of):
            return super().run()


class LoopTests(unittest.TestCase):
    def test_hands_without_discards_are_played_to_the_end(self):
        t = ShiftedTable([H0, H1, H2], {H0: play(0, 1, 2), H1: play(0), H2: play(1)}, discards=0, glow=glove, max_inputs=7)
        self.assertIn('确认提示', t.run())
        self.assertEqual(t.inputs, [select(0), select(1), select(2), PLAY_KEY, select(0), PLAY_KEY, select(1)])
        self.assertEqual(t.rereads_seen(), 0)

    def test_the_new_hand_is_taken_with_the_button_covered(self):
        light = cloth(1)
        strength = next(s for s in np.arange(.05, 1, .01) if template_score(bleed(table(), light, s)) < .672)
        t = ShiftedTable([H0, H1], {H0: discard(0, 1, 2), H1: play(4)}, glow=lambda f: bleed(f, light, strength), max_inputs=6)
        self.assertIn('确认提示', t.run())
        self.assertEqual(t.inputs, [select(0), select(1), select(2), DISCARD_KEY, select(4), PLAY_KEY])


if __name__ == '__main__':
    unittest.main()
