"""一键日常的先后和运行进度：不连接游戏、不发输入。"""
import importlib.util
from itertools import permutations
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from src.daily_flow import daily_order as order
from src.daily_flow.actions import ActionGateway, WindowLeaseManager
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.journal import NoPendingJournal
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.report import DailyReport, result_rows
from src.daily_flow.window_retry import INTERRUPTIONS, blocked
from tests.test_daily_scopes import GIFT, MAIL, Doubt
from tests.test_pending_records import Fixture

HAS_OK = all(importlib.util.find_spec(name) for name in ('ok', 'numpy', 'PySide6'))
ESTATE, HELP, LETTER, REP, ACH, WEEK, TRAIN, PRESENT, ROAM, BADGE = order.DAILY


class Step:
    """一个替身模块：记下轮到它的时刻和有没有要它留在主菜单。"""
    evidence_level = EvidenceLevel.LIVE_VERIFIED

    def __init__(self, module_id, number, log, *, menu=False, status=ModuleStatus.COMPLETED, note='', on_run=None):
        self.module_id, self.order, self.log = module_id, number, log
        self.title = self.config_key = order.MODULES[module_id]
        self.supports_menu, self.status, self.note, self.on_run = menu, status, note, on_run

    def run(self, task, lease, gateway, keep_menu=False):
        self.log.append((self.module_id, keep_menu))
        if self.on_run:
            self.on_run()
        return ModuleResult(self.module_id, self.status, self.title, self.evidence_level, 1, 1,
                            returned_home=not keep_menu, returned_menu=keep_menu, note=self.note)


def steps(log, **more):
    numbers = dict(estate=10, estate_assist=11, mail=30, reputation=31, achievement=32, weekly_review=34, training=35, gift=38, roam=40, detective=50)
    menus = {'mail', 'reputation', 'achievement', 'weekly_review', 'training', 'roam', 'detective'}  # 真实模块里能从主菜单接着做的
    return [Step(name, number, log, menu=name in menus, **more.get(name, {})) for name, number in numbers.items()]


def config(**more):
    return {'自动执行授权': True, **{key: True for key in order.DAILY}, **more}


def run(task, modules, errors=()):
    INTERRUPTIONS.clear()
    return DailyOrchestrator(task, modules, ActionGateway(task, NoPendingJournal()), config=task.config,
                             lease_manager=WindowLeaseManager(), propagate_exceptions=errors).run()


MORE = [*order.EXTRAS.values()]     # 日常做完接着跑的，总排在最后


def setUpModule():
    order.shown = True


def tearDownModule():
    order.shown = False


