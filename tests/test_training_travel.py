"""用仓库模板拼出历练列表、地图和入口，不用游戏截图。"""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import patch

import cv2
import numpy as np

from src import resolution, template_scale
from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.modules import training_nav, training_run as run

try:
    from ok.feature.FeatureSet import FeatureSet
except Exception:  # 没装 OK 运行库
    FeatureSet = None

ASSETS = Path(__file__).resolve().parents[1]/'assets'


@skipIf(FeatureSet is None, '需要 OK 运行库')
class TravelTest(TestCase):
    @classmethod
    def setUpClass(cls):
        template_scale.install()
        cls.addClassCleanup(template_scale.uninstall)
        cls.fs = FeatureSet(False, str(ASSETS/'features.json'), 0, 0, template_folder=str(ASSETS/'templates'))

    def setUp(self):
        self.addCleanup(resolution._LAST_SOURCE.__setitem__, 0, resolution.source_size())
        self.frame = np.full((1080, 1920, 3), 44, np.uint8)
        self.fs.check_size(self.frame)
        window = SimpleNamespace(hwnd=1)
        executor = SimpleNamespace(feature_set=self.fs, method=SimpleNamespace(hwnd_window=window),
                                   check_enabled=lambda **kw: None)
        self.task = SimpleNamespace(executor=executor, config={'总超时（秒）': 120},
                                    check_exit_policy=lambda: None, ocr=lambda **kw: [])
        self.native = SimpleNamespace(size=(3840, 2160), hwnd_window=window, target=1, check=lambda: None)
        self.lease = SimpleNamespace(assert_valid=lambda: None)

    def plant(self, name, y=None):
        key = name if name == 'hud_h' else 'training_'+name
        path = next((ASSETS/'templates').glob('sp_auto_'+key+'_1920x1080_*.png'))
        x, top = map(int, path.stem.split('_')[-2:])
        y = top if y is None else y
        tile = cv2.imread(str(path))
        area = self.frame[y:y+tile.shape[0], x:x+tile.shape[1]]
        area[:] = tile
        return area

    def read(self, frame, navigable=False):
        template_scale._learned.clear()
        image = resolution.normalize_frame(cv2.resize(frame, self.native.size, interpolation=cv2.INTER_CUBIC))
        session = run.open_session(self.task, self.native, self.lease, target=run.EXERCISE,
                                   settings=lambda: None, navigable=navigable)
        with patch.object(run, 'read_frame', lambda *a: image):
            return session.sample()

    def travel(self):
        self.frame[961:1013, 1420:1838] = 174, 210, 228
        for name in ('map', 'travel_cost', 'travel', 'direct_left', 'direct_right'):
            self.plant(name)

    def test_map_adjusts_to_the_whole_picture(self):
        self.travel()
        for name, f in [('调暗', cv2.convertScaleAbs(self.frame, alpha=.7)),
                        ('暖色', cv2.transform(self.frame, np.diag([.75, .92, 1.05]))),
                        ('伽马', cv2.LUT(self.frame, (255*(np.arange(256)/255)**1.4).astype('uint8')))]:
            with self.subTest(name=name):
                self.assertEqual(self.read(f).page, 'travel')

    def test_local_dimming_grey_and_transitions_are_not_clickable(self):
        self.travel()
        for x, r in [(1410, 1840), (1710, 1790), (1565, 1690)]:
            dim = self.frame.copy()
            dim[960:1014, x:r] = dim[960:1014, x:r]*(.9 if x == 1410 else .5)
            with self.subTest(x=x):
                view = self.read(dim)
                self.assertEqual(view.page, 'unknown')
                self.assertIn('字太淡' if x == 1565 else '亮区', view.detail)
        grey = self.frame.copy()
        button = grey[960:1014, 1410:1840]
        button[:] = cv2.cvtColor(button, cv2.COLOR_BGR2GRAY)[:, :, None]
        faded = cv2.addWeighted(self.frame, .5, np.full_like(self.frame, 160), .5, 0)
        for name, f in [('发灰', grey), ('底色', faded)]:
            with self.subTest(name=name):
                view = self.read(f)
                self.assertEqual(view.page, 'unknown')
                self.assertIn(name, view.detail)

    def test_price_edges_after_upscaling_do_not_hide_the_button(self):
        self.travel()
        for size in resolution.RESIZE_TO:
            self.native.size = size
            with self.subTest(size=size):
                self.assertEqual(self.read(cv2.convertScaleAbs(self.frame, alpha=.7)).page, 'travel')

    def test_other_actions_block_even_a_partly_visible_travel_button(self):
        self.travel()
        for name in ('nearby', 'track'):
            with self.subTest(name=name):
                saved = self.frame.copy()
                self.plant(name)
                self.assertEqual(self.read(self.frame).page, 'unknown')
                self.frame = saved
        self.plant('nearby')
        self.plant('track')
        with self.assertRaises(run.TargetUnavailable):
            self.read(self.frame)

    def test_bright_settings_do_not_hide_dimming_or_a_half_faded_page(self):
        self.travel()
        bright = cv2.convertScaleAbs(self.frame, alpha=1.3)
        self.assertEqual(self.read(bright).page, 'travel')
        bright[960:1014, 1410:1840] = cv2.convertScaleAbs(bright[960:1014, 1410:1840], alpha=.9)
        contrast = cv2.addWeighted(self.frame, 1.2, self.frame, 0, -25.6)
        faded = cv2.addWeighted(contrast, .5, np.full_like(contrast, 255), .5, 0)
        for name, f in [('按钮变暗', bright), ('底色', faded)]:
            with self.subTest(name=name):
                view = self.read(f)
                self.assertEqual(view.page, 'unknown')
                self.assertIn(name, view.detail)

    def test_tint_does_not_make_a_grey_button_active(self):
        self.travel()
        mono = cv2.cvtColor(self.frame, cv2.COLOR_BGR2GRAY)
        self.assertEqual(self.read(cv2.cvtColor(mono, cv2.COLOR_GRAY2BGR)).page, 'travel')
        self.frame[960:1014, 1410:1840] = mono[960:1014, 1410:1840, None]
        for tint in [(.75, .92, 1.05), (1.05, .95, .8)]:
            with self.subTest(tint=tint):
                view = self.read(cv2.transform(self.frame, np.diag(tint)))
                self.assertEqual(view.page, 'unknown')
                self.assertIn('发灰', view.detail)

    def test_missing_price_text_ends_and_partial_title(self):
        self.travel()
        for name, part in [('travel_cost', '标价'), ('travel', '快速移动'), ('direct_left', '左端'),
                           ('direct_right', '右端'), ('map', '副本名')]:
            with self.subTest(name=name):
                self.plant(name)[:] = 44
                view = self.read(self.frame, navigable=True)
                self.assertEqual(view.page, 'unknown')
                self.assertIn(part, view.detail)
                self.plant(name)
        self.plant('map')[:] = 44
        for text in ('实战锻', '无关文字', run.EXERCISE):
            self.task.ocr = lambda **kw: [SimpleNamespace(name=text, x=1, y=1, width=4, height=4)]
            view = self.read(self.frame)
            self.assertEqual(view.page, 'travel' if text == run.EXERCISE else 'unknown')
            self.assertEqual(text in view.detail, text == '实战锻')

    def test_list_tab_with_coloured_background_still_needs_active_decoration(self):
        self.frame[440:480, 810:905] = 240
        for name in ('heading', 'book', 'catalog_price', 'go'):
            self.plant(name)
        tab = self.plant('prep_entry')
        tab[:, :, 0] = 255-tab[:, :, 0]
        self.assertIn('分类', self.read(self.frame).detail)
        self.plant('catalog_active', 392)
        self.assertEqual(self.read(self.frame).page, 'list')

    def test_prompt_needs_both_parts_even_when_the_gate_is_behind_it(self):
        self.plant('hud_h')
        self.assertIn('入口', self.read(self.frame).detail)
        self.plant('gate')
        self.assertEqual(self.read(self.frame).page, 'gate_walk')
        for name, missing in [('start', '交互键'), ('interact', '开启历练')]:
            self.plant(name)
            view = self.read(self.frame)
            self.assertEqual(view.page, 'unknown')
            self.assertIn(missing, view.detail)
            self.plant(name)[:] = 44
        self.plant('start')
        self.plant('interact')
        self.assertEqual(self.read(self.frame).page, 'open_prompt')


