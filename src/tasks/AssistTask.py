"""实时辅助：开着就一直看画面，出现战斗、剧情或地图上点开的地点才动手，结束后继续等。

玩家动键盘或鼠标就让开，松手约一秒后再接手。只在游戏窗口位于前台时工作；F10 停止全部实时辅助。"""
from time import monotonic

from ok import TriggerTask
from ok.ui.qt.kit import icon

from src import task_settings
from src.daily_flow import mode_prompt
from src.daily_flow.actions import LeaseBusy, acquire_window_lease, check_task_runtime
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import combat, map_travel, qte, story
from src.daily_flow.player_input import PlayerInput, last_input_tick, player_idle
from src.daily_flow.window_retry import INTERRUPTIONS, RetryExhausted, WindowTemporarilyBlocked
from src.tasks.AxisTask import AxisAssist
from src.tasks.BaseSPTask import BaseSPTask
from src.tasks.CombatTask import CombatTask
from src.tasks.StoryTask import NUDGE, StoryTask

QUIET = 1.         # 玩家松手多少秒后才接手
BG_INPUT = '优先后台输入（PostMessage，实验）'
FIGHT_LOST = 8.    # 战斗画面消失多少秒算打完；大招演出实测约 6 秒，太短会重复接手并多按一次锁敌
STORY_LOST = 2.    # 剧情按钮消失多少秒就松手，让自动战斗能接手；这时还不算剧情结束
FOLLOW = 1.        # 传送点完一下后，再盯多少秒看有没有下一个按钮
STORY_OVER = 2.    # 回到能操作的画面满多少秒才算剧情真的结束
# 只让开、不算出错：玩家在操作、窗口被挡或切走、单场到时间、用户暂停。其余错误照常停止并报告。
YIELD = ('手动', '按键或鼠标', '光标', '鼠标不在', '窗口失焦', '不在前台', '切换到前台', '允许切到前台',
         '总超时', '活动已暂停')


def f10_down():
    import win32api
    return bool(win32api.GetAsyncKeyState(0x79) & 0x8000)


class Assist(TriggerTask):
    """各项共用的等待、接手和让开。子类给出 seen(frame) 和 engage(native, lease)。"""
    live_assist = True  # 小窗快捷键据此认出实时辅助；只在后台取帧的常驻任务没有这个标记
    quiet = QUIET
    sure = 2  # 连续看到几次才接手
    rebind = True  # 每次接手都重新核对游戏窗口（约 0.1 秒）；False 时只在第一次和出错后核对
    _bound = False
    _hits = 0

    def on_foreground(self):
        import win32gui
        window = getattr(self.executor.method, 'hwnd_window', None)  # 刷新失败会撤掉截图方式
        return bool(window and window.hwnd) and win32gui.GetForegroundWindow() == window.hwnd

    def wants_background(self):
        return False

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
        frame = self.frame
        if frame is None:
            return None
        if unsupported_reason(frame.shape[:2][::-1]):
            from src.windows import fix_live_size
            self._bound = False  # 窗口尺寸变了，接手前重新核对
            fix_live_size()
            return None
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
        if frame is not None and qte.unfinished(frame):  # 没按完的 QTE 留给玩家，消失前不接手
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
                    if result:
                        self.info_set('状态', result)
                finally:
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
                self.info_set('状态', f'先让开：{error}')
            elif not self.wait_for_player(error):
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
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '自动战斗（常驻）'
        self.description = '开着时，看到战斗就自动打，打完继续等。你持续操作（按住、连按或转视角）就让开，误碰一两下不停；松手约一秒后接着打。'
        self.instructions = ('副本、剧情和街头揭发后的战斗都认；观察路人和按「揭发」仍由你来。'
                             '边打边看有没有开简化模式，没开会提醒，不停手。长按 F10 停止。'
                             '开启「优先后台输入（PostMessage，实验）」后可在游戏失焦时后台出招。')
        self.default_config[BG_INPUT] = False
        self.trigger_interval = .3
        self.arrange_settings()

    def arrange_settings(self):
        task_settings.arrange(
            self, [combat.ATTACK, combat.OPTIONAL['parry'], combat.OPTIONAL['dodge']],
            [BG_INPUT, combat.FINISH, combat.LOCK_ONCE, combat.SINGLE, '大招 Q', '技能 E', '总超时（秒）'],
            descriptions={
                **combat.DESCRIPTIONS,
                BG_INPUT: '实验功能，默认关闭。普攻/化解/闪避走后台消息，不抢鼠标焦点。',
            },
            tips=combat.TIPS)

    def wants_background(self):
        return bool(getattr(self, 'config', {}).get(BG_INPUT, False))

    def seen(self, frame):
        from types import SimpleNamespace
        if not self.wants_background() and mode_prompt.cancel_button(frame, self):
            return True
        only = SimpleNamespace(config={combat.SINGLE: self.config.get(combat.SINGLE)})
        hit = combat.frame_hit(frame, self.executor.feature_set)
        return combat.Player(untimed=True).step(frame, only, hit)['page'] == 'combat'

    def engage(self, native, lease):
        if mode_prompt.cancel_button(self.picture(), self):     # 没在战斗时弹出来的：取新画面时会关掉它，接着等
            self.next_frame()
            return
        journal = ActionJournal()
        journal.assert_clear()
        self.info_set('状态', '看到战斗，接手')
        bg = bool(getattr(native, 'is_background', False))
        with PlayerInput() as raw_player:
            player = _ForegroundPlayer(raw_player, self.on_foreground) if bg else raw_player
            result = combat.run_combat(self, native, lease, journal, lost_after=FIGHT_LOST, untimed=True,
                                       person=player)
        return '战斗结束，继续等下一场' if result.startswith('战斗画面消失') else result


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
        with PlayerInput() as player:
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
                             '同一个地点只处理一次，取消后不会再点。长按 F10 停止。')
        self.trigger_interval = .02
        self._travel, self._target = map_travel.Travel(), None

    def seen(self, frame):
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
            self.next_frame()
            frame = self.picture()
            self._target = None if frame is None else self._travel.look(frame, monotonic())
        return result

    def _recheck(self, name, guard):
        """点击途中（等玩家松手时、按下前）每次都换新画面核对。第一次调用紧跟着识别，不重复看。"""
        first = True

        def check():
            nonlocal first
            guard()
            if first:
                first = False
                return
            self.next_frame()
            frame = self.picture()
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
