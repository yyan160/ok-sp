"""月卡弹窗：启动时认出、领取、继续。合成测试，不连接游戏。

真实的部分：弹窗识别规则、启动流程、子会话标题进入、取帧检查。替身：文字识别结果、起始页识别、窗口和键鼠。
"""
import sys
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import patch

import numpy as np

from src import launcher, monthly_card, title_readonly
from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.modules.reward_ui import CLOSE, OVERLAY, Snapshot, Target
from src.daily_flow.window_retry import INTERRUPTIONS, blocked
from src.monthly_card import CLAIM, CLAIMED, STUCK, MonthlyCard
from tests.child_title_fakes import HAS_OK, PROMPT_POINT, SCENES, Task, TitleCase

if HAS_OK:
    from ok.task.exceptions import TaskDisabledException

CARD, BLANK = (960, 850), (960, 910)  # 「点击领取」；领完那一页和「已获得」页的空白处
# 两小块里认出的文字：(卡面上方, 卡面下方)
WORDS = {'card': ('剩余天数:23', '点击领取'), 'last day': ('剩余天数:0', '点击领取'),
         'claimed': ('剩余天数:23', '点击空白区域关闭'), 'other hint': ('剩余天数:23', '点击空白处继续'),
         'no days': ('', '点击空白区域关闭'),
         'fading in': ('', '点击领取'), 'no button': ('剩余天数:23', ''), 'no number': ('剩余天数:', '点击领取'),
         'other days': ('活动剩余3天', '点击领取'), 'other button': ('剩余天数:23', '全部领取')}
# 整张画面认出的文字，位置取自真实弹窗：(文字, 左, 上, 宽, 高, 把握)
BOXES = (('剩余天数：23', 874, 278, 220, 49, .98), ('点击领取', 911, 832, 96, 33, .97), ('主线', 120, 300, 60, 30, .8))
CLAIMED_BOXES = BOXES[0], ('90', 946, 572, 28, 26, .95), ('点击空白区域关闭', 872, 835, 176, 29, .98)
POPUPS = 'card', 'last day', 'claimed'


def region_words(scene):
    """替代小块识别。用普通函数，不留下每张画面。"""
    return lambda frame, task, *area: WORDS.get(scene(), ('', ''))[area == monthly_card.BUTTON]


def read_pc(scene):
    return lambda *args: Snapshot(OVERLAY, (Target(CLOSE, BLANK),)) if scene() == 'obtained' else Snapshot()


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class RecognitionTest(unittest.TestCase):
    def target(self, scene, sent=False, boxes=None):
        card = MonthlyCard(NS(executor=NS(feature_set=None)))
        if sent:
            card.sent = {CLAIM: (1, 0.)}
        with patch.object(monthly_card, 'read_region_words', region_words(lambda: scene)), \
                patch('src.daily_flow.modules.pc_ui.read_pc', read_pc(lambda: scene)):
            return card.target(None, boxes)

    def test_both_texts_are_needed(self):
        self.assertEqual({scene for scene in WORDS if self.target(scene)}, set(POPUPS))
        self.assertEqual(self.target('card'), ('领取月卡', CARD))
        self.assertEqual(self.target('claimed'), ('关闭月卡弹窗', BLANK))

    def test_full_screen_text_counts_only_in_place(self):
        def boxes(dx=0, dy=0, words=BOXES):
            return [NS(name=name, x=x+dx, y=y+dy, width=w, height=h) for name, x, y, w, h, _ in words]
        self.assertEqual(self.target('', boxes=boxes()), CLAIM)
        self.assertEqual(self.target('', boxes=boxes(words=CLAIMED_BOXES)), CLAIMED)
        for shift in ((200, 0), (-200, 0), (0, 60), (0, -60)):
            self.assertIsNone(self.target('', boxes=boxes(*shift)))
        self.assertIsNone(self.target('', boxes=boxes()[:1]))
        self.assertIsNone(self.target('', boxes=()))

    def test_obtained_page_is_closed_only_after_our_own_click(self):
        self.assertIsNone(self.target('obtained'))
        self.assertEqual(self.target('obtained', sent=True), ('关闭「已获得」', BLANK))

    def test_failed_reading_is_not_a_popup_but_a_stop_goes_through(self):
        def failing(error):
            def read(*args):
                raise error
            return patch.object(monthly_card, 'read_region_words', read)
        with failing(OSError('ocr')):
            self.assertIsNone(MonthlyCard(None).target(None))
        with failing(TaskDisabledException()), self.assertRaises(TaskDisabledException):
            MonthlyCard(None).target(None)

    def test_stop_text_is_classified(self):
        cause = known_cause(STUCK)
        self.assertEqual((cause.kind, cause.reason), (Kind.TIMEOUT, '点击领取月卡后，未确认返回大世界或主菜单'))
        self.assertIn('回到大世界', cause.action)


