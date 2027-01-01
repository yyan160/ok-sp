"""实时辅助：开着就一直看画面，出现战斗、剧情或地图上点开的地点才动手，结束后继续等。

玩家动键盘或鼠标就让开，松手约一秒后再接手。只在游戏窗口位于前台时工作；按 F10 停止全部实时辅助。"""
from contextlib import contextmanager

from ok import TriggerTask
from ok.ui.qt.kit import icon

from src import combat_preferences, log_overlay, task_settings
from src.daily_flow.reconnect import monotonic
from src.daily_flow import battle_mode, mode_prompt, reconnect
from src.daily_flow.actions import LeaseBusy, acquire_window_lease, check_task_runtime
from src.daily_flow.failure import HELD_ADVICE, HELD_INPUT
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules import combat, fight_icon, map_travel, qte, story
from src.daily_flow.modules.exploration.nearby import Nearby
from src.daily_flow.player_input import PlayerInput, f10_down, last_input_tick, player_idle
from src.daily_flow.window_retry import INTERRUPTIONS, RetryExhausted, WindowTemporarilyBlocked
from src.start_queue import onetime_active
from src.tasks.AxisTask import AxisAssist
from src.tasks.BaseSPTask import BaseSPTask, background_clicks
from src.tasks.CombatTask import CombatTask
from src.tasks.StoryTask import NUDGE, StoryTask

QUIET = 1.         # 玩家松手多少秒后才接手
BG_INPUT = '优先后台输入（PostMessage，实验）'
AUTO_SIMPLE = '没开简化模式时自动打开'
FIGHT_LOST = 8.    # 战斗画面消失多少秒算打完；大招演出实测约 6 秒，太短会重复接手并多按一次锁敌
STORY_LOST = 2.    # 剧情按钮消失多少秒就松手，让自动战斗能接手；这时还不算剧情结束
FOLLOW = 1.        # 传送点完一下后，再盯多少秒看有没有下一个按钮
STORY_OVER = 2.    # 回到能操作的画面满多少秒才算剧情真的结束
NEARBY_KINDS, NEARBY_CHEST = '留意哪些', '普通宝箱'
NEARBY_OPTIONS = [NEARBY_CHEST, '墙壁迷宫（未支持）', '觅闻锁箱（未支持）']
NEARBY_HINT = '旁边有普通宝箱，请自己按 F 打开'
NEARBY_PICK = '「附近自动交互与解谜」还没勾选普通宝箱，请到助手里勾上'
NEARBY_WATCH = '正在留意普通宝箱'
# 只让开、不算出错：玩家在操作、窗口被挡或切走、单场到时间、用户暂停。其余错误照常停止并报告。
YIELD = ('手动', '按键或鼠标', '光标', '鼠标不在', '窗口失焦', '不在前台', '切换到前台', '允许切到前台',
         '总超时', '活动已暂停')


