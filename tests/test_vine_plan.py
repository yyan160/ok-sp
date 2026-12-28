"""牌桌独立策略与回执。部分局面取自 silverpalace-auto/test_strategy.py（低位 A 见 7cd3ef67）、
test_planner.py，Copyright (c) 2026 Gloaming02，MIT，见 licenses/silverpalace-auto-MIT.txt。
"""
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from src.daily_flow.modules import vine
from src.daily_flow.modules.vine_plan import (
    CLASSIC_POLICY, ES_POLICY, HIGHSCORE_POLICY, LOCAL_POLICY, Strategy, check_action, convert, read_scores, read_round,
)
from src.daily_flow.modules.vine_shop import Offer
from src.daily_flow.vine_engine import advise, planner, rollout, score
from tests.test_vine_recog import _frame, _hit, _corner


class LowAceTests(unittest.TestCase):
    def test_low_ace_straight_and_skip(self):
        st = dict(knowers=[dict(id='named', name='跳跃')], levels={}, plays=4, disc=3, seen=[])
        for hand, kind in (('AM 2R 3S 4F 5M', '连环'), ('AM 2M 3M 4M 5M', '族中秘闻')):
            with self.subTest(hand=hand):
                self.assertEqual(score.classify(hand.split()), kind)
        for hand, kind in (('AM 3R 4S 5F 6M', '连环'), ('AM 3M 5M 7M 9M', '族中秘闻')):
            with self.subTest(hand=hand):
                self.assertEqual(advise.evaluate(hand.split(), st)['牌型'], kind)

    def test_ace_points_and_straight_limits(self):
        for hand, kind, points in (('aY 2R 3B 4G 5Y', '连环', 260), ('aY 2Y 3Y 4Y 5Y', '族中秘闻', 1250),
                                   ('aY 3R 4B 5G 6Y', '散证', 21), ('aY 3Y 5Y 7Y 9Y', '同族', 510),
                                   ('qY kR aB 2G 3Y', '散证', 21), ('kY aR 2B 3G 4Y', '散证', 21),
                                   ('tY jR qB kG aY', '连环', 364)):
            with self.subTest(hand=hand):
                cards = hand.split()
                self.assertEqual(vine.score(cards)[:2], (kind, points))
                result = advise.evaluate(list(map(convert, cards)), dict(knowers=[], levels={}))
                self.assertEqual((result['牌型'], result['分数']), (kind, points))

    def test_keep_low_ace_draw(self):
        hand = 'aY kR 9B 8G 7Y 4G 3B 2R'.split()
        for policy in (LOCAL_POLICY, CLASSIC_POLICY, ES_POLICY):
            with self.subTest(policy=policy):
                s = Strategy()
                s.policy = policy
                self.assertEqual(s.decide(hand, 1, 1, 225, {})[:2], ('discard', (1, 2, 3, 4)))

    def test_high_target_keeps_low_ace_draw(self):
        hand = 'aY kR 9B 8G 7Y 4G 3B 2R'.split()
        self.assertEqual(Strategy().decide(hand, 3, 4, 1500, {})[:2], ('discard', (1, 2, 3, 4)))

    def test_low_ace_proposals(self):
        for hand, owned, run in (('AM KR QS 8F 5M 4F 3S 2R', set(), 'AM 5M 4F 3S 2R'),
                                 ('AM KM QS 8F 5M 4M 3M 2M', set(), 'AM 5M 4M 3M 2M'),
                                 ('AM KR QS JF 9R 7M 5M 3M', {'跳跃'}, 'AM 9R 7M 5M 3M')):
            with self.subTest(hand=hand):
                self.assertIn(tuple(run.split()), rollout.proposals(tuple(hand.split()), owned))

    def test_tied_kickers_leave_low_ace_draw(self):
        cards = 'AM KR KS 9F 6M 4F 3S 2R'.split()
        st = dict(plays=2, disc=0, knowers=[], levels={})
        choices = advise.solve(cards, st)
        moves = rollout.kicker_moves(cards, st, choices, ('play', [2, 3], choices[0]))
        self.assertIn([2, 3, 4, 5], [move['位置'] for move in moves])


