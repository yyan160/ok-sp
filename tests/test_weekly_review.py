"""重案回顾次数只读解析与每周记录的离线测试。"""
from datetime import datetime, timedelta, timezone
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from src.daily_flow.modules import weekly_review as wr

TZ = timezone(timedelta(hours=8))


class WeeklyViewTests(TestCase):
    def _read(self, texts):
        frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
        with patch.object(wr, '_read', return_value=[SimpleNamespace(text=t) for t in texts]):
            return wr.read_weekly_view(SimpleNamespace(), frame)

    def test_reads_label_remaining_and_title_together(self):
        view = self._read(['告别与焚毁', '本周可收取奖励次数：2/3'])
        self.assertEqual((view.title, view.remaining, view.limit), ('告别与焚毁', 2, 3))

    def test_title_is_accepted_in_either_ocr_order(self):
        for texts in (['告别与焚毁', '本周可收取奖励次数：2/3'],
                      ['本周可收取奖励次数：2/3', '告别与焚毁'],
                      ['本周可收取奖励次数：', '2/3', '永恒与瞬息']):
            view = self._read(texts)
            self.assertIsNotNone(view)
            self.assertEqual((view.remaining, view.limit), (2, 3))

    def test_missing_or_ambiguous_title_is_unknown(self):
        self.assertIsNone(self._read(['本周可收取奖励次数：2/3']))
        self.assertIsNone(self._read(['本周可收取奖励次数：2/3', '焚毁']))
        self.assertIsNone(self._read(['告别与焚毁', '永恒与瞬息', '本周可收取奖励次数：2/3']))

    def test_zero_remaining_is_valid_but_missing_label_is_unknown(self):
        view = self._read(['永恒与瞬息', '本周可收取奖励次数0/3'])
        self.assertEqual((view.remaining, view.limit), (0, 3))
        self.assertIsNone(self._read(['告别与焚毁', '31/240']))
        self.assertIsNone(self._read(['本周可收取奖励次数：4/3']))
        self.assertIsNone(self._read(['本周可收取奖励次数：-1/3']))

    def test_wrong_frame_size_is_not_read(self):
        with patch.object(wr, '_read') as read:
            self.assertIsNone(wr.read_weekly_view(SimpleNamespace(), np.zeros((961, 1708, 3))))
            read.assert_not_called()


