"""红藤连着打几局：「领取次数」要领满，打输重来过也能接着去下一关。

真实的 run_activity、vine.Player、左栏判断、claim_once 和待核记录；牌局画面、余额读数、箭头和点击是替身。"""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.failure import Kind, known_cause
from src.daily_flow.journal import ActionJournal
from src.daily_flow.modules import vine, vine_progress, vine_reward, vine_roles, vine_skip
from src.daily_flow.modules.vine_reward import COST, Reward
from tests import test_vine_progress as progress
from tests.test_vine_redeal import Scene
from tests.test_vine_shop_newgame import (ROLE_RULES, ROLE_STATUS, STAGE, STAGE_EFFECT, STAGE_RULES, WIN_TITLE, Game,
                                          hand, lit)

ROSE, LAST = 1, max(vine_roles.ROLES)
RULES = {ROSE: '额外获得10条秘密线索', 2: '出牌次数-1', LAST: '26张月亮牌，26张羽毛牌'}


class Evening(Game):
    """按点击换页：角色页 → 关卡页 → 一局 → 结算 → 退出或重新挑战。设置同任务的默认值，另加 config。

    cleared 为各角色打过几关；lost 为第几局会输；locked 为后面的关卡全都还没解锁。"""

    def __init__(self, journal, page, role, cleared, *, claims=0, lost=(), locked=False, energy=300, **config):
        super().__init__(journal, (), **{'领取次数': claims, '通关后进入下一关': True, '总超时（秒）': 7200,
                                         vine.RETRY_OPTION: 3, vine.PAID_ADVANCE_OPTION: True,
                                         vine_roles.AUTO_ROLE_OPTION: True, **config})
        self.page, self.role, self.cleared = page, role, dict(cleared)
        self.lost, self.locked, self.energy, self.receipts = lost, locked, energy, 99
        self.after_exit, self.played, self.won = 'role', [], None
        self.pick()

    screen = property(lambda self: self.page)
    done = property(lambda self: self.cleared.get(self.role, 0))
    total = property(lambda self: vine_roles.ROLES[self.role][1])

    def pick(self):
        self.stage = min(self.done, self.total-1) if not self.locked else self.done-1

    def scene(self):
        if self.page == 'hand':
            return hand(self.selected)
        if self.page == 'round':
            return Scene(marks={'start': .9, 'goal': .9, 'blank': .9})
        rose = self.role == ROSE
        if self.page == 'role':
            return lit(Scene(marks={'title': .9, 'challenge': .9, **({'rose': .95} if rose else {})},
                             text={ROLE_RULES: RULES[self.role], ROLE_STATUS: f'已通关{self.done}/{self.total}'}),
                       916, 965, 1521, 1828)
        if self.page == 'stage':
            scene = lit(Scene(marks=dict(STAGE, stage_begin=.9)) if rose
                        else Scene(marks={'stage_title': .9, 'stage_rules': .9, 'stage_begin': .9},
                                   text={STAGE_RULES: RULES[self.role], STAGE_EFFECT: '房间效果'}), 974, 1006, 1594, 1617)
            column = progress.VineProgressTests().image(self.stage, completed=range(self.done),
                                                        locked=range(self.done+(not self.locked), self.total))
            scene.base[:, 70:250] = column[:, 70:250]
            return scene
        if not self.won:            # 失败：未领时三按钮，中间是免费重新挑战；领过后右边变成重新挑战
            return Scene(marks={'items': .9, 'failed': .9, **({'exit_free': .95, 'again2': .9} if self.page == 'paid'
                                                              else {'cost': .95, 'exit': .95, 'again': .9})})
        return Scene(marks={'items': .9, **({'exit_free': .95, 'again2': .9} if self.page == 'paid' else {})},
                     text={WIN_TITLE: '竞秘成功', 'result': 'skip' if self.page == 'unpaid' else 'exit'})

    def capture(self):
        self.executor._last_frame_time += 1
        scene = self.scene()
        self.frames = {**dict(list(self.frames.items())[-3:]), id(scene.base): (scene.base, scene)}
        return scene.base

    def click(self, key, point, guard):
        self.aim = point
        super().click(key, point, guard)

    def advance(self):
        key, self.selected = self.inputs[-1][1], ()
        if key == 'vine_next_role':
            self.role += 1
            self.pick()
        elif key == 'vine_next_stage_row':
            self.stage = vine_progress.ROWS.index(self.aim[1])
        elif key == 'vine_claim':
            self.page, self.energy = 'paid', self.energy-COST
        elif self.page == 'hand':
            self.won = len(self.played)+1 not in self.lost
            self.played.append((self.role, self.stage+1, self.won))
            if self.won and self.stage == self.done:
                self.cleared[self.role] = self.done+1
            self.page = 'unpaid'
        else:
            self.page = {'activity_challenge': 'stage', 'activity_stage': 'round', 'activity_round': 'hand',
                         'activity_skip_reward': 'skipped', 'activity_exit_win': self.after_exit,
                         'activity_result': 'round'}[key]
            if key == 'activity_challenge' or self.page == 'stage':
                self.pick()

    def read_reward(self, frame, task, hit, *, why=None):
        title = '竞秘成功' if self.won else '竞秘失败'
        if self.page == 'paid':
            return Reward('paid', title, self.energy, 300) if self.claimed() <= self.receipts else None
        if self.energy < COST:
            why.append('energy')
            return None
        return Reward('ready', title, self.energy, 300, (1330, 989) if self.won else (1306, 988))

    def claimed(self):
        return self.keys().count('vine_claim')

    def keys(self):
        return [key for _, key in self.inputs]

    def run(self):
        with patch('src.daily_flow.activities.monotonic', new=lambda: self.now), \
                patch.object(vine, '_text', new=self.text), \
                patch.object(vine_skip, 'result_action', new=self.action), \
                patch.object(vine_reward, 'read_reward', new=self.read_reward), \
                patch.object(vine_roles, 'next_role_arrow', new=lambda frame: (1848, 533)), \
                acquire_window_lease() as lease:
            return run_activity(self.task, self.native, lease, self.journal, 'vine', self.player, ())


