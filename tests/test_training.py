import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily import TRAIN, UNKNOWN, Word
from src.training import LIMIT, SETTLE, confirm_training
from tests.test_daily import LESSONS, check


class TrainingTest(unittest.TestCase):
    def test_teaching_priority_blocks_inactive_training_tab_and_template(self):
        tutorial = [('Combat Approaches', .5, .22), ('Detective’s Gauntlets', .12, .31),
                    ('Go', .87, .45), ('精力240/240', .82, .08)]
        self.assertEqual(check(*tutorial, hits={TRAIN}).page, UNKNOWN)
        self.assertEqual(check(*LESSONS, *tutorial).page, UNKNOWN)

    def test_scoped_energy_and_reward_count_never_use_other_ratios(self):
        values = check(*LESSONS, ('精力', .79, .06), ('180/240', .87, .06),
                       (LIMIT, .31, .17), ('1/3', .42, .17), ('20/240', .88, .55))
        self.assertEqual([(item.name, item.value) for item in values.items],
                         [('精力', '180/240'), (LIMIT, '1/3')])
        conflicted = check(*LESSONS, ('精力10/250', .82, .06), ('4/240', .91, .06),
                           (LIMIT+'1/1', .38, .17), (LIMIT+'2/2', .43, .18))
        self.assertNotIn('精力 · ', conflicted.report())
        self.assertNotIn(LIMIT+' · ', conflicted.report())

    def test_energy_can_exceed_the_displayed_cap_but_counts_cannot(self):
        for words in ((('精力401/350', .82, .06),), (('精力', .76, .06), ('401/350', .82, .06)),
                      (('401/350+', .82, .06),)):
            result = check(*LESSONS, *words, (LIMIT+'4/3', .38, .17))
            self.assertEqual([(i.name, i.value) for i in result.items], [('精力', '401/350')])

    def test_a_ratio_by_the_reward_limit_is_not_overflow_energy(self):
        result = check(*LESSONS, (LIMIT, .66, .10), ('401/350', .765, .10))
        self.assertNotIn('401/350', result.report())

    def test_rows_own_controls_and_do_not_hardcode_price(self):
        words = [('实战锻炼', .34, .30), ('动机分析', .34, .42), ('资金筹集', .34, .54),
                 ('40', .77, .30), ('前往', .88, .30),
                 ('60', .77, .42), ('58', .7, .425), ('前往', .88, .42),
                 ('89', .78, .49), ('前往', .88, .54)]
        readings = check(*LESSONS, *words)
        self.assertEqual([r.value for r in readings.items], ['显示消耗 40', '消耗未知', '消耗未知'])
        self.assertTrue(all(r.state == UNKNOWN for r in readings.items))

    def test_details_require_explicit_price_and_entry_control(self):
        body = [('240/240', .84, .07), ('消耗60', .61, .78), ('进入历练', .87, .80)]
        result = check(*LESSONS, *body)
        self.assertEqual(result.items[-1].value, '显示消耗 60')
        self.assertIn('不是实际扣除', result.items[-1].evidence)
        self.assertNotIn('进入历练', result.report())
        self.assertNotIn('显示消耗', check(*LESSONS, *body[:-1]).report())
        self.assertNotIn('显示消耗', check(*LESSONS, *body, ('消耗30', .60, .79)).report())

    def test_settlement_requires_two_unique_scoped_templates_and_no_overlay(self):
        marks = [Word('sp_result', .50, .10), Word('sp_result_reward', .51, .69)]
        stable = check(marks=marks)
        self.assertEqual(stable.page, SETTLE)
        self.assertEqual([i.state for i in stable.items], [UNKNOWN, UNKNOWN])
        self.assertIn('再次挑战 · 未知', stable.report())
        self.assertEqual(check(marks=marks[:1]).page, UNKNOWN)
        self.assertEqual(check(marks=marks+[Word('sp_result', .6, .13)]).page, UNKNOWN)
        self.assertEqual(check(marks=[marks[0], Word('sp_result_reward', .51, .12)]).page, UNKNOWN)
        overlay = check(('Items Obtained', .5, .36), marks=marks)
        self.assertEqual(confirm_training(stable, overlay).page, UNKNOWN)

    def test_stability_and_aspect_are_conservative(self):
        original = check(*LESSONS, ('240/240', .82, .07))
        shifted = check(*LESSONS, ('10/240', .82, .07))
        self.assertEqual(confirm_training(original, shifted).page, UNKNOWN)
        self.assertEqual(confirm_training(original, original).page, TRAIN)
        self.assertEqual(check(*LESSONS, size=(1280, 1024)).page, UNKNOWN)

    def test_off_aspect_settlement_templates_rejected(self):
        marks = [Word('sp_result', .5, .12), Word('sp_result_reward', .5, .65)]
        for size in ((1280, 1024), (1080, 1920)):
            self.assertEqual(check(marks=marks, size=size).page, UNKNOWN)

    def test_split_blockers_must_share_nearby_line(self):
        near = [('Combat', .38, .24), ('Approaches', .49, .24)]
        far = [('Combat', .08, .24), ('Approaches', .74, .24)]
        self.assertEqual(check(*LESSONS, *near).page, UNKNOWN)
        self.assertEqual(check(*LESSONS, *far).page, TRAIN)
        marks = [Word('sp_result', .5, .12), Word('sp_result_reward', .5, .65)]
        split = [('Items', .41, .35), ('Obtained', .51, .35)]
        self.assertEqual(check(*split, marks=marks).page, UNKNOWN)

    def test_upper_right_ratio_has_only_one_owner(self):
        split = [(LIMIT, .66, .10), ('3/240', .765, .10)]
        result = check(*LESSONS, *split)
        self.assertEqual([(i.name, i.value) for i in result.items], [(LIMIT, '3/240')])
        split = [(LIMIT, .66, .10), ('精力', .75, .10), ('3/240', .765, .10)]
        result = check(*LESSONS, *split)
        self.assertNotIn('3/240', result.report())

    def test_manual_entry_uses_no_input_interface(self):
        import src
        selected = check(*LESSONS, ('200/240', .84, .07))
        emitted = Mock()

        class Base:
            def __init__(self):
                self.default_config, self.config_type = {}, {}
                self.config = {'最低置信度（%）': 70}
                self.executor = SimpleNamespace(feature_set=None)
                self.sleep, self.ocr, self.info_set = Mock(), Mock(), Mock()

        ok, kit, reader = ModuleType('ok'), ModuleType('ok.ui.qt.kit'), ModuleType('src.read_daily')
        ok.BaseTask = Base
        ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=emitted)))
        kit.icon = lambda name: name
        reader.analyze = Mock(return_value=(selected, None, None))
        with patch.dict(sys.modules, {'ok': ok, 'ok.ui.qt.kit': kit, 'src.read_daily': reader}):
            filename = Path(src.__file__).parent/'tasks'/'TrainingReadTask.py'
            spec = importlib.util.spec_from_file_location('test_training_read_entry', filename)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            task = module.TrainingReadTask()
            a, b = SimpleNamespace(size=1), SimpleNamespace(size=1)
            task.next_frame = Mock(side_effect=[a, b])
            task.run()
            self.assertEqual(emitted.call_args.args[1].page, TRAIN)
            task.next_frame = Mock(return_value=a)
            task.run()
            self.assertEqual(emitted.call_args.args[1].page, UNKNOWN)
