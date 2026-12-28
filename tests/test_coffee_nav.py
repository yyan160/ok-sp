"""只验证导航决策，不创建键鼠或游戏窗口。"""
import unittest

from src.daily_flow.modules import coffee_nav as nav

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, '需要 NumPy')
class CoffeeNavTests(unittest.TestCase):
    def setUp(self):
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.hud = {'hud_h': (335, 55), 'coffee_nav_cup': (839, 375),
                    'coffee_nav_counter': (837, 433)}

    def step(self, hits, strict=True, task=None):
        # strict：画面上的标记必须落在搜索区域内；否则像真实匹配一样在区域外找不到。
        def hit(key, x, y, r, b, threshold=.9):
            if key in hits:
                px, py = hits[key]
                inside = x <= px < r and y <= py < b
                if strict:
                    self.assertTrue(inside)
                return (px, py) if inside else None
        return nav.step(self.frame, task, hit)

    def test_map_requires_destination_location_and_active_button(self):
        mapping = {'coffee_nav_map': (1457, 61), 'coffee_nav_pin': (146, 269),
                   'coffee_nav_location': (1487, 135), 'coffee_nav_travel': (1618, 988)}
        self.assertIsNone(self.step(mapping))
        self.frame[980:996, 1590:1640] = 235
        self.assertEqual(self.step(mapping), ('travel', (1618, 988)))
        for missing in mapping:
            self.assertIsNone(self.step({k: v for k, v in mapping.items() if k != missing}))
        self.assertIsNone(self.step(mapping | self.hud))

    def test_map_lines_are_read_when_their_pictures_score_just_below(self):
        """真实窗口：4K 左侧「咖啡工坊」整块 0.907，2K 地区行 0.905，再低一点就不传送。读字也认，读到别的仍不传送。"""
        from types import SimpleNamespace as NS
        both = {'coffee_nav_map': (1457, 61), 'coffee_nav_travel': (1618, 988)}
        pin, place = {'coffee_nav_pin': (146, 269)}, {'coffee_nav_location': (1487, 135)}
        self.frame[980:996, 1590:1640] = 235
        self.frame[261:282, 129:216] = 200      # 左侧那行字

        def go(hits, row='咖啡工坊', line='爵区 莫戈街 临河区'):
            def ocr(frame, **_):
                text = row if frame.any() else line
                return [NS(name=w) for w in ([text] if isinstance(text, str) else text)]
            return self.step(hits, task=NS(ocr=ocr))
        for hits in (both, both | pin, both | place, both | pin | place):
            self.assertEqual(go(hits), ('travel', (1618, 988)))
        for row in ('红藤秘弈', '咖啡', ()):
            self.assertIsNone(go(both | place, row=row))
        for line in ('爵区 莫戈街 桥前区', '爵区 莫戈街 福荣区', '临河区', ('爵区 莫戈街 临河区', 'L08'), ()):
            self.assertIsNone(go(both | pin, line=line))
        for missing in both:
            self.assertIsNone(go({k: v for k, v in both.items() if k != missing}))
        self.assertIsNone(self.step(both | pin))            # 没有文字识别时照旧
        self.assertIsNone(go(both | pin | {'hud_h': (335, 55)}))

    def test_map_reads_exact_title_even_if_both_names_miss(self):
        from types import SimpleNamespace as NS
        self.frame[980:996, 1590:1640] = 235
        self.frame[50:75, 1425:1540] = 1
        self.frame[260:280, 120:219] = 2
        hits = {'coffee_nav_travel': (1618, 988)}
        def ocr(frame, **kwargs):
            words = {1: title, 2: ('咖啡工坊',), 0: ('爵区莫戈街临河区',)}
            return [NS(name=text) for text in words[frame.max()]]
        task = NS(ocr=ocr)
        title = ('咖啡工坊',)
        self.assertEqual(self.step(hits, task=task), ('travel', (1618, 988)))
        for title in ((), ('红藤秘弈',), ('咖啡',), ('咖啡工坊分店',), ('咖啡工坊', '其他地点')):
            self.assertIsNone(self.step(hits, task=task))
        task.ocr = lambda **kwargs: self.fail('已确认的地图或缺少按钮时不应读字')
        self.assertIsNone(self.step({}, task=task))
        hits.update(coffee_nav_map=(1457, 61), coffee_nav_pin=(146, 269), coffee_nav_location=(1487, 135))
        self.assertEqual(self.step(hits, task=task), ('travel', (1618, 988)))

    def test_only_follow_visible_centered_machine(self):
        self.assertEqual(self.step(self.hud), ('approach', 'w'))
        self.assertEqual(self.step({'hud_h': (335, 55), 'coffee_nav_cup_near': (822, 358),
                                    'coffee_nav_counter_near': (822, 418)}), ('approach', 'w'))
        self.assertIsNone(self.step({}))
        for missing in self.hud:
            self.assertIsNone(self.step({k: v for k, v in self.hud.items() if k != missing}))
        self.assertIsNone(self.step(self.hud | {'coffee_nav_counter': (887, 433)}))

    def test_partial_prompt_stops_movement_and_full_prompt_hands_off(self):
        prompt = self.hud | {'coffee_enter_key': (945, 565)}
        self.assertIsNone(self.step(prompt))
        prompt['coffee_enter_hint'] = (1080, 566)
        self.assertIsNone(self.step(prompt))
        self.frame[552:568, 1058:1076] = 235
        self.assertEqual(self.step(prompt), ('ready', None))
        self.assertIsNone(self.step(prompt | {'coffee_enter_hint': (1080, 583)}))

    def test_navigation_and_entry_agree_on_a_prompt_below_the_template_limit(self):
        """真实 720p 窗口的得分：两块模板都只有 0.86。导航停在柜台前，进店也要认得：F 键比键帽内部，文字直接读。"""
        import cv2
        from pathlib import Path
        from types import SimpleNamespace as NS
        from src.daily_flow.modules.coffee import Player
        path = Path(__file__).resolve().parents[1]/'assets/templates/sp_auto_coffee_enter_key_1920x1080_924_546.png'
        key = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        cap = slice(546, 581), slice(924, 966)
        self.frame[cap] = key
        self.frame[552:568, 1058:1076] = 235
        seen = {'hud_h': ((335, 55), .95), 'coffee_enter_key': ((945, 564), .86), 'coffee_enter_hint': ((1080, 566), .86)}

        def hit(name, x, y, r, b, threshold=.9):
            point, score = seen.get(name, (None, 0))
            return point if score >= threshold else None

        def pages(frame, words):
            task = NS(executor=NS(feature_set=NS(feature_dict={'sp_auto_coffee_enter_key': NS(mat=key)})),
                      ocr=lambda **_: [NS(name=words)])
            player = Player()
            return nav.step(frame, task, hit), [player.step(frame, task, hit)['page'] for _ in range(3)]

        self.assertEqual(pages(self.frame, '咖啡工坊'), (('ready', None), ['transition', 'enter', 'unknown']))
        other = self.frame.copy()
        other[cap] = other[cap][:, ::-1]
        dark = self.frame.copy()
        dark[552:568, 1058:1076] = 150      # 还在淡入
        for frame, words in ((self.frame, '红藤秘弈'), (other, '咖啡工坊'), (dark, '咖啡工坊')):
            with self.subTest(words=words):
                self.assertEqual(pages(frame, words), (None, ['unknown']*3))

    def test_counter_tracks_vertical_camera_shift_but_never_a_different_column(self):
        for suffix, x, y in [('',841,310), ('_near',822,288), ('',839,420)]:
            label = 'coffee_nav_counter'+suffix
            markers = {'hud_h': (335,55), 'coffee_nav_cup'+suffix: (x,y), label: (x-1,y+58)}
            self.assertEqual(self.step(markers), ('approach', 'w'))
            self.assertIsNone(self.step(markers | {label:(x-9,y+58)}))
            self.assertIsNone(self.step(markers | {label:(x-1,y+70)}))
            self.assertIsNone(self.step(markers | {'coffee_enter_key':(945,565)}))
            self.frame[552:568,1058:1076]=235
            self.assertEqual(self.step(markers | {'coffee_enter_key':(945,565),
                                                  'coffee_enter_hint':(1080,566)}), ('ready', None))

    def test_off_center_counter_strafes_toward_the_same_counter(self):
        # 左右镜像：同一柜台在正前方范围外时，按其位置选择横移方向；远近两套标记一致。
        for suffix, y in (('', 375), ('_near', 358)):
            for x, side in ((806, 'a'), (700, 'a'), (460, 'a'), (856, 'd'), (962, 'd'), (1200, 'd')):
                with self.subTest(suffix=suffix, x=x):
                    markers = {'hud_h': (335, 55), 'coffee_nav_cup'+suffix: (x, y),
                               'coffee_nav_counter'+suffix: (x-1, y+58)}
                    self.assertEqual(self.step(markers, False), ('align', (side, x)))
                    # 店名错列、缺失或提示只出现一部分时不横移。
                    self.assertIsNone(self.step(markers | {'coffee_nav_counter'+suffix: (x+20, y+58)}, False))
                    self.assertIsNone(self.step({k: v for k, v in markers.items()
                                                 if not k.startswith('coffee_nav_counter')}, False))
                    self.assertIsNone(self.step(markers | {'coffee_enter_key': (945, 565)}, False))
        # 区域外仍不认（不放宽到整屏）。
        self.assertIsNone(self.step({'hud_h': (335, 55), 'coffee_nav_cup': (1300, 375),
                                     'coffee_nav_counter': (1299, 433)}, False))

    def test_two_marker_sets_pointing_to_different_counters_never_align(self):
        far = {'hud_h': (335, 55), 'coffee_nav_cup': (700, 375), 'coffee_nav_counter': (699, 433)}
        self.assertIsNone(self.step(far | {'coffee_nav_cup_near': (760, 358),
                                           'coffee_nav_counter_near': (759, 418)}, False))
        self.assertIsNone(self.step(far | {'coffee_nav_cup_near': (900, 358),
                                           'coffee_nav_counter_near': (899, 418)}, False))
        # 另一套的杯子在别的列（店名对不上也算），视为第二个目标。
        self.assertIsNone(self.step(far | {'coffee_nav_cup_near': (900, 358),
                                           'coffee_nav_counter_near': (940, 418)}, False))
        # 同列但另一套店名对不上：同一柜台换了比例，沿用原来的容忍。
        self.assertEqual(self.step(far | {'coffee_nav_cup_near': (700, 358),
                                          'coffee_nav_counter_near': (740, 418)}, False), ('align', ('a', 700)))
        self.assertEqual(self.step(far | {'coffee_nav_cup_near': (704, 358),
                                          'coffee_nav_counter_near': (703, 418)}, False), ('align', ('a', 700)))

    def test_centered_counter_with_a_second_candidate_never_walks(self):
        centred = {'hud_h': (335, 55), 'coffee_nav_cup': (831, 375), 'coffee_nav_counter': (830, 433)}
        self.assertEqual(self.step(centred), ('approach', 'w'))
        for other in ((891, 358), (700, 358), (1150, 358)):
            with self.subTest(other=other):
                x, y = other
                self.assertIsNone(self.step(centred | {'coffee_nav_cup_near': other,
                                                       'coffee_nav_counter_near': (x-1, y+60)}, False))
                self.assertIsNone(self.step(centred | {'coffee_nav_cup_near': other}, False))
        # 同列的另一套标记仍沿原路径前进。
        self.assertEqual(self.step(centred | {'coffee_nav_cup_near': (834, 358),
                                              'coffee_nav_counter_near': (833, 418)}), ('approach', 'w'))
        self.assertEqual(self.step(centred | {'coffee_nav_cup_near': (834, 358)}), ('approach', 'w'))