class Assist(TriggerTask):
    """各项共用的等待、接手和让开。子类给出 seen(frame) 和 engage(native, lease)。"""
    live_assist = True  # 小窗快捷键据此认出实时辅助；只在后台取帧的常驻任务没有这个标记
    quiet = QUIET
    sure = 2  # 连续看到几次才接手
    rebind = True  # 每次接手都重新核对游戏窗口（约 0.1 秒）；False 时只在第一次和出错后核对
    _bound = False
    _hits = 0
    _reported_keys = ''

    def on_foreground(self):
        import win32gui
        window = getattr(self.executor.method, 'hwnd_window', None)  # 刷新失败会撤掉截图方式
        return bool(window and window.hwnd) and win32gui.GetForegroundWindow() == window.hwnd

    def wants_background(self):
        return background_clicks(self.executor.interaction)

    def can_run_window(self):
        if not self.wants_background():
            return self.on_foreground()
        import win32gui
        window = getattr(self.executor.method, 'hwnd_window', None)
        hwnd = getattr(window, 'hwnd', 0)
        return bool(hwnd and win32gui.IsWindow(hwnd) and win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd))

    def acquire_input(self):
        if self.wants_background():
            return self.executor.interaction.background_input()
        return self.executor.interaction.foreground_input()

    def picture(self):
        from src.resolution import normalize_frame, unsupported_reason
        from src.windows import fix_live_size, live_size_fine
        frame = self.frame
        if frame is None:
            live_size_fine()
            return None
        if unsupported_reason(frame.shape[:2][::-1]):
            self._bound = False  # 窗口尺寸变了，接手前重新核对
            fix_live_size(frame, self)
            return None
        live_size_fine()
        frame = normalize_frame(frame)
        self.executor.feature_set.check_size(frame)
        return frame

    def run(self):
        if not self.can_run_window():
            self._hits = 0
            return False
        if f10_down():  # 等待时按下也一直停着，直到用户重新开始
            self._hits = 0
            self.executor.pause()
            self.info_set('状态', '已按 F10 停止实时辅助')
            return False
        frame = self.picture()
        if frame is not None and (reconnect.is_reconnecting(frame, self) or qte.unfinished(frame)):  # 没按完的 QTE 留给玩家，消失前不接手
            self._hits = 0
            return False
        self._hits = self._hits + 1 if frame is not None and self.seen(frame) else 0
        if self._hits < self.sure:
            return False
        if (not self.wants_background() or self.on_foreground()) and player_idle() < self.quiet:
            return False
        self._hits = 0
        INTERRUPTIONS.clear()
        try:
            with acquire_window_lease() as lease:
                if self.rebind or not self._bound:
                    self.executor.interaction.on_run()  # OK 只替普通任务调用；不调就不会绑定游戏窗口
                native = self.acquire_input()
                self._bound = True
                try:
                    result = self.engage(native, lease)
                    self._reported_keys = ''
                    if result:
                        self.info_set('状态', result)
                finally:
                    if getattr(native, 'keys_cleared', False):
                        self._reported_keys = ''
                    if hasattr(native, 'on_destroy'):
                        native.on_destroy()
                    else:
                        monitors = native.hwnd_window.visible_monitors
                        if native in monitors:
                            monitors.remove(native)
        except RuntimeError as error:
            self._bound = False
            if f10_down():
                self.executor.pause()
                self.info_set('状态', '已按 F10 停止实时辅助')
            elif (isinstance(error, (LeaseBusy, WindowTemporarilyBlocked, RetryExhausted))
                  or any(w in str(error) for w in YIELD)):
                notice = f'先让开：{error}'
                if held := HELD_INPUT.match(str(error)):
                    notice += HELD_ADVICE
                    if held['keys'] == self._reported_keys:
                        self.info['状态'] = notice  # 恢复被「接手」覆盖的状态，不重复写日志
                        return True
                    self._reported_keys = held['keys']
                self.info_set('状态', notice)
            elif isinstance(error, reconnect.NetworkTimeout) or not self.wait_for_player(error):
                raise  # 框架会关掉这一项的开关并报告
        return True

    def wait_for_player(self, error):
        """其余错误能否停手等玩家处理。返回 False 时照常停止并报告。"""
        return False


class FightAssist(Assist):
    """战斗里同一时刻只能有一项做主：打开一项就自动关掉其他几项。"""

    def enable(self):
        for other in self.executor.trigger_tasks:
            if other is not self and isinstance(other, FightAssist) and other.enabled:
                other.disable()
                self.log_info(f'已打开「{self.name}」，自动关掉「{other.name}」')
        super().enable()


class AxisTask(AxisAssist, FightAssist, CombatTask):
    lost_after = FIGHT_LOST


