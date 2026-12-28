"""#187 弃牌后点选新牌时，「弃牌」按钮受亮底干扰的局部复核。

仅合成测试：画面由清单内的牌角、按钮、次数模板按原坐标拼成，再按半透明叠加的方式把一块带褶皱和金线的
亮布料透进「弃牌」按钮，调到维护者报告的得分（.6649、.6702、.6715）。模板匹配与 OK FeatureSet 使用同一
cv2 算法，直接对像素计算，不按场景返回预设得分。run_activity、vine.Player、FrameGate 均为真实实现，
只有画面来源、文字识别、时钟和输入是替身。三张停机原图由维护者本地复跑，这里不能代替。
"""
from contextlib import redirect_stderr, redirect_stdout
from functools import lru_cache
import io
from itertools import product
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from src.daily_flow.modules import vine, vine_recog as recog
from src.daily_flow.template_match import Feature, unique_hit
from src.daily_flow.window_retry import WindowTemporarilyBlocked
from src.resolution import normalize_frame
from tests.test_vine_recog import COLORS
from tests.test_vine_receipt import DISCARD3, DISCARD_KEY, H0, H1, H2, NOTICE, PLAY_KEY, Table, select
from tools import offline_replay as replay

ASSETS = Path(__file__).resolve().parents[1] / 'assets' / 'templates'
REPORTED = ((.6649, 1, 3), (.6702, 0, 1), (.6715, 0, 8))   # 报告得分、拒绝点选的牌位、合成布料的种子
BUTTON = (623, 653, 719, 725)
NINE = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y', '6R')
ELEVEN = NINE + ('5B', '4G')
PLAY2 = ('play', (0, 1), '成对', 60)


@lru_cache(maxsize=None)
def template(key):
    path, = ASSETS.glob(f'sp_auto_vine_{key}_1920x1080_*.png')
    x, y = path.stem.split('_')[-2:]
    return cv2.imread(str(path))[:, :, :3], int(x), int(y)


class PixelFeatures:
    """OK FeatureSet 替身：与 find_one_feature 相同的 TM_CCOEFF_NORMED，按像素给分。"""

    def __init__(self):
        self.feature_dict = {'sp_auto_vine_'+k.removeprefix('vine_'): NS(mat=template(k.removeprefix('vine_'))[0])
                             for k in vine.NEEDS}
        self.feature_dict |= {'sp_auto_vine_'+k: NS(mat=template(k)[0])
                              for k in ('p1_clear', 'summary_score', 'summary_type', 'summary_blank')}

    def check_size(self, frame):
        return True

    def feature_exists(self, name):
        return name in self.feature_dict

    def find_feature(self, frame, name, threshold=0, x=0, y=0, to_x=1, to_y=1, limit=2, **kw):
        left, top = round(x*1920), round(y*1080)
        mat = self.feature_dict[name].mat
        scores = cv2.matchTemplate(frame[top:round(to_y*1080), left:round(to_x*1920), :3], mat, cv2.TM_CCOEFF_NORMED)
        np.nan_to_num(scores, copy=False, nan=0, posinf=0, neginf=0)
        found = []
        h, w = mat.shape[:2]
        for _ in range(limit):
            _, best, _, (i, j) = cv2.minMaxLoc(scores)
            if best < threshold:
                break
            cx, cy = left+i+w/2, top+j+h/2
            found.append(NS(x=left+i, y=top+j, width=w, height=h, confidence=best, center=lambda c=(cx, cy): c))
            scores[max(0, j-h+1):j+h, max(0, i-w+1):i+w] = -1
        return found


FEATURES = PixelFeatures()


def hit_on(frame, features=FEATURES):
    def hit(name, x, y, r, b, threshold=.90):
        return unique_hit(frame, features, Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080)), threshold)
    return hit


def template_score(frame):
    x, y, r, b = BUTTON
    return float(cv2.matchTemplate(frame[y:b, x:r, :3], template('discard')[0], cv2.TM_CCOEFF_NORMED).max())


def paste(frame, key, at=None):
    image, x, y = template(key)
    x, y = at or (x, y)
    frame[y:y+image.shape[0], x:x+image.shape[1]] = image


def cloth(seed, width=180, height=72):
    """亮色布料：一条斜边、几道褶皱、一条金线。0～1。"""
    rng = np.random.default_rng(seed)
    y, x = np.indices((height, width)).astype(np.float32)
    angle = rng.uniform(-1, 1)
    away = (x - 63 - 96*rng.uniform(.2, .6))*np.cos(angle) + (y-height/2)*np.sin(angle)
    side = 1/(1+np.exp(-away/1.2))
    folds = .75 + .25*np.sin((x*np.sin(angle)-y*np.cos(angle))/rng.uniform(2.5, 6) + rng.uniform(0, 6))
    return np.clip(side*folds*.85 + .4*np.exp(-((away-8)/1.5)**2), 0, 1)


def bleed(frame, light, strength, *, digits=True):
    """按半透明按钮叠加：底色透过按钮，盖在上面的字透得少一些。默认连次数数字一起盖到，digits=False 止于数字左侧。"""
    out = frame.copy()
    right = 740 if digits else 702
    area = out[653:725, 560:right, :3].astype(np.float32)
    ink = np.clip((area.mean(axis=2)-28)/88, 0, 1)
    glow = strength*255*light[:, :right-560]*(1-.39*ink)
    out[653:725, 560:right, :3] = np.clip(area + glow[..., None], 0, 255).round()
    return out


