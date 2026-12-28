import unittest
from unittest.mock import patch
from src.daily_flow.modules import vine
from tests.test_vine_recog import _frame, _hit


class VineTests(unittest.TestCase):
    def test_gray_card_keeps_its_slot_but_ordinary_unreadable_card_blocks_play(self):
        import numpy as np
        cards = ('aB','tB','9Y','8B','6B',vine.MASKED,'4R','4G')
        frame = _frame(cards)
        slot = frame[814:968,1086:1169]
        y,x = np.indices(slot.shape[:2])
        pattern = (102 + 40*np.sin(x*.35 + 1.5*np.sin(y*.14)))[:, :, None]
        def read():
            return vine.read_hand(frame, _hit(cards))
        slot[:] = pattern
        self.assertEqual(read(), (('aB','tB','9Y','8B','6B',vine.MASKED,'4R','4G'), ()))
        for fill in (0, 105, 235, (150,95,45)):
            slot[:] = fill
            self.assertIsNone(read())
        slot[:] = pattern
        slot[:60] = 255
        self.assertIsNone(read())

    def test_tutorial_ignores_illustration_but_requires_frame_title_and_confirm(self):
        import numpy as np
        frame = np.zeros((1080, 1920, 3), np.uint8)
        gold = (105, 192, 226)
        frame[202:207, 522:1401] = frame[702:707, 522:1401] = gold
        frame[206:705, 520:525] = frame[206:705, 1395:1400] = gold
        frame[985:1035, 810:1110] = gold
        task = type('Task', (), {'ocr': None})()
        def read(title='红藤秘弈-内幕交换', button='确定', notice=False):
            def text(frame, task, box):
                return {537:title, 896:button}.get(box[0], '')
            with patch.object(vine, '_text', side_effect=text):
                return vine.Player().step(frame, task, lambda key,*a,**kw: notice and key == 'vine_notice')
        for color in (0, 255):
            frame[214:696, 534:1388] = color
            self.assertEqual(read()['click'], (960,1010))
        for state in (read('其他活动'), read(button='购买'), read(notice=True)):
            self.assertNotIn('click', state)
        frame[202:207] = 0
        with patch.object(vine, '_text', return_value=''):
            self.assertFalse(vine.tutorial_title(frame, task))

    def test_final_choice_requires_victory_and_both_recorded_buttons(self):
        frame = type('Frame', (), {'shape': (1080,1920,3)})()
        seen = {'vine_win_banner', 'vine_win_clue'}
        def read(left, right):
            with patch.object(vine, '_text', side_effect=[left, right]):
                return vine.Player().step(frame, None, lambda key,*a,**kw: key in seen)
        self.assertEqual(read('结算', '红藤尽头')['click'], (700,970))
        self.assertNotIn('click', read('结算', '继续游戏'))
        self.assertNotIn('click', read('退出', '红藤尽头'))
        seen.remove('vine_win_clue')
        self.assertNotIn('click', read('结算', '红藤尽头'))

    def test_success_with_multiple_rewards_never_uses_default_quantity(self):
        with patch.object(vine, '_text', side_effect=['竞秘成功','15/15','领取奖励','消耗:75']):
            state = vine._result(None, None, lambda *a,**kw: None)
        self.assertEqual(state['page'], 'stuck')
        self.assertIn('已选 15/15 份、标价 75 点', state['label'])
        self.assertNotIn('click', state)

    def test_ninth_card_can_complete_best_hand_without_selecting_more_than_five(self):
        cards = 'aR kR qR jR tG 8B 6Y 4B tR'.split()
        action, chosen, kind, points = vine.choose(cards, 0, 1)
        self.assertEqual((action, chosen, kind), ('play', (0,1,2,3,8), '族中秘闻'))
        self.assertEqual(points, 1510)
        for size in (7, 12):
            with self.assertRaises(ValueError):
                vine.choose((cards+['2B', '3B', '4Y'])[:size], 1, 1)
        action, chosen, _, _ = vine.choose(cards, 3, 4, 5000)
        self.assertLessEqual(len(chosen), 5)
        self.assertTrue(all(0 <= i < 9 for i in chosen))

    def test_nine_hand_layout_uses_recorded_spacing_and_requires_complete_hand(self):
        expected = tuple(n+'G' for n in 'akqjt9876')
        frame = _frame(expected)
        regions = []
        def hit(name, *region, threshold):
            point = _hit(expected)(name, *region, threshold)
            if point:
                regions.append(region)
            return point
        cards, raised = vine.read_hand(frame, hit, 9)
        self.assertEqual(cards, tuple(n+'G' for n in 'akqjt9876'))
        self.assertEqual(raised, ())
        self.assertEqual([box[0]+33 for box in regions], [534+98*i for i in range(9)])
        self.assertIsNone(vine.read_hand(frame, hit, 12))
        self.assertIsNone(vine.read_hand(frame, _hit(expected[:-1]+('??',)), 9))

    def test_nine_card_player_requires_visible_count_and_maps_selection(self):
        import numpy as np
        frame = np.zeros((1080,1920,3), np.uint8)
        cards = tuple('aR kR qR jR tG 8B 6Y 4B tR'.split())
        visible = {'order','discard','play_off','p4','d3'}
        def hit(name, *args, **kwargs):
            return (1,1) if name.removeprefix('vine_') in visible else None
        with patch.object(vine, '_text', return_value='9/9'), \
             patch.object(vine, 'read_hand', return_value=(cards, ())) as read:
            view = vine.Player().step(frame, None, hit)
            self.assertEqual(view['click'], (569,965))
            self.assertEqual(view['hand_size'], 9)
            self.assertEqual(read.call_args.args[2], 9)
        with patch.object(vine, '_text', return_value='10/11'), patch.object(vine, 'read_hand') as read:
            self.assertNotIn('click', vine.Player().step(frame,None,hit))
            read.assert_not_called()

    def test_failed_summary_requires_both_stat_labels_and_blank_prompt(self):
        player = vine.Player()
        frame = type('F', (), {'shape': (1080,1920,3)})()
        seen = {'vine_failed','vine_summary_score','vine_summary_type','vine_summary_blank'}
        def step():
            return player.step(frame,None,lambda key,*a,**k: (960,1000) if key in seen else None)
        self.assertEqual(step()['click'], (960,1000))
        for key in tuple(seen):
            seen.remove(key)
            self.assertNotIn('click', step())
            seen.add(key)
        seen.add('vine_cost')
        self.assertNotIn('click',step())

    def test_last_play_clear_one_never_overrides_other_counts(self):
        markers = {'size', 'order', 'discard', 'play_off', 'd0', 'p1_clear'}
        cards = tuple('aB qR qB 8Y 8B 6Y 5Y 2Y'.split())
        frame = type('Frame', (), {'shape': (1080, 1920, 3)})()

        def hit(name, *region, **kw):
            if name == 'vine_p1_clear':
                self.assertEqual(region, (1235, 673, 1265, 710))
                self.assertGreaterEqual(kw['threshold'], .94)
            return (1, 1) if name.removeprefix('vine_') in markers else None

        def read(raised=()):
            with patch.object(vine, 'read_hand', return_value=(cards, raised)):
                return vine.Player().step(frame, None, hit)

        state = read()
        self.assertEqual((state['page'],state['discards'],state['plays'],state['action']),
                         ('hand',0,1,'play'))
        markers.add('p1')
        self.assertEqual(read()['plays'], 1)
        markers.remove('p1')
        markers.add('p2')
        self.assertEqual(read(), {'page': 'unknown', 'reason': '出牌或弃牌剩余次数未读全'})
        markers.remove('p2')
        markers.remove('d0')
        self.assertNotIn('click', read())
        markers.update(('d0','play'))
        self.assertNotIn('click', read((1,)))
        markers.remove('p1_clear')
        self.assertNotIn('click', read())

    def test_last_play_clear_one_relaxes_on_reread_pass_only(self):
        markers = {'size', 'order', 'discard', 'play_off', 'd0'}
        cards = tuple('aB qR qB 8Y 8B 6Y 5Y 2Y'.split())
        frame = type('Frame', (), {'shape': (1080, 1920, 3)})()

        def hit(name, *region, **kw):
            key = name.removeprefix('vine_')
            if key == 'p1_clear':
                return (1, 1) if kw['threshold'] <= .83 else None
            return (1, 1) if key in markers else None

        def read(read_pass):
            player = vine.Player()
            player.read_pass = read_pass
            with patch.object(vine, 'read_hand', return_value=(cards, ())):
                return player.step(frame, None, hit)

        self.assertEqual(read(0), {'page': 'unknown', 'reason': '出牌或弃牌剩余次数未读全'})
        state = read(1)
        self.assertEqual((state['page'], state['discards'], state['plays'], state['action']),
                         ('hand', 0, 1, 'play'))
        markers.add('p2')
        self.assertEqual(read(1), {'page': 'unknown', 'reason': '出牌或弃牌剩余次数未读全'})

    def test_challenge_rejects_moving_and_pressed_states(self):
        import numpy as np
        frame = np.zeros((1080,1920,3), np.uint8)
        markers = {'vine_title':(158,65), 'vine_rose':(375,391), 'vine_challenge':(1681,940)}
        def read():
            return vine.Player().step(frame,None,lambda key,*a,**kw:markers.get(key))
        self.assertNotIn('click',read())
        frame[916:965,1521:1828] = 210
        self.assertEqual(read()['click'],(1681,940))
        markers['vine_challenge']=(1681,942)
        self.assertNotIn('click',read())

    def test_challenge_pressed_state_after_click_is_rejected_on_the_same_player(self):
        import numpy as np
        frame = np.full((1080,1920,3), 210, np.uint8)
        markers = {'vine_title':(158,65), 'vine_rose':(375,391), 'vine_challenge':(1681,940)}
        player = vine.Player()
        def read():
            return player.step(frame,None,lambda key,*a,**kw:markers.get(key))
        state = read()
        self.assertEqual(state['click'],(1681,940))
        player.after_click(state)
        # 同一个 Player 连续读到按下状（偏 2 px）：点过挑战后不接受偏移命中。
        markers['vine_challenge']=(1681,942)
        for _ in range(4):
            self.assertNotIn('click',read())

    def test_stage_actions_require_distinct_layouts(self):
        class Frame:
            shape = (1080, 1920, 3)
            light = 230
            def __getitem__(self, region):
                return self
            def mean(self):
                return self.light
        frame = Frame()
        player = vine.Player()
        markers = {'vine_stage_title': (160, 69), 'vine_stage_rose': (585, 870),
                   'vine_stage_rules': (1512, 194)}
        def read():
            return player.step(frame, None, lambda name,*a,**kw: markers.get(name))
        markers['vine_stage_begin'] = (1668, 988)
        self.assertEqual(read(), {'page': 'stage', 'click': (1668, 988), 'label': '开始竞秘'})
        markers.update(vine_stage_progress=(1645,920), vine_stage_finish=(1557,988),
                       vine_stage_resume=(1777,988))
        self.assertNotIn('click', read())
        del markers['vine_stage_begin']
        self.assertEqual(read(), {'page': 'stage', 'click': (1777, 988), 'label': '继续游戏'})
        for name in tuple(markers):
            value = markers.pop(name)
            self.assertNotIn('click', read())
            markers[name] = value
        markers['vine_notice'] = (960, 411)
        self.assertEqual(read()['page'], 'stuck')
        self.assertNotIn('click', read())
        del markers['vine_notice']
        frame.light = 76
        self.assertNotIn('click', read())
        frame.light = 230
        markers['vine_stage_resume'] = (1557, 988)
        self.assertNotIn('click', read())

    def test_round_success_is_not_final_settlement_or_round_start(self):
        frame = type('Frame', (), {'shape': (1080, 1920, 3)})()
        markers = {key: (1,1) for key in ('win_banner','win_clue')}
        markers['blank'] = (962, 972)
        def read():
            def hit(name, *a, **kw):
                self.assertNotIn(name, ('vine_win_round', 'vine_win_ten'))
                return markers.get(name[5:])
            return vine.Player().step(frame, None, hit)
        self.assertEqual(read(), {'page': 'round_win', 'click': (962, 972), 'label': '回合胜利继续'})
        for name in tuple(markers):
            value = markers.pop(name)
            self.assertNotIn('click',read())
            markers[name] = value
        markers['items'] = (960,401)
        self.assertNotIn('click',read())
        markers.clear()
        markers.update(start=(419,520), goal=(1266,544), blank=(962,972))
        self.assertEqual(read()['page'], 'round')

    def test_round_success_requires_visible_bottom_continue_prompt(self):
        frame = type('Frame', (), {'shape': (1080,1920,3)})()
        for point in (None, (960, 500), (950, 940), (990, 972)):
            markers = {'win_banner': (450, 500), 'win_clue': (1378, 460), 'blank': point}
            state = vine.Player().step(frame, None, lambda key,*a,**kw: markers.get(key[5:]))
            self.assertNotIn('click', state)
        self.assertNotIn('vine_win_ten', vine.NEEDS)
        self.assertNotIn('vine_win_round', vine.NEEDS)

    def test_level_one_table_and_counted_cards(self):
        hands = [
            ('族中秘闻', 'aR kR qR jR tR', (100, 10), 1510, 5),
            ('四家族', 'aR aY aB aG kR', (80, 8), 992, 4),
            ('三二互证', 'aR aY aB kG kR', (60, 6), 678, 5),
            ('同族', 'kB 7B 6B 5B 2B', (50, 6), 480, 5),
            ('连环', 'kR qR jG tB 9Y', (40, 4), 356, 5),
            ('三方', 'aR kR kY kG qY', (40, 3), 210, 3),
            ('双发', '8R 8G qY qB 7G', (40, 2), 152, 4),
            ('成对', '8R 8G kY qB 7G', (30, 2), 92, 2),
            ('散证', 'aG 7B 6B 5B 2B', (10, 1), 21, 1),
        ]
        self.assertEqual(len(vine.VALUES), len(hands))
        for expected, cards, base, total, size in hands:
            with self.subTest(expected):
                self.assertEqual(vine.VALUES[expected], base)
                name, points, ids = vine.score(cards.split())
                self.assertEqual((name, points, len(ids)), (expected, total, size))
        self.assertEqual(vine.score('6B 5R 4B 3Y 2Y'.split())[1], 240)

    def test_eight_cards_no_duplicate_submission_or_discard_overdraft(self):
        cards = 'aG kB tG 9G 7B 6B 5B 2B'.split()
        self.assertEqual(vine.choose(cards, 0, 1), ('play', (1, 4, 5, 6, 7), '同族', 480))
        cards = 'aR kY qY jY 8Y 8G 7R 2G'.split()
        self.assertEqual(vine.choose(cards, 4, 4)[:2], ('discard', (0, 5, 6, 7)))
        self.assertEqual(vine.choose(cards, 4, 4, 20)[:2], ('play', (4, 5)))
        self.assertEqual(vine.choose(cards, 0, 4)[0], 'play')
        for invalid in (cards[:-1], cards+cards[:4]):
            with self.assertRaises(ValueError):
                vine.choose(invalid, 1, 1)

    def test_shop_and_results_never_claim_or_refresh(self):
        frame = type('Frame', (), {'shape': (1080, 1920, 3)})()
        player = vine.Player()
        buttons = {'vine_shop': (512, 248), 'vine_refresh': (748, 967)}
        def hit(name, *region, **kw):
            return buttons.get(name)
        self.assertEqual(player.step(frame, None, hit), {'page': 'unknown'})
        buttons['vine_next'] = (1209, 968)
        self.assertEqual(player.step(frame, None, hit)['click'], (1209, 968))
        buttons.clear()
        buttons.update(vine_items=(960, 408), vine_failed=(961, 201), vine_exit=(617, 986),
                       vine_again=(974, 988), vine_cost=(1301, 930))
        result = player.step(frame, None, hit)
        self.assertFalse(result['won'])
        self.assertEqual(result['again'], (974, 988))
        self.assertNotIn('click', result)
        del buttons['vine_cost']
        self.assertIsNone(player.step(frame, None, hit)['again'])
        del buttons['vine_failed']
        self.assertEqual(player.step(frame, None, hit), {'page': 'unknown'})
        with patch.object(vine, '_text', return_value='竞秘成功'):
            success = player.step(frame, None, hit)
            self.assertTrue(success['won'])
            self.assertIsNone(success['next'])
            self.assertIsNone(success['last'])
            self.assertNotIn('click', success)

    def test_selection_refreshes_before_submission(self):
        class Frame:
            shape = (1080, 1920, 3)
            def __getitem__(self, slices):
                self.dark = slices[1].start < 1000
                return self
            def mean(self):
                return 30 if self.dark else 220
        frame = Frame()
        for hand, desired, action in (
            ('aR kY qY jY 8Y 8G 7R 2G', (0,5,6,7), '弃牌'),
            ('kR qR jG tB 9Y 9G 7Y 3B', (0,1,2,3,4), '出牌·连环'),
        ):
            cards = tuple(hand.split())
            player = vine.Player()
            def hit(name, *region, **kw):
                visible = ('size', 'order', 'discard', 'd4', 'play' if selected else 'play_off',
                           'a4' if selected else 'p4')
                return (1,1) if name.removeprefix('vine_') in visible else None
            for n in range(len(desired)+1):
                selected = desired[:n]
                with patch.object(vine, 'read_hand', return_value=(cards, selected)):
                    result = player.step(frame, None, hit)
                if n < len(desired):
                    self.assertEqual(result['label'], f'选择第{desired[n]+1}张')
                else:
                    self.assertEqual(result['label'], action)
            with patch.object(vine, 'read_hand', return_value=None):
                self.assertEqual(player.step(frame, None, hit), {'page':'unknown', 'reason':'手牌未读全'})

    def test_button_count_ocr_fallback_checks_brightness_and_conflict(self):
        from types import SimpleNamespace
        import numpy as np
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[675:705, 1101:1141] = 200  # 亮按钮 = active
        fake_task = SimpleNamespace(ocr=lambda **kw: [])
        player = vine.Player()
        cards = ('kR', 'qR', 'jG', 'tB', '9Y', '9G', '7Y', '3B')

        def make_hit(*marks, size_edge=False):
            def hit(name, *region, **kw):
                short = name.removeprefix('vine_')
                if short == 'size' and size_edge:
                    return (1, 1) if kw.get('threshold', .9) <= vine.SIZE_EDGE else None
                return (1, 1) if short in marks else None
            return hit

        def fake_text(_f, _t, box):
            if box == (1120, 653, 1310, 725):
                return '出牌(3)'
            if box == (570, 653, 760, 725):
                return '弃牌(3)'
            if box[0] == 1496:
                return '0/150'
            return ''

        with patch.object(vine, 'read_hand', return_value=(cards, (0, 1, 2, 3, 4))), \
                patch.object(vine, '_text', side_effect=fake_text), \
                patch.object(vine, 'read_scores', return_value=(0, 150)):
            # 正例：play 和 a* 模板未命中，亮按钮 + OCR 出牌(3) 可通过
            res = player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd3'))
            self.assertEqual(res['page'], 'hand')
            self.assertEqual(res['plays'], 3)
            # 反例：亮度不匹配（暗按钮却有抬起牌）
            frame[675:705, 1101:1141] = 20
            self.assertEqual(player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd3')),
                             {'page': 'unknown', 'reason': '出牌按钮未确认'})
            frame[675:705, 1101:1141] = 200
            # 反例：反向出牌按钮模板（play_off）命中时拒绝 OCR 兜底
            self.assertEqual(player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd3', 'play_off')),
                             {'page': 'unknown', 'reason': '出牌按钮未确认'})
            # 反例：弃牌数字模板多数字冲突（d2 与 d3 同时命中）时拒绝 OCR 兜底
            self.assertEqual(player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd2', 'd3')),
                             {'page': 'unknown', 'reason': '出牌或弃牌剩余次数未读全'})
            # 反例：模板读到的出牌次数（a2=2）与 OCR（出牌(3)）矛盾时拒绝
            self.assertEqual(player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd3', 'a2')),
                             {'page': 'unknown', 'reason': '出牌或弃牌剩余次数未读全'})
            # 反例：size 仅在 SIZE_EDGE 边缘阈值命中时（edge=True）不叠加 OCR 兜底
            with patch.object(vine, 'read_hand', side_effect=lambda _f, _m, n=8: (cards, (0, 1, 2, 3, 4)) if n == 8 else None):
                self.assertEqual(player.step(frame, fake_task, make_hit('size', 'order', 'discard', 'd3', size_edge=True)),
                                 {'page': 'unknown', 'reason': '出牌按钮未确认'})
