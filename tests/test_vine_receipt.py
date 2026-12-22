"""#146 红藤出牌或弃牌回执：内层确认新手牌后外层只消费一次，下一次选牌短暂中断不回退为等待上一手。

仅合成测试：画面用项目清单内的牌角拼合（tests.test_vine_recog._frame），牌桌标志与按钮数字用
OK FeatureSet 替身按分数返回。时钟、窗口、截图为替身；run_activity、vine.Player 与 FrameGate
均为真实实现。Table 是按点击推进的牌桌替身：选牌即时抬起或落下，出牌或弃牌后 2 秒过场再发新手牌，
回合胜利、商店和下一回合按点击逐页切换。fault(table) 可在任意帧替换画面，模拟短暂中断。
"""
import unittest
from unittest.mock import Mock, patch

from src.daily_flow.activities import VINE_WAIT_SECONDS
from src.daily_flow.modules import vine
from src.daily_flow.modules.vine_recog import card_center_x
from tests.test_vine_long_animation import BANNER, BLANK_HINT, CLUE, SHOP
from tests.test_vine_redeal import TABLE, Harness, Scene

H0 = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
H1 = ('jY', 'tR', '9B', '8G', '7Y', '6R', '5B', '4G')
# 每手都不含上一手选中的牌（选中的是前三张或第一张），否则新手牌不会被确认。
H2 = ('8G', '7Y', '6R', '5B', '4G', '3Y', '2R', 'aB')
H3 = ('5B', '4G', '3Y', '2R', 'aB', 'kR', 'qG', 'jB')
H4 = ('kR', 'qG', 'jB', 'aY', 'tG', '9Y', '7B', '6G')
H5 = ('qG', 'jB', 'aY', 'tG', '9Y', '7B', '6G', '2Y')
ROUND = {'start': .9, 'goal': .9, 'blank': .9}
DISCARD_KEY = ('activity_hand', (601, 692))
PLAY_KEY = ('activity_hand', (1117, 692))
NOTICE = Scene(marks={'notice': .95})


def select(i):
    return ('activity_hand', (card_center_x(8, i), 965))