class EntranceTest(TestCase):
    def setUp(self):
        self.log = {}
        self.task = SimpleNamespace(config={run.ALLOW: True, run.RATE: run.SINGLE},
                                    sleep=lambda _: None, info_set=self.log.__setitem__)
        self.journal = SimpleNamespace(assert_clear=lambda: None)

    def test_timeout_keeps_the_reason_in_the_message_and_log_without_repeating_input(self):
        actions = []
        native = SimpleNamespace(click_client=lambda name, *a: actions.append(name))
        for start, detail, missing in [('list', '没认出快速移动的标价', '标价'),
                                       ('list', '', '标价和快速移动按钮'),
                                       ('travel', '', '左上角按键和开启提示'),
                                       ('travel', '没认出入口的副本名或分类', '入口的副本名')]:
            for daily in ((True, False) if start == 'list' else (False,)):
                with self.subTest(start=start, daily=daily, missing=missing):
                    actions.clear()
                    self.log.clear()

                    def sample(reward):
                        return run.Scene(detail=detail) if actions else run.Scene(start, (800, 400), 90)

                    with patch.object(run, 'monotonic', side_effect=range(100)), \
                         self.assertRaises(run.TrainingSkip if daily else RuntimeError) as stopped:
                        run.execute(self.task, native, None, self.journal, sample, lambda: None, direct_only=daily)
                    reason = str(stopped.exception)
                    self.assertIn(missing, reason)
                    self.assertEqual(self.log['历练导航'], reason)
                    original = known_cause(reason.split('（')[0])
                    self.assertEqual(known_cause(reason).kind, original.kind)
                    self.assertEqual(known_cause(reason).action, original.action)
                    self.assertEqual(actions, ['training_'+start])

    def test_arrival_timeout_with_the_dungeon_name_keeps_its_kind(self):
        reason = '传送后未找到「实战锻炼」的入口或开启提示（看到了交互键，没认出开启历练）'
        self.assertEqual(known_cause(reason).kind, Kind.TIMEOUT)
        self.assertEqual(known_cause(reason).reason, reason)

    def test_unstable_target_is_not_reported_as_missing(self):
        views = iter(run.Scene('travel', (1600+x, 986)) for x in (0, 10, 0, 10, 0))
        with patch.object(run, 'monotonic', side_effect=range(10)), \
             self.assertRaisesRegex(RuntimeError, '没能连续确认') as stopped:
            run.execute(self.task, None, None, self.journal, lambda _: next(views), lambda: None)
        self.assertEqual(self.log['历练导航'], str(stopped.exception))

    def test_approach_limit_names_the_missing_prompt_and_stops_walking(self):
        actions = []
        native = SimpleNamespace(activity_keys=lambda keys, *a: actions.append(keys))
        with self.assertRaisesRegex(RuntimeError, '没看到开启历练') as stopped:
            run.execute(self.task, native, None, self.journal,
                        lambda _: run.Scene('gate_walk'), lambda: None)
        self.assertEqual(actions, [('w',)]*18)
        self.assertEqual(self.log['历练导航'], str(stopped.exception))
        self.assertIsNotNone(known_cause(str(stopped.exception)))

    def test_prepare_keeps_the_last_reading(self):
        view = run.Scene(detail='没认出历练分类或副本卡片')
        with patch.object(training_nav, 'monotonic', side_effect=(0, 0, 9)), \
             self.assertRaisesRegex(run.TrainingSkip, view.detail) as stopped:
            training_nav.prepare(self.task, None, None, None, lambda: view, lambda: None)
        self.assertEqual(self.log['历练导航'], str(stopped.exception))
        self.assertIsNotNone(known_cause(str(stopped.exception)))
