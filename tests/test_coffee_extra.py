import unittest
from dataclasses import replace
from types import SimpleNamespace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from src.daily_flow.journal import ActionJournal

try:
    import cv2
    import numpy as np
except ImportError:
    np = None


@unittest.skipIf(np is None, '需要本地 OpenCV 与 NumPy')
class CoffeeExtraTest(unittest.TestCase):
    def setUp(self):
        import src.daily_flow.modules.coffee as module
        from src.daily_flow.modules import coffee_reward
        self.module = module
        self.reward = coffee_reward
        self.frame = np.zeros((1080, 1920, 3), np.uint8)
        self.keys = set()

    def hit(self, name, x, y, r, b, threshold=.9):
        order_x = {'fruit': 204, 'wine': 204, 'wood': 204,
                   'small': 304, 'medium': 304, 'large': 304,
                   'milk': 404, 'water': 404, 'vanilla': 404,
                   'nut': 404, 'sugar': 404, 'cream': 504}
        if name.removeprefix('coffee_') in self.keys:
            return order_x.get(name.removeprefix('coffee_'),(x+r)//2), (y+b)//2

    def test_order_kept_for_extras_only(self):
        player=self.module.Player()
        self.frame[337:352, 1446:1471]=220
        self.frame[211:239, 1535:1563]=255
        self.frame[437:465, 1680:1708]=255
        self.frame[974:1003, 1644:1721]=220
        self.keys={'beans','cups','fruit','medium','vanilla','cream','next'}
        self.assertEqual(player.step(self.frame,None,self.hit)['label'],'下一步')
        self.keys={'extras','syrup','wood','large','water'}
        self.frame[211:239, 1535:1563]=0
        self.frame[437:465, 1680:1708]=0
        self.assertEqual(player.step(self.frame,None,self.hit)['label'],'香草糖浆')
        player.order_until=0
        self.assertEqual(player.step(self.frame,None,self.hit)['page'],'stuck')
        self.keys={'heat','powder'}
        player.step(self.frame,None,self.hit)
        self.assertIsNone(player.order)
        self.keys={'extras','syrup','wood','large','water'}
        self.assertEqual(player.step(self.frame,None,self.hit)['label'],'热水')

    def test_gauge_reading_fallback(self):
        self.assertIsNone(self.module.heat_release(self.frame))
        self.frame[448:451,1269:1286]=140
        self.assertFalse(self.module.heat_release(self.frame))
        self.frame[540:790,1269:1286]=(140,190,210)
        self.assertFalse(self.module.heat_release(self.frame))
        self.frame[461:540,1269:1286]=(140,190,210)
        self.assertTrue(self.module.heat_release(self.frame))
        self.assertIsNone(self.module.heat_release(self.frame,None))
        self.assertIsNone(self.module.heat_release(self.frame[:540]))

    def test_paid_requires_cost_and_reward(self):
        def read(*values):
            answers=iter(values)
            def ocr(frame, **options):
                self.assertEqual(options,dict(threshold=.75, log=False, screenshot=False))
                return [SimpleNamespace(name=v) for v in next(answers)]
            self.why=[]
            return self.reward.read_reward(self.frame,SimpleNamespace(ocr=ocr),self.hit,why=self.why)
        self.keys={'complete','stars','claim','skip','again'}
        ready=('260/300',),('消耗：','20'),('领取奖励',),('1/1','耗费空闲行程')
        for answers, item in (((('26O/300',),),'空闲行程余额'), ((('19/300',),('消耗：','20')),'空闲行程不足 20'),
                              ((ready[0],('消耗：','40')),'领取价格'), ((*ready[:2],('重新挑战',)),'领取按钮文字'),
                              ((*ready[:3],('1/2','耗费空闲行程')),'领取份数'), ((*ready,('2000',)),'奖励数量')):
            with self.subTest(item):
                self.assertIsNone(read(*answers))
                self.assertEqual(self.why,[item])
        before=read(*ready,('20000',))
        self.assertEqual((before.state,self.why),('ready',[]))
        self.keys.add('paid')
        self.assertIsNone(read())
        self.keys={'complete','stars','paid','exit','again'}
        self.assertIsNone(read(('240/300',),('获得道具',),('2000',)))
        after=read(('240/300',),('获得道具',),('20000',))
        self.assertTrue(self.reward.verified(before,after))
        self.assertFalse(self.reward.verified(before,replace(after,energy=241)))
        self.assertFalse(self.reward.verified(before,replace(after,amount=0)))
        self.assertFalse(self.reward.verified(after,after))


class CoffeeClaimTest(unittest.TestCase):
    def setUp(self):
        from src.daily_flow.modules.coffee_reward import Reward, claim_once
        self.claim = claim_once
        self.ready = Reward('ready', 260, 300, 20, (1298, 988), 0)
        self.paid = Reward('paid', 240, 300, 0, None, 20000)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.journal = ActionJournal(Path(temp.name)/'daily.json', Path(temp.name)/'estate.txt').coffee_reward()
        self.task = SimpleNamespace(config={'领取次数': 1}, sleep=Mock(), info_set=Mock())
        self.lease, self.guard = SimpleNamespace(assert_valid=Mock()), Mock()
        self.native = Mock()

    def run_claim(self, *observations, budget=20):
        """字符串代表这一帧没有确认的项目。"""
        stream = iter(observations)

        def read(why=None):
            value = next(stream, None)
            if isinstance(value, str):
                why.append(value)
                return None
            return value
        return self.claim(self.task, self.native, self.lease, self.journal, read, self.guard, budget)

    def test_approval_budget_and_three_fresh_observations(self):
        self.task.config = {'自动领取咖啡奖励': True, '本轮空闲行程上限': 300}
        self.assertEqual(self.run_claim(), 0)
        for value in (None, False, True, 0, -1, 11, 1.0, '1'):
            self.task.config['领取次数'] = value
            self.assertEqual(self.run_claim(), 0)
        self.task.config['领取次数'] = 2
        for value in (0, -20, 19, 21, 39, 60, 20.0, True):
            self.assertEqual(self.run_claim(budget=value), 0)
        self.guard.assert_not_called()
        for invalid in (None, self.paid, replace(self.ready, point=(960, 990)),
                        replace(self.ready, cost=40), replace(self.ready, energy=19)):
            self.assertEqual(self.run_claim(invalid), 0)
            self.assertEqual(self.run_claim(self.ready, invalid), 0)
            self.assertEqual(self.run_claim(self.ready, self.ready, invalid), 0)
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())

    def test_cap_change_blocks_the_click_or_keeps_the_record(self):
        before = replace(self.ready, energy=405, cap=350)
        after = replace(self.paid, energy=385, cap=350)
        self.assertEqual(self.run_claim(*[before, replace(before, cap=300), before]*6), 0)
        self.native.click_client.assert_not_called()
        self.assertEqual(self.run_claim(before, before, before, after, after), 20)
        self.assertEqual(str(self.task._coffee_last_energy), '385/350')
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.run_claim(before, before, before, replace(after, cap=300), after, after)
        self.assertTrue(self.journal.has_pending())

    def test_multiple_claims_need_a_new_ready_screen_and_budget(self):
        self.task.config = {'领取次数': 2, '自动领取咖啡奖励': False, '本轮空闲行程上限': 0}
        self.assertEqual(self.run_claim(*([self.ready]*3), self.paid, self.paid, budget=40), 20)
        self.assertEqual(self.run_claim(self.paid, budget=20), 0)
        before = replace(self.ready, energy=240)
        after = replace(self.paid, energy=220)
        self.assertEqual(self.run_claim(*([before]*3), after, after, budget=20), 20)
        self.assertEqual(self.run_claim(before, budget=0), 0)
        self.assertEqual(self.native.click_client.call_count, 2)
        self.assertFalse(self.journal.has_pending())

    def test_reserved_before_single_click_and_contiguous_receipts(self):
        def click(key, point, guard):
            self.assertEqual((key, point), ('coffee_claim', self.ready.point))
            self.assertTrue(self.journal.has_pending())
            guard()
        self.native.click_client.side_effect = click
        self.assertEqual(self.run_claim(*([self.ready]*3), self.paid, None, self.paid, self.paid), 20)
        self.native.click_client.assert_called_once()
        self.assertFalse(self.journal.has_pending())
        self.assertEqual(self.task.sleep.call_count, 5)

    def test_a_brief_gap_before_the_click_is_read_again(self):
        gap = '空闲行程余额'
        for before in ([gap]*3, [self.ready, self.ready, gap], [self.ready, replace(self.ready, energy=250)], [None]):
            with self.subTest(before):
                self.native.reset_mock()
                self.assertEqual(self.run_claim(*before, *([self.ready]*3), self.paid, self.paid), 20)
                self.native.click_client.assert_called_once()
                self.assertFalse(self.journal.has_pending())

    def test_a_lasting_gap_names_the_item_and_never_clicks(self):
        for frames, item in ((['领取价格']*99, '领取价格'), ([None]*99, ''), ([self.paid]*99, ''),
                             ([self.ready, self.ready, replace(self.ready, energy=250)]*33, '前后读数不一致')):
            with self.subTest(item):
                self.task.sleep.reset_mock()
                result = self.run_claim(*frames)
                self.assertEqual((result, result.text), (0, item))
                self.assertLess(sum(call.args[0] for call in self.task.sleep.call_args_list), 2.5)
        self.assertIn('领取价格', str(self.task.info_set.call_args_list[0]))
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())

    def test_uncertain_keeps_record_and_blocks_retry(self):
        wrong = replace(self.paid, energy=239)
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.run_claim(*([self.ready]*3), wrong, wrong, self.paid)
        self.assertTrue(self.journal.has_pending())
        with self.assertRaises(RuntimeError):
            self.run_claim(*([self.ready]*3))
        self.native.click_client.assert_called_once()

    def test_driver_exception_keeps_record(self):
        self.native.click_client.side_effect = OSError('模拟窗口丢失')
        with self.assertRaisesRegex(RuntimeError, '结果不明'):
            self.run_claim(*([self.ready]*3))
        self.assertTrue(self.journal.has_pending())
        self.native.click_client.assert_called_once()

    def test_lost_lease_interrupts_before_commit(self):
        self.lease.assert_valid.side_effect = RuntimeError('租约失效')
        with self.assertRaisesRegex(RuntimeError, '租约失效'):
            self.run_claim(*([self.ready]*3))
        self.native.click_client.assert_not_called()
        self.assertFalse(self.journal.has_pending())
