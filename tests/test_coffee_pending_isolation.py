"""咖啡 20 行程待核账严格隔离、遮挡重试与红藤开关/新角色首关回归测试。"""
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType, SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

from src.daily_flow.actions import acquire_window_lease
from src.daily_flow.activities import run_activity
from src.daily_flow.contracts import ActionPlan
from src.daily_flow.journal import ActionJournal, PendingOperationError
from src.daily_flow.key_runtime import hold_keys
from src.daily_flow.modules import coffee, coffee_reward, vine, vine_progress
from src.daily_flow.modules.coffee_business import STAGES
from src.daily_flow.window_retry import WindowTemporarilyBlocked


def _write_legacy_coffee_pending(path: Path):
    record = {
        'token': 'coffee:coffee_reward:1766000000000',
        'module_id': 'coffee',
        'action_id': 'coffee_reward',
        'target_key': 'coffee_claim',
        'expected_page': 'result',
        'expected_effect': '空闲行程 260 → 240，获得道具 20000',
        'created_at': '2026-12-19T20:00:00+08:00',
        'uncertain': '咖啡工坊领奖未核验：RuntimeError',
    }
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding='utf8')
    return record


class CoffeePendingIsolationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root_path = Path(self.tmp.name) / 'daily-pending.json'
        self.legacy_estate = Path(self.tmp.name) / 'estate-pending.txt'

    def test_legacy_coffee_pending_is_isolated_to_coffee_scope_and_not_auto_cleared(self):
        original = _write_legacy_coffee_pending(self.root_path)
        journal = ActionJournal(self.root_path, self.legacy_estate)

        # 1) 主待核账（红藤、旅馆、日常等无关任务）不被旧咖啡记录卡死
        self.assertFalse(journal.has_pending())
        journal.assert_clear()

        # 2) 旧记录被原样迁入咖啡独立待核文件，未被删除或归档
        coffee_scope = journal.coffee_reward()
        self.assertTrue(coffee_scope.has_pending())
        self.assertTrue(coffee_scope.path.is_file())
        self.assertEqual(json.loads(coffee_scope.path.read_text(encoding='utf8')), original)

        # 3) 待核消息写清操作、状态、预期与文件路径（明确区别于日志）
        msg = coffee_scope.pending_message()
        self.assertIn('coffee:coffee_reward', msg)
        self.assertIn('咖啡工坊领奖', msg)
        self.assertIn('免费刷关', msg)
        self.assertIn('清空日志无效', msg)
        self.assertIn(str(coffee_scope.path), msg)

    def test_corruption_blocks_all_but_vine_reward_only_blocks_paid_claims(self):
        self.root_path.write_text('{broken json', encoding='utf8')
        journal = ActionJournal(self.root_path, self.legacy_estate)
        self.assertTrue(journal.has_pending())
        with self.assertRaises(PendingOperationError):
            journal.assert_clear()

        # 红藤和咖啡共用空闲行程。两者的记录分开，不能互相核销。
        vine_record = {
            'token': 'vine:vine_reward:1766000000001',
            'module_id': 'vine',
            'action_id': 'vine_reward',
            'target_key': 'vine_claim',
            'expected_page': 'result',
            'expected_effect': '空闲行程 100 → 95',
            'created_at': '2026-12-19T20:00:00+08:00',
            'uncertain': '红藤领奖未核验',
        }
        self.root_path.write_text(json.dumps(vine_record, ensure_ascii=False), encoding='utf8')
        self.assertFalse(journal.has_pending())
        self.assertTrue(journal.coffee_reward().has_pending())
        self.assertIn('daily-pending-vine.json', journal.coffee_reward().pending_message())
        self.assertFalse(journal.coffee_reward().path.exists())

    def test_holding_old_coffee_pending_allows_free_campaign_but_still_locks_paid_claim(self):
        """持有旧 20 行程待核记录时：免费刷关与自动连关可继续；付费领奖即使见到入口/列表/新局也依然锁定。"""
        original = _write_legacy_coffee_pending(self.root_path)
        journal = ActionJournal(self.root_path, self.legacy_estate)
        win = NS(hwnd=7)
        native = NS(hwnd_window=win, target=7, size=(1920, 1080),
                    check=Mock(), click_client=Mock())
        executor = NS(method=NS(hwnd_window=win), feature_set=Mock(),
                      _last_frame_time=0, check_enabled=Mock())
        info_calls = []

        # --- 第一部分：免费模式（领取次数=0）开启自动下一关，完整从第 1 关推进到末关 ---
        frames, tags = [], {}
        blank = np.zeros((1080, 1920, 3), np.uint8)

        def add(phase, stage, unlocked, wins=0, keys=()):
            frame = np.zeros_like(blank)
            key = len(tags) + 1
            frame[0, 0, 0] = key
            tags[key] = phase, stage, set(keys)
            if phase == 'list':
                frame[101:142, 113:234] = 220
                frame[912:952, 1613:1725] = 220
                for i in range(unlocked + 1):
                    y = round(270 + 106.67 * i)
                    frame[y - 38:y + 6, 280:337] = 220
                    for j, x in enumerate((97, 132, 168)):
                        frame[y - 12:y + 12, x - 13:x + 13, 1] = 230
                        if j == 0 and i < wins:
                            frame[y - 12:y + 12, x - 5:x + 5, 1] = 60
            frames.extend([frame] * 3)

        daily = ['daily', 'active', 'start']
        for stage in range(len(STAGES)):
            add('list', stage, stage, wins=stage,
                keys=daily + (['stage'] if stage == len(STAGES) - 1 else []))
            add('play', stage, stage, keys=['beans', 'cups'])
            if stage < len(STAGES) - 1:
                add('result', stage, stage, keys=['complete', 'skip'])
                add('list', stage, stage + 1, wins=stage + 1, keys=daily)
            else:
                add('result', stage, stage, keys=['complete', 'skip', 'claim', 'again', 'stars'])

        task = NS(
            executor=executor,
            config={'总超时（秒）': 60, '末关额外次数': 0,
                    '当前关为末关': False, '通关后进入下一关': True, '领取次数': 0},
            ocr=Mock(return_value=[]),
            sleep=Mock(),
            info_set=lambda k, v: info_calls.append((k, v)),
        )

        def next_frame():
            i = executor._last_frame_time
            executor._last_frame_time += 1
            return frames[i].copy()

        def read(frame, _task, x, y, r, b):
            phase, stage, _ = tags[frame[0, 0, 0]]
            if x == 526:
                return (STAGES[stage],)
            if x == 73:
                return (STAGES[stage + 1],)
            if x == 490:
                return ('跳过并退出',)
            return ()

        def match(frame, fs, spec, threshold):
            _, _, keys = tags[frame[0, 0, 0]]
            key = spec.name.removeprefix('sp_auto_coffee_')
            known = {'start': (1660, 934), 'skip': (620, 986),
                     'claim': (1298, 990), 'again': (960, 990)}
            return known.get(key, (100, 100)) if key in keys else None

        task.next_frame = next_frame
        with (acquire_window_lease() as lease,
              patch.object(coffee, 'read_region_words', side_effect=read),
              patch('src.daily_flow.activities.unique_hit', side_effect=match)):
            status = run_activity(task, native, lease, journal, 'coffee', coffee.Player, ())

        # 免费流程完全照常跑通到末关
        self.assertIn('末关', status)
        self.assertTrue(any(k == '咖啡待核记录' for k, _ in info_calls))
        # 并且看到入口、关卡列表并跑完新局之后，旧 20 行程记录仍然原封不动存在！
        coffee_scope = journal.coffee_reward()
        self.assertTrue(coffee_scope.has_pending())
        self.assertEqual(json.loads(coffee_scope.path.read_text(encoding='utf8')), original)

        # --- 第二部分：切回付费领奖（领取次数=1），仍被严格锁定，不能自动归档放开扣费 ---
        paid_native = NS(hwnd_window=win, target=7, size=(1920, 1080),
                         check=Mock(), click_client=Mock())
        paid_executor = NS(method=NS(hwnd_window=win), feature_set=Mock(), _last_frame_time=0)
        paid_task = NS(
            executor=paid_executor,
            config={'总超时（秒）': 60, '末关额外次数': 0,
                    '当前关为末关': True, '通关后进入下一关': False, '领取次数': 1},
            ocr=Mock(return_value=[]),
            sleep=Mock(),
            info_set=Mock(),
            next_frame=lambda: blank.copy(),
        )
        with acquire_window_lease() as lease:
            with self.assertRaises(PendingOperationError) as err:
                run_activity(paid_task, paid_native, lease, journal, 'coffee', coffee.Player, ())
        self.assertIn('咖啡工坊领奖', str(err.exception))
        paid_native.click_client.assert_not_called()
        # 直接调用 claim_once 同样被锁定，绝不点击
        ready = coffee_reward.Reward('ready', 260, 300, 20, (1298, 988), 0)
        with self.assertRaises(PendingOperationError):
            coffee_reward.claim_once(paid_task, paid_native, NS(assert_valid=Mock()),
                                     journal, lambda: ready, Mock(), 20)
        paid_native.click_client.assert_not_called()
        self.assertTrue(coffee_scope.has_pending())

    def test_coffee_key_hold_obstruction_releases_key_retries_every_2s_and_resumes(self):
        """遮挡/失焦时先松键，每 2 秒用新帧复核（最多 3 次），恢复后从原步骤继续。"""
        win = NS(hwnd=8)
        executor = NS(method=NS(hwnd_window=win), feature_set=Mock(),
                      _last_frame_time=0, check_enabled=Mock())
        events = []
        ctl = NS(press=lambda k: events.append('+' + k),
                 release=lambda k: events.append('-' + k))
        controller = lambda k: (ctl, k)
        blocked_once = [False]
        guard_calls = [0]

        def check_window():
            guard_calls[0] += 1
            if not blocked_once[0] and '+' + 'space' in events:
                blocked_once[0] = True
                raise WindowTemporarilyBlocked('游戏窗口被临时遮挡')

        def activity_keys(keys, seconds, guard_fn, release_when=None):
            hold_keys(controller, keys, seconds, guard_fn, release_when=release_when)

        native = NS(hwnd_window=win, target=8, size=(1920, 1080),
                    check=check_window, click_client=Mock(), activity_keys=activity_keys)
        sleeps = []
        task = NS(
            executor=executor,
            config={'总超时（秒）': 60, '末关额外次数': 0,
                    '当前关为末关': False, '通关后进入下一关': False, '领取次数': 0},
            ocr=Mock(return_value=[]),
            sleep=lambda s: sleeps.append(s),
            info_set=Mock(),
        )
        blank = np.zeros((1080, 1920, 3), np.uint8)
        task.next_frame = lambda: (setattr(executor, '_last_frame_time', executor._last_frame_time + 1) or blank.copy())

        step_calls = [0]

        class StubCoffeePlayer:
            def __init__(self):
                self.heated = False
                self.foam_armed = True

            def step(self, frame, _task, hit):
                step_calls[0] += 1
                if step_calls[0] <= 2:
                    return {'page': 'foam', 'keys': ('space',), 'seconds': .07, 'label': '牛奶打发'}
                return {'page': 'stuck', 'label': '恢复后继续完成'}

        with acquire_window_lease() as lease:
            res = run_activity(task, native, lease, ActionJournal(self.root_path, self.legacy_estate),
                               'coffee', StubCoffeePlayer, ())
        self.assertEqual(res, '恢复后继续完成')
        # 第一次持键中途被遮挡：必须先松开 space，等 2 秒，再重试成功按下并松开
        self.assertEqual(events, ['+space', '-space', '+space', '-space'])
        self.assertEqual(sleeps.count(2.0), 1)

    def test_coffee_claim_post_submit_obstruction_only_rereads_and_never_reclicks(self):
        """咖啡领奖点击后遇到短暂遮挡，只读新帧核验到账（2 秒×最多 3 次），绝不重发点击。"""
        journal = ActionJournal(self.root_path, self.legacy_estate)
        ready = coffee_reward.Reward('ready', 260, 300, 20, (1298, 988), 0)
        paid = coffee_reward.Reward('paid', 240, 300, 0, None, 20000)
        sleeps = []
        task = NS(config={'领取次数': 1}, sleep=lambda s: sleeps.append(s), info_set=Mock())
        native = Mock()
        clicked = [False]

        def click(*a, **kw):
            clicked[0] = True

        native.click_client.side_effect = click
        blocked_count = [0]

        def guard():
            if clicked[0] and blocked_count[0] < 2:
                blocked_count[0] += 1
                raise WindowTemporarilyBlocked('领奖后短暂遮挡')

        stream = iter([ready, ready, ready, paid, paid])
        spent = coffee_reward.claim_once(task, native, NS(assert_valid=Mock()),
                                         journal, lambda why=None: next(stream, None), guard, 20)
        self.assertEqual(spent, 20)
        native.click_client.assert_called_once()
        self.assertEqual(sleeps.count(2.0), 2)
        self.assertFalse(journal.coffee_reward().has_pending())


