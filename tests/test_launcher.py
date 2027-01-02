import sys
import unittest
from itertools import chain, repeat
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, call, patch

import numpy as np

from src import child_session_agent as agent
from src import launcher
from src.daily_flow.window_retry import INTERRUPTIONS, WindowTemporarilyBlocked, blocked


class LauncherClickTests(unittest.TestCase):
    point = (420, 320)

    def setUp(self):
        self.gui, self.api, self.proc, self.user32 = Mock(), Mock(), Mock(), Mock()
        self.gui.IsIconic.return_value = False
        self.gui.IsWindow.return_value = True
        self.gui.GetForegroundWindow.return_value = 99
        self.gui.GetCursorPos.return_value = self.point
        self.gui.WindowFromPoint.return_value = 7
        self.api.GetCurrentThreadId.return_value = 100
        self.proc.GetWindowThreadProcessId.side_effect = lambda h: (200 if h == 99 else 300, h)
        try:
            from pywintypes import error
        except ImportError:
            error = OSError
        self.error = error(0, "SetForegroundWindow", "No error message is available")
        self.gui.SetForegroundWindow.side_effect = self.error
        self.enterContext(patch.dict(sys.modules, win32api=self.api, win32gui=self.gui,
                                     win32con=Mock(), win32process=self.proc))
        self.enterContext(patch.object(agent, "ctypes", Mock(windll=Mock(user32=self.user32))))
        self.enterContext(patch.object(agent, "_root_window", side_effect=int))
        self.keys = self.enterContext(patch.object(agent, "_pressed_vks", return_value=set()))
        self.enterContext(patch.object(agent.time, "sleep"))

    def assert_no_mouse(self):
        self.api.SetCursorPos.assert_not_called()
        self.user32.mouse_event.assert_not_called()

    def assert_no_activation(self):
        self.gui.ShowWindow.assert_not_called()
        self.gui.BringWindowToTop.assert_not_called()
        self.gui.SetForegroundWindow.assert_not_called()
        self.proc.AttachThreadInput.assert_not_called()
        self.user32.keybd_event.assert_not_called()

    def assert_refused(self, reason="launcher window is not in front", **kwargs):
        with self.assertRaisesRegex(RuntimeError, reason):
            agent._click_launcher_button(7, self.point, **kwargs)
        self.assert_no_mouse()

    def test_child_rechecks_button_after_move(self):
        self.gui.GetForegroundWindow.return_value = 7
        with self.assertRaisesRegex(RuntimeError, "launcher or start button changed"):
            agent._click_launcher_button(7, self.point, verify=lambda: False)
        self.user32.mouse_event.assert_not_called()

    def test_already_in_front_only_checks_keys_before_move_and_down(self):
        self.gui.GetForegroundWindow.return_value = 7
        self.keys.side_effect = [set(), set()]
        agent._click_launcher_button(7, self.point)
        self.assert_no_activation()
        self.assertEqual(self.keys.call_count, 2)
        self.assertEqual([c.args[0] for c in self.user32.mouse_event.call_args_list], [2, 4])

    def test_desktop_never_activates_even_if_focus_lost_after_move(self):
        before_down = Mock(return_value=True)
        self.assert_refused(before_down=before_down)
        before_down.assert_not_called()
        self.gui.GetForegroundWindow.side_effect = [7, 99]
        with self.assertRaisesRegex(RuntimeError, "launcher window is not in front"):
            agent._click_launcher_button(7, self.point, before_down=before_down)
        before_down.assert_called_once_with()
        self.assert_no_activation()
        self.user32.mouse_event.assert_not_called()

    def test_manual_input_blocks_even_restore_and_raise(self):
        self.gui.IsIconic.return_value = True
        for key, reason in ((agent.F10_VK, "F10"), (0x57, "manual key/button"), (1, "manual key/button")):
            with self.subTest(key=key):
                self.keys.return_value = {key}
                self.assert_refused(reason)
                self.assert_no_activation()

    def test_show_or_raise_failure_does_not_skip_direct_focus(self):
        def focus(hwnd):
            self.gui.GetForegroundWindow.return_value = hwnd

        self.gui.SetForegroundWindow.side_effect = focus
        for op in (self.gui.IsIconic, self.gui.ShowWindow, self.gui.BringWindowToTop):
            with self.subTest(op=op):
                self.gui.GetForegroundWindow.return_value = 99
                op.reset_mock()
                op.side_effect = self.error
                with patch.dict(sys.modules, win32process=None):
                    agent._click_launcher_button(7, self.point)
                op.side_effect = None
                op.assert_called()
        self.assertEqual(self.gui.SetForegroundWindow.call_count, 3)
        self.assertEqual(self.user32.mouse_event.call_count, 6)
        self.user32.keybd_event.assert_not_called()

    def test_attach_recovers_and_detaches_in_reverse_order(self):
        def focus(hwnd):
            if self.proc.AttachThreadInput.call_args_list != [call(100, 200, True), call(100, 300, True)]:
                raise self.error
            self.gui.GetForegroundWindow.return_value = hwnd

        self.gui.SetForegroundWindow.side_effect = focus
        agent._click_launcher_button(7, self.point)
        self.assertEqual(self.proc.AttachThreadInput.call_args_list, [
            call(100, 200, True), call(100, 300, True), call(100, 300, False), call(100, 200, False)])
        self.user32.keybd_event.assert_not_called()
        self.assertEqual(self.user32.mouse_event.call_count, 2)

    def test_stale_foreground_handle_does_not_block_target_attach(self):
        def thread(hwnd):
            if hwnd == 99:
                raise self.error
            return 300, hwnd

        self.proc.GetWindowThreadProcessId.side_effect = thread
        # 即使 SetForegroundWindow 没抛错，也要以前台句柄为准。
        self.gui.SetForegroundWindow.side_effect = None
        self.assert_refused()
        self.assertEqual(self.proc.AttachThreadInput.call_args_list, [call(100, 300, True), call(100, 300, False)])
        self.user32.keybd_event.assert_not_called()

    def test_failed_attach_does_not_skip_other_thread_or_detach_failed_side(self):
        for failed, other in ((200, 300), (300, 200)):
            with self.subTest(failed=failed):
                attach = self.proc.AttachThreadInput
                attach.reset_mock()
                attach.side_effect = [self.error, None, None] if failed == 200 else [None, self.error, None]
                self.assert_refused()
                self.assertEqual(attach.call_args_list, [
                    call(100, 200, True), call(100, 300, True), call(100, other, False)])
                self.user32.keybd_event.assert_not_called()

    def test_detach_error_still_releases_other_thread_and_stops(self):
        attach = self.proc.AttachThreadInput
        attach.side_effect = [None, None, self.error, None]
        self.gui.GetForegroundWindow.side_effect = [99, 99, 7]
        self.assert_refused()
        self.assertEqual(attach.call_args_list, [
            call(100, 200, True), call(100, 300, True), call(100, 300, False), call(100, 200, False)])
        self.user32.keybd_event.assert_not_called()

    def test_only_distinct_valid_threads_attached(self):
        for current, fg, target, expected in (
            (0, 200, 300, []), (100, 0, 300, [300]), (100, 200, 0, []),
            (100, 200, 200, [200]), (100, 100, 300, [300]), (100, 100, 100, []),
        ):
            with self.subTest(tids=(current, fg, target)):
                self.api.GetCurrentThreadId.return_value = current
                self.proc.GetWindowThreadProcessId.side_effect = lambda h: (fg if h == 99 else target, h)
                attach = self.proc.AttachThreadInput
                attach.reset_mock()
                self.assert_refused()
                self.assertEqual(attach.call_args_list, [call(current, tid, flag)
                                                         for tid in expected for flag in (True, False)])
                self.user32.keybd_event.assert_not_called()

    def test_missing_thread_api_or_foreground_query_error_is_not_null_foreground(self):
        with patch.dict(sys.modules, win32process=None):
            self.assert_refused()
        for query in (0, 1, 2):
            with self.subTest(query=query):
                self.gui.GetForegroundWindow.side_effect = [99] * query + [self.error]
                self.assert_refused()
        self.user32.keybd_event.assert_not_called()

    def test_invalid_target_prevents_alt(self):
        self.gui.GetForegroundWindow.return_value = 0
        self.proc.GetWindowThreadProcessId.side_effect = self.error
        self.assert_refused()
        self.proc.AttachThreadInput.assert_not_called()
        self.user32.keybd_event.assert_not_called()

    def test_window_closed_before_recovery_or_before_alt(self):
        self.gui.GetForegroundWindow.return_value = 0
        self.gui.IsWindow.side_effect = [False, True, False]
        self.assert_refused()
        self.assert_no_activation()
        self.assert_refused()
        self.user32.keybd_event.assert_not_called()

    def test_foreground_changes_during_key_check_prevent_alt(self):
        self.gui.GetForegroundWindow.return_value = 0

        def check():
            if self.proc.AttachThreadInput.call_count == 2:
                self.gui.GetForegroundWindow.return_value = 99
            return set()

        self.keys.side_effect = check
        self.assert_refused()
        self.user32.keybd_event.assert_not_called()

    def test_null_foreground_unlocks_with_one_alt_pair(self):
        self.gui.GetForegroundWindow.return_value = 0

        def focus(hwnd):
            if self.user32.keybd_event.call_count != 2:
                raise self.error
            self.gui.GetForegroundWindow.return_value = hwnd

        self.gui.SetForegroundWindow.side_effect = focus
        agent._click_launcher_button(7, self.point)
        self.assertEqual(self.user32.keybd_event.call_args_list, [call(0x12, 0, 0, 0), call(0x12, 0, 2, 0)])
        self.assertEqual(self.user32.mouse_event.call_count, 2)

    def test_alt_failure_or_denied_focus_always_pairs_keys_and_never_clicks(self):
        self.gui.GetForegroundWindow.return_value = 0
        for down, up in ((self.error, None), (None, self.error), (None, None)):
            with self.subTest(down=down, up=up):
                self.user32.keybd_event.reset_mock()
                self.user32.keybd_event.side_effect = [down, up]
                self.assert_refused()
                self.assertEqual(self.user32.keybd_event.call_args_list, [call(0x12, 0, 0, 0), call(0x12, 0, 2, 0)])

    def test_manual_input_during_recovery_stops_before_next_attempt(self):
        self.gui.GetForegroundWindow.return_value = 0
        for checks, key, expected_alt, expected_fg in (
            (1, agent.F10_VK, 0, 0),
            (2, agent.F10_VK, 0, 1),
            (3, agent.F10_VK, 0, 1),
            (4, agent.F10_VK, 0, 2),
            (5, agent.F10_VK, 2, 2),
            (5, agent.VK_MENU, 2, 2),
        ):
            with self.subTest(checks=checks, key=key):
                self.gui.SetForegroundWindow.reset_mock()
                self.proc.AttachThreadInput.reset_mock()
                self.user32.keybd_event.reset_mock()
                self.keys.side_effect = [set()] * checks + [{key}]
                self.assert_refused("F10" if key == agent.F10_VK else "manual key/button")
                self.assertEqual(self.user32.keybd_event.call_count, expected_alt)
                self.assertEqual(self.gui.SetForegroundWindow.call_count, expected_fg)
                if checks == 3:
                    # 线程绑定后、activate 前发现手动输入，必须先解绑再停止。
                    self.assertEqual(
                        self.proc.AttachThreadInput.call_args_list,
                        [call(100, 300, True), call(100, 300, False)],
                    )

    def test_cursor_win32_error_maps_cleanly_without_raw_error(self):
        self.gui.GetForegroundWindow.return_value = 7
        for op in (self.api.SetCursorPos, self.gui.GetCursorPos):
            with self.subTest(op=op):
                op.side_effect = self.error
                with self.assertRaisesRegex(RuntimeError, "cursor did not land on launcher start button"):
                    agent._click_launcher_button(7, self.point)
                self.user32.mouse_event.assert_not_called()
                op.side_effect = None
        comtypes = Mock()
        rect = SimpleNamespace(left=410, top=310, right=430, bottom=330)
        entry = (7, "silverpalacelauncherglobal.exe", "白银之城", "")
        self.api.SetCursorPos.side_effect = self.error
        with (
            patch.dict(sys.modules, {"comtypes": comtypes, "comtypes.client": comtypes.client}),
            patch.object(agent, "_visible_launcher_entries", return_value=[entry]),
            patch.object(agent, "_launcher_button_status", return_value=("Start Game", rect)),
        ):
            result = agent._launcher_control_on_sta(True, expected_edition="global", expected_hwnd=7)
        self.assertFalse(result["ok"])
        self.assertFalse(result["invoked"])
        self.assertIn("鼠标未停在启动按钮上", result["reason"])
        self.assertNotIn("SetForegroundWindow", result["reason"])
        self.user32.mouse_event.assert_not_called()

    def test_sta_reports_foreground_refusal_without_click_or_raw_error(self):
        comtypes = Mock()
        rect = SimpleNamespace(left=410, top=310, right=430, bottom=330)
        entry = (7, "silverpalacelauncherglobal.exe", "白银之城", "")
        with (
            patch.dict(sys.modules, {"comtypes": comtypes, "comtypes.client": comtypes.client}),
            patch.object(agent, "_visible_launcher_entries", return_value=[entry]),
            patch.object(agent, "_launcher_button_status", return_value=("Start Game", rect)),
        ):
            result = agent._launcher_control_on_sta(True, expected_edition="global", expected_hwnd=7)
        self.assertFalse(result["ok"])
        self.assertFalse(result["invoked"])
        self.assertIn("前台", result["reason"])
        self.assertNotIn("SetForegroundWindow", result["reason"])
        self.user32.keybd_event.assert_not_called()
        self.assert_no_mouse()


