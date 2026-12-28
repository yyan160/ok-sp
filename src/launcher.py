"""普通桌面 GUI 和命令行共用的标题页登录。"""
import time

from src import game_start
from src.daily_flow.reconnect import task_clock


def _global_title_point(boxes):
    from src.title_readonly import global_title_target
    return global_title_target(boxes)[1]


def enter_game(interaction, task, *, already_running):
    from src.title_readonly import (
        TITLE_ENTRY_CENTER,
        TITLE_LOAD_TIMEOUT,
        YOUNG_PROCESS,
        task_start_page as _task_start_page,
        title_entry_snapshot as _title_entry_snapshot,
        title_screen,
    )

    from src.daily_flow.frame_gate import FrameGate, read_frame
    from src.daily_flow.window_retry import (
        INTERRUPTIONS,
        WindowTemporarilyBlocked,
        wait_until_ready,
    )
    from src.monthly_card import MonthlyCard

    driver = interaction.foreground_input()
    identity = getattr(driver, 'identity', None)
    international = game_start._global_install(getattr(identity, 'path', None))

    def title_target(frame):
        if international:
            from src.title_readonly import title_screen as _title_screen
            state, boxes = _title_screen(frame, task)
            return _global_title_point(boxes) if state == 'other' else None
        return TITLE_ENTRY_CENTER if _title_entry_snapshot(frame, task) else None

    class TitleChanged(Exception):
        """国际服标题特效造成短暂漏识别，按下前重新等待。"""

    def still_loading(frame):
        """玩家自己开了游戏就点「运行」：进程刚启动，画面又认不出来，按加载处理。"""
        age = time.time() - getattr(identity, 'started', 0)
        return 0 <= age < YOUNG_PROCESS and title_screen(frame, task)[0] in ('other', 'unreadable')

    def matches(frame):
        current = title_target(frame)
        return current and max(abs(a - b) for a, b in zip(current, point)) <= 8

    now = task_clock(time.monotonic)

    try:
        deadline = now() + TITLE_LOAD_TIMEOUT
        previous = None
        attempts = 0
        waiting = False
        retry_at = 0
        card = MonthlyCard(task)

        gate = FrameGate()

        def next_frame():
            nonlocal previous
            frame = read_frame(gate, task, driver, driver.check)
            if gate.resumed:
                previous = card.previous = None
            return frame

        def guard():
            driver.check()
            if not matches(next_frame()):
                if international:
                    raise TitleChanged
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
                # 游戏已运行时，仅在标题页或月卡弹窗进入登录流程。
                if already_running:
                    if title_target(frame) or card.target(frame):
                        already_running = False
                    elif not still_loading(frame):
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
                    deadline = max(deadline, card.until)
                    task.sleep(1)
                    continue
                if (
                    not page
                    and not card.sent
                    and attempts < 2
                    and now() >= retry_at
                    and (point := title_target(frame))
                ):
                    task.log_info("识别到标题页，等待 3 秒复核")
                    task.sleep(3)
                    driver.check()
                    if not matches(next_frame()):
                        continue
                    # 前台输入只在按下鼠标前抛出 WindowTemporarilyBlocked（LiveInput 的
                    # check/clickable/遮挡检查，ok-script 的 click 先调 clickable 再按下），
                    # 此时未发出点击，不计次。按下后的其他异常直接抛出，不会补点。
                    try:
                        driver.click_client("title_entry", point, guard)
                    except TitleChanged:
                        continue
                    except WindowTemporarilyBlocked:
                        task.log_info("进入点击前失焦或被遮挡，未发出点击")
                        raise
                    attempts += 1
                    retry_at = now() + 10
                    task.log_info(f"已发送第 {attempts} 次进入点击，等待大世界或主菜单")
            except WindowTemporarilyBlocked:
                task.log_info("登录期间暂时失焦，等待原游戏窗口恢复")
                # 失焦前的识别作废，恢复后重新核对窗口并取新帧。
                previous = None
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
        monitors = driver.hwnd_window.visible_monitors
        if driver in monitors:
            monitors.remove(driver)
