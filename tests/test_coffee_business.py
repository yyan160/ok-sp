"""合成关卡、订单和按钮证据。不连接游戏，不发送输入。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, '需要本地 OpenCV 和 NumPy')
class BusinessTest(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules import coffee, coffee_reward
        self.c, self.reward = coffee, coffee_reward
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.task = NS(config={}, sleep=Mock(), info_set=Mock())
        self.p = coffee.Player()

    def step(self, *names):
        def hit(k, x, y, r, b, threshold=.9):
            if k[7:] in names:
                return (x+r)//2, (y+b)//2
        return self.p.step(self.frame, self.task, hit)

    def test_original_daily_start_and_peak_returns_to_daily(self):
        self.frame[101:142, 113:234] = 220
        self.frame[912:952, 1613:1725] = 220
        for mode in ('日常营业·未通关', '五杯速刷', '峰值营业'):
            self.task.config.update({'营业模式': mode, '允许五杯后提前结束经营': True})
            self.assertEqual(self.step('daily','active','stage','start')['label'],
                             '理论与实践 · 开始制作')
        self.assertNotIn('click', self.step('daily','active','peak_title','stage','start'))
        self.frame[101:142, 113:234] = 0
        self.frame[105:138, 368:468] = 220
        action = self.step('daily','daily_tab','peak_title','peak_tab','start')
        self.assertEqual(action['label'], '切换至日常营业')
        self.assertEqual(action['page'], 'stage')

    def test_selected_prerequisite_starts_only_with_bright_existing_button(self):
        self.frame[101:142, 113:234] = 220
        self.frame[912:952, 1613:1725] = 220
        markers = ('daily', 'active', 'start')
        self.task.ocr = Mock()
        for name in ('大胆的新尝试', '一点小小的挑战'):
            self.task.ocr.return_value = [NS(name=name)]
            view = self.step(*markers)
            self.assertEqual(view['page'], 'list')
            self.assertEqual(view['label'], f'{name} · 开始制作')
            self.assertEqual(self.task.ocr.call_args.kwargs['frame'].shape[:2], (188, 1148))
        for words in ([], ['需要通关前置关卡'], ['未知关卡'],
                      ['大胆的新尝试', '一点小小的挑战'], ['大胆的新尝试', '理论与实践']):
            self.task.ocr.return_value = [NS(name=w) for w in words]
            self.assertNotIn('click', self.step(*markers))
        self.task.ocr.return_value = [NS(name='大胆的新尝试')]
        self.assertNotIn('click', self.step(*markers, 'peak_title'))
        self.frame[912:952, 1613:1725] = 0
        self.assertNotIn('click', self.step(*markers))

    def test_selected_daily_tab_is_read_when_its_picture_scores_just_below(self):
        """实机 3840×2160：选中的「日常营业」整块最高 0.90，差一点没过，任务停在选关页。"""
        self.frame[101:142, 113:234] = 220
        self.frame[912:952, 1613:1725] = 220
        words = {'tab': ['日常营业'], 'stage': ['大胆的新尝试']}

        def ocr(frame, **_):
            # 放大两倍后标签是 132 高，关卡名是 188 高。
            return [NS(name=w) for w in words['tab' if frame.shape[0] == 132 else 'stage']]
        self.task.ocr = ocr
        self.assertEqual(self.step('daily', 'start')['label'], '大胆的新尝试 · 开始制作')
        self.assertNotIn('click', self.step('daily', 'start', 'peak_tab'))
        self.assertNotIn('click', self.step('daily', 'start', 'peak_title'))
        for tab in ([], ['峰值营业'], ['日常'], ['日常营业', '峰值营业']):
            words['tab'] = tab
            self.assertNotIn('click', self.step('daily', 'start'))
        words['tab'] = ['日常营业']
        self.frame[101:142, 113:234] = 60    # 没选中的标签是黑底，读出文字也不算
        self.assertNotIn('click', self.step('daily', 'start'))

    def test_dark_daily_tab_is_read_when_its_picture_scores_just_below(self):
        """实机 1280×720：打开时停在峰值营业，变暗的「日常营业」整块只有 0.88，切不回日常营业。"""
        peak = 'daily', 'peak_tab', 'peak_title', 'start'
        self.frame[105:138, 368:468] = 220
        self.task.ocr = Mock(return_value=[NS(name='日常营业')])
        view = self.step(*peak)
        self.assertEqual((view['page'], view['label']), ('stage', '切换至日常营业'))
        self.assertTrue(119 <= view['click'][0] <= 238 and 101 <= view['click'][1] <= 146)
        for words in ([], ['峰值营业'], ['日常']):
            self.task.ocr.return_value = [NS(name=w) for w in words]
            self.assertNotIn('click', self.step(*peak))
        self.task.ocr.return_value = [NS(name='日常营业')]
        self.assertNotIn('click', self.step('daily', 'peak_tab', 'start'))
        self.frame[105:138, 368:468] = 60    # 峰值营业没亮着：页面还在切换
        self.assertNotIn('click', self.step(*peak))

    def test_list_title_is_read_when_a_small_window_shifts_its_letters(self):
        """实机 1280×720：列表开着，标题「咖啡工坊」整块只有 0.87，等了 18 秒停下。"""
        self.frame[101:142, 113:234] = 220
        self.frame[912:952, 1613:1725] = 220
        page = 'active', 'stage', 'start'
        self.task.ocr = Mock(return_value=[NS(name='咖啡工坊')])
        self.assertEqual(self.step(*page)['label'], '理论与实践 · 开始制作')
        for words in ([], ['咖啡'], ['酒店经营']):
            self.task.ocr.return_value = [NS(name=w) for w in words]
            self.assertEqual(self.step(*page), {'page': 'unknown'})
        self.task.ocr = Mock(return_value=[NS(name='咖啡工坊')])
        self.frame[101:142, 113:234] = 60    # 没有亮着的营业标签：制作画面不为它多读字
        self.assertEqual(self.step(*page), {'page': 'unknown'})
        self.task.ocr.assert_not_called()

    def test_activity_dispatches_existing_start_once_for_selected_prerequisite(self):
        from src.daily_flow.activities import run_activity

        self.frame[101:142, 113:234] = 220
        self.frame[912:952, 1613:1725] = 220
        win = NS(hwnd=1)
        native = NS(hwnd_window=win, target=1, size=(1920, 1080),
                    check=Mock(), click_client=Mock())
        self.task.executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
        self.task.config.update({'总超时（秒）': 60, '末关额外次数': 0,
                                 '当前关为末关': False, '通关后进入下一关': False, '领取次数': 0})
        self.task.ocr = Mock(return_value=[NS(name='大胆的新尝试')])

        def next_frame():
            self.task.executor._last_frame_time += 1
            if self.task.executor._last_frame_time > 4:
                raise StopIteration
            return self.frame.copy()

        self.task.next_frame = next_frame
        hits = {'sp_auto_coffee_daily': (180, 60), 'sp_auto_coffee_active': (180, 110),
                'sp_auto_coffee_start': (1660, 934)}
        with patch('src.daily_flow.activities.unique_hit',
                   side_effect=lambda frame, fs, spec, threshold: hits.get(spec.name)):
            with self.assertRaises(StopIteration):
                run_activity(self.task, native, NS(assert_valid=Mock()), NS(assert_clear=Mock()),
                             'coffee', self.c.Player, ())
        native.click_client.assert_called_once()
        self.assertEqual(native.click_client.call_args.args[:2], ('activity_list', (1660, 934)))

    def test_campaign_runs_from_first_to_final_on_new_frames_without_paying(self):
        from src.daily_flow.activities import run_activity
        from src.daily_flow.modules.coffee_business import STAGES

        win = NS(hwnd=1)
        native = NS(hwnd_window=win, target=1, size=(1920, 1080),
                    check=Mock(), click_client=Mock())
        self.task.executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
        self.task.config.update({'总超时（秒）': 60, '末关额外次数': 0,
                                 '当前关为末关': False, '通关后进入下一关': True, '领取次数': 0})
        self.task.ocr = Mock(return_value=[])
        frames, tags = [], {}

        def add(phase, stage, unlocked, wins=0, keys=()):
            frame = np.zeros_like(self.frame)
            key = len(tags)+1
            frame[0, 0, 0] = key
            tags[key] = phase, stage, set(keys)
            if phase == 'list':
                frame[101:142, 113:234] = 220
                frame[912:952, 1613:1725] = 220
                for i in range(unlocked+1):
                    y = round(270 + 106.67*i)
                    frame[y-38:y+6, 280:337] = 220
                    for j, x in enumerate((97, 132, 168)):
                        frame[y-12:y+12, x-13:x+13, 1] = 230
                        if j == 0 and i < wins:
                            frame[y-12:y+12, x-5:x+5, 1] = 60
            frames.extend([frame] * 3)

        daily = ['daily','active','start']
        for stage in range(len(STAGES)):
            add('list', stage, stage, wins=stage,
                keys=daily + (['stage'] if stage == len(STAGES)-1 else []))
            add('play', stage, stage, keys=['beans','cups'])
            if stage < len(STAGES)-1:
                add('result', stage, stage, keys=['complete','skip'])
                # Old result persists after exit; runner must not repeat it.
                add('result', stage, stage, keys=['complete','skip'])
                add('list', stage, stage+1, wins=stage+1, keys=daily)
            else:
                add('result', stage, stage, keys=['complete','skip','claim','again','stars'])

        def next_frame():
            i = self.task.executor._last_frame_time
            self.task.executor._last_frame_time += 1
            return frames[i].copy()

        def read(frame, task, x, y, r, b):
            phase, stage, _ = tags[frame[0, 0, 0]]
            if x == 526:
                return (STAGES[stage],)
            if x == 73:
                return (STAGES[stage+1],)
            if x == 490:
                return ('跳过并退出',)
            return ()

        def match(frame, fs, spec, threshold):
            _, _, keys = tags[frame[0, 0, 0]]
            key = spec.name.removeprefix('sp_auto_coffee_')
            known = {'start': (1660, 934), 'skip': (620, 986),
                     'claim': (1298, 990), 'again': (960, 990)}
            return known.get(key, (100, 100)) if key in keys else None

        self.task.next_frame = next_frame
        with (patch.object(self.c, 'read_region_words', side_effect=read),
              patch('src.daily_flow.activities.unique_hit', side_effect=match)):
            status = run_activity(self.task, native, NS(assert_valid=Mock()), NS(assert_clear=Mock()),
                                  'coffee', self.c.Player, ())
        self.assertIn('末关', status)
        labels = [c.args[0] for c in native.click_client.call_args_list]
        self.assertEqual(labels, ['activity_list', 'activity_campaign_exit', 'activity_select']*6 +
                         ['activity_list'])
        self.assertTrue(all(c.args[1][0] in (230, 620, 1660) for c in native.click_client.call_args_list))

    def test_existing_unlock_without_current_win_does_not_progress(self):
        self.task.config.update({'通关后进入下一关': True, '领取次数': 0})
        self.p.after_click(dict(page='list', level=4, next_locked=False), self.task)
        self.step('beans', 'cups')
        self.assertNotIn('click', self.step('complete', 'skip'))
        self.assertIsNone(self.p.next_level)

    def test_two_button_reward_still_requires_price_and_receipt(self):
        hits = {'coffee_complete': (960, 199), 'coffee_claim': (1206, 988)}
        answers = [('营业完成', '经营评分'), ('跳过并退出',), ('260/300',), ('消耗:', '20'),
                   ('领取奖励',), ('1/1', '耗费空闲行程'), ('20000',)]

        def read():
            return self.reward.read_reward(self.frame, self.task, lambda k, *a: hits.get(k))

        with patch.object(self.reward, '_read', side_effect=answers):
            before = read()
        self.assertTrue(before.two_buttons)
        self.assertFalse(self.reward.verified(before, None))
        answers[3] = ('消耗:', '2')
        with patch.object(self.reward, '_read', side_effect=answers):
            self.assertIsNone(read())
        answers[3] = ('消耗:', '20')
        self.frame[925:952, 1240:1270, 2] = 220
        with patch.object(self.reward, '_read', side_effect=answers[:4]):
            self.assertIsNone(read())

    def run_views(self, views, *, result_label='重新挑战', **config):
        from src.daily_flow.activities import run_activity
        win = NS(hwnd=1)
        native = NS(hwnd_window=win, target=1, size=(1920,1080), point=None,
                    check=Mock(), click_client=Mock(), send_reward_esc=Mock(), center_cursor=Mock())
        ex = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)

        def next_frame():
            ex._last_frame_time += 1
            return self.frame.copy()

        self.task.config.update({'总超时（秒）': 60, '末关额外次数': 1, '当前关为末关': True,
                                 '通关后进入下一关': False, '领取次数': 0, **config})
        self.task.executor, self.task.next_frame = ex, next_frame
        self.task.ocr = Mock(return_value=[NS(name=result_label)])
        with patch.object(self.c.Player, 'step', side_effect=views):
            status = run_activity(self.task, native, NS(assert_valid=Mock()), NS(assert_clear=Mock()),
                                  'coffee', self.c.Player, ())
        return status, native

    def test_unclaimed_replay_is_explicitly_limited_and_no_cost(self):
        end = dict(page='result', won=True, layout='three', again=(960,990))
        views = [dict(page='beans'), end, end, dict(page='beans'), end]
        for settings in ({'当前关为末关': False}, {'末关额外次数': 0}):
            _, native = self.run_views(views, **settings)
            native.click_client.assert_not_called()
        _, native = self.run_views(views)
        native.click_client.assert_called_once()

    def test_legacy_paid_budget_does_not_carry_over_from_another_mode(self):
        with patch.object(self.reward, 'claim_once') as claim:
            status, native = self.run_views([], **{'营业模式':'峰值营业','领取次数':2})
        self.assertIn('未迁移', status)
        claim.assert_not_called()
        native.click_client.assert_not_called()

    def test_retained_daily_reward_retries_only_after_receipt(self):
        end = dict(page='result', layout='two', won=True)
        paid = dict(page='result', layout='paid', won=True, again=(1214,990))
        views = [dict(page='beans'), end, end, paid, paid, dict(page='beans'), end, end]
        with patch.object(self.reward, 'claim_once', return_value=20) as claim:
            status, native = self.run_views(views, **{'领取次数':2})
        self.assertEqual([c.args[-1] for c in claim.call_args_list], [40,20])
        native.click_client.assert_called_once()
        self.assertEqual(native.click_client.call_args.args[1], (1214,990))
        self.assertIn('2/2', status)

    def test_paid_coffee_still_waits_five_seconds_without_moving(self):
        end = dict(page='result', layout='two', won=True)
        paid = dict(page='result', layout='paid', won=True)
        times = iter((4.9, 5.1))
        now = 0.

        def sleep(seconds):
            nonlocal now
            if seconds == .12:
                now = next(times)

        self.task.sleep = sleep
        with patch('src.daily_flow.activities.monotonic', new=lambda: now), \
                patch.object(self.reward, 'claim_once', return_value=20) as claim:
            status, native = self.run_views([dict(page='beans'), end, end, paid, paid, paid], 领取次数=2)
        self.assertEqual(now, 5.1)
        self.assertEqual(status, '已核验领取 1/2，未确认重新挑战，停止')
        claim.assert_called_once()
        native.center_cursor.assert_not_called()
        native.click_client.assert_not_called()
