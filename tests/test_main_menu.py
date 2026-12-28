"""用已有模板拼出主菜单两种布局，不读玩家截图。"""
from pathlib import Path
import unittest

from src.daily_flow import battle_mode, click_policy
from src.daily_flow.menu import TODO_LOCKED
from src.daily_flow.modules import pc_ui, training_nav
from src.daily_flow.template_match import Feature, unique_hit

try:
    import cv2
    import numpy as np
except ImportError:
    np = None

ASSETS = Path(__file__).resolve().parents[1] / 'assets'


@unittest.skipIf(np is None, '需要 OpenCV 和 NumPy')
class MainMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from ok.feature.FeatureSet import FeatureSet
        except ImportError:
            raise unittest.SkipTest('需要 OK 运行库')
        cls.features = FeatureSet(False, str(ASSETS / 'features.json'), 0, 0,
                                  template_folder=str(ASSETS / 'templates'))

    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)

    def add(self, name, point=None):
        path, = (ASSETS / 'templates').glob(f'sp_auto_{name}_1920x1080_*.png')
        x, y = point or map(int, path.stem.split('_')[-2:])
        template = cv2.imread(str(path))
        h, w = template.shape[:2]
        self.frame[y:y+h, x:x+w] = template

    def hit(self, name, x, y, r, b, threshold):
        spec = Feature('sp_auto_' + name, (x/1920, y/1080, r/1920, b/1080))
        return unique_hit(self.frame, self.features, spec, threshold)

    def read(self, mode='roam'):
        return pc_ui.read_pc(self.frame, None, self.features, mode)

    def test_locked_menu_still_has_the_other_entries(self):
        for name in ('menu_anchor', 'events_entry', 'mail_entry', 'pass_entry', 'settings_gear'):
            self.add(name)
        self.add('menu_label', (740, 468))
        for mode, key in (('signin', 'events_entry'), ('mail', 'mail_entry'), ('detective', 'pass_entry')):
            view = self.read(mode)
            self.assertEqual(view.page, pc_ui.MENU)
            self.assertIsNotNone(view.target(key))
        self.assertEqual(self.read(), pc_ui.page(pc_ui.MENU, payload=(TODO_LOCKED,)))
        self.assertEqual(battle_mode.classify(self.hit)[0], 'menu')
        scene = training_nav.navigation_scene(self.frame, None, self.features, self.hit)
        self.assertEqual((scene.page, scene.point), ('menu', None))

    def test_missing_or_covered_tile_alone_does_not_mean_locked(self):
        self.add('menu_anchor')
        self.add('menu_label')
        self.assertEqual(self.read(), pc_ui.Snapshot())
        self.add('events_entry')
        self.assertEqual(self.read(), pc_ui.page(pc_ui.MENU))
        self.add('menu_label', (740, 468))
        self.assertEqual(self.read(), pc_ui.page(pc_ui.MENU))
        self.add('close_text')
        self.assertEqual(self.read(), pc_ui.Snapshot())

    def test_unique_todo_follows_the_tile(self):
        self.add('menu_anchor')
        self.add('pass_entry')
        self.add('roam_entry', (628, 585))
        target = self.read().target('roam_entry')
        self.assertEqual(click_policy.check_reward(target.key, target.point), (669, 600))
        with self.assertRaises(RuntimeError):
            click_policy.check_reward(target.key, (669, 540))
        self.add('roam_entry')
        with self.assertRaisesRegex(RuntimeError, '多个匹配'):
            self.read()

    def test_other_pages_and_transitions_are_not_the_first_page(self):
        for marks in ((), ('settings_title', 'settings_close'), ('events_anchor', 'events_entry'),
                      ('menu_label',), ('hotel_prompt',), ('menu_anchor', 'mail_entry', 'menu_arrow'),
                      ('menu_anchor', 'pass_entry', 'hud_h', 'hud_tab', 'hud_esc')):
            self.frame.fill(0)
            for name in marks:
                self.add(name)
            for mode in ('signin', 'mail', 'roam', 'detective'):
                with self.subTest(marks=marks, mode=mode):
                    self.assertNotEqual(self.read(mode).page, pc_ui.MENU)
