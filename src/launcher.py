"""普通桌面 GUI 和命令行共用的标题页登录。"""
from dataclasses import dataclass
import time

from src import game_start
from src.daily_flow.reconnect import task_clock

UPDATE_EXIT_TIMEOUT = 60.0
UPDATE_RESTART_REPEAT = '游戏重启后仍提示更新已完成，请手动点「确认」并重新打开游戏，进入后再点运行'
UPDATE_EXIT_FAILED = '已点击更新弹窗「确认」，但游戏没有自动退出，请手动关闭并重新打开游戏后再点运行'
UPDATE_RELAUNCH_FAILED = '游戏更新后没能自动重新启动，请手动打开游戏后再点运行'


@dataclass(frozen=True)
class UpdateRestart:
    """已点击更新完成弹窗的「确认」，等待原游戏进程退出后重启一次。"""
    identity: object


def enter_game(interaction, task, *, already_running, background=False, allow_update_restart=True, probe=None):
    from src.title_readonly import (
        TITLE_ENTRY_CENTER,
        TITLE_LOAD_TIMEOUT,
        YOUNG_PROCESS,
        global_title_target,
        task_start_page as _task_start_page,
        title_entry_snapshot as _title_entry_snapshot,
        title_screen,
        update_restart_prompt,
    )

    from src.daily_flow.frame_gate import FrameGate, read_frame
    from src.daily_flow.window_retry import (
        INTERRUPTIONS,
        WindowTemporarilyBlocked,
        wait_until_ready,
    )
    from src.monthly_card import MonthlyCard

    driver = interaction.background_input() if background else interaction.foreground_input()
    identity = getattr(driver, 'identity', None)
    international = game_start._global_install(getattr(identity, 'path', None))

    no_frame = object()
    screen_cache = (no_frame, None)

    def read_screen(frame):
        nonlocal screen_cache
        if screen_cache[0] is not frame:
            screen_cache = (frame, title_screen(frame, task))
        return screen_cache[1]

    def title_target(frame):
        if international:
            state, boxes = read_screen(frame)
            return global_title_target(boxes) if state == 'other' else (None, None)
        return ('entry', TITLE_ENTRY_CENTER) if _title_entry_snapshot(frame, task) else (None, None)

    def update_target(frame):
        return update_restart_prompt(frame, task, screen=read_screen(frame))

    class TitleChanged(Exception):
        """国际服标题特效造成短暂漏识别，按下前重新等待。"""

    class UpdatePromptChanged(Exception):
        """更新完成弹窗在按下前已变化，取消点击。"""

    def still_loading(frame):
        """玩家自己开了游戏就点「运行」：进程刚启动，画面又认不出来，按加载处理。"""
        age = time.time() - getattr(identity, 'started', 0)
        return 0 <= age < YOUNG_PROCESS and read_screen(frame)[0] in ('other', 'unreadable')

    def same_point(first, second):
        return max(abs(a - b) for a, b in zip(first, second)) <= 8

    def matches(expected, current):
        kind, point = expected
        return kind == current[0] and same_point(current[1], point)

    now = task_clock(time.monotonic)

    try:
        deadline = now() + TITLE_LOAD_TIMEOUT
        previous = None
        update_previous = None
        attempts = 0
        waiting = False
        global_checks = 0
        retry_at = 0
        card = MonthlyCard(task)

        gate = FrameGate()

        if probe is not None:
            from src.daily_flow.key_runtime import check_key_runtime
            from src.daily_flow.mode_prompt import dialog_buttons
            from src.daily_flow.reconnect import is_reconnecting
            from src.daily_flow.modules.reward_types import HOME, MENU
            from src.startup_resize import resize_page

            check_key_runtime(task)
            driver.check()
            if not probe.matches(identity) or task.executor.method is not probe.capture:
                return False
            raw = probe.frame()
            if raw is None:
                return False
            frame = gate.accept(raw, client_size=identity.size)
            # 单个 HUD 图标也可能留在弹窗背后。要求主页面完整，且没有加载或弹窗证据。
            confirmed = (
                resize_page(frame, None) == 'other' and not dialog_buttons(frame)
                and not is_reconnecting(frame, task) and read_screen(frame)[0] == 'game'
                and not card.target(frame) and not update_target(frame)
                and _task_start_page(frame, task) in (HOME, MENU)
            )
            check_key_runtime(task)
            driver.check()
            return confirmed and probe.matches(identity) and task.executor.method is probe.capture

        def next_frame():
            nonlocal previous, update_previous
            frame = read_frame(gate, task, driver, driver.check)
            if gate.resumed:
                previous = card.previous = update_previous = None
            return frame

        def recheck(expected):
            # 只在完整的国际服标题页上追踪闪烁。变成「开始」后必须再次读到相同目标，不能退回点空白。
            until = min(deadline, now() + 3)
            current = title_target(next_frame())
            while not matches(expected, current):
                if expected[0] == 'wake' and current[0] == 'confirm':
                    expected = current
                elif expected[0] != 'confirm' or current[0] != 'wake':
                    break
                if now() >= until:
                    break
                task.sleep(.25)
                driver.check()
                current = title_target(next_frame())
            else:
                return expected
            if international:
                task.log_info(f"国际服标题复核未通过，预期 {expected}，当前 {current}")
            return None

        def guard():
            driver.check()
            current = title_target(next_frame())
            if international and target[0] == 'wake' and current[0] is None:
                # 标题特效会让单独一张认不出。按下前原地再看一小会儿，连续两张又是同一目标才继续，别的画面照旧取消（#1054）。
                until, seen = min(deadline, now() + 2), 0
                while seen < 2 and now() < until:
                    task.sleep(.25)
                    driver.check()
                    current = title_target(next_frame())
                    if current[0] not in (None, 'wake'):
                        break
                    seen = seen + 1 if matches(target, current) else 0
                if seen < 2 and current[0] == 'wake':
                    current = None, None
            if not matches(target, current) or (international and now() >= deadline):
                if international:
                    raise TitleChanged(current)
                raise RuntimeError("登录画面已变化，取消点击")

        def still_bound():
            # 失焦本身由 window_ready 报告；这里只让 F10、用户接管、窗口身份变化抛出。
            try:
                driver.check()
            except WindowTemporarilyBlocked:
                pass

        def recovered():
            from src.estate_live import window_ready

            # 与一键日常相同：只读等待原窗口连续 2 秒可用，并复查被遮挡的点击位置。
            return wait_until_ready(
                window_ready,
                check=still_bound,
                sleep=task.sleep,
                clock=now,
                timeout=max(deadline - now(), 0),
            )

        # 只有 WindowTemporarilyBlocked 可在原窗口恢复后继续；F10、用户接管、窗口身份
        # 变化等其他异常直接向外抛出。暂停与恢复沿用同一截止时间和点击次数。
        while now() < deadline:
            try:
                driver.check()
                frame = next_frame()
                # 游戏已运行时，仅在标题页、月卡弹窗或更新重启弹窗进入登录流程。
                if already_running:
                    if title_target(frame)[0] or card.target(frame) or update_target(frame):
                        already_running = False
                    elif not still_loading(frame):
                        # 复用旧的国际服窗口时，切屏或调窗后的第一帧可能漏掉标题特效中的文字。
                        # 只多读两帧，不放宽标题、弹窗和按下前的复核条件。
                        if international and frame is not None and global_checks < 2:
                            global_checks += 1
                            task.sleep(.5)
                            continue
                        return
                    else:
                        if not waiting:
                            waiting = True
                            task.log_info("游戏刚启动，还在加载，等待进入游戏")
                        task.sleep(1)
                        continue
                page = _task_start_page(frame, task)
                if page and page == previous:
                    driver.check()
                    task.log_info(f"已确认游戏页面 {page}")
                    return
                previous = page
                if card.after_esc() or (not page and card.handle(frame, driver, next_frame)):
                    update_previous = None
                    deadline = max(deadline, card.until)
                    task.sleep(1)
                    continue
                if not page and not card.sent:
                    update_point = update_target(frame)
                    if update_point is not None:
                        if update_previous is not None and same_point(update_previous, update_point):
                            update_previous = None
                            if not allow_update_restart:
                                raise RuntimeError(UPDATE_RESTART_REPEAT)
                            driver.check()

                            def update_guard():
                                driver.check()
                                current = update_target(next_frame())
                                if (
                                    current is None
                                    or not same_point(update_point, current)
                                    or now() >= deadline
                                ):
                                    raise UpdatePromptChanged(current)

                            try:
                                driver.click_client("update_confirm", update_point, update_guard)
                            except UpdatePromptChanged:
                                task.log_info("更新完成弹窗按下前画面已变化，取消点击")
                                task.sleep(1)
                                continue
                            except WindowTemporarilyBlocked:
                                task.log_info("更新完成弹窗点击前失焦或被遮挡，未发出点击")
                                raise
                            task.log_info(f"识别到更新完成弹窗，已点击「确认」（{update_point}），等待游戏退出")
                            return UpdateRestart(identity)
                        update_previous = update_point
                        task.sleep(1)
                        continue
                    update_previous = None
                else:
                    update_previous = None
                if (
                    not page
                    and not card.sent
                    and attempts < 2
                    and now() >= retry_at
                    and (candidate := title_target(frame))[0]
                ):
                    if attempts and candidate[0] == 'wake':
                        # 唤醒只发一次，缩短采样间隔以免每次都读到提示闪烁的暗帧。
                        task.sleep(.25)
                        continue
                    task.log_info("识别到标题页，等待 3 秒复核")
                    task.sleep(3)
                    driver.check()
                    target = recheck(candidate)
                    if not target or (international and now() >= deadline):
                        continue
                    kind, point = target
                    # 前台输入只在按下鼠标前抛出 WindowTemporarilyBlocked（LiveInput 的
                    # check/clickable/遮挡检查，ok-script 的 click 先调 clickable 再按下），
                    # 此时未发出点击，不计次。按下后的其他异常直接抛出，不会补点。
                    try:
                        driver.click_client("title_entry", point, guard)
                    except TitleChanged as exc:
                        task.log_info(f"国际服标题按下前复核未通过，取消本次点击 {target}，当前 {exc}")
                        continue
                    except WindowTemporarilyBlocked:
                        task.log_info("进入点击前失焦或被遮挡，未发出点击")
                        raise
                    attempts += 1
                    retry_at = now() + 10
                    action = {'wake': '唤醒标题页', 'confirm': '点击开始', 'entry': '进入游戏'}[kind]
                    task.log_info(f"已发送第 {attempts} 次进入点击（{action} {point}）")
            except WindowTemporarilyBlocked:
                name = None if background else game_start.foreground_process()
                task.log_info("登录期间暂时失焦，等待原游戏窗口恢复" + (f"（当时在前面的程序：{name}）" if name else ""))
                # 失焦前的识别作废，恢复后重新核对窗口并取新帧。
                previous = update_previous = None
                if not recovered():
                    break
                continue
            task.sleep(1)
        if not attempts:
            raise RuntimeError(
                "未确认大世界或主菜单，且未发送进入点击，请检查游戏窗口是否在前台及登录状态"
            )
        raise RuntimeError("未确认大世界或主菜单，请检查登录或加载状态")
    finally:
        # 本函数的失焦记录不留给后续任务；硬停止记录保留。
        INTERRUPTIONS.blocked = None
        INTERRUPTIONS.blocked_point = None
        if background:
            driver.on_destroy()
        else:
            monitors = driver.hwnd_window.visible_monitors
            if driver in monitors:
                monitors.remove(driver)


def wait_for_game_exit(
    identity,
    task,
    *,
    exited,
    cancelled=None,
    f10_pressed=None,
    timeout=UPDATE_EXIT_TIMEOUT,
    poll=0.25,
):
    """点击更新弹窗「确认」后，只读等待原游戏进程退出，不主动结束游戏进程。"""
    from ok.task.exceptions import TaskDisabledException
    from src.daily_flow.player_input import check_f10
    from src.daily_flow.window_retry import hard_stop

    if identity is None or getattr(identity, 'pid', None) is None or getattr(identity, 'started', None) is None:
        raise RuntimeError(UPDATE_EXIT_FAILED)

    now = task_clock(time.monotonic)
    deadline = now() + timeout

    def check_stop():
        check_f10(task)
        if f10_pressed is not None and f10_pressed():
            raise hard_stop('按下 F10，停止本次前台操作')
        if cancelled is not None and cancelled():
            raise TaskDisabledException('游戏启动已取消或超时')

    while True:
        check_stop()
        if exited(identity):
            task.log_info("原游戏进程已退出，准备重新启动游戏")
            return
        remaining = deadline - now()
        if remaining <= 0:
            raise RuntimeError(UPDATE_EXIT_FAILED)
        task.sleep(min(poll, remaining))
