"""#196 手牌中有两张同点数同花色的牌：每个牌位是一张实体牌，读牌、计分、点选和回执都按槽位处理。

仅合成测试：画面由清单内的牌角、按钮、次数模板按原坐标拼成（tests.test_vine_discard.table），模板匹配直接对像素计算。
run_activity、vine.Player、FrameGate、策略均为真实实现，只有画面来源、文字识别、时钟和输入是替身。
维护者报告的停机原图由本地复跑，这里不能代替。
"""
from collections import Counter
from contextlib import redirect_stdout
import io
from itertools import combinations
import json
from pathlib import Path
import random
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules import vine, vine_plan, vine_recog as recog, vine_rules as rules
from src.daily_flow.modules.vine_plan import CLASSIC_POLICY, ES_POLICY, LOCAL_POLICY, POLICIES, Strategy, convert
from src.daily_flow.modules.vine_rules import MASKED, RANKS, thrown_gone
from src.daily_flow.vine_engine import advise, es_play, planner, rollout, strategy
from tests import test_vine_redeal as redeal
from tests.test_vine_discard import FEATURES, PixelTable, hit_on, scene, step, table
from tests.test_vine_receipt import DISCARD_KEY, PLAY_KEY, select
from tests.test_vine_recog import _corner, _state
from tools import offline_replay as replay

KG = ('kG', 'kG', 'tG', '9Y', '9G', '5G', '4G', '2G')           # 任务卡给出的牌序
APART = ('kG', 'tG', '9Y', 'kG', '9G', '5G', '4G', '9Y')        # 不相邻的两对
NINE = KG + ('2G',)
ELEVEN = ('aR', 'aR', 'kG', 'qB', 'jY', 'tR', 'tR', '9B', '8G', '7Y', '7Y')
NEXT = ('aB', 'kG', 'tG', '9Y', '9G', '5G', '4G', '2G')         # 打出两张绿 K，又补来一张


def read(frame, count=8):
    hit = hit_on(frame)
    return recog.read_hand(frame, lambda name, *a, **k: hit('vine_'+name, *a, **k), count)


def deselect(i):
    return ('activity_hand', (recog.card_center_x(8, i), 780))


def ghost(frame, source, slot, alpha, *, shift=(0, 0), count=8, over=None):
    """把 source 槽的牌按透明度 alpha 叠到 slot 槽，模拟移动中的重影。over 为底下原来的亮度，默认空桌面。"""
    out = frame.copy()
    a, b = recog._slot_x(count, source)-16, recog._slot_x(count, slot)-16
    card = frame[800:980, a:a+95].astype(np.float32)
    under = np.full_like(card, 0 if over is None else over)
    out[800:980, b:b+95] = 0
    dx, dy = shift
    out[800+dy:980+dy, b+dx:b+95+dx] = np.clip(card*alpha + under*(1-alpha), 0, 255).round()
    return out


class SlotRecognitionTests(unittest.TestCase):
    def test_reported_hand_keeps_all_eight_slots(self):
        for cards in (KG, APART):
            for raised in ((), (0,), (1,), (0, 1), (0, 3), (1, 3, 7)):
                with self.subTest(cards=cards, raised=raised):
                    self.assertEqual(read(table(cards, raised)), (cards, raised))
        for cards in (NINE, ELEVEN):
            for raised in ((), (0,), (1,), (0, 1), (5, 6), (len(cards)-1,)):
                with self.subTest(count=len(cards), raised=raised):
                    self.assertEqual(read(table(cards, raised), len(cards)), (cards, raised))

    def test_select_first_second_both_and_cancel_one(self):
        for cards, one, two in ((KG, 0, 1), (APART, 0, 3), (APART, 2, 7)):
            def check(old, new, choice, slot, y, shown=None):
                click = (recog.card_center_x(8, slot), y)
                before, after = _state(cards, old, choice, click), _state(cards, new, choice, (1117, 692))
                return recog.selection_matches(table(cards, new if shown is None else shown), before, after)
            with self.subTest(cards=cards, pair=(one, two)):
                both = (one, two)
                self.assertTrue(check((), (one,), (one,), one, 965))
                self.assertTrue(check((), (two,), (two,), two, 965))
                self.assertTrue(check((one,), both, both, two, 965))
                self.assertTrue(check(both, (one,), (one,), two, 780))
                self.assertTrue(check(both, (two,), (two,), one, 780))
                # 点的是一张、抬起的是另一张同牌面的牌：牌面一样也不能算成功。
                self.assertFalse(check((), (two,), (one,), one, 965))
                self.assertFalse(check((), (two,), (two,), one, 965))
                self.assertFalse(check((), (one,), (one,), one, 965, shown=(two,)))
                self.assertFalse(check(both, (one,), (one,), two, 780, shown=(two,)))

    def test_player_targets_the_exact_slot(self):
        for cards, pair in ((KG, (0, 1)), (APART, (0, 3))):
            for choice in ((pair[0],), (pair[1],), pair):
                for raised in ((), (pair[0],), (pair[1],), pair):
                    with self.subTest(cards=cards, choice=choice, raised=raised):
                        state, _ = step(table(cards, raised), ('play', choice, '成对', 60))
                        extra, missing = sorted(set(raised)-set(choice)), sorted(set(choice)-set(raised))
                        self.assertEqual(state['click'], (recog.card_center_x(8, extra[0]), 780) if extra
                                         else (recog.card_center_x(8, missing[0]), 965) if missing else (1117, 692))
                        self.assertEqual((state['cards'], state['selected']), (cards, raised))


