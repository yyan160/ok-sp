"""打轴：按「打轴」页里选中的那套轴走，画面上方一直显示现在该按什么、后面几步是什么。

「谁来打」选「只提醒，我自己打」时，只看画面和玩家按的键，不发送任何输入。选「程序打」时，有倒计时的战斗由程序照着打，
化解和闪避仍由战斗循环先处理；玩家一动手程序就让开，箭头改为跟着玩家走，松手后从箭头那里接着打。
和自动战斗（常驻）同时只开一项。

游戏的操作模式：「只提醒」不挑。「程序打」看右侧有没有「简化模式」一行：有就按住左键，游戏自己连招；
没有就是经典模式，按住只出重击，普攻改为连点，而且游戏不给化解、闪避提示，要玩家自己按。"""
from threading import RLock
from time import monotonic
from types import SimpleNamespace

from src import axis_overlay, task_settings
from src.daily_flow import axis, axis_keys
from src.daily_flow.axis_follow import Follow
from src.daily_flow.axis_play import Play, Seen
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import combat, fight_icon, team_wheel

WHO = '谁来打'
SELF, PROGRAM = '只提醒，我自己打', '程序打'
NO_AXIS = '还没有可用的轴，请先到左侧「打轴」页选一套或新建一套'
SHOWN = 1.8     # 按错、漏步的说明显示这么久
CHECKS = 3      # 开打后最多核对几次队伍；连续两次对不上才算数
UNCHECKED = 2.  # 一直看不清队伍、没法核对时，程序最多等这么久就开始打
TAP = .1        # 经典模式连点左键，两下至少隔这么久
CLASSIC = '经典模式：化解和闪避要你自己按'


def chosen():
    """正在用的轴；没有或写坏了时返回 (None, 原因)。"""
    store = axis.Store()
    name = store.using()
    if not name:
        return None, NO_AXIS
    try:
        return store.load(name), ''
    except axis.AxisError as error:
        return None, f'「{name}」这套轴有问题：{error.problems[0]}'
    except (OSError, UnicodeError):
        return None, f'读不出「{name}」这套轴'


def _lit(state, name):
    return True if state.get(name+'_ready') else False if state.get(name+'_dim') else None


MOVES = {key: combat.Attack(key, '打轴 '+key.upper()) for key in ('1', '2', '3', '4', 'e', 'q', 'shift')}
MOVES.update(attack=combat.Attack('left', '左键普攻', hold=combat.KEYS['attack'][1]),
             tap=combat.Attack('left', '左键普攻', hold=.05),
             charge=combat.Attack('left', '长按左键', hold=.3),  # 4K 时两眼相隔约 0.16 秒，中间不能松开
             hold_skill=combat.Attack('e', '长按 E', hold=.3), idle=None)


