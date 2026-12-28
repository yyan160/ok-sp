"""Offline P0 sign-in candidate tests: no game, WGC, or native input calls."""
import importlib.util
from pathlib import Path
import shutil
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.daily import Word
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import ActionPlan, EvidenceLevel, ModuleStatus
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules.reward_ui import (
    HOME, MENU, EVENTS, SIGN, OVERLAY, ESC, CLOSE, UNKNOWN, Snapshot, Target,
    Feature, Profile, classify, required_features, NativeRewardDriver,
    LOCKED, OBSERVE_SIGNIN, SINGLE_CLAIM_MANUAL_DISMISS,
)
from src.daily_flow.modules.signin import SignInModule, parse_sign, READY, DONE, WAIT
from src.daily_flow.report import DailyReport
from src.signin import OPENING_CELLS


def page(name, key=ESC, point=None, payload=()):
    return Snapshot(name, (Target(key, point),), payload)


def sign_words(states=(DONE, DONE, READY, WAIT, WAIT, WAIT, WAIT)):
    result = [Word('城中大事', .065, .055), Word('开幕签到', .92, .17),
              Word('开幕签到', .10, .27), Word('明日可领', .627, .45)]
    for i, (x, state) in enumerate(zip(OPENING_CELLS, states), 1):
        result.extend((Word(f'{i:02}', x, .57), Word(state, x, .865)))
    return result


class Driver:
    pending = None

    def __init__(self, journal, fail=None):
        self.journal, self.fail = journal, fail
        self.sent = []

    def send(self, key, boxes):
        if key in ('signin_claim', CLOSE):
            assert self.journal.has_pending()
        self.sent.append(key)
        if key == self.fail:
            raise OSError('synthetic private exception')


class FakeFeatures:
    def __init__(self, names):
        self.names = None if names is None else set(names)

    def feature_exists(self, name):
        return self.names is None or name in self.names


class FakeNative:
    size = (1920, 1080)
    target = 1

    def __init__(self):
        self.hwnd_window = SimpleNamespace(hwnd=1, visible_monitors=[])
        self.sent = []
        self.guards = []

    def check(self):
        return True

    def send_reward_point(self, action, point, guard):
        self.guards.append(guard)
        guard()
        self.sent.append((action, point))


def scoped_profile(scope, *, steps=None, include_days=(3,), anchors=True, close=True):
    base = {'native_timestamp', 'native_privacy'} | {f'signin:day{d:02}' for d in include_days}
    if scope == SINGLE_CLAIM_MANUAL_DISMISS:
        base |= {'signin:claim', 'signin:overlay'}
    if steps is not None:
        base = set(steps)
    nav = ((('home', Feature('sp_auto_home_anchor', (0, 0, .15, .12))),
            ('menu', Feature('sp_auto_menu_anchor', (.10, .24, .30, .32))))
           if anchors else ())
    icons = tuple((d, Feature(f'sp_auto_sign_icon_{d:02}', (.48, .63, .58, .80)))
                  for d in include_days)
    return Profile(
        verified_steps=frozenset(base),
        close_point=(200, 500) if close else None,
        sign_icons=icons,
        navigation_anchors=nav,
        execution_scope=scope,
    )


def boxes_for(words):
    return [SimpleNamespace(name=w.text, x=round(w.x * 1920) - 5,
                            y=round(w.y * 1080) - 5, width=10, height=10)
            for w in words]


class FakeRunTask:
    def __init__(self, tags, boxes_by_tag, auto_auth=True):
        self.native = FakeNative()
        self.frames = iter([SimpleNamespace(shape=(1080, 1920, 3), tag=tag) for tag in tags])
        self.boxes_by_tag = boxes_by_tag
        self.config = {'自动执行授权': auto_auth}
        self.ocr_calls = 0
        self.executor = SimpleNamespace(
            feature_set=FakeFeatures(None),
            _last_frame_time=0.0,
            exit_event=SimpleNamespace(is_set=lambda: False),
            check_enabled=lambda: None,
            method=SimpleNamespace(hwnd_window=self.native.hwnd_window),
            interaction=SimpleNamespace(foreground_input=lambda: self.native),
        )

    def next_frame(self):
        self.executor._last_frame_time += 0.1
        return next(self.frames)

    def ocr(self, frame=None, **kwargs):
        self.ocr_calls += 1
        return boxes_for(self.boxes_by_tag[frame.tag])

    def sleep(self, _):
        return None


class SigninRewardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(__file__).resolve().parent / ('.tmp-' + self._testMethodName)
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp.mkdir()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.journal = ActionJournal(self.tmp / 'daily.json', self.tmp / 'estate.txt')
        self.task = SimpleNamespace(sleep=Mock())
        self.gateway = ActionGateway(self.task, self.journal)
        self.lease = WindowLeaseManager().acquire()
        self.addCleanup(self.lease.release)

    def run_flow(self, module, snapshots, fail=None, start_at_open=False):
        driver = Driver(self.journal, fail)
        it = iter(snapshots)
        result = module.execute(self.task, self.lease, self.gateway, driver,
                                lambda: next(it), start_at_open=start_at_open)
        return result, driver

    def sign_views(self):
        before = parse_sign(sign_words(), page(SIGN), {3: (985, 760)})
        after = parse_sign(sign_words((DONE, DONE, DONE, WAIT, WAIT, WAIT, WAIT)), page(SIGN))
        home = page(HOME)
        menu = page(MENU, 'events_entry', (400, 450))
        events = page(EVENTS, 'sign_entry', (200, 290))
        overlay = page(OVERLAY, CLOSE, (100, 100))  # synthetic only, not a production point
        return ([home] * 3 + [menu] * 3 + [events] * 3 + [before] * 3 + [overlay] * 3
                + [after] * 3 + [page(EVENTS)] * 3 + [page(MENU)] * 3 + [home] * 2)

    def test_sign_layout_all_columns_tomorrow_and_after_claim(self):
        before = parse_sign(sign_words(), page(SIGN), {3: (985, 760)})
        self.assertEqual(before.page, SIGN)
        self.assertEqual(before.payload, (DONE, DONE, READY, WAIT, WAIT, WAIT, WAIT))
        self.assertEqual(before.payload[:2], (DONE, DONE))
        self.assertEqual(before.payload[2], READY)
        self.assertEqual(before.payload[3:], (WAIT, WAIT, WAIT, WAIT))
        self.assertEqual(before.target('signin_claim').point, (985, 760))

        after = parse_sign(sign_words((DONE, DONE, DONE, WAIT, WAIT, WAIT, WAIT)), page(SIGN))
        self.assertEqual(after.payload, (DONE, DONE, DONE, WAIT, WAIT, WAIT, WAIT))
        self.assertIsNone(after.target('signin_claim'))
        self.assertTrue(SignInModule().verified(before, after))

    def test_sign_conflicts_and_uncertain_ocr_fail_closed(self):
        base = page(SIGN)
        self.assertIsNone(parse_sign(sign_words(), base).target('signin_claim'))
        self.assertIsNone(parse_sign(sign_words(), base, {3: (1300, 760)}).target('signin_claim'))
        self.assertNotEqual(parse_sign(sign_words((DONE, READY, READY, WAIT, WAIT, WAIT, WAIT)),
                                      base, {2: (815, 760), 3: (1012, 760)}).page, SIGN)
        self.assertNotEqual(parse_sign(sign_words()[:-1], base, {3: (985, 760)}).page, SIGN)
        self.assertNotEqual(parse_sign(sign_words() + [Word('已获得', .5, .2)],
                                       base, {3: (985, 760)}).page, SIGN)
        self.assertNotEqual(parse_sign(sign_words() + [Word(READY, .526, .865)],
                                       base, {3: (985, 760)}).page, SIGN)

    def test_sign_full_candidate(self):
        result, driver = self.run_flow(SignInModule(), self.sign_views())
        self.assertEqual(result.status, ModuleStatus.COMPLETED)
        self.assertEqual(result.verified_actions, 1)
        self.assertTrue(result.returned_home)
        self.assertEqual(driver.sent,
                         [ESC, 'events_entry', 'sign_entry', 'signin_claim', CLOSE, ESC, ESC, ESC])
        self.assertFalse(self.journal.has_pending())

    def test_sign_failed_claim_no_retry(self):
        result, driver = self.run_flow(SignInModule(), self.sign_views(), fail='signin_claim')
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(driver.sent.count('signin_claim'), 1)
        self.assertTrue(self.journal.has_pending())
        self.assertNotIn('private', result.note)

    def test_sign_changed_fresh_before_claim(self):
        seq = self.sign_views()
        seq[11] = page(SIGN, payload=(DONE,) * 7)
        result, driver = self.run_flow(SignInModule(), seq)
        self.assertNotIn('signin_claim', driver.sent)
        self.assertFalse(self.journal.has_pending())
        self.assertFalse(result.returned_home)

    def test_page_switch_stops_before_claim(self):
        seq = self.sign_views()
        seq[11] = page(MENU)
        result, driver = self.run_flow(SignInModule(), seq)
        self.assertNotIn('signin_claim', driver.sent)
        self.assertFalse(self.journal.has_pending())
        self.assertFalse(result.returned_home)

    def test_wrong_page_popup_stops_before_claim(self):
        seq = [page(HOME)] * 3 + [page(OVERLAY, CLOSE, (100, 100))] * 12
        result, driver = self.run_flow(SignInModule(), seq)
        self.assertEqual(driver.sent, [ESC])
        self.assertFalse(self.journal.has_pending())
        self.assertNotEqual(result.status, ModuleStatus.COMPLETED)

    def test_ocr_uncertain_no_input(self):
        result, driver = self.run_flow(SignInModule(), [Snapshot()] * 12)
        self.assertEqual(driver.sent, [])
        self.assertFalse(self.journal.has_pending())
        self.assertNotEqual(result.status, ModuleStatus.COMPLETED)

    def test_wrong_post_claim_state_keeps_pending(self):
        seq = self.sign_views()[:15] + [page(SIGN, payload=(DONE,) * 7)] * 12
        result, driver = self.run_flow(SignInModule(), seq)
        self.assertEqual(result.status, ModuleStatus.UNCERTAIN)
        self.assertEqual(driver.sent.count(CLOSE), 1)
        self.assertTrue(self.journal.has_pending())

    def test_overlay_permission_exact_once(self):
        plan = ActionPlan('signin', 'one', SIGN, 'signin_claim', 'receipt', mutating=True)
        token = self.journal.begin(plan)
        driver = Driver(self.journal)
        overlay = page(OVERLAY, CLOSE, (100, 100))
        close = ActionPlan('signin', 'two', OVERLAY, CLOSE, 'close')
        dispatch = lambda p, t: self.gateway.dispatch(
            p, self.lease, driver=driver,
            observe_fresh=lambda: (overlay, overlay.targets),
            target_ok=lambda *_: True, continuation_token=t)
        with self.assertRaises(RuntimeError):
            dispatch(close, 'wrong')
        with self.assertRaises(RuntimeError):
            dispatch(ActionPlan('mail', 'two', OVERLAY, CLOSE, 'close'), token)
        with self.assertRaises(RuntimeError):
            dispatch(ActionPlan('signin', 'two', OVERLAY, ESC, 'close'), token)
        dispatch(close, token)
        with self.assertRaises(RuntimeError):
            dispatch(close, token)
        self.assertEqual(driver.sent, [CLOSE])
        self.assertTrue(self.journal.has_pending())

    def test_default_signin_never_starts_native(self):
        module = SignInModule()
        self.assertEqual(module.evidence_level, EvidenceLevel.OFFLINE_VERIFIED)
        result = module.run(self.task, self.lease, self.gateway)
        self.assertEqual(result.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertEqual(result.actions, 0)

    def test_cancel_propagates_without_input(self):
        class Stopped(Exception):
            pass

        errors = ModuleType('ok.task.exceptions')
        errors.FinishedException = Stopped
        errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
        ok = ModuleType('ok')
        ok.task = ModuleType('ok.task')
        ok.task.exceptions = errors
        with patch.dict(sys.modules, {'ok': ok, 'ok.task': ok.task,
                                      'ok.task.exceptions': errors}):
            driver = Driver(self.journal)

            def read_until_cancel():
                if driver.sent or journal_calls['n'] >= 2:
                    raise Stopped()
                journal_calls['n'] += 1
                return page(HOME)

            journal_calls = {'n': 0}
            with self.assertRaises(Stopped):
                SignInModule().execute(self.task, self.lease, self.gateway, driver,
                                       read_until_cancel)
        self.assertEqual(driver.sent, [])

    def test_report_records_signin_result(self):
        result, _ = self.run_flow(SignInModule(), self.sign_views())
        report = DailyReport.create()
        report.modules.append(result)
        report.action_count = result.actions
        report.verified_count = result.verified_actions
        report.returned_home = result.returned_home
        report.finish('completed')
        observation = report.to_observation()
        self.assertEqual(observation.items[0].value, 'completed')
        self.assertIn('动作 8', report.summary())

    def test_daily_excludes_signin_even_with_legacy_switch(self):
        import src
        class Base:
            def __init__(self):
                self.default_config, self.config_type = {}, {}
                self.exit_after_task = False
                self.executor = SimpleNamespace(check_enabled=Mock(), exit_event=Mock(is_set=Mock(return_value=False)))
            def log_warning(self, *_, **__):
                pass
            def info_set(self, *_):  # OK BaseTask 自带信息栏写入
                pass
        ok, kit, errors = (ModuleType(name) for name in
                           ('ok', 'ok.ui.qt.kit', 'ok.task.exceptions'))
        ok.BaseTask = Base
        ok.og = SimpleNamespace(my_app=SimpleNamespace(ready=SimpleNamespace(emit=Mock())))
        errors.FinishedException = type('FinishedException', (Exception,), {})
        errors.TaskDisabledException = type('TaskDisabledException', (Exception,), {})
        kit.icon = lambda name: name
        with patch.dict(sys.modules, {'ok': ok, 'ok.ui.qt.kit': kit,
                                      'ok.task.exceptions': errors}):
            sys.modules.pop('src.tasks.BaseSPTask', None)
            file = Path(src.__file__).parent / 'tasks' / 'DailyUnifiedTask.py'
            spec = importlib.util.spec_from_file_location('test_daily_unified_signin', file)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        task = module.DailyUnifiedTask()
        self.assertNotIn('活动签到', task.default_config)
        for config in (task.default_config, {**task.default_config, '活动签到': True}):
            task.config = config
            self.assertEqual([m.module_id for m in task.build_modules()],
                             ['estate', 'estate_assist', 'mail', 'reputation', 'achievement', 'gift', 'roam', 'detective'])

    def test_missing_mail_anchor_still_classifies_signin(self):
        profile = Profile(
            navigation_anchors=(
                ('home', Feature('sp_auto_home_anchor', (0, 0, .15, .12))),
                ('menu', Feature('sp_auto_menu_anchor', (.10, .24, .30, .32))),
            ),
            execution_scope=LOCKED,
        )
        names = {profile.feature(k).name for k in required_features('signin')}
        self.assertNotIn('sp_auto_mail_anchor', names)
        features = FakeFeatures(names)

        def hit(frame, features, spec):
            if spec.name == 'sp_auto_events_anchor':
                return (100, 60)
            if spec.name == 'sp_auto_sign_anchor':
                return (1800, 180)
            return None

        with patch('src.daily_flow.modules.reward_ui.unique_hit', side_effect=hit):
            snapshot, _ = classify(object(), features, profile, 'signin')
        self.assertEqual(snapshot.page, SIGN)
        self.assertNotIn('sp_auto_mail_anchor', names)

    def test_partial_unknown_overlay_classifier_rejects_cta(self):
        profile = Profile(
            navigation_anchors=(
                ('home', Feature('sp_auto_home_anchor', (0, 0, .15, .12))),
                ('menu', Feature('sp_auto_menu_anchor', (.10, .24, .30, .32))),
            ),
            execution_scope=LOCKED,
        )
        names = {profile.feature(k).name for k in required_features('signin')}
        features = FakeFeatures(names)

        def hit(frame, features, spec):
            if spec.name == 'sp_auto_reward_title':
                return (960, 220)
            if spec.name == 'sp_auto_sign_anchor':
                return (1800, 180)
            return None

        with patch('src.daily_flow.modules.reward_ui.unique_hit', side_effect=hit):
            snapshot, _ = classify(object(), features, profile, 'signin')
        self.assertEqual(snapshot.page, UNKNOWN)

    def test_unknown_decision_zero_input_without_return(self):
        unknown = page(SIGN, payload=(WAIT,) * 7)
        result, driver = self.run_flow(SignInModule(), [unknown, unknown], start_at_open=True)
        self.assertEqual(driver.sent, [])
        self.assertEqual(result.status, ModuleStatus.UNCONFIRMED)
        self.assertFalse(result.returned_home)

    def test_profile_missing_scope_evidence_rejected(self):
        profile = scoped_profile(
            SINGLE_CLAIM_MANUAL_DISMISS,
            steps={'native_timestamp', 'native_privacy', 'signin:claim', 'signin:day03'})
        module = SignInModule(profile)
        self.assertFalse(module.scope_permitted(SINGLE_CLAIM_MANUAL_DISMISS))
        result = module.run(self.task, self.lease, self.gateway)
        self.assertEqual(result.status, ModuleStatus.NOT_IMPLEMENTED)
        self.assertEqual(result.actions, 0)

    def test_read_only_observe_scope_zero_input(self):
        profile = scoped_profile(
            OBSERVE_SIGNIN,
            steps={'native_timestamp', 'native_privacy', 'signin:day03'})
        module = SignInModule(profile)
        self.assertTrue(module.scope_permitted(OBSERVE_SIGNIN))
        task = FakeRunTask(['before', 'before'], {'before': sign_words()}, auto_auth=False)

        def hit(frame, features, spec):
            if spec.name == 'sp_auto_sign_anchor':
                return (1800, 180)
            if spec.name == 'sp_auto_sign_icon_03' and frame.tag == 'before':
                return (1000, 762)
            return None

        with patch('src.daily_flow.modules.reward_ui.unique_hit', side_effect=hit):
            result = module.run(task, self.lease, self.gateway)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertEqual(result.actions, 0)
        self.assertEqual(task.native.sent, [])

    def test_single_claim_manual_dismiss_run_no_navigation_or_return(self):
        profile = scoped_profile(SINGLE_CLAIM_MANUAL_DISMISS)
        module = SignInModule(profile)
        self.assertTrue(module.scope_permitted(SINGLE_CLAIM_MANUAL_DISMISS))
        after_words = sign_words((DONE, DONE, DONE, WAIT, WAIT, WAIT, WAIT))
        task = FakeRunTask(
            ['before', 'before', 'before', 'overlay', 'overlay', 'after', 'after'],
            {'before': sign_words(), 'overlay': [], 'after': after_words})

        def hit(frame, features, spec):
            if frame.tag == 'overlay':
                if spec.name == 'sp_auto_reward_title':
                    return (960, 220)
                if spec.name == 'sp_auto_reward_close_hint':
                    return (960, 970)
                return None
            if spec.name == 'sp_auto_sign_anchor':
                return (1800, 180)
            if spec.name == 'sp_auto_sign_icon_03' and frame.tag == 'before':
                return (1000, 762)
            return None

        with patch('src.daily_flow.modules.reward_ui.unique_hit', side_effect=hit):
            result = module.run(task, self.lease, self.gateway)
        self.assertEqual(result.status, ModuleStatus.PARTIAL)
        self.assertEqual(result.actions, 1)
        self.assertEqual(result.verified_actions, 1)
        self.assertEqual(task.native.sent, [('signin_claim', (1000, 762))])
        self.assertFalse(result.returned_home)
        self.assertFalse(self.journal.has_pending())

    def test_controlled_scope_allowed_actions(self):
        native = FakeNative()
        task = SimpleNamespace(config={'自动执行授权': True})
        single = NativeRewardDriver(native, task, self.lease, self.gateway,
                                    allowed_actions={'signin_claim'})
        with self.assertRaises(RuntimeError):
            single.send(ESC, (Target(ESC, None),))
        observe = NativeRewardDriver(native, task, self.lease, self.gateway,
                                     allowed_actions=set())
        with self.assertRaises(RuntimeError):
            observe.send('signin_claim', (Target('signin_claim', (1000, 762)),))
        self.assertEqual(native.sent, [])

    def test_input_guard_rechecks_authorization_at_send_time(self):
        native = FakeNative()
        task = SimpleNamespace(config={'自动执行授权': True})
        driver = NativeRewardDriver(native, task, self.lease, self.gateway,
                                    allowed_actions={'signin_claim'})
        driver.send('signin_claim', (Target('signin_claim', (1000, 762)),))
        task.config['自动执行授权'] = False
        with self.assertRaises(RuntimeError):
            native.guards[-1]()


if __name__ == '__main__':
    unittest.main()
