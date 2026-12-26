import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.daily_flow.key_runtime import check_key_runtime, hold_keys
from src.daily_flow.activities import (
    continuation, point_allowed, result_route, run_activity,
)
from src.daily_flow.actions import acquire_window_lease


class ActivityCases(unittest.TestCase):
    def test_repeat_is_bounded_and_conflicts_stop(self):
        end = dict(page='result', won=True, next=None, last=None, again=(964,984))
        self.assertIsNone(continuation(end, True, 5, False))
        self.assertIsNone(continuation(end, True, 0, True))
        self.assertIsNone(continuation(dict(end, won=False), True, 4, True))
        self.assertIsNone(continuation(dict(end, last=False), True, 4, True))
        self.assertEqual(continuation(end, True, 4, True), ('重新挑战',(964,984)))
        step = dict(end, next=(400,900))
        self.assertEqual(continuation(step, True, 3, False), ('下一关',(400,900)))
        self.assertIsNone(continuation(step, False, 3, False))
        self.assertIsNone(continuation(step, True, 3, True))

    def test_no_claim_or_shop_purchase(self):
        self.assertTrue(point_allowed('vine','shop',(1185,963)))
        for page in ('shop','hand','unknown','result'):
            for point in ((1315,988),(740,947)):
                self.assertFalse(point_allowed('vine',page,point))
        self.assertFalse(point_allowed('coffee','beans',(1295,989)))
        self.assertFalse(point_allowed('riding', 'setup', (1500, 960)))  # 旧按钮中心也不能点
        self.assertTrue(point_allowed('vine', 'hand', (1353, 965)))  # 第九张
        self.assertTrue(point_allowed('vine', 'hand', (569, 938)))
        self.assertFalse(point_allowed('vine', 'hand', (1353, 692)))

    def test_releases_all_keys_if_one_release_fails(self):
        events = []

        def release(key):
            events.append('-'+key)
            if key == 'a':
                raise RuntimeError('release failed')

        fake = SimpleNamespace(press=lambda key: events.append('+'+key), release=release)
        with self.assertRaisesRegex(RuntimeError, 'release failed'):
            hold_keys(lambda k: (fake, k), ('w', 'a'), 0, lambda: None)
        self.assertEqual(events, ['+w', '+a', '-a', '-w'])

    def test_pause_inside_key_hold_never_blocks(self):
        for who in ('task', 'executor'):
            executor = SimpleNamespace(paused=False, check_enabled=Mock())
            task = SimpleNamespace(paused=False, executor=executor)
            fake = Mock()
            fake.press.side_effect = lambda _: setattr(task if who == 'task' else executor, 'paused', True)
            with self.assertRaisesRegex(RuntimeError, '暂停'):
                hold_keys(lambda k: (fake,k), ('space',), .95, lambda: check_key_runtime(task))
            executor.check_enabled.assert_called_once_with(check_pause=False)
            fake.release.assert_called_once_with('space')

    def test_last_detection_independent_of_advance_and_next_must_match(self):
        end = dict(page='result', won=True, next=None, last=None, again=(964,984))
        def hit(name, x, y, r, b, threshold):
            if name == 'vine_next_stage':
                self.assertEqual((x,y,r,b), (460,912,1460,1040))
                return None
            return (850, 194)
        self.assertEqual(result_route(end, 'vine', hit, False, 2, False), ('重新挑战',(964,984)))
        self.assertIsNone(result_route(dict(end, last=False), 'vine', hit, True, 2, True))
        self.assertIsNone(result_route(dict(end, next=(410,90)), 'vine', hit, True, 2, False))

    def simulate(self, views, mode='coffee', *, options=None, clock=None, settings=None):
        window = SimpleNamespace(hwnd=5)
        native = SimpleNamespace(hwnd_window=window, target=5, size=(1920,1080), check=Mock(),
                                 click_client=Mock(), activity_keys=Mock())
        executor = SimpleNamespace(method=SimpleNamespace(hwnd_window=window),
                                   feature_set=Mock(), _last_frame_time=0)
        def next_frame():
            executor._last_frame_time += 1
            return SimpleNamespace(shape=(1080,1920,3))
        config = {'总超时（秒）': 120, '末关额外次数': 0, '当前关为末关': False, '通关后进入下一关': False}
        config.update(settings or {})
        task = SimpleNamespace(executor=executor, next_frame=next_frame, config=config,
                               info_set=Mock(), sleep=Mock(), vine_retry=options or {})
        if clock is not None:
            task.sleep.side_effect = lambda seconds: setattr(clock, 'now', clock.now+seconds)
        player = SimpleNamespace(chapter=(1,8) if mode == 'vine' else None, receipts=0)
        script = iter(views) if not callable(views) else None
        awaiting, shown = [], [None]

        def submitted(key, point, *args):
            # 记录出牌或弃牌提交（按钮 y=692）时的计数，不记录画面。
            if key == 'activity_hand' and point[1] == 692 and shown[0]:
                counter = 'plays' if shown[0].get('action') == 'play' else 'discards'
                awaiting[:] = [(counter, shown[0].get(counter))]
        native.click_client.side_effect = submitted

        def step(*args):
            state = views(*args) if script is None else next(script)
            if state.get('page') == 'hand':
                if awaiting and type(awaiting[0][1]) is int and state.get(awaiting[0][0]) == awaiting[0][1] - 1:
                    # 与真实 vine.Player 一致：提交后对应次数减一的手牌页才表示回执已确认，每手只加一次（#146）。
                    awaiting.clear()
                    player.receipts += 1
                shown[0] = state
            return state
        player.step = step
        with acquire_window_lease() as lease:
            result = run_activity(task, native, lease, SimpleNamespace(assert_clear=Mock()),
                                  mode, lambda: player, ())
        return native,result

    def test_no_second_click_without_receipt(self):
        click = {'page':'beans','label':'小杯','click':(1506,503)}
        end = {'page':'result','won':True,'again':(960,987)}
        native,status = self.simulate([click,click,click,click,{'page':'transition'},click,click,end])
        self.assertIn('结算',status)
        self.assertEqual(native.click_client.call_count,1)
        native.activity_keys.assert_not_called()
        native,_ = self.simulate([end])
        native.click_client.assert_not_called()

    def test_vine_challenge_waits_then_rechecks_before_single_click(self):
        challenge = dict(page='challenge', click=(1681,940), label='挑战红蔷薇')
        done = dict(page='stuck', label='结束')
        native, _ = self.simulate([challenge, dict(page='transition'), done], 'vine')
        native.click_client.assert_not_called()
        native, _ = self.simulate([challenge]*5+[done], 'vine')
        native.click_client.assert_called_once()
        self.assertEqual(native.click_client.call_args.args[:2], ('activity_challenge', (1681,940)))

    def test_tutorial_dismissed_once_and_win_stops_before_reward(self):
        tutorial = dict(page='tutorial', click=(960,1010), label='红藤秘弈-内幕交换 · 确定')
        settle = dict(page='win_settle', click=(700,970), label='竞秘成功 · 结算')
        summary = dict(page='win_summary', click=(960,1004), label='竞秘成功 · 点击空白继续')
        reward = dict(page='result', won=True, again=None)
        native,status = self.simulate([tutorial]*4+[settle]*3+[summary]*3+[reward], 'vine')
        self.assertIn('结算',status)
        self.assertEqual([c.args[1] for c in native.click_client.call_args_list],
                         [(960,1010), (700,970), (960,1004)])
        native,_ = self.simulate([tutorial, reward], 'vine')
        native.click_client.assert_not_called()

    def test_vine_free_progress_skips_exits_then_starts_only_unlocked_stage(self):
        skip = dict(page='skip_reward', label='跳过行程奖励', click=(799,989))
        leave = dict(page='exit_win', label='退出结算，前往下一关', click=(799,989))
        self.assertFalse(point_allowed('vine', 'skip_reward', (1213,989)))
        self.assertFalse(point_allowed('vine', 'exit_win', (1213,989)))
        challenge = dict(page='challenge', label='挑战红蔷薇', click=(1681,940))
        stage = dict(page='stage', label='开始竞秘', click=(1668,988))
        choices = {'领取次数':0, '通关后进入下一关':True}
        views = [skip]*4+[leave]*3+[challenge]*2
        with patch('src.daily_flow.modules.vine_progress.next_stage_ready', side_effect=[False, True, True]):
            native,_ = self.simulate(views+[stage]*3+[dict(page='stuck',label='结束')],
                                     'vine', settings=choices)
        self.assertEqual([c.args[0] for c in native.click_client.call_args_list],
                         ['activity_skip_reward','activity_exit_win','activity_challenge','activity_stage'])
        clock = SimpleNamespace(now=0.)
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now), \
                patch('src.daily_flow.modules.vine_progress.next_stage_ready', return_value=False):
            native,status = self.simulate(views+[stage]*40, 'vine', settings=choices, clock=clock)
        self.assertIn('未确认选中',status)
        self.assertEqual(native.click_client.call_count,3)
        for disabled in ({'领取次数':1}, {'通关后进入下一关':False}, {'当前关为末关':True}):
            native,_ = self.simulate([skip]*2,'vine',settings={**choices, **disabled})
            native.click_client.assert_not_called()

    def test_vine_selects_next_row_once_then_waits_for_verified_start(self):
        skip = dict(page='skip_reward', label='跳过行程奖励', click=(799,989))
        leave = dict(page='exit_win', label='退出结算，前往下一关', click=(799,989))
        challenge = dict(page='challenge', label='挑战红蔷薇', click=(1681,940))
        stage = dict(page='stage', label='开始竞秘', click=(1668,988))
        choices = {'领取次数':0, '通关后进入下一关':True}
        views = [skip]*4+[leave]*3+[challenge]*2+[stage]*4+[dict(page='stuck',label='结束')]
        with patch('src.daily_flow.modules.vine_progress.next_stage_ready', side_effect=[False,False,True,True]), \
                patch('src.daily_flow.modules.vine_progress.next_stage_selection', return_value=(180,290)):
            native,_ = self.simulate(views,'vine',settings=choices)
        self.assertEqual([call.args[:2] for call in native.click_client.call_args_list],[
            ('activity_skip_reward',(799,989)),('activity_exit_win',(799,989)),
            ('activity_challenge',(1681,940)),('vine_next_stage_row',(180,290)),
            ('activity_stage',(1668,988))])

    def test_vine_retry_only_same_unselected_card_and_never_submit(self):
        cards = ('9B','9G','7B','6R','5B','5G','4R','3B')
        pick = dict(page='hand', label='选择第3张', click=(801,965), cards=cards,
                    selected=(), plays=4, discards=3, action='play')
        done = dict(page='stuck',label='结束')
        for options,limit in [({},3), ({'红藤重试次数':0},3), ({'红藤重试次数':1},1)]:
            # 模拟稳定画面停留，每次读钟推进 0.1 秒。
            with patch('src.daily_flow.activities.monotonic',side_effect=(n/10 for n in range(500))):
                native,_ = self.simulate([pick]*24+[done],'vine',options=options)
            self.assertEqual([c.args[1] for c in native.click_client.call_args_list],
                             [(801,965)]+[(801,938)]*limit)
        for action,point in [('play',(1117,692)),('discard',(601,692))]:
            submit = dict(pick,label=action,action=action,selected=(2,),click=point)
            with patch('src.daily_flow.activities.monotonic',side_effect=(n/10 for n in range(500))):
                native,_ = self.simulate([submit]*18+[done], 'vine')
            native.click_client.assert_called_once()

    def test_machine_and_business_tab_cannot_activate_unrelated_keys(self):
        self.assertTrue(point_allowed('coffee','stage',(178,123)))
        self.assertFalse(point_allowed('coffee','stage',(368,124)))
        prompt = {'page':'enter','keys':('f',),'seconds':.06}
        fake, _ = self.simulate([prompt, prompt])
        self.assertEqual(fake.activity_keys.call_count, 1)
        self.assertEqual(fake.activity_keys.call_args.args[:2], (('f',), .06))
        fake, _ = self.simulate([dict(prompt, keys=('space',))])
        fake.activity_keys.assert_not_called()

    def test_vine_resume_and_round_confirmation_are_distinct(self):
        self.assertFalse(point_allowed('vine', 'stage', (1558, 989)))  # 未完成局的「结算」
        for label, x in [('继续游戏', 1777), ('开始竞秘', 1668)]:
            stage = dict(page='stage', label=label, click=(x, 988))
            start = dict(page='round', label='回合开始', click=(960,969))
            play = dict(page='hand', label='出牌·同族', action='play', plays=4, click=(1117,692))
            win = dict(page='round_win', label='回合胜利继续', click=(960,969))
            shop = dict(page='shop', label='下一回合', click=(1209,968))
            done = dict(page='stuck', label='停止')
            native,_ = self.simulate([stage]*3+[start]*2+[play]*2+[win]*4+[shop]*2+
                                     [start]*2+[play]*2+[done], 'vine')
            self.assertEqual([c.args[0] for c in native.click_client.call_args_list],
                             ['activity_'+k for k in ('stage','round','hand','round_win','shop','round','hand')])

    def test_reading_retries_never_click_a_partial_hand(self):
        partial = dict(page='unknown',reason='出牌或弃牌剩余次数未读全')
        for n in (1,3,5):
            native, result = self.simulate([partial]*(n+1),'vine', options={'红藤重新识别次数':n})
            self.assertIn(f'已重新识别 {n} 次', result)
            native.click_client.assert_not_called()
        pick = dict(page='hand', label='选择第2张', click=(691,965),selected=(),
                    cards=('aB','qR','qB','8Y','8B','6Y','5Y','2Y'),plays=1,discards=0)
        native,_ = self.simulate([partial,partial,pick,partial,pick,pick,dict(page='stuck',label='停止')],'vine')
        native.click_client.assert_called_once()

    def test_failure_stats_advance_once_without_retry_or_claim(self):
        summary = dict(page='loss_summary', label='竞秘失败 · 点击空白继续', click=(960,1004))
        end = dict(page='result', won=False)
        for prefix in ([], [dict(page='hand',click=(1117,692),label='出牌·散证',action='play',plays=1)]*2):
            native,_ = self.simulate(prefix+[summary]*5+[end], 'vine')
            keys = [c.args[0] for c in native.click_client.call_args_list]
            self.assertEqual(keys.count('activity_loss_summary'),1)
            self.assertNotIn('vine_claim', keys)
            self.assertNotIn('activity_result', keys)

    def test_failure_prompt_retry_only_while_same_statistics_visible(self):
        summary = dict(page='loss_summary', label='竞秘失败 · 点击空白继续', click=(960,1004))
        with patch('src.daily_flow.activities.monotonic',side_effect=(n/10 for n in range(500))):
            native,_ = self.simulate([summary]*14+[dict(page='result',won=False)],'vine',
                                     options={'红藤重试次数':1})
        self.assertEqual([c.args[:2] for c in native.click_client.call_args_list],
                         [('activity_loss_summary',(960,1004))]*2)

    def test_vine_reset_selection_is_not_an_action_receipt(self):
        for action, label, point, count in [('play', '出牌·散证', (1117,692), 'plays'),
                                            ('discard', '弃牌', (601,692), 'discards')]:
            before = dict(page='hand', action=action, cards=('aR','kG','qY','9B','8G','6Y','4R','2B'),
                          selected=(0,), label=label, click=point, plays=2, discards=2)
            reset = dict(before, selected=(), label='选择第1张', click=(581,965))
            end = dict(page='result', won=False)
            sequence = [before,before,reset,reset,before,before]
            native,_ = self.simulate(sequence+[end], 'vine')
            self.assertEqual(native.click_client.call_count, 1)
            next_hand = dict(reset, **{count: 1})
            native,_ = self.simulate(sequence+[next_hand,next_hand,end], 'vine')
            self.assertEqual([c.args[1] for c in native.click_client.call_args_list], [point, (581,965)])

    def test_vine_wave_animation_waits_without_spending_hand_rereads(self):
        # 真实反馈：出牌后人物挥手，手牌消失超过三次重识别的时间。
        cards = ('aR','kG','qY','9B','8G','6Y','4R','2B')
        partial = dict(page='unknown', reason='手牌未读全')
        done = dict(page='stuck', label='已继续')
        for action, point, counter in (
                ('play', (1117,692), 'plays'), ('discard', (601,692), 'discards')):
            with self.subTest(action=action):
                before = dict(page='hand', action=action, cards=cards, selected=(0,),
                              label=action, click=point, plays=4, discards=3)
                after = dict(before, selected=(), label='选择第1张', click=(581,965),
                             **{counter: before[counter]-1})
                clock = SimpleNamespace(now=0.)
                with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
                    native, result = self.simulate(
                        [before]*2+[partial]*60+[after]*2+[done], 'vine', clock=clock)
                self.assertEqual(result, '已继续')
                self.assertGreater(clock.now, 12)
                self.assertEqual([call.args[1] for call in native.click_client.call_args_list],
                                 [point, (581,965)])

    def test_vine_animation_can_end_at_round_win_instead_of_new_hand(self):
        before = dict(page='hand', action='play', label='出牌', click=(1117,692), plays=1)
        win = dict(page='round_win', label='回合胜利继续', click=(960,969))
        clock = SimpleNamespace(now=0.)
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
            native, result = self.simulate(
                [before]*2+[dict(page='unknown', reason='手牌未读全')]*45+
                [win]*2+[dict(page='stuck', label='已继续')], 'vine', clock=clock)
        self.assertEqual(result, '已继续')
        self.assertEqual([call.args[0] for call in native.click_client.call_args_list],
                         ['activity_hand', 'activity_round_win'])

    def test_vine_animation_timeout_stops_without_resubmitting(self):
        before = dict(page='hand', action='play', label='出牌', click=(1117,692), plays=3)
        for unread in (dict(page='unknown', reason='手牌未读全'), before):
            with self.subTest(page=unread['page']):
                clock = SimpleNamespace(now=0.)
                with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
                    native, result = self.simulate([before]*2+[unread]*250, 'vine', clock=clock)
                # #65：手牌长时间未读全时，追加 3 轮 × 4 秒只读复核，自提交起约 30 秒封顶；
                # 旧手牌未扣次数仍在原 18 秒处停止。
                if unread is before:
                    self.assertGreaterEqual(clock.now, 18)
                    self.assertLess(clock.now, 22)
                else:
                    self.assertGreaterEqual(clock.now, 30)
                    self.assertLess(clock.now, 30.5)
                self.assertIn('停止', result)
                native.click_client.assert_called_once()

    def test_vine_early_counter_change_does_not_resubmit_old_selection(self):
        cards = ('aR','kG','qY','9B','8G','6Y','4R','2B')
        for action, point, counter in (
                ('play', (1117,692), 'plays'), ('discard', (601,692), 'discards')):
            with self.subTest(action=action):
                before = dict(page='hand', action=action, cards=cards, selected=(0,),
                              label=action, click=point, plays=4, discards=3)
                old_selection = dict(before, **{counter: before[counter]-1})
                next_hand = dict(old_selection, selected=(), label='选择第1张', click=(581,965))
                clock = SimpleNamespace(now=0.)
                with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
                    native, result = self.simulate(
                        [before]*2+[old_selection]*40+[next_hand]*2+
                        [dict(page='stuck', label='已继续')], 'vine', clock=clock)
                self.assertEqual(result, '已继续')
                self.assertEqual([call.args[1] for call in native.click_client.call_args_list],
                                 [point, (581,965)])

    def test_vine_stale_hand_lost_near_18s_keeps_deadline_from_submit(self):
        before = dict(page='hand', action='play', label='出牌', click=(1117,692), plays=4)
        clock = SimpleNamespace(now=0.)
        # 接近 18 秒时，仍完整的旧手切换成控件全消失的动画页。
        views = [before]*2+[before]*205+[dict(page='unknown')]*150
        with patch('src.daily_flow.activities.monotonic', side_effect=lambda: clock.now):
            native, result = self.simulate(views, 'vine', clock=clock)
        self.assertIn('画面未恢复', result)
        # #65：旧手牌在临近 18 秒时才消失也不重置期限，仍按提交后 30 秒封顶。
        self.assertGreaterEqual(clock.now, 30)
        self.assertLess(clock.now, 30.3)
        native.click_client.assert_called_once()



class CoffeeNextKeyTest(unittest.TestCase):
    def test_unmarked_coffee_beans_space_is_rejected(self):
        cases = ActivityCases()
        state = {"page": "beans", "label": "下一步", "keys": ("space",), "seconds": .05}
        native, result = cases.simulate([state], "coffee")
        self.assertIn("按键与活动不匹配", result)
        native.activity_keys.assert_not_called()

    def test_marked_next_key_space_is_allowed_and_click_not_used(self):
        cases = ActivityCases()
        state = {"page": "beans", "label": "下一步", "keys": ("space",), "seconds": .05,
                 "next_key": True}
        native, result = cases.simulate([state, {"page": "stuck", "label": "结束"}], "coffee")
        self.assertEqual(native.activity_keys.call_count, 1)
        self.assertEqual(native.activity_keys.call_args.args[0], ("space",))
        self.assertEqual(native.activity_keys.call_args.args[1], .05)
        native.click_client.assert_not_called()
