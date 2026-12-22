"""独立活动任务。付费领奖均需用户开启并设置行程上限。"""
from contextlib import ExitStack
from time import monotonic, sleep

from src.daily_flow.actions import check_task_runtime
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.key_runtime import check_key_runtime
from src.daily_flow.template_match import Feature, unique_hit
from src.daily_flow.window_retry import RetryExhausted, WindowRetry, WindowTemporarilyBlocked
from src.resolution import normalize_frame, supported_size

# 输入区域须结合当前页的模板或文字核对。红藤桌边服务只允许下一回合。
AREAS = {
    'coffee': {'stage': [(105,90,265,155)], 'list': [(1523,881,1810,980)],
               'select': [(73,185,365,925)], 'campaign_exit': [(520,945,895,1040)],
               'beans': [(1490,260,1815,524), (1590,953,1742,1023)],
               'extras': [(1490,260,1815,750), (1590,953,1742,1023)]},
    'vine': {'challenge': [(1535,871,1810,1012)], 'round': [(800,911,1143,1012)],
             'tutorial': [(938,993,983,1028)], 'win_settle': [(675,950,725,990)],
             'skip_reward': [(785,967,820,1010)], 'exit_win': [(785,967,820,1010)],
             'win_summary': [(936,986,985,1022)],
             'stage': [(1745,975,1810,1004),(1638,975,1698,1004)],
             'round_win': [(940,953,981,986)],
             'loss_summary': [(936,986,985,1022)],
             'hand': [(576,672,621,711),(1099,672,1143,711)],
             'shop': [(1175,942,1248,996)]},
    'riding': {'setup': [(1421,905,1605,1001)], 'score': [(935,1001,990,1040)]},
}

# 红藤出牌或弃牌后的新手牌等待阶段（#78）。只记阶段名和复核次数，不记 OCR 或牌面。
VINE_REDEAL_PHASES = {'count': '手牌数量未确认', 'counters': '剩余次数未确认',
                      'second_frame': '等待第二帧确认', 'transition': '过场'}
# 首份有效新手牌读数出现后，等第二张独立新帧的固定时长。只从首次候选起算，不重置、不叠加，
# 仍受任务总超时、失焦和接管约束。
VINE_SECOND_FRAME_SECONDS = 2.0
# 新手牌确认的总期限（自提交起算，窗口遮挡只顺延暂停时长）。超过后不接受新手牌、不再点击，
# 不论当帧是否识别成功。
VINE_REDEAL_DEADLINE = 18 + VINE_SECOND_FRAME_SECONDS
# 出牌或弃牌后的原等待（#65）。18 秒时牌桌仍收起（不是已见新手牌只差数字或第二帧），
# 追加 3 轮、每轮 4 秒的只读复核，自提交起封顶 30 秒；此时新手牌确认也以 30 秒为总期限，
# 不再叠加 #78 的 2 秒第二帧窗口。每次提交只延长一次，不随阶段切换重置；只在 20 秒内、
# 且提交后从未见到新手牌证据（只差按钮数字或第二帧）时才延长，不能重开 #78 已到期的期限。
VINE_WAIT_SECONDS = 18
VINE_EXTRA_ROUNDS = 3
VINE_EXTRA_ROUND_SECONDS = 4.0
VINE_WAIT_CAP = VINE_WAIT_SECONDS + VINE_EXTRA_ROUNDS * VINE_EXTRA_ROUND_SECONDS


class _VineRecheckMiss(Exception):
    """回合胜利发送前复核帧仍在同页或过渡（提示闪动、位置微移）：本次不点，继续观察。"""


# 回合胜利发送前复核连续未通过的上限；超过即停止，不点击。
VINE_RECHECK_MISSES = 3


def _vine_win_stage(hit):
    """只读诊断：回合胜利横幅、线索栏是否已出现。直接复用 vine.Player.step 的区域与阈值常量。

    横幅与线索都在时，Player 未给出 round_win 只可能是底部继续提示未确认（同 WIN_PROMPT）。"""
    from src.daily_flow.modules.vine import WIN_BANNER, WIN_CLUE
    try:
        banner = hit('vine_'+WIN_BANNER[0], *WIN_BANNER[1], WIN_BANNER[2])
        clue = hit('vine_'+WIN_CLUE[0], *WIN_CLUE[1], WIN_CLUE[2])
    except Exception:
        # 诊断不得影响等待、点击或停止判断；识别异常由 Player 自己的同一判断处理。
        return '等待演出'
    if banner and clue:
        return '继续提示未确认'
    return '横幅或线索未齐' if banner or clue else '等待演出'


def point_allowed(mode, page, point):
    x,y = point
    if mode == 'vine' and page == 'hand' and y in (780, 938, 965):
        from src.daily_flow.modules.vine_recog import HAND_COUNTS, card_center_x
        return any(x == card_center_x(n,i) for n in HAND_COUNTS for i in range(n))
    return any(l <= x < r and t <= y < b for l,t,r,b in AREAS[mode].get(page, ()))


def continuation(result, advance, repeats, marked_last):
    if result.get('page') != 'result' or result.get('won') is not True:
        return None
    if result.get('next'):
        if advance and not marked_last and result.get('last') is not True:
            return '下一关', result['next']
        return None
    if (repeats > 0 and result.get('again') and
            (result.get('last') is True or (marked_last and result.get('last') is None))):
        return '重新挑战', result['again']
    return None


def result_route(state, mode, hit, advance, repeats, marked_last):
    if state.get('won') is not True or (not advance and repeats <= 0):
        return None
    # 限制在结算底栏。禁止把其他位置的同名入口或未经模板复核的坐标当作切关控件。
    next_button = hit(mode+'_next_stage', 460, 912, 1460, 1040, .95)
    if state.get('next') and state['next'] != next_button:
        return None
    last = state.get('last')
    if hit(mode+'_last_stage', 0, 0, 1920, 1080, .95):
        if last is False:
            return None
        last = True
    return continuation(dict(state, next=next_button, last=last), advance, repeats, marked_last)


def run_activity(task, native, lease, journal, mode, player_cls, templates):
    with ExitStack() as controls:
        return _play(task, native, lease, journal, mode, player_cls, templates, controls)