class RoundsCase(unittest.TestCase):
    def play(self, *args, after_exit='role', receipts=99, **options):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        journal = ActionJournal(Path(folder.name)/'pending.json', Path(folder.name)/'estate.txt')
        self.game = Evening(journal, *args, **options)
        self.game.after_exit, self.game.receipts = after_exit, receipts
        return self.game.run()

    def assert_all_claimed(self, said, count):
        self.assertEqual(self.game.claimed(), count, said)
        self.assertEqual(said, f'已核验领取 {count}/{count}，消耗 {count*COST} 点空闲行程，末笔道具 5000')
        self.assertEqual(self.game.energy, 300-count*COST)
        self.assertFalse(self.game.journal.for_module('vine').has_pending())


class ClaimCountTests(RoundsCase):
    """「领取次数」填几次就领几次，不管后面还有没有新关卡。"""

    def test_everything_cleared_still_gives_every_claim(self):
        for page in ('role', 'stage', 'round'):
            for auto in (True, False):
                with self.subTest(page, 自动换人=auto):
                    said = self.play(page, LAST, {LAST: 3}, claims=3, **{vine_roles.AUTO_ROLE_OPTION: auto})
                    self.assert_all_claimed(said, 3)
                    self.assertEqual(self.game.played, [(LAST, 3, True)]*3)
                    # 知道没有下一关以后就留在结算页「重新挑战」，不再来回进出。
                    self.assertLessEqual(self.game.keys().count('activity_exit_win'), 1)

    def test_new_stages_first_then_the_last_one_again(self):
        said = self.play('role', LAST, {LAST: 1}, claims=4)
        self.assert_all_claimed(said, 4)
        self.assertEqual(self.game.played, [(LAST, 2, True), (LAST, 3, True), (LAST, 3, True), (LAST, 3, True)])

    def test_next_stage_and_next_role_are_taken_as_before(self):
        said = self.play('role', ROSE, {ROSE: 6}, claims=4)
        self.assert_all_claimed(said, 4)
        self.assertEqual(self.game.played, [(ROSE, 7, True), (ROSE, 8, True), (2, 1, True), (2, 2, True)])

    def test_stage_list_without_an_open_stage_repeats_the_selected_one(self):
        for name, args, options in (('退出后就在关卡页', (LAST, {LAST: 3}), dict(after_exit='stage')),
                                    ('后面的都没解锁', (ROSE, {ROSE: 5}), dict(locked=True))):
            with self.subTest(name):
                said = self.play('stage', *args, claims=3, **options)
                self.assert_all_claimed(said, 3)
                self.assertEqual(len(set(self.game.played)), 1)

    def test_taking_over_at_the_table_repeats_that_stage(self):
        # 不知道是哪位角色，退出去也认不出下一关。
        said = self.play('round', ROSE, {ROSE: 5}, claims=3)
        self.assert_all_claimed(said, 3)
        self.assertNotIn('activity_exit_win', self.game.keys())

    def test_running_out_of_energy_says_so_and_how_many_were_claimed(self):
        said = self.play('role', LAST, {LAST: 3}, claims=3, energy=12)
        self.assertEqual((self.game.claimed(), self.game.energy), (2, 2), said)
        cause = known_cause(said)
        self.assertEqual((cause.kind, cause.reason),
                         (Kind.NOT_SUBMITTED, '空闲行程不足 5 点，本笔未提交，已核验领取 2/3'))
        self.assertFalse(self.game.journal.for_module('vine').has_pending())

    def test_a_claim_without_a_receipt_still_ends_the_run(self):
        with self.assertRaises(vine_reward.RewardUncertain) as raised:
            self.play('role', LAST, {LAST: 3}, claims=3, receipts=1)
        self.assertIn('已核验领取 1/3', str(raised.exception))
        self.assertEqual(self.game.claimed(), 2)
        self.assertTrue(self.game.journal.for_module('vine').has_pending())


