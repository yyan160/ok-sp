"""红藤通关统计页（win_summary）与结算页避开金色上沿饰纹的回归测试。"""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow.modules import vine


class VineWinSummaryTitleRegressionTests(unittest.TestCase):
    def test_summary_hint_without_template(self):
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        seen = {'vine_summary_score': (734, 526), 'vine_summary_type': (1192, 525)}
        words = {(880, 175, 1048, 225): '竞秘成功'}
        with patch.object(vine, '_text', lambda f, t, box: words.get(box, '')):
            for hint, click in (('点击空白处继续', (960, 1004)), ('点击空自处继续', (960, 1004)),
                                ('点击空白处查看', None), ('点击空白处关闭', None)):
                words[779, 975, 1139, 1045] = hint
                state = vine.Player().step(frame, object(), lambda key, *a, **k: seen.get(key))
                self.assertEqual(state.get('click'), click, hint)

    def test_win_summary_uses_tight_title_box_avoiding_gold_ornament_prefix_d(self):
        player = vine.Player()
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        seen = {'vine_summary_score': (734, 526), 'vine_summary_type': (1192, 525),
                'vine_summary_blank': (960, 1004)}

        def fake_text(_frame, _task, box):
            if box == (880, 164, 1048, 234):
                return 'D竞秘成功'
            if box == (880, 175, 1048, 225):
                return '竞秘成功'
            return ''

        with patch.object(vine, '_text', side_effect=fake_text):
            state = player.step(frame, object(), lambda key, *a, **k: seen.get(key))
        self.assertEqual(state['page'], 'win_summary')
        self.assertEqual(state['click'], (960, 1004))
        self.assertEqual(state['label'], '竞秘成功 · 点击空白继续')

    def test_win_summary_rejects_wrong_title_even_with_templates_present(self):
        player = vine.Player()
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        seen = {'vine_summary_score': (734, 526), 'vine_summary_type': (1192, 525),
                'vine_summary_blank': (960, 1004)}
        with patch.object(vine, '_text', return_value='D竞秘成功'):
            state = player.step(frame, object(), lambda key, *a, **k: seen.get(key))
        self.assertEqual(state['page'], 'unknown')

    def test_result_page_accepts_tight_title_box_when_wide_box_reads_ornament_d(self):
        frame = SimpleNamespace(shape=(1080, 1920, 3))
        task = SimpleNamespace(config={'领取次数': 0, '通关后进入下一关': True, '当前关为末关': False})

        def fake_text(_frame, _task, box):
            if box == (798, 146, 1122, 259):
                return 'D竞秘成功'
            if box == (880, 175, 1048, 225):
                return '竞秘成功'
            return ''

        with patch.object(vine, '_text', side_effect=fake_text), \
             patch('src.daily_flow.modules.vine_skip.result_action', return_value='skip'):
            state = vine._result(frame, task, lambda key, *a, **k: None)
        self.assertEqual(state, {'page': 'skip_reward', 'label': '跳过行程奖励', 'click': (799, 989)})

    def test_real_win_summary_screenshot_replay_if_provided(self):
        path = os.environ.get('OKSP_VINE_WIN_SUMMARY_FRAME')
        if not path or not Path(path).is_file():
            self.skipTest('需要本机红藤通关统计页截图路径 OKSP_VINE_WIN_SUMMARY_FRAME')
        import cv2
        import numpy as np
        from ok.feature.FeatureSet import FeatureSet
        from onnxocr.onnx_paddleocr import ONNXPaddleOcr
        from src.daily_flow.template_match import Feature, unique_hit

        raw = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        frame = raw if raw.shape[:2] == (1080, 1920) else raw[52:1132, 2:1922]
        self.assertEqual(frame.shape[:2], (1080, 1920))
        fs = FeatureSet(debug=False, coco_json='assets/features.json', template_folder='assets/templates',
                        default_horizontal_variance=0, default_vertical_variance=0, default_threshold=0)
        fs.check_size(frame)
        ocr_lib = ONNXPaddleOcr(use_angle_cls=False, use_gpu=False, use_openvino=True)

        class LocalTask:
            def ocr(self, frame=None, threshold=0.82, **kw):
                out = []
                for line in (ocr_lib.ocr(frame) or []):
                    for item in (line or []):
                        txt, sc = item[1]
                        if sc >= threshold:
                            out.append(SimpleNamespace(name=txt, confidence=sc))
                return out

        def hit(name, x, y, r, b, threshold=.90):
            return unique_hit(frame, fs, Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080)), threshold)

        state = vine.Player().step(frame, LocalTask(), hit)
        self.assertEqual(state['page'], 'win_summary')
        self.assertEqual(state['click'], (960, 1004))
        self.assertEqual(state['label'], '竞秘成功 · 点击空白继续')


if __name__ == '__main__':
    unittest.main()
