"""点了「开始制作」以后：没点上要补点，载入慢要等，开不了局要说出是哪一关、为什么。合成画面，不连接游戏。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.activities import run_activity
from src.daily_flow.failure import coffee_result, known_cause
from src.daily_flow.modules import coffee
from src.daily_flow.modules.coffee_business import STAGES

SWEET = STAGES.index('苦中亦有甜')
MARKS = {'list': ('daily', 'active', 'start'), 'locked': ('daily', 'active'),
         'making': ('beans', 'cups', 'fruit'), 'unread': ('beans', 'cups')}
POINTS = {'start': (1667, 932), 'fruit': (204, 270)}


class CoffeeStartTest(unittest.TestCase):
    def setUp(self):
        self.now, self.page, self.clicks, self.info = 0., '', [], []
        self.button = '开始制作'
        self.config = {'总超时（秒）': 1800, '末关额外次数': 0, '当前关为末关': False,
                       '通关后进入下一关': True, '领取次数': 0}

    def frame(self, page):
        frame = np.zeros((1080, 1920, 3), np.uint8)
        if page in ('list', 'locked'):
            frame[101:142, 113:234] = 220
            frame[912:952, 1613:1725] = 220
        if page in ('making', 'unread'):
            frame[337:352, 1446:1471] = 220
        return frame

    def hit(self, name):
        key = name.removeprefix('sp_auto_').removeprefix('coffee_')
        if key in MARKS.get(self.page, ()):
            return POINTS.get(key, (100, 100))

    def words(self, frame, task, x, *_):
        return {526: (STAGES[SWEET], '6'), 1560: (self.button,)}.get(x, ()) if self.page in ('list', 'locked') else ()

    def patches(self):
        return (patch('src.daily_flow.activities.monotonic', lambda: self.now),
                patch.object(coffee, 'monotonic', lambda: self.now),
                patch.object(coffee, 'read_region_words', self.words),
                patch.object(coffee, 'region_is', lambda *a: self.page == 'loading', create=True),
                patch('src.daily_flow.modules.activity_nav.observe', return_value=None),
                patch('src.daily_flow.activities.unique_hit', lambda f, fs, spec, threshold: self.hit(spec.name)))

    def starts(self):
        return [t for t, key, _ in self.clicks if key == 'activity_list']

    def play(self, world):
        """world(几秒了, 点过几次开始) 说出这时开着的画面。开始做第一杯就返回 None，停下就返回停止的那句话。"""
        win = NS(hwnd=1)
        native = NS(hwnd_window=win, target=1, size=(1920, 1080), point=None, check=Mock(),
                    click_client=lambda key, point, check: self.clicks.append((self.now, key, point)))
        ex = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)

        def next_frame():
            self.now += .05
            if self.clicks and self.clicks[-1][1] == 'activity_beans':
                raise StopIteration
            ex._last_frame_time = self.now
            self.page = world(self.now, len(self.starts()))
            return self.frame(self.page)

        def sleep(length):
            self.now += length

        task = NS(config=self.config, executor=ex, next_frame=next_frame, sleep=sleep, ocr=Mock(return_value=[]),
                  info_set=lambda key, value: self.info.append((self.now, key, str(value))))
        a, b, c, d, e, f = self.patches()
        with a, b, c, d, e, f:
            try:
                return run_activity(task, native, NS(assert_valid=Mock()), NS(assert_clear=Mock()),
                                    'coffee', coffee.Player, ())
            except StopIteration:
                return None

    def test_start_that_was_not_pressed_is_pressed_again(self):
        self.assertIsNone(self.play(lambda t, n: 'list' if n < 2 else 'making'))
        first, second = self.starts()
        self.assertGreaterEqual(second-first, 2)

    def test_list_fading_out_is_not_pressed_twice(self):
        self.assertIsNone(self.play(lambda t, n: 'list' if not n or t < self.starts()[0]+1.5 else 'making'))
        self.assertEqual(len(self.starts()), 1)

    def test_start_that_never_works_stops_with_the_level(self):
        status = self.play(lambda t, n: 'list')
        self.assertEqual(status, '「苦中亦有甜 · 开始制作」后界面未变化，已停止')
        self.assertEqual(len(self.starts()), 4)
        self.assertLess(self.now, 16)

    def test_slow_loading_is_waited_for(self):
        self.assertIsNone(self.play(lambda t, n: 'list' if not n else 'loading' if t < 60 else 'making'))
        self.assertEqual(len(self.starts()), 1)

    def test_loading_that_never_ends_stops(self):
        self.assertEqual(self.play(lambda t, n: 'loading' if n else 'list'), '咖啡工坊：等待「载入制作画面」状态变化超时')

    def test_level_that_cannot_start_says_which_and_why(self):
        self.button = '需要通关前置关卡'
        status = self.play(lambda t, n: 'locked')
        self.assertEqual(status, '「苦中亦有甜」开始不了，按钮上写着「需要通关前置关卡」，已停止')
        self.assertLess(self.now, 7)
        self.assertEqual(self.clicks, [])
        line = coffee_result(status).headline()
        self.assertIn('苦中亦有甜', line)
        self.assertIn('已解锁', line)

    def test_unknown_page_after_start_is_told_within_seconds(self):
        status = self.play(lambda t, n: 'rules' if n else 'list')
        told = [(t, text) for t, _, text in self.info if '说明页' in text]
        self.assertEqual(len(told), 1)
        self.assertIn('苦中亦有甜', told[0][1])
        self.assertLess(told[0][0]-self.clicks[0][0], 6)
        self.assertIn('未确认活动画面', status)

    def test_page_closed_by_the_player_goes_on(self):
        self.assertIsNone(self.play(lambda t, n: 'list' if not n else 'rules' if t < 12 else 'making'))

    def test_order_that_cannot_be_read_is_named(self):
        status = self.play(lambda t, n: 'unread' if n else 'list')
        self.assertEqual(status, '「苦中亦有甜 · 开始制作」后未确认活动画面（「苦中亦有甜」的订单没认全：未匹配咖啡豆），已停止')
        self.assertIn('「苦中亦有甜」的订单没认全：未匹配咖啡豆', coffee_result(status).headline())

    def test_unread_order_is_told_long_before_the_stop(self):
        self.play(lambda t, n: 'unread' if n else 'list')
        told = [(t, text) for t, key, text in self.info if key == '咖啡订单']
        self.assertEqual([text for _, text in told], ['「苦中亦有甜」的订单没认全：未匹配咖啡豆'])
        self.assertLess(told[0][0]-self.clicks[0][0], 6)

    def test_empty_row_between_two_customers_is_not_told(self):
        self.assertIsNone(self.play(lambda t, n: 'list' if not n else 'unread' if t < self.starts()[0]+3.5 else 'making'))
        self.assertEqual([text for _, key, text in self.info if key == '咖啡订单'], [])

    def test_unread_order_without_any_click_before(self):
        status = self.play(lambda t, n: 'unread')
        self.assertEqual(status, '未确认活动画面（订单没认全：未匹配咖啡豆），已停止')
        self.assertIn('订单没认全：未匹配咖啡豆', coffee_result(status).headline())

    def test_start_under_the_mouse_is_read(self):
        self.page = 'locked'    # 识别图没匹配上，字还读得出
        a, b, c, d, e, f = self.patches()
        with a, b, c, d, e, f:
            view = coffee.Player().step(self.frame('locked'), NS(config={}, ocr=Mock()), lambda name, *_, **k: self.hit(name))
        self.assertEqual((view['label'], view['click']), ('苦中亦有甜 · 开始制作', (1667, 932)))

    def test_next_level_that_stays_locked_is_named(self):
        for won, text in ((True, '列表里「苦中亦有甜」没有亮起或没认出来，已停止'),
                          (False, '「奶与咖的交织」没有通关，下一关还没解锁，已停止')):
            player = coffee.Player()
            player.campaign_level, player.next_level, player.campaign_won = SWEET-1, SWEET, won
            self.now, self.page = 0., 'list'
            a, b, _, d, e, f = self.patches()
            with (a, b, d, e, f, patch.object(coffee, 'read_region_words', lambda *_: (STAGES[SWEET-1],)),
                  patch.object(coffee, 'levels', return_value=([3, 3, 3], None))):
                task = NS(config=self.config, ocr=Mock())
                step = lambda: player.step(self.frame('list'), task, lambda name, *_, **k: self.hit(name))
                self.assertEqual(step()['page'], 'transition')
                self.now = 7
                self.assertEqual(step()['page'], 'transition')
                self.now = 9
                self.assertEqual(step(), {'page': 'stuck', 'label': text})
            self.assertIsNotNone(known_cause(text))


if __name__ == '__main__':
    unittest.main()
