"""奖励强光盖住画面时：H 键只比键帽内部，奖励标记按轮廓找。用仓库内模板合成，不含游戏截图。"""
import unittest
from pathlib import Path

try:
    import cv2
    import numpy as np
except ModuleNotFoundError:
    cv2 = None

from src.daily_flow.modules.training_reward_vision import (
    GLOW_SHAPES, f_prompt, glow_marker, hud_key, key_inside, mark_shape, observe_reward_marker, prompt_key)
from src.resolution import normalize_frame

TEMPLATES = Path(__file__).resolve().parents[1] / 'assets' / 'templates'


def template(name):
    path = next(TEMPLATES.glob(f'sp_auto_{name}_1920x1080_*.png'))
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


@unittest.skipIf(cv2 is None, '需要 opencv')
class KeyInsideTests(unittest.TestCase):
    def frame(self, key, border):
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        patch = key.copy()
        if border is not None:  # 键帽外圈换成强光
            patch[:] = border
            patch[3:-3, 3:-3] = key[3:-3, 3:-3]
        h, w = key.shape[:2]
        frame[41:41+h, 322:322+w] = patch
        return frame

    def test_key_is_found_whatever_surrounds_it(self):
        key = template('hud_h')
        for border in (None, 255, 0):
            with self.subTest(border=border):
                self.assertTrue(key_inside(self.frame(key, border), key))

    def test_missing_or_other_key_is_rejected(self):
        key = template('hud_h')
        self.assertFalse(key_inside(np.full((1080, 1920, 3), 60, np.uint8), key))
        noise = np.random.default_rng(1).integers(0, 255, (1080, 1920, 3), np.uint8)
        self.assertFalse(key_inside(noise, key))
        self.assertFalse(key_inside(self.frame(cv2.flip(cv2.transpose(key), 0)[:key.shape[0], :key.shape[1]], None), key))

    def test_small_window_is_compared_at_its_own_sharpness(self):
        """720p 窗口的画面放大后字边发虚，模板不跟着柔化就只有 0.90，过不了 0.93。"""
        from src import resolution
        self.addCleanup(resolution._LAST_SOURCE.__setitem__, 0, resolution.BASE)
        frame = np.full((1080, 1920, 3), 60, np.uint8)
        key = template('training_reward_f')
        frame[548:548+key.shape[0], 928:928+key.shape[1]] = key

        def small(frame):
            frame = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
            return resolution.normalize_frame(cv2.GaussianBlur(frame, (0, 0), .7))

        self.assertTrue(f_prompt(small(frame)))
        self.assertFalse(f_prompt(small(frame[:, ::-1])))

    def test_hud_key_covers_a_washed_out_border_only(self):
        from types import SimpleNamespace
        key = template('hud_h')
        features = SimpleNamespace(feature_dict={'sp_auto_hud_h': SimpleNamespace(mat=key)})
        self.assertTrue(hud_key(self.frame(key, 255), features))
        self.assertFalse(hud_key(np.full((1080, 1920, 3), 60, np.uint8), features))
        self.assertFalse(hud_key(self.frame(key, 255), None))
        self.assertFalse(hud_key(self.frame(key, 255), SimpleNamespace(feature_dict={})))

    def test_prompt_key_ignores_what_is_behind_the_key(self):
        key = template('training_reward_f')
        for behind in (None, 255, 0):  # 沙漏底座、光柱是亮的，台阶是暗的
            frame = np.full((1080, 1920, 3), 60, np.uint8)
            patch = key.copy()
            if behind is not None:
                patch[:] = behind
                patch[2:30, 3:31] = key[2:30, 3:31]
            frame[548:548+key.shape[0], 928:928+key.shape[1]] = patch
            with self.subTest(behind=behind):
                self.assertTrue(prompt_key(frame, key))
        self.assertFalse(prompt_key(np.full((1080, 1920, 3), 60, np.uint8), key))
        frame[:] = 60
        other = template('hud_h')
        frame[548:548+other.shape[0], 928:928+other.shape[1]] = other
        self.assertFalse(prompt_key(frame, key))  # 同样的键帽，别的字母不算

    def test_hotel_prompts_read_the_key_from_its_picture(self):
        """孤立的一个 F 文字识别常漏：文字只认提示和任务，按键看图案。同样的键帽换个字母不算，提示不对也不算。"""
        from unittest.mock import patch
        from src.daily_flow.modules import hotel_entry, hotel_special
        prompt, goal = (1050, 537, 1300, 590), (72, 287, 365, 328)
        rows = ((hotel_entry, hotel_entry.room_start, '开启战斗', '与目标交互后开启战斗', True, False),
                (hotel_special, hotel_special.event_target, '开启事件', '与目标交互后进行随机事件', ('电话开启随机事件', 'f'), ('走向随机事件', 'event')),
                (hotel_special, hotel_special.checkout_action, '退房离店', '交互后结算本局', ('退房离店', 'f'), ('走向退房离店', 'checkout_walk')))
        for module, action, label, objective, pressed, ignored in rows:
            for key, words, expected in (('training_reward_f', label, pressed), ('hud_h', label, ignored),
                                         ('training_reward_f', '钩索', ignored)):
                frame, cap = np.full((1080, 1920, 3), 60, np.uint8), template(key)
                frame[548:548+cap.shape[0], 928:928+cap.shape[1]] = cap
                read = {prompt: (words,), goal: (objective,)}
                with self.subTest(label=label, key=key, words=words), \
                     patch.object(module, '_read', side_effect=lambda _f, _t, *box: read.get(box, ())):
                    self.assertEqual(action(frame, object()), expected)
        self.assertFalse(f_prompt(None) or f_prompt(np.zeros((720, 1280, 3), np.uint8)))

    def test_rim_of_the_key_is_not_compared(self):
        """键帽外沿会透进后面的亮底：外沿全亮了，中间的字没变，就还是 F；字成了 E 就不是。"""
        from src import resolution
        from src.daily_flow.modules.training_reward_vision import button_key
        self.addCleanup(resolution._LAST_SOURCE.__setitem__, 0, resolution.BASE)
        f = template('training_reward_f')
        e = f.copy()
        e[20:25, 16:25] = f[7:12, 16:25][::-1]  # 脚上也有一横，就成了 E
        for check, x, y, size in (f_prompt, 928, 548, 1.), (button_key, 1675, 975, .9):
            for name, key in ('F', f), ('E', e):
                cap = np.full_like(key, 235)
                cap[4:28, 5:29] = key[4:28, 5:29]
                cap = cv2.resize(cap, None, fx=size, fy=size, interpolation=cv2.INTER_AREA)
                frame = np.full((1080, 1920, 3), 50, np.uint8)
                frame[y:y+cap.shape[0], x:x+cap.shape[1]] = cap
                for width in (3840, 2560, 1920, 1280):
                    window = cv2.resize(frame, (width, width*9//16),
                                        interpolation=cv2.INTER_CUBIC if width > 1920 else cv2.INTER_AREA)
                    with self.subTest(check=check.__name__, key=name, width=width):
                        self.assertEqual(check(normalize_frame(window)), name == 'F')

    def test_gold_confirm_reads_the_key_from_its_picture(self):
        """2K 窗口里金色「F 确认」常只读出「确认」，停着不动就一直是这样。这时看键帽图案，两种页面、各种窗口大小都一样。"""
        from unittest.mock import patch
        from src import resolution
        from src.daily_flow.modules import hotel_special as special
        self.addCleanup(resolution._LAST_SOURCE.__setitem__, 0, resolution.BASE)
        f = template('training_reward_f')
        e = f.copy()
        e[20:25, 16:25] = f[7:12, 16:25][::-1]  # 脚上也有一横，就成了 E

        def button(key, light, width):
            frame = np.full((1080, 1920, 3), 30, np.uint8)
            frame[958:1016, 1560:1870] = 186, 218, 238
            if key is not None:
                cap = cv2.resize(key, None, fx=.9, fy=.9, interpolation=cv2.INTER_AREA)
                frame[975:975+cap.shape[0], 1675:1675+cap.shape[1]] = cap
            frame = cv2.resize((frame*light).astype(np.uint8), (width, width*9//16),
                               interpolation=cv2.INTER_CUBIC if width > 1920 else cv2.INTER_AREA)
            return normalize_frame(frame)

        pages = (('催化剂选择', lambda frame: special.choice_button(frame, object(), '催化剂'), '确认'),
                 ('催化剂重塑', lambda frame: special.catalyst_reforge_action(frame, object()), special.CATALYST_REFORGE))
        keys = ('F', f, 1., True), ('E', e, 1., False), ('H', template('hud_h'), 1., False), ('没有键', None, 1., False), ('半亮', f, .6, False)
        for title, action, pressed in pages:
            words = {special.ROOM_TITLE: (title,), (1345, 29, 1479, 87): ('查看催化剂',), special.CHOICE_LABEL: ('确认',)}
            for name, key, light, lit in keys:
                for width in (3840, 2560, 1920, 1280):
                    with self.subTest(title=title, key=name, width=width), \
                         patch.object(special, '_read', side_effect=lambda _f, _t, *box: words.get(box, ())):
                        self.assertEqual(action(button(key, light, width)), pressed if lit else None)

    def test_entrance_prompt_needs_its_label_as_well_as_the_key(self):
        from src.daily_flow.modules.training_run import recognize
        for label, key, page in ((True, True, 'open_prompt'), (True, False, 'unknown'), (False, True, 'unknown')):
            hit = lambda name, *a: (1100, 563) if name == 'training_start' and label else None
            with self.subTest(label=label, key=key):
                self.assertEqual(recognize(None, None, hit, plain_key=lambda: key).page, page)

    def test_bright_key_also_needs_clear_alt(self):
        def hit(alt):
            return lambda name, *a: (1840, 105) if name == 'hud_alt' and alt >= a[-1] else None
        for alt, page in ((.95, 'reward_world'), (.85, None)):
            with self.subTest(alt=alt):
                view = observe_reward_marker(None, hit(alt), bright_key=lambda: True)
                self.assertEqual(getattr(view, 'page', None) == 'reward_world', page == 'reward_world')


@unittest.skipIf(cv2 is None, '需要 opencv')
class GlowMarkerTests(unittest.TestCase):
    def test_two_shapes_must_agree(self):
        one, two = (template(name) for name in GLOW_SHAPES)
        # 细微纹理：纯色处相关系数没有意义
        blank = np.random.default_rng(2).integers(190, 211, (1080, 1920, 3), np.uint8)
        self.assertIsNone(glow_marker(blank, [one, two]))
        frame = blank.copy()
        h, w = one.shape[:2]
        frame[250:250+h, 800:800+w] = one
        point = glow_marker(frame, [one, one])
        self.assertIsNotNone(point)
        self.assertLessEqual(max(abs(point[0]-800-w//2), abs(point[1]-250-h//2)), 2)
        twice = frame.copy()
        twice[250:250+h, 1200:1200+w] = one  # 两处一样像时不选
        self.assertIsNone(glow_marker(twice, [one, one]))


@unittest.skipIf(cv2 is None, '需要 opencv')
class MarkShapeTests(unittest.TestCase):
    """图标正好压在白衣服上（2026-12-25 实机）。布料用亮底加褶皱合成。"""
    LEFT, RIGHT, INSIDE = (155, 300, 372, 585), (1548, 300, 1765, 585), (328, 140, 1592, 435)

    def cloth(self, folds):
        # 4K 画面：白布上有深浅不一的褶皱和细黑边
        x, y = np.meshgrid(np.arange(3840), np.arange(2160))
        shade = 228+14*np.sin(x/21+y/47)+8*np.sin(x/6-y/13)
        if folds:
            shade[(x+y//2) % 90 < 4] = 70
        return cv2.merge([shade.clip(0, 255).astype(np.uint8)]*3)

    def with_icon(self, frame, x, y):
        # 只贴图标本身，模板四周原来的画面不贴。黑线和黑边是半透明的，取 0.8 时和实机压在白布上一样深
        icon = cv2.resize(template('training_mark'), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        white = (cv2.cvtColor(icon, cv2.COLOR_BGR2GRAY) > 165).astype(np.uint8)
        body = cv2.dilate(cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)), np.ones((5, 5), np.uint8))
        solid = np.where(white, 1., .8*body)[..., None]
        h, w = body.shape
        place = frame[2*y-h//2:2*y-h//2+h, 2*x-w//2:2*x-w//2+w]
        place[:] = icon*solid + place*(1-solid)
        return frame

    def sizes(self, frame):
        for height in (2160, 1440, 1080):
            yield height, normalize_frame(frame if height == 2160 else cv2.resize(
                frame, (height*16//9, height), interpolation=cv2.INTER_AREA))

    def test_icon_on_white_cloth_is_found_at_every_size(self):
        icon = template('training_mark')
        for box, x, y in ((self.RIGHT, 1653, 449), (self.LEFT, 268, 452), (self.INSIDE, 960, 220)):
            for height, frame in self.sizes(self.with_icon(self.cloth(True), x, y)):
                with self.subTest(x=x, height=height):
                    whole = cv2.matchTemplate(frame[y-30:y+30, x-40:x+40], icon, cv2.TM_CCOEFF_NORMED).max()
                    self.assertLess(whole, .72)  # 连背景一起比，低于最宽松的门槛
                    found = mark_shape(frame, icon, box)
                    self.assertIsNotNone(found)
                    self.assertLessEqual(max(abs(found[0]-x), abs(found[1]-y)), 2)

    def test_cloth_flat_areas_and_other_icons_are_not_the_marker(self):
        icon = template('training_mark')
        key = self.cloth(False)
        cap = cv2.resize(template('hud_h'), None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        key[900:900+cap.shape[0], 3280:3280+cap.shape[1]] = cap
        for name, picture in (('cloth', self.cloth(True)), ('flat', np.full((2160, 3840, 3), 235, np.uint8)), ('key', key)):
            for height, frame in self.sizes(picture):
                for box in (self.LEFT, self.RIGHT, self.INSIDE):
                    with self.subTest(name=name, height=height, box=box):
                        self.assertIsNone(mark_shape(frame, icon, box))

    def test_shape_decides_only_when_the_other_comparisons_find_nothing(self):
        def read(at=None, **hits):
            hits.update(hud_h=(335, 54), hud_alt=(1838, 104))

            def shape(box):
                return at if at and box[0]+22 <= at[0] <= box[2]-22 and box[1] <= at[1] < box[3] else None
            return observe_reward_marker(None, lambda key, *_: hits.get(key), shape=shape)
        for at, page in (((1653, 449), 'reward_right_edge'), ((268, 452), 'reward_left_edge'),
                         ((360, 335), 'reward_left_far'), ((1565, 338), 'reward_right_far'),
                         ((1200, 260), 'reward_right_small'), ((960, 220), 'reward_walk'), (None, 'reward_world')):
            with self.subTest(at=at):
                view = read(at)
                self.assertEqual((view.page, view.reward_edge or view.reward_marker), (page, at))
        self.assertEqual(read((960, 220), training_mark=(700, 300)).reward_marker, (700, 300))


if __name__ == '__main__':
    unittest.main()