class Table(Harness):
    """按点击推进的牌桌替身。hands 依次发出；plan[手牌] 给出该手的决策。"""

    def __init__(self, hands, plan, *, gain=1000, target=8000, deal_after=2.0, fault=None,
                 max_inputs=None, **kw):
        super().__init__(None, None, **kw)
        self.hands, self.plan = list(hands), dict(plan)
        self.cards, self.raised = self.hands.pop(0), ()
        self.plays = self.discards = 4
        self.score, self.target, self.gain = 1200, target, gain
        self.phase, self.ready_at, self.deal_after = 'hand', None, deal_after
        self.fault, self.max_inputs = fault, max_inputs
        # 每次发新手牌后的读帧序号（1 起），供 fault 按「新手牌第几帧」替换画面。
        self.dealt_at = self.hand_frame = None
        self.deals = 0
        self.redealt = False
        self.receipts = 0
        self.decisions = []
        self.ended = False

    # 画面
    def hand_scene(self):
        up = bool(self.raised)
        marks = dict(TABLE, size=.9, **{'play' if up else 'play_off': .9})
        marks[('a' if up else 'p')+str(self.plays)] = .93
        marks['d'+str(self.discards)] = .9
        scene = Scene(self.cards, self.raised, marks, {'score': f'我方{self.score}对方{self.target}'})
        if up:
            scene.base[675:705, 1101:1141] = 200     # 出牌按钮亮起
        return scene

    def table_scene(self):
        if self.ended or (self.max_inputs is not None and len(self.inputs) >= self.max_inputs):
            return NOTICE
        if self.phase == 'anim' and self.clock.now >= self.ready_at:
            self.phase = self.next_phase
            if self.phase == 'hand':
                self.dealt_at, self.hand_frame = self.clock.now, 0
        if self.phase == 'hand':
            return self.hand_scene()
        if self.phase == 'win':
            return Scene(marks=BANNER | CLUE | BLANK_HINT)
        if self.phase == 'shop':
            return Scene(marks=SHOP)
        if self.phase == 'round':
            return Scene(marks=ROUND)
        return Scene()

    def current(self):
        scene = self.table_scene()
        if self.phase == 'hand' and self.hand_frame is not None and scene is not NOTICE:
            self.hand_frame += 1
        if self.fault and scene is not NOTICE:
            scene = self.fault(self) or scene
        return scene

    # 输入
    def click(self, key, point, guard):
        self.native.point = point
        try:
            if self.before_click:
                self.before_click(self)
            guard()
        finally:
            self.native.point = None
        self.inputs.append((key, point))
        if self.submitted_at is None and key == 'activity_hand' and point[1] == 692:
            self.submitted_at = self.clock.now
        if key == 'activity_hand' and point[1] in (780, 965):
            i = next(i for i in range(8) if card_center_x(8, i) == point[0])
            self.raised = tuple(sorted(set(self.raised) ^ {i}))
        elif key == 'activity_hand' and point[1] == 692:
            playing = point[0] == 1117
            chosen = self.raised
            self.phase, self.ready_at = 'anim', self.clock.now + self.deal_after
            self.dealt_at = self.hand_frame = None
            if playing:
                self.plays -= 1
                self.score += self.gain
                if self.score >= self.target:
                    self.next_phase = 'win'
                    return
            else:
                self.discards -= 1
            self.deal(chosen)
        elif key == 'activity_round_win':
            self.phase = 'shop'
        elif key == 'activity_shop':
            self.phase = 'round'
        elif key == 'activity_round':
            self.score, self.plays, self.discards = 0, 4, 4
            self.phase, self.ready_at, self.next_phase = 'anim', self.clock.now + .5, 'hand'
            self.deal(())
            self.redealt = False     # 新回合首手不是出牌或弃牌的回执

    def deal(self, chosen):
        self.next_phase = 'hand'
        if not self.hands:
            self.ended = True
            return
        self.cards, self.raised = self.hands.pop(0), ()
        self.deals += 1
        self.redealt = True

    def decide(self, cards, *args):
        self.decisions.append(cards)
        return self.plan[cards]

    def make_player(self):
        self.player = vine.Player()
        self.player.strategy.decide = self.decide
        real = self.player.strategy.receipt

        def receipt(*a, **k):
            self.receipts += 1
            return real(*a, **k)
        self.player.strategy.receipt = receipt
        return self.player

    def run(self):
        with patch.object(vine, 'read_round', new=lambda text: 1):
            return super().run()

    def statuses(self):
        return [c.args[1] for c in self.task.info_set.call_args_list if c.args[0] in ('牌局状态', '重新识别')]

    def submits(self):
        return [k for k in self.inputs if k in (DISCARD_KEY, PLAY_KEY)]


DISCARD3 = ('discard', (0, 1, 2), '弃牌', 0)
PLAY1 = ('play', (0,), '散证', 30)


def blank_after_confirm(start, end, *, scene=None):
    """新手牌已由两张新帧确认（第 3 帧起）后，在首次提交后 [start, end) 秒内把画面换成 scene（默认整桌收起）。"""
    def fault(t):
        if (t.hand_frame is not None and t.hand_frame >= 3 and t.deals == 1
                and start <= t.clock.now - t.submitted_at < end):
            return scene() if callable(scene) else (scene or Scene())
    return fault


def corner_tilt(t):
    """第一张牌角分数 .815：原阈值 .825 读不出（手牌未读全），重新识别第一档（.81）才读出。"""
    s = t.hand_scene()
    score = s.score

    def tilted(key, box):
        if key == 'r'+t.cards[0][0] and box[0]+33 == 546:
            return .815
        return score(key, box)
    s.score = tilted
    return s


