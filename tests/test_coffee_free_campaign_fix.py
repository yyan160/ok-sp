"""咖啡免费连关、结算页悬停校验修复与旧 20 行程待核账隔离回归测试。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.modules import coffee, coffee_reward
from src.daily_flow.modules.coffee_business import STAGES


class CoffeeFreeCampaignFixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root_path = Path(self.tmp.name) / 'daily-pending.json'
        self.legacy_estate = Path(self.tmp.name) / 'estate-pending.txt'

    def test_skip_result_uses_tight_ocr_box_and_avoids_hover_diamond_noise(self):
        """复现 23:09:50：悬停高亮后右端菱形(x≈764)会被宽框读成「口」，紧框必须避开并放行。"""
        frame = np.zeros((1080, 1920, 3), np.uint8)
        player = coffee.Player()
        player.campaign_level = 1  # 小杯、中杯、大杯?（奖励 4000，消耗 4）
        player.campaign_played = True
        task = NS(
            ocr=Mock(),
            config={'领取次数': 0, '通关后进入下一关': True, '当前关为末关': False},
        )
        seen_boxes = []

        def read_words(_frame, _task, x, y, r, b):
            seen_boxes.append((x, y, r, b))
            # 模拟实机悬停态：若右边界超过按钮右端菱形(x>=760)，OCR 会多读出一个 '口'
            if r >= 760:
                return ('跳过并退出', '口')
            if x == 490 and r <= 750:
                return ('跳过并退出',)
            return ()

        def hit(name, x, y, r, b, threshold=.90):
            return {
                'coffee_complete': (959, 202),
                'coffee_stars': (1046, 248),
                'coffee_skip': (618, 990),
                'coffee_again': (960, 990),
                'coffee_claim': (1298, 988),
            }.get(name)

        with patch.object(coffee, 'read_region_words', side_effect=read_words):
            state = player.step(frame, task, hit)

        self.assertEqual(state['page'], 'campaign_exit')
        self.assertEqual(state['click'], (618, 990))
        self.assertEqual(state['label'], '不领奖并返回列表')
        self.assertTrue(state['won'])
        # 核实确实用了避开右端菱形的紧框
        self.assertTrue(seen_boxes and all(r <= 750 for _, _, r, _ in seen_boxes))

    def test_coffee_guard_allows_tiny_hover_jitter_on_left_exit_but_blocks_drift_to_claim(self):
        """落位复核允许左侧退出按钮 2px 悬停微抖，但若变化或漂移到重新挑战/领取奖励必须拦截。"""
        win = NS(hwnd=21)

        def run_once(hover_state):
            executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
            clicked = []

            def click(key, pt, guard):
                guard()
                native.point = pt
                guard()
                clicked.append((key, pt))
                native.point = None

            native = NS(hwnd_window=win, target=21, size=(1920, 1080), point=None,
                        check=Mock(), click_client=Mock(side_effect=click))
            before = dict(page='campaign_exit', click=(618, 990), label='不领奖并返回列表', won=True)
            stop = dict(page='stuck', label='完成')
            stream = iter([before, before, hover_state, stop])

            def make_player():
                p = coffee.Player()
                p.campaign_level = 1
                p.campaign_played = True
                p.step = Mock(side_effect=lambda *a: next(stream, stop))
                return p

            def next_frame():
                executor._last_frame_time += 1
                return np.zeros((1080, 1920, 3), np.uint8)

            task = NS(
                executor=executor,
                next_frame=next_frame,
                config={'领取次数': 0, '通关后进入下一关': True, '当前关为末关': False,
                        '末关额外次数': 0, '总超时（秒）': 60},
                ocr=Mock(return_value=[]),
                sleep=Mock(),
                info_set=Mock(),
            )
            journal = ActionJournal(self.root_path, self.legacy_estate)
            with acquire_window_lease() as lease:
                res = run_activity(task, native, lease, journal, 'coffee', make_player, ())
            return res, clicked

        # 1) 左侧退出按钮悬停后 2px 微抖 → 安全放行点击左侧
        res, clicked = run_once(dict(page='campaign_exit', click=(620, 990), label='不领奖并返回列表', won=True))
        self.assertEqual(res, '完成')
        self.assertEqual(clicked, [('activity_campaign_exit', (618, 990))])

        # 2) 若漂移到「重新挑战」或「领取奖励」区域 → 必须抛 RuntimeError 拦截
        for bad in (
            dict(page='campaign_exit', click=(960, 990), label='不领奖并返回列表', won=True),
            dict(page='campaign_exit', click=(1298, 988), label='不领奖并返回列表', won=True),
            dict(page='transition'),
            dict(page='result', won=True, again=(960, 990)),
        ):
            with self.assertRaisesRegex(RuntimeError, '咖啡结算或结束提示已变化'):
                run_once(bad)

    def test_free_campaign_waits_for_next_stage_unlock_and_stops_at_final_stage_with_old_pending(self):
        """不领奖免费连关：未解锁下一关不盲点；确认解锁后连打到末关「理论与实践」停止；旧 20 行程待核账保留并仍拦付费。"""
        legacy = {
            'token': 'coffee:coffee_reward:1766000000999',
            'module_id': 'coffee',
            'action_id': 'coffee_reward',
            'target_key': 'coffee_claim',
            'expected_page': 'result',
            'expected_effect': '空闲行程 120 → 100，获得道具 20000',
            'created_at': '2026-12-19T22:00:00+08:00',
            'uncertain': '咖啡工坊领奖未核验：RuntimeError',
        }
        self.root_path.write_text(json.dumps(legacy, ensure_ascii=False), encoding='utf8')
        journal = ActionJournal(self.root_path, self.legacy_estate)

        # 验证未解锁紧邻关时只返回 transition，不返回 select 盲点
        frame = np.zeros((1080, 1920, 3), np.uint8)
        frame[101:142, 113:234] = 220
        frame[912:952, 1613:1725] = 220
        for i in range(2):  # 仅解锁前 2 关（index 0, 1），index 2 未亮起
            y = round(270 + 106.67 * i)
            frame[y - 38:y + 6, 280:337] = 220
            for x in (97, 132, 168):
                frame[y - 12:y + 12, x - 13:x + 13, 1] = 230
        player = coffee.Player()
        player.campaign_level = 1
        player.next_level = 2
        player.campaign_won = True
        task = NS(ocr=Mock(), config={'领取次数': 0, '通关后进入下一关': True, '当前关为末关': False})

        def hit_list(name, *a, **kw):
            return {'coffee_daily': (100, 60), 'coffee_active': (150, 120),
                    'coffee_start': (1660, 934)}.get(name)

        with patch.object(coffee, 'read_region_words', side_effect=lambda f, t, x, y, r, b:
                          (STAGES[1],) if x == 526 else (STAGES[2],) if x == 73 else ()):
            # 下一关（index 2）未亮起 → 不点击 select
            self.assertEqual(player.step(frame, task, hit_list)['page'], 'transition')
            # 下一关（index 2）亮起解锁 → 立即返回 select
            y2 = round(270 + 106.67 * 2)
            frame[y2 - 38:y2 + 6, 280:337] = 220
            for x in (97, 132, 168):
                frame[y2 - 12:y2 + 12, x - 13:x + 13, 1] = 230
            sel = player.step(frame, task, hit_list)
            self.assertEqual(sel['page'], 'select')
            self.assertEqual(sel['label'], '选择' + STAGES[2])

        # 末关结算不看 20000 奖励金额，直接安全停机
        player.campaign_level = len(STAGES) - 1
        player.next_level = None
        player.campaign_played = True
        with patch.object(coffee, 'read_region_words', return_value=('跳过并退出',)):
            end = player.step(frame, task, lambda n, *a, **kw: {
                'coffee_complete': (959, 202), 'coffee_stars': (1046, 248), 'coffee_skip': (618, 990),
            }.get(n))
        self.assertEqual(end['page'], 'stuck')
        self.assertIn('理论与实践', end['label'])

        # 旧 20 行程待核账仍保留且锁定新的付费领奖
        self.assertFalse(journal.has_pending())
        self.assertTrue(journal.coffee_reward().has_pending())
        paid_task = NS(config={'领取次数': 1}, sleep=Mock())
        ready = coffee_reward.Reward('ready', 120, 300, 20, (1298, 988), 0)
        with self.assertRaises(PendingOperationError):
            coffee_reward.claim_once(paid_task, Mock(), NS(assert_valid=Mock()),
                                     journal, lambda: ready, Mock(), 20)


if __name__ == '__main__':
    unittest.main()