class WeeklyLedgerTests(TestCase):
    def test_records_only_zero_remaining_and_invalidates_next_week(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            now = datetime(2026, 12, 21, 22, 0, tzinfo=TZ)
            self.assertIsNone(ledger.problem())
            self.assertFalse(ledger.exhausted('告别与焚毁', '三阶', now=now))
            ledger.record_exhausted('告别与焚毁', '三阶', wr.WeeklyView('告别与焚毁', 0, 3), now=now)
            self.assertTrue(ledger.exhausted('告别与焚毁', '三阶', now=now + timedelta(hours=2)))
            self.assertFalse(ledger.exhausted('告别与焚毁', '二阶', now=now))
            self.assertFalse(ledger.exhausted('永恒与瞬息', '三阶', now=now))
            self.assertFalse(ledger.exhausted('告别与焚毁', '三阶', now=now + timedelta(days=7)))

    def test_record_rejects_nonzero_or_mismatched_view(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            now = datetime(2026, 12, 21, 22, 0, tzinfo=TZ)
            for view in (wr.WeeklyView('告别与焚毁', 1, 3), wr.WeeklyView('永恒与瞬息', 0, 3),
                         SimpleNamespace(title='告别与焚毁', remaining=0, limit=3),
                         wr.WeeklyView('告别与焚毁', 0, 0)):
                with self.assertRaises(ValueError):
                    ledger.record_exhausted('告别与焚毁', '三阶', view, now=now)
            self.assertFalse(ledger.exhausted('告别与焚毁', '三阶', now=now))
            self.assertFalse(ledger.exhausted('永恒与瞬息', '三阶', now=now))

    def test_cross_week_observation_is_not_written_into_new_week(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            view = wr.WeeklyView('告别与焚毁', 0, 3)
            observed = datetime(2026, 12, 27, 23, 59, tzinfo=TZ)  # 2026-W52 周日
            written = datetime(2026, 12, 28, 0, 1, tzinfo=TZ)  # 2026-W53 周一
            with self.assertRaises(ValueError):
                ledger.record_exhausted('告别与焚毁', '最高已解锁', view,
                                        observed_at=observed, now=written)
            self.assertFalse(ledger.exhausted('告别与焚毁', '最高已解锁', now=written))
            self.assertFalse(ledger.exhausted('告别与焚毁', '最高已解锁', now=observed))
            # 同周内观测并写入：按观测时刻所属周记录。
            ledger.record_exhausted('告别与焚毁', '最高已解锁', view,
                                    observed_at=observed, now=observed)
            self.assertTrue(ledger.exhausted('告别与焚毁', '最高已解锁', now=observed))
            self.assertFalse(ledger.exhausted('告别与焚毁', '最高已解锁', now=written))

    def test_observation_at_new_year_is_recorded_in_its_own_week(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            view = wr.WeeklyView('永恒与瞬息', 0, 3)
            old = datetime(2027, 1, 3, 23, 30, tzinfo=TZ)  # 2026-W53
            new = datetime(2027, 1, 4, 0, 30, tzinfo=TZ)  # 2027-W01
            with self.assertRaises(ValueError):
                ledger.record_exhausted('永恒与瞬息', '最高已解锁', view, observed_at=old, now=new)
            ledger.record_exhausted('永恒与瞬息', '最高已解锁', view, observed_at=new, now=new)
            self.assertTrue(ledger.exhausted('永恒与瞬息', '最高已解锁', now=new))
            self.assertFalse(ledger.exhausted('永恒与瞬息', '最高已解锁', now=old))

    def test_corrupt_or_misshapen_file_is_reported_as_problem(self):
        for text in ('{broken', '[]', '{"exhausted": []}', '{"exhausted": {"告别与焚毁": "x"}}',
                     '{"exhausted": {"告别与焚毁": 0}}'):
            with tempfile.TemporaryDirectory() as folder:
                path = f'{folder}/weekly-review.json'
                with open(path, 'w', encoding='utf-8') as handle:
                    handle.write(text)
                ledger = wr.WeeklyLedger(path)
                self.assertIsNotNone(ledger.problem(), text)
                self.assertFalse(ledger.exhausted('告别与焚毁', '三阶'))
                with self.assertRaises(ValueError):
                    ledger.record_exhausted('告别与焚毁', '三阶', wr.WeeklyView('告别与焚毁', 0, 3))

    def test_missing_file_has_no_problem(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            self.assertIsNone(ledger.problem())
            self.assertFalse(ledger.exhausted('告别与焚毁', '三阶'))

    def test_describe_and_clear_only_the_current_week(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = wr.WeeklyLedger(f'{folder}/weekly-review.json')
            now = datetime(2026, 12, 21, 22, 0, tzinfo=TZ)
            self.assertIn('暂无', ledger.describe(now=now))
            ledger.record_exhausted('告别与焚毁', '三阶', wr.WeeklyView('告别与焚毁', 0, 3), now=now)
            ledger.record_exhausted('永恒与瞬息', '最高已解锁', wr.WeeklyView('永恒与瞬息', 0, 3), now=now)
            report = ledger.describe(now=now)
            self.assertIn('告别与焚毁 · 三阶', report)
            self.assertIn('永恒与瞬息 · 最高已解锁', report)
            self.assertEqual(ledger.clear_current_week(now=now), 2)
            self.assertIn('暂无', ledger.describe(now=now))
            self.assertFalse(ledger.exhausted('告别与焚毁', '三阶', now=now))
            self.assertEqual(ledger.clear_current_week(now=now), 0)

    def test_clear_keeps_other_weeks_and_refuses_corrupt_ledger(self):
        with tempfile.TemporaryDirectory() as folder:
            path = f'{folder}/weekly-review.json'
            ledger = wr.WeeklyLedger(path)
            old = datetime(2026, 12, 21, 22, 0, tzinfo=TZ)
            newer = old + timedelta(days=7)
            ledger.record_exhausted('永恒与瞬息', '最高已解锁', wr.WeeklyView('永恒与瞬息', 0, 3), now=old)
            ledger.record_exhausted('告别与焚毁', '二阶', wr.WeeklyView('告别与焚毁', 0, 3), now=newer)
            self.assertEqual(ledger.clear_current_week(now=newer), 1)
            self.assertTrue(ledger.exhausted('永恒与瞬息', '最高已解锁', now=old))
            with open(path, 'w', encoding='utf-8') as handle:
                handle.write('{broken')
            self.assertIn('账本异常', ledger.describe())
            with self.assertRaises(ValueError):
                ledger.clear_current_week()
