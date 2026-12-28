"""#61 红藤：手动选中已解锁的阿芙后从角色页进入挑战、在关卡页开始首局；短暂识别缺失有界复核。

卡上四种模拟场景（模板分数 .82、按钮中心偏 2 px、规则漏减号或进度 0 读成 O、关卡页规则暂时漏读）
先在单帧 Player.step 上复现，再用真实 Player、FrameGate 和 run_activity 的点击前复核跑完整入口。
全部为合成输入，不代表实机画面。
"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow import activities
from src.daily_flow.activities import run_activity
from src.daily_flow.modules import vine, vine_roles
from src.daily_flow.window_retry import WindowTemporarilyBlocked

# 对照旧版源码时常量不存在，取同值以便断言失败而不是导入失败。
VINE_ENTRY_RECHECKS = getattr(activities, 'VINE_ENTRY_RECHECKS', 12)

RULES = {
    1: '开局时，额外获得10则秘密线索',
    2: '可收买知情者的数量上限+1，每回合出牌次数-1',
    3: '开局时，牌组中没有人物传闻',
    4: '回合结束时，根据剩余出牌与弃牌次数，获得对应数量的秘密线索；不再获得额外线索',
    5: '手牌上限+2，可收买知情者的数量上限-1',
    6: '开局时，牌组中有26张月亮牌和26张羽毛牌',
}
STATUS_BOX = (1500, 972, 1840, 1016)
ROOM_BOX = (1464, 255, 1565, 285)
BUTTON = (1680, 940)


def carousel(role=2, status=None, button=BUTTON, score=1.0, rules=None):
    total = vine_roles.ROLES[role][1]
    marks = {'vine_title': (158, 63)}
    if button is not None:
        marks['vine_challenge'] = (button, score)
    if role == 1:
        marks['vine_rose'] = (360, 390)
    texts = {vine.CAROUSEL_RULE_BOX: RULES[role] if rules is None else rules,
             STATUS_BOX: f'已通关 0/{total}' if status is None else status}
    return dict(marks=marks, texts=texts)


def stage(role=2, *, resume=False, rules_anchor=True, room=True, rules=None):
    marks = {'vine_stage_title': (154, 64)}
    if role == 1:
        marks['vine_stage_rose'] = (585, 870)
        if rules_anchor:
            marks['vine_stage_rules'] = (1512, 194)
    elif rules_anchor:
        marks['vine_stage_rules'] = ((1506, 270), .94)
    if resume:
        marks.update({'vine_stage_progress': (1645, 920), 'vine_stage_finish': (1557, 988),
                      'vine_stage_resume': (1777, 988)})
    else:
        marks['vine_stage_begin'] = (1668, 988)
    texts = {vine.STAGE_RULE_BOX: RULES[role] if rules is None else rules}
    if room:
        texts[ROOM_BOX] = '房间效果'
    return dict(marks=marks, texts=texts)


NOTICE = dict(marks={'vine_notice': (960, 410)}, texts={})


def hit_from(marks):
    def hit(key, *args, threshold=.90):
        val = marks.get(key)
        if val is None:
            return None
        point, score = (val if isinstance(val, tuple) and len(val) == 2 and isinstance(val[0], tuple)
                        else (val, 1.0))
        return point if score >= threshold else None
    return hit


class _Step(unittest.TestCase):
    def setUp(self):
        self.frame = np.full((1080, 1920, 3), 220, dtype=np.uint8)
        self.task = NS(ocr=Mock(return_value=[]))

    def read(self, screen, player=None):
        player = player or vine.Player()
        with patch.object(vine, '_text', side_effect=lambda f, t, box: screen['texts'].get(box, '')):
            return player.step(self.frame, self.task, hit_from(screen['marks']))


class CardScenarioTests(_Step):
    """卡上表格的四种模拟场景，单帧读取。"""

    def test_baseline_afu_zero_of_three_bright_button(self):
        state = self.read(carousel())
        self.assertEqual((state['page'], state['label'], state['click']), ('challenge', '挑战阿芙', BUTTON))
        self.assertEqual((state['chapter'], state['chapter_progress']), ((2, 3), (0, 3)))

    def test_challenge_template_082_is_button_unconfirmed_not_locked(self):
        state = self.read(carousel(score=.82))
        self.assertEqual(state['page'], 'unknown')
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '按钮')
        self.assertEqual(state.get('where'), 'challenge')
        self.assertNotIn('尚未解锁', str(state))
        self.assertIsNot(state.get('role_unlocked'), False)

    def test_two_pixel_offset_enters_once_the_same_unique_hit_is_stable(self):
        for y in (942, 943, 937):
            with self.subTest(y=y):
                player = vine.Player()
                first = self.read(carousel(button=(1680, y), score=.95), player)
                # 首帧可能仍在动画中：不点，说明按钮未确认
                self.assertNotIn('click', first)
                self.assertEqual(first.get('unconfirmed'), '按钮')
                state = self.read(carousel(button=(1680, y), score=.95), player)
                self.assertEqual((state['page'], state.get('click')), ('challenge', (1680, y)))
                self.assertEqual(state.get('label'), '挑战阿芙')

    def test_moving_offset_is_never_accepted(self):
        player = vine.Player()
        for y in (943, 942, 943, 944, 936):
            self.assertNotIn('click', self.read(carousel(button=(1680, y)), player))
        # 中间读到其他页面后，旧的命中点不再作为停稳证据
        player = vine.Player()
        self.read(carousel(button=(1680, 942)), player)
        self.read(NOTICE, player)
        self.assertNotIn('click', self.read(carousel(button=(1680, 942)), player))

    def test_far_offset_or_dim_button_stays_unconfirmed_without_click(self):
        for point in ((1680, 950), (1680, 930), (1720, 940)):
            with self.subTest(point=point):
                state = self.read(carousel(button=point))
                self.assertNotIn('click', state)
                self.assertEqual(state.get('unconfirmed'), '按钮')
        self.frame[916:965, 1521:1828] = 45
        state = self.read(carousel())
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '按钮')
        self.assertNotIn('尚未解锁', str(state))

    def test_rules_missing_minus_or_dash_variants_still_identify_afu(self):
        for rules in ('可收买知情者的数量上限+1，每回合出牌次数1',
                      '可收买知情者的数量上限+1，每回合出牌次数一1',
                      '可收买知情者的数量上限+1，每回合出牌次数–1',
                      '可收买知情者的数量上限+1，每回合出牌次数—1'):
            with self.subTest(rules=rules):
                state = self.read(carousel(rules=rules))
                self.assertEqual((state['page'], state.get('chapter'), state.get('label')),
                                 ('challenge', (2, 3), '挑战阿芙'))

    def test_minus_tolerance_does_not_merge_roles(self):
        self.assertIsNone(vine_roles.role_from_rules('每回合出牌次数+1'))
        self.assertIsNone(vine_roles.role_from_rules('每回合出牌次数11'))
        self.assertEqual(vine_roles.role_from_rules('手牌上限+2，可收买知情者的数量上限1'), 5)
        self.assertEqual(vine_roles.role_from_rules('可收买知情者的数量上限1，每回合出牌次数1'), 2)
        # 两个角色的规则同时出现仍不唯一
        self.assertIsNone(vine_roles.role_from_rules(RULES[2] + RULES[3]))

    def test_progress_zero_read_as_letter_o(self):
        for status in ('已通关O/3', '已通关 o/3', '已通关〇/3'):
            with self.subTest(status=status):
                state = self.read(carousel(status=status))
                self.assertEqual((state['page'], state.get('chapter_progress')), ('challenge', (0, 3)))
        # 分母仍须等于该角色的关卡总数
        state = self.read(carousel(status='已通关O/8'))
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '进度')

    def test_stage_rules_briefly_unread_is_role_unconfirmed_then_recovers(self):
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(2, 3)))
        for screen in (stage(rules_anchor=False, room=False), stage(rules='')):
            with self.subTest(screen=screen['texts']):
                state = self.read(screen, player)
                self.assertNotIn('click', state)
                self.assertEqual(state.get('unconfirmed'), '角色')
                self.assertEqual(state.get('where'), 'stage')
        state = self.read(stage(), player)
        self.assertEqual((state['page'], state['label'], state['click']), ('stage', '开始竞秘', (1668, 988)))


class StepSafetyTests(_Step):
    """明确锁定、角色冲突、旧局归属不明：单帧即停止，不点。"""

    def test_explicit_lock_hint_stops_even_when_button_missing_or_082(self):
        for kwargs in (dict(), dict(score=.82), dict(button=None)):
            with self.subTest(**kwargs):
                state = self.read(carousel(status='知名度8级且通关红蔷薇难度Ⅴ', **kwargs))
                self.assertEqual(state['page'], 'stuck')
                self.assertNotIn('click', state)
                self.assertIn('尚未解锁', state['label'])

    def test_rose_art_with_other_rules_is_role_conflict(self):
        screen = carousel()
        screen['marks']['vine_rose'] = (360, 390)
        state = self.read(screen)
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '角色')

    def test_unreadable_rules_is_role_unconfirmed(self):
        state = self.read(carousel(rules=''))
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '角色')

    def test_title_alone_without_button_or_rules_keeps_plain_unknown(self):
        state = self.read(dict(marks={'vine_title': (158, 63)}, texts={}))
        self.assertEqual(state, {'page': 'unknown'})

    def test_stage_reads_complete_rule_lines(self):
        def read_lines(frame, task, box):
            if box[:3] != (455, 900, 817):
                return ''
            # 边沁第三行在 965～990，旧框只读到 978。按相同行距再留一行。
            return ''.join(line for line, bottom in zip(lines, (933, 961, 990, 1018)) if bottom <= box[3])

        with patch.object(vine, '_text', new=read_lines):
            for role, rule in RULES.items():
                lines = (rule[:14], rule[14:28], rule[28:]) if role == 4 else (rule[:10], rule[10:])
                with self.subTest(role=role):
                    state = vine.Player().step(self.frame, self.task, hit_from(stage(role)['marks']))
                    self.assertEqual((state['page'], state.get('label'), state.get('click')),
                                     ('stage', '开始竞秘', (1668, 988)))
                    if role != 1:
                        self.assertEqual(state['chapter'], (role, 3))

            lines = ('回合结束时，', '根据剩余出牌与弃牌次数，', '获得对应数量的秘密线索；', '不再获得额外线索')
            state = vine.Player().step(self.frame, self.task, hit_from(stage(4)['marks']))
            self.assertEqual(state.get('chapter'), (4, 3))

    def test_stage_rejects_cut_or_misread_third_line(self):
        for rule in (RULES[4][:28], RULES[4].replace('不再', '不更')):
            state = self.read(stage(4, rules=rule))
            self.assertEqual(state.get('unconfirmed'), '角色')
            self.assertNotIn('click', state)

    def test_stage_started_directly_with_unread_rules_does_not_blame_rose_art(self):
        state = self.read(stage(rules=''))
        self.assertEqual(state.get('unconfirmed'), '角色')
        self.assertEqual(state.get('detail'), '关卡页角色规则未读出')
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(2, 3)))
        state = self.read(stage(rules=RULES[3]), player)
        self.assertNotIn('click', state)
        self.assertEqual(state.get('detail'), '关卡页角色规则与已确认角色不一致')

    def test_stage_rules_naming_another_role_block_the_rose_fallback(self):
        # #138：已确认红蔷薇，立绘也命中，但规则明确是其他角色：先报冲突，不走立绘兜底点击。
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(1, 8)))
        for role in range(2, 7):
            for resume in (False, True):
                with self.subTest(role=role, resume=resume):
                    player._expect_resume = False
                    state = self.read(stage(1, resume=resume, rules=RULES[role]), player)
                    self.assertNotIn('click', state)
                    self.assertEqual((state.get('unconfirmed'), state.get('detail')),
                                     ('角色', '关卡页角色规则与已确认角色不一致'))
        # 规则没读出时不算冲突，仍可凭立绘继续；规则就是红蔷薇时照常。
        for rules in ('', RULES[1]):
            with self.subTest(rules=rules):
                self.assertEqual(self.read(stage(1, rules=rules), player).get('label'), '开始竞秘')

    def test_stage_resume_without_progress_bar_is_progress_unconfirmed(self):
        player = vine.Player()
        player.after_click(dict(page='challenge', chapter=(2, 3), resuming=True))
        screen = stage(resume=True)
        del screen['marks']['vine_stage_progress']
        state = self.read(screen, player)
        self.assertNotIn('click', state)
        self.assertEqual(state.get('unconfirmed'), '进度')

    def test_stable_offset_checks_brightness_where_the_button_actually_is(self):
        # 只有偏移后的按钮区域亮起：亮度区须随命中点平移，否则会把停稳的偏移按钮当成未亮起
        self.frame[:] = 30
        self.frame[918:967, 1521:1751] = 220
        player = vine.Player()
        self.read(carousel(button=(1680, 942)), player)
        state = self.read(carousel(button=(1680, 942)), player)
        self.assertEqual((state['page'], state.get('click')), ('challenge', (1680, 942)))
        # 同样的亮区对原位置的命中不够亮，不点
        state = self.read(carousel(button=(1680, 940)), vine.Player())
        self.assertEqual(state.get('unconfirmed'), '按钮')

    def test_owner_unknown_and_mismatch_stop_without_button(self):
        player = vine.Player()
        player.ongoing_owner = 1
        state = self.read(carousel(status='进行中：难度 I 4/9', score=.82), player)
        self.assertEqual(state['page'], 'stuck')
        self.assertIn('不一致', state['label'])
        self.assertNotIn('尚未解锁', state['label'])
        self.assertEqual(vine_roles.assess_carousel(2, '进行中：难度 I 4/9', unlocked=True)['action'],
                         'owner_unknown')


class _Flow(unittest.TestCase):
    """真实 Player + FrameGate + run_activity；画面由脚本按点击切换。"""

    def setUp(self):
        self.window = NS(hwnd=7)
        self.executor = NS(method=NS(hwnd_window=self.window), feature_set=Mock(), _last_frame_time=0)
        self.native = NS(hwnd_window=self.window, target=7, size=(1920, 1080), point=None,
                         check=Mock(), click_client=Mock(side_effect=self.click))
        self.settings = {'领取次数': 0, '当前关为末关': False, '通关后进入下一关': True,
                         '末关额外次数': 0, '总超时（秒）': 90, vine_roles.AUTO_ROLE_OPTION: False}
        self.clock = 0.0
        self.task = NS(executor=self.executor, next_frame=self.capture, config=self.settings,
                       ocr=Mock(return_value=[]), sleep=Mock(side_effect=self.wait), info_set=Mock())
        self.journal = NS(assert_clear=Mock(), begin=Mock(), has_pending=Mock(return_value=False))
        self.inputs = []
        self.reads = 0
        self.players = []

    def wait(self, seconds):
        self.clock += seconds

    def now(self):
        self.clock += .01
        return self.clock

    def script(self, *phases):
        """phases: [(画面列表, 进入下一阶段的点击键)]；同一阶段内每次读帧取下一张，末张保持。"""
        self.phases = list(phases)
        self.phase = 0
        self.pos = 0
        self.current = None

    def capture(self):
        self.executor._last_frame_time += 1
        self.reads += 1
        screens = self.phases[self.phase][0]
        self.current = screens[min(self.pos, len(screens)-1)]
        self.pos += 1
        frame = np.full((1080, 1920, 3), 220, np.uint8)
        paint = self.current.get('paint')
        if paint is not None:
            frame = paint(frame)
        return frame

    def click(self, key, point, guard):
        guard()
        self.native.point = point
        guard()
        self.inputs.append((key, point))
        self.native.point = None
        if self.phase + 1 < len(self.phases) and key == self.phases[self.phase][1]:
            self.phase += 1
            self.pos = 0

    def run_flow(self, patches=()):
        def unique_hit(frame, features, spec, threshold=.92):
            return hit_from(self.current['marks'])(spec.name[len('sp_auto_'):], threshold=threshold)

        def make_player():
            player = vine.Player()
            self.players.append(player)
            return player

        with acquire_window_lease() as lease, \
                patch('src.daily_flow.activities.unique_hit', side_effect=unique_hit), \
                patch('src.daily_flow.activities.monotonic', side_effect=self.now), \
                patch.object(vine, '_text', side_effect=lambda f, t, box: self.current['texts'].get(box, '')):
            for p in patches:
                p.start()
            try:
                return run_activity(self.task, self.native, lease, self.journal, 'vine', make_player, ())
            finally:
                for p in patches:
                    p.stop()

    def run_flow_or_stop(self, patches=()):
        """把点击前复核抛出的停止也当作结果返回（旧版在复核帧缺证据时直接抛出）。"""
        try:
            return self.run_flow(patches)
        except RuntimeError as error:
            return str(error)

    def keys(self):
        return [k for k, _ in self.inputs]


class ManualAfuStartFlowTests(_Flow):
    def test_manual_afu_enters_challenge_then_begins_first_game_without_auto_switch(self):
        self.script(([carousel()], 'activity_challenge'), ([stage()], 'activity_stage'), ([NOTICE], None))
        result = self.run_flow()
        self.assertEqual(self.inputs, [('activity_challenge', BUTTON), ('activity_stage', (1668, 988))])
        self.assertIn('确认提示', result)
        self.assertEqual(self.players[-1].chapter, (2, 3))

    def test_card_scenarios_recover_after_fresh_frames_and_click_once_each(self):
        flaky = [carousel(score=.82), carousel(rules='可收买知情者的数量上限+1，每回合出牌次数'),
                 carousel(status='已通关?/3'), carousel(button=(1680, 942), score=.95),
                 carousel(status='已通关O/3', button=(1680, 942), score=.95)]
        stage_flaky = [stage(rules_anchor=False, room=False), stage(rules=''), stage()]
        self.script((flaky, 'activity_challenge'), (stage_flaky, 'activity_stage'), ([NOTICE], None))
        result = self.run_flow()
        self.assertEqual(self.inputs, [('activity_challenge', (1680, 942)), ('activity_stage', (1668, 988))])
        self.assertIn('确认提示', result)
        notes = ' '.join(str(c.args) for c in self.task.info_set.call_args_list)
        self.assertIn('按钮未确认', notes)
        self.assertIn('角色未确认', notes)
        self.assertIn('进度未确认', notes)

    def test_misses_counted_per_entry_step_not_carried_over_after_a_click(self):
        n = VINE_ENTRY_RECHECKS - 1
        self.script(([carousel(score=.82)]*n + [carousel()], 'activity_challenge'),
                    ([stage(rules='')]*n + [stage()], 'activity_stage'), ([NOTICE], None))
        self.run_flow()
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_persistent_gaps_stop_naming_role_progress_or_button(self):
        cases = (('按钮', [carousel(score=.82)], None),
                 ('进度', [carousel(status='已通关?/3')], None),
                 ('角色', [carousel(rules='')], None),
                 ('角色', [stage(rules_anchor=False, room=False)], 'stage'),
                 ('角色', [stage(rules_anchor=False, room=False)], 'direct'),
                 ('按钮', [carousel(button=(1680, 950))], None))
        for item, screens, where in cases:
            with self.subTest(item=item, where=where):
                self.setUp()
                if where == 'stage':
                    self.script(([carousel()], 'activity_challenge'), (screens, None))
                else:
                    self.script((screens, None))
                result = self.run_flow()
                self.assertIn(f'{item}未确认', result)
                self.assertIn('未点击', result)
                self.assertNotIn('尚未解锁', result)
                self.assertEqual(self.keys(), ['activity_challenge'] if where == 'stage' else [])
                # 有界：尚未点击时读帧次数只比复核上限多出少量帧；自己点击后到达的页面
                # 按原 18 秒等待（每 0.3 秒一张），不提前停止。
                self.assertLessEqual(self.reads, 18 / .3 + 8 if where == 'stage' else VINE_ENTRY_RECHECKS + 6)

    def test_page_leaving_after_its_own_click_keeps_the_original_wait(self):
        # 点「开始竞秘」后关卡页淡出、按钮先消失：按原等待处理，不计入入口复核上限，也不重点。
        fading = stage()
        del fading['marks']['vine_stage_begin']
        self.script(([carousel()], 'activity_challenge'), ([stage()], 'activity_stage'),
                    ([fading] * (VINE_ENTRY_RECHECKS + 8) + [NOTICE], None))
        result = self.run_flow()
        self.assertIn('确认提示', result)
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_rerun_after_stop_starts_cleanly_when_evidence_returns(self):
        self.script(([carousel(score=.82)], None))
        self.assertIn('按钮未确认', self.run_flow())
        self.assertEqual(self.inputs, [])
        self.reads = 0
        self.script(([carousel()], 'activity_challenge'), ([stage()], 'activity_stage'), ([NOTICE], None))
        self.run_flow()
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_no_click_on_lock_conflict_or_unclear_owner(self):
        conflict = carousel()
        conflict['marks']['vine_rose'] = (360, 390)
        # 主进度行读不到，只有备用小框读到不带角色名的进行中：归属不明
        unowned = carousel(status='')
        unowned['texts'][(1627, 976, 1760, 1010)] = '进行中：难度I 4/9'
        cases = ((carousel(status='知名度8级且通关红蔷薇难度Ⅴ'), '尚未解锁'),
                 (carousel(status='知名度8级且通关红蔷薇难度Ⅴ', score=.82), '尚未解锁'),
                 (conflict, '角色未确认'),
                 (unowned, '不盲点'))
        for screen, expect in cases:
            with self.subTest(expect=expect):
                self.setUp()
                self.script(([screen], None))
                result = self.run_flow()
                self.assertIn(expect, result)
                self.assertEqual(self.inputs, [])

    def test_owner_from_other_role_is_never_abandoned(self):
        self.script(([carousel(status='进行中：红蔷薇 难度I 4/9')], None))
        result = self.run_flow()
        self.assertIn('不一致', result)
        self.assertEqual(self.inputs, [])

    def test_focus_loss_during_send_recheck_blocks_click(self):
        self.script(([carousel()], 'activity_challenge'))

        def check():
            if self.native.point is not None:
                raise RuntimeError('游戏窗口失去焦点')
        self.native.check = Mock(side_effect=check)
        with self.assertRaises(RuntimeError):
            self.run_flow()
        self.assertEqual(self.inputs, [])

    def test_occlusion_at_send_recheck_pauses_then_resumes_without_double_click(self):
        self.script(([carousel()], 'activity_challenge'), ([stage()], 'activity_stage'), ([NOTICE], None))
        blocked = [2]

        def check():
            # 指针落位后的发送前复核遇到遮挡：本次不点，暂停后用新帧重新确认。
            if blocked[0] and self.native.point is not None:
                blocked[0] -= 1
                raise WindowTemporarilyBlocked('窗口被遮挡')
        self.native.check = Mock(side_effect=check)
        self.run_flow()
        self.assertEqual(blocked, [0])
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_send_recheck_single_frame_gap_skips_that_send_then_clicks_once(self):
        ok, hover = carousel(), carousel(score=.82)
        # 第 3 张为指针落位后的复核帧
        self.script(([ok, ok, hover, ok], 'activity_challenge'), ([stage()], 'activity_stage'), ([NOTICE], None))
        self.run_flow_or_stop()
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_send_recheck_gap_that_persists_stops_without_click(self):
        ok, hover = carousel(), carousel(score=.82)
        self.script(([ok, ok, hover, ok, ok, hover, ok, ok, hover, ok], None))
        result = self.run_flow_or_stop()
        self.assertIn('按钮未确认', result)
        self.assertIn('发送前复核 3 次', result)
        self.assertEqual(self.inputs, [])

    def test_dimmed_button_while_rules_and_progress_ok_never_clicks(self):
        def dim(frame):
            frame[916:965, 1521:1828] = 45
            return frame
        screen = dict(carousel(), paint=dim)
        self.script(([screen], None))
        result = self.run_flow()
        self.assertIn('按钮未确认', result)
        self.assertEqual(self.inputs, [])


class ReviewFixFlowTests(_Flow):
    """独立审查后的回归：入口复核不能比原等待更早停止，也不能引出原来没有的点击。"""

    def test_slow_stage_arrival_after_own_challenge_click_keeps_the_original_wait(self):
        # 点「挑战」后关卡页规则迟迟未读出：按原 18 秒等待，不按 12 张新帧提前停止。
        for n in (VINE_ENTRY_RECHECKS, VINE_ENTRY_RECHECKS + 8):
            with self.subTest(n=n):
                self.setUp()
                self.script(([carousel()], 'activity_challenge'),
                            ([stage(rules='')] * n + [stage()], 'activity_stage'), ([NOTICE], None))
                result = self.run_flow()
                self.assertIn('确认提示', result)
                self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_gap_that_persists_after_own_click_stops_no_earlier_than_the_original_wait(self):
        clicked = []
        self.script(([carousel()], 'activity_challenge'), ([stage(rules='')], None))
        send = self.click

        def click(key, point, guard):
            send(key, point, guard)
            clicked.append(self.clock)
        self.native.click_client.side_effect = click
        result = self.run_flow()
        self.assertIn('关卡页角色未确认', result)
        self.assertEqual(self.keys(), ['activity_challenge'])
        self.assertGreaterEqual(self.clock - clicked[0], 18)

    def test_title_like_frames_after_begin_are_not_entry_gaps(self):
        # 点「开始竞秘」后牌局载入中，画面一度像角色页标题加乱码：不属于入口上下文，按原等待。
        loading = dict(marks={'vine_title': (158, 63)}, texts={vine.CAROUSEL_RULE_BOX: '乱码'})
        self.script(([carousel()], 'activity_challenge'), ([stage()], 'activity_stage'),
                    ([loading] * 30 + [NOTICE], None))
        result = self.run_flow()
        self.assertIn('确认提示', result)
        self.assertNotIn('角色页', result)
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_title_like_frames_after_resume_are_not_entry_gaps(self):
        loading = dict(marks={'vine_title': (158, 63)}, texts={vine.CAROUSEL_RULE_BOX: '乱码'})
        self.script(([carousel(status='进行中：难度I 4/9')], 'activity_challenge'),
                    ([stage(resume=True)], 'activity_stage'), ([loading] * 30 + [NOTICE], None))
        result = self.run_flow()
        self.assertIn('确认提示', result)
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_pressed_looking_offset_after_challenge_click_is_never_clicked_again(self):
        # 点「挑战」后按钮呈按下状（偏 2 px）停住：偏移容差不能喂给原有的挑战重试。
        pressed = carousel(button=(1680, 942), score=.95)
        self.script(([carousel(), carousel()], 'activity_challenge'), ([pressed], 'never'))
        result = self.run_flow()
        self.assertEqual(self.inputs, [('activity_challenge', (1680, 940))], result)

    def test_offset_hit_needs_the_send_recheck_at_exactly_the_same_point(self):
        # 停稳在 943 被接受，指针落位后的复核帧却在 941：按钮还在动，本次不点。
        o = lambda y: carousel(button=(1680, y), score=.95)
        self.script(([o(943), o(943), o(943), o(941), o(941)], 'activity_challenge'), ([NOTICE], None))
        self.run_flow()
        self.assertEqual(self.inputs, [('activity_challenge', (1680, 941))])

    def _navigated(self, first):
        world = dict(marks={}, texts={})
        loading = carousel(rules='')
        self.script(([world] + [loading] * 17 + [carousel()], 'activity_challenge'),
                    ([stage()], 'activity_stage'), ([NOTICE], None))
        seen = iter([first])
        return self.run_flow([
            patch('src.daily_flow.modules.activity_nav.observe', side_effect=lambda *a, **k: next(seen, None)),
            patch('src.daily_flow.modules.activity_nav.navigate', return_value=None)])

    def test_arrival_after_navigation_keeps_the_original_wait(self):
        # 从大世界导航进入：交接时角色规则还在加载，约 5 秒后才读出。按原 18 秒等待，不按张数上限停止。
        result = self._navigated(('interact', (950, 565)))
        self.assertIn('确认提示', result)
        self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])

    def test_ready_handoff_without_navigation_input_keeps_the_frame_budget(self):
        # 导航层只确认已在角色页、没有发出任何输入：仍属直接在页面上启动，按张数上限停止。
        result = self._navigated(('ready', None))
        self.assertIn('角色页角色未确认', result)
        self.assertEqual(self.inputs, [])

    def test_gap_after_role_arrow_click_keeps_the_original_wait(self):
        # 自动切角色点过箭头并确认阿芙后，按钮暂缺约 5 秒：同样不按张数上限停止。
        from tests.test_vine_progress import VineProgressTests
        self.settings[vine_roles.AUTO_ROLE_OPTION] = True

        def first_row(frame):
            board = VineProgressTests().image(0, completed=(), locked=(1, 2))
            board[900:1080, 1400:1920] = 220
            return board
        rose = carousel(1, status='已通关 8/8')
        self.script(([rose], 'vine_next_role'),
                    ([carousel(2)] * 2 + [carousel(2, score=.82)] * 17 + [carousel(2)], 'activity_challenge'),
                    ([dict(stage(), paint=first_row)], 'activity_stage'), ([NOTICE], None))
        result = self.run_flow([patch('src.daily_flow.modules.vine_roles.next_role_arrow',
                                      return_value=(1848, 533))])
        self.assertEqual(self.keys(), ['vine_next_role', 'activity_challenge', 'activity_stage'], result)

    def test_zero_read_as_o_needs_consistent_frames_before_any_click(self):
        # 真实 3/3 偶尔被读成 O/3：单帧不会进入挑战，点击前复核帧须读到同一进度。
        done, misread = carousel(status='已通关 3/3'), carousel(status='已通关O/3')
        self.script(([done, misread, done, done], None))
        self.run_flow_or_stop()
        self.assertEqual(self.inputs, [])


class ReviewFixRuleTests(unittest.TestCase):
    def test_minus_cue_rejects_decimals_extra_digits_and_remaining_counter(self):
        role = vine_roles.role_from_rules
        for text in ('每回合出牌次数-1.5', '每回合出牌次数1.5', '每回合出牌次数-11', '每回合出牌次数-1０',
                     '每回合出牌次数21', '剩余出牌次数1', '剩余出牌次数-1', '每回合出牌次数+1',
                     '每回合出牌次数--1', '每回合出牌次数=1'):
            with self.subTest(text=text):
                self.assertIsNone(role(text))
        # 已记录的容差：减号可漏读、读成「一」或其他横线；句末标点不算小数。
        for text in ('每回合出牌次数1', '每回合出牌次数一1', '每回合出牌次数-1。', '每回合出牌次数-1.'):
            with self.subTest(text=text):
                self.assertEqual(role(text), 2)

    def test_progress_o_is_only_a_zero_numerator(self):
        progress = vine_roles.carousel_progress
        self.assertEqual(progress('已通关O/3'), (0, 3))
        for text in ('已通关3/O', '已通关O/O', '已通关OO/3', '已通关D/3'):
            self.assertIsNone(progress(text))


class AutoSwitchFlowTests(_Flow):
    def test_auto_switch_from_cleared_rose_to_afu_then_begins_first_stage(self):
        from tests.test_vine_progress import VineProgressTests
        self.settings[vine_roles.AUTO_ROLE_OPTION] = True
        rose_done = carousel(1, status='已通关 8/8')
        afu = carousel(2)

        def first_row(frame):
            board = VineProgressTests().image(0, completed=(), locked=(1, 2))
            board[900:1080, 1400:1920] = 220
            return board
        afu_stage = dict(stage(), paint=first_row)
        self.script(([rose_done], 'vine_next_role'), ([afu], 'activity_challenge'),
                    ([afu_stage], 'activity_stage'), ([NOTICE], None))
        result = self.run_flow([patch('src.daily_flow.modules.vine_roles.next_role_arrow',
                                      return_value=(1848, 533))])
        self.assertEqual(self.keys(), ['vine_next_role', 'activity_challenge', 'activity_stage'], result)
        self.assertEqual(self.players[-1].chapter, (2, 3))

    def test_auto_switch_with_transient_afu_gap_still_confirms_successor(self):
        from tests.test_vine_progress import VineProgressTests
        self.settings[vine_roles.AUTO_ROLE_OPTION] = True

        def first_row(frame):
            board = VineProgressTests().image(0, completed=(), locked=(1, 2))
            board[900:1080, 1400:1920] = 220
            return board
        self.script(([carousel(1, status='已通关 8/8')], 'vine_next_role'),
                    ([carousel(2, score=.82), carousel(2, status='已通关O/3')], 'activity_challenge'),
                    ([dict(stage(), paint=first_row)], 'activity_stage'), ([NOTICE], None))
        result = self.run_flow([patch('src.daily_flow.modules.vine_roles.next_role_arrow',
                                      return_value=(1848, 533))])
        self.assertEqual(self.keys(), ['vine_next_role', 'activity_challenge', 'activity_stage'], result)


class AutoSwitchFromWorldTests(_Flow):
    """从大世界启动，一路走到角色页再决定换不换人。"""
    WALK = ['esc', 'activity_city', 'activity_hub', 'activity_vine', 'activity_travel', 'w', 'f']

    def setUp(self):
        super().setUp()
        self.settings[vine_roles.AUTO_ROLE_OPTION] = True
        self.executor.feature_set.feature_dict = {}
        self.executor.check_enabled = Mock()
        self.native.send_reward_esc = lambda guard: self.click('esc', None, guard)
        self.native.activity_keys = lambda names, seconds, guard: self.click(names[0], None, guard)

    def walk_in(self, *phases):
        from src.daily_flow.modules.pc_ui import HOME, MENU
        table = {'hud_h': (335, 55), 'vine_nav_cards': (918, 200), 'vine_nav_title': (918, 255)}
        pages = (dict(marks={'hud_h': (335, 55)}, page=HOME),
                 dict(marks={'menu_anchor': (360, 300), 'activity_city': (448, 598)}, page=MENU),
                 dict(marks={'activity_hub': (960, 412), 'activity_income': (520, 590), 'activity_insights': (1380, 590)}),
                 dict(marks={'activity_vine': (790, 790), 'activity_coffee': (190, 790), 'activity_vine_art': (790, 540)}),
                 dict(marks={'vine_nav_map': (1470, 60), 'vine_nav_pin': (150, 260), 'vine_nav_location': (1500, 140),
                             'vine_nav_travel': (1618, 988)}),
                 dict(marks=table),
                 dict(marks={**table, 'vine_nav_key': (950, 565), 'vine_nav_prompt': (1082, 565)}))
        self.script(*(([dict(page, texts={})], key) for page, key in zip(pages, self.WALK)), *phases)
        return self.run_flow([
            patch.object(self.task, 'main_page', side_effect=lambda frame: self.current.get('page'), create=True),
            patch('src.daily_flow.modules.vine_roles.next_role_arrow', return_value=(1848, 533))])

    def test_cleared_role_is_switched_before_any_challenge(self):
        from tests.test_vine_progress import VineProgressTests

        def first_row(frame):
            board = VineProgressTests().image(0, completed=(), locked=(1, 2))
            board[900:1080, 1400:1920] = 220
            return board
        result = self.walk_in(([carousel(1, status='已通关 8/8')], 'vine_next_role'), ([carousel(2)], 'activity_challenge'),
                              ([dict(stage(), paint=first_row)], 'activity_stage'), ([NOTICE], None))
        self.assertEqual(self.keys(), self.WALK + ['vine_next_role', 'activity_challenge', 'activity_stage'], result)
        self.assertEqual(self.players[-1].chapter, (2, 3))

    def test_everything_else_still_enters_the_role_on_screen(self):
        done = carousel(1, status='已通关 8/8')
        for name, screens, settings in (
                ('还差一关', [carousel(1, status='已通关 7/8')], {}),
                ('只有一眼读成全部通关', [done, carousel(1, status='已通关 7/8')], {}),
                ('有牌局进行中', [carousel(1, status='进行中：难度 VIII 5/12')], {}),
                ('没开自动换人', [done], {vine_roles.AUTO_ROLE_OPTION: False}),
                ('领奖先打一局', [done], {'领取次数': 2, vine.PAID_ADVANCE_OPTION: True})):
            with self.subTest(name):
                self.setUp()
                self.settings.update(settings)
                result = self.walk_in((screens, 'activity_challenge'), ([NOTICE], None))
                self.assertEqual(self.keys(), self.WALK + ['activity_challenge'], result)

    def test_nobody_left_to_switch_to_stops_without_a_useless_game(self):
        result = self.walk_in(([carousel(6, status='已通关 3/3')], None))
        self.assertEqual((self.keys(), result), (self.WALK, '已到最后一个挑战角色，不重复循环'))


class AutoSwitchMissBudgetTests(_Flow):
    def test_role_switch_starts_a_fresh_recheck_budget(self):
        from tests.test_vine_progress import VineProgressTests
        self.settings[vine_roles.AUTO_ROLE_OPTION] = True

        def first_row(frame):
            board = VineProgressTests().image(0, completed=(), locked=(1, 2))
            board[900:1080, 1400:1920] = 220
            return board
        rose_ok = carousel(1, status='已通关 8/8')
        rose_gap = carousel(1, status='已通关 8/8', score=.82)
        afu_ok, afu_gap = carousel(2), carousel(2, score=.82)
        n = VINE_ENTRY_RECHECKS - 4
        self.script(([rose_gap] * n + [rose_ok], 'vine_next_role'),
                    ([afu_ok, afu_ok] + [afu_gap] * n + [afu_ok], 'activity_challenge'),
                    ([dict(stage(), paint=first_row)], 'activity_stage'), ([NOTICE], None))
        result = self.run_flow([patch('src.daily_flow.modules.vine_roles.next_role_arrow',
                                      return_value=(1848, 533))])
        self.assertEqual(self.keys(), ['vine_next_role', 'activity_challenge', 'activity_stage'], result)


class SixRoleRegressionTests(_Flow):
    """六位角色：新开局、锁定与续局；关卡进度与牌局回合总数分开判断，不固定轮数。"""

    def test_new_start_for_each_role_at_varied_progress(self):
        for role in range(1, 7):
            total = vine_roles.ROLES[role][1]
            for won in (0, total - 1):
                with self.subTest(role=role, won=won):
                    self.setUp()
                    self.script(([carousel(role, status=f'已通关 {won}/{total}')], 'activity_challenge'),
                                ([stage(role)], 'activity_stage'), ([NOTICE], None))
                    self.run_flow()
                    self.assertEqual(self.keys(), ['activity_challenge', 'activity_stage'])
                    self.assertEqual(self.players[-1].chapter, (role, total))

    def test_lock_for_each_later_role(self):
        for role in range(2, 7):
            with self.subTest(role=role):
                self.setUp()
                self.script(([carousel(role, status='知名度8级且通关红蔷薇难度Ⅴ')], None))
                result = self.run_flow()
                self.assertIn('尚未解锁', result)
                self.assertIn(vine_roles.ROLES[role][0], result)
                self.assertEqual(self.inputs, [])

    def test_resume_for_each_role_with_its_own_round_total(self):
        rounds = {1: (3, 9), 2: (12, 12), 3: (1, 5), 4: (7, 10), 5: (2, 11), 6: (6, 6)}
        for role, (cur, total) in rounds.items():
            with self.subTest(role=role):
                self.setUp()
                self.script(([carousel(role, status=f'进行中：难度II {cur}/{total}')], 'activity_challenge'),
                            ([stage(role, resume=True)], 'activity_stage'), ([NOTICE], None))
                result = self.run_flow()
                self.assertEqual(self.inputs, [('activity_challenge', BUTTON), ('activity_stage', (1777, 988))],
                                 result)
                player = self.players[-1]
                self.assertEqual(player.chapter, (role, vine_roles.ROLES[role][1]))
                self.assertEqual(player.ongoing_owner, role)

    def test_resume_is_preferred_and_begin_is_never_a_fallback(self):
        # 角色页确认同角色旧局后，关卡页只见「开始竞秘」时不点开始。
        self.script(([carousel(2, status='进行中：难度I 4/9')], 'activity_challenge'), ([stage(2)], None))
        result = self.run_flow()
        self.assertEqual(self.keys(), ['activity_challenge'])
        self.assertIn('未确认', result)

    def test_resume_state_round_and_chapter_progress_are_separate(self):
        for role in range(1, 7):
            cap = vine_roles.ROLES[role][1]
            info = vine_roles.assess_carousel(role, '进行中：难度III 5/7', unlocked=True,
                                              selected_status=True)
            self.assertEqual(info['action'], 'resume')
            self.assertEqual(info['ongoing_run']['round'], (5, 7))
            self.assertIsNone(info['chapter_progress'])
            self.assertEqual(info['chapter'], (role, cap))


if __name__ == '__main__':
    unittest.main()