class SteadyTests(unittest.TestCase):
    def test_only_same_side_small_jitter_counts_as_the_same_frame(self):
        self.assertTrue(nav.steady(('align', ('a', 700)), ('align', ('a', 701))))
        self.assertTrue(nav.steady(('align', ('d', 960)), ('align', ('d', 960-nav.STEADY_PX))))
        self.assertFalse(nav.steady(('align', ('d', 960)), ('align', ('d', 959-nav.STEADY_PX))))
        self.assertFalse(nav.steady(('align', ('a', 806)), ('align', ('d', 856))))
        self.assertFalse(nav.steady(None, ('align', ('a', 700))))
        self.assertFalse(nav.steady(('approach', 'w'), ('align', ('a', 806))))
        self.assertFalse(nav.steady(('travel', (1618, 988)), ('travel', (1619, 988))))
        self.assertTrue(nav.steady(('approach', 'w'), ('approach', 'w')))


class AlignerTests(unittest.TestCase):
    def test_crossing_growth_and_stall_stop_without_reversing(self):
        for side, start, cross, grow, stall in (('a', 700, 900, 640, 703), ('d', 960, 760, 1020, 957)):
            with self.subTest(side=side):
                other = 'd' if side == 'a' else 'a'
                for after, cause in (((other, cross), '越过正前方'), ((side, grow), '偏差增大')):
                    a = nav.Aligner()
                    self.assertIsNone(a.check('align', (side, start), 0))
                    a.moved((side, start), 0)
                    self.assertIn(cause, a.check('align', after, 1))
                a = nav.Aligner()
                a.moved((side, start), 0)
                self.assertIsNone(a.check('align', (side, stall), 1))
                a.moved((side, stall), 1)
                self.assertIn('无进展', a.check('align', (side, stall), 2))

    def test_progress_approach_and_limits(self):
        a = nav.Aligner()
        a.moved(('a', 700), 0)
        self.assertIsNone(a.check('approach', 'w', 1))   # 对正后沿原路径前进
        self.assertIsNone(a.check('approach', 'w', 2))
        for i in range(1, nav.ALIGN_CAP):
            self.assertIsNone(a.check('align', ('a', 700+10*i), i))
            a.moved(('a', 700+10*i), i)
        self.assertIn('次', a.check('align', ('a', 700+10*nav.ALIGN_CAP), 9))
        a = nav.Aligner()
        a.moved(('d', 1000), 0)
        self.assertIsNone(a.check('align', ('d', 980), nav.ALIGN_SECONDS-1))
        a.moved(('d', 980), nav.ALIGN_SECONDS-1)
        self.assertIn('秒', a.check('align', ('d', 960), nav.ALIGN_SECONDS))


if __name__ == '__main__':
    unittest.main()