class OrderTests(unittest.TestCase):
    def test_original_interface_always_runs_in_the_original_order(self):
        with patch.object(order, 'shown', False):
            saved = {order.KEY: [BADGE, ROAM, LETTER]}
            modules = steps([])
            before = [module.order for module in modules]
            self.assertEqual([m.order for m in order.apply(modules, saved)], before)
            self.assertEqual(order.place(TRAIN, saved, 35), 35)
            self.assertEqual(saved, {order.KEY: [BADGE, ROAM, LETTER]})  # 换回新界面时还在

    def test_empty_or_broken_setting_keeps_the_original_order(self):
        for saved in ({}, None, {order.KEY: []}, {order.KEY: None}, {order.KEY: '邮件'}, {order.KEY: [1, None, '没有这项']}):
            with self.subTest(saved=saved):
                self.assertEqual(order.arranged(saved), list(order.DEFAULT))
                modules = steps([])
                before = [module.order for module in modules]
                self.assertEqual([m.order for m in order.apply(modules, saved)], before)
                self.assertEqual(order.place(TRAIN, saved, 35), 35)

    def test_saved_order_is_completed_and_cleaned(self):
        self.assertEqual(order.arranged({order.KEY: [BADGE, BADGE, '已经没有的项目', ESTATE]}),
                         [BADGE, ESTATE, HELP, LETTER, REP, ACH, WEEK, TRAIN, PRESENT, ROAM, *MORE])
        # 漏掉的（比如以后新增的）跟在默认顺序里它前面那一项后面
        self.assertEqual(order.arranged({order.KEY: [HELP, LETTER, ESTATE, ROAM, BADGE, PRESENT]}),
                         [HELP, LETTER, REP, ACH, WEEK, TRAIN, ESTATE, ROAM, BADGE, PRESENT, *MORE])
        for some in permutations(order.DAILY, 3):
            full = order.arranged({order.KEY: list(some)})
            self.assertEqual((sorted(full[:len(order.DAILY)]), full[len(order.DAILY):]), (sorted(order.DAILY), MORE))
            self.assertEqual([key for key in full if key in some], list(some))

    def test_save_round_trip_and_default_is_stored_empty(self):
        saved = {}
        wanted = [LETTER, *[key for key in order.DAILY if key != LETTER], *MORE]
        self.assertEqual(order.save(saved, wanted), wanted)
        self.assertEqual(order.arranged(saved), wanted)
        order.save(saved, order.DAILY)
        self.assertEqual(saved[order.KEY], [])

    def test_modules_run_in_the_saved_order(self):
        for wanted in (list(reversed(order.DAILY)), [ROAM, ESTATE, BADGE, LETTER, REP, ACH, WEEK, PRESENT, HELP, TRAIN]):
            with self.subTest(wanted=wanted):
                log, saved = [], config()
                order.save(saved, wanted)
                report = run(SimpleNamespace(config=saved), order.apply(steps(log), saved))
                self.assertEqual([order.MODULES[name] for name, _ in log], wanted)
                self.assertEqual(report.overall_status, 'completed')

    def test_menu_handover_follows_the_new_neighbour(self):
        # 只有后面那一项能从主菜单接着做，才留在主菜单
        log, saved = [], config()
        order.save(saved, [REP, ACH, LETTER, ESTATE, ROAM, BADGE, TRAIN, PRESENT, HELP])
        run(SimpleNamespace(config=saved), order.apply(steps(log), saved))
        self.assertEqual(dict(log), dict(reputation=True, achievement=True, weekly_review=True, mail=False, estate=False, roam=True, detective=True,
                                         training=False, gift=False, estate_assist=False))

    def test_disabled_items_are_still_left_out(self):
        log, saved = [], config(**{LETTER: False, HELP: False})
        order.save(saved, reversed(order.DAILY))
        run(SimpleNamespace(config=saved), order.apply(steps(log), saved))
        self.assertEqual([order.MODULES[name] for name, _ in log], [BADGE, ROAM, PRESENT, TRAIN, WEEK, ACH, REP, ESTATE])


class LockTests(Fixture):
    def test_one_locked_item_does_not_stop_the_others_in_any_order(self):
        for first in (LETTER, PRESENT):
            with self.subTest(first=first):
                self.addCleanup(INTERRUPTIONS.clear)
                INTERRUPTIONS.clear()
                saved = {'自动执行授权': True}
                order.save(saved, [first, *[key for key in order.DAILY if key != first]])
                task = SimpleNamespace(config=saved, recover_daily=lambda *_: 'home')
                mail, gift = Doubt(MAIL, '邮件'), Doubt(GIFT, '每日送礼')
                gift.config_key, mail.config_key = PRESENT, LETTER
                order.apply([mail, gift], saved)
                self.assertEqual(mail.order < gift.order, first == LETTER)
                report = DailyOrchestrator(task, [mail, gift], ActionGateway(task, self.journal), config=saved,
                                           lease_manager=WindowLeaseManager()).run()
                self.assertEqual(len(report.modules), 2)
                for record in self.journal.scoped_records().values():
                    self.archive(record)