class LauncherTests(unittest.TestCase):
    def test_background_login_only_uses_message_driver_and_releases_it(self):
        task, interaction = Mock(), Mock()
        driver = interaction.background_input.return_value
        driver.identity.started = 0.
        driver.size = (1920, 1080)
        task.executor._last_frame_time = 1
        task.next_frame.return_value = np.zeros((1080, 1920, 3), np.uint8)
        with patch('src.title_readonly.title_entry_snapshot', return_value=False), \
                patch('src.monthly_card.MonthlyCard') as card:
            card.return_value.target.return_value = None
            launcher.enter_game(interaction, task, already_running=True, background=True)
        interaction.foreground_input.assert_not_called()
        driver.on_destroy.assert_called_once()
        driver.click_client.assert_not_called()

    def test_stop_or_overlay_after_move_prevents_mouse_down(self):
        point = (420, 320)
        for reason in ("F10", "covered"):
            gui, user32 = Mock(), Mock()
            gui.GetForegroundWindow.return_value = 7
            gui.GetCursorPos.return_value = point
            gui.WindowFromPoint.side_effect = [7, 8 if reason == "covered" else 7]
            with (
                self.subTest(reason=reason),
                patch.dict(sys.modules, win32api=Mock(), win32gui=gui, win32con=Mock()),
                patch.object(agent, "ctypes", Mock(windll=Mock(user32=user32))),
                patch.object(agent, "_root_window", side_effect=int),
                patch.object(
                    agent, "_pressed_vks", side_effect=[set(), {agent.F10_VK}]
                ),
                patch.object(agent.time, "sleep"),
                self.assertRaisesRegex(RuntimeError, reason),
            ):
                agent._click_launcher_button(7, point)
            user32.mouse_event.assert_not_called()

    def test_running_game_skips_login_outside_title_screen(self):
        task, interaction = Mock(), Mock()
        driver = interaction.foreground_input.return_value
        driver.size = (2560, 1440)
        driver.hwnd_window.visible_monitors = [driver]
        driver.identity.started = 0
        task.executor._last_frame_time = 1
        task.next_frame.return_value = np.zeros((1440, 2560, 3), np.uint8)
        with (
            patch(
                "src.title_readonly.title_entry_snapshot", return_value=False
            ) as title,
            patch("src.title_readonly.task_start_page") as home,
        ):
            launcher.enter_game(interaction, task, already_running=True)
        self.assertEqual(title.call_args.args[0].shape[:2], (1080, 1920))
        home.assert_not_called()
        driver.click_client.assert_not_called()
        task.sleep.assert_not_called()

    def test_login_recovers_focus_retries_title_and_confirms_home(self):
        task, interaction = Mock(), Mock()
        driver = interaction.foreground_input.return_value
        driver.hwnd_window.visible_monitors = [driver]
        driver.size = (1280, 720)
        task.executor._last_frame_time = 0

        def capture():
            task.executor._last_frame_time += 1
            return np.zeros((720, 1280, 3), np.uint8)

        task.next_frame.side_effect = capture
        driver.click_client.side_effect = lambda action, point, guard: guard()
        driver.check.side_effect = chain(
            [WindowTemporarilyBlocked("focus")], repeat(None)
        )

        def elapsed():
            return sum(c.args[0] for c in task.sleep.call_args_list)

        live = ModuleType("src.estate_live")
        live.window_ready = lambda: None
        with (
            patch.dict(sys.modules, {"src.estate_live": live}),
            patch.object(launcher.time, "monotonic", side_effect=elapsed),
            patch(
                "src.title_readonly.title_entry_snapshot", return_value=True
            ) as title,
            patch(
                "src.title_readonly.task_start_page",
                side_effect=lambda *_: "reward_home" if elapsed() >= 35 else None,
            ) as home,
        ):
            launcher.enter_game(interaction, task, already_running=False)
        for check in (title, home):
            for args, _ in check.call_args_list:
                self.assertEqual(args[0].shape[:2], (1080, 1920))
        self.assertEqual(driver.click_client.call_count, 2)
        self.assertEqual(driver.hwnd_window.visible_monitors, [])