def bleed_to(frame, score, seed, **kw):
    """调整透光强度，使整块模板得分等于 score（误差 .002 内）。"""
    light, low, high = cloth(seed), 0., 1.
    for _ in range(30):
        middle = (low+high)/2
        low, high = (middle, high) if template_score(bleed(frame, light, middle, **kw)) > score else (low, middle)
    out = bleed(frame, light, high, **kw)
    assert abs(template_score(out)-score) < .002, (seed, template_score(out))
    return out


@lru_cache(maxsize=16)
def _table(cards, raised, plays, discards, button):
    frame = np.zeros((1080, 1920, 3), np.uint8)
    for i, card in enumerate(cards):
        x, up = recog._slot_x(len(cards), i), i in raised
        top = 742 if up else 809
        right = x+79 if len(cards) != 11 or i == 10 else x+64
        frame[top:top+165, x-16:right] = 240
        frame[top+70:top+110, x+26:x+62] = COLORS[card[1]]
        glyph = template(('s' if up else 'r')+card[0])[0]
        h, w = glyph.shape[:2]
        y = (764 if up else 827)-h//2
        frame[y:y+h, x-w//2:x-w//2+w] = glyph
    frame[653:725, 560:740] = frame[653:725, 1090:1280] = 27
    paste(frame, 'order')
    if len(cards) == 8:
        paste(frame, 'size')
    if button:
        paste(frame, button, template('discard')[1:])
        if raised:      # 选牌后按钮点亮：字变白
            x, y = template('discard')[1:]
            area = frame[y:y+35, x:x+52].astype(np.float32)
            frame[y:y+35, x:x+52] = np.clip((area-28)/88*225+27, 0, 255)
    paste(frame, f'd{discards}')
    if raised and discards in (1, 3, 4):        # 次数同样变白（清单内的 2 就是白字版本，0 是红字）
        x, y = template('d3')[1:]
        area = frame[y:y+27, x:x+20].astype(np.float32)
        frame[y:y+27, x:x+20] = np.clip((area-28)/88*225+27, 0, 255)
    if raised:
        frame[653:725, 1090:1280] = template('play')[0][2, 2]
        paste(frame, 'play')
    else:
        paste(frame, 'play_off')
    paste(frame, ('a' if raised else 'p')+str(plays))
    return frame


def table(cards=H1, raised=(), plays=4, discards=3, button='discard'):
    return _table(tuple(cards), tuple(raised), plays, discards, button).copy()


def step(frame, choice=DISCARD3, *, known=3, size='', score='我方1200对方8000', hit=None):
    """单帧判定。known：此前已在深底上由整块模板确认的弃牌次数，None 表示没有确认过。"""
    player = vine.Player()
    player.strategy.decide = lambda *args: choice
    if known is not None:
        before = table(discards=known)
        with patch.object(vine, '_text', new=lambda frame, task, box: ''):
            assert player.step(before, NS(), hit_on(before))['discards'] == known

    def text(frame, task, box):
        return size if box[:2] == (897, 979) else score if box[0] == 1496 else ''
    with patch.object(vine, '_text', new=text):
        return player.step(frame, NS(ocr=lambda *a, **k: []), hit or hit_on(frame)), player


class ReportedFrameTests(unittest.TestCase):
    def test_three_reported_scores_were_reasonless_unknown_and_are_now_read(self):
        for (score, slot, seed), digits in product(REPORTED, (True, False)):
            with self.subTest(score=score, digits=digits):
                frame = bleed_to(table(), score, seed, digits=digits)
                hit = hit_on(frame)
                # 与报告一致：整块「弃牌」低于 .81，手牌数、点数、未激活出牌按钮都达到阈值。
                self.assertIsNone(hit('vine_discard', *BUTTON, threshold=.81))
                self.assertTrue(hit('vine_size', 897, 979, 1031, 1048, threshold=.83))
                self.assertTrue(hit('vine_play_off', 1164, 657, 1255, 726, threshold=.81))
                self.assertEqual(recog.read_hand(frame, lambda n, *a, **k: hit('vine_'+n, *a, **k)), (H1, ()))
                choice = ('discard', (slot, 4, 5), '弃牌', 0)
                with patch.object(recog, 'DISCARD_EDGE', 2):    # 关闭局部复核，即改动前的规则
                    old, player = step(frame, choice)
                self.assertEqual(old['page'], 'unknown')
                self.assertNotIn('reason', old)
                self.assertIsNone(player.discard_basis)
                state, player = step(frame, choice)
                self.assertEqual((state['page'], state['label']), ('hand', f'选择第{slot+1}张'))
                self.assertEqual(state['click'], (recog.card_center_x(8, slot), 965))
                self.assertEqual((state['cards'], state['plays'], state['discards']), (H1, 4, 3))
                self.assertEqual(player.discard_basis, 'lettering')
                # 与深底同一牌桌的决策逐项相同（审计编号除外）。
                dark, _ = step(table(), choice)
                self.assertEqual({k: v for k, v in state.items() if k != 'audit'},
                                 {k: v for k, v in dark.items() if k != 'audit'})

    def test_dark_background_never_uses_the_local_check(self):
        with patch.object(vine, 'discard_confirmed', new=lambda frame: self.fail('深底不应进入局部复核')):
            for raised in ((), (0,), (0, 1, 2)):
                state, player = step(table(raised=raised))
                self.assertEqual((state['page'], player.discard_basis), ('hand', 'template'))

    def test_hand_sizes_selection_counts_and_capture_sizes(self):
        for cards, size in ((H1, ''), (NINE, '9/9'), (ELEVEN, '11/11')):
            for raised, plays, discards in (((), 4, 3), ((), 1, 1), ((), 3, 0), ((0,), 2, 4), ((0, 1), 4, 2)):
                with self.subTest(n=len(cards), raised=raised, plays=plays, discards=discards):
                    # 选牌后字是白的，要透得更亮才会低于阈值。
                    frame = bleed_to(table(cards, raised, plays, discards), .70, 3)
                    state, player = step(frame, ('play', (0, 1, 2), '散证', 30), size=size, known=discards)
                    self.assertEqual((state.get('page'), state.get('cards'), state.get('selected')),
                                     ('hand', tuple(cards), raised))
                    self.assertEqual((state['plays'], state['discards'], state['hand_size']),
                                     (plays, discards, len(cards)))
                    self.assertEqual(player.discard_basis, 'lettering')
        for size in ((1280, 720), (1600, 900), (2560, 1440), (3840, 2160)):
            with self.subTest(size=size):
                frame = normalize_frame(cv2.resize(bleed_to(table(), .6702, 1), size))
                self.assertLess(template_score(frame), .81)
                self.assertTrue(recog.discard_confirmed(frame))
                self.assertEqual(recog.discard_count(frame), 3)

    def test_covered_digit_is_read_by_strokes_and_never_as_another(self):
        old = new = total = 0
        for seed, n in product(range(16), range(5)):
            frame = bleed_to(table(discards=n), .68, seed)
            hit = hit_on(frame)
            old += vine._discards_left(lambda name, *a, **k: hit('vine_'+name, *a, **{'threshold': k['threshold']})) == n
            read = recog.discard_count(frame)
            self.assertIn(read, (n, None), (seed, n))
            new += read == n
            total += 1
        self.assertLess(old, total*.8)          # 亮底确实盖到了数字
        self.assertGreater(new, total*.9)

    def test_same_font_from_the_play_counter_blur_and_partial_cover(self):
        # 出牌次数是同字体的另一份取样；遮住一部分或模糊后宁可读不出，不能读成别的次数。
        x, y = template('d3')[1:]
        for n in range(1, 5):
            frame = table()
            paste(frame, f'p{n}', (x, y))
            self.assertEqual(recog.discard_count(frame), n)
            for seed in range(4):
                glow = bleed(frame, cloth(seed), .3)
                self.assertIn(recog.discard_count(glow), (n, None))
                soft = glow.copy()
                soft[640:740, 560:760] = cv2.GaussianBlur(glow[640:740, 560:760], (0, 0), 1.2)
                self.assertIn(recog.discard_count(soft), (n, None))
                for cover in (np.s_[y:y+13, x:x+20], np.s_[y+14:y+27, x:x+20], np.s_[y:y+27, x:x+10], np.s_[y:y+27, x+10:x+20]):
                    part = glow.copy()
                    part[cover] = 200
                    self.assertIn(recog.discard_count(part), (n, None), (n, seed, cover))

    def test_thresholds_are_pinned(self):
        frame = table()
        for name, seen, wanted in (
                ('边缘', (.549, 1.), False), ('边缘', (.551, 1.), True),
                ('对比度', (1., .149), False), ('对比度', (1., .151), True)):
            with self.subTest(name, seen=seen), patch.object(recog, 'discard_lettering', new=lambda f: seen):
                self.assertIs(recog.discard_confirmed(frame), wanted)
        for name, seen, wanted in (
                ('下限', (2, .599, .4, 1.), None), ('下限', (2, .601, .4, 1.), 2),
                ('领先', (2, .9, .199, 1.), None), ('领先', (2, .9, .201, 1.), 2), ('对比度', (2, .9, .4, .149), None)):
            with self.subTest(name, seen=seen), patch.object(recog, 'discard_digit', new=lambda f: seen):
                self.assertEqual(recog.discard_count(frame), wanted)

    def test_many_backgrounds_read_the_button_and_never_accept_another_or_none(self):
        for seed in range(20):
            light = cloth(seed)
            plain = bleed_to(table(), .68, seed)
            self.assertTrue(recog.discard_confirmed(plain), seed)
            for button in (None, 'play_off'):
                for strength in (0, .15, .35, .6):
                    frame = bleed(table(button=button), light, strength)
                    edge = recog.discard_lettering(frame)
                    self.assertTrue(edge is None or edge[0] < .5, (seed, button, strength, edge))


class StillUnknownTests(unittest.TestCase):
    """亮底本身可以读出；去掉或替换任何一项证据后都不得给出手牌页。亮底连次数一起盖到。"""
    digits = True

    def setUp(self):
        self.frame = bleed_to(table(), .6702, 1, digits=self.digits)
        self.assertEqual(step(self.frame)[0]['page'], 'hand')

    def rejected(self, frame, missing=None, **kw):
        state, player = step(frame, **kw)
        self.assertNotEqual(state['page'], 'hand')
        self.assertNotIn('click', state)
        self.assertNotIn('reason', state)       # 主循环仍按原来的未知画面等待
        self.assertEqual(state.get('missing'), missing)
        self.assertIsNone(player.discard_basis)
        return state

    def test_each_table_evidence_is_required(self):
        f = self.frame
        def without(x, y, r, b, value=27):
            out = f.copy()
            out[y:b, x:r] = value
            return out
        with self.subTest('排序按钮'):
            self.rejected(without(282, 853, 431, 946, 0))
        with self.subTest('手牌数'):
            self.rejected(without(897, 979, 1031, 1048, 0))
        with self.subTest('手牌数只有边缘得分'):
            def blurred(frame):
                real = hit_on(frame)
                return lambda name, *a, threshold=.90: (
                    None if name == 'vine_size' and threshold > .80 else real(name, *a, threshold=threshold))
            self.rejected(f, hit=blurred(f))
            self.assertEqual(step(table(), hit=blurred(table()))[0]['page'], 'hand')    # 深底仍按原有交叉核对接受
        with self.subTest('规则弹窗'):
            out = f.copy()
            paste(out, 'rule')
            self.rejected(out)
        with self.subTest('出牌按钮'):
            self.rejected(without(1164, 657, 1236, 726), '出牌按钮')
        with self.subTest('出牌次数'):
            self.rejected(without(1236, 657, 1275, 726), '出牌剩余次数')
        with self.subTest('弃牌次数'):
            self.rejected(without(703, 657, 734, 726), '弃牌剩余次数')
        with self.subTest('分数'):
            self.rejected(f, '我方或对方分数', score='')
        with self.subTest('一张牌角'):
            self.rejected(without(530, 812, 562, 843, 240), '手牌')
        with self.subTest('次数冲突'):
            real = hit_on(f)
            self.rejected(f, '弃牌剩余次数', hit=lambda name, *a, **k: (1, 1) if name == 'vine_d1' else real(name, *a, **k))
        with self.subTest('同一目标多个匹配'):
            real = hit_on(f)
            def twice(name, *a, **k):
                if name == 'vine_p4':
                    raise RuntimeError('视觉目标存在多个匹配')
                return real(name, *a, **k)
            self.rejected(f, hit=twice)

    def test_stroke_digit_must_agree_with_the_known_count(self):
        covered = bleed_to(table(), .68, 6)      # 整块数字模板读不出，笔画读作 3
        hit = hit_on(covered)
        self.assertFalse([n for n in range(5) if hit(f'vine_d{n}', 693, 657, 734, 726, threshold=.78)])
        self.assertEqual(recog.discard_count(covered), 3)
        self.assertEqual(step(covered, known=3)[0]['page'], 'hand')
        for known in (None, 0, 1, 2, 4):        # 没有依据或不一致时不采用
            with self.subTest(known=known):
                self.rejected(covered, '弃牌剩余次数', known=known)
        # 已知次数不能代替读数：数字读不清时，即使知道应为 3 也不采用。
        with patch.object(vine, 'discard_count', new=lambda frame: None):
            self.rejected(covered, '弃牌剩余次数')
        # 字样不成立时不读笔画数字。
        with patch.object(vine, 'discard_confirmed', new=lambda frame: False):
            self.rejected(covered, '弃牌按钮字样、弃牌剩余次数')

    def test_known_count_follows_submits_and_is_dropped_between_rounds(self):
        player = step(table())[1]
        self.assertEqual(player._known_discards(), 3)
        for action, left in (('discard', 2), ('play', 3)):
            player._submitted = {'action': action, 'discards': 3}
            self.assertEqual(player._known_discards(), left)
        player._submitted = None
        for keys in (('win_banner', 'win_clue', 'blank'), ('shop', 'refresh', 'next'), ('start', 'goal', 'blank')):
            player = step(table())[1]
            page = np.zeros((1080, 1920, 3), np.uint8)
            for key in keys:
                paste(page, key)
            player.step(page, NS(), hit_on(page))
            self.assertIsNone(player._known_discards(), keys)

    def test_absent_replaced_moved_or_faded_button(self):
        light = cloth(1)
        x, y = template('discard')[1:]
        cases = {'没有按钮': bleed(table(button=None), light, .3), '出牌按钮': bleed(table(button='play_off'), light, .3)}
        for name, dx, dy in (('右移', 8, 0), ('下移', 0, 7)):
            frame = table(button=None)
            paste(frame, 'discard', (x+dx, y+dy))
            cases[name] = bleed(frame, light, .3)
        faded = table()
        faded[y:y+35, x:x+52] = (27 + (faded[y:y+35, x:x+52].astype(float)-27)*.1).round()
        cases['几乎淡出'] = bleed(faded, light, .05)
        split = table(button=None)      # 两字各自都在，但相互错开
        glyphs = template('discard')[0]
        split[y:y+35, x-2:x+25] = glyphs[:, :27]
        split[y:y+35, x+30:x+55] = glyphs[:, 27:]
        cases['两字错位'] = bleed(split, light, .3)
        for name, frame in cases.items():
            with self.subTest(name):
                self.assertLess(template_score(frame), .81)
                self.rejected(frame, '弃牌按钮字样、弃牌剩余次数' if name == '右移' else '弃牌按钮字样')   # 右移盖到数字

    def test_play_lettering_shares_a_glyph_but_never_passes(self):
        # 「出牌」与「弃牌」同有「牌」字：逐像素挪到「牌」字重合，也不能靠一个字通过。
        x, y = template('discard')[1:]
        shared = 0
        for seed in (None, 1, 3):
            for dx in range(-6, 3):
                for dy in range(-2, 4):
                    frame = table(button=None)
                    paste(frame, 'play_off', (x+dx, y+dy))
                    area = frame[653:725, 623:702]      # 选牌后的白字，对比度足够，只能靠字形区分
                    area[:] = np.clip((area.astype(np.float32)-28)/88*225+27, 0, 255)
                    if seed is not None:
                        frame = bleed(frame, cloth(seed), .3)
                    self.assertFalse(recog.discard_confirmed(frame), (seed, dx, dy))
                    # 不给位移余量，两字在同一位置比较：排除「只是两字位移不一致才拦下」。
                    with patch.object(recog, 'DISCARD_SHIFT', 0):
                        self.assertFalse(recog.discard_confirmed(frame), (seed, dx, dy))
                        only = recog._discard_glyphs()[1]
                        with patch.object(recog, 'DISCARD_COLUMNS', (recog.DISCARD_COLUMNS[1],)*2), \
                                patch.object(recog, '_discard_glyphs', new=lambda: (only, only)):
                            shared += recog.discard_confirmed(frame)
        self.assertGreater(shared, 0)       # 反例有效：只看「牌」字时确实会误认

    def test_button_and_hand_both_unread_is_not_a_local_gap(self):
        frame = table(button=None)
        frame[800:980, 500:1420] = 0
        self.rejected(frame)

    def test_other_pages_and_dealing_animation(self):
        shop, end = self.frame.copy(), self.frame.copy()
        shop[:] = 0
        for key in ('shop', 'refresh', 'next'):
            paste(shop, key)
        end[:] = 0
        for key in ('win_banner', 'win_clue', 'blank'):
            paste(end, key)
        self.assertEqual(step(shop)[0]['page'], 'shop')
        self.assertEqual(step(end)[0]['page'], 'round_win')
        for shift in (-30, 20, 40):         # 发牌或落下途中：整排牌还没到位
            with self.subTest(shift=shift):
                frame = self.frame.copy()
                cards = frame[760:990, 500:1420].copy()
                frame[740:1040, 500:1420] = 0
                frame[760+shift:990+shift, 500:1420] = cards
                paste(frame, 'size')
                self.rejected(frame, '手牌')

    def test_discard_submit_needs_the_whole_template_but_play_does_not(self):
        raised = bleed_to(table(raised=(0, 1, 2)), .70, 3)
        raised[675:705, 578:617] = 27       # 单独核对这条规则，不让亮度检查先拦下
        state = self.rejected_submit(raised, DISCARD3)
        self.assertEqual(state['missing'], '弃牌按钮整块模板')
        state, _ = step(raised, ('play', (0, 1, 2), '散证', 30))
        self.assertEqual(state['click'], (1117, 692))
        # 剩余 0 次时即使决策要求弃牌也不给出弃牌点击。
        for frame in (table(raised=(0, 1, 2), discards=0), bleed_to(table(raised=(0, 1, 2), discards=0), .70, 3)):
            self.assertNotIn('click', step(frame, DISCARD3, known=0)[0])

    def rejected_submit(self, frame, choice):
        state, _ = step(frame, choice)
        self.assertEqual(state['page'], 'unknown')
        self.assertNotIn('click', state)
        return state

    def test_missing_or_altered_template_file_disables_the_check(self):
        with patch.object(recog, '_discard_glyphs', new=lambda: None):
            self.rejected(self.frame, '弃牌按钮字样')


class StillUnknownWithClearDigitTests(StillUnknownTests):
    """同样的反例，亮底止于数字左侧。"""
    digits = False


def scene(frame, cards=H1, **text):
    return NS(base=frame, cards=cards, text=text)


def blinded(frame):
    """按钮字样完全被亮块盖住，整块模板和局部字样都读不出，其余证据不变。"""
    out = frame.copy()
    out[675:710, 645:702] = 215
    return out


class PixelTable(Table):
    """tests.test_vine_receipt.Table 的按点击推进牌桌，画面和模板匹配换成像素。

    glow：给手牌画面加亮底；hover：指针落位后的第 n 张画面（从 1 起）→ 替换画面，None 保持原样。"""

    def __init__(self, hands, plan, *, glow=None, hover=None, **kw):
        super().__init__(hands, plan, **kw)
        self.executor.feature_set = FEATURES
        self.glow, self.hover, self.hovered = glow, hover, 0
        self.hovers = []
        self.raised = DISCARD3[1]

    def decide(self, cards, *args):
        self.decisions.append(cards)
        return self.plan.get(cards, DISCARD3)

    def hand_scene(self):
        frame = table(self.cards, self.raised, self.plays, self.discards)
        frame[675:705, 1101:1141] = 200 if self.raised else 27
        if self.glow and self.redealt:
            frame = self.glow(frame)
        return scene(frame, self.cards, score=f'我方{self.score}对方{self.target}')

    def current(self):
        shown = super().current()
        if shown is NOTICE:
            frame = np.zeros((1080, 1920, 3), np.uint8)
            paste(frame, 'notice')
            return scene(frame, ())
        # 第一次弃牌之后、指针已落位时的复核帧。
        if self.hover and self.redealt and getattr(self.native, 'point', None) is not None:
            self.hovered += 1
            self.hovers.append(self.native.point)
            return self.hover(self, self.hovered, shown) or shown
        return shown

    def click(self, key, point, guard):
        self.hovered = 0
        super().click(key, point, guard)


PLAN = {H0: DISCARD3, H1: DISCARD3, H2: PLAY2}
START = [DISCARD_KEY]        # 首手已抬好牌，第一次输入就是弃牌
SELECTED = [select(0), select(1), select(2), DISCARD_KEY]


class LoopTests(unittest.TestCase):
    def stop(self, test):
        with self.assertRaises(RuntimeError) as caught:
            test.run()
        return str(caught.exception)

    def test_persistent_bright_background_matches_the_dark_run(self):
        for seed, digits in ((1, True), (6, True), (1, False)):
            with self.subTest(seed=seed, digits=digits):
                self.compare_with_dark(cloth(seed), digits)

    def compare_with_dark(self, light, digits):
        dark = PixelTable([H0, H1, H2], PLAN, max_inputs=7)
        dark.run()
        # 同一块布料一直透着，未选牌时整块模板约 .67，选牌后白字更清楚。
        strength = next(s for s in np.arange(.05, 1, .01) 
                        if template_score(bleed(table(), light, s)) < .672)
        bright = PixelTable([H0, H1, H2], PLAN, max_inputs=7, 
                            glow=lambda f: bleed(f, light, strength, digits=digits))
        bright.run()
        self.assertEqual(dark.inputs, START+SELECTED + [select(0), select(1)])
        self.assertEqual(bright.inputs, dark.inputs)
        self.assertEqual(bright.clock.now, dark.clock.now)
        self.assertEqual(bright.submits(), [DISCARD_KEY]*2)

    def test_background_brightens_only_under_the_pointer(self):
        for (score, _, seed), digits in product(REPORTED, (True, False)):
            with self.subTest(score=score, digits=digits):
                t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=lambda t, n, s: scene(
                    bleed_to(s.base, score, seed, digits=digits), s.cards, **s.text))
                self.assertIn('确认提示', t.run())
                self.assertEqual(t.inputs, START+[select(0)])
                self.assertEqual(len(t.hovers), 1)      # 局部复核当帧成立，不需要等待

    def test_short_gap_rereads_new_frames_then_clicks_once(self):
        for frames in (1, 2, 3):
            with self.subTest(frames=frames):
                t = PixelTable([H0, H1], PLAN, max_inputs=2,
                               hover=lambda t, n, s: scene(blinded(s.base), s.cards, **s.text) if n <= frames else None)
                t.run()
                self.assertEqual(t.inputs, START+[select(0)])
                self.assertEqual(len(t.hovers), frames+1)
                self.assertIn('悬停时弃牌按钮字样未确认，重新核对原牌位', t.statuses())

    def test_lasting_gap_stops_and_names_the_missing_evidence(self):
        for limit, looked in ((3, 3), (1, 1), (5, 3)):
            with self.subTest(limit=limit):
                t = PixelTable([H0, H1], PLAN, max_inputs=2,
                               hover=lambda t, n, s: scene(blinded(s.base), s.cards, **s.text))
                t.task.vine_retry = {'红藤重新识别次数': limit}
                self.assertEqual(self.stop(t), f'红藤点击前牌桌证据不足，未点击（选择第1张：弃牌按钮字样未确认，'
                                               f'已补读 {looked} 张新帧）')
                self.assertEqual(t.inputs, START)
                self.assertEqual(len(t.hovers), looked+1)

    def test_anything_different_after_the_gap_is_not_clicked(self):
        def other(**change):
            def build(t):
                kind = dict(cards=t.cards, raised=t.raised, plays=t.plays, discards=t.discards) | change
                return scene(table(**kind), kind['cards'], score=f'我方{t.score}对方{t.target}')
            return build

        def page(*keys):
            def build(t):
                frame = np.zeros((1080, 1920, 3), np.uint8)
                for key in keys:
                    paste(frame, key)
                return scene(frame, ())
            return build

        def popup(t):
            frame = table(t.cards)
            paste(frame, 'rule')
            return scene(frame)

        def dealing(t):
            frame = table(t.cards)
            cards = frame[800:980, 500:1420].copy()
            frame[800:980, 500:1420] = 0
            frame[770:950, 500:1420] = cards
            return scene(frame)
        cases = {'规则弹窗': popup, '发牌动画': dealing, '商店': page('shop', 'refresh', 'next'),
                 '结算': page('win_banner', 'win_clue', 'blank'), '确认提示': page('notice'),
                 '牌位变化': other(cards=H1[1:]+H1[:1]), '用户抬牌': other(raised=(3,)),
                 '用户抬起同一张': other(raised=(0,)), '出牌次数': other(plays=3), '弃牌次数': other(discards=2),
                 '分数': lambda t: scene(table(t.cards), t.cards, score='我方1300对方8000'),
                 '没有弃牌按钮': other(button=None), '换成出牌按钮': other(button='play_off')}
        for name, build in cases.items():
            # gap=1：先缺一帧再变化；gap=0：第一张复核帧就已变化。
            for gap in (0, 1):
                with self.subTest(name, gap=gap):
                    t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=lambda t, n, s: (
                        scene(blinded(s.base), s.cards, **s.text) if n <= gap else build(t)))
                    text = self.stop(t)
                    self.assertIn('红藤', text)
                    self.assertEqual(t.inputs, START)
                    if name == '发牌动画':
                        self.assertIn('等了 1.5 秒仍有牌没停稳', text)
                        continue
                    # 按钮读不出用满补读次数，已读出的变化和其他页面当帧停止。
                    waits = name in ('没有弃牌按钮', '换成出牌按钮')
                    self.assertEqual(len(t.hovers), 4 if waits else gap+1)

    def test_changed_hand_seen_during_the_gap_stops_at_once(self):
        # 按钮读不出的同时牌已经变了：不再补读，变回来也不点。
        t = PixelTable([H0, H1], PLAN, max_inputs=2,
                       hover=lambda t, n, s: scene(blinded(table(raised=(3,))), H1, **s.text) if n == 1 else None)
        self.assertEqual(self.stop(t), '红藤牌面或选中位置变化，未提交（选择第1张：手牌、抬起的牌或剩余次数已变化）')
        self.assertEqual((t.inputs, len(t.hovers)), (START, 1))

    def test_focus_loss_takeover_deadline_and_repeated_frame_during_reread(self):
        def gap(t, n, s):
            return scene(blinded(s.base), s.cards, **s.text) if n <= 2 else None

        t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=gap)
        def takeover():
            if t.hovered:
                raise RuntimeError('用户接管')
        t.task.check_runtime = takeover
        self.assertIn('用户接管', self.stop(t))
        self.assertEqual(t.inputs, START)

        t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=gap)
        def blocked():
            if t.hovered:
                raise WindowTemporarilyBlocked('窗口失焦')
        t.native.check = Mock(side_effect=blocked)
        self.assertIn('失焦', t.run())
        self.assertEqual(t.inputs, START)

        t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=gap)
        def late(h):
            if h.hovered == 1:
                h.clock.now += 1000
        t.on_capture = late
        self.assertIn('总时限已到', t.run())
        self.assertEqual(t.inputs, START)

        t = PixelTable([H0, H1], PLAN, max_inputs=2, hover=gap)
        real = t.task.next_frame
        t.task.next_frame = lambda: t.last if t.hovered else real()
        self.assertIn('重复画面', self.stop(t))
        self.assertEqual(t.inputs, START)

    def test_first_click_deadline_also_bounds_the_reread(self):
        t = PixelTable([H0, H1], PLAN, max_inputs=2,
                       hover=lambda t, n, s: scene(blinded(s.base), s.cards, **s.text) if n == 1 else None)
        t.on_capture = lambda h: setattr(h.clock, 'now', h.clock.now + (18.5 if h.redealt and h.native.point else 0))
        self.assertIn('弃牌按钮字样未确认', self.stop(t))
        self.assertEqual((t.inputs, len(t.hovers)), (START, 1))

    def test_evidence_back_after_the_first_click_deadline_is_too_late(self):
        # 补读开始时未到期，恢复时已过 18 秒：画面与原决策一致也不点；没越过期限时照常点一次。
        for jump, clicked in ((18.5, False), (1, True)):
            with self.subTest(jump=jump):
                t = PixelTable([H0, H1], PLAN, max_inputs=2,
                               hover=lambda t, n, s: scene(blinded(s.base), s.cards, **s.text) if n == 1 else None)
                seen = []

                def on_capture(h, seen=seen, jump=jump):
                    if h.redealt and h.native.point:
                        seen.append(1)
                        if len(seen) == 2:
                            h.clock.now += jump
                t.on_capture = on_capture
                if clicked:
                    t.run()
                    self.assertEqual(len(t.inputs), len(START)+1)
                else:
                    self.assertIn('弃牌按钮字样未确认，恢复时已超过点选期限', self.stop(t))
                    self.assertEqual(t.inputs, START)

    def test_missing_evidence_reaches_the_player(self):
        from src.daily_flow.failure import known_cause
        for text in ('当前选牌失败：新手牌已确认 18 秒仍未稳定到可点选，已停止（缺少：弃牌按钮字样）',
                     '当前选牌失败：新手牌已确认，选牌画面未恢复，已停止（缺少：弃牌按钮字样）',
                     '「选择第1张」后未确认活动画面，已停止（缺少：弃牌按钮字样）',
                     '新回合未就绪：「回合开始」后未确认活动画面，已停止（缺少：弃牌按钮字样）'):
            with self.subTest(text=text):
                self.assertIn('未确认弃牌按钮字样', known_cause(text).reason)
                self.assertNotIn('缺少', known_cause(text.split('（缺少')[0]).reason)

    def test_submit_is_neither_reread_nor_resent(self):
        for plan, key in ((DISCARD3, DISCARD_KEY), (('play', (0, 1, 2), '散证', 30), PLAY_KEY)):
            with self.subTest(key=key):
                t = PixelTable([H0, H1, H2], {H0: DISCARD3, H1: plan}, max_inputs=5, hover=lambda t, n, s: (
                    scene(blinded(s.base), s.cards, **s.text) if t.native.point[1] == 692 and n == 1 else None))
                text = self.stop(t)
                self.assertIn('牌桌证据不足，未点击', text)
                self.assertNotIn('补读', text)
                self.assertEqual(t.inputs, START+SELECTED[:3])
                self.assertEqual(len([p for p in t.hovers if p[1] == 692]), 1)

    def test_gap_in_the_main_loop_waits_and_explains(self):
        # 新手牌已确认后按钮一直读不出：仍是原来的 18 秒上限，结束说明写出缺少什么。
        t = PixelTable([H0, H1], PLAN, max_inputs=2,
                       fault=lambda t: scene(blinded(t.hand_scene().base), t.cards, score=f'我方{t.score}对方{t.target}')
                       if t.hand_frame is not None and t.hand_frame >= 3 else None)
        result = t.run()
        self.assertEqual(t.inputs, START)
        self.assertEqual(result, '当前选牌失败：新手牌已确认 18 秒仍未稳定到可点选，已停止（缺少：弃牌按钮字样）')
        self.assertLess(t.clock.now-t.submitted_at, 2.5+18.5)