class ProgressTests(unittest.TestCase):
    def task(self, **more):
        saved = config(**{HELP: False}, **more)
        return SimpleNamespace(config=saved, manual_daily=True, running=True, info={})

    def test_every_stage_is_visible_while_running(self):
        task, seen, log = self.task(), {}, []

        def look():
            seen['now'] = order.progress(task)
            task.info['送礼进度'] = '送给汀思黎 3 件，古董币剩 500'
            seen['news'] = order.progress(task)[PRESENT]

        task.info['送礼进度'] = '上一轮留下的话'
        run(task, steps(log, gift=dict(on_run=look), mail=dict(status=ModuleStatus.SKIPPED_NO_WORK, note='没有新邮件'),
                        training=dict(status=ModuleStatus.FAILED, note='没有找到入口')))
        now = seen['now']
        self.assertEqual({key: value[0] for key, value in now.items()},
                         {ESTATE: 'done', LETTER: 'skip', REP: 'done', ACH: 'done', WEEK: 'done', TRAIN: 'fail', PRESENT: 'now',
                          ROAM: 'wait', BADGE: 'wait'})
        self.assertEqual(now[ESTATE][1], '已完成')
        self.assertIn('没有新邮件', now[LETTER][1])
        self.assertIn('失败：', now[TRAIN][1])
        self.assertEqual(now[PRESENT][1], '正在送礼')
        self.assertEqual(seen['news'][1], '送给汀思黎 3 件')
        self.assertGreaterEqual(now[PRESENT][2], 0)

    def test_last_round_stays_after_the_run_and_matches_the_result_rows(self):
        task = self.task()
        report = run(task, steps([], roam=dict(status=ModuleStatus.PARTIAL, note='还有一格没领')))
        task.running = False
        shown = order.progress(task)
        rows = {key.removeprefix('结果 · '): value for key, value in result_rows(report)}
        for name in (ESTATE, LETTER, REP, ACH, WEEK, TRAIN, PRESENT, ROAM, BADGE):
            self.assertEqual(shown[name][1], rows[name])
        self.assertEqual(shown[ROAM][0], 'fail')
        self.assertNotIn(HELP, shown)
        self.assertTrue(all(value[2] >= 0 for value in shown.values()))
        order.forget(task)
        self.assertEqual(order.progress(task), {})

    def test_stopped_half_way(self):
        class Stop(Exception):
            pass

        def stop():
            raise Stop

        task = self.task()
        with self.assertRaises(Stop):
            run(task, steps([], mail=dict(on_run=stop)), errors=(Stop,))
        task.running = False
        shown = order.progress(task)
        self.assertEqual((shown[ESTATE][0], shown[LETTER][:2]), ('done', ('fail', '中途停止')))
        self.assertNotIn(ROAM, shown)

    def test_old_record_blocks_the_whole_round(self):
        class Busy(NoPendingJournal):
            def has_pending(self):
                return True

            def pending_message(self):
                return '存在未核验的操作，待核文件=daily-pending.json 操作=mail:mail-1'

        task = self.task()
        DailyOrchestrator(task, steps([]), ActionGateway(task, Busy()), config=task.config,
                          lease_manager=WindowLeaseManager()).run()
        self.assertEqual({value[:2] for value in order.progress(task).values()}, {('skip', '未开始')})

    def test_skipped_while_building_is_shown_at_once(self):
        task = self.task()
        task._build_skips = [ModuleResult('training', ModuleStatus.NOT_AUTHORIZED, '历练', note='请选择分类和副本')]
        order.follow(task, DailyReport.create(), [step for step in steps([]) if step.module_id != 'training'])
        shown = order.progress(task)
        self.assertEqual(shown[TRAIN][:2], ('skip', '已跳过（未授权）：请选择分类和副本'))
        self.assertEqual({value[0] for key, value in shown.items() if key != TRAIN}, {'wait'})

    def test_before_the_first_item_everything_waits(self):
        task = self.task()
        self.assertEqual(set(order.progress(task)), set(order.DAILY) - {HELP})
        self.assertEqual({value[0] for value in order.progress(task).values()}, {'wait'})
        task.running = False
        self.assertEqual(order.progress(task), {})

    def test_covered_window_is_named_only_while_waiting(self):
        task, seen = self.task(), []
        tries = iter((True, False))

        def covered():
            if next(tries):
                raise blocked('游戏窗口被挡住')
            seen.append(order.progress(task)[LETTER][1])

        task.wait_window_ready = lambda *_: seen.append(order.progress(task)[LETTER][1]) or True
        run(task, steps([], mail=dict(on_run=covered)))
        self.assertEqual(seen, ['游戏窗口被挡住，等待窗口恢复', '正在领取邮件附件'])
        self.assertEqual(order.progress(task)[LETTER][:2], ('done', '已完成'))

    def test_other_callers_get_nothing_extra(self):
        task = SimpleNamespace(config=config(), info={})
        run(task, steps([]))
        self.assertFalse(hasattr(task, 'daily_report') or hasattr(task, 'daily_now'))
        self.assertEqual(order.progress(task), {})