class Start:
    """enter_game 的替身。画面按顺序出现，时间由等待推进。

    stages 的每一项是 (画面, 张数)；张数为 None 时停留到点击，最后一项一直重复。deaf 是 deaf_on 那一页上点了没有反应的次数。"""

    def __init__(self, *stages, running=False, deaf=0, deaf_on='card'):
        self.stages, self.running, self.deaf, self.deaf_on = list(stages), running, deaf, deaf_on
        self.now, self.scene, self.clicks, self.logs = 0., None, [], []
        self.faults = []  # 接下来几次点击在按下前抛出的异常
        self.window = NS(visible_monitors=[])
        self.driver = NS(size=(1920, 1080), hwnd_window=self.window, check=lambda: None, click_client=self.click,
                         send_reward_esc=lambda guard: self.click('esc', 'Esc', guard))
        self.task = NS(executor=NS(_last_frame_time=0, feature_set=None), next_frame=self.next_frame,
                       sleep=self.sleep, log_info=self.logs.append)

    def sleep(self, seconds):
        self.now += seconds

    def next_frame(self):
        self.scene, count = self.stages[0]
        if count and len(self.stages) > 1:
            self.stages[0] = self.scene, count - 1
            if count == 1:
                self.stages.pop(0)
        self.task.executor._last_frame_time += 1
        return np.zeros((1080, 1920, 3), np.uint8)

    def click(self, action, point, guard):
        guard()
        if self.faults:
            raise self.faults.pop(0)()
        self.clicks.append((self.scene, point, self.now))
        if self.scene == self.deaf_on and self.deaf:
            self.deaf -= 1
        elif len(self.stages) > 1:
            self.stages.pop(0)

    def run(self):
        """返回启动失败的说明；正常进入时为 None。"""
        live = ModuleType('src.estate_live')
        live.window_ready = lambda: None
        clock = NS(monotonic=lambda: self.now, time=lambda: self.now+5000)  # 游戏早就启动了
        INTERRUPTIONS.clear()
        with patch.dict(sys.modules, {'src.estate_live': live}), \
                patch.object(launcher, 'time', clock), patch.object(monthly_card, 'time', clock), \
                patch.object(title_readonly, 'title_entry_snapshot', lambda frame, task: self.scene == 'title'), \
                patch.object(title_readonly, 'task_start_page', lambda frame, task: 'home' if self.scene == 'home' else None), \
                patch.object(monthly_card, 'read_region_words', region_words(lambda: self.scene)), \
                patch('src.daily_flow.modules.pc_ui.read_pc', read_pc(lambda: self.scene)):
            try:
                launcher.enter_game(NS(foreground_input=lambda: self.driver), self.task, already_running=self.running)
            except RuntimeError as error:
                return str(error)
            finally:
                INTERRUPTIONS.clear()

    def points(self):
        return [(scene, point) for scene, point, _ in self.clicks]


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class HostStartTest(unittest.TestCase):
    """本机启动：标题 → 加载 → 月卡弹窗 → 大世界。"""
    TITLE = ('title', title_readonly.TITLE_ENTRY_CENTER)

    def test_claims_and_goes_on_whatever_follows(self):
        """点了以后停在「点击空白区域关闭」（实机录像）；也可能先出「已获得」，或直接回到大世界。"""
        for after, clicks in (([('loading', 1), ('claimed', None), ('home', 9)], [('claimed', BLANK)]),
                              ([('home', 9)], []), ([('loading', 2), ('obtained', None), ('home', 9)], [('obtained', BLANK)])):
            with self.subTest(after=after[0][0]):
                start = Start(('title', None), ('loading', 5), ('fading in', 1), ('card', None), *after)
                self.assertIsNone(start.run())
                self.assertEqual(start.points(), [self.TITLE, ('card', CARD), *clicks])
                self.assertIn('领取月卡', start.logs)

    def test_popup_already_up_when_the_game_is_running(self):
        for scene, point in (('card', CARD), ('claimed', BLANK)):  # 上次领完没有关掉，重新启动时也接着关
            start = Start((scene, None), ('home', 9), running=True)
            self.assertIsNone(start.run())
            self.assertEqual((start.points(), start.scene), ([(scene, point)], 'home'))
        for scene in ('home', 'loading'):  # 没有弹窗时和原来一样，立刻放行
            start = Start((scene, None), running=True)
            self.assertIsNone(start.run())
            self.assertEqual((start.points(), start.now), ([], 0))

    def test_popup_that_ignores_clicks_is_closed_with_esc(self):
        """点「点击领取」、两页按 Esc 关掉都有实机录像。"""
        tries = [('card', CARD), ('card', 'Esc')]
        for scene in ('home', 'card', 'obtained', 'title'):
            with self.subTest(scene=scene):
                end = None if scene == 'home' else STUCK
                start = Start(('title', None), ('card', None), (scene, None), deaf=1)
                self.assertEqual(start.run(), end)
                self.assertEqual(start.points(), [self.TITLE, *tries])
                times = [now for scene, _, now in start.clicks if scene == 'card']
                self.assertTrue(all(5 <= later - now <= 7 for now, later in zip(times, times[1:])), times)
                self.assertIn('月卡弹窗还在，已按 Esc', start.logs)

    def test_page_after_the_claim_is_closed_once_then_with_esc(self):
        start = Start(('card', None), ('claimed', None), ('home', 9), deaf=1, deaf_on='claimed')
        self.assertIsNone(start.run())
        self.assertEqual(start.points(), [('card', CARD), ('claimed', BLANK), ('claimed', 'Esc')])
        start = Start(('claimed', None), deaf=9, deaf_on='claimed')  # Esc 也关不掉：不再输入，说明没有回到大世界
        self.assertEqual(start.run(), STUCK)
        self.assertEqual(start.points(), [('claimed', BLANK), ('claimed', 'Esc')])

    def test_different_days_after_claim_do_not_send_esc(self):
        start = Start(('card', None), ('last day', None))
        self.assertIn('未确认大世界或主菜单', start.run())
        self.assertEqual(start.points(), [('card', CARD)])

    def test_title_after_claim_is_not_clicked(self):
        start = Start(('card', None), ('title', None))
        self.assertIn('未确认大世界或主菜单', start.run())
        self.assertEqual(start.points(), [('card', CARD)])

    def test_unknown_pictures_are_never_clicked(self):
        for scene in ('unknown', *(name for name in WORDS if name not in POPUPS), 'obtained'):
            with self.subTest(scene=scene):  # 「已获得」不是自己点出来的，也不关
                start = Start(('title', None), (scene, None))
                self.assertIn('未确认大世界或主菜单', start.run())
                self.assertEqual(start.points(), [self.TITLE])
        start = Start(('title', None), ('card', None), ('unknown', None))
        self.assertIn('未确认大世界或主菜单', start.run())
        self.assertEqual(start.points(), [self.TITLE, ('card', CARD)])

    def test_popup_seen_once_or_gone_before_the_press_is_not_clicked(self):
        for frames in (1, 2):  # 第三张是按下前再认的那一张
            with self.subTest(frames=frames):
                start = Start(('title', None), ('card', frames), ('home', 9))
                self.assertIsNone(start.run())
                self.assertEqual(start.points(), [self.TITLE])

    def test_changed_before_press_can_claim_when_popup_returns(self):
        for changed in ('loading', 'last day'):
            with self.subTest(changed=changed):
                start = Start(('card', 2), (changed, 1), ('card', None), ('home', 9))
                self.assertIsNone(start.run())
                self.assertEqual(start.points(), [('card', CARD)])

    def test_late_popup_gets_time_of_its_own(self):
        """加载很慢、快到时限才出现弹窗：领取以后仍有时间回到大世界。"""
        start = Start(('title', None), ('loading', 110), ('card', None), ('loading', 20), ('home', 9))
        self.assertIsNone(start.run())
        self.assertGreater(start.now, title_readonly.TITLE_LOAD_TIMEOUT)

    def test_lost_focus_before_the_press_is_not_counted(self):
        start = Start(('card', None), ('home', 9), running=True)
        start.faults = [lambda: blocked('所选窗口不在前台，已停止输入。')] * 4
        self.assertIsNone(start.run())
        self.assertEqual((start.points(), start.logs.count('领取月卡')), ([('card', CARD)], 1))
        start = Start(('card', None), ('home', 9), running=True)
        start.faults = [lambda: RuntimeError('按下 F10，停止本次前台操作。')]
        self.assertIn('F10', start.run())
        self.assertEqual((start.points(), start.window.visible_monitors), ([], []))


