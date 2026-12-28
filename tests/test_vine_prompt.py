"""#241 「回合开始」「竞秘成功」两页的「点击空白处继续」和标题：整块模板接近门槛时的第二份证据。

仅合成测试：页面由清单内模板按原坐标拼成。继续提示取自真实模板里的字，换掉字后面的木托盘底图，调到任务卡报告的
得分；标题按 1.8% 的字号偏差缩放。模板匹配直接对像素计算。run_activity、vine.Player、FrameGate 为真实实现，
画面来源、文字识别、时钟和输入是替身。维护者的 12 张停机图不在这里，不能代替。
"""
from contextlib import redirect_stderr, redirect_stdout
from functools import lru_cache
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow import failure
from src.daily_flow.modules import vine, vine_prompt
from src.daily_flow.modules.vine_plan import ES_POLICY, LOCAL_POLICY, POLICY_OPTION
from src.daily_flow.modules.vine_prompt import BLANK, GOAL, PROMPT_POINT, START
from src.resolution import normalize_frame
from tests.test_vine_discard import FEATURES, cloth, hit_on, paste, template
from tests.test_vine_long_animation import AFTER, play_choice
from tests.test_vine_receipt import DISCARD3, H0 as FIRST, H1 as SECOND, H2 as THIRD, H3 as FOURTH, PLAY1, PLAY_KEY, Table, corner_tilt, select
from tests.test_vine_redeal import H0, Features, Harness, Scene
from tools import offline_replay as replay

QHD = (2560, 1440)
X, Y = 858, 949         # 继续提示模板的位置


def score(frame, key, line):
    x, y, r, b = line.region
    return float(cv2.matchTemplate(frame[y:b, x:r, :3], template(key)[0], cv2.TM_CCOEFF_NORMED).max())


@lru_cache(maxsize=1)
def tray():
    """继续提示模板里的木托盘底图（去掉字），以及字的不透明度。"""
    image = template('blank')[0]
    v = image.astype(int)
    ink = ((v.max(2)-v.min(2) < 60) & (v.min(2) > 95)).astype(np.uint8)
    ink[:8] = ink[33:] = 0
    clean = cv2.inpaint(image, cv2.dilate(ink, np.ones((3, 3), np.uint8)), 5, cv2.INPAINT_TELEA)
    return clean, cv2.GaussianBlur(cv2.dilate(ink, np.ones((2, 2), np.uint8)).astype(np.float32), (0, 0), .6)


def hint(frame, mix, order=range(7), strength=1.):
    """把提示画进 frame。mix 为托盘换位的程度；order 为各字取自原句的第几个字；strength 为字的浓淡。"""
    clean, ink = tray()
    wide = cv2.copyMakeBorder(clean, 40, 40, 100, 100, cv2.BORDER_REFLECT_101).astype(np.float32)
    moved = np.roll(wide, (3, 21), (0, 1))
    ground = wide*(1-mix) + moved*mix
    letters, cover = template('blank')[0].astype(np.float32), ink.copy()
    pitch, left = 21.8, 25
    for to, source in enumerate(order):
        a, b = round(left+pitch*to), round(left+pitch*source)
        letters[:, a:a+22], cover[:, a:a+22] = template('blank')[0][:, b:b+22], ink[:, b:b+22]
    area = ground[40:85, 100:309]
    area[:] = area*(1-cover[..., None]*strength) + letters*cover[..., None]*strength
    frame[Y-34:Y+63, X-70:X+279] = ground[6:103, 30:379].round()


@lru_cache(maxsize=None)
def mixing(target):
    """使整块提示模板得分接近 target 的托盘换位程度。"""
    frame, best = np.full((1080, 1920, 3), 25, np.uint8), None
    for mix in np.linspace(0, 1, 51):
        hint(frame, mix)
        gap = abs(score(frame, 'blank', BLANK)-target)
        best = min(best or (9, 0), (gap, mix))
    assert best[0] < .02, best
    return best[1]