class FeedbackSequenceTests(unittest.TestCase):
    """按反馈日志顺序：弃牌 → 约 2 秒后次数扣减、两张新帧确认新手牌 → 新决策与恢复提示 → 下一帧短暂未知。"""

    def test_hidden_until_after_old_deadline_continues_as_current_selection(self):
        # 主线：外层仍按上一手 18 秒计时，18 秒时报「出牌或弃牌后画面未恢复」。
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=blank_after_confirm(0, 18.3), max_inputs=5)
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[-1], select(0))
        self.assertIn('确认提示', result)
        self.assertNotIn('画面未恢复', result)
        self.assertEqual(t.receipts, 1)
        statuses = '；'.join(t.statuses())
        self.assertIn('新手牌已确认', statuses)
        after = statuses.split('新手牌已确认', 1)[1]
        self.assertNotIn('上一手', after)
        self.assertIn('当前选牌', after)

    def test_counter_glitch_after_confirm_is_not_waiting_for_new_hand(self):
        def counter_glitch(t):
            if t.deals == 1 and t.hand_frame == 3:
                s = t.hand_scene()
                s.marks.pop('d3')
                return s
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=counter_glitch, max_inputs=5)
        t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[-1], select(0))
        statuses = '；'.join(t.statuses())
        self.assertIn('新手牌已确认', statuses)
        after = statuses.split('新手牌已确认', 1)[1]
        # 主线：确认后仍报「等待新手牌：剩余次数未确认」，并给新手牌放宽按钮数字档位。
        self.assertNotIn('等待新手牌', after)
        self.assertEqual(t.player.counter_pass, 0)
        self.assertEqual(t.receipts, 1)

    def test_tilted_corner_after_confirm_rereads_at_once(self):
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 3:
                return corner_tilt(t)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, max_inputs=5)
        result = t.run()
        self.assertIn('确认提示', result)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[-1], select(0))
        # 主线：按上一手等待到 18 秒才重新识别。
        self.assertLess(t.clock.now - t.submitted_at, 6)

    def test_late_confirm_then_brief_gap_is_not_judged_by_old_deadline(self):
        # 新手牌 17 秒出现并确认，随后 2.5 秒短暂收起。主线：18 秒报上一手画面未恢复。
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, deal_after=17,
                  fault=blank_after_confirm(0, 19.9), max_inputs=5)
        result = t.run()
        self.assertIn('确认提示', result)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[-1], select(0))
        self.assertEqual(t.receipts, 1)

    def test_persistent_gap_after_confirm_stops_as_current_selection_failure(self):
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=blank_after_confirm(0, 999))
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs.count(DISCARD_KEY), 1)
        self.assertIn('当前选牌', result)
        self.assertNotIn('出牌或弃牌后', result)
        # 有界：自最后一次确认画面起 18 秒。
        self.assertLess(t.clock.now - t.submitted_at, 2.5 + 18 + 1)


