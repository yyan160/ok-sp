"""国服 PC 本地模板。只向动作层交付已确认的页面、状态及按钮中心。"""
from src.daily_flow.menu import TODO_LOCKED, bag_moved, first_page_mark, todo_point
from src.daily_flow.modules.reward_types import (
    CLOSE, ESC, EVENTS, HOME, MAIL, MENU, OVERLAY, ROAM, SIGN, Snapshot, Target,
    DONE, READY, WAIT, ENTRY, TODO_TRAINING, UNREAD,
)
from src.daily_flow.template_match import Feature, unique_hit
from src.daily_flow.key_vision import hud_key
from src.daily_flow.modules import detective_reader as detective
from src.daily_flow.modules.pc_page import _red, page

PENDING_EXIT = 'pending_exit'
COMMON = ('hud_h', 'hud_j', 'hud_esc', 'hud_alt', 'menu_anchor', 'menu_label',
          'obtained', 'mail_got', 'close_text')
NEEDS = {
    'signin': ('events_anchor', 'sign_anchor', 'sign_entry', 'calendar', 'gem', 'tomorrow', 'cal_next',
               'sign_ready', 'sign_done', 'sign_wait', 'calendar_ready',
               'calendar_wait', 'calendar_done'),
    'mail': ('mail_anchor', 'mail_footer', 'all_text', 'all_off', 'all_dim', 'single_on'),
    'roam': ('roam', 'foot', 'roam_claim', 'gift', 'gift_bright', 'gift_locked', 'gift_done', 'lit1', 'lit2'),
    'detective': detective.NEEDS,
    'reputation': ('rep_title', 'rep_current', 'rep_tick', 'menu_arrow', 'achievement_entry'),
    'achievement': ('achievement_title', 'achievement_total', 'achievement_entry'),
}


def templates(mode, *, required_only=False):
    keys = [*COMMON, ENTRY[mode], *NEEDS[mode]]
    if not required_only:
        keys.extend(('hud_tab', 'pass_entry', 'events_entry'))
        if mode == 'signin':
            keys.append('calendar_menu')
        if mode == 'roam':
            keys.extend(('todo_training', 'training_on', 'roam_off'))
    return ['sp_auto_' + k for k in dict.fromkeys(keys)]


def _calendar(frame, hit, opening):
    # 十四日推演只接入已见过的第一页布局。第二页不套用第一周的按钮位置。
    if opening:
        cells = [(624+194*i, 772, 944) for i in range(7)]
        prefix = 'sign_'
    else:
        cells = [(x, 490, 576) for x in (1077, 1275, 1573)]
        cells += [(x, 762, 848) for x in (1077, 1275, 1473, 1672)]
        prefix = 'calendar_'
    states, targets = [], []
    for x, y, footer in cells:
        region = (x-60, footer-26, x+60, footer+26)
        matches = [state for name, state in [('ready', READY), ('done', DONE), ('wait', WAIT)]
                   if hit(prefix+name, *region, threshold=.75 if name == 'wait' else .80)]
        if len(matches) != 1:
            return ()
        state = matches[0]
        green = frame[y-27:y+27, x-35:x+35, :3].astype('int16')
        check = ((green[:, :, 1]-green[:, :, 2] > 16) &
                 (green[:, :, 1]-green[:, :, 0] > 46) & (green[:, :, 1] > 147)).sum() > 90
        dot = _red(frame, x+48, y-47)
        if (state == DONE) != check or (state == READY) != dot:
            return ()
        if state == READY:
            # 同一卡片出现“明日可领”时，拒绝矛盾的红点和底栏；第三格是双宽卡片。
            tx = x-128 if not opening and x == 1573 else x-32
            ty = y-(192 if opening else 136)
            if hit('tomorrow' if opening else 'cal_next', tx-74, ty-21, tx+74, ty+21, threshold=.84):
                return ()
            if opening and not hit('gem', x-51, y-53, x+51, y+41, threshold=.79):
                return ()
            targets.append(Target('signin_claim' if opening else 'calendar_claim', (x, y)))
        states.append(state)
    if len(targets) > 1 or states != sorted(states, key=(DONE, READY, WAIT).index):
        return ()
    return tuple(states), tuple(targets)


