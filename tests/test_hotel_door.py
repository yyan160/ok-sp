"""读旅馆房号、难度和选门提示。"""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.modules import hotel_door


class HotelDoorTest(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080,1920,3), dtype=np.uint8)
        self.words = { (20,280,510,335):('选择一扇门进入下一房间',),
                       (30,108,395,281):('1/12','进度','250','辉煌岁月层级难度III') }
        self.task = SimpleNamespace(ocr=Mock(return_value=[]))
        self.enterContext(patch.object(hotel_door, '_read', side_effect=lambda f,t,*b:self.words.get(b,())))

    def test_prompt_needs_its_own_words(self):
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task))
        self.words[(20,280,510,335)] = ('击败全部敌人',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task))

    def test_missing_numerator_needs_consistent_independent_crops(self):
        self.words[30,108,395,281] = ('进度','/8','980','辉煌岁月层级难度1')
        self.words[38,108,329,278] = ('6/8','进度','980','辉煌岁月层级难度1')
        self.assertIsNone(hotel_door.read_progress(self.frame,self.task))
        self.words[40,110,162,217] = ('6/8','进度')
        self.assertEqual(hotel_door.read_progress(self.frame,self.task),(6,8))
        for box,words in (((40,110,162,217),('7/8','进度')),
                          ((30,108,395,281),('进度','/9','辉煌岁月层级难度1')),
                          ((30,108,395,281),('进度','7/8','6/8','辉煌岁月层级难度1')),
                          ((30,108,395,281),('击败敌人','/8','辉煌岁月层级难度1'))):
            with patch.dict(self.words,{box:words}):
                self.assertIsNone(hotel_door.read_progress(self.frame,self.task))

    def test_slash_read_as_one_is_checked_with_a_second_reading(self):
        """12-27 实机：打完停住的画面里「3/8」一直读成「3」「18」，28 秒没认出一次。换 1.5 倍单独读是对的。"""
        wide, small, again = (30,108,395,281), (40,110,162,217), []
        self.enterContext(patch.object(hotel_door, '_read_scaled', side_effect=lambda f,t,area,scale: again.append((area, scale)) or near))
        self.words[wide] = ('进度','3','18','1058','辉煌岁月层级难度1','钩')
        self.words[small] = ('进度','3','18')
        near = [('进度',(0,0)), ('3/8',(0,0))]
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),None))
        self.assertEqual(hotel_door.counter(self.frame,self.task), (3,8))
        self.assertEqual(set(again), {(small, 1.5)})
        for near in ([('进度',(0,0)), (text,(0,0))] for text in ('3/18', '5/8', '3/6', '318', '8/3', '')):
            with self.subTest(near[1][0]):  # 两遍差的不只是斜杠，或者还是没读到斜杠
                self.assertIsNone(hotel_door.read_progress(self.frame,self.task))
                self.assertIsNone(hotel_door.counter(self.frame,self.task))
        again.clear()
        self.words[small] = ('进度','4/8')
        self.assertEqual(hotel_door.counter(self.frame,self.task), (4,8))
        self.assertEqual(again, [])  # 读得出来就不多读

    def test_words_floating_over_the_corner_do_not_hide_the_number(self):
        """12-27 实机：商人头上的「补给商店」叠在层级名上；墙上的花纹读成一串字，隔在「进度」和房号中间。"""
        wide, small = (30,108,395,281), (40,110,162,217)
        for words in (('进度','4/8','1058','神辉煌罗角层级难度'), ('进度','米米米米','4/8','1058','辉煌岁月层级难度')):
            with self.subTest(words):
                self.words.update({wide: words, small: ('进度','4/8')})
                self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((4,8),None))
                for alone in (('进度','5/8'), ('进度',), ('4/8',), ()):  # 和整块里的数不一样，或者没读全
                    self.words[small] = alone
                    self.assertIsNone(hotel_door.read_progress(self.frame,self.task))
        self.words.update({wide: ('追踪进度','4/8','悬赏奖励'), small: ('进度','4/8')})  # 不是旅馆的那块字
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), (None,None))

    def test_number_written_in_pieces_outvotes_the_small_reading(self):
        """整块里的房号拆成两截、又隔着背景字时配不上「进度」。写明的分子或分母和单独读的不一样，就不采信单独读的。"""
        wide, small, both = (30,108,395,281), (40,110,162,217), ('5/12','6/8')
        for words, wrong in ((('进度','米米','6','/12'), both), (('进度','米米','6/','/12'), both), (('进度','米米','·6','/12'), both),
                             (('进度','6','米米','/12'), both), (('进度6','米米','/12'), both),
                             (('进度','米米','6/'), ('5/12',)), (('进度','6','米米'), ('5/12',)), (('进度','米米','/12'), ('6/8',)),
                             (('进度',), ('12/6',))):  # 整块里没写明，单独读的分子也不能比分母大
            for level in ('辉煌岁月层级难度', '神辉煌罗角层级难度'):  # 层级名读得出、被挡住，两条路都要拦
                self.words[wide] = (*words, '1058', level)
                for alone, room in (('6/12', (6,12)), *((text, None) for text in wrong)):
                    with self.subTest((words, level, alone)):
                        self.words[small] = ('进度', alone)
                        self.assertEqual(hotel_door.read_progress(self.frame,self.task), room)

    def test_number_read_in_two_pieces_is_put_together(self):
        """4K 里「6/12」常被拆成「6」和「/12」。五张是同一间房里站着不动时三处各读出来的字，以前都不知道在哪间房。"""
        end, cut = ('515','摩登时代层级难度'), ('进度','6','/12')
        for wide, near, alone in ((('进度','6','12'), cut, cut), (cut, cut, cut), (cut, ('进度','6/12'), cut),
                                  (('进度','6/','/12'), ('进度','6/12'), cut), (cut, ('进度','6/12'), ('进度','6/','/12'))):
            with self.subTest((wide, near, alone)):
                self.words.update({(30,108,395,281): (*wide, *end), (38,108,329,278): (*near, *end), (40,110,162,217): alone})
                self.assertEqual(hotel_door.read_progress(self.frame,self.task),(6,12))
        # 三处都没读到斜杠、隔着别的数、不是「进度」的数，仍然不算
        self.words.update({(38,108,329,278): (), (40,110,162,217): ()})
        for words in (('进度','6','12'), ('进度','515','/12'), ('击败敌人','6','/12'), ('进度','6','515','/12'), (*cut,'7/12')):
            with self.subTest(words):
                self.words[30,108,395,281] = (*words, *end)
                self.assertIsNone(hotel_door.read_progress(self.frame,self.task))

    def test_cropped_line_recovers_missing_or_truncated_tier(self):
        for wide in ('辉煌岁月层级难度', '辉煌岁月层级难度I'):
            self.words[(30,108,395,281)] = ('进度', '2/15', '400', wide)
            self.words[(28,235,410,280)] = ('辉煌岁月层级', '难度III')
            self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,15),'III'))

    def test_close_door_crop_recovers_hard_tier_but_never_grants_easy_alone(self):
        self.words[(30,108,395,281)] = ('4/12', '进度', '470', '辉煌岁月层级难度')
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度',)
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((4,12),'III'))
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((4,12),None))

    def test_trailing_text_cannot_hide_a_hard_tier(self):
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度III', '其他')
        self.words[(28,235,410,280)] = self.words[(50,238,370,276)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),'III'))
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度川')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),None))
        self.words[(30,108,395,281)] = ('进度', '3/10', '辉煌岁月层级难度I')
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,10),'III'))

    def test_scaled_gold_bars_distinguish_two_from_three(self):
        import cv2
        from src import resolution

        self.enterContext(patch.object(resolution, '_LAST_SOURCE', [resolution.BASE]))
        self.frame.fill(30)
        self.frame[250:264,241:243] = self.frame[250:264,248:250] = (160,222,232)
        for tier in ('II', 'III'):
            if tier == 'III':
                self.frame[250:264,255:257] = (160,222,232)
            for width in (1280,1920,2560,3840):
                with self.subTest(width=width, tier=tier):
                    image = cv2.resize(self.frame, (width,width*9//16), interpolation=cv2.INTER_AREA)
                    frame = resolution.normalize_frame(image)
                    self.assertEqual(hotel_door.room_evidence(frame,self.task), ((1,12),tier))

    def test_strokes_on_screen_decide_between_two_and_three(self):
        """OCR 都读成 III。只有正好两条干净的竖线才改成 II，三条、缺一条或分不清时照旧。"""
        for name, strokes, back, expected in (
                ('两条', (241, 248), 30, 'II'), ('整体偏一像素', (242, 249), 30, 'II'), ('三条', (241, 248, 255), 30, 'III'),
                ('三条缺中间', (241, 255), 30, 'III'), ('一条', (251,), 30, 'III'), ('看不到竖线', (), 30, 'III'),
                ('背景太亮', (241, 248), 215, 'III')):
            with self.subTest(name):
                self.frame[235:280, 200:400] = back
                for x in strokes:
                    self.frame[250:264, x:x+2] = (160, 222, 232)
                self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,12),expected))

    def test_difficulty_one_needs_two_matching_reads_and_valid_progress(self):
        self.words[(30,108,395,281)] = ('进度1/10', '辉煌岁月层级难度I')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),None))
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),'I'))
        self.words[(30,108,395,281)] = ('1/10', '进度', '辉煌岁月层级难度')
        self.words[(50,238,370,276)] = ('辉煌岁月层级难度III',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),None))
        self.words[(50,238,370,276)] = ('辉煌岁月层级难度I',)
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((1,10),'I'))
        self.words[(30,108,395,281)] = ('进度', '辉煌岁月层级难度I')
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), (None,None))

    def test_split_prompt_requires_exact_text_and_a_remaining_room(self):
        self.words[(20,280,510,335)] = ('选择一扇门', '进入下一房间')
        for total in (9, 12, 17):
            self.words[(30,108,395,281)] = ('进度', f'{total-1}/{total}', '辉煌岁月层级难度III')
            self.assertTrue(hotel_door.room_prompt(self.frame,self.task))
            self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(total,total)))
        self.words[(20,280,510,335)] += ('其他',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task))

    def test_enemy_counter_does_not_replace_missing_room_number(self):
        self.assertIsNone(hotel_door.parse_progress(('进度','击败所有敌人','2/6','辉煌岁月层级难度III')))
        self.assertIsNone(hotel_door.parse_progress(('本周进度','2/6','辉煌岁月层级难度III')))
        for words, expected in ((('进度','8/12'), (8,12)), (('进度','8/','/12'), (8,12)), (('进度','11','/12'), (11,12)),
                                ((), None), (('进度','/12'), None), (('C',), None), (('进度','击败所有敌人','0/6'), None)):
            with patch.object(hotel_door, '_read', return_value=words):
                self.assertEqual(hotel_door.counter(None, None), expected)

    def test_floating_hook_does_not_hide_next_room_prompt(self):
        prompt = '选择一扇门进入下一房间'
        self.words[65,284,340,332] = (prompt,)
        for words in ((prompt,'F钩索'), ('F','钩索',prompt), (prompt+'钩索',)):
            self.words[20,280,510,335] = words
            self.assertTrue(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))
            self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(8,8)))
        self.words[20,280,510,335] = ('F钩索',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))
        self.words[20,280,510,335] = (prompt,'F钩索')
        self.words[65,284,340,332] = ('选择一扇门',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(5,8)))

    def test_door_name_over_the_prompt_may_spoil_one_short_stretch(self):
        wide, line = (20,280,510,335), (65,284,340,332)
        for text, expected in (('选择一扇门进头下一房间',True), ('选择一扇门迸过下一房间',True), ('战斗一扇门进入下一房间',True),
                               ('选择一扇门进入下一战斗',True), ('选择一扇门战斗下一房间',True), ('选择一扇门进斗一房间',True),
                               ('战择一扇门进入下一房斗',False), ('选择一扇门',False), ('下一房间',False),
                               ('与目标交互后开启战斗',False), ('交互后结算本局',False), ('击败所有敌人',False), ('',False)):
            with self.subTest(text):
                self.words[wide] = self.words[line] = (text,)
                self.assertIs(hotel_door.room_prompt(self.frame,self.task,progress=(1,12)),expected)
        self.words[wide], self.words[line] = ('选择一扇门进头下一房间',), ('与目标交互后开启战斗',)
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(1,12)))

    def test_supply_name_overlaps_prompt_requires_clean_second_read(self):
        prompt = '选择一扇门进入下一房间'
        self.words[(20,280,510,335)] = (prompt,'补给商店')
        self.assertFalse(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))
        self.words[(65,284,340,332)] = (prompt,)
        self.assertTrue(hotel_door.room_prompt(self.frame,self.task,progress=(3,8)))

    def test_isolated_tier_bar_needs_both_titles_and_rejects_extra_strokes(self):
        self.words[(30,108,395,281)] = ('进度','3/8','辉煌岁月层级难度')
        self.words[(28,235,410,280)] = self.words[(30,240,290,275)] = ('辉煌岁月层级难度',)
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),'I'))
        self.frame[248:265,260:263] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((3,8),None))

    def test_event_interaction_requires_matching_objective_key_and_option(self):
        from src.daily_flow.modules import hotel_special as hs
        from unittest.mock import patch
        good = ['与目标交互后进行随机事件','F','开启事件','F开启事件']
        boxes = (72,287,365,328), (920,540,970,585), (1050,537,1300,590), (870,505,1310,610)
        for i,wrong in enumerate(['选择一扇门','E','商店','F购买','']):
            words = good.copy()
            if wrong:
                words[i] = wrong
            with patch.object(hs,'_read',side_effect=lambda f,t,*b,words=dict(zip(boxes,words)): (words[b],)):
                action = hs.event_target(self.frame,self.task)
                # 任务不对什么都不做；按键或提示不对，就当提示不在手边，走过去
                self.assertEqual(action,None if i == 0 else ('走向随机事件','event') if wrong else ('电话开启随机事件','f'))

    def test_tier_bar_in_front_of_wall(self):
        self.frame[248:265,241:288] = 0
        self.frame[248:265,251:253] = (167,229,241)
        self.frame[258:265,266] = (180,184,204)
        self.assertTrue(hotel_door.single_tier_bar(self.frame))
        self.frame[248:265,266] = (167,229,241)
        self.assertFalse(hotel_door.single_tier_bar(self.frame))

    def test_tier_one_bar_at_each_window_size(self):
        """「难度」后面那一竖的位置随窗口大小变，都是实机量的。旁边还有笔画的是 II、III、IV，暗一些也算。"""
        gold, dim = (152,222,232), (128,178,186)
        def bar(*columns, color=gold):
            for x in columns:
                self.frame[249:264,x:x+2] = color
        for name, x in (('1080p',251), ('2K',248), ('4K',245)):
            for bars, color, single in (((x,), gold, True), ((x-3,x+4), gold, False), ((x-7,x,x+6), gold, False),
                                        ((x-7,x,x+6), dim, False), ((x-3,), dim, False), ((x+4,), dim, False), ((x-7,), dim, False)):
                with self.subTest(name, bars=bars, color=color):
                    self.frame[240:270,230:290] = 0
                    bar(*bars, color=color)
                    if color == dim:                      # 只有一竖够亮，别的被缩放压暗了
                        bar(x)
                    self.assertEqual(hotel_door.single_tier_bar(self.frame), single)
            with self.subTest(name, tier='IV'):           # 一竖后面紧跟着 V
                self.frame[240:270,230:290] = 0
                bar(x-1)
                for i in range(15):
                    for left, width in ((x+3+i//2, 3), (x+17-i//2, 1)):
                        self.frame[249+i,left:left+width] = gold
                self.assertFalse(hotel_door.single_tier_bar(self.frame))

    def test_tier_bars_follow_the_brightness_of_their_line(self):
        """HDR 或滤镜把画面压暗、偏暖时，照前面那行字换算。几条竖线的不能因此算成一条。"""
        gold = np.array((159, 218, 230))
        for columns, single, double in (((245,), True, False), ((242, 249), False, True), ((238, 245, 252), False, False)):
            for tint in (1, .9, .8, .7, (.85, 1, 1.05)):
                with self.subTest(columns=columns, tint=tint):
                    self.frame[235:280, 20:300] = 30
                    self.frame[248:266, 60:225:6] = gold          # 「辉煌岁月层级 难度」
                    for x in columns:
                        self.frame[249:264, x:x+2] = gold
                    seen = (self.frame*np.array(tint)).clip(0, 255).astype(np.uint8)
                    self.assertEqual(hotel_door.single_tier_bar(seen), single)
                    self.assertEqual(hotel_door.double_tier_bar(seen), double)

    def test_every_level_writes_the_same_line(self):
        """「窃语与秘辛」比另外两个多一个字，难度往右挪一个字。"""
        for name, dx in (('辉煌岁月', 0), ('窃语与秘辛', 22), ('摩登时代', 0)):
            line, tight = name+'层级难度', (30,240,290+dx,275)
            self.frame[:] = 0
            for tier in ('I', 'II', 'III', 'IV', 'V'):
                with self.subTest(name, tier=tier):
                    self.words = {(30,108,395,281): ('1/8','进度','120',line+tier),
                                  (28,235,410,280): (line+tier,), tight: (line+tier,)}
                    self.assertEqual(hotel_door.room_evidence(self.frame, self.task), ((1,8),tier))
                    self.assertEqual(hotel_door.room_level(self.frame, self.task), name)
            for x in (245, 248, 251):  # 孤立的 I 常常漏读，看那一竖；4K、2K、1080p 的位置
                with self.subTest(name, bar=x):
                    self.words = dict.fromkeys(((30,108,395,281), (28,235,410,280), tight), (line,))
                    self.words[(30,108,395,281)] = ('1/8','进度','120',line)
                    self.frame[240:270,230:320] = 0
                    self.assertEqual(hotel_door.room_evidence(self.frame, self.task), ((1,8),None))
                    self.frame[249:264,x+dx:x+dx+2] = (152,222,232)
                    self.assertEqual(hotel_door.room_evidence(self.frame, self.task), ((1,8),'I'))
                    self.frame[249:264,x+dx+7:x+dx+9] = (152,222,232)
                    self.assertEqual(hotel_door.room_evidence(self.frame, self.task), ((1,8),None))
        self.words = {(30,108,395,281): ('1/8','进度','每周报酬层级难度I')}
        self.assertEqual(hotel_door.room_evidence(self.frame, self.task), (None,None))
        self.assertIsNone(hotel_door.room_level(self.frame, self.task))

    def test_tier_one_is_proved_by_its_own_stroke(self):
        self.words[(30,108,395,281)] = ('2/8','进度','720','辉煌岁月层级难度1')
        self.words[(28,235,410,280)] = ('辉煌岁月层级难度',)
        self.words[(30,240,290,275)] = ('辉煌岁月层级难度1',)
        self.frame[245:270,235:290] = 0
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),None))
        self.frame[248:265,251:254] = 212
        self.assertEqual(hotel_door.room_evidence(self.frame,self.task), ((2,8),'I'))

    def test_gold_iv_glyph_resolves_v_misread_and_preserves_genuine_v(self):
        self.frame[245:268, 232:266] = 0
        # 暖金色 I (x=238..240) + V (x=244..255，2px 笔画模拟实机字体)
        self.frame[246:263, 238:241] = (100, 195, 230)
        for dy in range(16):
            self.frame[247 + dy, 244 + dy // 3:246 + dy // 3] = (100, 195, 230)
            self.frame[247 + dy, 255 - dy // 3:257 - dy // 3] = (100, 195, 230)
        self.assertTrue(hotel_door._iv_glyph(self.frame))
        self.words[(30, 108, 395, 281)] = ('进度', '5/12', '辉煌岁月层级难度IIV')
        self.words[(28, 235, 410, 280)] = ('辉煌岁月层级难度IIV',)
        self.words[(30, 240, 290, 275)] = ('辉煌岁月层级难度V',)
        self.assertEqual(hotel_door.room_evidence(self.frame, self.task), ((5, 12), 'IV'))

        # 纯 V 暖金字形不误判为 IV
        self.frame[245:268, 232:266] = 0
        for dy in range(16):
            self.frame[247 + dy, 244 + dy // 3:246 + dy // 3] = (100, 195, 230)
            self.frame[247 + dy, 255 - dy // 3:257 - dy // 3] = (100, 195, 230)
        self.assertFalse(hotel_door._iv_glyph(self.frame))

    def test_room_prompt_tolerates_trailing_grapple_f_and_optional_reward_line(self):
        self.words[(30, 108, 395, 281)] = ('进度', '1/12', '辉煌岁月层级难度IV')
        self.words[(20, 280, 510, 335)] = ('选择一扇门进入下一房间F',)
        self.words[(65, 284, 340, 332)] = ('选择一扇门进入下一房间F补给',)
        self.words[(65, 284, 340, 322)] = ('选择一扇门进入下一房间F',)
        self.words[(65, 284, 304, 322)] = ('选择一扇门进入下一房间',)
        self.assertTrue(hotel_door.room_prompt(self.frame, self.task))

        # 第一行完全被遮挡时，严格证据（默认）返回 False，避免与 reward_hud_visible 重复计票；
        # 仅在选门辅助路径（allow_reward_line=True）中允许第二行「(可选)消耗精力换取奖励」。
        self.words[(20, 280, 510, 335)] = ('随机',)
        self.words[(65, 316, 380, 364)] = ('(可选)消耗精力换取奖励',)
        self.assertFalse(hotel_door.room_prompt(self.frame, self.task))
        self.assertTrue(hotel_door.room_prompt(self.frame, self.task, allow_reward_line=True))
        # 末房 12/12 不作为选门提示
        self.assertFalse(hotel_door.room_prompt(self.frame, self.task, progress=(12, 12), allow_reward_line=True))