class RepeatedHandTests(unittest.TestCase):
    def test_play_discard_round_win_shop_and_next_round_each_receipt_once(self):
        # 弃牌 → 出牌 → 出牌得胜 → 回合胜利 → 商店下一回合 → 回合开始 → 新回合弃牌。每手确认后都短暂中断一帧。
        hands = [H0, H1, H2, H3, H4, H5]
        plan = {H0: DISCARD3, H1: PLAY1, H2: PLAY1, H3: DISCARD3, H4: PLAY1, H5: PLAY1}
        # 第二回合：H3 弃牌 → H4 出牌 → H5 出牌后无新手牌（牌桌替身结束）。

        def fault(t):
            if t.redealt and t.hand_frame == 3:
                return Scene()
        t = Table(hands, plan, gain=3500, fault=fault)
        result = t.run()
        self.assertIn('确认提示', result)
        keys = [k for k, _ in t.inputs]
        self.assertEqual(t.submits(), [DISCARD_KEY, PLAY_KEY, PLAY_KEY, DISCARD_KEY, PLAY_KEY, PLAY_KEY])
        for k in ('activity_round_win', 'activity_shop', 'activity_round'):
            self.assertEqual(keys.count(k), 1)
        # 每次提交恰好一次回执：4 次新手牌确认 + 回合胜利 1 次；最后一手无新手牌，不确认。
        self.assertTrue(t.ended)
        self.assertEqual(t.receipts, 5)
        # 内层计数与策略回执一一对应：候选帧不计，同一手不重复计。
        self.assertEqual(t.player.receipts, 5)
        statuses = '；'.join(t.statuses())
        self.assertEqual(statuses.count('新手牌已确认（'), 4)
        self.assertIn('新回合未就绪', statuses)
        self.assertNotIn('画面未恢复', result)

    def test_each_submit_is_preceded_by_its_own_selection(self):
        hands = [H0, H1, H2, H3]
        plan = {H0: DISCARD3, H1: DISCARD3, H2: PLAY1, H3: DISCARD3}

        def fault(t):
            if t.hand_frame in (3, 4):
                return Scene()
        t = Table(hands, plan, fault=fault)
        t.run()
        # 每次提交前恰好是本手所需的选牌，不跨手重复提交。
        expected = [select(0), select(1), select(2), DISCARD_KEY] * 2 + [select(0), PLAY_KEY]
        self.assertEqual(t.inputs[:len(expected)], expected)
        self.assertEqual(t.receipts, 3)


class NoDuplicateInputTests(unittest.TestCase):
    def run_after(self, scene_of, **kw):
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None:
                return scene_of(t)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, **kw)
        return t, t.run()

    def test_old_cards_and_undeducted_count_never_release_protection(self):
        def old_cards(t):
            s = Table.hand_scene(t)
            return Scene(H0, (), s.marks, s.text)

        def not_spent(t):
            s = Table.hand_scene(t)
            s.marks.pop('d3')
            s.marks['d4'] = .9
            return s
        for name, scene_of in (('old_cards', old_cards), ('not_spent', not_spent)):
            with self.subTest(name):
                t, result = self.run_after(scene_of)
                self.assertEqual(t.inputs, [select(0), select(1), select(2), DISCARD_KEY])
                self.assertEqual(t.receipts, 0)
                self.assertIn('停止', result)

    def test_cached_identical_frame_is_not_a_second_confirmation(self):
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3})
        t.same_object = True
        with self.assertRaisesRegex(RuntimeError, '重复画面'):
            t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.receipts, 0)

    def test_raised_cards_on_confirmed_hand_without_own_selection_are_not_submitted(self):
        # 新手牌确认后、未经本程序选牌就出现与决策相同的抬起牌（用户接管或旧选牌残留）：不提交。
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 2:
                t.raised = (0, 1, 2)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault)
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn('停止', result)
        self.assertEqual(t.receipts, 1)
        # 期限自确认新手牌起算，不沿用上一手的提交时刻。
        self.assertGreater(t.clock.now - t.dealt_at, VINE_WAIT_SECONDS - .5)

    def test_occlusion_during_selection_after_confirm_keeps_single_submit(self):
        from src.daily_flow.window_retry import WindowTemporarilyBlocked
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, max_inputs=5)
        state = {'n': 0}

        def blocked(h):
            # 新手牌确认后的下一次读帧时窗口被遮挡。
            if t.deals == 1 and t.hand_frame == 2 and state['n'] < 1:
                state['n'] += 1
                raise WindowTemporarilyBlocked('窗口失焦')
        t.on_capture = blocked
        with patch('src.daily_flow.window_retry.WindowRetry.pause', lambda self, b: t.sleep(3)):
            result = t.run()
        self.assertIn('确认提示', result)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[-1], select(0))
        self.assertEqual(t.receipts, 1)

    def test_takeover_and_total_timeout_after_confirm(self):
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=blank_after_confirm(0, 999))

        def takeover():
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 4:
                raise RuntimeError('用户接管')
        t.task.check_runtime = takeover
        with self.assertRaisesRegex(RuntimeError, '用户接管'):
            t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])

        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=blank_after_confirm(0, 999), timeout=10)
        with self.assertRaisesRegex(RuntimeError, '总超时'):
            t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])