def _estate_home(frame, task, features):
    # 和地产使用同一帧的左右两侧按键提示，不从上一个模块继承页面状态。
    from src.estate import HOME as ESTATE_HOME
    from src.estate_reader import inspect
    view, _, _ = inspect(frame, features, lambda image: task.ocr(
        frame=image, threshold=.75, log=False, screenshot=False), hud_only=True)
    return view.page == ESTATE_HOME


def activity_hud(frame, task, hit, threshold):
    if hit('hud_h', 310, 25, 365, 88, threshold=threshold):
        return True
    return hud_key(frame, getattr(getattr(task, 'executor', None), 'feature_set', None))


def read_pc(frame, task, features, mode, *, read_page=None, exit_page=None):
    if frame.shape[:2] != (1080, 1920):
        raise ValueError('请使用 1920×1080 客户区')
    def hit(name, x, y, r, b, threshold=.84, *, mirror=False, **part):
        spec = Feature('sp_auto_' + name, (x/1920, y/1080, r/1920, b/1080))
        return unique_hit(frame[:, ::-1] if mirror else frame, features, spec, threshold, **part)

    title = hit('obtained', 874, 182, 1046, 284, threshold=.83)
    if not title:
        title = hit('mail_got', 874, 182, 1046, 284, threshold=.83)
    hint = hit('close_text', 814, 932, 1106, 1030, threshold=.81)
    if hint and not title and read_page:
        title = read_page.overlay_title(frame, task)
    if title or hint:
        return Snapshot(OVERLAY, (Target(CLOSE, (960, 910)),)) if title and hint else Snapshot()

    menu = hit('menu_anchor', 250, 255, 475, 355, threshold=.84)
    # 没看到 MENU 时，旧位置的背包仍拦住底层大世界识别。
    label = first_page_mark(hit) if menu else hit('menu_label', 490, 568, 632, 644, threshold=.82)
    h = hit('hud_h', 310, 25, 365, 88, threshold=.80) or hud_key(frame, features)
    # 收起和展开都保留右下角 Tab。Tab 被遮挡时仍可用左侧任务图标。
    # 骑着马时最下面多一行「自由观察」，Tab 高一格。
    tab = (hit('hud_tab', 1780, 1008, 1895, 1069, threshold=.80)
           or hit('hud_tab', 1780, 966, 1895, 1027, threshold=.80))
    j = not tab and hit('hud_j', 38, 134, 108, 220, threshold=.81)
    # Alt 和 Tab 仅作视觉标记，两种主界面共用 Esc 导航。
    esc = hit('hud_esc', 1780, 77, 1895, 135, threshold=.81)
    alt = not esc and hit('hud_alt', 1780, 77, 1895, 135, threshold=.81)
    if h and not (tab or j) and (esc or alt):
        tab = hud_key(frame, features, 'hud_tab')
    home = h and (tab or j) and (esc or alt)
    if exit_page and not (home or menu or label):
        if name := exit_page(frame, task):
            return Snapshot(PENDING_EXIT, payload=(name,))
    if read_page:
        result = read_page(frame, task, hit, home, menu, label)
        if result is not None:
            return result
    if menu or label:
        if home or not (menu and label):
            return Snapshot()
        key = ENTRY[mode]
        if key == 'roam_entry':
            pos = todo_point(hit, (1., 1.03))
            if not pos and bag_moved(hit):
                return page(MENU, payload=(TODO_LOCKED,))
        else:
            box = {'signin': (375, 445, 520, 512), 'mail': (1381, 296, 1450, 357),
                   'detective': (1395, 392, 1535, 516)}[mode]
            # 2560×1440 和 1280×720 下入口的字缩放回来大 3%，原大可能差一点。门槛不变，多比一档。
            pos = hit(key, *box, threshold=.85) or hit(key, *box, threshold=.85, scale=1.03)
        return page(MENU, (Target(key, pos),) if pos else ())
    events = mode == 'signin' and hit('events_anchor', 50, 28, 286, 106)
    mail = mode == 'mail' and hit('mail_anchor', 48, 22, 222, 115)
    footer = mode == 'mail' and hit('mail_footer', 79, 939, 251, 1026, threshold=.80)
    roam = mode == 'roam' and hit('roam', 290, 191, 497, 281)
    training = mode == 'roam' and hit('todo_training', 26, 24, 222, 110)
    pass_header = mode == 'detective' and detective.marker(hit)
    if home:
        # 转场时有时仍能看到底层 HUD，不向输入层交付相互矛盾的目标。
        if events or mail or footer or roam or training or pass_header:
            return Snapshot()
        if task is not None:
            task.info_set('主界面复核', f'模板 H,{"Alt" if alt else "Esc"},{"Tab" if tab else "J"}')
        return page(HOME)
    if pass_header:
        return detective.read_pass(frame, task, hit)
    if events:
        opening = hit('sign_anchor', 1681, 146, 1854, 223)
        calendar = hit('calendar', 1560, 172, 1869, 304, threshold=.74)
        if opening and calendar:
            return Snapshot()
        if opening:
            result = _calendar(frame, hit, True)
            entry = hit('calendar_menu', 47, 161, 318, 246)
            targets = (Target('calendar_entry', entry),) if entry else ()
            if not result:
                # #93：页头已确认但卡片未读全或冲突，只交付导航目标，不交付领取目标。
                return page(SIGN, targets, ('unknown',))
            return page(SIGN, targets+result[1], result[0])
        entry = hit('sign_entry', 46, 221, 332, 362, threshold=.84)
        targets = (Target('sign_entry', entry),) if entry else ()
        if calendar:
            result = _calendar(frame, hit, False)
            if result:
                return page(EVENTS, targets+result[1], result[0])
            return page(EVENTS, targets, ('unknown',))
        if entry:
            return page(EVENTS, targets, ('other',))
        return Snapshot()
    if mail or footer:
        # 仅核对信箱页和底栏。删除已读只作位置参照，永远不交给输入层。
        if not mail:
            return Snapshot()
        unread = Snapshot(UNREAD, payload=('邮件',))
        if not footer:
            return unread
        ready = hit('all_text', 286, 942, 476, 1025, threshold=.82)
        dim = hit('all_off', 286, 942, 476, 1025, threshold=.75)
        dim = dim or hit('all_dim', 291, 941, 461, 1024, threshold=.78)
        luminance = frame[965:999, 298:326, :3].mean()
        if ready and not dim and luminance > 160:
            return page(MAIL, (Target('mail_all', ready),), ('all_ready',))
        if dim and not ready and luminance < 92:
            # 单封领取仍亮时不能证明全领成功。右侧不生成可点击坐标。
            if hit('single_on', 1540, 938, 1840, 1027, threshold=.82):
                return Snapshot()
            return page(MAIL, payload=('all_done',))
        return Snapshot() if ready and dim else unread
    if training:
        # 待办事项有时默认落在历练。只交付未选中的漫游页签，不接受弹层下的暗背景。
        tab_pos = hit('roam_off', 279, 201, 484, 277, threshold=.74)
        if (roam or not tab_pos or not hit('training_on', 593, 205, 710, 276)
                or frame[225:255, 540:600, :3].mean() <= 135
                or frame[225:255, 251:295, :3].mean() >= 55):
            return Snapshot()
        return Snapshot(TODO_TRAINING, (Target('roam_tab', tab_pos),))
    if roam:
        if not hit('foot', 215, 732, 352, 880):
            if task is not None:
                task.info_set('漫游复核', '已选中漫游，等待足迹面板')
            return Snapshot()
        from src.daily_flow.modules.roam_reader import read_roam
        return read_roam(frame, task, hit)
    if mode == 'mail' and not (h or tab or j or esc or alt):
        return Snapshot()
    if mode == 'detective' and not (exit_page or h or tab or j or esc or alt):
        if popup := detective.reward_popup(frame, task):
            return popup
    if task is not None:
        confirmed = _estate_home(frame, task, features)
        matched = [name for name, pos in (('H', h), ('Tab', tab), ('J', j), ('Esc', esc), ('Alt', alt)) if pos]
        task.info_set('主界面复核', f'模板 {",".join(matched) or "无"} · 地产识别 {"通过" if confirmed else "未通过"}')
        if confirmed:
            return page(HOME)
    return Snapshot()