class ProtectionTests(unittest.TestCase):
    """原来靠「牌面不能重复」顺带拦下的情况，改由牌位和明暗证据拦截。"""

    def test_sampling_windows_of_different_slots_never_overlap(self):
        # 新增手牌数时也须成立：同一处牌角不能同时支持两个槽。
        for count in recog.HAND_COUNTS:
            xs = [recog._slot_x(count, i) for i in range(count)]
            self.assertGreaterEqual(min(b-a for a, b in zip(xs, xs[1:])), 65)

    def test_one_card_between_two_slots_is_not_two_cards(self):
        # 槽 1 的牌滑动中：偏离牌位后，要么读不出，要么与槽 0 的位置不一致。
        accepted = []
        for dx in range(-30, 31, 2):
            for dy in (-8, 0, 8):
                got = read(ghost(table(KG), 0, 1, 1, shift=(dx, dy)))
                if got:
                    self.assertEqual(got, (KG, ()))
                    accepted.append((dx, dy))
        self.assertTrue(accepted)
        self.assertTrue(all(abs(dx) <= recog.TWIN_SHIFT for dx, _ in accepted), accepted)
        seen = recog.slot_report(ghost(table(KG), 0, 1, 1, shift=(12, 0)))
        self.assertEqual(seen[1]['结果'], '与第 1 槽牌角位置不一致')

    def test_translucent_ghost_of_another_slot_is_rejected(self):
        faces = set()
        for source, slot, cards in ((0, 1, KG), (0, 3, APART), (1, 0, KG)):
            for over in (0, 120, 240):
                for alpha in (.3, .5, .6, .65, .7, .75, .8):
                    frame = ghost(table(cards), source, slot, alpha, over=over)
                    self.assertIsNone(read(frame), (source, slot, over, alpha))
                    for row in recog.slot_report(frame):
                        faces.add(row['结果'])
        self.assertIn('与第 1 槽牌角明暗不一致', faces)      # 确有只靠新证据才拦下的重影

    def test_evenly_dimmed_twin_reads_like_a_dimmed_unique_card(self):
        for level in (.96, .92, .90):
            for cards in (KG, ('kG', 'qB')+KG[2:]):
                for slot in (0, 1):
                    frame = table(cards)
                    x = recog._slot_x(8, slot)
                    card = frame[805:980, x-16:x+79]
                    card[:] = (card*level).round()
                    self.assertEqual(read(frame), (cards, ()), (level, cards, slot))

    def test_upper_and_lower_corner_conflict_on_a_duplicate(self):
        for slot, up in ((0, False), (1, False), (0, True), (1, True)):
            with self.subTest(slot=slot, up=up):
                frame = table(KG, (slot,) if up else ())
                self.assertIsNotNone(read(frame))
                _corner(frame, recog._slot_x(8, slot), 'k', not up)
                self.assertIsNone(read(frame))

    def test_grey_cover_on_one_duplicate_never_borrows_the_other(self):
        for slot in (0, 1):
            cards = tuple(MASKED if i == slot else c for i, c in enumerate(KG))
            frame = table(KG)
            x = recog._slot_x(8, slot)
            frame[790:980, x-16:x+79] = 0
            y, u = np.indices((154, 83))
            grey = (102 + 40*np.sin(u*.35 + 1.5*np.sin(y*.14)))[..., None]
            frame[814:968, x-10:x+73] = grey
            self.assertEqual(read(frame), (cards, ()))
            # 灰纹只盖住一半、牌角还露着：两种证据冲突，整手不用。
            frame = table(KG)
            frame[880:968, x-10:x+73] = grey[66:]
            self.assertIsNone(read(frame))
            # 遮蔽牌不能成为目标。
            state, _ = step(table(KG), ('play', (1-slot,), '散证', 30))
            self.assertNotEqual(state['click'][0], recog.card_center_x(8, slot))

    def test_covered_corner_or_suit_of_a_duplicate_is_unread(self):
        for area in (np.s_[805:850, 640:680], np.s_[850:940, 645:740]):
            frame = table(KG)
            frame[area] = 200
            self.assertIsNone(read(frame))

    def test_hover_tilt_on_a_duplicate_is_still_read(self):
        # 单张倾斜能读出时，有没有同牌面的另一张不影响结果。
        single = tuple('jG 9G 7G 5R 4Y 4B 2R 2B'.split())
        twin = single[:4] + ('2R', '4B', '2R', '2B')
        for cards, slot in ((single, 4), (twin, 4)):
            frame = table(cards)
            x = recog._slot_x(8, slot)
            card = frame[790:980, x-28:x+83]
            card[:] = cv2.warpAffine(card, cv2.getRotationMatrix2D((65, 95), -6, 1), (111, 190))
            with self.subTest(cards=cards):
                self.assertEqual(recog._scan(frame, None, 8), (cards, ()))

    def test_unique_hands_never_reach_the_new_check(self):
        with patch.object(recog, '_twin_conflicts', new=lambda *a: self.fail('没有重复牌面时不应核对')):
            cards = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
            self.assertEqual(read(table(cards, (1, 2))), (cards, (1, 2)))

    def test_limits_are_pinned(self):
        base = (0, 0, 40, 240)
        for other, conflict in (((10, 0, 40, 240), False), ((11, 0, 40, 240), True), ((0, -10, 40, 240), False),
                                ((0, -11, 40, 240), True), ((0, 0, 60, 240), False), ((0, 0, 61, 240), True),
                                ((0, 0, 40, 220), False), ((0, 0, 40, 219), True),
                                ((0, 0, 45, 219), True), ((0, 0, 35, 210), False), ((0, 0, 35, 209), True)):
            with self.subTest(other=other):
                self.assertEqual(bool(recog._twin_conflict(base, other)), conflict)
                self.assertEqual(bool(recog._twin_conflict(other, base)), conflict)


