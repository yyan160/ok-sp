"""剧情辅助：在剧情里自动点「跳过」，或打开游戏自带的自动播放。

只在识别到右上角剧情按钮、或「剧情梗概」确认框时点击；同一目标须连续两帧一致才点。
游戏窗口不在前台时只等待，不点击。剧情里出现带 F 徽标的选项时按 F 选当前项。"""
from time import monotonic

from src.tasks.BaseSPTask import BaseSPTask
from ok.ui.qt.kit import icon

from src.daily_flow.actions import acquire_window_lease, check_task_runtime
from src.daily_flow.frame_gate import FrameGate
from src.daily_flow.modules import qte, story
from src.daily_flow.player_input import last_input_tick
from src.daily_flow.window_retry import WindowTemporarilyBlocked

MODE = '模式'
SKIP, AUTO = '跳过', '自动播放'
# 实机：过场式剧情里游戏不响应模拟点击（跳过、自动、记录按钮都点不动，键盘 Esc/Alt 和模拟移动也不行），
# 玩家亲手碰一下鼠标后才恢复。连点这么多次剧情还在，就停手等玩家碰鼠标，不再空点。
NUDGE_AFTER = 3
NUDGE = '没点上，请移动一下鼠标，动了会自动继续'


class StoryTask(BaseSPTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '自动剧情'
        self.description = ('跳过：剧情一出现就点右上角跳过，并确认「跳过剧情」。'
                            '自动播放：自动播放没开时点开一次。两种模式遇到选项都按 F。'
                            '过场剧情里游戏有时不认模拟点击，会提示碰一下鼠标，碰后自动继续。开着就一直等剧情出现。')
        self.default_config.update({MODE: SKIP})
        self.config_type[MODE] = {'type': 'drop_down', 'options': [SKIP, AUTO]}

    def run(self):
        with acquire_window_lease() as lease:
            native = self.executor.interaction.foreground_input()
            try:
                result = self.run_loop(native, lease)
                self.info_set('结果', result)
                self.log_info(result)
            finally:
                monitors = native.hwnd_window.visible_monitors
                if native in monitors:
                    monitors.remove(native)

    def run_loop(self, native, lease, lost_after=None, player_acting=None):
        """lost_after：剧情按钮消失这么多秒就返回本段跳过的次数；不给则一直等。

        player_acting 只供实时辅助：玩家在操作时停手让开。"""
        mode = self.config[MODE]
        if mode not in (SKIP, AUTO):
            return f'未知模式：{mode}'
        gate = FrameGate()
        pending = None
        quiet_until = 0.
        skips = 0
        tries = 0  # 本段剧情里连续点了几次跳过/自动，剧情仍在
        waiting_tick = None  # 停手等待时的最后输入时刻；之后玩家有任何操作就恢复点击
        notified = False
        story_seen = monotonic()

        def guard():
            lease.assert_valid()
            check_task_runtime(self)
            if player_acting is not None and player_acting():
                raise RuntimeError('检测到手动操作键盘或鼠标')
            native.check()

        while True:
            try:
                guard()
                frame = gate.accept(self.next_frame(), self.executor, client_size=native.size)
                if frame.shape[:2] != (1080, 1920):
                    raise RuntimeError('画面不是受支持的 16:9 尺寸，已停止')
                if qte.unfinished(frame):  # 留给玩家按，圆盘消失前什么都不做
                    if lost_after:
                        return skips
                    pending = None
                    self.sleep(.1)
                    continue
                spot = qte.find(frame)
                if spot:
                    note = qte.play(self, native, lambda: gate.accept(self.next_frame(), self.executor,
                                                                      client_size=native.size), guard, spot)
                    if note:
                        self.info_set('状态', note)
                    pending, story_seen = None, monotonic()
                    continue
                now = monotonic()
                target = None
                in_story = story.skip_button(frame)[0] >= story.SKIP_SCORE
                if in_story:
                    story_seen = now
                elif lost_after and now - story_seen > lost_after:
                    return skips
                if not in_story and (tries or waiting_tick is not None):
                    tries, waiting_tick, notified = 0, None, False
                    self.info_set('状态', '运行中')
                if now >= quiet_until:
                    key_score, key_point = story.option_key(frame) if in_story else (0., None)
                    if key_score >= story.OPTION_SCORE:
                        # 需要选的选项：两种模式都按 F 选当前项，大世界（无剧情按钮）不按。
                        target = ('option', key_point)
                    elif mode == AUTO:
                        # 剧情按钮不在时，同一位置可能是别的圆形按钮，不看也不点。
                        state, point = story.auto_button(frame) if in_story else (None, None)
                        target = ('auto', point) if state == 'off' else None
                    else:
                        score, point = story.skip_button(frame)
                        if score >= story.SKIP_SCORE:
                            target = ('skip', point)
                        else:  # 确认框只读两小块文字，约 40ms，每帧都看
                            point = story.summary_skip(frame, self)
                            target = ('confirm', point) if point else None
                if target is not None and target[0] in ('skip', 'auto') and waiting_tick is not None:
                    if last_input_tick() == waiting_tick:
                        pending = None
                        self.sleep(.1)
                        continue
                    # 玩家碰过鼠标或键盘：重新开始点。
                    waiting_tick, tries = None, 0
                    self.info_set('状态', '检测到操作，继续点击')
                same = (target is not None and pending is not None and pending[0] == target[0]
                        and max(abs(pending[1][0] - target[1][0]), abs(pending[1][1] - target[1][1])) <= 4)
                if not same:
                    pending = target
                    self.sleep(.03)
                    continue
                action, point = target
                if action == 'option':
                    try:
                        native.activity_keys(('f',), .06, guard)
                    except RuntimeError as error:
                        if '手动按键' not in str(error):
                            raise
                        # 玩家正在按键：这次不按，下一帧重新判断。
                        pending = None
                        continue
                else:
                    try:
                        native.click_client('story_' + action, point, guard)
                    except RuntimeError as error:
                        if '归位光标' not in str(error):
                            raise
                        # 剧情里游戏会自己移动光标（鼠标没被玩家碰过时），这次不点，继续等。
                        pending = None
                        self.info_set('状态', NUDGE)
                        continue
                pending = None
                # 点完给游戏一点时间换画面，避免对同一个按钮连点。
                quiet_until = monotonic() + {'skip': .35, 'confirm': .5, 'auto': 2, 'option': .8}[action]
                if action == 'auto':
                    self.info_set('状态', '已打开自动播放')
                elif action == 'skip':
                    skips += 1
                    self.info_set('跳过次数', skips)
                if action in ('skip', 'auto'):
                    tries += 1
                    if tries >= NUDGE_AFTER:
                        waiting_tick = last_input_tick()
                        self.info_set('状态', NUDGE)
                        if not notified:
                            notified = True
                            self.notification('剧情里游戏没响应模拟点击，碰一下鼠标就会继续跳过。', tray=True)
            except WindowTemporarilyBlocked as blocked:
                if lost_after:
                    raise
                pending = None
                self.info_set('状态', f'等待游戏窗口回到前台：{blocked}')
                self.sleep(1)