class TitleHarness:
    """enter_game 的离线替身：模拟时钟、每次新帧（递增捕获时间、新数组）、标题页与主界面。

    driver.check 按语义位置注入异常：start（首次检查）、after_delay（标题页 3 秒复核后）、
    before_home（同一主界面连续两帧后的确认前）。
    """

    def __init__(self, size=(1280, 720), *, title_until=None, home_at=None,
                 home_after_click=5.0, already_running=False, age=5000):
        self.task, self.interaction = Mock(), Mock()
        self.task.ocr = lambda **_: []  # 没有月卡弹窗
        self.driver = driver = self.interaction.foreground_input.return_value
        driver.size = size
        driver.hwnd_window.visible_monitors = [driver]
        # 游戏进程已启动多少秒，随模拟时钟增长
        driver.identity.started = -age
        self.task.executor._last_frame_time = 0
        self.task.next_frame.side_effect = self.capture
        self.task.sleep.side_effect = lambda s: self.events.append(("sleep", s))
        self.task.log_info.side_effect = self.log
        driver.check.side_effect = self.check
        driver.click_client.side_effect = self.click
        self.size = size
        self.title_until = title_until
        self.home_at = home_at
        self.home_after_click = home_after_click
        self.already_running = already_running
        self.events = []
        self.clicks = []
        self.faults = {}
        self.click_faults = []
        self.blocked_between = None
        self.unready = lambda now: None  # 额外的未就绪原因（如反复抢焦点）
        self.probe_errors = []
        self.title_logged = False
        self.pages = []

    def now(self):
        return sum(e[1] for e in self.events if e[0] == "sleep")

    def log(self, message):
        self.events.append(("log", message))
        if "识别到标题页" in message:
            self.title_logged = True

    def capture(self):
        self.task.executor._last_frame_time += 1
        self.events.append(("frame", self.now()))
        return np.zeros((self.size[1], self.size[0], 3), np.uint8)

    def position(self):
        last = self.events[-1] if self.events else None
        if not any(e[0] == "check" for e in self.events):
            return "start"
        if self.title_logged and last == ("sleep", 3):
            self.title_logged = False
            return "after_delay"
        if (len(self.pages) >= 2 and self.pages[-1] and self.pages[-1] == self.pages[-2]
                and last and last[0] == "page"):
            return "before_home"
        return None

    def check(self):
        where = self.position()
        self.events.append(("check", self.now()))
        if self.blocked_between and self.blocked_between[0] <= self.now() < self.blocked_between[1]:
            self.events.append(("blocked", self.now()))
            raise blocked("所选窗口不在前台，已停止输入。")
        pending = self.faults.get(where)
        if pending:
            error = pending.pop(0)
            self.events.append(("fault", where))
            raise error

    @staticmethod
    def make(fault):
        """异常可延迟构造，使 blocked()/hard_stop() 的记录在运行时写入。"""
        return fault() if callable(fault) else fault

    def ready(self):
        """替代 estate_live.window_ready：只读，返回未就绪原因或 None。"""
        now = self.now()
        if self.probe_errors:
            self.events.append(("fault", "probe"))
            raise self.make(self.probe_errors.pop(0))
        reason = None
        if self.blocked_between and self.blocked_between[0] <= now < self.blocked_between[1]:
            reason = "游戏窗口不在前台"
        reason = reason or self.unready(now)
        self.events.append(("probe", now, reason, INTERRUPTIONS.blocked_point))
        return reason

    def title(self, frame, task):
        if self.title_until is not None:
            return self.now() < self.title_until
        return not self.clicks

    def home(self, frame, task):
        if self.home_at is not None:
            ready = self.now() >= self.home_at
        else:
            ready = bool(self.clicks) and self.now() >= self.clicks[-1] + self.home_after_click
        page = "reward_home" if ready else None
        self.pages.append(page)
        self.events.append(("page", page))
        return page

    def click(self, action, point, guard):
        guard()
        if self.click_faults:
            self.events.append(("fault", "click"))
            raise self.make(self.click_faults.pop(0))
        self.clicks.append(self.now())
        self.events.append(("click", self.now()))

    def run(self):
        """返回 enter_game 抛出的异常；正常返回时为 None。"""
        live = ModuleType("src.estate_live")
        live.window_ready = self.ready
        INTERRUPTIONS.clear()
        with (
            patch.dict(sys.modules, {"src.estate_live": live}),
            patch.object(launcher, "time", SimpleNamespace(monotonic=self.now, time=self.now)),
            patch(
                "src.title_readonly.title_entry_snapshot", side_effect=self.title
            ) as title,
            patch(
                "src.title_readonly.task_start_page", side_effect=self.home
            ) as home,
        ):
            try:
                launcher.enter_game(
                    self.interaction, self.task, already_running=self.already_running
                )
            except Exception as exc:  # noqa: BLE001 - 由测试断言判断
                self.error = exc
            else:
                self.error = None
        self.interruptions = (
            INTERRUPTIONS.blocked, INTERRUPTIONS.blocked_point, INTERRUPTIONS.hard_stop
        )
        INTERRUPTIONS.clear()
        self.shapes = {
            args[0].shape[:2] for m in (title, home) for args, _ in m.call_args_list
        }
        return self.error