def shrink(frame, factor, key='start'):
    """标题（或 key 指定的那行）字号比模板大 factor 倍。"""
    image, x, y = template(key)
    area = cv2.copyMakeBorder(image, 20, 20, 20, 20, cv2.BORDER_REPLICATE)
    h, w = area.shape[:2]
    frame[y-20:y-20+h, x-20:x-20+w] = cv2.warpAffine(
        area, np.float32([[factor, 0, w/2*(1-factor)], [0, factor, h/2*(1-factor)]]), (w, h),
        flags=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


@lru_cache(maxsize=None)
def page(kind, target=.70, title=1.018, size=(1920, 1080), drop=(), extra=(), order=tuple(range(7)), strength=1.):
    """原始截图。kind 为 round 或 win；drop 去掉某些标志，extra 另贴某些模板；order 为 None 时没有提示文字。"""
    frame = np.full((1080, 1920, 3), 25, np.uint8)
    for key in (('goal',) if kind == 'round' else ('win_banner', 'win_clue')):
        if key not in drop:
            paste(frame, key)
    if kind == 'round' and 'start' not in drop:
        shrink(frame, title)
    if 'blank' not in drop:
        hint(frame, mixing(target), *((order, strength) if order else (range(7), 0.)))
    for key in extra:
        paste(frame, key)
    return frame if size == (1920, 1080) else cv2.resize(frame, size, interpolation=cv2.INTER_CUBIC)


def step(raw, *, texts=None, before=False, player=None):
    frame, player = normalize_frame(raw), player or vine.Player()
    with patch.object(vine, '_text', new=lambda frame, task, box: (texts or {}).get(box, '')):
        if before:
            with patch.object(vine, 'lettering_confirmed', new=lambda *a: False):
                return player.step(frame, NS(), hit_on(frame))
        return player.step(frame, NS(), hit_on(frame))


# 任务卡的三组：页面、整块提示得分、客户区。
REPORTED = (('round', .6994, QHD), ('win', .6953, QHD), ('win', .7530, (1920, 1080)))
CONTINUE = PROMPT_POINT
RESULT = {'round': 'round', 'win': 'round_win'}


class ReportedPageTests(unittest.TestCase):
    def test_reported_groups_were_unknown_and_are_now_confirmed(self):
        for kind, target, size in REPORTED:
            with self.subTest(kind, target=target, size=size):
                raw = page(kind, target, size=size)
                frame = normalize_frame(raw)
                self.assertAlmostEqual(score(frame, 'blank', BLANK), target, delta=.025)
                self.assertLess(score(frame, 'blank', BLANK), .76)
                if kind == 'round':
                    self.assertAlmostEqual(score(frame, 'start', START), .851, delta=.03)
                self.assertEqual(step(raw, before=True)['page'], 'unknown')
                state = step(raw)
                self.assertEqual((state['page'], state['click']), (RESULT[kind], CONTINUE))

    def test_whole_template_mostly_sees_the_tray_not_the_words(self):
        # 原因：没有字的木托盘也有约 .66～.70，和报告的得分差不多；整块得分分不出有没有字。
        frame = page('win', .97, order=None)
        self.assertGreater(score(frame, 'blank', BLANK), .65)
        self.assertLess(vine_prompt.lettering(frame, BLANK)[0], .3)
        self.assertEqual(step(frame)['page'], 'unknown')

    def test_full_score_pages_keep_the_original_path(self):
        for kind in RESULT:
            frame = page(kind, .97, 1.)
            with patch.object(vine, 'lettering_confirmed', new=lambda *a: self.fail('达到原门槛时不应再核对')):
                self.assertEqual(step(frame)['page'], RESULT[kind])

    def test_sizes_and_title_scale(self):
        for size in ((1280, 720), (1920, 1080), QHD, (3840, 2160)):
            for title in (.97, .98, 1.02, 1.03):
                with self.subTest(size=size, title=title):
                    self.assertEqual(step(page('round', .70, title, size))['page'], 'round')
                    page.cache_clear()

    def test_prompt_may_be_three_percent_larger_or_smaller(self):
        cx, cy = BLANK.centre
        for scale in (.97, 1.03):
            matrix = np.float32([[scale, 0, cx*(1-scale)], [0, scale, cy*(1-scale)]])
            frame = cv2.warpAffine(page('win', .70), matrix, (1920, 1080), flags=cv2.INTER_CUBIC)
            with self.subTest(scale=scale):
                self.assertTrue(vine_prompt.lettering_confirmed(frame, BLANK))
                with patch.object(vine_prompt, 'SCALES', new=(1.,)):        # 不允许缩放时认不出
                    self.assertFalse(vine_prompt.lettering_confirmed(frame, BLANK))

    def test_score_line_kept_its_old_size_after_the_window_changed(self):
        """在牌桌里换过窗口大小：标题和继续提示完全对上，只有「对手得分」窄 3%。12-27 实机 1080p 整块 .70。"""
        for size in ((1280, 720), (1920, 1080), QHD, (3840, 2160)):
            frame = page('round', .97, 1.).copy()
            shrink(frame, .955, 'goal')        # 合成图连底条一起缩，取这个数时整块得分和实机一样
            raw = frame if size == (1920, 1080) else cv2.resize(frame, size, interpolation=cv2.INTER_CUBIC)
            with self.subTest(size=size):
                self.assertLess(score(normalize_frame(raw), 'goal', GOAL), vine.ROUND_GOAL[2])
                before = step(raw, before=True)
                self.assertEqual((before['page'], before['gap']), ('unknown', ('回合开始页', '对手得分')))
                player = vine.Player()
                state = step(raw, player=player)
                self.assertEqual((state['page'], state['click']), ('round', CONTINUE))
                self.assertEqual(player.prompt_basis[GOAL.text], 'lettering')
                with patch.object(vine, 'lettering_confirmed', new=lambda *a: False):
                    self.assertEqual(step(raw, texts={GOAL.ocr: '对手得分', BLANK.ocr: BLANK.text, START.ocr: START.text})['page'], 'round')
                    for text in ('对手得分1500', '胜利奖励', ''):
                        self.assertEqual(step(raw, texts={GOAL.ocr: text, BLANK.ocr: BLANK.text, START.ocr: START.text})['page'], 'unknown')

    def test_text_read_is_the_alternative_and_must_be_the_whole_sentence(self):
        raw = page('round', .70)
        with patch.object(vine, 'lettering_confirmed', new=lambda *a: False):
            good = {BLANK.ocr: BLANK.text, START.ocr: START.text}
            player = vine.Player()
            self.assertEqual(step(raw, texts=good, player=player)['page'], 'round')
            self.assertEqual(player.prompt_basis, {BLANK.text: 'text', START.text: 'text'})
            for box, text, lack in ((BLANK.ocr, '点击空白处', '继续提示'), (BLANK.ocr, '点击空白处继续领取', '继续提示'),
                                    (BLANK.ocr, '点击空白处关闭', '继续提示'), (START.ocr, '回合结束', '标题')):
                state = step(raw, texts={**good, box: text})
                self.assertEqual((state['page'], state['gap']), ('unknown', ('回合开始页', lack)), text)


class StillRefusedTests(unittest.TestCase):
    def refuse(self, raw, gap=None, **kw):
        state = step(raw, **kw)
        self.assertEqual((state['page'], state.get('gap')), ('unknown', gap))

    def test_any_other_character_or_no_words(self):
        for kind, place in (('round', '回合开始页'), ('win', '回合胜利页')):
            for order in (None, (0, 1, 2, 3, 4, 5, 5), (0, 1, 2, 3, 4, 6, 6), (0, 0, 2, 3, 4, 5, 6), (0, 1, 3, 3, 4, 5, 6),
                          (1, 0, 2, 3, 4, 5, 6)):
                with self.subTest(kind, order=order):
                    self.refuse(page(kind, .70, order=order), (place, '继续提示'))
            self.refuse(page(kind, .70, strength=.2), (place, '继续提示'))        # 还在淡入
            page.cache_clear()

    def test_only_the_score_line_itself_counts(self):
        """同一位置换成别的字，字号正好也小一点，都不算对手得分。"""
        for order in ((0, 1, 2, 2), (0, 1, 3, 2), (1, 0, 2, 3), (2, 2, 3, 3)):
            frame = page('round', .97, 1.).copy()
            image, x, y = template('goal')
            for to, source in enumerate(order):
                (a, b), (c, d) = GOAL.columns[to], GOAL.columns[source]
                frame[y:y+46, x+a:x+b] = cv2.resize(image[:, c:d], (b-a, 46))
            with self.subTest(order=order), patch.object(vine, 'ROUND_GOAL', new=(*vine.ROUND_GOAL[:2], .999)):
                self.refuse(frame, ('回合开始页', '对手得分'))

    def test_other_titles_in_the_same_lettering(self):
        for order in ((0, 1, 2, 2), (0, 1, 3, 3), (0, 0, 2, 3), (1, 1, 2, 3)):
            frame = page('round', .97, 1.).copy()
            image, x, y = template('start')
            for to, source in enumerate(order):
                (a, b), (c, d) = START.columns[to], START.columns[source]
                frame[y:y+61, x+a:x+b] = cv2.resize(image[:, c:d], (b-a, 61))
            with self.subTest(order=order):
                self.assertGreater(score(frame, 'start', START), START.near)
                self.refuse(frame, ('回合开始页', '标题'))

    def test_limits_are_pinned(self):
        self.assertEqual((vine_prompt.PROMPT_FLOOR, PROMPT_POINT), (.50, (962, 972)))
        for line, edge in ((BLANK, .60), (START, .70), (GOAL, .70)):
            x, y = line.centre
            for seen, wanted in (((edge+.01, .16, (x, y)), True), ((edge-.01, .9, (x, y)), False),
                                 ((.9, .14, (x, y)), False), ((.9, .9, (x+12, y-8)), True), ((.9, .9, (x+13, y)), False),
                                 ((.9, .9, (x, y+9)), False), (None, False)):
                with self.subTest(line.text, seen=seen), patch.object(vine_prompt, 'lettering', new=lambda *a: seen):
                    self.assertIs(vine_prompt.lettering_confirmed(None, line), wanted)

    def test_page_marks_keep_their_own_thresholds(self):
        self.refuse(page('round', .70, drop=('goal',)))                 # 没有对手得分栏，标题也只是接近
        self.refuse(page('round', .97, 1., drop=('goal',)), ('回合开始页', '对手得分'))
        self.refuse(page('round', .97, drop=('goal',)))                 # 没有得分栏时不用第二份证据补标题
        self.refuse(page('round', .70, 1., drop=('goal',)))             # 也不补继续提示
        self.refuse(page('round', .97, drop=('start',)), ('回合开始页', '标题'))
        self.refuse(page('round', .70, drop=('start',)), ('回合开始页', '标题'))
        self.refuse(page('round', .70, drop=('start', 'blank')))        # 只有对手得分栏
        self.refuse(page('win', .70, drop=('win_banner',)))
        self.refuse(page('win', .97, drop=('win_clue',)))
        self.refuse(page('round', .97, drop=('goal', 'start')))         # 只有提示文字

    def test_popups_shop_and_final_choice(self):
        for kind in RESULT:
            with self.subTest(kind):
                self.assertEqual(step(page(kind, .70, extra=('notice',)))['page'], 'stuck')
                self.refuse(page(kind, .70, extra=('rule',)),
                            ('回合胜利页', '继续提示') if kind == 'win' else None)
        # 商店等其他页面出现同一句话：没有本页标志，仍按商店处理。
        shop = page('win', .70, drop=('win_banner', 'win_clue'), extra=('shop', 'refresh', 'next'))
        self.assertEqual(step(shop)['page'], 'shop')
        final = {(602, 930, 804, 1005): '结算', (1100, 935, 1340, 1007): '红藤尽头'}
        for order in (None, tuple(range(7))):
            state = step(page('win', .70, order=order), texts=final)
            self.assertEqual((state['page'], state['click']), ('win_settle', (700, 970)))

    def test_position_floor_and_missing_template(self):
        frame = page('win', .70)
        moved = frame.copy()
        moved[911:1012, 780:1160] = np.roll(frame[911:1012, 780:1160], 16, axis=1)
        self.refuse(moved, ('回合胜利页', '继续提示'))
        with patch.object(vine_prompt, 'template_image', new=lambda *a: None):
            vine_prompt._glyphs.cache_clear()
            try:
                self.refuse(frame, ('回合胜利页', '继续提示'))
            finally:
                vine_prompt._glyphs.cache_clear()
        plain = np.full((1080, 1920, 3), 25, np.uint8)
        for key in ('win_banner', 'win_clue'):
            paste(plain, key)
        with patch.object(vine, 'lettering_confirmed', new=lambda *a: self.fail('整块得分过低时不应再核对')):
            self.refuse(plain, ('回合胜利页', '继续提示'))


class PixelScene(Scene):
    """整张画面按像素识别的场景。"""

    def __init__(self, raw):
        super().__init__()
        self.base, self.seen = raw, {}


def kept(scene, key, work):
    """同一张合成画面反复读取时结果相同，只算一次。"""
    return scene.seen[key] if key in scene.seen else scene.seen.setdefault(key, work())


class MixedFeatures(Features):
    def find_feature(self, frame, name, **kw):
        scene = self.scene_of(frame)
        if hasattr(scene, 'seen'):
            return kept(scene, (name, *sorted(kw.items())), lambda: (
                FEATURES.find_feature(frame, name, **kw) if FEATURES.feature_exists(name) else []))
        return super().find_feature(frame, name, **kw)


END = Scene(marks={'notice': .95})
SHOP = Scene(marks={'shop': .9, 'refresh': .9, 'next': .9})
CLICKS = {'shop': ('activity_shop', (1197, 969)), 'round': ('activity_round', CONTINUE),
          'win': ('activity_round_win', CONTINUE), 'hand': ('activity_hand', (1117, 692))}


def hand(target=8000):
    scene = Scene(H0, (0, 1, 2), dict(AFTER, size=.9, play=.9, a4=.93, d3=.9), {'score': f'我方1200对方{target}'})
    scene.base[675:705, 1101:1141] = 200        # 出牌按钮亮起
    return scene


class Flow(Harness):
    """每次点击后先是旧画面 stay 秒、过场 1 秒，再到下一页。hover(页名, 第几次复核) 可替换复核帧。"""

    def __init__(self, test, pages, *, stay=.3, hover=None, size=(1920, 1080), **kw):
        super().__init__(test, None, size=size, **kw)
        self.native.point = None
        self.executor.feature_set = MixedFeatures(self.scene_of)
        self.scenes = {'shop': SHOP, 'hand': hand(), 'next': hand(12000), 'end': END,
                       'round': PixelScene(page('round', .70)), 'win': PixelScene(page('win', .70))}
        self.pages, self.at, self.left, self.stay = pages, 0, None, stay
        self.hover, self.looks, self.reads = hover, 0, 0

    def current(self):
        name = self.pages[min(self.at, len(self.pages)-1)]
        if self.native.point is not None and self.hover:
            self.looks += 1
            other = self.hover(name, self.looks)
            if other:
                return self.scenes.get(other) or other
        if self.left is not None:
            gone = self.clock.now-self.left
            if gone < self.stay:
                return self.view(self.pages[self.at-1])
            if gone < self.stay+1:
                return Scene()
        return self.view(name)

    def view(self, name):
        """场景为列表时逐帧交替给出。"""
        scene = self.scenes[name]
        self.reads += 1
        return scene[self.reads % len(scene)] if isinstance(scene, list) else scene

    def click(self, key, point, guard):
        self.native.point = point
        try:
            guard()
        finally:
            self.native.point = None
        self.inputs.append((key, point))
        self.at, self.left = self.at+1, self.clock.now

    def make_player(self):
        self.player = vine.Player()
        self.player.strategy.decide = play_choice
        return self.player

    def run(self):
        check = vine.lettering_confirmed

        def cached(frame, line):
            return kept(self.scene_of(frame), line, lambda: check(frame, line))
        with patch.object(vine, 'lettering_confirmed', new=cached):
            return super().run()


class FlowTests(unittest.TestCase):
    def tearDown(self):
        page.cache_clear()

    def play(self, *pages, **kw):
        flow = Flow(self, (*pages, 'end'), **kw)
        self.assertIn('确认提示', flow.run())
        self.assertEqual(flow.inputs, [CLICKS[name] for name in pages])
        return flow

    def test_rounds_continue_from_any_page_with_one_click_each(self):
        cycle = ('shop', 'round', 'hand', 'win')
        for first in range(4):
            order = cycle[first:]+cycle[:first]+cycle[first:first+1]
            with self.subTest(start=order[0]):
                self.play(*order)
        self.play('round', 'hand', 'win', 'shop', size=QHD)
        # 页面停留 2 秒才切换也不补点。
        self.play('win', 'shop', 'round', 'hand', stay=1.5)

    def test_same_pages_stopped_before(self):
        for first in ('round', 'win'):
            with self.subTest(first), patch.object(vine, 'lettering_confirmed', new=lambda *a: False):
                flow = Flow(self, (first, 'end'))
                result = flow.run()
                self.assertEqual(flow.inputs, [])
                self.assertIn('继续提示未确认' if first == 'win' else '停止', result)

    def test_recheck_uses_a_new_frame_and_never_clicks_a_changed_page(self):
        for first in ('round', 'win'):
            for other in ('shop',) if first == 'round' else ('hand', 'shop'):
                with self.subTest(first, other=other):
                    flow = Flow(self, (first, 'end'), hover=lambda name, n, other=other: other)
                    with self.assertRaisesRegex(RuntimeError, '点击前复核未通过'):
                        flow.run()
                    self.assertEqual(flow.inputs, [])
            faded = PixelScene(page(first, .70, strength=.2))
            with self.subTest(first, hint='闪一下'):
                flow = self.play(first, hover=lambda name, n: faded if n == 1 else None)
                self.assertEqual(flow.looks, 2)
            with self.subTest(first, hint='一直没有'):
                flow = Flow(self, (first, 'end'), hover=lambda name, n: faded)
                result = flow.run()
                self.assertEqual(flow.inputs, [])
                self.assertIn('继续提示未确认（发送前复核 3 次未通过），未点击', result)
                self.assertIsNotNone(failure.known_cause(result))

    def test_both_proofs_give_the_same_point(self):
        for kind in ('round', 'win'):
            for target in (.97, .70):
                frame = page(kind, target, 1.).copy()
                frame[900:1040, 700:1200] = np.roll(frame[900:1040, 700:1200], (2, 4), (0, 1))
                with self.subTest(kind, target=target):
                    self.assertEqual(step(frame)['click'], PROMPT_POINT)

    def test_score_hovering_around_the_limit_still_clicks_once(self):
        for kind in ('round', 'win'):
            high, low = (PixelScene(page(kind, target)) for target in (.80, .74))
            self.assertGreaterEqual(score(high.base, 'blank', BLANK), .76)
            self.assertLess(score(low.base, 'blank', BLANK), .76)
            for shown in ([high, low], [high, high, low, low], [low, low, high, high]):
                with self.subTest(kind, shown=[scene is high for scene in shown]):
                    flow = Flow(self, (kind, 'hand', 'end') if kind == 'round' else (kind, 'shop', 'end'))
                    flow.scenes[kind] = shown
                    self.assertIn('确认提示', flow.run())
                    self.assertEqual(flow.inputs, [CLICKS[kind], CLICKS['hand' if kind == 'round' else 'shop']])

    def test_player_dismissing_the_prompt_during_the_recheck_goes_on_with_the_hand(self):
        def dismissed(name, n):
            if name == 'round':
                flow.at += 1
                return 'hand'
        flow = Flow(self, ('round', 'hand', 'win', 'end'), hover=dismissed)
        self.assertIn('确认提示', flow.run())
        self.assertEqual(flow.inputs, [CLICKS['hand'], CLICKS['win']])

    def test_dismissed_round_page_starts_a_new_round_for_every_policy(self):
        # 第一回合目标 8000，第二回合 12000，第二回合的「回合开始」由玩家点掉，本程序没有点到。
        def at_recheck(flow, name, n):
            if name == 'round':
                flow.at += 1
                return 'next'

        def in_animation(flow, name, n):        # 复核帧还在过场，手牌稍后才出现
            if name == 'round':
                flow.at += 1
                return Scene()

        def run(policy, dismiss):
            flow = Flow(self, ('hand', 'win', 'round', 'next', 'end'))
            flow.hover = lambda name, n: dismiss(flow, name, n)
            flow.task.config[POLICY_OPTION] = policy
            return flow, flow.run()
        done = [CLICKS['hand'], CLICKS['win'], CLICKS['hand']]
        for policy in (ES_POLICY, LOCAL_POLICY):
            for dismiss in (at_recheck, in_animation):
                with self.subTest(policy, dismiss=dismiss.__name__):
                    flow, result = run(policy, dismiss)
                    self.assertIn('确认提示', result)
                    self.assertEqual(flow.inputs, done)
        # 对照：不重置时，E_s 一直拿旧目标分数核对，新回合的手牌不被接受。
        with patch.object(vine.Player, '_round_changed', new=lambda *a: False):
            flow, result = run(ES_POLICY, at_recheck)
        self.assertEqual(flow.inputs, done[:2])
        self.assertIn('停止', result)

    def test_old_target_on_the_first_frames_does_not_settle_the_question(self):
        # 点掉提示后，开头几帧仍显示（或误读成）旧目标分数。
        for policy in (ES_POLICY, LOCAL_POLICY):
            with self.subTest(policy):
                def dismissed(name, n):
                    if name == 'round':
                        flow.at += 1
                        flow.scenes['next'] = [flow.scenes['hand']] + [hand(12000)]*400
                        flow.reads = -1
                        return Scene()
                flow = Flow(self, ('hand', 'win', 'round', 'next', 'end'), hover=dismissed)
                flow.task.config[POLICY_OPTION] = policy
                self.assertIn('确认提示', flow.run())
                self.assertEqual(flow.inputs, [CLICKS['hand'], CLICKS['win'], CLICKS['hand']])

    def test_flag_ends_with_a_submitted_play_and_never_starts_after_our_own_click(self):
        raw, player = page('round', .97, 1.), vine.Player()

        def see():
            with patch.object(vine, '_text', new=lambda *a: ''):
                return player.step(raw, NS(), hit_on(raw))
        state = see()
        self.assertTrue(player._round_seen)
        player.after_click(dict(page='hand', click=(581, 965)))
        self.assertTrue(player._round_seen)
        play = dict(page='hand', click=(1117, 692), action='play', cards=H0, choice=(0, 1, 2), plays=4, discards=3)
        player.after_click(play)
        self.assertFalse(player._round_seen)
        self.assertIs(player._submitted, play)
        player.after_click(state)
        see()       # 点过后页面还停留几帧
        self.assertFalse(player._round_seen)
        player.after_click(play)
        see()       # 下一回合的页面
        self.assertTrue(player._round_seen)

    def test_round_state_is_kept_unless_the_round_really_changed(self):
        def read(player, scene, number, policy):
            features = Features(lambda frame: scene)
            texts = {(1627, 63, 1741, 107): number, (1496, 137, 1896, 181): scene.text.get('score', '')}
            with patch.object(vine, '_text', new=lambda frame, task, box: texts.get(box, '')):
                return player.step(scene.base, NS(config={POLICY_OPTION: policy}), hit_on(scene.base, features))
        for policy in (ES_POLICY, LOCAL_POLICY):
            for opened, target, number, reset in ((True, 8000, '回合3/12', False), (True, 8000, '', False),
                                                  (False, 12000, '回合4/12', False),        # 没有出现过回合开始页
                                                  (True, 12000, '', True), (True, 8000, '回合4/12', True)):
                with self.subTest(policy, opened=opened, target=target, number=number):
                    player = vine.Player()
                    player.strategy.decide = play_choice
                    for _ in range(2):
                        state = read(player, hand(), '回合3/12', policy)
                    self.assertEqual((state['page'], player.strategy.round), ('hand', '3/12'))
                    player.strategy.seen = ['AS']
                    if opened:
                        raw = page('round', .97, 1.)
                        with patch.object(vine, '_text', new=lambda *a: ''):
                            self.assertEqual(player.step(raw, NS(config={POLICY_OPTION: policy}), hit_on(raw))['page'], 'round')
                    for _ in range(2):
                        state = read(player, hand(target), number, policy)
                    self.assertEqual(player.strategy.seen, [] if reset else ['AS'])
                    accepted = reset or target == 8000 or policy == LOCAL_POLICY
                    self.assertEqual(state['page'], 'hand' if accepted else 'transition')

    def test_starting_on_a_known_page_never_navigates(self):
        from src.daily_flow.modules import activity_nav
        flow = Flow(self, ('win', 'end'))
        flow.scenes['win'] = PixelScene(page('win', order=None))
        with patch.object(activity_nav, 'observe', new=lambda *a: self.fail('已认出提示页时不应导航')):
            self.assertIn('继续提示未确认', flow.run())
        self.assertEqual(flow.inputs, [])

    def test_stop_says_which_page_and_what_is_missing(self):
        cases = (('win', dict(order=None), '回合胜利页', '继续提示'), ('round', dict(order=None), '回合开始页', '继续提示'),
                 ('round', dict(target=.97, drop=('start',)), '回合开始页', '标题'),
                 ('round', dict(target=.97, title=1., drop=('goal',)), '回合开始页', '对手得分'))
        for kind, change, place, lack in cases:
            for lead in ((), ('hand',)) if kind == 'win' else ((), ('shop',)):
                with self.subTest(place, lack=lack, lead=lead):
                    flow = Flow(self, (*lead, kind, 'end'))
                    flow.scenes[kind] = PixelScene(page(kind, **change))
                    result = flow.run()
                    self.assertEqual(flow.inputs, [CLICKS[name] for name in lead])
                    self.assertRegex(result, f'^红藤{place}已出现，{lack}未确认（已等 [0-9]+ 秒），未点击，停止操作$')
                    self.assertLess(flow.clock.now, 35)         # 等待上限不变
                    self.assertTrue(any(f'{place}已出现，{lack}未确认' in s for s in flow.statuses()))
                    cause = failure.known_cause(result)
                    self.assertIn(f'没有确认{lack}', cause.reason)
                    self.assertNotIn('手牌', cause.reason)


class BrightPromptTests(unittest.TestCase):
    def tearDown(self):
        page.cache_clear()

    def patterned(self, kind='win', **kw):
        # 让亮色褶皱透过提示，整块模板低于 .50，字仍清晰。
        frame = page(kind, .70, 1., **kw).copy()
        area = frame[940:1000, 820:1104]
        area[:] = np.clip(area*.70 + cloth(1, 284, 60)[:, :, None]*123 + 38, 0, 255)
        return frame

    def read(self, frame, *words, reconnect=False):
        reads = []

        def ocr(frame, **kw):
            if frame.shape[:2] == (96, 476) and reconnect:
                return [NS(name='网络重新连接中…')]
            if frame.shape[:2] != (120, 568):
                return []
            reads.append(1)
            return [NS(name=word) for word in words]

        state = vine.Player().step(frame, NS(ocr=ocr), hit_on(frame))
        return state, len(reads)

    def test_only_the_full_hint_on_both_round_pages(self):
        for kind in RESULT:
            frame = self.patterned(kind)
            self.assertLess(score(frame, 'blank', BLANK), BLANK.near)
            for text in (BLANK.text, '点击空自处继续'):
                with self.subTest(kind=kind, text=text):
                    state, reads = self.read(frame, text)
                    self.assertEqual((state['page'], state.get('click'), reads), (RESULT[kind], CONTINUE, 1))
            for words in ((), ('点击空白处关闭',), ('点击空白处继',), ('点击空白处继续吧',),
                          ('点击空日处继续',), (BLANK.text, '确定')):
                with self.subTest(kind=kind, words=words):
                    state, reads = self.read(frame, *words)
                    self.assertEqual((state['page'], reads), ('unknown', 1))

    def test_skip_read_when_already_confirmed_or_not_ready(self):
        for kind in RESULT:
            for target in (.97, .70):
                state, reads = self.read(page(kind, target, 1.))
                self.assertEqual((state['page'], reads), (RESULT[kind], 0))
        for frame in (self.patterned(order=None), self.patterned(strength=.2), self.patterned()//2,
                      self.patterned(drop=('win_clue',)), self.patterned('round', drop=('start',)),
                      self.patterned(extra=('rule',)), self.patterned(extra=('notice',))):
            state, reads = self.read(frame, BLANK.text)
            self.assertNotIn('click', state)
            self.assertEqual(reads, 0)

    def test_reconnect_covers_a_readable_hint(self):
        frame = self.patterned()
        frame[630:653, 865:1055:5] = 180
        state, reads = self.read(frame, BLANK.text, reconnect=True)
        self.assertEqual((state['page'], reads), ('unknown', 0))

    def test_read_again_before_click(self):
        flow = Flow(self, ('win', 'end'))
        flow.scenes['win'] = PixelScene(self.patterned())
        reads = []

        def ocr(frame, **kw):
            if frame.shape[:2] != (120, 568):
                return []
            reads.append(flow.native.point)
            return [] if flow.native.point else [NS(name=BLANK.text)]

        flow.task.ocr = ocr
        self.assertIn('发送前复核 3 次未通过', flow.run())
        self.assertEqual(flow.inputs, [])
        self.assertEqual(reads[:3], [None, None, CONTINUE])


class NarrowClueTests(unittest.TestCase):
    """玩家反馈（12-25）：窗口模式每次打赢回合，都停在「竞秘成功」页等新手牌，最后报新手牌没有恢复。

    他的截图还原成 1080p 后，横幅 .93、继续提示 .94 都够，只有线索栏标题「[秘密线索]获得」是 .57（门槛 .70）：
    这行字比模板窄约 3.4%，按该大小重比为 .93。这里按同样的比例画出这一页。"""
    LETTERS = ((14, 43), (43, 70), (70, 98), (97, 126), (137, 165), (165, 192))     # 模板里各字的列范围，不含括号

    def tearDown(self):
        page.cache_clear()

    def won(self, factor=.966, size=(1920, 1080), order=range(6), extra=()):
        """order 为各字取自原来的第几个字；为 None 时只有底条，没有字。"""
        frame = page('win', .97, drop=('win_clue',), extra=extra).copy()
        whole, x, y = template('win_clue')
        image = whole.copy()
        if order is None:
            image[8:39] = image[7:8]
        for (a, b), source in zip(self.LETTERS, order or ()):
            c, d = self.LETTERS[source]
            image[7:38, a:b] = cv2.resize(whole[7:38, c:d], (b-a, 31))
        h, w = image.shape[:2]
        frame[y:y+h, x:x+w] = cv2.warpAffine(
            image, np.float32([[factor, 0, w/2*(1-factor)], [0, factor, h/2*(1-factor)]]), (w, h),
            flags=cv2.INTER_AREA if factor < 1 else cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
        return frame if size == (1920, 1080) else cv2.resize(
            frame, size, interpolation=cv2.INTER_AREA if size[0] < 1920 else cv2.INTER_CUBIC)

    def flow(self):
        flow = Flow(self, ('hand', 'win', 'shop', 'end'))
        flow.scenes['win'] = PixelScene(self.won())
        return flow, flow.run()

    def test_page_is_recognised_at_every_window_size(self):
        for size in ((1280, 720), (1920, 1080), QHD, (3840, 2160)):
            for factor in (.96, .966, 1.035):
                with self.subTest(size=size, factor=factor):
                    raw = self.won(factor, size)
                    self.assertLess(score(normalize_frame(raw), 'win_clue', NS(region=vine.WIN_CLUE[1])), vine.WIN_CLUE[2])
                    state = step(raw)
                    self.assertEqual((state['page'], state.get('click')), ('round_win', CONTINUE))

    def test_play_goes_on_from_this_page(self):
        flow, result = self.flow()
        self.assertIn('确认提示', result)
        self.assertEqual(flow.inputs, [CLICKS[name] for name in ('hand', 'win', 'shop')])

    def test_whole_template_alone_waited_for_a_new_hand(self):
        with patch.object(vine, 'lettering_confirmed', new=lambda *a: False):
            flow, result = self.flow()
        self.assertEqual(flow.inputs, [CLICKS['hand']])
        self.assertEqual(failure.known_cause(result).reason, '出牌或弃牌后，新手牌没有在时限内恢复')

    def test_other_words_empty_bar_and_popup_are_refused(self):
        for order in (None, (1, 0, 2, 3, 4, 5), (0, 1, 3, 2, 4, 5), (0, 1, 2, 3, 5, 4), (0, 0, 2, 3, 4, 5), (0, 1, 2, 3, 4, 4)):
            with self.subTest(order=order):
                self.assertEqual(step(self.won(order=order)), {'page': 'unknown'})
        self.assertEqual(step(self.won(extra=('rule',))), {'page': 'unknown'})


class Scored(Table):
    def hand_scene(self):
        scene = super().hand_scene()
        # 分数区随读数变化，与真实画面一样不会沿用上一次的文字读数。
        scene.base[137:181, 1496:1896] = 20+self.target//100
        return scene


class Lagging(Scored):
    """玩家点掉「回合开始」后，新手牌已发，目标分数仍显示旧值；点选 picks 张后才变成新目标分数。

    hover 为真时在下一次点选的发送前复核里变化；keep 为已点选的牌在变化后是否仍抬起；plan 为新目标分数下的决策。"""

    def __init__(self, policy, *, picks=1, hover=False, keep=True, plan=(0, 1, 2), submit='', blank=0, first=PLAY1, **kw):
        super().__init__([FIRST, SECOND, THIRD, FOURTH], {FIRST: first}, gain=7000, **kw)
        self.task.config[POLICY_OPTION] = policy
        self.picks, self.hovering, self.keep, self.fresh, self.submit = picks, hover, keep, plan, submit
        self.dismissed, self.looks, self.played, self.blank = False, 0, [], blank

    def current(self):
        if self.phase == 'round':
            self.looks += 1
            if self.looks > 1:
                self.dismissed, self.phase, self.score, self.plays, self.discards = True, 'hand', 0, 4, 4
                self.deal(())
        elif self.dismissed and self.phase == 'hand' and self.target == 8000 and not self.submit:
            if len(self.raised) >= self.picks and (not self.hovering or self.native.point is not None):
                self.target = 12000
                self.raised = self.raised if self.keep else ()
        return super().current()

    def decide(self, cards, discards, plays, needed, levels):
        self.decisions.append((cards, needed))
        if not self.dismissed:
            return self.plan[cards]
        return ('play', self.fresh if needed == 12000 else (0, 1, 2), '散证', 30)

    def click(self, key, point, guard):
        raised, late = self.raised, self.dismissed
        super().click(key, point, guard)
        if late and self.inputs[-1] == PLAY_KEY:
            self.played.append((raised, self.target))
            self.ended = not self.submit
            if self.submit:         # 出牌后画面换成别的手牌和目标分数：不是这次出牌的回执
                self.phase, self.cards, self.raised, self.target = 'anim', THIRD, (), 12000
                self.next_phase, self.ready_at = self.submit, self.clock.now+self.blank
                self.looks, self.sent = 0, self.clock.now


class DismissedRoundTests(unittest.TestCase):
    def test_new_target_after_cards_were_picked_on_the_old_one(self):
        for policy in (ES_POLICY, LOCAL_POLICY):
            for picks in (1, 2):
                for hover in (False, True):
                    for keep in (True, False):
                        for plan in ((0, 1, 2), (3, 4)):
                            with self.subTest(policy, picks=picks, hover=hover, keep=keep, plan=plan):
                                t = Lagging(policy, picks=picks, hover=hover, keep=keep, plan=plan)
                                self.assertIn('确认提示', t.run())
                                # 只按新目标分数的决策出一次牌，抬起的恰好是新决策的牌。
                                self.assertEqual(t.played, [(plan, 12000)])
                                self.assertEqual(t.submits(), [PLAY_KEY]*2)
                                self.assertIn((SECOND, 12000), t.decisions)
                                self.assertEqual(t.player.skipped_rounds, 1)
                                after = t.inputs[t.inputs.index(PLAY_KEY)+3:]     # 胜利页、商店之后
                                self.assertEqual(after[:picks], [select(i) for i in range(picks)])

    def test_a_submitted_play_stays_pending_and_is_never_repeated(self):
        for policy in (ES_POLICY, LOCAL_POLICY):
            # 出牌后直接换成别的手牌，或玩家又点掉了下一回合的「回合开始」。
            for then, skipped in (('hand', 0), ('round', 1)):
                with self.subTest(policy, then=then):
                    t = Lagging(policy, submit=then)
                    self.assertIn('停止', t.run())
                    self.assertEqual(t.played, [((0, 1, 2), 8000)])
                    self.assertEqual(t.inputs[-1], PLAY_KEY)
                    self.assertIsNotNone(t.player._submitted)
                    self.assertEqual(t.player.skipped_rounds, skipped)

    def test_counts_of_a_hand_the_player_finished_himself_are_dropped(self):
        # 弃牌后的新手牌由玩家自己打完并点到下一回合：不再拿上一手的剩余次数和抬起的牌核对。
        def taken_over(t):
            if t.deals == 1 and not t.dismissed and t.phase == 'hand' and t.hand_frame == 2:
                t.phase = 'round'
        for policy in (ES_POLICY, LOCAL_POLICY):
            with self.subTest(policy):
                t = Lagging(policy, first=DISCARD3, picks=0, fault=taken_over)
                t.plan[SECOND] = ('play', (0, 1, 2), '散证', 30)
                self.assertIn('确认提示', t.run())
                self.assertEqual(t.played, [((0, 1, 2), 12000)])

    def test_a_waiting_play_keeps_its_own_deadline_when_the_next_round_page_is_dismissed(self):
        # 出牌后 15 秒玩家点掉了下一回合的提示：仍按这次出牌的时间等回执，不重新计时。
        for policy in (ES_POLICY, LOCAL_POLICY):
            with self.subTest(policy):
                t = Lagging(policy, submit='round', blank=15)
                result = t.run()
                self.assertEqual(t.player.skipped_rounds, 1)
                self.assertRegex(result, '^出牌或弃牌后')
                self.assertGreater(t.clock.now-t.sent, 17)
                self.assertLess(t.clock.now-t.sent, 31)
                self.assertEqual(t.inputs[-1], PLAY_KEY)

    def test_both_ways_into_a_round_clear_the_same_things(self):
        def used():
            player = vine.Player()
            player.strategy.seen = ['AS']
            player.strategy.round, player.strategy.money, player.strategy.target = '3/12', 40, 8000
            player._selecting = player._confirmed = {'page': 'hand'}
            player._choice, player._key, player._numbers = ('play',), ('k',), {'box': 1}
            player._target_probe = player._verified_target = 8000
            player._round_seen = True
            return player
        clicked, skipped = used(), used()
        clicked.after_click(dict(page='round', click=PROMPT_POINT))
        skipped.new_round()

        def shown(player):
            hide = ('strategy', '_audit_run', '_round_clicked')
            # 倍速按整桌记，两个牌手各有一份，比里面的内容。
            return ({k: vars(v) if k == 'before_card' else v for k, v in vars(player).items() if k not in hide},
                    {k: v for k, v in vars(player.strategy).items()})
        self.assertEqual(shown(clicked), shown(skipped))
        fresh = vine.Player()
        self.assertEqual(shown(skipped)[0], shown(fresh)[0])


class Handover(Scored):
    """弃牌后的 SECOND 由玩家接手打完，再进入新回合的 THIRD；when 为 None 时改为第一手直接打赢，不经过商店。own 为真时由本程序点掉「回合开始」，否则玩家自己点掉。

    when(t) 为真时玩家接手；blank 为接手到出现「回合开始」的秒数；lag 为真时新回合先仍显示旧目标分数。
    show(t) 可替换新回合的画面，t.shown 为进入新回合后的读帧数，t.since 为目标分数更新后的秒数。"""

    def __init__(self, policy, when, *, own=False, blank=0, lag=False, show=None):
        super().__init__([FIRST, SECOND, THIRD, FOURTH],
                         {FIRST: DISCARD3 if when else PLAY1, SECOND: ('play', (0, 1, 2), '散证', 30),
                          THIRD: ('play', (2, 3), '成对', 60)}, gain=7000)
        if not when:
            self.hands.remove(SECOND)
        self.task.config[POLICY_OPTION] = policy
        self.when, self.own, self.blank, self.lag, self.show = when, own, blank, lag, show
        self.left = self.new_at = self.since = None
        self.looks = self.shown = 0

    def next_round(self):
        self.phase, self.score, self.plays, self.discards = 'hand', 0, 4, 4
        self.new_at = self.clock.now
        self.deal(())
        if not self.lag:
            self.update()

    def update(self):
        self.target, self.since, self.updated = 12000, 0, self.clock.now

    def current(self):
        if self.when and self.left is None and self.deals == 1 and self.phase == 'hand' and self.native.point is None and self.when(self):
            self.left, self.phase, self.next_phase = self.clock.now, 'anim', 'round'
            self.ready_at = self.clock.now+self.blank
        if self.phase == 'round' and not self.own:
            self.looks += 1
            if self.looks > 1:
                self.next_round()
        scene = super().current()
        if self.new_at is not None and self.phase == 'hand' and scene.cards:
            self.shown += 1
            if self.target == 12000:
                self.since = self.clock.now-self.updated
            return self.show and self.show(self) or super().current()
        return scene

    def click(self, key, point, guard):
        late = self.new_at is not None
        super().click(key, point, guard)
        if key == 'activity_round_win':
            self.phase = 'round'
        elif key == 'activity_round':
            self.new_at = self.clock.now
            self.update()
        elif late:
            self.ended = self.inputs[-1] == PLAY_KEY


def fresh(t):
    return t.hand_frame == 2        # 新手牌刚由两张新帧确认，还没有点选


def picked(t):
    return t.raised == (0, 1)       # 已点选两张


def unreadable(t):
    scene = t.hand_scene()          # 弃牌剩余次数读不出
    scene.marks = {k: v for k, v in scene.marks.items() if k[0] != 'd' or not k[1:].isdigit()}
    return scene


class OuterStateTests(unittest.TestCase):
    """换回合后，外层记的上一手状态不影响新手牌：本程序点掉和玩家点掉两种情况。

    重试计数 retried 和入口复核 entry_misses 不在此列：换回合后的第一次点击目标必与上一次不同，retried 随即归零；
    entry_misses 只在入口页使用，回到入口页前必有一次点击将其归零。两者保留旧值也不改变行为。
    本程序点掉时，除 last_click、changed 外，其余各项在通用的点击处理里已先清空，再清一次只为两条路径保持一致。"""

    def both(self, when, **kw):
        for policy in (ES_POLICY, LOCAL_POLICY):
            for own in (False, True):
                with self.subTest(policy, own=own):
                    t = Handover(policy, when, own=own, **kw)
                    result = t.run()
                    self.assertEqual(t.player.skipped_rounds, 0 if own else 1)
                    self.assertEqual(('activity_round', PROMPT_POINT) in t.inputs, own)
                    yield t, result

    def assert_played(self, t, result):
        self.assertIn('确认提示', result)
        self.assertEqual(t.inputs[-3:], [select(2), select(3), PLAY_KEY])

    def test_counts_and_cards_raised_in_the_last_hand_are_forgotten(self):      # hand_counts、own_raised
        for when in (fresh, picked):
            for t, result in self.both(when):
                self.assert_played(t, result)

    def test_a_hidden_table_is_reported_as_the_new_round(self):                 # last_click、fresh_hand
        for when in (fresh, picked):
            for t, result in self.both(when, show=lambda t: Scene() if t.shown > 1 else None):
                self.assertRegex(result, '^新回合未就绪：「回合开始」后')
                self.assertLess(t.clock.now-t.new_at, 20)

    def test_a_late_new_hand_gets_the_full_wait_of_a_new_round(self):           # changed、last_click
        def late(t):
            if t.shown > 1 and t.clock.now-t.new_at < 11:
                return unreadable(t)
        for t, result in self.both(picked, blank=10, show=late):
            self.assert_played(t, result)
            self.assertFalse(t.rereads_seen())

    def reread_then(self, after):
        """旧目标分数下点选一张后，画面一时读不全而放宽重读；随后目标分数更新，再按 after 给出画面。"""
        def show(t):
            if t.target == 8000 and t.raised:
                t.partial = getattr(t, 'partial', t.clock.now)
                if t.clock.now-t.partial < .6:
                    return unreadable(t)
                t.raised = ()
                t.update()
            return after(t) if t.target == 12000 and t.since else None
        return show

    def test_loosened_rereading_ends_with_the_round(self):                      # rereads、read_pass
        for policy in (ES_POLICY, LOCAL_POLICY):
            with self.subTest(policy, field='rereads'):
                t = Handover(policy, None, lag=True, show=self.reread_then(lambda t: Scene()))
                self.assertRegex(t.run(), '^新回合未就绪：「回合开始」后')
                self.assertEqual((t.rereads_seen(), t.player.skipped_rounds), (1, 1))
            with self.subTest(policy, field='read_pass'):
                t = Handover(policy, None, lag=True, show=self.reread_then(
                    lambda t: corner_tilt(t) if t.since < 5 else None))
                clicks = []
                t.before_click = lambda t: t.since is not None and clicks.append(t.since)
                self.assert_played(t, t.run())
                self.assertGreaterEqual(clicks[0], 5)       # 按原门槛读不出，等到画面清楚才点

    def test_the_first_frame_of_the_new_round_is_confirmed_by_a_second(self):   # previous
        class Numbered(Handover):
            number, seen, before = '3/12', 0, None

            def current(self):
                scene = super().current()
                if self.new_at is not None and scene.cards:
                    self.number = '4/12' if self.shown > 1 else '3/12'
                    if self.number == '4/12' and self.native.point is None and self.before is None:
                        self.seen += 1
                return scene

            def run(self):
                with patch.object(vine, 'read_round', new=lambda text: self.number):
                    return Harness.run(self)
        t = Numbered(LOCAL_POLICY, None, lag=True)        # 目标分数相同，只有回合数在第二帧更新
        t.before_click = lambda t: setattr(t, 'before', t.before or t.new_at and t.seen)
        t.run()
        self.assertEqual((t.player.skipped_rounds, t.target), (1, 8000))
        self.assertEqual(t.before, 2)

    def test_recheck_budget_starts_again_in_a_new_round(self):                  # recheck_misses
        for policy in (ES_POLICY, LOCAL_POLICY):
            with self.subTest(policy):
                flow = Flow(self, ('hand', 'win', 'round', 'next', 'round', 'last', 'end'))
                flow.task.config[POLICY_OPTION], flow.scenes['last'] = policy, hand(20000)
                blinks, frames = [], []

                def hover(name, n):
                    if name == 'round' and len(blinks) < 3:
                        blinks.append(flow.at)
                        return Scene()

                real = flow.view

                def view(name):
                    if name == 'round' and flow.at == 2 and len(blinks) == 2:
                        flow.at += 1        # 闪动两次后玩家点掉
                        name = 'next'
                    if name == 'next':
                        frames.append(name)
                        if len(frames) > 1:
                            flow.at += 1    # 刚读到一帧，玩家又打完了这一手
                            name = 'round'
                    return real(name)
                flow.hover, flow.view = hover, view
                self.assertIn('确认提示', flow.run())
                self.assertEqual(blinks, [2, 2, 4])
                self.assertEqual(flow.inputs[-2:], [CLICKS['round'], CLICKS['hand']])
                self.assertEqual(flow.player.skipped_rounds, 1)


class ReplayPromptTests(unittest.TestCase):
    def test_report_gives_both_proofs_without_names(self):
        frames = [page(kind, target, size=size) for kind, target, size in REPORTED] + [page('win', .70, order=None)]
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate(frames):
                cv2.imwrite(str(Path(folder, f'private-{i}.png')), frame)
            Path(folder, 'private-9.png').write_bytes(b'no')
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(replay.main(['vine-prompt', folder], features=FEATURES), 0, err.getvalue())
            self.assertNotIn(folder, out.getvalue())
        self.assertNotIn('private', out.getvalue())
        rows = json.loads(out.getvalue())['images']
        for row, name in zip(rows, ('回合开始页', '回合胜利页', '回合胜利页')):
            self.assertEqual((row['改前']['判定'], row['改后']['判定']), ('unknown', name))
            self.assertLess(row['证据']['继续提示']['得分'], .76)
            self.assertTrue(row['证据']['继续提示字样']['成立'])
        self.assertEqual(rows[1]['改前']['原因'], '像回合胜利页，缺少继续提示')
        self.assertEqual(rows[3]['改后'], {'判定': 'unknown', '原因': '像回合胜利页，缺少继续提示'})
        self.assertRegex(rows[3]['说明'], '未达标：继续提示 [0-9.]+/0.76（没有认出文字）$')
        self.assertEqual(['备注' in row['证据']['继续提示'] for row in rows[:4]], [False, False, False, True])
        self.assertIn('错误', rows[4])

    def test_explanation_tells_size_background_and_no_words_apart(self):
        def bigger(frame, scale, line):
            x, y = line.centre
            return cv2.warpAffine(frame, np.float32([[scale, 0, x*(1-scale)], [0, scale, y*(1-scale)]]), (1920, 1080),
                                  flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

        def prompt_only(frame, scale):      # 只缩放提示一带，页面标志不动
            out = frame.copy()
            out[900:1040] = bigger(frame, scale, BLANK)[900:1040]
            return out
        cases = ((page('win', .97), '继续提示：整块已达标', 1.), (page('win', .70), '继续提示：字在且大小相同，底图或颜色不同', 1.),
                 (prompt_only(page('win', .97), 1.08), '继续提示：字号不同', 1.08),
                 (prompt_only(page('win', .97), .92), '继续提示：字号不同', .92),
                 (prompt_only(page('win', .70), 1.08), '继续提示：字在，字号约', 1.08),
                 (page('win', .70, order=None), '继续提示：没有找到这行字', None),
                 (page('round', .97, 1.03), '回合开始：字号不同', None), (page('round', .97, 1.018), '回合开始：字号不同', None),
                 (page('win', .7530), '继续提示：字在且大小相同，底图或颜色不同', 1.), (page('round', .97, 1.), '回合开始：整块已达标', None),
                 (np.zeros((1080, 1920, 3), np.uint8), '没有这两页的标志', None))
        rows = replay.prompt_report(((i, frame) for i, (frame, _, _) in enumerate(cases)), FEATURES)['images']
        for row, (_, said, scale) in zip(rows, cases):
            with self.subTest(said):
                self.assertIn(said, row['说明'])
                if scale:
                    self.assertAlmostEqual(row['证据']['继续提示字样']['大小']['最像的大小'], scale, delta=.011)

    def test_unknown_page_names_the_marks_that_failed(self):
        def blurred(kind, key):
            frame = page(kind, .97, 1.).copy()
            image, x, y = template(key)
            h, w = image.shape[:2]
            frame[y:y+h, x:x+w] = cv2.GaussianBlur(frame[y:y+h, x:x+w], (0, 0), 6)
            return frame
        cases = ((blurred('win', 'win_banner'), '胜利横幅', ('线索栏', '继续提示', '对手得分')),
                 (blurred('round', 'goal'), '对手得分', ('继续提示',)),
                 (blurred('round', 'start'), '回合开始标题', ('对手得分', '继续提示', '胜利横幅')))
        rows = replay.prompt_report(((i, frame) for i, (frame, *_) in enumerate(cases)), FEATURES)['images']
        for row, (_, failed, passed) in zip(rows, cases):
            with self.subTest(failed):
                self.assertEqual(row['改后']['判定'], 'unknown')
                self.assertTrue(row['改后']['原因'])
                lacking = row['说明'].split('未达标：')[1]
                self.assertIn(failed, lacking)
                for name in passed:
                    self.assertNotIn(name, lacking)

    def test_real_words_below_the_floor_are_listed_with_the_floor(self):
        texture = cv2.GaussianBlur(np.random.default_rng(3).normal(0, 1, (140, 420, 3)), (0, 0), 14)
        texture /= texture.std()

        def prompt(kind, target):       # 真实字样，字后面换成纹理底图；纹理越强整块得分越低
            image, ink, best = template('blank')[0].astype(np.float32), tray()[1][..., None], None
            for strength in np.arange(0, 60, .5):
                frame = page(kind, .97, 1.).copy()
                ground = np.clip(80+texture*strength, 0, 255)
                ground[49:94, 90:299] = ground[49:94, 90:299]*(1-ink) + image*ink
                frame[900:1040, 768:1188] = ground.round()
                gap = abs(score(frame, 'blank', BLANK)-target)
                if best is None or gap < best[0]:
                    best = gap, frame
            self.assertLess(best[0], .006)
            return best[1]

        def title(target):
            frames = [page('round', .97, factor) for factor in np.arange(1.03, 1.045, .001)]
            page.cache_clear()          # 不留着这些整帧
            frame = min(frames, key=lambda f: abs(score(f, 'start', START)-target))
            self.assertAlmostEqual(score(frame, 'start', START), target, delta=.006)
            return frame
        cases = [(prompt(kind, target), '继续提示', '0.50', target > .5) for kind in ('win', 'round') for target in (.49, .51)]
        cases += [(title(target), '回合开始标题', '0.70', target > .7) for target in (.69, .71)]
        rows = replay.prompt_report(((i, case[0]) for i, case in enumerate(cases)), FEATURES)['images']
        for row, (frame, name, floor, accepted) in zip(rows, cases):
            with self.subTest(name, accepted=accepted, index=row['序号']):
                self.assertTrue(row['证据']['继续提示字样' if name == '继续提示' else '回合开始字样']['成立'])
                self.assertEqual(step(frame)['page'] != 'unknown', accepted)        # 与实机判断一致
                if accepted:
                    self.assertNotIn('未达标', row['说明'])
                else:
                    self.assertRegex(row['说明'], f'未达标：{name}整块 0[.][0-9]+/{floor}（字样已核对，低于下限）$')
                    self.assertEqual(row['改后']['判定'], 'unknown')

    def test_rule_popup_is_named(self):
        frame = page('win', .70, extra=('rule',))
        row, = replay.prompt_report([(0, frame)], FEATURES)['images']
        self.assertRegex(row['说明'], '未达标：继续提示 [0-9.]+/0.76（有规则弹窗）$')

    def test_real_feature_set(self):
        try:
            import ok.feature.FeatureSet  # noqa: F401
        except ImportError:
            self.skipTest('需要 ok-script')
        with tempfile.TemporaryDirectory() as folder:
            cv2.imwrite(str(Path(folder, 'a.png')), page('round', .70, size=QHD))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(replay.main(['vine-prompt', folder]), 0, err.getvalue())
        text = out.getvalue()
        self.assertEqual(json.loads(text[text.index('{'):])['images'][0]['改后']['判定'], '回合开始页')


if __name__ == '__main__':
    unittest.main()