class OuterContractTests(unittest.TestCase):
    def test_protection_held_until_inner_reports_this_hands_receipt(self):
        # 故障注入：第二手的新手牌确认后 Player 不报告回执（receipts 不增加）。外层不得因
        # 手牌页可读、次数已扣就放开保护，也不得拿第一手的回执顶替。
        t = Table([H0, H1, H2], {H0: DISCARD3, H1: DISCARD3, H2: DISCARD3})
        make = t.make_player

        def player():
            p = make()
            confirm = p.confirm_hand

            def silent(state):
                before = p.receipts
                confirm(state)
                if t.deals >= 2:
                    p.receipts = before
            p.confirm_hand = silent
            return p
        t.make_player = player
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY, DISCARD_KEY])
        self.assertEqual(t.inputs[-1], DISCARD_KEY)
        self.assertIn('停止', result)

    def test_persistent_partial_selection_is_reported_as_current_selection_failure(self):
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 3:
                s = t.hand_scene()
                score = s.score
                s.score = lambda key, box: .70 if key == 'r'+t.cards[0][0] and box[0]+33 == 546 else score(key, box)
                return s
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault)
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn('当前选牌失败', result)
        self.assertIn('已重新识别', result)


class ReviewFollowUpTests(unittest.TestCase):
    """独立审查（317b18f）后的回归：回执消费后仍记住已确认的次数，确认到首次点选有界，重识别各手独立。"""

    def counter_back(self, when):
        """第二手确认后按 when(t) 把弃牌数字读回 4（与提交前相同）。"""
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and when(t):
                s = t.hand_scene()
                s.marks.pop('d3', None)
                s.marks['d4'] = .9
                return s
        t = Table([H0, H1, H2], {H0: DISCARD3, H1: DISCARD3, H2: DISCARD3}, fault=fault, timeout=300)
        return t, t.run()

    def test_counter_reading_back_after_confirm_never_resubmits(self):
        # 主线 18 秒停；317b18f 消费回执后忘了次数，按 4 次重新决策并再弃一次。
        t, result = self.counter_back(lambda t: t.hand_frame >= 3)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs, [select(0), select(1), select(2), DISCARD_KEY])
        self.assertIn('剩余次数与已确认新手牌不一致', result)
        self.assertLess(t.clock.now - t.dealt_at, VINE_WAIT_SECONDS + 1.5)

    def test_counter_reading_back_after_own_selections_never_resubmits(self):
        # 已点选三张后数字才读回 4：期望次数保持到下一次提交，不只保护首次点选。
        t, result = self.counter_back(lambda t: len(t.inputs) >= 7)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertEqual(t.inputs[:7], [select(0), select(1), select(2), DISCARD_KEY,
                                        select(0), select(1), select(2)])
        self.assertIn('停止', result)

    def test_alternating_hand_and_unknown_after_confirm_is_bounded(self):
        # 确认后手牌页与未知帧交替，永远凑不齐两张相同签名：自确认起 18 秒按当前选牌失败停止，不拖到总超时。
        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 3 and t.hand_frame % 2:
                return Scene()
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, timeout=300)
        try:
            result = t.run()
        except RuntimeError as error:     # 317b18f 拖到任务总超时
            result = str(error)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn('当前选牌失败', result)
        self.assertLess(t.clock.now - t.dealt_at, VINE_WAIT_SECONDS + 1.5)

    def test_new_hand_gets_its_own_reread_budget(self):
        # 重识别上限 1：等待上一手时已用掉 1 次；新手牌确认后按钮数字短暂不清，新手牌仍有自己的 1 次。
        state = {}

        def fault(t):
            if t.deals != 1 or t.hand_frame is None:
                return
            s = t.hand_scene()
            s.marks.pop('d3')
            if not any(x.startswith('1/1') for x in t.statuses()):
                return s
            if any(x.startswith('新手牌已确认') for x in t.statuses()):
                state.setdefault('at', t.clock.now)
                if t.clock.now - state['at'] < .3:
                    return s
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, deal_after=17.5, max_inputs=5)
        t.task.vine_retry = {'红藤重新识别次数': 1}
        result = t.run()
        self.assertIn('确认提示', result)
        self.assertEqual(t.inputs[-1], select(0))
        self.assertEqual(t.submits(), [DISCARD_KEY])

    def test_ordinary_card_lift_frames_add_no_selection_log(self):
        # 点选后的抬牌动画帧（未知一帧）属于正常选牌，不记「当前选牌画面未确认」。
        seen = {'n': 0}

        def fault(t):
            if len(t.inputs) != seen['n']:
                seen['n'] = len(t.inputs)
                return Scene()
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, max_inputs=4)
        t.run()
        self.assertEqual(len(t.inputs), 4)
        self.assertFalse(any('当前选牌画面未确认' in x for x in t.statuses()))

    def test_cancelling_a_foreign_card_then_own_selection_submits_once(self):
        # 确认后出现一张不需要的抬起牌：本程序先取消它，再点选所需三张，提交一次。取消不算本程序抬牌。
        def fault(t):
            if t.deals == 1 and t.hand_frame == 2:
                t.raised = (5,)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, max_inputs=9)
        result = t.run()
        self.assertIn('确认提示', result)
        self.assertEqual(t.inputs[4:], [('activity_hand', (card_center_x(8, 5), 780)),
                                        select(0), select(1), select(2), DISCARD_KEY])

    def test_user_raised_cards_are_never_submitted_after_cancel_click(self):
        # 确认后用户抬起所需三张外加一张：本程序最多取消多余那张，但所需三张不是本程序所选，不提交。
        def fault(t):
            if t.deals == 1 and t.hand_frame == 2:
                t.raised = (0, 1, 2, 5)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault)
        result = t.run()
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn('停止', result)
        self.assertTrue(set(t.inputs[4:]) <= {('activity_hand', (card_center_x(8, 5), 780))})


