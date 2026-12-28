"""红藤关卡页的旧局结算。合成画面，沿用活动循环的模拟点击。"""
from unittest.mock import patch

import cv2

from src.daily_flow.modules import vine, vine_roles
from src.resolution import normalize_frame
from tests import test_vine_reward_shares as shares
from tests import test_vine_shop_newgame as games
from tests.test_vine_redeal import Scene

WAIT = (1590, 897, 1746, 944)
BUTTON = (1587, 966, 1750, 1012)
SCORE = (650, 493, 830, 546)
KIND = (1090, 493, 1300, 546)
BLANK = (779, 975, 1139, 1045)
AGAIN = (850, 960, 1090, 1017)
SIZES = ((3840, 2160), (2560, 1440), (1920, 1080), (1280, 720))
build = games.build


def scene(name):
    if name == 'settle':
        page = Scene(marks=games.STAGE, text={WAIT: '等待结算', BUTTON: '结算'})
        page.base[959:962, 1480:1850] = page.base[1015:1018, 1480:1850] = 220
        page.base[981:997, 1651:1661] = page.base[981:997, 1673:1683] = 235
        return page
    if name == 'summary':
        return Scene(marks={'failed': .89, 'summary_score': .81, 'summary_blank': .72},
                     text={SCORE: '最高传闻价值', KIND: '常用牌型', BLANK: '点击空白处继续'})
    if name == 'win_summary':
        return Scene(marks={'summary_score': .9, 'summary_type': .9, 'summary_blank': .9},
                     text={games.WIN_TITLE: '竞秘成功'})
    if name == 'three':
        return Scene(marks={'failed': .89, 'items': .83, 'exit': .92, 'again': .82, 'cost': .83},
                     text={(883, 371, 1040, 456): '获得道具', AGAIN: '重新挑战',
                           (1210, 957, 1402, 1020): '领取奖励'})
    return build(name)


def read(player, page, size=(1920, 1080)):
    def hit(name, x, y, r, b, threshold):
        if page.marks.get(name[5:], 0) >= threshold:
            return (x+r)//2, (y+b)//2
    frame = normalize_frame(cv2.resize(page.base, size, interpolation=cv2.INTER_AREA))
    with patch.object(vine, '_text', new=lambda f, t, box: page.text.get(box, '')):
        return player.step(frame, None, hit)