class VinePlanTest(unittest.TestCase):
    def test_kulati_saves_slots_and_clues_for_flushes(self):
        s = Strategy()
        s.role, s.round = 6, '4/14'
        ally = Offer('同盟', (0, 0), 20, (0, 0), (894, 475), 5, 'white', '同盟', 0, capacity=5)
        crown = replace(ally, name='加冕', kind='加冕')
        pair = Offer('成对', (15, 2), 20, (540, 0), (1434, 475),
                     name='琥珀拉格', description='提升成对等级,+15传闻+2可信度')
        flush = replace(pair, kind='同族', name='同心拉格', delta=(15, 3),
                        description='提升同族等级,+15传闻+3可信度')
        for policy in (ES_POLICY, HIGHSCORE_POLICY):
            s.policy = policy
            with self.subTest(policy=policy):
                self.assertIsNone(s.prefer([ally, pair]))
                self.assertEqual(s.prefer([crown, flush]), flush)
                for name in ('金月之冠', '长风之冠', '亲与爱', '血亲之冠', '饱和集'):
                    card = replace(ally, kind=name, name=name)
                    self.assertEqual(s.prefer([crown, card]), card)
                boosted = replace(ally, description='宿命 狡猾：可信度+10')
                self.assertEqual(s.prefer([boosted]), boosted)
                self.assertEqual(s.prefer([crown, replace(flush, delta=(15, 2))]), crown)
                self.assertIsNone(s.prefer([replace(ally, name='金月之冠', owned=5)]))
                s.round = '13/14'
                self.assertEqual(s.prefer([pair]), pair)
                self.assertEqual(s.prefer([crown, flush]), flush)
                s.round = '4/14'
        for role, policy, number in ((2, ES_POLICY, '4/14'), (6, CLASSIC_POLICY, '4/14'),
                                     (6, ES_POLICY, None), (6, HIGHSCORE_POLICY, '4/12')):
            s.role, s.policy, s.round = role, policy, number
            self.assertEqual(s.prefer([ally, pair]), ally)

    def test_kulati_checks_upgrade_effect_when_name_is_misread(self):
        s = Strategy()
        pair = Offer('成对', (15, 2), 20, (0, 0), (894, 475),
                     name='琥伯拉格', description='提升成对等级,+15传闻+2可信度')
        flush = Offer('同族', (15, 3), 20, (540, 0), (1434, 475),
                      name='同芯拉格', description='提升同族等级,+15传闻+3可信度')
        wrong = replace(flush, delta=(15, 2), description='提升同族等级,+15传闻+2可信度')
        verified = replace(pair, name='琥珀拉格')
        for policy in (ES_POLICY, HIGHSCORE_POLICY):
            with self.subTest(policy=policy):
                s.role, s.policy, s.round = 6, policy, '12/14'
                self.assertEqual(s.prefer([pair, flush]), flush)
                self.assertIsNone(s.prefer([pair]))
                self.assertIsNone(s.prefer([wrong]))
                s.round = '13/14'
                self.assertIsNone(s.prefer([pair, flush]))
                self.assertEqual(s.prefer([flush, verified]), verified)
                s.role, s.round = 2, '4/14'
                self.assertEqual(s.prefer([pair, flush]), pair)
        for policy in (CLASSIC_POLICY, LOCAL_POLICY):
            s.role, s.policy, s.round = 6, policy, '4/14'
            self.assertEqual(s.prefer([pair, flush]), pair)

    def test_kulati_counts_both_copies_when_choosing_a_suit(self):
        s = Strategy()
        s.role = 6
        for hand, seen in (('aY kY qY 9Y 8G 6G 4G 2G', ['AM']),
                           ('aY aY qY 9Y 8G 6G 4G 2G', ['2M', '2M', '3F'])):
            s.seen = seen
            # 两边各有四张，月亮已多用一张。即使手里还有同牌，也应留羽毛。
            for need in (8000, None):
                with self.subTest(hand=hand, need=need):
                    self.assertEqual(s.decide(hand.split(), 2, 1, need, {})[:2],
                                     ('discard', (0, 1, 2, 3)))

    def test_lauren_does_not_wait_for_a_missing_face_card(self):
        s = Strategy()
        s.role = 3
        s.seen = '2M 3M 4M 5M 6M 8M'.split()
        # 十张月亮全见过了，改留 7、8、9、10 等顺子。
        for need in (8000, None):
            with self.subTest(need=need):
                self.assertEqual(s.decide('aY tY 9Y 8G 7Y 5B 4R 2R'.split(), 2, 1, need, {})[:2],
                                 ('discard', (0, 5, 6, 7)))

    def test_shop_excludes_only_effects_missing_from_the_recognised_deck(self):
        s = Strategy()
        s.policy, s.round = CLASSIC_POLICY, '4/14'
        faces = ('加冕', '上流阶层', '首秀', '安可')
        suits = ('血蔷之冠', '霜雪之冠', '金月之冠', '长风之冠')
        for role, blocked in ((3, faces), (6, suits[:2]), (None, ())):
            s.role = role
            for name in faces + suits:
                offer = Offer(name, (0, 0), 15, (0, 0), (894, 475), 8, 'white', name, 0, capacity=5)
                with self.subTest(role=role, name=name):
                    self.assertEqual(s.prefer([offer]), None if name in blocked else offer)

    def test_last_shop_spends_reserve_and_refreshes_only_with_an_upgrade_left(self):
        s = Strategy()
        flush = Offer('同族', (15, 3), 3, (0, 0), (894, 475),
                      name='同心拉格', description='提升同族等级,+15传闻+3可信度')
        for role, total in ((2, 8), (3, 14), (4, 12), (5, 10), (6, 16), (None, 8)):
            for policy in (CLASSIC_POLICY, ES_POLICY):
                s.role, s.policy = role, policy
                with self.subTest(role=role, total=total, policy=policy):
                    s.round = f'{total-1}/{total}'
                    self.assertEqual(s.shop_round(), total-1)
                    self.assertEqual(s.prefer([flush]), flush)
                    self.assertTrue(s.should_refresh(7, 4, 0))
                    self.assertTrue(s.should_refresh(8, 5, 1))
                    self.assertFalse(s.should_refresh(6, 4, 0))
                    self.assertFalse(s.should_refresh(8, 5, 0))
                    self.assertFalse(s.should_refresh(20, 5, 2))
                    for number in (None, '0/1', f'{total}/{total}', f'{total-2}/{total}'):
                        s.round = number
                        self.assertIsNone(s.prefer([flush]))
                        # 边沁的牌组没有利息，不用留。
                        self.assertEqual(s.should_refresh(8, 4, 0), role == 4 and number == f'{total-2}/{total}')

    def test_last_shop_compares_all_verified_upgrades_and_skips_seals(self):
        s = Strategy()
        s.role, s.round = 3, '13/14'
        s.played.update({'成对': 5, '双发': 4, '同族': 3})
        flush = Offer('同族', (15, 3), 8, (0, 0), (894, 475),
                      name='同心拉格', description='提升同族等级,+15传闻+3可信度')
        crown = Offer('储君之冠', (0, 0), 8, (540, 0), (1434, 475), 5, 'white', '储君之冠', 0,
                      description='普通计分时,每有1张未强化的传闻+3传闻+2可信度', capacity=5)
        seal = replace(crown, category='red', name='献礼')
        for policy in (LOCAL_POLICY, CLASSIC_POLICY, ES_POLICY):
            s.policy = policy
            self.assertEqual(s.prefer([crown, flush]), flush)
            self.assertIsNone(s.prefer([seal, replace(crown, owned=5), replace(flush, delta=(15, 2)),
                                        replace(flush, name='未识别')]))

    def test_role_one_shop_decisions_match_bba7277e(self):
        pair = Offer('成对', (15, 2), 12, (0, 0), (894, 475),
                     name='琥珀拉格', description='提升成对等级,+15传闻+2可信度')
        other = replace(pair, name='双料拉格', kind='双发', delta=(20, 2),
                        description='提升双发等级,+20传闻+2可信度')
        flush = replace(pair, name='同心拉格', kind='同族', delta=(15, 3),
                        description='提升同族等级,+15传闻+3可信度')
        face = Offer('加冕', (0, 0), 12, (540, 0), (1434, 475), 6, 'white', '加冕', 0, capacity=5)
        moon = replace(face, kind='金月之冠', name='金月之冠')
        # 同一货架在旧版的选择，依次为上游经典、E_s 和是否更换。
        for number, money, offers, classic, es, refresh in (
                ('1/14', 24, [other], None, None, True),
                ('2/14', 12, [pair, face], pair, face, False),
                ('11/14', 18, [other, pair], pair, pair, False),
                ('12/14', 13, [face], face, face, True),
                ('13/14', 7, [other], other, other, True),
                ('13/14', 12, [flush, moon], moon, moon, True),
                ('7/8', 7, [other], other, other, False)):
            for policy, expected in ((CLASSIC_POLICY, classic), (ES_POLICY, es)):
                with self.subTest(number=number, money=money, policy=policy):
                    s = Strategy()
                    s.role, s.policy, s.round, s.round_shape = 1, policy, number, (8, 4, 3)
                    s.played.update({'成对': 5, '双发': 4, '同族': 3})
                    buy = s.prefer([replace(o, clues=money) for o in offers])
                    self.assertEqual(buy, expected and replace(expected, clues=money))
                    self.assertEqual(s.should_refresh(money, 4, 0), refresh)

    def test_known_cards_and_effect_order(self):
        self.assertEqual(list(map(convert, 'aY tR kG 8B'.split())), ['AM', 'TR', 'KF', '8S'])
        st = dict(levels={}, knowers=[dict(id='named', name=n)
                                     for n in ('上流阶层', '加冕', '饱和集', '首秀')])
        st['knowers'][2]['red'] = 4
        st['knowers'][3]['joy'] = 1.5
        self.assertEqual(advise.evaluate(['QS'], st)['分数'], 900)
        st.update(enhanced=True, levels={'同族': [125, 21]}, knowers=[
            dict(id='named', name='节俭', joy=1.5), dict(id='alliance', name='同盟'),
            dict(id='named', name='饱和集', red=36), dict(id='named', name='孪生之冠'),
            dict(id='named', name='二进之冠')])
        result = advise.evaluate('AS AF KS 6F 4F'.split(), st, discards=3)
        self.assertEqual((result['牌型'], result['分数']), ('同族', 20878))

    def test_confirmed_five_same_suit_is_played_even_on_last_play_with_swaps_left(self):
        cards = 'aB kB 9B 6B 2B jR 4Y ??'.split()
        for knowers in ([], [dict(id='named', name='节俭', joy=1.5)]):
            s = Strategy()
            s.knowers = knowers
            self.assertEqual(s.decide(cards,3,1,18691,{})[:3],('play',(0,1,2,3,4),'同族'))

    def test_two_plays_save_scoring_cards_for_last_stand(self):
        cards = 'aB aY aR kB kG 8Y 6R 3G'.split()
        self.assertEqual(vine.choose(cards, 0, 2, 1100)[2:], ('三二互证', 678))
        s = Strategy()
        s.knowers = [dict(id='named', name='最后一战')]
        first = s.decide(cards, 0, 2, 1100, {})
        self.assertEqual(first[0], 'play')
        self.assertTrue(set(first[1]).isdisjoint(range(5)))
        last = s.decide(cards, 0, 1, 1100, {})
        self.assertEqual(last[2:], ('三二互证', 2034))

    def test_reproducible_mc_uses_remaining_deck(self):
        cards = 'AM KR KF TS 7R 6M 3R 3S'.split()
        st = dict(plays=3, disc=3, seen=['AS'], levels={}, knowers=[], cur_round='4/14',
                  money=9, enhanced=True)
        before = deepcopy(st)
        self.assertTrue(set(rollout.unseen(cards, st)).isdisjoint(cards + ['AS']))
        stats = Counter()
        result = planner.plan(cards, st, 1500, stats)
        self.assertGreaterEqual(stats['samples'], 64)
        self.assertEqual(result, planner.choose(cards, st, 1500))
        self.assertEqual(st, before)
        self.assertEqual(result[0], 'discard')
        check_action(result[0], result[1], 8, 3)

    def test_record_growth_on_verified_play_only(self):
        p = vine.Player()
        s = p.strategy
        booster = Offer('双射之冠', (0, 0), 19, (540, 0), (1434, 475), 5,
                        'white', '双射之冠', 2, description='成对+8可信度')
        item = Offer('散证', (10, 2), 19, (0, 222), (894, 697),
                     name='孤独拉格', description='提升散证等级,+10传闻+2可信度')
        self.assertEqual(s.prefer([item, booster]), booster)
        self.assertEqual(s.knowers, [])
        self.assertIsNone(s.prefer([replace(booster, owned=5)]))
        s.bought(booster)
        self.assertEqual(s.money, 14)
        self.assertEqual(s.prefer([item, booster]), item)
        self.assertEqual(len(s.knowers), 1)
        hand = dict(cards='aB aY kR qB tY 8R 6Y 2G'.split(), action='play',
                    choice=(0, 1), discards=3, plays=3)
        p.confirm_hand(dict(hand, action='discard', choice=(7,)))
        self.assertNotIn('red', s.knowers[0])
        p.confirm_hand(hand)
        self.assertEqual(s.knowers[0]['red'], 8)
        self.assertEqual(s.seen, ['2F', 'AS', 'AM'])
        p.new_round()
        self.assertEqual(s.seen, [])
        self.assertEqual(s.played, {'成对': 1})
        self.assertEqual(s.knowers[0]['red'], 8)
        self.assertEqual(vine.Player().strategy.knowers, [])

    def test_invalid_action_and_masked_card(self):
        for a, ii in [('play', [0]), ('play', [9]), ('play', [1, 1]), ('play', [True]),
                      ('play', []), ('discard', [2]), ('unknown', [1])]:
            with self.assertRaises(ValueError):
                check_action(a, ii, 8, 0)
        result = Strategy().decide('aB kR ?? 9B 8B 7B 4G 2R'.split(), 1, 3, 1000, {})
        self.assertEqual(result[:2], ('discard', (1, 6, 7)))
        with self.assertRaises(ValueError):
            Strategy().decide('aB kR ?? 9B 8B ?? ?? ??'.split(), 1, 3, 1000, {})

    def test_masked_pair_upgrade_does_not_spend_plays_below_pace(self):
        cards = '?? kB kG qG 9G 7G 5R 2Y'.split()
        levels = {'成对': (45, 4)}
        self.assertEqual(vine.choose(cards, 4, 4, 2200, levels)[0], 'play')
        self.assertEqual(Strategy().decide(cards, 4, 4, 2200, levels)[:2], ('discard', (1,6,7)))
        s = Strategy()
        s.knowers = [dict(id='named', name='二进之冠')]
        self.assertEqual(s.decide(cards, 4, 4, 1100, levels), ('play', (1,2), '成对', 1235))

    def test_spent_suit_changes_high_target_discard_without_touching_hidden_slot(self):
        cards = 'aB aR ?? jY jR 8R 5B 2G'.split()
        s = Strategy()
        self.assertEqual(s.decide(cards, 4, 4, 1650, {})[:2], ('discard', (0,3,6,7)))
        s.seen = ['KR','QR','TR','9R','7R','6R']
        self.assertEqual(s.decide(cards, 4, 4, 1650, {})[:2], ('discard', (5,6,7)))

    def test_ocr_reuse_only_for_identical_digits_during_selection(self):
        player = vine.Player()
        box = (1496, 137, 1896, 181)
        frame = _frame(tuple('aR aG qB jY tR 9B 8G 7Y'.split()))
        with patch.object(vine, '_text', side_effect=['我方0对方2200','','我方260对方2200']) as ocr:
            self.assertEqual(player._number_text(frame,None,box), '我方0对方2200')
            player.after_click(dict(page='hand', click=(581,965)))
            self.assertEqual(player._number_text(frame.copy(),None,box), '我方0对方2200')
            ocr.assert_called_once()
            frame[155,1610,1] ^= 1
            self.assertEqual(player._number_text(frame,None,box), '')
            self.assertEqual(player._number_text(frame,None,box), '我方260对方2200')

    def test_scores_and_round_never_invent_targets(self):
        self.assertEqual(read_scores('我方：4727对方：6000'), (4727, 6000))
        self.assertEqual(read_round('回合9／10'), '9/10')
        for text in ('对方：1000我方：0', '我方：2对方：?', '我方：0对方：50', '我方：0对方：100/2'):
            self.assertIsNone(read_scores(text))
        self.assertIsNone(read_round('回合11/10'))

    def test_nine_card_selection_12679_final_check_and_no_blind_reset(self):
        # 用户提供的日志只含牌位。牌面由本地牌角合成，不能据此验证日志估分。
        cards = tuple('aR aG qB jY tR 9B 8G 7Y 6R'.split())
        wanted = (0, 1, 5, 6, 8)
        player = vine.Player()

        def view(selected, corrupt=False):
            frame = _frame(cards, selected)
            frame[675:705, 1101:1141] = 240
            if corrupt:
                _corner(frame, 534 + 98*8, '6', False)
            flags = {'order', 'discard', 'd1', 'play' if selected else 'play_off',
                     'a3' if selected else 'p3'}
            def hit(key, *args, **kwargs):
                key = key.removeprefix('vine_')
                if key in flags:
                    return (1, 1)
                if len(key) == 2 and key[0] in 'rs':
                    return _hit(cards, selected)(key, *args, **kwargs)
            return player.step(frame, None, hit)

        def text(frame, task, box):
            return {897: '9/9', 1496: '我方：0对方：6000', 1627: '回合6/8'}.get(box[0], '')
        with patch.object(vine, '_text', side_effect=text), \
                patch.object(player.strategy, 'decide', return_value=('play', wanted, '成对', 6075)) as plan:
            for n, slot in enumerate(wanted):
                state = view(wanted[:n])
                self.assertEqual(player.selection_confirmed(state), n > 0)
                self.assertEqual(state['click'], (569 + 98*slot, 965))
                player.after_click(state)
                self.assertFalse(player.selection_confirmed(state))
            self.assertNotIn('click', view((0, 1, 5, 6, 7)))
            self.assertNotIn('click', view(()))
            self.assertNotIn('click', view(wanted, corrupt=True))
            state = view(wanted)
            self.assertEqual(state['click'], (1117, 692))
            plan.assert_called_once()
            player.after_click(state)
            self.assertNotIn('click', view(wanted))
            self.assertEqual(player.strategy.played, {})
            player.after_click(dict(page='round_win'))
            player.after_click(dict(page='shop'))
            self.assertEqual(player.strategy.played, {'成对': 1})

    def test_counter_alone_is_not_a_deal(self):
        player = vine.Player()
        old = tuple('aB aR kG qR tY 9R 8R 2G'.split())
        new = tuple('kG qR tY 9R 8R 5G 3B 2G'.split())
        player.after_click(dict(page='hand', click=(1117,692), action='play', choice=(0,1),
                                cards=old, scores=(0, 1000), plays=3, discards=1))
        self.assertFalse(player._dealt(old, (), 1, 2, (104, 1000)))
        self.assertFalse(player._dealt(new, (), 1, 2, (0, 1000)))
        self.assertFalse(player._dealt(new, (), 1, 2, (104, 1000)))
        self.assertEqual(player.strategy.seen, [])
        self.assertTrue(player._dealt(new, (), 1, 2, (104, 1000)))
        self.assertTrue(player._dealt(new, (), 1, 2, (104, 1000)))
        self.assertEqual(player.strategy.seen, ['AS', 'AR'])

    def test_round_growth_once_and_knower_ranking_on_low_balance(self):
        p = vine.Player()
        p.strategy.knowers = [dict(id='kuxiu', name='苦修')]
        p.after_click(dict(page='hand', click=(1117,692), action='play', choice=(0,1),
                           cards=('aB','aR'), plays=2, discards=3))
        p.after_click(dict(page='round_win'))
        p.after_click(dict(page='round_win'))
        p.after_click(dict(page='shop'))
        self.assertEqual(p.strategy.knowers[0]['mult'], 1.3)
        low = Offer('散证', (10, 2), 3, (0, 222), (894, 697),
                    name='孤独拉格', description='提升散证等级,+10传闻+2可信度')
        self.assertIsNone(p.strategy.prefer([low]))
        p.strategy.played['散证'] = 2
        self.assertEqual(p.strategy.prefer([low]), low)