class FreshHandCapTests(unittest.TestCase):
    """PR #155 Codex 审查：确认到首次点击的 18 秒上限对任何画面类型都生效（自确认新手牌起，遮挡只顺延暂停时长）。"""

    @staticmethod
    def last_scene(kind, t):
        if kind == 'unknown':
            return Scene()
        s = t.hand_scene()
        if kind == 'transition':
            s.text['score'] = f'我方{t.target + 1}对方{t.target}'     # Player 判为过场
        elif kind == 'partial':
            score = s.score
            s.score = lambda key, box: .70 if key == 'r'+t.cards[0][0] and box[0]+33 == 546 else score(key, box)
        return s

    def flicker_then(self, kind, length, **kw):
        """新手牌确认后手牌页与未知帧交替 length 秒，之后一直是 kind 画面（hand 表示稳定的手牌页）。"""
        def fault(t):
            if t.deals != 1 or t.hand_frame is None or t.hand_frame < 3:
                return
            if t.clock.now - t.dealt_at < length:
                return Scene() if t.hand_frame % 2 else None
            return None if kind == 'hand' else self.last_scene(kind, t)
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, timeout=300, max_inputs=5, **kw)
        try:
            result = t.run()
        except RuntimeError as error:
            result = str(error)
        return t, result

    def test_cap_applies_whatever_frame_type_comes_last(self):
        for kind in ('unknown', 'transition', 'partial', 'hand'):
            for length in (16.5, 17.5, 17.9, 18.5):
                with self.subTest(kind=kind, length=length):
                    t, result = self.flicker_then(kind, length)
                    self.assertEqual(t.submits(), [DISCARD_KEY])
                    if kind == 'hand' and length < 17.9:
                        # 上限内恢复稳定手牌页：正常点选。
                        self.assertIn('确认提示', result)
                        self.assertEqual(t.inputs[-1], select(0))
                        continue
                    if kind == 'hand' and length == 17.9:
                        # 恰在上限附近：点选或按上限停止均可，但不能越过上限才停。
                        self.assertTrue('确认提示' in result or '当前选牌失败' in result, result)
                    else:
                        self.assertIn('当前选牌失败', result)
                        self.assertEqual(len(t.inputs), 4)
                    self.assertLess(t.clock.now - t.dealt_at, VINE_WAIT_SECONDS + 1.0)

    def test_window_block_shifts_the_cap_by_the_paused_time_only(self):
        from src.daily_flow.window_retry import WindowTemporarilyBlocked
        state = {}

        def fault(t):
            if t.deals == 1 and t.hand_frame is not None and t.hand_frame >= 3:
                return Scene() if t.hand_frame % 2 else None

        def blocked(t):
            # 确认后约 8 秒遮挡一次，暂停 5 秒。
            if t.deals == 1 and t.dealt_at is not None and t.clock.now - t.dealt_at >= 8 and not state:
                state['at'] = t.clock.now
                raise WindowTemporarilyBlocked('窗口失焦')
        t = Table([H0, H1], {H0: DISCARD3, H1: DISCARD3}, fault=fault, timeout=300)
        t.on_capture = blocked
        with patch('src.daily_flow.window_retry.WindowRetry.pause', lambda self, b: t.sleep(5)):
            try:
                result = t.run()
            except RuntimeError as error:
                result = str(error)
        self.assertEqual(t.submits(), [DISCARD_KEY])
        self.assertIn('当前选牌失败', result)
        # 只顺延 5 秒暂停：自确认起约 23 秒停止，不因恢复而重开整段 18 秒。
        active = t.clock.now - t.dealt_at - 5
        self.assertGreater(active, VINE_WAIT_SECONDS - .5)
        self.assertLess(active, VINE_WAIT_SECONDS + 1.0)

    def test_page_changes_after_confirmation_are_not_stopped_by_the_cap(self):
        # 确认后点选并出牌得胜；回合胜利、商店、回合开始均在确认 18 秒之后才出现，不受上限影响。
        t = Table([H0, H1, H2, H3], {H0: DISCARD3, H1: PLAY1, H2: DISCARD3, H3: DISCARD3}, gain=7000, deal_after=20)
        result = t.run()
        keys = [k for k, _ in t.inputs]
        for k in ('activity_round_win', 'activity_shop', 'activity_round'):
            self.assertIn(k, keys)
        self.assertNotIn('当前选牌失败', result)


class ReceiptLogTests(unittest.TestCase):
    def test_logs_distinguish_previous_hand_new_hand_selection_and_new_round(self):
        def fault(t):
            # 确认后约 .8 秒收起（超过点选后 .45 秒的抬牌宽限）才记当前选牌。
            if t.deals == 1 and t.hand_frame in (3, 4, 5, 6):
                return Scene()
        t = Table([H0, H1, H2], {H0: PLAY1, H1: PLAY1, H2: PLAY1}, gain=3500, fault=fault)
        t.run()
        statuses = t.statuses()
        joined = '；'.join(statuses)
        self.assertIn('上一手待确认', joined)
        self.assertIn('新手牌已确认', joined)
        self.assertIn('当前选牌', joined)
        self.assertIn('新回合未就绪', joined)
        self.assertLess(joined.index('上一手待确认'), joined.index('新手牌已确认'))
        self.assertLess(joined.index('新手牌已确认'), joined.index('当前选牌'))

    def test_wait_constant_unchanged(self):
        self.assertEqual(VINE_WAIT_SECONDS, 18)


if __name__ == '__main__':
    unittest.main()