class ThrownGoneTests(unittest.TestCase):
    def test_table(self):
        old = KG
        rest = ('tG', '9Y', '9G', '5G', '4G', '2G')
        for name, chosen, new, wanted in (
                ('全部换掉', (0, 1), ('aB', 'qR')+rest, True),
                ('打第一张，另一张留下', (0,), ('aB', 'kG')+rest, True),
                ('打第二张，另一张留下', (1,), ('aB', 'kG')+rest, True),
                ('只换了一张', (0, 1), ('aB', 'kG')+rest, False),
                ('打一张和别的，别的还没换', (0, 2), ('aB', 'kG')+rest, False),
                ('打一张和别的，又来同一张', (0, 2), ('aB', 'kG', 'kG')+rest[1:], False),
                ('整手一样', (0, 1), old, False),
                ('打一张来同一张', (0,), old, False),
                ('留下的那张也不见了', (0,), ('aB', 'qR')+rest, False),
                ('留下的那张变成灰纹', (0,), ('aB', MASKED)+rest, False)):
            with self.subTest(name):
                self.assertEqual(thrown_gone(old, chosen, new), wanted)

    def test_unique_hands_follow_exactly_the_old_rule(self):
        rng = random.Random(196)
        deck = [r+s for r in RANKS for s in 'RYGB']
        seen = Counter()
        for _ in range(5000):
            size = rng.choice((8, 9, 11))
            old = rng.sample(deck, size)
            chosen = tuple(sorted(rng.sample(range(size), rng.randint(1, 5))))
            new = list(old)
            for i in rng.sample(chosen, rng.randint(0, len(chosen))):     # 换掉一部分，或全部
                new[i] = rng.choice(deck)
            if rng.random() < .3:
                new[rng.randrange(size)] = rng.choice(deck+[MASKED])       # 读错一张
            wanted = not any(old[i] in new for i in chosen)
            self.assertEqual(thrown_gone(tuple(old), chosen, tuple(new)), wanted)
            seen[wanted] += 1
        self.assertGreater(min(seen.values()), 500)


def reference(cards):
    """逐条按牌型定义计算，不与实现共用代码。返回 (牌型, 分数)。"""
    order = {r: i+2 for i, r in enumerate('23456789TJQKA')}
    n = sorted((order[c[0].upper()] for c in cards), reverse=True)
    same = sorted((n.count(v) for v in set(n)), reverse=True)
    suited = len(cards) == 5 and all(c[1] == cards[0][1] for c in cards)
    run = n == [14, 5, 4, 3, 2] or n == list(range(n[0], n[0]-5, -1))
    points = lambda values: sum(11 if v == 14 else 10 if v > 10 else v for v in values)
    many = [v for v in n if n.count(v) > 1]
    for name, fits, used in (
            ('族中秘闻', suited and run, n), ('四家族', same[0] == 4, many), ('三二互证', same == [3, 2], n),
            ('同族', suited, n), ('连环', run, n), ('三方', same[0] == 3, many), ('双发', same[:2] == [2, 2], many),
            ('成对', same[0] == 2, many), ('散证', True, n[:1])):
        if fits:
            base, times = {'族中秘闻': (100, 10), '四家族': (80, 8), '三二互证': (60, 6), '同族': (50, 6),
                           '连环': (40, 4), '三方': (40, 3), '双发': (40, 2), '成对': (30, 2), '散证': (10, 1)}[name]
            return name, (base+points(used))*times


