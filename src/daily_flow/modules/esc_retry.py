"""补按 Esc 后只读新画面，等迟到的按键生效。"""

HOLD, QUIET, TOTAL = 32, 4, 96


def settled_after_retry(read):
    """读够 HOLD 张新画面，且最后 QUIET 张一致才交接。缺帧打断连续计数。"""
    view, streak, count = None, 0, 0
    for _ in range(TOTAL):
        if count >= HOLD + 4 * QUIET:
            break
        frame = read()
        if frame is None:
            view, streak = None, 0
            continue
        count += 1
        view, streak = (view, streak + 1) if frame == view else (frame, 1)
        if count >= HOLD and streak >= QUIET:
            return view
    return None
