"""#123：用现有脱敏模板和替身分数测试订单，不点击游戏。"""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock

try:
    import cv2
    import numpy as np
except ImportError:
    np = None


@skipIf(np is None, '需要 NumPy 与 OpenCV')
class SyrupTests(TestCase):
    def setUp(self):
        from src.daily_flow.modules import coffee
        self.player = coffee.Player()
        root = Path(__file__).resolve().parents[1] / 'assets/templates'
        self.icons = {}
        for key in ('vanilla', 'nut', 'sugar'):
            path = next(root.glob(f'sp_auto_coffee_{key}_*.png'))
            self.icons['sp_auto_coffee_' + key] = SimpleNamespace(
                mat=cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR))
        self.scores = {}
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.frame[337:352, 1446:1471] = 220
        self.panel, self.x, self.cup = 'beans', 404, True
        self.features = SimpleNamespace(feature_exists=lambda name: True, feature_dict=self.icons,
                                        find_feature=Mock(side_effect=self.candidates))
        self.task = SimpleNamespace(executor=SimpleNamespace(feature_set=self.features), info_set=Mock())

    def place(self, key, scores):
        self.scores = dict(zip(('vanilla', 'nut', 'sugar'), scores))
        self.frame[246:307, self.x-27:self.x+27] = self.icons['sp_auto_coffee_' + key].mat

    def candidates(self, frame, name, *, x, y, to_x, to_y, threshold, limit):
        key = name.removeprefix('sp_auto_coffee_')
        self.assertEqual(round(to_x*1920) - round(x*1920), 98)
        score = self.scores.get(key, 0.) if round(x*1920) == self.x-49 else 0.    # 别的格子里没有认得的图标
        if score < threshold:
            return []
        return [SimpleNamespace(x=self.x-27, y=246, width=54, height=61, confidence=score,
                                crop_frame=lambda image: image[246:307, self.x-27:self.x+27])]

    def hit(self, name, *box, threshold):
        key = name.removeprefix('coffee_')
        if self.scores.get(key, 0.) >= threshold:
            return self.x, 276
        if key == 'small' and self.cup:
            return 304, 276
        return {self.panel: (1500, 160), 'cups' if self.panel == 'beans' else 'syrup': (1480, 380),
                'fruit': (204, 276), 'next': (1648, 989)}.get(key)

    def step(self):
        return self.player.step(self.frame, self.task, self.hit)

    def selected(self):
        self.frame[211:239, 1535:1563] = 255
        self.frame[437:465, 1535:1563] = 255
        self.frame[974:1003, 1644:1721] = 220

    def test_sample_a_keeps_order_when_queue_moves(self):
        self.place('vanilla', (.929, .790, .704))
        self.assertEqual(self.step()['label'], '果香型')
        self.selected()
        self.assertEqual(self.step()['label'], '下一步')
        self.panel = 'extras'
        self.frame[211:239, 1535:1563] = self.frame[437:465, 1535:1563] = 0
        self.place('nut', (.729, .884, .870))
        self.assertEqual(self.step()['label'], '香草糖浆')

    def test_sample_b_color_breaks_tie_in_either_direction(self):
        self.panel = 'extras'
        for key, point in [('nut', (1651, 503)), ('sugar', (1796, 503))]:
            with self.subTest(key=key):
                self.place(key, (.729, .884, .870))
                state = self.step()
                self.assertEqual(state['cards'], ('fruit', 'small', key))
                self.assertEqual(state['click'], point)

    def test_ambiguous_color_never_advances_or_selects_syrup(self):
        self.place('nut', (.729, .884, .870))
        self.frame[246:307, 377:431] = 0
        self.frame[255:284, 390:414] = 210
        self.assertEqual(self.step()['label'], '果香型')
        self.selected()
        self.assertNotIn('click', self.step())
        self.assertIsNone(self.player.order)
        self.panel = 'extras'
        self.assertNotIn('click', self.step())
        self.assertIn('颜色不足', str(self.task.info_set.call_args))

    def test_no_cup_syrup_in_second_slot(self):
        self.x, self.cup, self.panel = 304, False, 'extras'
        self.place('sugar', (.729, .884, .870))
        self.assertEqual(self.step()['cards'], ('fruit', 'sugar'))

    def test_low_scores_unrelated_candidate_and_multiple_gaps_stop(self):
        self.place('sugar', (.55, .69, .68))
        self.assertNotIn('click', self.step())
        self.place('vanilla', (.91, .89, .70))
        self.assertNotIn('click', self.step())
        self.place('nut', (.729, .884, .870))
        self.frame[250:285, 491:518] = 210
        self.assertNotIn('click', self.step())

    def test_out_of_slot_and_misaligned_bottles_do_not_authorize_clicks(self):
        self.place('sugar', (.729, .884, .870))
        for offset in (6, 30):
            def shifted(frame, name, **kw):
                hits = self.candidates(frame, name, **kw)
                if hits and name.endswith('_nut'):
                    hits[0].x += offset
                return hits
            self.features.find_feature.side_effect = shifted
            self.assertNotIn('click', self.step())

    def test_strict_match_and_blank_slot_do_not_invoke_fallback(self):
        self.assertEqual(self.step()['cards'], ('fruit', 'small'))
        self.place('vanilla', (.99, .83, .78))
        self.assertEqual(self.step()['cards'], ('fruit', 'small', 'vanilla'))
        self.place('nut', (.73, .96, .97))
        self.assertNotIn('click', self.step())
        self.features.find_feature.assert_not_called()

    def test_blurred_templates_with_packaged_matcher(self):
        try:
            from ok.feature.FeatureSet import FeatureSet
        except ImportError:
            self.skipTest('需要 OK 运行库')
        from src.daily_flow.modules import coffee
        from src.daily_flow.template_match import Feature, unique_hit

        fs = FeatureSet(debug=False, coco_json='assets/features.json', template_folder='assets/templates',
                        default_horizontal_variance=0, default_vertical_variance=0, default_threshold=0)
        fs.check_size(self.frame)

        def find(key, x, y, r, b, threshold):
            if key == 'fruit':
                return 204, 276
            if key == 'small':
                return 304, 276
            return unique_hit(self.frame, fs, Feature('sp_auto_coffee_' + key,
                              (x/1920, y/1080, r/1920, b/1080)), threshold)

        for key in ('vanilla', 'nut', 'sugar'):
            with self.subTest(key=key):
                image = self.icons['sp_auto_coffee_' + key].mat
                self.frame[246:307, 377:431] = cv2.GaussianBlur(image, (11, 11), 1.9)
                self.assertIsNone(coffee._order(self.frame, find))
                self.assertEqual(coffee._order(self.frame, find, features=fs), ('fruit', 'small', key))