@unittest.skipUnless(HAS_OK, '需要 OK、numpy 和 PySide6')
class DailyTaskTests(unittest.TestCase):
    def setUp(self):
        from tests.test_task_settings import make
        self.task = make('DailyUnifiedTask')
        self.task.config = dict(self.task.default_config)

    def test_default_matches_the_real_modules(self):
        from src.tasks import DailyUnifiedTask as entry
        real = [entry.EstateModule, entry.estate_assist.EstateAssistModule, entry.MailModule,
                entry.ReputationModule, entry.AchievementModule, entry.weekly_plan_runner.WeeklyPlanModule, entry.DailyTraining,
                entry.gift.GiftModule, entry.RoamModule, entry.DetectiveModule]
        real.sort(key=lambda module: module.order)
        self.assertEqual(tuple(order.MODULES[module.module_id] for module in real), order.DAILY)
        self.assertEqual(entry.training_run.training_options.AUTO, TRAIN)
        for module in real:
            if module is not entry.DailyTraining and module is not entry.weekly_plan_runner.WeeklyPlanModule:
                self.assertEqual(module.config_key, order.MODULES[module.module_id])
        for key in order.DAILY:
            self.assertIn(key, self.task.default_config)

    def test_hidden_setting_and_built_modules(self):
        from src import task_settings
        self.assertEqual(self.task.default_config[order.KEY], [])
        self.assertNotIn(order.KEY, self.task.config_type[task_settings.ADVANCED]['sub_configs'][True])
        with patch('src.tasks.DailyUnifiedTask.load_local_profiles', return_value={}):
            plain = self.task.build_modules()
            self.assertEqual([m.order for m in plain], sorted(type(m).order for m in plain))
            order.save(self.task.config, [BADGE, *[key for key in order.DAILY if key != BADGE]])
            moved = sorted(self.task.build_modules(), key=lambda module: module.order)
        self.assertEqual(moved[0].module_id, 'detective')
        self.assertEqual([m.module_id for m in moved[1:]], [m.module_id for m in plain[:-1]])

    def test_skipped_training_is_reported_at_its_own_place(self):
        from src.tasks import DailyUnifiedTask as entry
        order.save(self.task.config, [TRAIN, *[key for key in order.DAILY if key != TRAIN]])
        self.task.config[TRAIN] = True
        done = [ModuleResult('estate', ModuleStatus.COMPLETED, ESTATE, returned_home=True),
                ModuleResult('mail', ModuleStatus.COMPLETED, LETTER, returned_home=True)]
        report = DailyReport.create()
        report.modules.extend(done)
        with patch.object(entry, 'load_local_profiles', return_value={}), \
                patch.object(entry, 'DailyOrchestrator') as conductor, \
                patch.object(DailyReport, 'save', return_value='report.json'), patch.object(entry, 'og'), \
                patch.object(entry, 'ActionGateway'), patch.object(entry, 'ActionJournal'), \
                patch.object(self.task, 'check_runtime'), patch.object(self.task, 'info_set'):
            conductor.return_value.run.return_value = report
            self.task.run()
        self.assertEqual([m.module_id for m in report.modules], ['training', 'estate', 'mail'])


if __name__ == '__main__':
    unittest.main()