def random_hand(rng, size, *, masked=False):
    """至少一对同牌面的牌，按点数排序；偶尔出现三张以上相同或五张同点数。"""
    deck = [r+s for r in RANKS for s in 'RYGB']
    if rng.random() < .25:
        few = rng.sample(RANKS, 3)
        deck = [c for c in deck if c[0] in few]
    hand = rng.sample(deck, min(size-1, len(deck), rng.randint(3, size-1)))
    while len(hand) < size:
        hand.append(rng.choice(hand))
    hand.sort(key=lambda c: (-RANKS.index(c[0]), c[1]))
    if masked:
        for i in rng.sample(range(size), rng.randint(0, 2)):
            hand[i] = MASKED
    return tuple(hand)


class DuplicateStrategyTests(unittest.TestCase):
    def check(self, cards, result, discards):
        action, chosen, kind, points = result
        self.assertTrue(1 <= len(chosen) <= 5 and len(set(chosen)) == len(chosen), result)
        self.assertTrue(all(0 <= i < len(cards) and cards[i] != MASKED for i in chosen), result)
        self.assertTrue(action == 'play' or discards, result)
        picked = [cards[i] for i in chosen]
        self.assertFalse(len(picked) == 5 and len({c[0] for c in picked}) == 1 and action == 'play')
        if action == 'play':
            self.assertEqual((kind, points), reference(picked), (cards, result))

    def test_reported_hand_in_every_policy(self):
        for policy in POLICIES:
            for cards in (KG, APART):
                for plays, discards, needed in ((4, 4, 8000), (4, 0, 8000), (1, 1, 900), (1, 0, 5000), (2, 0, 700),
                                                (3, 2, 300), (4, 4, None)):
                    with self.subTest(policy=policy, cards=cards, plays=plays, discards=discards, needed=needed):
                        s = Strategy()
                        s.policy = policy
                        s.target, s.round = needed, '3/12'
                        self.check(cards, s.decide(cards, discards, plays, needed, {}), discards)
        # 两张绿 K 都参与计分时给出两个不同的牌位。
        self.assertEqual(rules.choose(('kG', 'kG', 'tR', '9Y', '8B', '5G', '4R', '2B'), 0, 1)[1], (0, 1))

    def test_random_hands_all_policies(self):
        rng = random.Random(1960)
        with patch.object(es_play, 'N', 6):
            for turn in range(90):
                size = rng.choice((8, 9, 11))
                cards = random_hand(rng, size, masked=True)
                if len(cards)-cards.count(MASKED) < 5:
                    continue
                plays, discards = rng.randint(1, 4), rng.randint(0, 4)
                needed = rng.choice((200, 700, 1500, 9000))
                s = Strategy()
                s.policy = POLICIES[turn % 3]
                s.target, s.round = needed, rng.choice(('12/12', '2/12'))
                s.seen = [convert(rng.choice(RANKS)+rng.choice('RYGB')) for _ in range(rng.randint(0, 30))]
                with self.subTest(cards=cards, policy=s.policy, plays=plays, discards=discards, needed=needed):
                    self.check(cards, s.decide(cards, discards, plays, needed, {}), discards)

    def test_scores_equal_the_reference_for_every_combination(self):
        rng = random.Random(7)
        for _ in range(60):
            cards = random_hand(rng, 8)
            five = {ix for ix in combinations(range(8), 5) if len({cards[i][0] for i in ix}) == 1}
            solved = advise.solve(list(map(convert, cards)))
            self.assertEqual({tuple(i-1 for i in c['位置']) for c in solved},
                             {ix for n in range(1, 6) for ix in combinations(range(8), n)} - five)
            for c in solved:
                picked = [cards[i-1] for i in c['位置']]
                self.assertEqual((c['牌型'], c['分数']), reference(picked), picked)
                slots = advise.scoring_slots(c)
                self.assertEqual(len(set(slots)), len(c['计分牌']))
                self.assertLessEqual(set(slots), set(c['位置']))
                self.assertEqual(Counter(convert(cards[i-1]) for i in slots), Counter(c['计分牌']))
                self.assertEqual(rules.score(picked)[:2], reference(picked))
                counted = rules.score(picked)[2]
                self.assertEqual(len(set(counted)), len(counted))
            for needed in (None, 400):
                self.check(cards, rules.choose(cards, 0, 1, needed), 0)
                best = max(reference([cards[i] for i in ix])[1] for n in range(1, 6)
                           for ix in combinations(range(8), n) if ix not in five)
                self.assertEqual(rules.choose(cards, 0, 1, needed)[3], best)

    def test_five_of_a_rank_is_never_offered_or_scored(self):
        cards = ('kG', 'kG', 'kR', 'kB', 'kY', '5G', '4G', '2G')
        with self.assertRaises(ValueError):
            rules.score(cards[:5])
        for policy in POLICIES:
            for plays, discards in ((1, 0), (4, 4), (1, 1)):
                s = Strategy()
                s.policy, s.target = policy, 9000
                result = s.decide(cards, discards, plays, 9000, {})
                self.check(cards, result, discards)
        self.assertEqual(rules.choose(cards, 0, 1)[:3], ('play', (0, 1, 2, 3), '四家族'))
        self.assertEqual(rules.choose(('kG',)*5+(MASKED,)*3, 0, 1)[:3], ('play', (0, 1, 2, 3), '四家族'))

    def test_simulated_hands_never_lose_a_card(self):
        # 模拟换牌：打出两张相同的牌中的一张，另一张须留下，手牌张数不变。
        self.assertEqual(advise.without(('KF', 'KF', '9M'), ['KF']), ['KF', '9M'])
        self.assertEqual(advise.without(('KF', 'KF', '9M'), ('KF', 'KF')), ['9M'])
        real, sizes = rollout.proposals, set()

        def watched(hand, owned):
            sizes.add(len(hand))
            for combo in real(hand, owned):
                self.assertLessEqual(len(combo), 5)
                self.assertFalse(advise.five_alike(combo))
                self.assertFalse(Counter(combo) - Counter(hand))
                yield combo
        rng = random.Random(5)
        with patch.object(rollout, 'proposals', new=watched), patch.object(es_play, 'N', 4):
            for _ in range(8):
                cards = list(map(convert, random_hand(rng, 8)))
                st = dict(plays=3, disc=2, levels={}, knowers=[], seen=[], money=10, cur_round='2/12')
                for choose in (planner.choose, es_play.choose):
                    choose(cards, st, 1400)
        self.assertEqual(sizes, {8})

    def follow_up_hands(self, run):
        """用真实模拟跑 run，每次模拟记下后续三手（出牌 2 次、弃牌 2 次，目标极高，次数用尽才结束）。"""
        real, hands = rollout.proposals, []

        def watched(hand, owned):
            hands.append(hand)
            return real(hand, owned)
        with patch.object(rollout, 'proposals', new=watched):
            run()
        self.assertEqual(len(hands) % 3, 0)
        return [hands[i:i+3] for i in range(0, len(hands), 3)]

    def test_each_simulation_discards_only_the_unused_twin(self):
        # 六张绿牌，最小的两张相同，同族只用其中一张：下一次弃牌弃掉另一张，留下计分的五张，手牌始终八张。
        cards = ['KR', 'TF', '9F', '7F', '5F', '3M', '2F', '2F']
        st = dict(plays=2, disc=2, levels={}, knowers=[], seen=[], money=10, cur_round='2/12', last_play=False)
        need = 10**6
        choices = advise.solve(cards, st, discards=2)
        first = ['AM', 'QR', '8S', '6M', '4R', '3S']
        deck = first + [c for c in rollout.unseen(cards, st) if c not in first]
        single = rollout.evaluator(cards, st, need)
        reference = planner.choose(cards, st, need)

        def only_es():      # 参考行动用现成的，只记 E_s 自己的模拟
            with patch.object(planner, 'choose', new=lambda *a: reference):
                es_play.choose(cards, st, need)
        with patch.object(es_play, 'N', 40):
            for name, run in (
                    ('rollout', lambda: single(('discard', [1, 6], choices[0]), deck)),
                    ('planner', lambda: planner.choose(cards, st, need)),
                    ('es_play', only_es)):
                with self.subTest(name):
                    checked = 0
                    for one, two, three in self.follow_up_hands(run):
                        self.assertEqual({len(one), len(two), len(three)}, {8})
                        green = [c for c in one if c[1] == 'F']
                        ranks = Counter(c[0] for c in one)
                        if len(green) == 6 and green[-2:] == ['2F', '2F'] and sorted(ranks.values())[-2:] == [1, 2]:
                            self.assertEqual(two.count('2F'), 1, (one, two))
                            self.assertLessEqual(set(green), set(two))
                            checked += 1
                    self.assertGreater(checked, 0)

    def test_discard_candidates_release_the_unused_twin(self):
        # 六张绿牌含两张绿 K，同族只用其中一张：另一张可以弃掉。
        cards = ['KF', 'KF', 'TF', '9F', '5F', '4F', '3M', '2R']
        st = dict(plays=2, disc=1, levels={}, knowers=[], seen=[])
        used = dict(位置=[1, 3, 4, 5, 6], 出牌=['KF', 'TF', '9F', '5F', '4F'], 计分牌=['KF', 'TF', '9F', '5F', '4F'], 分数=1)
        found = [a for a in rollout.candidates(cards, st, ('play', [1], used), [used]) if a[0] == 'discard']
        self.assertEqual(sorted(found[0][1]), [1, 7, 8])

    def test_high_target_keeps_both_twins_and_counts_faces_left(self):
        seen = []
        real = rules._draw_keep

        def watched(cards, ranks, counted, **kw):
            seen.append((tuple(counted), kw['seen']))
            return real(cards, ranks, counted, **kw)
        s = Strategy()
        s.target = 8000
        s.seen = ['KF', 'QF', 'QF', '2R']       # 本回合已打出过绿 K，手里又有两张：牌面只算一次
        cards = ('kG', 'kG', 'tR', '8Y', '7B', '5B', '4R', '2Y')
        with patch.object(vine_plan, '_draw_keep', new=watched):
            action, chosen, _, _ = s.decide(cards, 2, 4, 8000, {})
        self.assertEqual(s.decision_trace['path'], 'high_target_heuristic')
        self.assertEqual(seen, [((0, 1), {'Y': 0, 'R': 1, 'B': 0, 'G': 1})])
        self.assertEqual(action, 'discard')
        self.assertFalse({0, 1} & set(chosen))

    def test_remaining_cards_never_negative(self):
        deck = [r+s for r in '23456789TJQKA' for s in 'MRSF']
        every = deck + deck[:9]                         # 含重复，超过 52 张
        self.assertEqual(rollout.unseen(every[:8], dict(seen=every)), [])
        self.assertEqual(len(rollout.unseen(['KF', 'KF', '9M'], dict(seen=['KF']))), 50)
        self.assertEqual(strategy.draw(['KF', 'KF', 'TF', '9M', '9F', '5F', '4F', '2F'],
                                       dict(seen=every, disc=2, plays=2, levels={}, knowers=[]), 900, 60), [])
        # 手里五张绿牌只有四种牌面：已见八种时还剩一种可补，已见九种时没有。
        cards = ('kG', 'kG', 'qR', '9G', '8B', '5G', '3Y', '2G')
        values = [RANKS.index(c[0])+2 for c in cards]
        self.assertEqual(sorted(rules._draw_keep(cards, values, 'counted', seen={'G': 8})), [0, 1, 3, 5])
        self.assertEqual(rules._draw_keep(cards, values, 'counted', seen={'G': 9}), 'counted')
        for cards in (('kG',)*4+('9Y', '8R', '5B', '2Y'), KG):
            for used in range(14):
                values = [RANKS.index(c[0])+2 for c in cards]
                keep = rules._draw_keep(cards, values, (0, 1), seen=dict.fromkeys('RYGB', used))
                self.assertEqual(len(set(keep)), len(keep))