class CombatAssist(FightAssist, CombatTask):
    _pending_mode = None  # 没看到简化模式的那一场所绑定的窗口
    _opening = _mode_failed = False
    _simple_at = None
    _fight_until = 0.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '自动战斗（常驻）'
        self.description = '开着时，看到战斗就自动打，打完继续等。你持续操作（按住、连按或转视角）就让开，误碰一两下不停；松手约一秒后接着打。'
        self.instructions = ('副本、剧情和街头揭发后的战斗都认；观察路人和按「揭发」仍由你来。'
                             '没看到简化模式会提醒，默认打完回到大世界后去设置里打开。按 F10 停止。'
                             '开启「优先后台输入（PostMessage，实验）」后可在游戏失焦时后台出招。')
        self.default_config[BG_INPUT] = False
        self.default_config[AUTO_SIMPLE] = True
        self.trigger_interval = .3
        self.arrange_settings()

    def arrange_settings(self):
        task_settings.arrange(
            self, [], [AUTO_SIMPLE, BG_INPUT, '总超时（秒）'],
            descriptions={
                AUTO_SIMPLE: '打完这场去设置里切，不在战斗中切',
                BG_INPUT: '实验功能，默认关闭。普攻/化解/闪避走后台消息，不抢鼠标焦点。',
            })

    def wants_background(self):
        return super().wants_background() or bool(getattr(self, 'config', {}).get(BG_INPUT, False))

    def disable(self):
        self._pending_mode = None
        super().disable()

    def on_combat_mode(self, simple, timed):
        # 后来又看清了「简化模式」就撤销。对决强敌本来就不显示，已核实设置后不再为它打开。
        self._pending_mode = None
        if simple or self._mode_failed or not self.config[AUTO_SIMPLE]:
            return
        if self._simple_at is None or (timed is False and monotonic() > self._simple_at + 600):
            self._pending_mode = self._fight_window

    def _battle_page(self, frame):
        from types import SimpleNamespace
        only = SimpleNamespace(config=combat_preferences.effective(self), executor=self.executor)
        hit = combat.frame_hit(frame, self.executor.feature_set)
        player = combat.Player(untimed=True)
        page = player.step(frame, only, hit)['page']
        if page == 'unknown' and player.clock:
            page = 'partial'
        if page in ('combat', 'partial', 'cinematic'):
            self._fight_until = monotonic() + FIGHT_LOST
        return page

    @staticmethod
    def _obstructed(frame):
        return (mode_prompt.dialog_buttons(frame) or map_travel.panel_open(frame) or map_travel.confirm_button(frame)
                or qte.find(frame) or story.skip_button(frame)[0] >= story.SKIP_SCORE
                or story.option_key(frame)[0] >= story.OPTION_SCORE)

    def _free_world(self, frame):
        if fight_icon.visible(frame):
            self._fight_until = monotonic() + FIGHT_LOST
            return False
        return monotonic() >= self._fight_until and self.in_world(frame) and not self._obstructed(frame)

    def seen(self, frame):
        if not self.wants_background() and mode_prompt.cancel_button(frame, self):
            page = 'prompt'
        else:
            page = self._battle_page(frame)
        if self._pending_mode is not None and not self.config[AUTO_SIMPLE]:
            self._pending_mode = None
        opening = (self._pending_mode is not None and page == 'unknown' and not onetime_active(self.executor)
                   and self.on_foreground() and player_idle() >= self.quiet + 1 and self._free_world(frame))
        if opening != self._opening:
            self._hits = 0  # 大世界和战斗各看到一次不能算连续两次
            self._opening = opening
        return opening or page in ('combat', 'prompt')

    def acquire_input(self):
        if self._opening:  # 后台只出招，等游戏回到前台才进设置
            return self.executor.interaction.foreground_input(no_steal_focus=True)
        return super().acquire_input()

    def engage(self, native, lease):
        if self._opening:
            return self._open_simple(native, lease)
        if mode_prompt.cancel_button(self.picture(), self):     # 没在战斗时弹出来的：取新画面时会关掉它，接着等
            self.next_frame()
            return
        journal = ActionJournal()
        journal.assert_clear()
        self.info_set('状态', '看到战斗，接手')
        bg = bool(getattr(native, 'is_background', False))
        self._fight_window = native.identity
        with PlayerInput(foreground_target=native.target if bg else None) as raw_player:
            player = _ForegroundPlayer(raw_player, self.on_foreground) if bg else raw_player
            try:
                result = combat.run_combat(self, native, lease, journal, lost_after=FIGHT_LOST, untimed=True,
                                           person=player, on_mode=self.on_combat_mode)
            except RuntimeError:
                # 玩家接管时战斗可能还没结束，仍要等过大招演出。
                self._fight_until = monotonic() + FIGHT_LOST
                raise
        self._fight_until = 0.
        return '战斗结束，继续等下一场' if result.startswith('战斗画面消失') else result

    def _open_simple(self, native, lease):
        window, self._pending_mode = self._pending_mode, None
        if native.identity != window or not self.on_foreground() or not self.config[AUTO_SIMPLE]:
            return
        journal = ActionJournal()
        journal.assert_clear()
        with PlayerInput() as player:
            if native.busy or player_idle() < self.quiet + 1:
                self._pending_mode = window
                return

            def check(frame=None):
                if onetime_active(self.executor) or (frame is not None and self._obstructed(frame)):
                    raise _Changed
                if player.any_input or not self.config[AUTO_SIMPLE]:
                    raise RuntimeError('检测到手动操作键盘或鼠标')

            def ready(frame):
                return self._battle_page(frame) == 'unknown' and self._free_world(frame)

            try:
                if not battle_mode.available():
                    raise RuntimeError('操作模式未确认，不继续执行')
                result = battle_mode.ensure_simple(self, native, lease, journal, from_world=ready, check=check)
            except battle_mode.WorldChanged:
                self._pending_mode = window  # 还没发出输入，留给下一轮重新认
                return
            except _Changed:
                return
            except RuntimeError as error:
                if (isinstance(error, (PendingOperationError, WindowTemporarilyBlocked, reconnect.NetworkTimeout))
                        or '释放' in str(error) or 'F10' in str(error) or any(w in str(error) for w in YIELD)):
                    raise
                self._mode_failed = True
                return '没能自己打开简化模式，请到战斗设置里打开'
        if result == '已是简化模式':
            self._simple_at = monotonic()
            return result
        return '已在设置里打开简化模式，下一场生效'