def _play(task, native, lease, journal, mode, player_cls, templates, controls):
    from src.daily_flow.modules import activity_nav
    deadline = monotonic() + int(task.config['总超时（秒）'])
    repeats = int(task.config['末关额外次数'])
    marked_last = task.config['当前关为末关'] is True
    advance = task.config['通关后进入下一关'] is True
    count = task.config.get('领取次数', 0)
    advanced = getattr(task, 'vine_retry', {})
    reread_limit = advanced.get('红藤重新识别次数', 3)
    if type(reread_limit) is not int or not 1 <= reread_limit <= 5:
        reread_limit = 3
    rereads = 0
    read_pass = 0
    retry_limit = advanced.get('红藤重试次数', 3)
    retry_delay = advanced.get('红藤重试间隔（秒）', 2)
    if type(retry_limit) is not int or not 1 <= retry_limit <= 5:
        retry_limit = 3
    if type(retry_delay) is not int or not 1 <= retry_delay <= 5:
        retry_delay = 2
    retried = 0
    if type(count) is not int or not 0 <= count <= 10:
        return '领取次数须为 0 到 10 的整数'
    if count:
        from src.daily_flow.modules import coffee_reward, vine_reward, riding_reward
        reward = {'coffee': coffee_reward, 'vine': vine_reward, 'riding': riding_reward}[mode]
        task.info_set('本轮行程上限', count * reward.COST)
    reward_checked = False
    entered_coffee = False
    if mode == 'coffee':
        # A paid budget selected for a removed mode must not silently carry to daily.
        if count and task.config.get('营业模式', '日常营业·理论与实践') != '日常营业·理论与实践':
            return '旧版其他营业模式的领奖设置未迁移；请先把领取次数设为 0'
        if type(task.config['末关额外次数']) is not int or not 0 <= repeats <= 30:
            return '末关额外次数须为 0 到 30 的整数'
    race = None
    accelerating = False
    raced = False
    result_before = None
    spent = completed = 0
    features = task.executor.feature_set
    gate = FrameGate()
    window_retry = WindowRetry(task)
    player = player_cls()
    vine_shop_journal = journal.vine_shop() if mode == 'vine' and hasattr(journal, 'vine_shop') else journal
    coffee_reward_journal = (journal.coffee_reward()
                             if mode == 'coffee' and hasattr(journal, 'coffee_reward') else journal)
    if mode == 'coffee':
        if count:
            coffee_reward_journal.assert_clear()
        elif coffee_reward_journal is not journal and coffee_reward_journal.has_pending():
            task.info_set('咖啡待核记录', '存在未核验的咖啡 20 行程领奖记录：仅锁定付费领奖，免费刷关可继续')
    vine_new_game_started = False
    vine_new_hand_reads = 0
    losses = 0
    role_flow = None
    role_switched = False
    if mode == 'vine':
        from src.daily_flow.modules.vine import COUNTER_REASON, RETRY_OPTION, continue_paid, free_retry
        from src.daily_flow.modules.vine_roles import (AUTO_ROLE_OPTION, ROLES, RoleAdvance,
                                                      next_role_arrow, same_entry_action)
        role_flow = RoleAdvance()
        loss_limit = task.config.get(RETRY_OPTION, 0)
        task.vine_hand_count = None
        task.vine_paid_receipt = False
    previous = last_click = None
    starting = True
    pending_hand = None
    # 提交时 Player.receipts 的值。Player 确认本手回执后该值增加，外层只在此时消费一次（#146）。
    receipt_base = 0
    # 新手牌已确认、本程序在这手牌上尚未发出任何点击。确认到首次点击按当前选牌计时（自确认起 18 秒）。
    fresh_hand = False
    # 已确认新手牌的 (出牌, 弃牌) 剩余次数。保留到下一次提交或离开牌桌的点击；期间读到不同次数不点击。
    hand_counts = None
    # 确认新手牌后由本程序抬起的牌位。提交时抬起的牌须与之完全一致：用户或残留抬起的牌即使正是所需的牌，
    # 本程序只「取消」多余的那张也不能让它们变成本程序所选。None 表示这手牌不按此核对（如新回合首手）。
    own_raised = None
    redeal_phase = redeal_since = redeal_candidate = None
    redeal_reviews = 0
    vine_extended = redeal_evidence = False
    vine_stage = None
    redeal_logged = set()
    recheck_misses = 0
    advancing = None
    stage_proposed = None
    stage_selection_sent = False
    waiting_animation = False
    shop_checked = False
    played = False
    checked = False
    changed = last_seen = monotonic()

    def guard(holding=False):
        lease.assert_valid()
        if type(task.config.get('领取次数', 0)) is not int or task.config.get('领取次数', 0) != count:
            raise RuntimeError('领取次数已变更，停止本轮')
        if mode == 'vine' and advancing:
            from src.daily_flow.modules.vine import continue_paid, skip_to_next
            if not (continue_paid(task) if count else skip_to_next(task)):
                raise RuntimeError('红藤通关设置已变更，已停止切关')
        if holding or race is not None:
            check_key_runtime(task)
        else:
            check_task_runtime(task)
        if monotonic() >= deadline:
            raise RuntimeError('达到活动总超时')
        native.check()

    def read_frame():
        guard()
        raw = task.next_frame()
        frame = gate.accept(raw, task.executor, client_size=native.size)
        if mode == 'vine':
            # 第二帧确认按原始截图对象判断同帧（非 1080p 时归一化帧每次都是新数组）。
            player.raw_capture = (raw, frame)
        if (frame.shape[:2] != (1080,1920) or not supported_size(native.size)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            h,w=frame.shape[:2]
            raise RuntimeError(f'活动截图 {w}×{h}，客户区 {native.size}。需要受支持的16:9尺寸，窗口重连后请重启任务。')
        return frame

    def resume_wait(blocked_at):
        # 红藤已提交后的等待、新手牌确认到首次点击的上限：遮挡恢复只顺延暂停时长，不重开整段等待（#65、#146）。
        # 其余沿用原规则重算。
        resumed = monotonic()
        if mode == 'vine' and (pending_hand is not None or fresh_hand):
            return changed + (resumed - blocked_at), resumed
        return resumed, resumed

    def redeal_limit():
        return VINE_WAIT_CAP if vine_extended else VINE_REDEAL_DEADLINE

    def redeal_late(now):
        return mode == 'vine' and pending_hand is not None and now-changed >= redeal_limit()

    def redeal_stop():
        phase = VINE_REDEAL_PHASES.get(redeal_phase or 'transition')
        return (f'新手牌确认超过提交后 {redeal_limit():g} 秒（{phase}，复核 {redeal_reviews} 次），'
                f'未接受迟到画面，停止操作')

    def matcher(frame):
        def hit(name, x, y, r, b, threshold=.90):
            return unique_hit(frame, features, Feature('sp_auto_'+name,
                              (x/1920, y/1080, r/1920, b/1080)), threshold)
        return hit

    if mode == 'riding':
        from src.daily_flow.modules.riding_input import RaceKeys
        race = controls.enter_context(RaceKeys(native, lambda: guard(holding=True)))
        if count and task.config.get('仅测试首圈') is not False:
            return '自动领奖需要关闭「仅测试首圈」'
    while True:
        try:
            frame = read_frame()
        except WindowTemporarilyBlocked as blocked:
            blocked_at = monotonic()
            if race is not None:
                race.release()
                accelerating = False
            previous = result_before = None
            try:
                window_retry.pause(blocked)
            except RetryExhausted as error:
                return str(error)
            changed, last_seen = resume_wait(blocked_at)
            redeal_since = None
            continue
        if not checked:
            if not features.check_size(frame) or any(not features.feature_exists(k) for k in templates):
                raise RuntimeError('缺少活动识别模板，请完整解压或修复安装后重启助手。')
            checked = True

        hit = matcher(frame)
        if mode == 'vine':
            player.read_pass = read_pass
            player.counter_pass = redeal_reviews if pending_hand is not None else 0
        state = player.step(frame, task, hit)
        page = state['page']
        if mode == 'vine' and page in ('skip_reward','exit_win'):
            from src.daily_flow.modules.vine import continue_paid, skip_to_next
            paid = (count and page == 'exit_win' and continue_paid(task)
                    and (reward_checked and task.vine_paid_receipt or advancing in ('exited', 'select')))
            if not advance or marked_last or not (paid or (not count and skip_to_next(task))):
                return '未启用或未核验红藤结算后的切关'
            if not advancing:
                advancing = 'reward'
                stage_proposed = None
                stage_selection_sent = False
        if role_flow is not None:
            role_enabled = (task.config.get(AUTO_ROLE_OPTION) is True and advance and not marked_last
                            and (not count or continue_paid(task)))
            if role_flow.waiting is not None:
                if not role_enabled:
                    return '红藤切角色已关闭，未再操作'
                successor = role_flow.observe(state)
                if successor:
                    player.chapter = successor
                    advancing = None if state.get('resuming') else 'exited'
                    role_switched = True
                    stage_proposed = None
                    stage_selection_sent = False
                    changed = monotonic()
                    task.info_set('红藤挑战角色', f'已确认切换到{ROLES[successor[0]][0]}')
                elif monotonic()-role_flow.since >= 8:
                    return '未确认下一位角色已解锁，不重复点箭头'
                else:
                    previous = None
                    task.sleep(.22)
                    continue
            chapter,progress = state.get('chapter'),state.get('chapter_progress')
            completed_role = (page=='challenge' and chapter and progress
                              and tuple(progress)==(chapter[1],chapter[1]))
            if role_enabled and completed_role and (starting or advancing == 'exited'):
                if chapter[0]>=max(ROLES) or chapter[0] in role_flow.visited:
                    return '已到最后一个挑战角色，不重复循环'
                if getattr(player,'chapter',None) not in (None,chapter):
                    return '角色与已核验进度不一致，未切换'
                if role_flow.since is None:
                    role_flow.since=monotonic()
                arrow = next_role_arrow(frame)
                proposal = role_flow.propose(state,arrow,monotonic())
                if proposal:
                    journal.assert_clear()
                    def role_guard():
                        guard()
                        if task.config.get(AUTO_ROLE_OPTION) is not True:
                            raise RuntimeError('红藤自动切角色已关闭')
                        if getattr(native,'point',None) is None:
                            return
                        recent=read_frame()
                        now_state=player.step(recent,task,matcher(recent))
                        if (now_state.get('page')!='challenge' or now_state.get('chapter')!=chapter
                                or now_state.get('chapter_progress')!=progress
                                or next_role_arrow(recent)!=arrow):
                            raise RuntimeError('未复核当前角色通关与右箭头，未切换')
                    native.click_client('vine_next_role',arrow,role_guard)
                    role_flow.dispatch(chapter,monotonic())
                    task.info_set('红藤挑战角色','已点击下一位角色，等待核对角色和解锁进度')
                    continue
                if monotonic()-role_flow.since >= 6:
                    return '当前角色已通关，但未识别到稳定的下一位箭头，未点击'
                task.sleep(.22)
                continue
        if advancing and page not in ('unknown','transition','stuck','tutorial'):
            from src.daily_flow.modules.vine_progress import next_stage_ready, next_stage_selection, stage_evidence
            allowed = {'reward': ('skip_reward','exit_win'), 'skipped': ('skip_reward','exit_win'),
                       'exited': ('exit_win','challenge','stage'), 'select': ('challenge','stage')}
            if page not in allowed[advancing]:
                return '未确认通关后的下一步，已停止切关'
            chapter = state.get('chapter', (1, 8))
            if page in ('challenge', 'stage'):
                confirmed_chapter = getattr(player, 'chapter', None)
                if confirmed_chapter is None:
                    return '本局开始前未确认挑战角色，已退出结算，不自动开启另一挑战'
                if confirmed_chapter != chapter:
                    return '结算后角色已切换，未开启另一挑战'
            count_in_chapter = chapter[1]
            progress = state.get('chapter_progress')
            if page == 'challenge' and progress and progress[0] == progress[1]:
                return '当前挑战已全部通关。未重复进入已通关挑战，请切换到下一位已解锁角色。'
            if page == 'stage' and (state.get('label') != '开始竞秘' or not next_stage_ready(frame, count_in_chapter, allow_first=role_switched)):
                # 如果仍选中已通关关卡，先选左栏唯一可证明的下一关，下一帧再核对开始。
                candidate = (next_stage_selection(frame, count_in_chapter, allow_first=role_switched)
                             if state.get('label') == '开始竞秘' else None)
                if candidate is not None and candidate == stage_proposed and not stage_selection_sent:
                    journal.assert_clear()
                    def verify_stage_row():
                        guard()
                        if getattr(native, 'point', None) is None:
                            return
                        probe = read_frame()
                        new_state = player.step(probe, task, matcher(probe))
                        if (new_state.get('label') != '开始竞秘'
                                or new_state.get('chapter', (1, 8)) != chapter
                                or next_stage_selection(probe, count_in_chapter, allow_first=role_switched) != candidate):
                            raise RuntimeError('左栏下一关标记已变化，未点击')
                    native.click_client('vine_next_stage_row', candidate, verify_stage_row)
                    task.info_set('通关进度', '已选中左栏下一关，等待核对开始竞秘')
                    stage_selection_sent = True
                    changed = monotonic()
                stage_proposed = candidate
                if monotonic() - changed >= 8:
                    evidence = stage_evidence(frame, count_in_chapter)
                    task.info_set('红藤切关诊断', f"{state.get('label')}；{evidence}")
                    save = getattr(task, 'screenshot', None)
                    if callable(save):
                        # ok-script 保存时经 screenshot_processor 遮挡一次，这里交原始帧。
                        save(name='红藤切关核对', frame=frame)
                    return f'未确认选中已解锁且未通关的下一关：{evidence}'
                previous = None
                task.sleep(.25)
                continue
        if race is not None and (page != 'race' or not state.get('keys')):
            race.release()
            accelerating = False
        if starting and page == 'unknown' and not state.get('reason'):
            first = activity_nav.observe(mode, frame, task, hit)
            if first:
                status = activity_nav.navigate(mode, first, task, native, journal, guard, read_frame, matcher)
                if status:
                    return status
                starting = False
                changed = last_seen = monotonic()
                continue
        elif page not in ('unknown', 'transition'):
            starting = False
        if page != 'result':
            result_before = None
        guard()
        now = monotonic()
        if (mode == 'vine' and fresh_hand and page in ('hand', 'unknown', 'transition')
                and now-changed > VINE_WAIT_SECONDS
                and not (page == 'hand' and hand_counts is not None
                         and (state.get('plays'), state.get('discards')) != hand_counts)):
            # 新手牌确认到首次点击：自确认起 18 秒封顶，任何画面类型（手牌、未知、过场、有原因的暂缺）都在这里检查。
            # 交替出现的手牌页会刷新 last_seen，不能依赖「18 秒未识别」上限。次数读数不一致的手牌页由下面按原因停止。
            return '当前选牌失败：新手牌已确认 18 秒仍未稳定到可点选，已停止'
        if page in ('unknown', 'transition'):
            previous = None
            # 出牌后人物演出会收起手牌，但牌桌的部分标志仍可能匹配。
            # 此时不消耗手牌重识别次数，也不补点出牌或弃牌。
            awaiting_vine = (mode == 'vine' and last_click is not None
                             and (pending_hand is not None or last_click[0] in
                                  ('round', 'round_win', 'shop', 'stage', 'challenge', 'result',
                                   'tutorial', 'win_settle', 'win_summary', 'skip_reward', 'exit_win')))
            # 日志区分：上一手待确认、当前选牌失败、新回合未就绪（#146）。
            context = None
            if mode == 'vine' and last_click is not None:
                context = ('上一手待确认' if pending_hand is not None
                           else '当前选牌' if last_click[0] == 'hand'
                           else '新回合未就绪' if last_click[0] in ('round', 'round_win', 'shop') else None)
            redeal = None
            if mode == 'vine' and pending_hand is not None:
                redeal = ('counters' if state.get('reason') == COUNTER_REASON
                          else getattr(player, 'wait_phase', None))
            if redeal not in VINE_REDEAL_PHASES:
                redeal = None
            candidate = getattr(player, 'candidates', None)
            if redeal == 'second_frame' and (redeal_since is None or candidate != redeal_candidate):
                # 换了一份不同的候选就重新起算，但总不超过 18 秒等待再加确认时长。
                redeal_since, redeal_candidate = now, candidate
            if redeal in ('counters', 'second_frame'):
                # 已见新手牌证据：本次提交之后不再追加，沿用 #78 的期限。
                redeal_evidence = True
            if (awaiting_vine and pending_hand is not None and not vine_extended and not redeal_evidence
                    and VINE_WAIT_SECONDS <= now-changed < VINE_REDEAL_DEADLINE
                    and redeal not in ('counters', 'second_frame')):
                # 牌桌仍收起：追加只读复核，期限自提交起封顶，只延长一次。
                vine_extended = True
            wait_limit = VINE_WAIT_CAP if vine_extended else VINE_WAIT_SECONDS
            if redeal == 'counters' and now-changed < wait_limit and redeal_reviews < reread_limit:
                # 新手牌已读全、只差按钮数字：在原等待期内只对按钮数字逐档复核，
                # 不放宽牌角、不补点、不消耗重识别次数；下一帧由 counter_pass 生效。
                redeal_reviews += 1
            if redeal in ('count', 'counters', 'second_frame'):
                redeal_phase = redeal
            if redeal in ('count', 'counters', 'second_frame') and redeal not in redeal_logged:
                # 每个阶段每次提交只记一次，不随交替帧反复刷新。
                redeal_logged.add(redeal)
                task.info_set('牌局状态', f'上一手待确认，等待新手牌：{VINE_REDEAL_PHASES[redeal]}，'
                                          f'复核 {redeal_reviews} 次，期间不点击')
                waiting_animation = True
            elif awaiting_vine and pending_hand is not None and redeal not in ('count', 'counters', 'second_frame'):
                # 只记阶段、已等秒数和追加复核轮次，不记 OCR、牌面或分数。弃牌后不会出现回合胜利，不查横幅。
                stage = _vine_win_stage(hit) if pending_hand[0] == 'plays' else '等待演出'
                rounds = (min(VINE_EXTRA_ROUNDS, int((now-changed-VINE_WAIT_SECONDS)//VINE_EXTRA_ROUND_SECONDS)+1)
                          if vine_extended else 0)
                if (stage, rounds) != vine_stage:
                    vine_stage = stage, rounds
                    extra = f'，追加复核第 {rounds}/{VINE_EXTRA_ROUNDS} 轮' if rounds else ''
                    task.info_set('牌局状态', f'上一手待确认，{stage}，已等 {now-changed:.0f} 秒{extra}，期间不点击')
                    waiting_animation = True
            # 首份有效读数接近期限才出现时，只再等一段固定时长取独立新帧，不重发出牌或弃牌。
            confirming = (redeal == 'second_frame' and redeal_since is not None
                          and now-redeal_since < VINE_SECOND_FRAME_SECONDS
                          and now-changed < 18+VINE_SECOND_FRAME_SECONDS)
            if awaiting_vine and (now-changed < wait_limit or confirming):
                if not waiting_animation:
                    task.info_set('牌局状态', (f'{context}，' if context else '') + '等待牌局动画结束，期间不点击')
                    waiting_animation = True
                task.sleep(.20)
                continue
            if context == '当前选牌' and not waiting_animation and now-changed >= .45:
                # 上一手回执已消费：这里只是当前选牌画面暂缺，按普通重识别和未知画面上限处理。
                # 点选后 .45 秒内是正常抬牌动画，不记。
                task.info_set('牌局状态', '当前选牌画面未确认' + ('（新手牌已确认）' if fresh_hand else '')
                              + '，期间不点击')
                waiting_animation = True
            hand_timeout = awaiting_vine and pending_hand and not state.get('reason')
            partial_hand = mode == 'vine' and bool(state.get('reason'))
            if partial_hand:
                # 抬牌动画尚未结束，仅短等新帧，不降低识别阈值、不补点。
                if last_click and last_click[0] == 'hand' and not pending_hand and now-changed < .45:
                    task.sleep(.045)
                    continue
                # 桌面标志仍在，但一张牌或次数不清。重新读整帧，不沿用残缺状态。
                starting = False
                if rereads < reread_limit and not redeal_late(now):
                    rereads += 1
                    read_pass = rereads
                    task.info_set('重新识别', f"{rereads}/{reread_limit} · {state['reason']}")
                    task.sleep(.65)
                    continue
            if hand_timeout or partial_hand or now - last_seen > 18:
                if mode == 'vine':
                    save = getattr(task, 'screenshot', None)
                    if callable(save):
                        guard()
                        # ok-script 保存时经 screenshot_processor 遮挡一次，这里交原始帧。
                        save(name='红藤未识别', frame=frame)
                    if partial_hand and rereads < reread_limit and redeal_late(now):
                        return redeal_stop()
                    if hand_timeout:
                        if redeal in ('count', 'second_frame'):
                            late = '超时' if redeal == 'second_frame' else ''
                            return (f'出牌或弃牌后{VINE_REDEAL_PHASES[redeal]}{late}，'
                                    f'复核 {redeal_reviews} 次，停止操作')
                        if vine_extended:
                            stage = vine_stage[0] if vine_stage else '等待演出'
                            return (f'出牌或弃牌后画面未恢复（{stage}，已等 {now-changed:.0f} 秒，'
                                    f'追加复核 {VINE_EXTRA_ROUNDS} 轮，复核 {redeal_reviews} 次），停止操作')
                        return f'出牌或弃牌后画面未恢复（过场，复核 {redeal_reviews} 次），停止操作'
                    if rereads:
                        phase = (f'（{VINE_REDEAL_PHASES[redeal]}，等待中复核 {redeal_reviews} 次）'
                                 if redeal else '（当前选牌失败）' if context == '当前选牌' else '')
                        return f"已重新识别 {rereads} 次，{state.get('reason','未确认红藤画面')}{phase}，停止操作"
                    if context == '当前选牌' and fresh_hand:
                        return '当前选牌失败：新手牌已确认，选牌画面未恢复，已停止'
                    if context in ('当前选牌', '新回合未就绪'):
                        what = '当前选牌失败' if context == '当前选牌' else context
                        return f'{what}：「{last_click[1]}」后未确认活动画面，已停止'
                return '未确认活动画面，停止操作' if not last_click else f'「{last_click[1]}」后未确认活动画面，已停止'
            task.sleep(.08)
            continue
        if page in ('stuck', 'lap_unknown', 'lap_done'):
            return state['label']
        if rereads and (page != 'hand' or previous is not None):
            task.info_set('重新识别', f'已恢复 · 复核 {rereads} 次')
            rereads = 0
        if page != 'hand':
            read_pass = 0
        last_seen = now
        point = state.get('click')
        label = state.get('label', page)
        loss_retry = False
        if mode == 'vine' and vine_new_game_started:
            vine_new_hand_reads = vine_new_hand_reads+1 if page == 'hand' else 0
            if vine_new_hand_reads >= 2:
                if (hasattr(vine_shop_journal, 'archive_vine_shop_after_new_game')
                        and vine_shop_journal.archive_vine_shop_after_new_game()):
                    task.info_set('红藤商店', '已确认新局，旧局待核记录留档，新局可正常购物')
                vine_new_game_started = False
        if mode == 'vine' and page == 'hand':
            shop_checked = False
            hand_count = state.get('hand_size', len(state.get('cards', ())))
            if hand_count in (8, 9, 11):
                task.vine_hand_count = hand_count
        if mode == 'vine' and page == 'hand' and pending_hand and redeal_late(now):
            return redeal_stop()
        if mode == 'vine' and page == 'hand' and pending_hand:
            # 结算动画中已选牌会先落下。只有对应次数扣减才是本手提交回执。
            counter, before = pending_hand
            counted = state.get(counter) == before - 1
            # 数字可能先更新，原来的选牌和按钮仍在。此时不能把变化的计数
            # 当成可再次提交的目标，等新手牌的选牌动作或回合结束页面。
            receipted = getattr(player, 'receipts', 0) > receipt_base
            if not counted or not receipted or (point is not None and point[1] == 692):
                previous = None
                if now-changed > (VINE_WAIT_CAP if vine_extended else VINE_WAIT_SECONDS):
                    if counted:
                        return '次数已减少，但新手牌未恢复，停止操作'
                    return '未确认出牌或弃牌次数减少，停止操作'
                if not waiting_animation:
                    task.info_set('牌局状态', '上一手待确认，等待结算与新手牌恢复，期间不点击')
                    waiting_animation = True
                task.sleep(.08)
                continue
            # Player 已用两张独立新帧确认新手牌且次数已扣：本手回执只在这里消费一次。
            # 此后按当前选牌计时和处理画面暂缺，不再沿用上一手的等待期限或按钮数字复核档位。
            pending_hand = None
            redeal_phase = redeal_since = redeal_candidate = None
            redeal_reviews = 0
            vine_extended = redeal_evidence = False
            vine_stage = None
            fresh_hand = True
            hand_counts = (state.get('plays'), state.get('discards'))
            own_raised = set()
            # 新手牌有自己的重新识别次数；每次提交只消费一次回执，不会无限续期。
            rereads = read_pass = 0
            changed = now
            task.info_set('牌局状态', f"新手牌已确认（{'出牌' if counter == 'plays' else '弃牌'}回执），恢复正常决策")
            waiting_animation = False
        hold = None
        if mode == 'vine' and page == 'hand' and hand_counts is not None:
            seen_counts = (state.get('plays'), state.get('discards'))
            if seen_counts != hand_counts:
                # 次数读回提交前的值或其他不同读数：不能据此重新决策和再次提交。
                hold = ('剩余次数与已确认新手牌不一致'
                        f'（出牌 {seen_counts[0]}、弃牌 {seen_counts[1]}，确认时 {hand_counts[0]}、{hand_counts[1]}）')
        if (hold is None and mode == 'vine' and page == 'hand' and own_raised is not None
                and point is not None and point[1] == 692 and set(state.get('selected', ())) != own_raised):
            # 可提交的抬起牌不是本程序在这手牌上抬起的（用户接管或旧选牌残留）：不提交。
            hold = '新手牌已确认，但抬起的牌不是本程序所选'
        if hold:
            previous = None
            if now-changed > VINE_WAIT_SECONDS:
                return f'{hold}，未点击，停止操作'
            if not waiting_animation:
                task.info_set('牌局状态', f'{hold}，期间不点击')
                waiting_animation = True
            task.sleep(.08)
            continue
        if waiting_animation:
            task.info_set('牌局状态', '牌局画面已恢复，继续核对操作')
            waiting_animation = False
        if page == 'result':
            if not played:
                if last_click is None or last_click[0] in ('loss_summary','win_summary') or now-changed > 10:
                    return '当前停在结算页，不重复提交'
                task.sleep(.15)
                continue
            if count and not reward_checked:
                if mode == 'riding' and not (raced and state.get('skip')):
                    return '未确认本轮骑术完赛可领奖，已停止'
                if result_before != state:
                    result_before = state
                    task.sleep(.45 if mode == 'vine' else .18)
                    continue

                def reward_frame(**kwargs):
                    sample = read_frame()
                    return reward.read_reward(sample, task, matcher(sample), **kwargs)

                budget = (count-completed) * reward.COST
                claim_journal = coffee_reward_journal if mode == 'coffee' else journal
                # 红藤：已提交待核验时补上此前的已核验数，不把本笔计为零消耗（#66）。
                uncertain = reward.RewardUncertain if mode == 'vine' else ()
                try:
                    cost = reward.claim_once(task, native, lease, claim_journal, reward_frame, guard, budget)
                except uncertain as error:
                    raise reward.RewardUncertain(error.detail, f'。此前已核验领取 {completed}/{count}，'
                                                 f'已核验消耗 {spent} 点空闲行程，不含本笔') from error
                if cost != reward.COST:
                    if mode == 'vine' and getattr(cost, 'text', ''):
                        return (f'红藤领奖{cost.text}。已核验领取 {completed}/{count}，'
                                f'已核验消耗 {spent} 点空闲行程')
                    return f'奖励或行程未确认，已核验领取 {completed}/{count}，消耗 {spent} 点空闲行程'
                completed += 1
                spent += cost
                reward_checked = True
                if mode == 'vine':
                    from src.daily_flow.modules.vine import continue_paid
                    task.vine_paid_receipt = bool(state.get('won') is True and continue_paid(task))
                task.info_set('已核验领取', f'{completed}/{count}')
                task.info_set('本轮已核验行程消耗', spent)
                if completed == count:
                    if mode == 'vine':
                        task.vine_paid_receipt = False
                    return f'已核验领取 {completed}/{count}，消耗 {spent} 点空闲行程，末笔道具 {reward.AMOUNT}'
                # 领取按钮原位可能已变成重新挑战。只使用到账后新识别的页面。
                previous = None
                changed = monotonic()
                continue
            if count:
                if mode == 'vine' and task.vine_paid_receipt:
                    if now-changed > 8:
                        return '已核验红藤领奖，但未确认胜利退出按钮，未重复领奖'
                    task.sleep(.15)
                    continue
                point = state.get('again')
                label = '重新挑战'
                if mode == 'coffee' and state.get('layout') != 'paid':
                    return '未确认咖啡到账后的结算页，停止续局'
                if not point or not (1150 <= point[0] <= 1260 and 955 <= point[1] <= 1020):
                    if now-changed > 5:
                        return f'已核验领取 {completed}/{count}，未确认重新挑战，停止'
                    task.sleep(.12)
                    continue
            elif mode == 'vine' and state.get('won') is False:
                route = free_retry(state, losses, loss_limit)
                if not route:
                    return f'竞秘失败，已重挑战 {losses} 次，未领奖；已达上限或未确认免费重挑战'
                loss_retry = True
                label, point = route
            else:
                if mode == 'coffee':
                    route = (continuation(state, False, repeats, marked_last)
                             if marked_last and state.get('layout') == 'three' else None)
                else:
                    route = result_route(state, mode, hit, advance, repeats, marked_last)
                if not route:
                    return '到达结算页，未领取。本轮核验消耗 0 点空闲行程'
                label, point = route
        if page in ('race','hand','beans','extras','brew','foam','round','round_win','shop','finish','score'):
            played = True
        signature = (page, label, point, state.get('cards'), state.get('selected'),
                     state.get('plays'), state.get('discards'))
        if mode == 'vine':
            signature += (state.get('scores'), state.get('choice'), state.get('action'), state.get('won'))
        if point:
            # 按钮在悬停时可能偏移几像素。同一操作须等内容更新，不能靠坐标变化重发。
            identity = signature[:2] + signature[3:]
            same = identity == last_click
            # 仅在原页原目标仍清晰可见时重试。牌序、已选、弃牌和出牌次数均在签名中。
            card = (mode == 'vine' and page == 'hand' and point[1] in (780, 965)
                    and len(state.get('cards', ())) in (8, 9, 11) and state.get('selected') is not None)
            # 回合胜利点空白后仍停在同页：按原重试次数和间隔，经发送前复核后有限重试。
            safe_retry = (card or (mode == 'vine' and page in ('challenge','loss_summary','win_summary','round_win')))
            retry = (safe_retry and same and signature == previous
                     and retried < retry_limit and now-changed >= retry_delay)
            # 单张已按预期抬起/落下，当前帧和下次悬停帧即可构成双帧核验。
            # 首张、补牌、未生效重试、出牌和弃牌继续走完整稳定检查。
            following = (card and not same and not pending_hand and not read_pass
                         and hasattr(player, 'selection_confirmed') and player.selection_confirmed(state))
            if (signature != previous and not following) or (same and not retry):
                if same and now-changed > 7:
                    if mode == 'vine' and page == 'round_win':
                        return f'「{label}」后界面未变化（已点但未换页，重试 {retried} 次），已停止'
                    return f'「{label}」后界面未变化，已停止'
                previous = signature
                if mode == 'vine' and page == 'challenge' and not same:
                    # 开场时文字先到位，右侧卡片仍在入场。等动画后再取一帧复核。
                    task.sleep(1.45)
                elif page in ('loss_summary','win_summary') and not same:
                    task.sleep(1.1)
                elif card and (pending_hand or fresh_hand) and not same:
                    # Player 已核实两帧新手牌及次数；补牌末尾还要等控件稳定。
                    task.sleep(.25)
                else:
                    task.sleep(.35 if mode == 'vine' and page == 'stage' else .06)
                continue
            if retry and card and point[1] == 965:
                # 避开卡片底边，仍限定在同一张未选牌的可见区域。
                point = (point[0], 938)
            if page != 'result' and not point_allowed(mode, page, point):
                return '操作目标超出已确认区域'
            if (mode == 'vine' and page == 'shop' and not shop_checked
                    and task.config.get('使用秘密线索升级牌型') is True):
                from src.daily_flow.modules.vine_shop import VineShopUncertain, handle_shop

                def shop_frame():
                    sample = read_frame()
                    return sample, matcher(sample)

                shop_checked = True
                if vine_shop_journal.has_pending():
                    task.info_set('红藤商店', '有旧局内购买未核清，本局不自动补买，继续牌局')
                    updated = {}
                else:
                    try:
                        updated = handle_shop(task, native, lease, vine_shop_journal, shop_frame, guard,
                                              strategy=player.strategy)
                    except VineShopUncertain:
                        if not vine_shop_journal.has_pending() or journal.has_pending():
                            raise
                        task.info_set('红藤商店', '本笔购买结果未确认，跳过购物，不影响其他任务')
                        updated = {}
                if updated:
                    player.levels.update(updated)
                    task.info_set('本局升级', str(updated))
                previous = None
                changed = monotonic()
                continue
            # 结算仅接受已定位的无消耗控件。复查当前文字，以免动画将按钮换成领奖。
            if page == 'result':
                x,y = point
                if not (110 < x < 1810 and 80 < y < 1030):
                    return '结算位置不明确'
                if label == '重新挑战' and not (955 <= y <= 1020 and (900 <= x <= 1020 or 1150 <= x <= 1260)):
                    return '重试按钮超出已验证区域'
                labels = task.ocr(frame=frame[y-34:y+34,x-110:x+110,:3], threshold=.86,
                                  log=False, screenshot=False)
                if [b.name.strip() for b in labels] != [label]:
                    return '结算按钮未确认'
                if label == '下一关':
                    if not (500 <= x <= 1420 and 946 <= y <= 1020):
                        return '下一关按钮超出结算底栏'
                    nearby = task.ocr(frame=frame[max(0,y-108):y+44, max(0,x-183):x+183,:3],
                                      threshold=.65, log=False, screenshot=False)
                    if [b.name.strip() for b in nearby] != [label]:
                        return '下一关附近有其他提示，未点击'
            journal.assert_clear()
            try:
                guard()
                if mode == 'coffee' and page in ('result', 'campaign_exit', 'select', 'beans', 'extras'):
                    def coffee_guard():
                        guard()
                        if getattr(native, 'point', None) is None:
                            return
                        fresh = read_frame()
                        current = player.step(fresh, task, matcher(fresh))
                        guard()
                        if page == 'campaign_exit':
                            pt = current.get('click')
                            if (current.get('page') != 'campaign_exit'
                                    or current.get('label') != state.get('label')
                                    or current.get('won') != state.get('won')
                                    or not pt or abs(pt[0]-point[0]) > 8 or abs(pt[1]-point[1]) > 8
                                    or not (520 <= pt[0] <= 795 and 945 <= pt[1] <= 1030)):
                                raise RuntimeError('咖啡结算或结束提示已变化，停止点击')
                            return
                        if current != state:
                            if page in ('beans', 'extras'):
                                raise RuntimeError('咖啡订单或选中状态变化，未点击')
                            raise RuntimeError('咖啡结算或结束提示已变化，停止点击')
                    native.click_client('activity_'+page, point, coffee_guard)
                elif (advancing or page in ('loss_summary', 'win_summary', 'tutorial', 'win_settle')
                      or (mode == 'vine' and page in ('hand', 'result', 'stage', 'challenge', 'round_win'))):
                    def still_on_page():
                        guard()
                        if page == 'hand' and redeal_late(monotonic()):
                            # 指针移动或落位复核期间越过新手牌确认期限，也不点击。
                            raise RuntimeError(redeal_stop())
                        if loss_retry and task.config.get(RETRY_OPTION, 0) != loss_limit:
                            raise RuntimeError('失败重挑战次数已变更，未重开')
                        if getattr(native, 'point', None) is None:
                            return
                        # 指针落位后重读，以免切页时点到奖励或重试。
                        fresh = read_frame()
                        current = player.step(fresh, task, matcher(fresh))
                        guard()
                        if page == 'hand':
                            # 悬停动画可能让牌角短暂倾斜。只在点选单张前补读，不重发点击，
                            # 已读出的冲突、出牌、弃牌以及页面变化均立即拦截。
                            if card and player.incomplete_hand(current):
                                task.info_set('牌局状态', f"悬停时{current['reason']}，重新核对原牌位")
                                try:
                                    for attempt in range(1, min(3, reread_limit)+1):
                                        task.sleep(.06)
                                        fresh = read_frame()
                                        # 仅补读期间沿用普通重识别的两档容差，不能影响下一次操作。
                                        player.read_pass = max(read_pass, min(attempt,2))
                                        current = player.step(fresh, task, matcher(fresh))
                                        guard()
                                        if not player.incomplete_hand(current):
                                            break
                                finally:
                                    player.read_pass = read_pass
                            if current != state:
                                detail = current.get('reason') or current['page']
                                raise RuntimeError(f'红藤牌面或选中位置变化，未提交（{label}：{detail}）')
                            return
                        if page == 'result':
                            if current != state or current.get('again') != point or label != '重新挑战':
                                raise RuntimeError('红藤结算按钮变化，未重开')
                            return
                        if (page == 'round_win' and not same_entry_action(state, current)
                                and current.get('page') in ('round_win', 'unknown', 'transition')):
                            # 提示闪动或位置微移：本次不点、继续观察；确认换成其他页才按原规则停止。
                            raise _VineRecheckMiss()
                        if not same_entry_action(state, current):
                            raise RuntimeError(f'红藤点击前复核未通过：{page} → {current.get("page")}，'
                                               f'角色 {state.get("chapter")} → {current.get("chapter")}，未点击')
                        if advancing and page == 'stage' and not next_stage_ready(fresh, state.get('chapter', (1, 8))[1], allow_first=role_switched):
                            raise RuntimeError('新关卡选择已变化，未进入竞秘')
                    native.click_client('activity_'+page, point, still_on_page)
                else:
                    native.click_client('activity_'+page, point, guard)
            except WindowTemporarilyBlocked as blocked:
                blocked_at = monotonic()
                if race is not None:
                    race.release()
                    accelerating = False
                previous = result_before = None
                try:
                    window_retry.pause(blocked)
                except RetryExhausted as error:
                    return str(error)
                changed, last_seen = resume_wait(blocked_at)
                continue
            except _VineRecheckMiss:
                recheck_misses += 1
                previous = None
                if recheck_misses >= VINE_RECHECK_MISSES:
                    return f'「{label}」继续提示未确认（发送前复核 {recheck_misses} 次未通过），未点击，停止操作'
                task.info_set('牌局状态', f'继续提示未确认，发送前复核 {recheck_misses} 次未通过，本次不点击')
                task.sleep(.06)
                continue
            window_retry.clear()
            recheck_misses = 0
            if mode == 'coffee' and hasattr(player, 'after_click'):
                player.after_click(state, task)
            read_pass = 0
            retried = retried+1 if retry else 0
            if retry:
                task.info_set('本次重试', f'{label} · {retried}/{retry_limit}')
                if mode == 'vine' and page == 'round_win':
                    task.info_set('牌局状态', f'已点但未换页，复核后重试 {retried}/{retry_limit}')
            if mode == 'vine':
                if (page == 'stage' and label == '开始竞秘') or loss_retry:
                    vine_new_game_started = True
                    vine_new_hand_reads = 0
                if hasattr(player, 'after_click'):
                    player.after_click(state)
                if page in ('win_settle', 'win_summary', 'skip_reward', 'exit_win'):
                    losses = 0
                if page == 'skip_reward':
                    advancing = 'skipped'
                elif page == 'exit_win':
                    advancing = 'exited'
                    # 新牌局使用新策略，但角色身份来自刚刚确认过的同一次挑战。
                    completed_chapter = getattr(player, 'chapter', None)
                    player = player_cls()
                    player.chapter = completed_chapter
                    task.vine_hand_count = None
                    played = shop_checked = False
                    reward_checked = False
                    result_before = None
                elif advancing and page == 'challenge':
                    advancing = 'select'
                elif advancing and page == 'stage':
                    advancing = None
                    role_switched = False
                    task.vine_paid_receipt = False
                    task.info_set('通关进度', '已点击下一关的「开始竞秘」')
                fresh_hand = False
                if page != 'hand' or point[1] == 692:
                    # 提交后由 pending_hand 保护；离开牌桌（回合、商店、结算）后次数可合法变化。
                    hand_counts = own_raised = None
                elif own_raised is not None:
                    from src.daily_flow.modules.vine_recog import card_center_x
                    slot = next((i for i in range(len(state.get('cards', ())))
                                 if card_center_x(len(state['cards']), i) == point[0]), None)
                    if point[1] == 780:
                        own_raised.discard(slot)
                    else:
                        own_raised.add(slot)
                if page == 'hand' and point[1] == 692:
                    counter = 'plays' if state['action'] == 'play' else 'discards'
                    pending_hand = (counter, state[counter])
                    receipt_base = getattr(player, 'receipts', 0)
                    redeal_phase = redeal_since = redeal_candidate = None
                    redeal_reviews = 0
                    vine_extended = redeal_evidence = False
                    vine_stage = None
                    redeal_logged = set()
                elif card or page in ('round', 'round_win', 'loss_summary', 'win_settle', 'win_summary',
                                     'skip_reward', 'exit_win', 'shop', 'result'):
                    pending_hand = None
            task.info_set('当前操作', label)
            last_click, changed = identity, monotonic()
            previous = None
            if page == 'result':
                if mode == 'vine':
                    task.vine_hand_count = None
                    task.vine_paid_receipt = False
                if loss_retry:
                    losses += 1
                    task.info_set('失败重挑战', f'{losses}/{loss_limit}')
                elif not count:
                    if label == '重新挑战':
                        repeats -= 1
                    else:
                        marked_last = False
                player = player_cls()
                shop_checked = False
                played = False
                raced = False
                entered_coffee = False
                reward_checked = False
                result_before = None
                if count:
                    task.info_set('剩余领取次数', count-completed)
                else:
                    task.info_set('剩余重复次数', repeats)
            task.sleep(.12 if card else .30 if mode=='vine' else .14)
        elif 'keys' in state:
            if (mode, page) == ('coffee', 'enter'):
                if entered_coffee or state['keys'] != ('f',) or state['seconds'] != .06:
                    return '咖啡机入口未变化，已停止'
                entered_coffee = True
            elif (mode, page) in {('coffee', 'brew'), ('coffee', 'foam')}:
                if state['keys'] != ('space',):
                    return '咖啡按键与制作阶段不匹配'
            elif race is not None and page == 'race':
                journal.assert_clear()
                race.update(state['keys'], state['seconds'])
                raced = True
                boost = 'shift' in state['keys']
                if boost != accelerating:
                    task.info_set('骑术加速指令', '按住 Shift' if boost else '松开 Shift')
                    accelerating = boost
                last_click = previous = None
                changed = now
                sleep(.015)
                continue
            else:
                return '按键与活动不匹配'
            journal.assert_clear()
            try:
                if page == 'brew' and state.get('target_y'):
                    from src.daily_flow.modules.coffee import heat_release
                    def release():
                        live = normalize_frame(native.capture.get_frame_for_probe(.04))
                        return heat_release(live, state['target_y']) is not False
                    native.activity_keys(('space',), 1.1, lambda: guard(holding=True), release_when=release)
                else:
                    native.activity_keys(state['keys'], state['seconds'], lambda: guard(holding=True))
            except WindowTemporarilyBlocked as blocked:
                if race is not None:
                    race.release()
                    accelerating = False
                if mode == 'coffee':
                    if page == 'enter':
                        entered_coffee = False
                    player.heated = False
                    player.foam_armed = True
                previous = result_before = None
                try:
                    window_retry.pause(blocked)
                except RetryExhausted as error:
                    return str(error)
                changed = last_seen = monotonic()
                continue
            window_retry.clear()
            last_click = previous = None
            changed = now
        else:
            previous = None
            if now-changed > 25:
                if mode == 'coffee':
                    stage = {'beans': '咖啡豆与杯型', 'extras': '配料', 'brew': '火候',
                             'foam': '奶泡', 'result': '结算'}.get(page, page)
                    return f'咖啡工坊：等待「{stage}」状态变化超时'
                return '等待活动状态变化超时'
            task.sleep(.035 if page in ('brew','foam') else .10)