class DuplicateTable(PixelTable):
    """初始不抬牌；plan 缺省时用真实策略。"""

    def __init__(self, hands, plan=None, *, policy=LOCAL_POLICY, **kw):
        super().__init__(hands, plan or {}, **kw)
        self.raised = ()
        self.real = not plan
        self.task.config['红藤出牌策略'] = policy

    def make_player(self):
        player = super().make_player()
        if self.real:
            player.strategy.decide = lambda *args: (self.decisions.append(args[0]), Strategy.decide(player.strategy, *args))[1]
        return player


def play(*slots):
    return ('play', slots, '散证', 30)


def discard(*slots):
    return ('discard', slots, '弃牌', 0)


class LoopTests(unittest.TestCase):
    def test_twins_after_play_and_discard(self):
        old = tuple('aY kG jG 9Y 9G 5Y 5Y 3G'.split())
        original = redeal.text_of

        def labels(scene_of):
            text = original(scene_of)

            def read_text(frame, task, box):
                if box == vine.PILE_BOX:
                    return f'{39-len(chosen)}/52' if game.deals else '39/52'
                return text(frame, task, box)
            return read_text

        for chosen, new in (
                ((0, 1, 2), tuple('jG tG 9Y 9G 6Y 5Y 5Y 3G'.split())),
                ((0, 1, 2), tuple('kG jG 9Y 9G 6Y 5Y 5Y 3G'.split())),
                ((0, 1, 2, 3, 4), old)):
            for make, key in ((play, PLAY_KEY), (discard, DISCARD_KEY)):
                with self.subTest(new=new, key=key), patch.object(redeal, 'text_of', new=labels):
                    game = DuplicateTable([old, new], {old: make(*chosen), new: make(*chosen)},
                                          max_inputs=len(chosen)+2)
                    self.assertIn('确认提示', game.run())
                    self.assertEqual(game.inputs, [*map(select, chosen), key, select(0)])
                    self.assertEqual(game.player.receipts, 1)
                    self.assertEqual(game.player.strategy.seen, [convert(old[i]) for i in chosen])
                    self.assertEqual(game.player.strategy.pile, 39-len(chosen))

    def test_each_selection_and_submit_happens_once(self):
        for cards, pair in ((KG, (0, 1)), (APART, (0, 3))):
            for make, key in ((play, PLAY_KEY), (discard, DISCARD_KEY)):
                for chosen in ((pair[0],), (pair[1],), pair):
                    with self.subTest(cards=cards, key=key, chosen=chosen):
                        new = tuple(sorted(('aB', 'qR')[:len(chosen)]))+tuple(
                            c for i, c in enumerate(cards) if i not in chosen)
                        t = DuplicateTable([cards, new], {cards: make(*chosen), new: play(0)},
                                           max_inputs=len(chosen)+2)
                        self.assertIn('确认提示', t.run())
                        self.assertEqual(t.inputs, [*map(select, chosen), key, select(0)])
                        self.assertEqual((t.receipts, t.player.receipts), (1, 1))

    def test_cancel_one_of_two_raised_duplicates(self):
        for left in (0, 1):
            t = DuplicateTable([KG, ('aB',)+KG[1:]], {KG: play(left)}, max_inputs=2)
            t.raised = (0, 1)
            t.run()
            self.assertEqual(t.inputs, [deselect(1-left), PLAY_KEY])

    def test_real_strategies_play_through_hands_with_duplicates(self):
        hands = [KG, APART, NEXT]
        for policy in POLICIES:
            with self.subTest(policy=policy), patch.object(es_play, 'N', 16):
                t = DuplicateTable(hands, policy=policy, max_inputs=9)
                # 只替换所选的牌：按真实决策换牌，补来的牌含重复。
                stock = ['aB', 'aB', 'qR', 'jB', '8R', '8R', '7Y', '6B', '3R', '3Y', 'tB', '2B', '2B', 'jB', 'aG',
                         '5R', '5R', '6Y', '4B', '3G']
                def deal(chosen, t=t):
                    t.next_phase = 'hand'
                    thrown = {t.cards[i] for i in chosen}
                    kept = [c for i, c in enumerate(t.cards) if i not in chosen]
                    new = [stock.pop(next(i for i, c in enumerate(stock) if c not in thrown)) for _ in chosen]
                    t.cards = tuple(sorted(kept+new, key=lambda c: (-RANKS.index(c[0]), c[1])))
                    t.raised = ()
                    t.deals += 1
                    t.redealt = True
                t.deal = deal
                self.assertIn('确认提示', t.run())
                self.assertGreaterEqual(len(t.submits()), 1)
                self.assertEqual(t.receipts, t.deals)

    def run_after(self, chosen, new, *, make=discard, **kw):
        t = DuplicateTable([KG, new], {new: play(7), KG: make(*chosen)}, max_inputs=len(chosen)+2, **kw)
        return t, t.run()

    def test_half_replaced_hand_is_never_a_receipt(self):
        # 换牌途中先补上几张，所选的牌还剩几张：不确认、不点击，等换完再继续。没有重复牌时也一样。
        U = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
        for old, chosen, half, new in (
                (U, (0, 1), ('aB', 'kG')+U[2:], ('aB', 'kR')+U[2:]),
                (U, (0, 1, 2), ('aB', 'kG', 'qB')+U[3:], ('aB', 'kR', 'qR')+U[3:]),
                (U, (6, 7), ('aR', 'aB')+U[1:7], ('aR', 'aB', 'kG', 'qB', 'jY', 'tR', '9B', '6B')),
                (KG, (0, 1), ('aB',)+KG[1:], ('aB', 'qR')+KG[2:]),
                (KG, (0, 2), ('aB', 'kG', 'tG')+KG[3:], ('aB', 'kG', 'qR')+KG[3:])):
            for hold in (2, 3, 12):
                for make, key in ((play, PLAY_KEY), (discard, DISCARD_KEY)):
                    with self.subTest(old=old, chosen=chosen, hold=hold, key=key):
                        seen = []

                        def partial(t):
                            if t.deals == 1 and t.hand_frame is not None and t.hand_frame <= hold:
                                seen.append((t.receipts, len(t.inputs)))
                                return scene(table(half, (), t.plays, t.discards), half, score=f'我方{t.score}对方{t.target}')
                        t = DuplicateTable([old, new], {half: discard(5), new: discard(4), old: make(*chosen)},
                                           max_inputs=len(chosen)+2, fault=partial)
                        self.assertIn('确认提示', t.run())
                        self.assertEqual(t.inputs, [*map(select, chosen), key, select(4)])
                        self.assertEqual(set(seen), {(0, len(chosen)+1)})
                        self.assertEqual(t.receipts, 1)

    def test_slow_frames_and_a_late_deal(self):
        U = ('aR', 'kG', 'qB', 'jY', 'tR', '9B', '8G', '7Y')
        for old, new in ((U, ('aB', 'kR')+U[2:]), (KG, ('aB', 'qR')+KG[2:])):
            for slow, after in ((.8, 2), (0, 17), (.4, 17)):
                with self.subTest(old=old, slow=slow, after=after):
                    t = DuplicateTable([old, new], {old: discard(0, 1), new: discard(4)}, max_inputs=4, deal_after=after)
                    t.on_capture = lambda h: setattr(h.clock, 'now', h.clock.now+slow)
                    self.assertIn('确认提示', t.run())
                    self.assertEqual((t.inputs, t.receipts), ([select(0), select(1), DISCARD_KEY, select(4)], 1))

    def test_identical_face_without_pile_stops_like_before(self):
        # 没读到牌堆，无法区分补回同牌和旧牌尚未离手。到期停止，不确认、不重发。
        t, result = self.run_after((0, 1), NEXT)
        self.assertEqual((t.submits(), t.receipts), ([DISCARD_KEY], 0))
        self.assertIn('画面未恢复', result)
        self.assertLess(t.clock.now-t.submitted_at, 30.5)

    def test_old_hand_dropping_with_the_new_count_is_not_a_receipt(self):
        # 次数已扣、旧牌先落下，随后才换牌。
        for chosen in ((0,), (0, 1), (0, 2)):
            with self.subTest(chosen=chosen):
                new = tuple(sorted(('aB', 'qR')[:len(chosen)]))+tuple(c for i, c in enumerate(KG) if i not in chosen)
                seen = []

                def old_first(t, seen=seen):
                    if t.deals == 1 and t.hand_frame is not None and t.hand_frame <= 12:
                        seen.append(t.receipts)
                        return scene(table(KG, (), t.plays, t.discards), KG, score=f'我方{t.score}对方{t.target}')
                t, result = self.run_after(chosen, new, fault=old_first)
                self.assertIn('确认提示', result)
                self.assertEqual(set(seen), {0})
                self.assertEqual((len(t.submits()), t.receipts), (1, 1))

    def test_undecidable_identical_hand_stops_within_the_existing_limit(self):
        # 没读到牌堆时，整手一样，单凭次数和分数变化不能确认。
        t, result = self.run_after((0, 1), KG, make=play)
        self.assertEqual((t.submits(), t.receipts), ([PLAY_KEY], 0))
        self.assertIn('画面未恢复', result)
        self.assertLess(t.clock.now-t.submitted_at, 30.5)

    def test_user_raising_the_other_duplicate_is_not_submitted(self):
        # 选好第一张后，玩家改抬了另一张同牌面的牌：按牌位发现不一致，先纠正或停止，不会按「牌面相同」提交。
        t = DuplicateTable([KG, ('aB',)+KG[1:]], {KG: play(0)}, max_inputs=6)
        def takeover(h):
            if h.inputs == [select(0)] and h.raised == (0,) and h.native.__dict__.get('point'):
                h.raised = (1,)
        t.before_click = takeover
        with self.assertRaisesRegex(RuntimeError, '未提交'):
            t.run()
        self.assertEqual(t.inputs, [select(0)])