class EnterGameFocusTests(unittest.TestCase):
    """#107：标题页等待期间短暂失焦与硬停止。"""

    SIZES = ((1280, 720), (1920, 1080), (2560, 1440))

    def assert_clean(self, h):
        self.assertLessEqual(h.shapes, {(1080, 1920)})
        # 每次取帧前，最近一次窗口检查必须已通过，且检查后没有再等待。
        for i, event in enumerate(h.events):
            if event[0] != "frame":
                continue
            prior = [e for e in h.events[:i] if e[0] in ("check", "sleep", "fault", "blocked")]
            self.assertTrue(prior and prior[-1][0] == "check", f"取帧前未重新核对窗口：{i}")
        self.assertEqual(h.driver.hwnd_window.visible_monitors, [])

    def assert_checked_before_frames_after_block(self, h):
        """遮挡后，下一次取帧之前必须有一次通过的窗口检查。"""
        events = h.events
        for i, event in enumerate(events):
            if event[0] not in ("fault", "blocked"):
                continue
            later = events[i + 1:]
            frames = [j for j, e in enumerate(later) if e[0] == "frame"]
            if not frames:
                continue
            before = later[: frames[0]]
            passed = [
                k for k, e in enumerate(before)
                if e[0] == "check"
                and not (k + 1 < len(before) and before[k + 1][0] in ("fault", "blocked"))
            ]
            self.assertTrue(passed, f"恢复后未先核对窗口即取帧：{event}")

    def test_baseline_without_interruption_clicks_once(self):
        for size in self.SIZES:
            with self.subTest(size=size):
                h = TitleHarness(size)
                self.assertIsNone(h.run())
                self.assertEqual(len(h.clicks), 1)
                self.assert_clean(h)

    def test_brief_block_at_each_position_resumes_with_single_click(self):
        for size in self.SIZES:
            for where in ("start", "after_delay", "before_home"):
                with self.subTest(size=size, where=where):
                    h = TitleHarness(size)
                    h.faults[where] = [WindowTemporarilyBlocked("focus")]
                    self.assertIsNone(h.run())
                    self.assertIn(("fault", where), h.events)
                    self.assertEqual(len(h.clicks), 1)
                    self.assert_clean(h)
                    self.assert_checked_before_frames_after_block(h)

    def test_block_before_home_discards_previous_page(self):
        h = TitleHarness()
        h.faults["before_home"] = [WindowTemporarilyBlocked("focus")]
        self.assertIsNone(h.run())
        fault = h.events.index(("fault", "before_home"))
        pages = [e[1] for e in h.events[fault:] if e[0] == "page"]
        # 遮挡前的主界面识别作废，恢复后要再读两帧新画面才确认。
        self.assertGreaterEqual(len(pages), 2)
        self.assertTrue(all(pages[:2]))

    def test_title_left_during_block_is_not_clicked(self):
        # 3 秒复核后失焦；失焦期间游戏自行离开标题页，恢复后不得再点击。
        h = TitleHarness(title_until=5, home_at=12)
        h.blocked_between = (3, 10)
        self.assertIsNone(h.run())
        self.assertIn(("blocked", 3), h.events)
        self.assertEqual(h.clicks, [])
        h.driver.click_client.assert_not_called()
        self.assert_clean(h)

    def test_title_still_shown_after_block_is_rechecked_on_new_frame(self):
        h = TitleHarness()
        h.blocked_between = (3, 10)
        self.assertIsNone(h.run())
        self.assertEqual(len(h.clicks), 1)
        self.assertGreaterEqual(h.clicks[0], 10)
        click = h.events.index(("click", h.clicks[0]))
        last_block = max(i for i, e in enumerate(h.events) if e[0] == "blocked")
        frames = [e for e in h.events[last_block:click] if e[0] == "frame"]
        # 恢复后至少取了判断标题页的新帧和 3 秒复核帧，再加点击前守卫帧。
        self.assertGreaterEqual(len(frames), 3)

    def test_persistent_block_respects_original_deadline(self):
        from src.title_readonly import TITLE_LOAD_TIMEOUT

        for start in (0, 3):
            with self.subTest(start=start):
                h = TitleHarness(title_until=10**6)
                h.blocked_between = (start, 10**6)
                error = h.run()
                self.assertIsInstance(error, RuntimeError)
                self.assertNotIsInstance(error, WindowTemporarilyBlocked)
                self.assertIn("未确认大世界或主菜单", str(error))
                self.assertIn("未发送进入点击", str(error))
                self.assertEqual(h.clicks, [])
                self.assertLessEqual(h.now(), TITLE_LOAD_TIMEOUT + 3)
                self.assertGreaterEqual(h.now(), TITLE_LOAD_TIMEOUT)
                self.assert_clean(h)

    def test_repeated_blocks_do_not_reset_click_budget_or_deadline(self):
        from src.title_readonly import TITLE_LOAD_TIMEOUT

        h = TitleHarness(title_until=10**6, home_at=10**6)
        h.faults["after_delay"] = [WindowTemporarilyBlocked("focus")] * 3
        error = h.run()
        self.assertIsInstance(error, RuntimeError)
        self.assertIn("未确认大世界或主菜单", str(error))
        self.assertNotIn("未发送进入点击", str(error))
        self.assertEqual(len(h.clicks), 2)
        self.assertGreaterEqual(h.clicks[1] - h.clicks[0], 10)
        self.assertLessEqual(h.now(), TITLE_LOAD_TIMEOUT + 3)

    def test_pre_press_block_in_click_does_not_use_attempts(self):
        # LiveInput 的失焦/遮挡都在按下鼠标前抛出：未发出的点击不计次（复审 burn_attempts）。
        point = (640, 619)
        h = TitleHarness()
        h.click_faults = [lambda: blocked("所选窗口不在前台，已停止输入。"),
                          lambda: blocked("点击位置被遮挡，未点击。", point)]
        self.assertIsNone(h.run())
        self.assertEqual(h.driver.click_client.call_count, 3)
        self.assertEqual(len(h.clicks), 1)
        # 恢复等待期间保留被遮挡坐标，供 window_ready 复查。
        self.assertIn(point, [e[3] for e in h.events if e[0] == "probe"])
        self.assert_clean(h)

    def test_pre_press_blocks_keep_full_click_budget(self):
        h = TitleHarness(title_until=10**6, home_at=10**6)
        h.click_faults = [lambda: blocked("所选窗口不在前台，已停止输入。")] * 2
        error = h.run()
        self.assertIn("未确认大世界或主菜单", str(error))
        self.assertNotIn("未发送进入点击", str(error))
        self.assertEqual(h.driver.click_client.call_count, 4)
        self.assertEqual(len(h.clicks), 2)
        self.assertGreaterEqual(h.clicks[1] - h.clicks[0], 10)

    def test_recovery_requires_two_seconds_stable_window(self):
        h = TitleHarness()
        h.faults["start"] = [WindowTemporarilyBlocked("focus")]
        h.unready = lambda now: "游戏窗口不在前台" if 1 <= now < 1.5 else None
        self.assertIsNone(h.run())
        fault = h.events.index(("fault", "start"))
        first = next(i for i in range(fault, len(h.events)) if h.events[i][0] == "frame")
        probes = [e for e in h.events[fault:first] if e[0] == "probe"]
        self.assertTrue(probes, "恢复前未用 window_ready 复查窗口")
        unready = [e[1] for e in probes if e[2] is not None]
        self.assertEqual(unready, [1.0])
        self.assertGreaterEqual(h.events[first][1] - unready[-1], 2)
        self.assertEqual(len(h.clicks), 1)

    def test_flapping_window_never_resumes_before_deadline(self):
        from src.title_readonly import TITLE_LOAD_TIMEOUT

        h = TitleHarness(title_until=10**6)
        h.faults["start"] = [WindowTemporarilyBlocked("focus")]
        h.unready = lambda now: "游戏窗口不在前台" if int(now) % 2 else None
        error = h.run()
        self.assertIn("未发送进入点击", str(error))
        self.assertEqual(h.clicks, [])
        self.assertFalse(any(e[0] == "frame" for e in h.events))
        self.assertLessEqual(h.now(), TITLE_LOAD_TIMEOUT + 1)

    def test_probe_hard_stop_propagates(self):
        from src.daily_flow.window_retry import hard_stop

        h = TitleHarness()
        h.faults["start"] = [WindowTemporarilyBlocked("focus")]
        h.probe_errors = [lambda: hard_stop("按下 F10，停止本次前台操作")]
        error = h.run()
        self.assertEqual(str(error), "按下 F10，停止本次前台操作")
        self.assertEqual(h.events[-1], ("fault", "probe"))
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.interruptions[2], "按下 F10，停止本次前台操作")

    def test_interruption_marks_cleared_on_exit(self):
        point = (640, 619)
        for title_until, expect_error in ((None, False), (10**6, True)):
            with self.subTest(expect_error=expect_error):
                h = TitleHarness(title_until=title_until, home_at=10**6 if expect_error else None)
                h.blocked_between = (3, 10)
                h.click_faults = [lambda: blocked("点击位置被遮挡，未点击。", point)]
                error = h.run()
                self.assertEqual(error is not None, expect_error)
                self.assertTrue(any(e[0] == "blocked" for e in h.events))
                self.assertEqual(h.interruptions, (None, None, None))

    def test_block_after_clicks_does_not_restore_click_budget(self):
        h = TitleHarness(title_until=10**6, home_at=10**6)
        h.blocked_between = (30, 35)
        error = h.run()
        self.assertIn("未确认大世界或主菜单", str(error))
        self.assertEqual(len(h.clicks), 2)
        self.assertLess(h.clicks[1], 30)
        self.assertEqual(h.driver.click_client.call_count, 2)

    def test_late_block_wait_ends_at_original_deadline(self):
        from src.title_readonly import TITLE_LOAD_TIMEOUT

        h = TitleHarness(title_until=10**6, home_at=10**6)
        h.blocked_between = (50, 10**6)
        error = h.run()
        self.assertIn("未确认大世界或主菜单", str(error))
        self.assertGreaterEqual(h.now(), TITLE_LOAD_TIMEOUT)
        self.assertLessEqual(h.now(), TITLE_LOAD_TIMEOUT + 1)

    def test_block_during_click_then_title_leaves_never_reclicks(self):
        h = TitleHarness(title_until=6, home_at=20)
        h.click_faults = [WindowTemporarilyBlocked("covered")]
        self.assertIsNone(h.run())
        self.assertEqual(h.driver.click_client.call_count, 1)
        self.assertEqual(h.clicks, [])

    def test_hard_stops_propagate_immediately(self):
        from src.daily_flow.window_retry import INTERRUPTIONS, hard_stop

        stops = (
            lambda: hard_stop("按下 F10，停止本次前台操作"),
            lambda: hard_stop("窗口失焦时检测到手动按键或鼠标，停止输入。"),
            lambda: RuntimeError("窗口、进程或客户区发生变化，已停止输入。"),
        )
        try:
            for where in ("start", "after_delay", "before_home", "paused"):
                for make in stops:
                    error = make()
                    with self.subTest(where=where, error=str(error)):
                        h = TitleHarness()
                        if where == "paused":
                            h.faults["start"] = [WindowTemporarilyBlocked("focus")]
                            h.blocked_between = None
                            original = h.check

                            def check(h=h, original=original, error=error):
                                if any(e[0] == "fault" for e in h.events):
                                    h.events.append(("check", h.now()))
                                    raise error
                                original()

                            h.driver.check.side_effect = check
                        else:
                            h.faults[where] = [error]
                        before_click = where in ("start", "after_delay", "paused")
                        got = h.run()
                        self.assertIs(got, error)
                        last_check = max(
                            i for i, e in enumerate(h.events) if e[0] == "check"
                        )
                        # 硬停止后不再等待、取帧或点击。
                        self.assertEqual(
                            [e for e in h.events[last_check + 1:] if e[0] != "fault"], []
                        )
                        self.assertEqual(len(h.clicks), 0 if before_click else 1)
                        self.assertEqual(h.driver.hwnd_window.visible_monitors, [])
                        if where == "paused":
                            # 等待恢复期间的第一次检查即停止，不吞掉硬停止。
                            fault = next(i for i, e in enumerate(h.events) if e[0] == "fault")
                            checks = [e for e in h.events[fault:] if e[0] == "check"]
                            self.assertEqual(len(checks), 1)
        finally:
            INTERRUPTIONS.clear()

    def test_hard_stop_inside_click_guard_propagates(self):
        h = TitleHarness()
        h.click_faults = [RuntimeError("光标偏移，停止点击。")]
        error = h.run()
        self.assertEqual(str(error), "光标偏移，停止点击。")
        self.assertEqual(h.driver.click_client.call_count, 1)
        self.assertEqual(h.driver.hwnd_window.visible_monitors, [])

    def test_running_game_on_title_resumes_after_block(self):
        for size in self.SIZES:
            with self.subTest(size=size):
                h = TitleHarness(size, already_running=True)
                h.faults["start"] = [WindowTemporarilyBlocked("focus")]
                self.assertIsNone(h.run())
                self.assertEqual(len(h.clicks), 1)
                self.assert_clean(h)

    def test_game_the_player_just_started_is_given_time_to_load(self):
        """12-27 实机：玩家点了启动器就点「运行」，游戏还在加载，任务直接开始，认不出画面就停了。"""
        def run(age, screen, title_from=20):
            h = TitleHarness(already_running=True, age=age)
            h.title = lambda frame, task: not h.clicks and h.now() >= title_from
            with patch("src.title_readonly.title_screen", side_effect=lambda f, t: (screen(h.now()), ())):
                self.assertIsNone(h.run())
            return h
        for state in ("other", "unreadable"):
            with self.subTest(state=state):
                h = run(10, lambda now: state)
                self.assertEqual(len(h.clicks), 1)
                self.assertGreaterEqual(h.clicks[0], 20)
                self.assertEqual([e[1] for e in h.events if e[0] == "log"].count("游戏刚启动，还在加载，等待进入游戏"), 1)
                self.assert_clean(h)
        for name, age, screen, leaves in (
                ("已经在游戏里", 10, lambda now: "game", 0),
                ("加载完直接进了游戏", 60, lambda now: "other" if now < 8 else "game", 8),
                ("启动很久了，认不出也照常开始", 121, lambda now: "other", 0),
                ("等到两分钟还认不出，照常开始", 110, lambda now: "other", 10)):
            with self.subTest(name):
                h = run(age, screen, title_from=9999)
                self.assertEqual((h.clicks, round(h.now())), ([], leaves))
        h = TitleHarness(already_running=True, age=10)
        h.title = lambda frame, task: False
        h.driver.check.side_effect = lambda: (_ for _ in ()).throw(RuntimeError("按下 F10")) if h.now() >= 3 else None
        with patch("src.title_readonly.title_screen", return_value=("other", ())):
            self.assertIn("F10", str(h.run()))
        self.assertEqual((h.clicks, h.now()), ([], 3))

    def test_running_game_off_title_returns_without_input(self):
        for size in self.SIZES:
            with self.subTest(size=size):
                h = TitleHarness(size, title_until=0, already_running=True)
                self.assertIsNone(h.run())
                h.driver.click_client.assert_not_called()
                self.assertFalse(any(e[0] == "page" for e in h.events))


