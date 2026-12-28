"""#442 从玩法入口核对停止提示、最后一次输入和留下的记录。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from src.daily_flow import activities, key_runtime, stop_outcome, window_retry
from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules import hotel, hotel_reward, training_run as tr, vine, vine_resume
from tests import test_hotel_flow as flow
from tests.test_hotel_flow import scene
from tests.test_vine_long_animation import HIDDEN, PLAY, SUBMIT, Loop

COVER = '目标被遮挡，停止点击。'
FOCUS = '所选窗口不在前台，已停止输入。'
F10 = '按下 F10，停止本次前台操作'
MANUAL = '检测到按键或鼠标按下（鼠标左键），停止输入。'
UNCLEAR = window_retry.UNCLEAR_INPUT


def interrupt(event):
    if event in (COVER, FOCUS):
        raise window_retry.blocked(event)
    raise window_retry.hard_stop(event)


class LoopStops(unittest.TestCase):
    def setUp(self):
        log = window_retry.InterruptionLog()
        self.enterContext(patch.object(window_retry, 'INTERRUPTIONS', log))
        self.enterContext(patch.object(stop_outcome, 'INTERRUPTIONS', log))

    def begin(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.journal = ActionJournal(root/'daily-pending.json', root/'estate-pending.txt')
        return stop_outcome.Run.begin(self.journal)

    def check_pending(self, journal, shown, token):
        record = json.loads(journal.path.read_text(encoding='utf8'))
        self.assertEqual(record['token'], token)
        self.assertTrue(record['uncertain'])
        self.assertEqual(shown.record, journal.path.name)
        with self.assertRaises(PendingOperationError):
            journal.assert_clear()

    def test_training_stops_with_f_down_or_waiting_for_receipt(self):
        for event in (COVER, F10, MANUAL, UNCLEAR):
            for holding in (True, False):
                with self.subTest(event=event, holding=holding):
                    self.training(event, holding)

    def training(self, event, holding):
        run = self.begin()
        journal = self.journal.for_module('training')
        receipt = tr.TrainingReceipt()
        now, sent = 0., []
        token = clicked = None
        view = tr.Scene('battle')

        def sleep(seconds):
            nonlocal now
            now += seconds

        def combat(*args, **kwargs):
            nonlocal view
            view = tr.Scene('reward_prompt')
            return '模拟战斗结束'

        def guard():
            if holding and sent == ['按下 f']:
                interrupt(event)
            if token and now >= clicked + .08:
                interrupt(event)

        def keys(buttons, seconds, check):
            nonlocal view
            key_runtime.hold_keys(lambda key: (keyboard, key), buttons, seconds, check)
            view = tr.Scene('double', (1132, 762), 240, alternate=(1314, 477))

        def click(name, point, check):
            nonlocal clicked, token, view
            check()
            sent.append(name)
            token = json.loads(journal.path.read_text(encoding='utf8'))['token']
            clicked = now
            if event == UNCLEAR:
                interrupt(event)
            view = tr.Scene('result', (708, 988), double_badge=True)

        keyboard = NS(press=lambda key: sent.append('按下 '+key), release=lambda key: sent.append('松开 '+key))
        task = NS(config={tr.ALLOW: True, tr.RATE: tr.DOUBLE}, sleep=sleep, info_set=lambda *a: None)
        native = NS(activity_keys=keys, click_client=click)
        with (patch.object(tr.combat, 'run_combat', autospec=True, side_effect=combat),
              patch.object(tr, 'monotonic', new=lambda: now),
              patch.object(key_runtime, 'monotonic', new=lambda: now), patch.object(key_runtime, 'sleep', new=sleep)):
            try:
                tr.execute(task, native, NS(), journal, lambda reward: view, guard, receipt=receipt,
                           from_restart=True, expected_energy=240)
            except RuntimeError as error:
                self.assertEqual(str(error), event)
                # 在异常现场判断点击有没有返回。
                shown = stop_outcome.training_result('自动历练', error, {}, run, receipt)
            else:
                self.fail('中断后仍在继续历练')
        expected = ['按下 f', '松开 f']
        self.assertEqual(sent, expected if holding else expected + ['training_confirm'])
        self.assertFalse(receipt.verified or receipt.exited or receipt.restarted)
        if holding:
            self.assertLessEqual(now, .16)  # 战斗、奖励提示各等一帧，按下 F 后立即停
            self.assertFalse(receipt.submitted or journal.has_pending())
            kind = '窗口失焦' if event == COVER else '提交结果不明' if event == UNCLEAR else '手动接管'
            self.assertIn(f'{kind}：{event.rstrip("。")}', shown.headline())
        else:
            self.assertAlmostEqual(now-clicked, 0 if event == UNCLEAR else .08)
            self.assertTrue(receipt.submitted)
            self.check_pending(journal, shown, token)
            self.assertIn('提交结果不明' if event == UNCLEAR else '已提交待核验', shown.headline())
            self.assertIn(event.rstrip('。'), shown.first)

    def test_vine_play_and_discard_interrupted(self):
        self.enterContext(patch.object(activities, 'unique_hit', new=lambda *a: None))
        for action, submit, limit in (('play', SUBMIT, 90.1), ('discard', ('activity_hand', (601, 692)), 30.1)):
            for event, seconds, reason in (
                    (COVER, 8.1, '窗口失焦：窗口被遮挡或不在前台，复核后仍未恢复'),
                    (F10, 2.1, '手动接管：'+F10), (MANUAL, 2.1, '手动接管：'+MANUAL.rstrip('。')),
                    (UNCLEAR, 0, '提交结果不明：'+UNCLEAR),
                    (None, limit, '等待超时：出牌或弃牌后，新手牌没有在时限内恢复')):
                with self.subTest(action=action, event=event):
                    self.vine_hand(action, submit, event, seconds, reason)

    def vine_hand(self, action, submit, event, seconds, reason):
        run = self.begin()
        game = Loop(lambda t: HIDDEN)
        path = self.journal.path.with_name('vine-resume.json')
        player = vine.Player(vine_resume.Record(path))
        player.strategy.round, player.strategy.stock = '1/8', (0, 5)
        player.record.hand(player.strategy, None, game.task, 4, 3, 1200)
        player.record.save(player.strategy)
        hand = dict(PLAY, choice=(0,), action=action, click=submit[1], label='出牌' if action == 'play' else '弃牌')
        player.step = lambda *a: hand if game.submitted_at is None else HIDDEN

        def check():
            if event and game.submitted_at is not None and game.elapsed() >= 2:
                interrupt(event)

        def click(*args):
            game.click(*args)
            if event == UNCLEAR:
                interrupt(event)

        game.native.check = check
        game.native.activity_keys = lambda *a, **kw: self.fail('等手牌时不应按键')
        game.native.click_client.side_effect = click
        with patch.object(activities, 'monotonic', new=lambda: game.clock.now), acquire_window_lease() as lease:
            try:
                result = activities._play(game.task, game.native, lease, self.journal, 'vine', lambda: player, ())
            except RuntimeError as error:
                self.assertEqual(str(error), event)
                result = error
        shown = stop_outcome.vine_result('红藤秘弈', result, {}, run)
        self.assertIn(reason, shown.headline())
        self.assertEqual(game.inputs, [submit])
        game.native.click_client.assert_called_once()
        self.assertAlmostEqual(game.elapsed(), seconds)
        saved = vine_resume.Record(path).old
        self.assertEqual((saved['plays'], saved['discards'], player.receipts), (4, 3, 0))
        # 只有出牌点击已返回才登记待确认的计分。弃牌和发送中断都保留原手牌。
        if action == 'play' and event != UNCLEAR:
            self.assertEqual(saved['page'], 'pending')
            self.assertTrue(saved['after']['seen'])
        else:
            self.assertEqual(saved['page'], 'hand')

    def test_hotel_save_and_renew_stop_on_unclear_click(self):
        for target, elapsed in (('hotel_保留进度', .7), ('hotel_续订客房', 1.51)):
            with self.subTest(target=target):
                run = self.begin()
                game, sent = flow.HotelFlowTests(), []

                def record(action):
                    sent.append(action)
                    if action == target:
                        interrupt(UNCLEAR)

                with self.assertRaises(RuntimeError) as caught:
                    game.by_hand(on_input=record)
                shown = stop_outcome.hotel_result('旅馆', caught.exception, {}, run)
                self.assertIn('提交结果不明：'+UNCLEAR, shown.headline())
                expected = ['w', 'esc', 'hotel_保留进度', 'hotel_续订客房']
                self.assertEqual(sent, expected[:expected.index(target)+1])
                self.assertAlmostEqual(game.sent_at[-1]-game.walked[0], elapsed)
                self.assertEqual(game.taken[-1], game.sent_at[-1])

    def test_hotel_focus_lost_waiting_for_saved_room(self):
        run = self.begin()
        game, sent = flow.HotelFlowTests(), []

        def check(now):
            if sent and sent[-1] == 'hotel_续订客房':
                self.assertAlmostEqual(now-game.sent_at[-1], .60)
                interrupt(FOCUS)

        with self.assertRaises(window_retry.WindowTemporarilyBlocked) as caught:
            game.by_hand(on_input=sent.append, on_check=check)
        shown = stop_outcome.hotel_result('旅馆', caught.exception, {}, run)
        self.assertIn('窗口失焦：'+FOCUS.rstrip('。'), shown.headline())
        self.assertEqual(sent, ['w', 'esc', 'hotel_保留进度', 'hotel_续订客房'])
        self.assertEqual(game.taken[-1], game.sent_at[-1])

    def test_hotel_unclear_chest_after_door_keeps_record(self):
        run = self.begin()
        journal = self.journal.for_module('hotel')
        game, sent = flow.HotelFlowTests(), []
        room = (12, 12)
        frames = [scene('door', (11, 12), 'I'), scene('start', room, 'I'), scene('battle'),
                  scene('chest', room, 'I'), scene('popup'), scene('popup')]
        special = hotel.hotel_special
        token = None

        def record(action):
            nonlocal token
            sent.append(action)
            if action == 'hotel_'+special.REWARD_MULT_SINGLE:
                token = json.loads(journal.path.read_text(encoding='utf8'))['token']
                interrupt(UNCLEAR)

        def chest(frame, *args, **kwargs):
            if frame[0] == 'chest':
                return '领取宝箱奖励', 'f'

        with (patch.object(special, 'reward_interact_action', new=chest),
              patch.object(special, 'checkout_prompt', new=lambda f, *a: f[0] == 'chest'),
              patch.object(special, 'checkout_action', new=lambda *a: None),
              patch.object(special, 'reward_hud_visible', new=lambda f, *a: f[0] == 'chest'),
              patch.object(hotel_reward, 'popup', new=lambda f, *a: f[0] == 'popup'),
              patch.object(hotel_reward, 'read_offer', new=lambda *a: hotel_reward.Offer(179, 240, 60, (1007, 760)))):
            try:
                game.simulate(frames, config={special.CFG_CLAIM_REWARD: True}, journal=journal, on_input=record)
            except RuntimeError as error:
                shown = stop_outcome.hotel_result('旅馆', error, {}, run)
            else:
                self.fail('住宿激励结果不明后仍在继续')
        self.assertEqual(sent, ['w', 'f', 'combat', 'f', 'hotel_'+special.REWARD_MULT_SINGLE])
        self.assertIn('住宿激励｜提交结果不明', shown.headline())
        self.assertIn(UNCLEAR, shown.first)
        self.check_pending(journal, shown, token)
        self.assertEqual(game.taken[-1], game.sent_at[-1])