class SettleTests(games.NewGameCase):
    def play(self, *script, **config):
        game = games.Game(self.journal, script, **config)
        with patch.object(games, 'build', new=scene):
            result = game.run()
        self.assertFalse(self.journal.has_pending())
        return game, result

    def test_separate_buttons_and_results_at_each_size(self):
        for size in SIZES:
            with self.subTest(size=size):
                player = vine.Player()
                for name, label in (('stage', '开始竞秘'), ('resume', '继续游戏'), ('settle', '结算')):
                    state = read(player, scene(name), size)
                    self.assertEqual(state.get('label'), label)
                self.assertEqual(state['click'], (1667, 988))
                player.after_click(state)
                summary = read(player, scene('summary'), size)
                self.assertEqual(summary.get('click'), (960, 1002))
                player.after_click(summary)
                result = read(player, scene('three'), size)
                self.assertEqual(result['page'], 'result')
                self.assertTrue(vine.free_retry(result, 0, 1))
                self.assertNotIn('click', result)

    def test_requires_both_texts_role_rules_and_a_single_lit_button(self):
        player = vine.Player()
        self.assertIn('click', read(player, scene('settle')))
        for key in (WAIT, BUTTON, *games.STAGE):
            page = scene('settle')
            (page.text if key in page.text else page.marks).pop(key)
            self.assertNotIn('click', read(player, page), key)
        for key in ('stage_begin', 'stage_progress', 'stage_finish', 'stage_resume', 'notice'):
            page = scene('settle')
            page.marks[key] = .95
            self.assertNotIn('click', read(player, page), key)
        for y in (959, 980, 1015):
            page = scene('settle')
            page.base[y:y+18] = 30
            self.assertNotIn('click', read(player, page))
        player.chapter = (2, 3)
        self.assertNotIn('click', read(player, scene('settle')))

    def test_old_loss_returns_to_normal_start_and_keeps_retry(self):
        game, result = self.play('challenge_resume', 'settle', 'blank', 'summary', 'blank', 'challenge',
                                 'stage', 'round', 'loss', 'round', 'loss', **{vine.RETRY_OPTION: 1})
        self.assertEqual([s for s, _ in game.inputs], ['challenge_resume', 'settle', 'summary', 'challenge',
                                                     'stage', 'round', 'loss', 'round'])
        self.assertIn('已重挑战 1 次', result)
        self.assertFalse(game.claims)

    def test_returned_entrance_can_switch_roles(self):
        game, _ = self.play('settle', 'summary', 'challenge_done', 'challenge_afu', 'stage_afu',
                            **{'通关后进入下一关': True, vine_roles.AUTO_ROLE_OPTION: True})
        self.assertEqual([key for _, key in game.inputs], ['activity_stage', 'activity_loss_summary',
                                                           'vine_next_role', 'activity_challenge', 'activity_stage'])

    def test_old_loss_three_buttons_start_free_even_with_claims_enabled(self):
        game, _ = self.play('settle', 'summary', 'three', 'round', 'win', 领取次数=1, **{vine.RETRY_OPTION: 0})
        self.assertEqual([s for s, _ in game.inputs], ['settle', 'summary', 'three', 'round'])
        self.assertEqual(game.claims, ['win'])
        self.assertNotIn('失败重挑战', dict(game.infos))

    def test_old_loss_ends_there_once_the_daily_cap_is_used_up(self):
        from tests.test_shared_handoff import owner
        game = games.Game(self.journal, ('settle', 'summary', 'three', 'round', 'win'), 领取次数=1)
        game.task.within = owner(4)
        with patch.object(games, 'build', new=scene):
            result = game.run()
        self.assertEqual([s for s, _ in game.inputs], ['settle', 'summary'])
        self.assertIn('已核验领取 0/1，消耗 0 点空闲行程；共享额度剩余 4，不足 5，跳过领奖', result)
        self.assertFalse(game.claims)

    def test_other_results_use_existing_settings(self):
        for name in ('win', 'loss'):
            game, _ = self.play('settle', name, 领取次数=1)
            self.assertEqual(game.claims, [name])
            self.assertEqual(game.inputs, [('settle', 'activity_stage')])
        game, result = self.play('settle', 'win')
        self.assertIn('未领取', result)
        self.assertFalse(game.claims)
        game, _ = self.play('settle', 'win_summary', 'win', 领取次数=1)
        self.assertEqual(game.claims, ['win'])
        game, _ = self.play('settle', 'skip', 'exit', 'challenge', 'stage', 通关后进入下一关=True)
        self.assertEqual([s for s, _ in game.inputs], ['settle', 'skip', 'exit', 'challenge', 'stage'])
        self.assertFalse(game.claims)

    def test_waiting_win_uses_remaining_shares_or_skips_for_free(self):
        start = ['settle', 'win_summary']
        offer = shares.preview('4/15', '消耗:20')
        free = shares.received(240, '30', marks={'again2': .95})
        with patch.object(games, 'build', new=scene):
            game = shares.Settlement(self.journal, [*start, offer, free], **shares.NEXT).play()
            self.assertEqual(game.keys, ['stage', 'win_summary', 'skip_reward', 'exit_win'], game.result)
            self.assertFalse(game.claims)

            game = shares.Settlement(self.journal, [*start, offer, free], **shares.LAST, 末关额外次数=1).play()
            self.assertEqual(game.keys, ['stage', 'win_summary', 'skip_reward', 'result'], game.result)
            self.assertFalse(game.claims)

            dial = shares.Dial(4, 15)
            with patch.object(shares.vine_reward, 'share_minus', new=lambda *a: shares.MINUS):
                game = shares.Settlement(self.journal, [*start, dial, shares.received(230, '10000')],
                                         领取次数=2).play()
            self.assertEqual(game.keys, ['stage', 'win_summary', 'vine_minus', 'vine_minus', 'vine_claim'], game.result)
            self.assertIn('已核验领取 2/2，消耗 10 点空闲行程', game.result)
            self.assertFalse(self.journal.has_pending())

    def test_no_second_settlement_or_input_on_unexpected_pages(self):
        for name in ('settle', 'resume', 'round', 'stage'):
            game, _ = self.play('settle', name)
            self.assertEqual(game.inputs, [('settle', 'activity_stage')])
            self.assertFalse(game.claims)
        game, _ = self.play('settle', 'summary', 'challenge', 'settle')
        self.assertEqual([s for s, _ in game.inputs], ['settle', 'summary', 'challenge'])

    def test_settlement_changes_to_begin_under_pointer(self):
        game = games.Game(self.journal, ['settle'])

        def change_page(game):
            if game.native.point is not None:
                game.script[game.at] = 'stage'

        game.on_capture = change_page
        with patch.object(games, 'build', new=scene), self.assertRaisesRegex(RuntimeError, '点击前复核未通过'):
            game.run()
        self.assertFalse(game.inputs)

    def test_three_buttons_must_still_match_after_moving_the_pointer(self):
        game = games.Game(self.journal, ['settle', 'summary', 'three'], 领取次数=1)

        def change_page(game):
            if game.native.point is not None and game.screen == 'three':
                game.script[game.at] = 'loss_paid'

        game.on_capture = change_page
        with patch.object(games, 'build', new=scene), self.assertRaisesRegex(RuntimeError, '红藤结算按钮变化'):
            game.run()
        self.assertEqual([s for s, _ in game.inputs], ['settle', 'summary'])
        self.assertFalse(game.claims)

    def test_old_loss_waits_for_all_three_buttons(self):
        player = vine.Player()
        player.after_click(read(player, scene('settle')))
        player.after_click(read(player, scene('summary')))
        for key in ('exit', AGAIN, (1210, 957, 1402, 1020)):
            page = scene('three')
            (page.text if key in page.text else page.marks).pop(key)
            self.assertEqual(read(player, page)['page'], 'transition')
        self.assertEqual(read(player, scene('three'))['again'], (974, 988))
        self.assertNotIn('again', read(vine.Player(), scene('three')))

    def test_summary_requires_all_evidence_and_no_cost(self):
        player = vine.Player()
        player.after_click(read(player, scene('settle')))
        self.assertIn('click', read(player, scene('summary')))
        for key in (SCORE, KIND, BLANK):
            page = scene('summary')
            del page.text[key]
            self.assertNotIn('click', read(player, page))
        page = scene('summary')
        page.marks['cost'] = .96
        self.assertNotIn('click', read(player, page))
        self.assertNotIn('click', read(vine.Player(), scene('summary')))