class AxisAssist:
    def __init__(self, *args, **kwargs):
        from ok.ui.qt.kit import icon
        super().__init__(*args, **kwargs)
        self.icon = icon('timer')
        self.name = '打轴（实验）'
        self.description = '按你编好的轴打：画面上方显示现在该按什么。可以自己打，也可以让程序打。打开后自动战斗会自动关掉。'
        self.instructions = ('先到左侧「打轴」页选一套轴，进入战斗后提示条自动出现，打完自动收起。'
                             '「只提醒」：游戏的操作模式用经典、简化都行。它不会替你按键；按错时当前那格变红，漏了一步会打叉，'
                             '箭头跟到你正在打的位置。'
                             '「程序打」：操作模式用简化。用经典也会照着打，但化解、闪避和红圈 F 要你自己按。它只在有倒计时的战斗里接手，'
                             '你按切人、技能键或持续操作时会让开，松手约一秒后接着打。'
                             '用简化模式时关掉「进攻辅助」「自动释放大招」「自动释放切人」，免得游戏抢着放。长按 F10 停止。')
        self.trigger_interval = .08
        self._lock = RLock()
        self._follow = self._play = None   # 这一场的进度；两种打法共用
        self._player = self._keys = None
        self._fighting = self._driving = self._over = self._simple = self._charging = False
        self._seen_at = self._began = self._tapped = -1e9
        self._reason, self._checks, self._doubts = '', 0, 0
        self._note = -1e9, ''
        self.arrange_settings()

    def arrange_settings(self):
        from src.tasks.CombatTask import TIMEOUT
        for name in (combat.ATTACK, combat.SINGLE, combat.LOCK_ONCE, '大招 Q', '技能 E'):
            self.default_config.pop(name, None)
        self.default_config.update({WHO: SELF, TIMEOUT: 600})
        self.config_type[WHO] = {'type': 'drop_down', 'options': [SELF, PROGRAM],
                                 'sub_configs': {PROGRAM: [combat.OPTIONAL['parry'], combat.OPTIONAL['dodge']]}}
        task_settings.arrange(self, [WHO], [combat.FINISH, TIMEOUT],
                              descriptions={**combat.DESCRIPTIONS, WHO: '只提醒：经典、简化模式都行；程序打：用简化模式。'},
                              tips=combat.TIPS)

    # 看画面 ------------------------------------------------------------
    def run(self):
        from src.tasks.AssistTask import f10_down
        if not self.on_foreground():
            self._hits = 0
            self._listen(False)  # 在别的窗口里打字不算
            return False
        if self.config.get(WHO) == PROGRAM:
            return super().run()
        if f10_down():
            self.finish()
            self.executor.pause()
            self.info_set('状态', '已按 F10 停止实时辅助')
            return False
        frame = self.picture()
        if frame is not None:
            self.watch(frame, monotonic())
        return False

    def seen(self, frame):
        now = monotonic()
        state = self.watch(frame, now)
        if state['page'] == 'combat':
            self._look_mode(frame)
        return (self._play is not None and not self._reason and state['page'] == 'combat' and state['timed']
                and (self._checks > 1 or now-self._began >= UNCHECKED))

    def watch(self, frame, now):
        """看一帧：战斗里跟着玩家走；新的一场从头开始；打完收起。"""
        if self._player is None or now-self._seen_at > self.lost_after:
            self._player = combat.Player(untimed=True)
        state = self._player.step(frame, SimpleNamespace(config={}),
                                  combat.frame_hit(frame, self.executor.feature_set), now)
        if state['page'] == 'combat':
            if not self._fighting or now-self._seen_at > self.lost_after:
                self._start(now)
            self._seen_at, self._over = now, False
            axis_overlay.show(self)
            follow = self._follow
            if follow is not None:
                slot = self._slot(frame, follow.axis)
                self._compare(frame, slot, follow.axis)
                self._listen(True)
                with self._lock:
                    follow.look(slot, now, skill=_lit(state, 'skill'), ultimate=_lit(state, 'ultimate'),
                                full=team_wheel.charged(frame))
        elif self._fighting:
            self._over = self._over or state['page'] in ('settlement', 'cleared')
            with self._lock:
                if self._follow is not None:
                    self._follow.away()
            if state['page'] == 'settlement' or now-self._seen_at > self.lost_after:
                self.info_set('状态', '战斗结束，继续等下一场')
                self.finish()
        return state

    def _start(self, now):
        """新的一场：重新读轴，这样在「打轴」页改完马上生效。"""
        found, self._reason = chosen()
        track = axis.Track(found) if found else None
        with self._lock:
            self._follow, self._play = (Follow(found, track), Play(found, track)) if found else (None, None)
        self._fighting, self._began, self._checks, self._doubts, self._note = True, now, 0, 0, (-1e9, '')
        self._simple = False
        self.info_set('状态', self._reason or f'看到战斗，按「{found.name}」打轴')

    def _look_mode(self, frame):
        """这一场是不是简化模式。看到过一次就算，那一行偶尔会被闪光盖住。"""
        self._simple = self._simple or fight_icon.simple_mode(frame)

    @staticmethod
    def _slot(frame, found):
        members = len(found.team)
        return team_wheel.active(frame, members) if members > 1 else 1

    def _compare(self, frame, slot, found):
        """开打时核对队伍：认得出的人和轴里写的不一样，就停下提醒并说明。"""
        if slot is None or self._checks >= CHECKS:
            return
        self._checks += 1
        reason = team_wheel.mismatch(frame, found.team)
        self._doubts = self._doubts+1 if reason else 0
        if self._doubts == 2:
            self._reason, self._checks = reason, CHECKS
            self.info_set('状态', reason)

    def finish(self):
        self._listen(False)
        with self._lock:
            self._follow = self._play = self._player = None
        self._fighting = self._over = False
        self._reason = ''
        axis_overlay.hide()

    def disable(self):
        super().disable()
        self.finish()

    # 玩家的按键 --------------------------------------------------------
    def _listen(self, on, held=None):
        if on and self._keys is None:
            self._keys = axis_keys.Watch(self.pressed, self.released, held=held)
        elif not on and self._keys is not None:
            self._keys.stop()
            self._keys = None

    def pressed(self, key, now):
        with self._lock:
            if self._follow is not None and not self._reason:
                self._follow.press(key, now)

    def released(self, key, now):
        with self._lock:
            if self._follow is not None:
                self._follow.release(key, now)

    # 程序打 ------------------------------------------------------------
    def engage(self, native, lease):
        journal = ActionJournal()
        journal.assert_clear()
        self.info_set('状态', f'看到战斗，按「{self._play.axis.name}」打轴')
        with axis_keys.Hands() as hands:
            self._listen(False)  # 接下来的按键是程序自己按的，玩家的手由 hands 盯着
            with self._lock:
                self._play.fresh(self._follow.give(monotonic()))
                self._driving = True
                if not self._simple:
                    self._note = monotonic(), CLASSIC
            try:
                result = combat.run_combat(self, native, lease, journal, lost_after=self.lost_after, untimed=True,
                                           person=hands, allow_manual_skills=False, choose_attack=self.act)
            finally:
                self._hand_over(hands)
        self.finish()
        return '战斗结束，继续等下一场' if result.startswith('战斗画面消失') else result

    def _hand_over(self, hands):
        """程序停手，改为跟着玩家走。他抢手时已经按下的键先补记，再从那里接着听，第一下切人或技能不会漏。"""
        with self._lock:
            now = monotonic()
            self._driving, self._player, self._seen_at = False, None, now
            follow, play = self._follow, self._play
            if follow is None:
                return
            sent = hands.sent.get(follow.key(play.track.step), -1e9)
            follow.take(play, play.pressed is not None and sent >= play.pressed, now)
            for key, down, time in list(hands.keys):
                if now-time <= hands.SPAN:
                    (follow.press if down else follow.release)(key, time)
            if hands.touched:
                self._listen(True, set(follow.held))

    def act(self, frame, state, now):
        """轮到普攻的这一帧，轴里该做什么。"""
        self._seen_at = now
        self._look_mode(frame)
        with self._lock:
            play = self._play
            if play is None:  # 开关刚被关掉
                return None
            noted, slot = len(play.notes), self._slot(frame, play.axis)
            move = play.next(Seen(slot, state['skill_ready'], state['skill_dim'], state['ultimate_ready'],
                                  state['ultimate_dim'], team_wheel.charged(frame)), now)
            # 玩家抢着按技能时，要知道当时亮没亮
            self._follow.icons(slot, _lit(state, 'skill'), _lit(state, 'ultimate'), now)
            for note in play.notes[noted:]:
                self._note = now, note
                self.info_set('打轴', note)
        if self._simple:
            return MOVES['attack' if move == 'charge' else move]
        charged, self._charging = self._charging, move == 'charge'
        if move == 'attack':
            if charged or now-self._tapped < TAP:  # 蓄力打完先松开，再接着点
                return None
            self._tapped, move = now, 'tap'
        return MOVES[move]

    # 提示条 ------------------------------------------------------------
    def view(self):
        """给提示条画的当前状态；没有内容时为 None。界面线程调用。"""
        now = monotonic()
        with self._lock:
            if not self._fighting or self._over or now-self._seen_at > self.lost_after:
                return None
            follow, play = self._follow, self._play
            if follow is None:
                return axis_overlay.View(None, words=self._reason, off=True)
            if self._driving:
                step = play.track.step
                share = min(1., play.spent/step.seconds) if step.seconds else 0.
                time, words = self._note
                return axis_overlay.View(play.axis, play.track.n, share, words=words if now-time < SHOWN else '')
            share, slip = follow.tick(now), follow.slip
            off = self._reason or follow.unclear(now)
            if off or slip is None or now-slip.time >= SHOWN:
                return axis_overlay.View(follow.axis, follow.track.n, share, follow.dark(follow.step.kind, now), off,
                                         off=bool(off))
            return axis_overlay.View(follow.axis, follow.track.n, share, follow.dark(follow.step.kind, now), slip.words,
                                     wrong=slip.time if slip.missed is None else None, missed=slip.missed)