class GlobalLauncherTests(unittest.TestCase):
    @staticmethod
    def box(name, x, y, width=60, height=24):
        from types import SimpleNamespace
        return SimpleNamespace(name=name, x=x, y=y, width=width, height=height, confidence=.99)

    def setUp(self):
        self.title = [self.box("白银之城", 737, 434, 440, 106), self.box("Asia", 906, 874, 108),
                      *(self.box(name, 1836, 258 + 100*i)
                        for i, name in enumerate(("公告", "设置", "登出", "修复")))]

    def test_blink_after_wake_recovers_start_without_another_wake(self):
        h = TitleHarness(home_at=30)
        h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        wake = ("other", self.title)
        start = ("other", self.title + [self.box("CLICK TO START", 744, 742, 432, 40)])
        # 每 4 秒亮 2 秒。只按整秒重试时，等待 3 秒后的复核会一直撞上暗帧。
        def blinking(frame, task):
            return start if 1 <= h.now() % 4 < 3 else wake

        with patch("src.title_readonly.title_screen", side_effect=blinking):
            self.assertIsNone(h.run())
        self.assertEqual([c.args[1] for c in h.driver.click_client.call_args_list], [(960, 660), (960, 762)])
        self.assertGreaterEqual(h.clicks[1] - h.clicks[0], 10)
        self.assertEqual(h.pages[-2:], ["reward_home", "reward_home"])

    def test_prompt_appearing_during_delay_needs_stable_new_point_and_guard(self):
        wake = ("other", self.title)
        start = ("other", self.title + [self.box("CLICK TO START", 744, 742, 432, 40)])
        moved = ("other", self.title + [self.box("CLICK TO START", 724, 742, 432, 40)])
        dialog = ("other", start[1] + [self.box("确认", 800, 710)])
        for frames, expected in (
            ([wake, start, start, start], (960, 762)),
            ([wake, start, wake, start, start], (960, 762)),
            ([wake, start, moved], None),
            ([wake, start, start, dialog], None),
            ([start, wake, dialog], None),
            ([start, wake, wake, wake, wake], None),
        ):
            with self.subTest(frames=frames):
                h = TitleHarness(home_at=8)
                h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
                with patch("src.title_readonly.title_screen", side_effect=chain(frames, repeat(("other", [])))):
                    self.assertIsNone(h.run())
                self.assertEqual(len(h.clicks), 1 if expected else 0)
                if expected is not None:
                    self.assertEqual(h.driver.click_client.call_args.args[1], expected)

    def test_focus_lost_during_blink_restarts_checks_before_click(self):
        h = TitleHarness()
        h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        h.blocked_between = (3.2, 5)
        start = ("other", self.title + [self.box("CLICK TO START", 744, 742, 432, 40)])
        frames = chain([start, ("other", self.title)], repeat(start))
        with patch("src.title_readonly.title_screen", side_effect=frames):
            self.assertIsNone(h.run())
        self.assertEqual(len(h.clicks), 1)
        self.assertGreaterEqual(h.clicks[0], 10)
        self.assertEqual(h.driver.click_client.call_args.args[1], (960, 762))

    def test_wake_survives_a_title_that_blinks_right_before_the_press(self):
        """#1054：复核都过了，按下前那一张总是刚好没认出，六次都取消了点击。"""
        wake, missed = ("other", self.title), ("other", [])
        start = ("other", self.title + [self.box("CLICK TO START", 744, 742, 432, 40)])
        dialog = ("other", self.title + [self.box("确认", 800, 710)])
        # 每轮前两张是发现和等待 3 秒后的复核，从第三张起是按下前。
        for name, before_press, clicked in (
                ("闪一下就好", [missed, wake, wake], True),
                ("闪两下", [missed, missed, wake, missed, wake, wake], True),
                ("一直认不出", [missed]*40, False),
                ("弹出别的窗口", [dialog]*40, False),
                ("只认出一张又没了", [missed, wake]*20, False),
                ("已经变成开始提示", [missed, start, start], False)):
            with self.subTest(name):
                h = TitleHarness(home_at=3.5)
                h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
                with patch("src.title_readonly.title_screen", side_effect=chain([wake, wake], before_press, repeat(missed))):
                    self.assertIsNone(h.run())
                self.assertEqual(h.driver.click_client.call_count, 1)
                self.assertEqual(len(h.clicks), int(clicked))
                self.assertLess(h.now(), 12)     # 只多等一小会儿
                if clicked:
                    self.assertEqual(h.driver.click_client.call_args.args[1], (960, 660))

    def test_focus_lost_while_rereading_the_title_sends_nothing(self):
        h = TitleHarness(home_at=9)
        h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        h.blocked_between = (3.2, 8)
        wake = ("other", self.title)
        with patch("src.title_readonly.title_screen", side_effect=chain([wake, wake], repeat(("other", [])))), \
                patch("src.game_start.foreground_process", return_value="tool.exe"):
            self.assertIsNone(h.run())
        self.assertEqual(h.clicks, [])
        self.assertTrue(any("当时在前面的程序：tool.exe" in e[1] for e in h.events if e[0] == "log"))

    def test_stuck_wake_does_not_spend_second_click(self):
        h = TitleHarness(home_at=35)
        h.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        with patch("src.title_readonly.title_screen", return_value=("other", self.title)):
            self.assertIsNone(h.run())
        self.assertEqual(len(h.clicks), 1)

    def test_global_uses_normal_title_handoff_after_transient_ocr_miss(self):
        harness = TitleHarness()
        harness.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        prompt = self.box("CLICK TO START", 744, 742, 432, 40)
        state = ("other", self.title + [prompt])
        frames = chain([state, state, ("other", [])], repeat(state))
        with patch("src.title_readonly.title_screen", side_effect=frames):
            self.assertIsNone(harness.run())
        # 第一次按下前漏识别，须重新等待 3 秒复核才允许实际点击。
        self.assertEqual(len(harness.clicks), 1)
        self.assertGreaterEqual(harness.clicks[0], 6)
        self.assertEqual(harness.driver.click_client.call_args.args[1], (960, 762))
        self.assertEqual(harness.pages[-2:], ["reward_home", "reward_home"])

    def test_global_existing_window_rechecks_after_first_frame_missed_title(self):
        harness = TitleHarness(already_running=True, age=180)
        harness.driver.identity.path = "D:/SilverPalaceLauncherGlobal/Silver Palace/client.exe"
        title = ("other", self.title + [self.box("CLICK TO START", 744, 742, 432, 40)])
        with patch("src.title_readonly.title_screen", side_effect=chain([("other", ())], repeat(title))):
            self.assertIsNone(harness.run())
        self.assertEqual(len(harness.clicks), 1)
        self.assertGreaterEqual(harness.clicks[0], 3.5)
        self.assertEqual(harness.pages[-2:], ["reward_home", "reward_home"])

    def test_global_title_without_prompt_requires_one_server_and_no_dialog(self):
        from src.title_readonly import global_title_target

        self.title[1].name = "其他区服"
        self.assertEqual(global_title_target(self.title), ("wake", (960, 660)))
        for i in range(len(self.title)):
            self.assertEqual(global_title_target(self.title[:i] + self.title[i+1:]), (None, None))
        for extra in (self.box("确认", 800, 710), self.box("Europe", 910, 871)):
            self.assertEqual(global_title_target(self.title + [extra]), (None, None))