class LossTests(RoundsCase):
    """重新挑战还是同一位角色：打赢后照样认得出下一关。"""

    def test_free_campaign_goes_on_after_a_lost_game(self):
        said = self.play('role', LAST, {LAST: 1}, lost=(1, 3))
        self.assertEqual(self.game.played, [(LAST, 2, False), (LAST, 2, True), (LAST, 3, False), (LAST, 3, True)], said)
        self.assertEqual(said, '已到最后一个挑战角色，不重复循环')
        self.assertIn('填写「领取次数」', known_cause(said).action)
        self.assertEqual(self.game.claimed(), 0)

    def test_free_campaign_stopped_by_losses_names_the_setting(self):
        said = self.play('role', LAST, {LAST: 1}, lost=range(1, 9))
        self.assertEqual(self.game.played, [(LAST, 2, False)]*4, said)
        self.assertIn(f'「{vine.RETRY_OPTION}」', known_cause(said).action)

    def test_paid_campaign_goes_on_after_a_lost_game(self):
        said = self.play('role', ROSE, {ROSE: 5}, claims=3, lost=(1,))
        self.assert_all_claimed(said, 3)            # 失败结算也领
        self.assertEqual(self.game.played, [(ROSE, 6, False), (ROSE, 6, True), (ROSE, 7, True)])


class NoNextStageTests(unittest.TestCase):
    def test_only_when_no_row_is_open_at_every_window_size(self):
        for size in progress.SIZES:
            for name, cleared, locked, expected in (('全部打过', range(8), (), True), ('后面都锁着', range(4), range(4, 8), True),
                                                    ('有一关可打', range(4), range(5, 8), False)):
                with self.subTest(name, size=size):
                    frame = progress.thin_page(size, 3, cleared=cleared, locked=locked)
                    self.assertIs(vine_progress.no_next_stage(frame), expected)
        self.assertIs(vine_progress.no_next_stage(None), False)


if __name__ == '__main__':
    unittest.main()
