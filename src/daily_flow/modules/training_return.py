"""历练开战前的有界返回。只取消图钉提示或退出已确认的页面。"""
from src.daily_flow.reconnect import monotonic
from src.resolution import supported_size

from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.modules import training_nav, training_run, training_targets
from src.daily_flow.template_match import Feature, unique_hit

NEEDS = ('training_return_cancel', 'training_return_enemy', 'training_return_preview')
_END = {'menu', 'world'}
_AFTER = {'pin': _END | {'map', 'list'}, 'map': _END | {'list'},
          'detail': _END | {'map', 'list'}, 'list': _END, 'menu': {'world'}}


def _title_score(frame, template):
    """不同窗口大小下字距差一两个像素。图标、待办、事项、历、练各自对齐，取最低分。"""
    import cv2

    def smooth(image):
        return cv2.GaussianBlur(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (0, 0), 1.5)

    title = smooth(template)
    # 模板左上角在 (47, 38)，各块只在原位前后 4 像素内找。
    area = smooth(frame[34:99, 43:192])
    parts = ((0, 0, 61, 57), (61, 0, 102, 24), (102, 0, 141, 24),
             (61, 24, 90, 57), (90, 24, 121, 57))
    return min(cv2.matchTemplate(area[y:b+8, x:r+8], title[y:b, x:r], cv2.TM_CCOEFF_NORMED).max()
               for x, y, r, b in parts)


def _list_title(frame, features, hit):
    name = 'sp_auto_todo_training'
    return (features.feature_exists(name) and _title_score(frame, features.feature_dict[name].mat) >= .90
            or hit('todo_training', 26, 24, 222, 110))


def recognize(frame, task, features, hit):
    # 即使背景仍有可识别的地图或菜单，也不在战斗或奖励页发送返回。
    if (hit('combat_clock', 870, 140, 999, 214, .74)
            or hit('training_payout', 438, 246, 701, 351)
            or hit('training_done', 838, 185, 1090, 296, .84)
            or hit('training_take', 1021, 505, 1223, 630, .84)):
        return None
    notice = hit('training_notice', 878, 360, 1046, 476, .86)
    pin = hit('training_indirect', 655, 463, 1265, 591, .86)
    if notice or pin:
        cancel = hit('training_return_cancel', 709, 596, 864, 684)
        if (notice and pin and cancel and 750 <= cancel[0] <= 826 and 619 <= cancel[1] <= 664
                and (frame[615:665, 746:830, :3].min(axis=2) > 150).sum() >= 90):
            return 'pin', cancel
        return None

    # 地图要有三十精力的完整价格栏，且两种互斥的底栏只允许出现一种。
    if hit('training_travel_cost', 1482, 851, 1779, 962, .86):
        nearby = hit('training_nearby', 1396, 940, 1595, 1032, .85)
        track = hit('training_track', 1664, 940, 1842, 1032, .85)
        if nearby or track:
            if nearby and track and not hit('training_travel', 1490, 932, 1793, 1035, .84):
                return 'map', None
            return None
        return ('map', None) if training_targets.direct(frame, hit) else None

    if training_run.locked_detail(frame, hit):
        return 'detail', None
    if hit('training_fee', 1553, 877, 1808, 964):
        if (hit('training_enter', 1525, 950, 1817, 1035, .83)
                or (hit('training_return_enemy', 1415, 306, 1614, 405)
                    and hit('training_return_preview', 1415, 742, 1607, 828))):
            return 'detail', None
        return None
    if hit('training_heading', 560, 182, 784, 290):
        if (_list_title(frame, features, hit)
                and frame[225:255, 540:600, :3].mean() > 135):
            return 'list', None
        return None
    page = training_nav.navigation_scene(frame, task, features, hit).page
    if page == 'roam':
        return 'list', None
    return (page, None) if page in _END else None


def back(task, native, lease, gateway, target, *, keep_menu=False, home_only=False, settings=None):
    """settings：独立队列传入自己的设置核对（变化时抛出），代替按一键日常下拉框核对目标。"""
    gate = FrameGate()
    deadline = monotonic() + 8
    features = task.executor.feature_set

    def guard():
        lease.assert_valid()
        check_key_runtime(task)
        task.check_exit_policy()
        gateway.journal.assert_clear()
        native.check()  # 包括 F10、窗口身份、前台及 WGC 目标检查
        if monotonic() >= deadline or gateway.expired():
            raise RuntimeError('历练返回超时')
        if settings is not None:
            settings()
        elif training_run.training_options.selected(task.config,daily=True) != target or not training_run.authorized(task):
            raise RuntimeError('历练目标或授权已变化')
        if (not supported_size(native.size) or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            raise RuntimeError('历练返回时窗口或客户区变化')

    def sample():
        guard()
        frame = read_frame(gate, task, native, guard)
        if frame.shape[:2] != (1080, 1920):
            raise RuntimeError('历练返回时画面尺寸变化')

        def hit(name, x, y, r, b, threshold=.90):
            spec = Feature('sp_auto_'+name, (x/1920, y/1080, r/1920, b/1080))
            return unique_hit(frame, features, spec, threshold)

        view = recognize(frame, task, features, hit)
        guard()
        return view

    allowed = _END if home_only else set(_AFTER) | _END
    previous = None
    for _ in range(48):
        current = sample()
        if not gate.resumed and current and current == previous and current[0] in allowed:
            page, point = current
            if page == 'world' or (page == 'menu' and keep_menu):
                return page
            fresh = sample()
            if gate.resumed:
                previous = fresh
                continue
            if fresh != current:
                return None
            if page == 'pin':
                native.click_client('training_cancel', point, guard)
            else:
                native.send_reward_esc(guard)
            allowed = _AFTER[page]  # 同一页面只发一次，未切页不补按。
            previous = None
        else:
            previous = current
        task.sleep(.12)
    return None