class UpdateRestartLauncherTests(unittest.TestCase):
    @staticmethod
    def box(name, x, y, width=60, height=28, confidence=.99):
        return SimpleNamespace(name=name, x=x, y=y, width=width, height=height, confidence=confidence)

    def setUp(self):
        self.dialog = ("other", (
            self.box("提示", 934, 375, 60, 36, 1.0),
            self.box("更新已完成，请重新启动游戏", 816, 522, 288, 26, .9997),
            self.box("确认", 940, 697, 46, 32, .9999),
        ))

    def run_enter(self, screens, *, already_running=False, allow_update_restart=True,
                  title_fn=None, home_at=None, faults=None, click_faults=None):
        h = TitleHarness(already_running=already_running, home_at=home_at)
        h.driver.identity.pid = 4321
        h.driver.identity.started = 100.0
        if title_fn is not None:
            h.title = title_fn
        else:
            h.title = lambda frame, task: False
        if faults:
            h.faults.update(faults)
        if click_faults:
            h.click_faults.extend(click_faults)
        live = ModuleType("src.estate_live")
        live.window_ready = h.ready
        INTERRUPTIONS.clear()
        result = None
        with (
            patch.dict(sys.modules, {"src.estate_live": live}),
            patch.object(launcher, "time", SimpleNamespace(monotonic=h.now, time=h.now)),
            patch("src.title_readonly.title_entry_snapshot", side_effect=h.title),
            patch("src.title_readonly.task_start_page", side_effect=h.home),
            patch("src.title_readonly.title_screen", side_effect=screens),
        ):
            try:
                result = launcher.enter_game(
                    h.interaction,
                    h.task,
                    already_running=already_running,
                    allow_update_restart=allow_update_restart,
                )
            except Exception as exc:  # noqa: BLE001 - 由测试断言判断
                h.error = exc
            else:
                h.error = None
        INTERRUPTIONS.clear()
        return h, result

    def test_single_frame_update_dialog_never_clicks(self):
        # 仅出现一帧（或非连续两帧）时绝不点击，随后正常进入游戏。
        screens = chain([self.dialog, ("other", ()), self.dialog, ("other", ())], repeat(("other", ())))
        h, result = self.run_enter(screens, home_at=5)
        self.assertIsNone(h.error)
        self.assertIsNone(result)
        h.driver.click_client.assert_not_called()

    def test_similar_dialog_never_clicks(self):
        for body_text, extra in (
            ("登录状态已失效，请重新登录", ()),
            ("网络连接已断开，请重新连接", ()),
            ("服务器正在维护中，请稍后再试", ()),
            ("发现新版本，是否下载更新", (self.box("取消", 760, 697, 46, 32),)),
            ("更新已完成，请重新启动游戏", (self.box("取消", 760, 697, 46, 32),)),
        ):
            with self.subTest(body=body_text, extra=bool(extra)):
                similar = ("other", (
                    self.box("提示", 934, 375, 60, 36),
                    self.box(body_text, 816, 522, 288, 26),
                    self.box("确认", 940, 697, 46, 32),
                    *extra,
                ))
                h, result = self.run_enter(repeat(similar), home_at=5)
                self.assertIsNone(h.error)
                self.assertIsNone(result)
                h.driver.click_client.assert_not_called()

    def test_two_consecutive_frames_clicks_confirm_once_and_returns_restart(self):
        for already_running in (False, True):
            with self.subTest(already_running=already_running):
                h, result = self.run_enter(repeat(self.dialog), already_running=already_running)
                self.assertIsNone(h.error)
                self.assertIsInstance(result, launcher.UpdateRestart)
                self.assertIs(result.identity, h.driver.identity)
                h.driver.click_client.assert_called_once()
                self.assertEqual(h.driver.click_client.call_args.args[:2], ("update_confirm", (963, 713)))
                self.assertEqual(len(h.clicks), 1)
                self.assertEqual(h.driver.hwnd_window.visible_monitors, [])

    def test_screen_change_before_click_cancels_click(self):
        # 连续两帧确认后，点击前守卫帧画面变化，必须取消点击。
        screens = chain([self.dialog, self.dialog, ("other", ())], repeat(("other", ())))
        h, result = self.run_enter(screens, home_at=5)
        self.assertIsNone(h.error)
        self.assertIsNone(result)
        self.assertEqual(h.clicks, [])
        self.assertEqual(h.driver.click_client.call_count, 1)

    def test_focus_lost_before_click_resets_consecutive_frames_and_recovers(self):
        # 点击前短暂失焦未发出点击，恢复后重新确认两帧才点一次。
        h, result = self.run_enter(
            repeat(self.dialog),
            click_faults=[lambda: blocked("所选窗口不在前台，已停止输入。")],
        )
        self.assertIsNone(h.error)
        self.assertIsInstance(result, launcher.UpdateRestart)
        self.assertEqual(h.driver.click_client.call_count, 2)
        self.assertEqual(len(h.clicks), 1)

    def test_f10_stops_during_dialog_wait_and_click_guard(self):
        from src.daily_flow.window_retry import hard_stop

        h1, res1 = self.run_enter(
            repeat(self.dialog),
            faults={"start": [hard_stop("按下 F10，停止本次前台操作")]},
        )
        self.assertIsNone(res1)
        self.assertIn("F10", str(h1.error))
        self.assertEqual(h1.clicks, [])

        h2, res2 = self.run_enter(
            repeat(self.dialog),
            click_faults=[lambda: hard_stop("按下 F10，停止本次前台操作")],
        )
        self.assertIsNone(res2)
        self.assertIn("F10", str(h2.error))
        self.assertEqual(h2.clicks, [])

    def test_second_appearance_after_restart_stops_without_clicking(self):
        h, result = self.run_enter(repeat(self.dialog), allow_update_restart=False)
        self.assertIsNone(result)
        self.assertIsInstance(h.error, RuntimeError)
        self.assertEqual(str(h.error), launcher.UPDATE_RESTART_REPEAT)
        h.driver.click_client.assert_not_called()

    def test_wait_for_game_exit_success_timeout_and_f10(self):
        from src.daily_flow.failure import Kind, known_cause, redact

        now = [0.0]
        task = Mock()
        task.sleep.side_effect = lambda s: now.__setitem__(0, now[0] + s)
        identity = SimpleNamespace(pid=4321, started=100.0)

        with patch.object(launcher.time, "monotonic", side_effect=lambda: now[0]):
            launcher.wait_for_game_exit(identity, task, exited=lambda _: now[0] >= 1.0, timeout=5.0)
        self.assertGreaterEqual(now[0], 1.0)

        now[0] = 0.0
        with patch.object(launcher.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaises(RuntimeError) as ctx:
                launcher.wait_for_game_exit(identity, task, exited=lambda _: False, timeout=1.0)
        self.assertEqual(str(ctx.exception), launcher.UPDATE_EXIT_FAILED)

        now[0] = 0.0
        with patch.object(launcher.time, "monotonic", side_effect=lambda: now[0]):
            with self.assertRaisesRegex(RuntimeError, "F10"):
                launcher.wait_for_game_exit(
                    identity, task, exited=lambda _: False, f10_pressed=lambda: now[0] >= 0.5, timeout=5.0
                )
        self.assertLess(now[0], 1.0)

        # 三条新增玩家提示都能被 failure.py 准确归类且不被误脱敏。
        for message, expected_kind in (
            (launcher.UPDATE_RESTART_REPEAT, Kind.STOPPED),
            (launcher.UPDATE_EXIT_FAILED, Kind.TIMEOUT),
            (launcher.UPDATE_RELAUNCH_FAILED, Kind.STOPPED),
        ):
            with self.subTest(message=message):
                self.assertEqual(redact(message), message)
                self.assertEqual(known_cause(message).kind, expected_kind)

    def test_child_session_does_not_run_host_update_restart(self):
        from src.tasks import LauncherTask as launcher_task_mod
        dm = SimpleNamespace(child_session_config={'enabled': True}, _active_capture=lambda: 'ChildSession')
        with (patch('ok.og', SimpleNamespace(device_manager=dm)),
              patch.object(launcher_task_mod, '_start_game_device') as start):
            launcher_task_mod.LauncherTask.run(SimpleNamespace())
            start.assert_not_called()

    def test_launcher_task_restarts_once_then_enters_normally(self):
        import threading
        from src import windows
        from src.tasks import LauncherTask as launcher_task_mod

        executor, daily = Mock(), Mock()
        executor.lock = threading.Lock()
        executor.paused = False
        executor.onetime_task_queue = [daily]
        executor.interaction.post_enabled.return_value = False
        executor.interaction.capture.hwnd_window.is_foreground.return_value = True
        controller = SimpleNamespace(
            exit_event=SimpleNamespace(is_set=lambda: False),
            _cancelled=lambda: False,
            _oksp_last_launch=10.0,
            _oksp_last_play=12.0,
        )
        task = launcher_task_mod.LauncherTask(executor, SimpleNamespace(start_controller=controller))
        task._enabled = True
        task.start_time = 1.0
        executor.onetime_tasks = [task, daily]
        now = [0.0]
        task.sleep = lambda s: now.__setitem__(0, now[0] + s)

        starts, marks = [], []

        def fake_start(ctrl, *, task):
            starts.append((ctrl._oksp_last_launch, ctrl._oksp_last_play))
            marks.append(getattr(ctrl, '_oksp_update_restart', False))
            task.already_running = len(starts) == 1
            return True

        old_identity = SimpleNamespace(pid=4321, started=100.0)
        enter_calls = []

        def fake_enter(interaction, run_task, **kwargs):
            enter_calls.append(kwargs)
            return launcher.UpdateRestart(old_identity) if len(enter_calls) == 1 else None

        with (
            patch.object(launcher_task_mod, "_start_game_device", side_effect=fake_start),
            patch.object(launcher_task_mod, "enter_game", side_effect=fake_enter),
            patch.object(windows, "_game_exited", side_effect=lambda target: now[0] >= 0.5),
            patch.object(windows, "_f10_pressed", return_value=False),
            patch.object(launcher.time, "monotonic", side_effect=lambda: now[0]),
        ):
            task.run()

        self.assertEqual(starts, [(10.0, 12.0), (-999.0, -999.0)])
        self.assertEqual(marks, [False, True])  # 只在更新重启期间不关启动器
        self.assertFalse(controller._oksp_update_restart)
        self.assertEqual(enter_calls, [
            {"already_running": True},
            {"already_running": False, "allow_update_restart": False},
        ])
        self.assertEqual(executor.interaction.on_run.call_count, 2)
        daily.disable.assert_not_called()

    def test_launcher_task_stops_on_relaunch_failure_or_second_update_prompt(self):
        import threading
        from src import windows
        from src.tasks import LauncherTask as launcher_task_mod

        for case in ("exit_timeout", "relaunch_failed", "second_prompt", "f10_on_relaunch"):
            with self.subTest(case=case):
                executor, daily = Mock(), Mock()
                executor.lock = threading.Lock()
                executor.paused = False
                executor.onetime_task_queue = [daily]
                executor.interaction.post_enabled.return_value = False
                executor.interaction.capture.hwnd_window.is_foreground.return_value = True
                controller = SimpleNamespace(
                    exit_event=SimpleNamespace(is_set=lambda: False),
                    _cancelled=lambda: False,
                )
                task = launcher_task_mod.LauncherTask(executor, SimpleNamespace(start_controller=controller))
                task._enabled = True
                task.start_time = 1.0
                executor.onetime_tasks = [task, daily]
                now = [0.0]
                task.sleep = lambda s: now.__setitem__(0, now[0] + s)
                starts = [0]

                def fake_start(_ctrl, *, task):
                    starts[0] += 1
                    task.already_running = False
                    if starts[0] == 2 and case in ("relaunch_failed", "f10_on_relaunch"):
                        return False
                    return True

                old_identity = SimpleNamespace(pid=4321, started=100.0)
                calls = [0]

                def fake_enter(_interaction, _task, **kwargs):
                    calls[0] += 1
                    if calls[0] == 1:
                        return launcher.UpdateRestart(old_identity)
                    self.assertFalse(kwargs.get("allow_update_restart", True))
                    raise RuntimeError(launcher.UPDATE_RESTART_REPEAT)

                with (
                    patch.object(launcher_task_mod, "_start_game_device", side_effect=fake_start),
                    patch.object(launcher_task_mod, "enter_game", side_effect=fake_enter),
                    patch.object(windows, "_game_exited", return_value=(case != "exit_timeout")),
                    patch.object(
                        windows, "_f10_pressed",
                        side_effect=lambda: case == "f10_on_relaunch" and starts[0] == 2,
                    ),
                    patch.object(launcher.time, "monotonic", side_effect=lambda: now[0]),
                ):
                    with self.assertRaises(RuntimeError) as ctx:
                        task.run()

                expected = {
                    "exit_timeout": launcher.UPDATE_EXIT_FAILED,
                    "relaunch_failed": launcher.UPDATE_RELAUNCH_FAILED,
                    "second_prompt": launcher.UPDATE_RESTART_REPEAT,
                    "f10_on_relaunch": "按下 F10，停止本次前台操作",
                }[case]
                self.assertEqual(str(ctx.exception), expected)
                self.assertEqual(starts[0], 1 if case == "exit_timeout" else 2)
                daily.disable.assert_called_once()
                executor.pause.assert_called_once()

    def test_launcher_task_end_to_end_real_enter_game_restart_and_repeat_stop(self):
        import threading
        from src import windows
        from src.tasks import LauncherTask as launcher_task_mod

        for second_round_dialog, background in ((False, False), (False, True), (True, False)):
            with self.subTest(second_round_dialog=second_round_dialog, background=background):
                now = [0.0]
                frame_time = [0]
                clicks = []
                exited = [False]
                round_no = [0]

                driver = Mock()
                driver.size = (1280, 720)
                driver.hwnd_window.visible_monitors = [driver]
                driver.identity = SimpleNamespace(pid=4321, started=100.0, path="D:/Game/client.exe")
                driver.check.return_value = None

                def click_client(action, point, guard):
                    guard()
                    clicks.append((round_no[0], action, point))
                    if action == "update_confirm":
                        exited[0] = True

                driver.click_client.side_effect = click_client

                executor, daily = Mock(), Mock()
                executor.lock = threading.Lock()
                executor.paused = False
                executor._last_frame_time = 0
                executor.onetime_task_queue = [daily]
                daily.enabled = True
                daily.wants_background = lambda bg=background: bg
                executor.interaction.post_enabled.return_value = False
                executor.interaction.capture.hwnd_window.is_foreground.return_value = False
                if background:
                    executor.interaction.background_input.return_value = driver
                else:
                    executor.interaction.foreground_input.return_value = driver

                controller = SimpleNamespace(
                    exit_event=SimpleNamespace(is_set=lambda: False),
                    _cancelled=lambda: False,
                )
                task = launcher_task_mod.LauncherTask(executor, SimpleNamespace(start_controller=controller))
                task._enabled = True
                task.start_time = 1.0
                executor.onetime_tasks = [task, daily]
                task.ocr = lambda **_: []
                task.sleep = lambda s: now.__setitem__(0, now[0] + s)

                def next_frame():
                    frame_time[0] += 1
                    executor._last_frame_time = frame_time[0]
                    return np.zeros((720, 1280, 3), np.uint8)

                task.next_frame = next_frame

                def fake_start(_ctrl, *, task):
                    round_no[0] += 1
                    task.already_running = False
                    if round_no[0] == 2:
                        driver.identity = SimpleNamespace(pid=5432, started=200.0, path="D:/Game/client.exe")
                    return True

                def fake_screen(_frame, _task):
                    if round_no[0] == 1 or second_round_dialog:
                        return self.dialog
                    return ("other", ())

                def fake_title(_frame, _task):
                    return round_no[0] == 2 and not second_round_dialog and not any(
                        a == "title_entry" for _, a, _ in clicks
                    )

                def fake_home(_frame, _task):
                    return "reward_home" if any(a == "title_entry" for _, a, _ in clicks) else None

                live = ModuleType("src.estate_live")
                live.window_ready = lambda: None
                with (
                    patch.dict(sys.modules, {"src.estate_live": live}),
                    patch.object(launcher_task_mod, "_start_game_device", side_effect=fake_start),
                    patch.object(windows, "_game_exited", side_effect=lambda _: exited[0]),
                    patch.object(windows, "_f10_pressed", return_value=False),
                    patch.object(launcher, "time", SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])),
                    patch("src.title_readonly.title_screen", side_effect=fake_screen),
                    patch("src.title_readonly.title_entry_snapshot", side_effect=fake_title),
                    patch("src.title_readonly.task_start_page", side_effect=fake_home),
                ):
                    if second_round_dialog:
                        with self.assertRaises(RuntimeError) as ctx:
                            task.run()
                        self.assertEqual(str(ctx.exception), launcher.UPDATE_RESTART_REPEAT)
                        self.assertEqual(clicks, [(1, "update_confirm", (963, 713))])
                        daily.disable.assert_called_once()
                    else:
                        task.run()
                        self.assertEqual(clicks, [
                            (1, "update_confirm", (963, 713)),
                            (2, "title_entry", (960, 660)),
                        ])
                        daily.disable.assert_not_called()
                        if background:
                            executor.interaction.capture.hwnd_window.bring_to_front.assert_not_called()
                        else:
                            self.assertEqual(executor.interaction.capture.hwnd_window.bring_to_front.call_count, 2)