def _ok_task_modules():
    """非 Windows 且未装 OK 运行库时，给 src.tasks.ActivityTask 的两个导入提供替身。

    只在单个用例的 patch.dict(sys.modules) 范围内生效，退出后连同期间导入的模块一起还原。
    Windows 或已装 ok 时返回空字典，用例照常导入真实 OK。
    """
    if sys.platform == 'win32' or importlib.util.find_spec('ok') is not None:
        return {}
    ok = ModuleType('ok')
    ok.BaseTask = type('BaseTask', (), {})
    kit = ModuleType('ok.ui.qt.kit')
    kit.icon = lambda name: None
    return {'ok': ok, 'ok.ui': ModuleType('ok.ui'), 'ok.ui.qt': ModuleType('ok.ui.qt'), 'ok.ui.qt.kit': kit}


class VineSwitchesAndRoleFirstStageTests(unittest.TestCase):
    def test_vine_defaults_es_and_local_shop_without_paid_claims(self):
        """核查红藤全部任务开关默认值：付费领奖与卖卡均默认关闭，策略/切角色/重挑战开关齐备。"""
        stubs = _ok_task_modules()
        if stubs:  # 有真实 OK 时不碰 sys.modules，保持 Windows 上的原有导入
            self.enterContext(patch.dict(sys.modules, stubs))
        from src.tasks.ActivityTask import CoffeeTask, VineTask
        from src.daily_flow.modules.vine_plan import ES_POLICY, POLICIES, POLICY_OPTION
        from src.daily_flow.modules.vine_roles import AUTO_ROLE_OPTION
        from src.daily_flow.modules.vine_sale import SALE_OPTION

        class DummyBase:
            def __init__(self, *a, **kw):
                self.default_config = {}
                self.config_type = {}
                self.config_description = {}

        with patch('src.tasks.ActivityTask.BaseSPTask.__init__', DummyBase.__init__), \
                patch('src.tasks.ActivityTask.icon', return_value=None):
            vt = VineTask()
            ct = CoffeeTask()

        self.assertEqual(vt.default_config['领取次数'], 0)
        self.assertTrue(vt.default_config[SALE_OPTION])
        self.assertTrue(vt.default_config['使用秘密线索升级牌型'])
        self.assertTrue(vt.default_config[AUTO_ROLE_OPTION])
        self.assertTrue(vt.default_config[vine.PAID_ADVANCE_OPTION])
        self.assertEqual(vt.default_config[POLICY_OPTION], ES_POLICY)
        self.assertEqual(vt.config_type[POLICY_OPTION]['options'], list(POLICIES))
        self.assertEqual(vt.default_config[vine.RETRY_OPTION], 3)

        # 咖啡简洁选项：连关默认开且取消隐藏，付费领奖默认 0
        self.assertEqual(ct.default_config['领取次数'], 0)
        self.assertTrue(ct.default_config['通关后进入下一关'])
        self.assertNotIn('hidden', ct.config_type.get('通关后进入下一关', {}))
        self.assertEqual(ct.default_config['总超时（秒）'], 1800)

    def test_vine_role_switch_to_fresh_zero_progress_role_allows_first_stage(self):
        """切到 0/3 新角色（如阿芙）后左栏仅第 1 关无勾锁时可开打；同角色切关仍禁止第 1 关。"""
        frame = np.zeros((1080, 1920, 3), np.uint8)
        # 构造 3 关：第 1 关选中且无勾锁，第 2、3 关锁定
        y0 = vine_progress.ROWS[0]
        frame[y0 - 45:y0 - 35, 70:250] = (40, 190, 220)
        frame[y0 + 35:y0 + 45, 70:250] = (40, 190, 220)
        for row in vine_progress.ROWS[1:3]:
            frame[row - 10:row + 10, 85:115] = (140, 150, 150)

        self.assertFalse(vine_progress.next_stage_ready(frame, 3))
        self.assertTrue(vine_progress.next_stage_ready(frame, 3, allow_first=True))

    def test_vine_window_obstruction_retries_2s_up_to_3_times_and_recovers_or_stops(self):
        """红藤遮挡/失焦每 2 秒用新帧复核，最多 3 次：恢复则继续原步骤，持续遮挡则安全停止。"""
        win = NS(hwnd=9)
        blank = np.zeros((1080, 1920, 3), np.uint8)

        def run_case(block_times):
            executor = NS(method=NS(hwnd_window=win), feature_set=Mock(),
                          _last_frame_time=0, check_enabled=Mock())
            blocks = [0]
            sleeps = []

            def check():
                if blocks[0] < block_times:
                    blocks[0] += 1
                    raise WindowTemporarilyBlocked('窗口短暂失焦')

            native = NS(hwnd_window=win, target=9, size=(1920, 1080),
                        check=check, click_client=Mock())
            task = NS(
                executor=executor,
                config={'总超时（秒）': 60, '末关额外次数': 0,
                        '当前关为末关': False, '通关后进入下一关': True, '领取次数': 0},
                ocr=Mock(return_value=[]),
                sleep=lambda s: sleeps.append(s),
                info_set=Mock(),
                next_frame=lambda: (setattr(executor, '_last_frame_time', executor._last_frame_time + 1) or blank.copy()),
            )
            step_n = [0]

            class StubVinePlayer:
                def step(self, frame, _task, hit):
                    step_n[0] += 1
                    return {'page': 'stuck', 'label': '红藤已从当前步骤恢复'}

            with acquire_window_lease() as lease:
                res = run_activity(task, native, lease, NS(assert_clear=Mock()),
                                   'vine', StubVinePlayer, ())
            return res, sleeps

        res_ok, sleeps_ok = run_case(2)
        self.assertEqual(res_ok, '红藤已从当前步骤恢复')
        self.assertEqual(sleeps_ok.count(2.0), 2)

        res_stop, sleeps_stop = run_case(10)
        self.assertIn('已复核 3 次', res_stop)
        self.assertEqual(sleeps_stop.count(2.0), 3)