@unittest.skipUnless(HAS_OK, '需要 ok-script')
class ChildSessionTest(TitleCase):
    """子会话：标题进入以后，或游戏已经在大世界时出现的弹窗。"""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(SCENES, card=BOXES, claimed=CLAIMED_BOXES,
                                     obtained=(('点击空白处关闭', 860, 960, 200, 30),)))
        self.enterContext(patch.object(monthly_card, 'time', NS(monotonic=lambda: self.now)))
        self.enterContext(patch.object(monthly_card, 'read_region_words', region_words(lambda: self.task.scene)))
        self.enterContext(patch('src.daily_flow.modules.pc_ui.read_pc', read_pc(lambda: self.task.scene)))
        self.task = Task(self)

    def begin(self):
        self.task = Task(self)
        self.launch(self.task)
        self.assert_clean()
        return self.game.clicks

    def stop(self, pattern):
        self.task = Task(self)
        return self.refuse(pattern, self.task)

    def test_claims_after_the_title_and_waits_for_the_world(self):
        for after, clicks in (([['loading', 'home']], []), ([['claimed'], ['home']], [BLANK]), ([['obtained'], ['home']], [BLANK])):
            with self.subTest(after=after):
                self.play('prompt').after = [['loading'] * 5 + ['card'], *after]
                self.assertEqual(self.begin(), [PROMPT_POINT, CARD, *clicks])
                self.assertEqual((self.task.runs, self.task.scene), (1, 'home'))

    def test_claims_when_the_process_is_already_known(self):
        """游戏一直开着，过了每日刷新：这个进程早就确认过，也要先看弹窗。"""
        self.play('prompt').after = [['home']]
        self.begin()
        self.game.show('card')
        self.game.after = [['home']]
        self.assertEqual(self.begin(), [PROMPT_POINT, CARD])
        self.play('card').after = [['loading', 'home']]  # 玩家自己进的游戏，没有出现过标题
        self.assertEqual(self.begin(), [CARD])

    def test_popup_that_ignores_clicks_is_closed_with_esc(self):
        self.play('card')
        task = self.stop('点击领取月卡后，未确认返回大世界或主菜单')
        self.assertEqual((self.game.clicks, self.game.names().count('key_down')), ([CARD], 1))
        self.assertIn('未确认返回大世界或主菜单', task.info['结果'])
        call = self.play('card').call

        def closed_by_esc(cmd, **kwargs):
            if cmd == 'key_down':
                self.game.show('home')
            return call(cmd, **kwargs)
        self.game.call = closed_by_esc
        self.assertEqual(self.begin(), [CARD])
        self.assertEqual(self.game.names().count('key_down'), 1)
        self.assertEqual(self.task.scene, 'home')

    def test_no_more_input_after_esc(self):
        for scene in ('obtained', 'prompt'):
            with self.subTest(scene=scene):
                call = self.play('card').call

                def changed(cmd, **kwargs):
                    if cmd == 'key_down':
                        self.game.show(scene)
                    return call(cmd, **kwargs)
                self.game.call = changed
                self.stop('未确认返回大世界或主菜单')
                self.assertEqual(self.game.clicks, [CARD])
                self.assertEqual(self.game.names().count('key_down'), 1)

    def test_changed_before_press_can_claim_when_popup_returns(self):
        self.play('card', 'card', 'card', 'loading', 'card').after = [['home']]
        self.assertEqual(self.begin(), [CARD])

    def test_unknown_page_after_the_claim_is_not_clicked(self):
        for scene in ('loading', 'prompt'):
            with self.subTest(scene=scene):
                self.play('card').after = [[scene]]
                self.stop('月卡弹窗已经点过')
                self.assertEqual(self.game.clicks, [CARD])

    def test_popup_gone_before_the_press_or_f10(self):
        self.play('card', 'card', 'card', 'home')
        self.assertEqual(self.begin(), [])
        self.play('card')
        self.on_sleep = self.keys.tap
        self.stop('F10')
        self.assertEqual(self.game.clicks, [])


if __name__ == '__main__':
    unittest.main()