class _ForegroundPlayer:
    """后台模式下仅在游戏窗口位于前台时把玩家键鼠视为接管，避免在其他窗口打字误停后台自动战斗。"""

    def __init__(self, player, on_foreground):
        self._player = player
        self._on_foreground = on_foreground

    def acting(self, now=None):
        return self._player.acting(now) if self._on_foreground() else False

    touched = property(lambda self: self.acting())

    def take_click(self):
        return self._player.take_click() if self._on_foreground() else False


class StoryAssist(Assist, StoryTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '自动剧情'
        self.trigger_interval = .15
        self._stuck_tick = None  # 没点上时的最后输入时刻；玩家动过键鼠才再试
        self._skips = None  # 还没宣布结束的这段剧情跳过了几次；None 表示没有剧情在等结束
        self._control_since = None

    def seen(self, frame):
        in_story = story.skip_button(frame)[0] >= story.SKIP_SCORE
        if self._skips is not None:
            self.watch_ending(not in_story and story.in_control(frame))
        if not in_story and qte.find(frame):
            self._hits = 1  # QTE 时间短，看到一次就接手；圆盘判断够严
            return True
        return in_story

    def watch_ending(self, control):
        """按钮变淡、过场不显示按钮、中间黑一下都不算结束，人物能操作了才算。"""
        now = monotonic()
        if not control:
            self._control_since = None
        elif self._control_since is None:
            self._control_since = now
        elif now - self._control_since >= STORY_OVER:
            self.info_set('状态', f'剧情结束，跳过 {self._skips} 次' if self._skips else '剧情结束')
            self._skips = self._control_since = None

    def run(self):
        if self._stuck_tick is not None:
            if last_input_tick() == self._stuck_tick:
                return False
            self._stuck_tick = None
            self.info_set('状态', '检测到操作，继续')
        return super().run()

    def wait_for_player(self, error):
        # 过场里游戏会抢光标或不认模拟点击，点不上不算故障：开关保持开着，等玩家动一下鼠标。
        if '释放' in str(error):  # 按键可能没松开，必须停
            return False
        self._stuck_tick = last_input_tick()
        self.log_info(f'剧情没点上，等玩家动鼠标：{error}')
        self.info_set('状态', NUDGE)
        return True

    def engage(self, native, lease):
        self._skips, self._control_since = self._skips or 0, None
        bg = getattr(native, 'is_background', False) is True
        with PlayerInput(foreground_target=native.target if bg else None) as raw_player:
            player = _ForegroundPlayer(raw_player, self.on_foreground) if bg else raw_player
            self._skips += self.run_loop(native, lease, lost_after=STORY_LOST, player_acting=lambda: player.touched)


class _Changed(RuntimeError):
    """准备点的时候画面已经变了，这一下不点。"""


class TravelAssist(Assist, BaseSPTask):
    quiet = 0.  # 要的就是快：玩家点开地点后马上接着点，不等他停手
    sure = 1    # 按钮按字形核对过，一帧就够
    rebind = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '地图快速传送'
        self.description = ('在地图上点一下传送点，自动点「快速移动」。点任务点等不能直接传送的地点时，'
                            '自动点「前往」并确认，传到最近的思维图钉。')
        self.instructions = ('「前往」会按游戏规则把追踪目标换成这个地点。只想看地点说明时请先关掉这一项。'
                             '同一个地点只处理一次，取消后不会再点。按 F10 停止。')
        self.trigger_interval = .02
        self._travel, self._target = map_travel.Travel(), None

    _gather_paused = False
    _wait_map_clear = False

    @property
    def enabled(self):
        # TriggerTask.disable() 会把关闭写入配置。临时暂停只影响调度和界面。
        return not self._gather_paused and super().enabled

    @contextmanager
    def suspend_for_gather(self):
        from ok.core.events import communicate
        previous = self._gather_paused
        self._gather_paused = True
        self._target = None
        self._hits = 0
        try:
            self._travel.reset()
            communicate.task.emit(self)
            yield
        finally:
            # F10 或异常可能留下详情栏、确认框。等旧面板消失再接受新的点击。
            self._wait_map_clear = True
            self._gather_paused = previous
            communicate.task.emit(self)

    def seen(self, frame):
        if self._gather_paused:
            return False
        if self._wait_map_clear:
            if map_travel.panel_open(frame) or map_travel.confirm_button(frame):
                return False
            self._wait_map_clear = False
        self._target = self._travel.look(frame, monotonic())
        return self._target is not None

    def engage(self, native, lease):
        def guard():
            lease.assert_valid()
            check_task_runtime(self)
            native.check()

        until, result = monotonic() + FOLLOW, None
        while monotonic() < until:  # 点完接着盯，「确认」一出来就点，不用重新接手
            if self._target is not None:
                name, point = self._target
                try:
                    native.click_client('map_travel', point, self._recheck(name, guard))
                except _Changed:
                    pass  # 玩家取消、关掉地图或换了地点：作废，从下一帧重新认
                else:
                    self._travel.clicked(monotonic())
                    until, result = monotonic() + FOLLOW, f'已点「{name}」'
            guard()
            frame = self._next_picture(guard)
            self._target = None if frame is None else self._travel.look(frame, monotonic())
        return result

    def _next_picture(self, guard):
        def read():
            self.next_frame()
            return self.picture()

        frame = read()
        if reconnect.is_reconnecting(frame, self):
            return reconnect.wait_for_frame(self, read, guard)
        return frame

    def _recheck(self, name, guard):
        """点击途中（等玩家松手时、按下前）每次都换新画面核对。第一次调用紧跟着识别，不重复看。"""
        first = True

        def check():
            nonlocal first
            guard()
            if first:
                first = False
                return
            frame = self._next_picture(guard)
            if frame is None or not self._travel.still(frame, name):
                raise _Changed('画面已变化，未点击')
        return check

    def wait_for_player(self, error):
        # 没点上不算故障，开关保持打开；按键可能没松开时必须停
        if '释放' in str(error):
            return False
        self._travel.clicked(monotonic())
        self.info_set('状态', f'没点上，请自己点一下：{error}')
        return True


class NearbyAssist(Assist, BaseSPTask):
    """玩家自己跑图，停在普通宝箱旁时提醒一次。现在不按键：还查不到是哪一只箱子。"""
    sure = 1  # Nearby 每处只答一次，等不到第二次

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '附近自动交互与解谜'
        self.description = '你自己跑图，停在普通宝箱旁时提醒你一次。现在只提醒，不会替你按 F。'
        self.instructions = ('先勾选「普通宝箱」，再打开开关。停在宝箱旁约 1 秒，画面上方会出现提醒，走开再回来才会再提醒。'
                             '助手看不出要不要花钱，按 F 前请自己看清。墙壁迷宫和觅闻锁箱还没做好，勾了也没有作用。按 F10 停止。')
        self.default_config[NEARBY_KINDS] = []
        self.config_type[NEARBY_KINDS] = {'type': 'multi_selection', 'options': NEARBY_OPTIONS}
        self.config_description[NEARBY_KINDS] = '现在只支持普通宝箱，另外两项勾了也没有作用'
        self.trigger_interval = .2
        self._nearby = Nearby(self)  # 答过哪里只记在它里面，切换开关和勾选时都不重建
        self._due = False  # 该提醒了，还没显示出来

    def find(self, frame) -> str | None:
        """眼前这只箱子在随包数据里的编号，对不上或不能确定时为 None。箱子数据已随包（chest_data），
        还缺定位用的灰度底图，所以现在一直是 None。"""
        return None

    def seen(self, frame):
        # 提醒不碰键鼠，所以不等玩家松手，也不占窗口；查不到编号时返回 False，不会进入 engage。
        if NEARBY_CHEST not in (self.config.get(NEARBY_KINDS) or ()):
            if self._status(NEARBY_PICK) and not log_overlay.alerting():
                log_overlay.alert([(log_overlay.INFO, NEARBY_PICK)], 4.)
            return False
        ready = self._nearby.look(frame, monotonic()).stopped_at_chest_price_unknown
        here = self._nearby.answered
        self._due = here and (ready or self._due)
        self._status(NEARBY_HINT if here else NEARBY_WATCH)
        # 不盖掉分辨率、旅馆等更要紧的大字提示。游戏在后台时玩家看不到，等切回来再说。
        if self._due and not log_overlay.alerting() and self.on_foreground():
            self._due = False
            log_overlay.alert([(log_overlay.INFO, NEARBY_HINT)], 4.)
        return ready and self.find(frame) is not None

    def _status(self, text):
        """状态有变才写，返回是否写了。暂停后继续、玩家走开时都会换掉旧的一句。"""
        if self.info.get('状态') == text:
            return False
        self.info_set('状态', text)
        return True

    def engage(self, native, lease):
        """还不按键。要接的步骤见 tasks/875-nearby-entry/HANDOFF.md。"""
        return NEARBY_HINT
