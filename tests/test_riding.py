"""骑着马时右下角多一行「自由观察」，Tab 高一格。画面用仓库内模板合成，不含游戏截图。"""
from types import SimpleNamespace as NS
import unittest

import cv2
import numpy as np

from src.daily_flow.battle_mode import classify
from src.daily_flow.key_vision import hud_key
from src.daily_flow.modules.pc_ui import HOME, read_pc
from src.daily_flow.template_match import Feature, unique_hit
from tests.test_training_reward_glow import template

ROW = 42


class Features:
    """只含几张真模板的识别图集，用 OpenCV 直接比。"""
    def __init__(self, *names):
        self.feature_dict = {'sp_auto_'+name: NS(mat=template(name)) for name in names}

    def check_size(self, frame):
        return True

    def feature_exists(self, name):
        return name in self.feature_dict

    def find_feature(self, frame, name, *, threshold, x, y, to_x, to_y, limit=2, **_):
        key = self.feature_dict[name].mat
        h, w = key.shape[:2]
        left, top = round(x*1920), round(y*1080)
        scores = cv2.matchTemplate(frame[top:round(to_y*1080), left:round(to_x*1920)], key, cv2.TM_CCOEFF_NORMED)
        _, best, _, at = cv2.minMaxLoc(scores)
        if best < threshold:
            return []
        px, py = left+at[0], top+at[1]
        return [NS(x=px, y=py, width=w, height=h, center=lambda: (px+w/2, py+h/2))]


class RidingTests(unittest.TestCase):
    def setUp(self):
        self.features = Features('hud_h', 'hud_alt', 'hud_tab')
        self.task = NS(info_set=lambda *_: None, ocr=lambda **_: [], executor=NS(feature_set=self.features))

    def street(self, tab_y, inner=False):
        frame = np.full((1080, 1920, 3), 90, np.uint8)
        for name, x, y in (('hud_h', 322, 41), ('hud_alt', 1812, 90), ('hud_tab', 1822, tab_y)):
            key = self.features.feature_dict['sp_auto_'+name].mat
            h, w = key.shape[:2]
            edge = 4 if inner and name == 'hud_tab' else 0
            frame[y+edge:y+h-edge, x+edge:x+w-edge] = key[edge:h-edge, edge:w-edge]
        return frame

    def world(self, frame):
        def hit(key, x, y, r, b, threshold):
            return unique_hit(frame, self.features, Feature('sp_auto_'+key, (x/1920, y/1080, r/1920, b/1080)), threshold)
        page = classify(hit, lambda: hud_key(frame, self.features), None, lambda: hud_key(frame, self.features, 'hud_tab'))
        return page == ('world', None), read_pc(frame, self.task, self.features, 'mail').page == HOME

    def test_tab_on_foot_and_on_horseback_is_the_street(self):
        for name, y in (('走路', 1026), ('骑马', 1026-ROW)):
            for inner in (False, True):
                with self.subTest(name, inner=inner):
                    self.assertEqual(self.world(self.street(y, inner)), (True, True))

    def test_tab_elsewhere_is_not(self):
        for y in (1026-2*ROW, 1026-3*ROW, 700):
            with self.subTest(y=y):
                self.assertEqual(self.world(self.street(y)), (False, False))


if __name__ == '__main__':
    unittest.main()