class ReplaySlotTests(unittest.TestCase):
    def test_slots_before_and_after_without_faces_or_names(self):
        with tempfile.TemporaryDirectory() as folder:
            for i, frame in enumerate((table(KG), table(APART, (3,)), ghost(table(KG), 0, 1, .8, over=240))):
                cv2.imwrite(str(Path(folder, f'private-{i}.png')), frame)
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(replay.main(['vine-table', folder], features=FEATURES), 0)
        text = out.getvalue()
        for secret in ('private', folder, *KG):
            self.assertNotIn(secret, text)
        rows = json.loads(text)['images']
        first = rows[0]['牌位']
        self.assertEqual([s['改后'] for s in first], ['已读出']*8)
        self.assertEqual([s['改前'] for s in first],
                         ['已读出', '拒绝：与第 1 槽牌面相同']+['未读到（整手已拒绝）']*6)
        self.assertEqual((rows[0]['改前']['原因'], rows[0]['改后']['判定']), ('手牌未读全', '牌桌已确认'))
        self.assertEqual([s.get('同牌面') for s in rows[1]['牌位']], [None]*3+[1]+[None]*3+[3])
        self.assertEqual([s['槽'] for s in rows[1]['牌位'] if s['抬起']], [4])
        self.assertEqual(rows[2]['牌位'][1]['改后'], '与第 1 槽牌角明暗不一致')
        self.assertEqual(rows[2]['改后']['原因'], '手牌未读全')
        self.assertEqual((rows[2]['牌位'][1]['依据'], rows[2]['牌位'][1]['抬起']), ('未采用', None))

    def test_disagreeing_template_reading_is_explained(self):
        # 模板匹配与牌角读法不一致：整手判定为未读全时，牌位须指出是哪一槽。
        class Blind(type(FEATURES)):
            def find_feature(self, frame, name, threshold=0, x=0, **kw):
                if name == 'sp_auto_vine_r9' and round(x*1920) == recog._slot_x(8, 4)-33:
                    return []
                return super().find_feature(frame, name, threshold=threshold, x=x, **kw)
        report = replay.table_report([(0, table(KG))], Blind())
        row = report['images'][0]
        self.assertEqual(row['改后']['原因'], '手牌未读全')
        self.assertEqual([s['改后'] for s in row['牌位']], ['已读出']*4+['牌角两种读法不一致']+['已读出']*3)


if __name__ == '__main__':
    unittest.main()
