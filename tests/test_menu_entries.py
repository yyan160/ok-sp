"""主菜单入口：字比模板大一点，或翻页箭头盖着「新」字。画面用已有模板拼，不含游戏截图。"""
from pathlib import Path
from types import SimpleNamespace
import unittest

import cv2
import numpy as np

from src.daily_flow.modules import pc_ui
from src.daily_flow.modules.menu_rewards import SECOND, AchievementModule
from src.daily_flow.modules.reward_types import MENU

try:
    from ok.feature.FeatureSet import FeatureSet
except ImportError as error:
    raise unittest.SkipTest(f'需要 OK 运行库：{error}')

ASSETS = Path(__file__).resolve().parents[1]/'assets'
ENTRIES = {'roam': 'roam_entry', 'signin': 'events_entry', 'mail': 'mail_entry', 'detective': 'pass_entry'}


class MenuEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.features = FeatureSet(False, str(ASSETS/'features.json'), 0, 0, template_folder=str(ASSETS/'templates'))
        cls.task = SimpleNamespace(ocr=lambda **_: [], info_set=lambda *_: None)

    def setUp(self):
        self.frame = np.full((1080, 1920, 3), 25, np.uint8)
        self.paste('menu_anchor')
        self.paste('menu_label')
        self.paste('events_entry')

    def paste(self, name, scale=1., mirror=False):
        path, = (ASSETS/'templates').glob(f'sp_auto_{name}_1920x1080_*.png')
        x, y = map(int, path.stem.split('_')[-2:])
        image = cv2.imdecode(np.fromfile(path, np.uint8), 1)
        if scale != 1:
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        h, w = image.shape[:2]
        if mirror:
            image, x = image[:, ::-1], 1920-x-w
        self.frame[y:y+h, x:x+w] = image
        return x, y, w, h

    def badge(self, x, y, w):
        """「新」字角标：盖住图标上面 9 行。"""
        self.frame[y-12:y+9, x+4:x+w+12] = (200, 225, 235)

    def read(self, mode):
        page_reader = AchievementModule.page_reader(mode) if mode == 'achievement' else None
        return pc_ui.read_pc(self.frame, self.task, self.features, mode, read_page=page_reader)

    def test_entries_drawn_three_percent_larger(self):
        for mode, key in ENTRIES.items():
            for scale in (1., 1.03, 1.035):     # 1.035 时原大只有 .82～.87
                self.setUp()
                x, y, w, h = self.paste(key, scale)
                with self.subTest(key=key, scale=scale):
                    view = self.read(mode)
                    self.assertEqual(view.page, MENU)
                    point = view.target(key).point
                    self.assertLessEqual(max(abs(point[0]-x-w/2), abs(point[1]-y-h/2)), 2)

    def test_a_moved_todo_tile_is_also_found_when_drawn_larger(self):
        """小格换了位置（#450），字又大 3%：点的仍是认出来的那一格。"""
        path, = (ASSETS/'templates').glob('sp_auto_roam_entry_1920x1080_*.png')
        image = cv2.imdecode(np.fromfile(path, np.uint8), 1)
        image = cv2.resize(image, None, fx=1.035, fy=1.035, interpolation=cv2.INTER_CUBIC)
        h, w = image.shape[:2]
        self.frame[585:585+h, 628:628+w] = image
        point = self.read('roam').target('roam_entry').point
        self.assertLessEqual(max(abs(point[0]-628-w/2), abs(point[1]-585-h/2)), 2)

    def test_a_much_larger_or_missing_word_is_still_refused(self):
        self.assertIsNone(self.read('roam').target('roam_entry'))
        self.paste('roam_entry', 1.12)
        self.assertIsNone(self.read('roam').target('roam_entry'))

    def test_arrow_under_the_new_badge(self):
        x, y, w, h = self.paste('menu_arrow', mirror=True)
        plain = self.read('achievement').target('menu_arrow').point
        self.badge(x, y, w)
        view = self.read('achievement')
        self.assertEqual(view.page, MENU)
        point = view.target('menu_arrow').point
        self.assertLessEqual(max(abs(a-b) for a, b in zip(point, plain)), 1)
        self.frame[y:y+h, x:x+w] = 25           # 只剩角标，没有箭头
        self.badge(x, y, w)
        self.assertIsNone(self.read('achievement').target('menu_arrow'))

    def test_back_arrow_on_the_second_page_under_the_badge(self):
        self.frame[:] = 25
        self.paste('menu_anchor')
        self.paste('achievement_entry')
        x, y, w, h = self.paste('menu_arrow')
        plain = self.read('achievement')
        self.assertEqual(plain.page, SECOND)
        self.badge(x, y, w)
        view = self.read('achievement')
        self.assertEqual(view.page, SECOND)
        self.assertLessEqual(abs(view.target('menu_back').point[1]-plain.target('menu_back').point[1]), 1)


if __name__ == '__main__':
    unittest.main()
