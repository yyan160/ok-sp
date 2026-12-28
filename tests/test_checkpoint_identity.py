"""#376 仅使用合成画面、虚构账号和临时文件。"""
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np

from src import daily_checkpoint_context as adapter
from src.daily_flow import checkpoint_identity as identity
from src.daily_flow.daily_resume import CheckpointStore, from_daily_report
from src.daily_flow.report import DailyReport
from src.daily_flow.window_lease import acquire_window_lease
from src.daily_resume_dialog import inspect_resume


UID = '100200300'
START = datetime(2026, 12, 26, 3, 59, 58, tzinfo=timezone(timedelta(hours=8)))
WINDOW = NS(size=(1280, 720), pid=1)


def frame():
    return np.zeros((720, 1280, 3), dtype=np.uint8)


class IdentityTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / 'daily-resume.json'
        self.key = self.path.with_suffix('.key')

    def observe(self, *, create=False, numbers=(UID, UID), frames=None, window=None, times=None):
        inputs = iter(frames if frames is not None else [(frame(), 1.), (frame(), 2.)])
        return identity.observe_identity(
            self.path, create=create, binding=window or (lambda: WINDOW), capture=lambda: next(inputs),
            read_uid=Mock(side_effect=numbers), now=Mock(side_effect=times or [START] * 4),
            clock=Mock(side_effect=[1., 1.5]))

    def test_cycle_rejects_uncertain_hour_and_requires_timezone(self):
        self.assertEqual(identity.local_cycle(START), 'cn:2026-12-25')
        self.assertEqual(identity.local_cycle(START.astimezone(timezone.utc)), 'cn:2026-12-25')
        self.assertFalse(identity.local_cycle(START.replace(tzinfo=None)))
        for minute in (0, 59):
            self.assertFalse(identity.local_cycle(START.replace(hour=4, minute=minute)))
        self.assertEqual(identity.local_cycle(START.replace(hour=5, minute=0)), 'cn:2026-12-26')

    def test_no_evidence_when_frames_are_stale_ambiguous_or_target_changes(self):
        raw = frame()
        for case in (
            dict(frames=[(raw, 1.), (raw.view(), 2.)]),
            dict(frames=[(raw, 1.), (frame(), 1.)]),
            dict(frames=[(raw, None)]),
            dict(frames=[(raw, 1.), (raw[:400], 2.)]),
            dict(window=Mock(side_effect=[WINDOW, WINDOW, WINDOW, NS(size=WINDOW.size, pid=2)])),
            dict(window=lambda: None),
            dict(numbers=[UID, '100200301']), dict(numbers=[None, UID]),
            dict(numbers=[UID, None]), dict(numbers=['1002', '1002']),
            dict(numbers=['100200300.0'] * 2),
            dict(times=[START, START, START, START.replace(hour=5)]),
            dict(times=[START, START, START, START - timedelta(minutes=1)]),
        ):
            with self.subTest(inputs=list(case)):
                self.assertEqual(self.observe(create=True, **case), identity.CheckpointIdentity())
                self.assertFalse(self.key.exists())

    def test_missing_or_damaged_local_key_cannot_be_replaced_by_preview(self):
        self.assertFalse(self.observe().account_digest)
        self.assertFalse(self.key.exists())
        self.key.write_bytes(b'broken')
        for create in (True, False):
            self.assertFalse(self.observe(create=create).account_digest)
            self.assertEqual(self.key.read_bytes(), b'broken')

    def test_checkpoint_roundtrip_switch_account_and_cycle_never_expose_uid(self):
        saved = self.observe(create=True)
        self.assertTrue(saved.account_digest)
        store = CheckpointStore(self.path)
        store.save(from_daily_report(
            DailyReport.create(), ('mail',), cycle_key=saved.cycle_key,
            account_digest=saved.account_digest, config_digest='plan'))
        original = self.path.read_bytes()
        self.assertNotIn(UID.encode(), original)
        for evidence, reason in [
            (self.observe(), 'ok'),
            (self.observe(numbers=['100200301'] * 2), 'account_changed'),
            (self.observe(times=[START + timedelta(days=1)] * 4), 'cycle_changed'),
        ]:
            model = inspect_resume(
                store, current_cycle_key=evidence.cycle_key, current_account_digest=evidence.account_digest,
                current_order=('mail',), current_config_digest='plan', live_pending_records=())
            self.assertEqual(model.reason_code, reason)
            self.assertFalse(model.auto_start)
            self.assertEqual(self.path.read_bytes(), original)
        self.key.unlink()
        self.assertNotEqual(self.observe(create=True).account_digest, saved.account_digest)

    def test_preview_refuses_a_busy_window(self):
        with acquire_window_lease(), patch.object(adapter, 'read_bound_identity') as read:
            self.assertEqual(adapter.preview_identity(None, self.path, lambda: False),
                             identity.CheckpointIdentity())
            read.assert_not_called()

    @unittest.skipUnless(find_spec('ok') and find_spec('win32gui'), '需要 Windows 和 OK')
    def test_only_approved_bound_host_can_supply_an_identity(self):
        from ok import og
        from src import windows

        window = NS(hwnd=5)
        capture = NS(capture_hwnd=5)
        task = NS(executor=NS(method=capture))
        dm = NS(hwnd_window=window)
        info = dict(pid=123, create_time=456., launcher_root='SilverPalaceLauncherCN')
        self.enterContext(patch.object(og, 'device_manager', dm, create=True))
        self.enterContext(patch.object(windows, '_capture_bound_game_info', return_value=info))
        self.enterContext(patch.object(windows, '_capture_ready', return_value=True))
        pressed = self.enterContext(patch('win32api.GetAsyncKeyState', return_value=0))
        for name, value in [('IsWindowVisible', True), ('IsIconic', False), ('GetWindowText', 'SilverPalace  '),
                            ('GetClassName', 'UnrealWindow'), ('GetClientRect', (0, 0, 1920, 1080))]:
            self.enterContext(patch('win32gui.' + name, return_value=value))

        bound = adapter._binding(task, capture)
        self.assertEqual((bound.pid, bound.size), (123, (1920, 1080)))
        with patch.dict(info, launcher_root='SilverPalaceLauncherGlobal'):
            self.assertIsNone(adapter._binding(task, capture))
        with patch.object(capture, 'capture_hwnd', 6):
            self.assertIsNone(adapter._binding(task, capture))
        with patch.object(dm, '_ok_switch_seq', 1, create=True):
            self.assertIsNone(adapter._binding(task, capture))
        dm.child_session_config = True
        dm._active_capture = lambda: 'ChildSession'
        self.assertIsNone(adapter._binding(task, capture))
        dm.child_session_config = False
        pressed.return_value = 0x8000
        self.assertIsNone(adapter._binding(task, capture))

    @unittest.skipUnless(find_spec('ok'), '需要 OK')
    def test_only_passive_capture_and_no_diagnostic_ocr(self):
        engine = Mock()
        engine.ocr.return_value = [[[[[10, 0]], ('UID', .97)], [[[20, 0]], (UID, .99)]]]
        capture = NS(capture_hwnd=100, last_frame_time=0)

        def take():
            capture.last_frame_time += 1
            return frame()

        capture.get_frame = Mock(side_effect=take)
        task = NS(executor=NS(method=capture, ocr_lib=lambda name: engine),
                  next_frame=Mock(side_effect=AssertionError), ocr=Mock(side_effect=AssertionError))
        real = identity.observe_identity

        def controlled(*args, **kwargs):
            return real(*args, **kwargs, now=lambda: START, clock=Mock(side_effect=[1., 1.2]))
        with patch.object(adapter, '_binding', return_value=WINDOW), \
                patch.object(adapter, 'observe_identity', side_effect=controlled):
            self.assertFalse(adapter.preview_identity(task, self.path, lambda: True).account_digest)
            capture.get_frame.assert_not_called()
            saved = adapter.read_bound_identity(task, self.path, create=True)
            self.assertTrue(saved.account_digest)
            self.assertEqual(adapter.preview_identity(task, self.path, lambda: False), saved)
            self.assertEqual(capture.get_frame.call_count, 4)
            self.assertEqual(engine.ocr.call_count, 4)
            capture.get_frame = Mock(return_value=frame())  # 时间未更新，不读缓存
            self.assertFalse(adapter.preview_identity(task, self.path, lambda: False).account_digest)
            self.assertEqual(engine.ocr.call_count, 4)
            task.next_frame.assert_not_called()
            task.ocr.assert_not_called()
