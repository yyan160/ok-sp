import importlib.util
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily import DONE, READY, UNKNOWN, Word, observe
from src.mail import MAIL, confirm_mail, inspect_mail, read_mail_crops


def english_mail():
    return [Word('Mail', .068, .063), Word('Attachments', .367, .725),
            Word('Claim', .877, .911), Word('ClaimAll', .197, .911),
            Word('DeleteRead', .078, .911)]


def box(w, width=1920, height=1080):
    return SimpleNamespace(name=w.text, x=w.x*width-1, y=w.y*height-1, width=2, height=2)


class MailTest(unittest.TestCase):
    def test_layout_visible_not_enabled_or_read(self):
        private = 'synthetic subject and body'
        frame = [*english_mail(), Word(private, .64, .33)]
        result = observe(list(map(box, frame)), 1920, 1080)
        self.assertEqual(result.page, MAIL)
        self.assertEqual([x.state for x in result.items], [UNKNOWN]*3)
        self.assertIn('全领按钮可见', result.report())
        self.assertNotIn(private, result.report())

    def test_only_unique_same_scope_marks_and_no_status_from_generic_dot(self):
        marks = [Word('sp_mail_single_ready', .877, .911), Word('sp_mail_all_ready', .197, .911),
                 Word('sp_mail_selected', .24, .33), Word('red_dot', .055, .33)]
        states = inspect_mail(english_mail(), marks).items
        self.assertEqual([x.state for x in states], [READY, READY, UNKNOWN])
        self.assertEqual(states[-1].value, UNKNOWN)
        other = [*marks, Word('sp_mail_unread', .055, .39)]
        self.assertEqual(inspect_mail(english_mail(), other).items[-1].value, UNKNOWN)
        current = [*marks, Word('sp_mail_unread', .055, .33)]
        self.assertEqual(inspect_mail(english_mail(), current).items[-1].value, '未读')
        read = [*marks, Word('sp_mail_read', .055, .33)]
        self.assertEqual(inspect_mail(english_mail(), read).items[-1].value, '已读')
        both = [*current, Word('sp_mail_read', .055, .33), Word('sp_mail_single_done', .88, .91)]
        self.assertEqual(inspect_mail(english_mail(), both).items[0].state, UNKNOWN)
        self.assertEqual(inspect_mail(english_mail(), both).items[-1].value, UNKNOWN)
        done = [Word('sp_mail_single_done', .88, .91)]
        self.assertEqual(inspect_mail(english_mail(), done).items[0].state, UNKNOWN)
        self.assertEqual(inspect_mail([*english_mail(), Word('Claim', .88, .91)], done).items[0].state, UNKNOWN)
        without_claim = [w for w in english_mail() if w.text != 'Claim']
        self.assertEqual(inspect_mail(without_claim, done).items[0].state, DONE)

    def test_sparrow_wrong_ratio_ambiguous_title_and_overlay(self):
        words = english_mail()
        story = [Word('SparrowMail', .068, .063), *words[1:]]
        for frame in (story, [*words, Word('Mail', .09, .085)], [*words, Word('ItemsObtained', .5, .40)],
                      [*words, Word('Attachments', .38, .73)]):
            self.assertEqual(inspect_mail(frame, ()).page, UNKNOWN)
        self.assertEqual(observe([box(w, 1280, 1024) for w in words], 1280, 1024).page, UNKNOWN)

    def test_claim_all_is_not_single_claim_and_wrong_cta_not_recognized(self):
        words = [w for w in english_mail() if w.text != 'Claim']
        words.extend([Word('Claim', .19, .91), Word('ClaimAll', .88, .91), Word('Claim', .87, .40)])
        marks = [Word('sp_mail_single_ready', .88, .91), Word('sp_mail_all_ready', .20, .911)]
        result = inspect_mail(words, marks)
        self.assertEqual(result.items[0].state, UNKNOWN)
        self.assertEqual(result.items[1].state, READY)

    def test_two_agree_or_clear_occluded_and_interrupted(self):
        ready = inspect_mail(english_mail(), (Word('sp_mail_single_ready', .88, .91),))
        self.assertEqual(confirm_mail(ready, ready).items[0].state, READY)
        different = inspect_mail([w for w in english_mail() if w.text != 'Claim'],
                                 (Word('sp_mail_single_done', .88, .91),))
        self.assertEqual(confirm_mail(ready, different).items[0].state, UNKNOWN)
        hidden = inspect_mail([*english_mail(), Word('ItemsObtained', .5, .43)], ())
        self.assertEqual(confirm_mail(ready, hidden).page, UNKNOWN)

    def test_roi_offsets_are_restored_and_out_of_crop_boxes_reject(self):
        import numpy as np
        frame = np.zeros((540, 960, 3), dtype=np.uint8)
        word = SimpleNamespace(name='test', x=3, y=5, width=9, height=8,
                               copy=lambda x_offset, y_offset: SimpleNamespace(x=3+x_offset, y=5+y_offset))
        invalid = SimpleNamespace(name='wrong', x=-1, y=5, width=9, height=8)
        result = list(read_mail_crops(frame, lambda _: [word, invalid]))
        self.assertEqual(len(result), 4)
        self.assertEqual([(b.x, b.y) for b in result],
                         [(int(x*960)+3, int(y*540)+5) for x,y in
                          ((.015,.025), (.31,.67), (.79,.86), (.15,.86))])

    def test_manual_task_entry_does_not_require_any_input_api(self):
        import src
        import numpy as np
        observed = inspect_mail(english_mail(), ())
        returned = Mock()

        class BaseTask:
            def __init__(self):
                self.default_config, self.config_type = {}, {}
                self.config = {'最低置信度（%）': 70}
                self.executor = SimpleNamespace(feature_set=None)
                self.sleep = Mock()
                self.info_set = Mock()
                self.log_warning = Mock()
                self.ocr = Mock(return_value=[])

        ok = ModuleType('ok')
        ok.BaseTask = BaseTask
        ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=returned)))
        kit = ModuleType('ok.ui.qt.kit')
        kit.icon = lambda name: name
        errors = ModuleType('ok.task.exceptions')
        errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
        errors.FinishedException = type('FinishedException', (Exception,), {})
        reader = ModuleType('src.read_daily')
        def analyze(frame, _, read):
            self.assertEqual(int(frame[165, 160, 0]), 255)  # Templates see the original frame.
            list(read(frame))
            return observed, None, None

        reader.analyze = Mock(side_effect=analyze)
        with patch.dict(sys.modules, {'ok': ok, 'ok.ui.qt.kit': kit, 'src.read_daily': reader,
                                     'ok.task.exceptions': errors}):
            spec = importlib.util.spec_from_file_location('mail_read_task_test',
                                                         Path(src.__file__).parent/'tasks'/'MailReadTask.py')
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            task = module.MailReadTask()
            a = np.zeros((270, 480, 3), dtype=np.uint8)
            a[165, 160] = 255  # Message body remains readable only in template frame, not any OCR crop.
            a[100, 50] = 255   # Left message list.
            a[210, 335] = 255  # Additional attachment details.
            for x, y in ((.068, .063), (.367, .725), (.197, .911), (.877, .911)):
                a[int(y*270), int(x*480)] = 100
            b = a.copy()
            task.next_frame = Mock(side_effect=[a, b])
            task.run()
            self.assertEqual(returned.call_args.args[1].page, MAIL)
            self.assertEqual(task.ocr.call_count, 8)
            for call in task.ocr.call_args_list:
                crop = call.kwargs['frame']
                self.assertEqual(int(crop.max()), 100, 'private text pixels must be outside all crops')
                self.assertFalse(np.shares_memory(a, crop))
                self.assertFalse(np.shares_memory(b, crop))
                self.assertFalse(call.kwargs['log'])
                self.assertFalse(call.kwargs['screenshot'])
            task.ocr.reset_mock()
            task.next_frame = Mock(return_value=np.zeros((270, 360, 3), dtype=np.uint8))
            task.run()
            self.assertEqual(returned.call_args.args[1].page, UNKNOWN)
            task.ocr.assert_not_called()
            task.next_frame = Mock(return_value=a)
            task.run()
            self.assertEqual(returned.call_args.args[1].page, UNKNOWN)
            task.next_frame = Mock(side_effect=[a, b])
            reader.analyze.side_effect = RuntimeError('private mail must not escape into logs')
            task.run()
            self.assertEqual(returned.call_args.args[1].page, UNKNOWN)
            self.assertEqual(task.log_warning.call_args.kwargs, {'screenshot': False})
            self.assertNotIn('private mail', task.log_warning.call_args.args[0])
            for stopped in (errors.TaskDisabledException, errors.FinishedException):
                task.next_frame = Mock(return_value=a)
                reader.analyze.side_effect = stopped
                with self.assertRaises(stopped):
                    task.run()