class ReplayTableTests(unittest.TestCase):
    def report(self, frames, *extra, features=FEATURES):
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                self.assertTrue(cv2.imwrite(str(Path(folder, f'private-name-{i}.png')), frame))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = replay.main(['vine-table', folder, *extra], features=features)
        self.assertEqual(code, 0, err.getvalue())
        self.assertNotIn('private-name', out.getvalue())
        self.assertNotIn(folder, out.getvalue())
        return json.loads(out.getvalue())['images'], out.getvalue()

    def test_before_and_after_with_scores_only(self):
        frames = [bleed_to(table(), score, seed) for score, _, seed in REPORTED] + [table(), blinded(table())]
        rows, text = self.report(frames)
        for row, (score, _, _) in zip(rows, REPORTED):
            self.assertEqual(row['改前'], {'判定': 'unknown', '原因': '无原因', '弃牌依据': '未确认'})
            self.assertEqual(row['改后'], {'判定': '牌桌已确认', '原因': '', '弃牌依据': '局部字样'})
            self.assertAlmostEqual(row['证据']['弃牌按钮整块']['得分'], score, delta=.002)
            self.assertGreater(row['证据']['弃牌字样边缘']['得分'], .6)
            self.assertEqual((row['证据']['弃牌次数笔画']['读数'], row['证据']['弃牌次数笔画']['采用']), (3, True))
        self.assertEqual(rows[3]['改前'], rows[3]['改后'])
        self.assertEqual(rows[3]['改后']['弃牌依据'], '整块模板')
        self.assertEqual(rows[4]['改后'], {'判定': 'unknown', '原因': '缺少 弃牌按钮字样', '弃牌依据': '未确认'})
        for secret in H1:
            self.assertNotIn(secret, text)

    def test_other_sizes_and_bad_material(self):
        rows, _ = self.report([cv2.resize(bleed_to(table(NINE), .6702, 1), (2560, 1440))], '--hand-size', '9')
        self.assertEqual(rows[0]['改后']['判定'], '牌桌已确认')
        with tempfile.TemporaryDirectory() as folder, redirect_stderr(io.StringIO()) as err:
            self.assertEqual(replay.main(['vine-table', folder], features=FEATURES), 2)
        self.assertNotIn(folder, err.getvalue())

    def test_unreadable_images_are_rows_and_only_all_bad_is_an_error(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            def run():
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = replay.main(['vine-table', folder], features=FEATURES)
                for secret in ('secret', folder, 'Traceback'):
                    self.assertNotIn(secret, out.getvalue()+err.getvalue())
                return code, out.getvalue(), err.getvalue()
            (root / 'a-secret.png').write_bytes(b'not an image')
            (root / 'b-secret.png').mkdir()
            cv2.imwrite(str(root / 'c-secret.png'), np.zeros((500, 700, 3), np.uint8))
            (root / 'd-secret.png').write_bytes(b'')
            code, out, err = run()
            self.assertEqual((code, out), (2, ''))
            self.assertIn('没有一张图片可以读取', err)
            cv2.imwrite(str(root / 'e-secret.png'), table())
            code, out, _ = run()
            rows = json.loads(out)['images']
            self.assertEqual(code, 0)
            self.assertEqual([('错误' in row) for row in rows], [True]*4+[False])
            self.assertIn('第 0 张', rows[0]['错误'])
            self.assertEqual(rows[4]['改后']['判定'], '牌桌已确认')

    def test_packaged_templates_with_the_real_feature_set(self):
        try:
            import ok.feature.FeatureSet  # noqa: F401
        except ImportError:
            self.skipTest('需要 ok-script')
        rows, _ = self.report([bleed_to(table(), .6649, 3), table()], features=None)
        mine, _ = self.report([bleed_to(table(), .6649, 3), table()])
        self.assertEqual([r['改后'] for r in rows], [r['改后'] for r in mine])
        for real, double in zip(rows, mine):        # 像素替身与 OK 的得分一致
            self.assertEqual(real['证据'].pop('弃牌次数笔画'), double['证据'].pop('弃牌次数笔画'))
            for name, item in real['证据'].items():
                self.assertAlmostEqual(item['得分'], double['证据'][name]['得分'], places=3, msg=name)


if __name__ == '__main__':
    unittest.main()
