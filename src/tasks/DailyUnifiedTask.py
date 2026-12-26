"""OK 原生一键日常入口：每次点击运行执行一轮。"""
from ok import og
from src.tasks.BaseSPTask import BaseSPTask
from ok.task.exceptions import FinishedException, TaskDisabledException
from ok.ui.qt.kit import icon

from src.daily_flow.actions import ActionGateway
from src.daily_flow import battle_mode, daily_order, extras
from src.daily_flow.journal import ActionJournal
from src.daily_flow.local_profile import load_local_profiles
from src.daily_flow.modules.estate import EstateModule
from src.daily_flow.modules.detective import DetectiveModule
from src.daily_flow.modules import estate_assist, gift, gift_plan
from src.daily_flow.modules.mail import MailModule
from src.daily_flow.modules.roam import RoamModule
from src import task_settings
from src.daily_flow.modules import combat, energy_refill, training_run
from src.daily_flow.modules.daily_training import DailyTraining
from src.daily_flow.orchestrator import DailyOrchestrator
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.report import (HEADLINE, PENDING_ROW, RESULT_COUNTS, RESULT_PREFIX, display_reason, insert_skipped,
                                   report_failure, result_rows)


# 弹窗或失焦后等待窗口恢复的上限（秒）。超时则停止后续自动输入。
RESUME_WAIT_SECONDS = 60
TIMEOUT = '总超时（秒）'


def migrate_config(raw, config):
    """#142 前的一键日常：「不刷」改由「自动历练」开关表示，场数折算进预算。只收紧、不放宽消费上限。"""
    return training_run.migrate_daily(raw, config)


class DailyUnifiedTask(BaseSPTask):
    manual_daily = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.icon = icon('scan')
        self.name = '一键日常'
        self.description = '从大世界或主菜单开始。历练默认关闭，开启并授权后才消耗精力。按住 F10 停止。'
        self.instructions = ('从大世界或主菜单开始，依次处理城市地产、地产协助、邮件、历练、每日送礼、城中漫游/足迹和侦探行令。'
                             '地产协助默认关闭；开启后领取完成的协助，让原来的人接着去，再给空着的地产派角色，不花东西。'
                             '每日送礼默认关闭；开启后给同伴送他喜欢的礼物，不够时用古董币买，可以关掉购买或限制花费。'
                             '历练默认关闭；开启后按分类选择直达副本，另行授权才消耗精力。默认最高已解锁难度、单倍 30 精力，'
                             '可选双倍 60。不设固定场数：按实际余额、领取倍率、剩余预算和预留精力逐场决定，'
                             '每场结算核验后才继续。运行开始时显示本轮预计最多消耗。'
                             '还可以勾上旅馆、咖啡、红藤、刷狼人、悬赏和速清空闲行程：日常做完后依次接着跑，'
                             '用它们各自的设置，做完退回大世界，最后再领一次足迹和行令。这几项默认都关闭。'
                             '窗口失焦、遮挡、手动操作或按住 F10 时停止并松开按键。')
        self.default_config.update({
            '城市地产': True,
            estate_assist.ENABLED: False,
            '邮件': True,
        })
        training_run.configure(self, daily=True)
        self.default_config.update({
            combat.ATTACK: True,
            combat.OPTIONAL['parry']: True,
            combat.OPTIONAL['dodge']: True,
            combat.FINISH: False,
            '城中漫游/足迹': True,
            '侦探行令': True,
            **gift_plan.DEFAULTS,
            **dict.fromkeys(extras.TASKS, False),
            '保存执行报告': True,
            TIMEOUT: 600,
            daily_order.KEY: [],
        })
        self.config_type[TIMEOUT] = {'min': 60, 'max': 3600}
        self.config_type.update(gift_plan.CONFIG_TYPE)
        task_settings.arrange(
            self, [training_run.training_options.AUTO],
            ['城市地产', estate_assist.ENABLED,
             '邮件', '城中漫游/足迹', '侦探行令', gift_plan.ENABLED, combat.ATTACK, combat.OPTIONAL['parry'],
             combat.OPTIONAL['dodge'], combat.FINISH, *extras.TASKS, '保存执行报告', training_run.RATE, training_run.BUDGET,
             training_run.RESERVE, energy_refill.LIMIT, TIMEOUT],
            descriptions={**combat.DESCRIPTIONS, combat.ATTACK: '仅在本轮开启并授权的历练战斗中生效。',
                          **estate_assist.DESCRIPTIONS, **gift_plan.DESCRIPTIONS, **extras.DESCRIPTIONS},
            tips=combat.TIPS)

    def load_config(self):
        # 迁移出错时关闭消费授权，等用户重新确认。
        task_settings.load(self, super().load_config, migrate_config, {training_run.ALLOW: False})

    def build_modules(self):
        try:
            profiles = load_local_profiles()
        except ValueError as error:
            self.log_warning(f'本地配置无效，邮件、漫游和行令不运行：{error}', screenshot=False)
            profiles = {}
        config = getattr(self, 'config', None) or self.default_config
        self.info_set(training_run.ESTIMATE, training_run.estimate(config, daily=True).text())
        target = training_run.training_options.selected(config, daily=True)
        self._build_skips = []
        if target != training_run.OFF and (target not in training_run.TARGETS or not training_run.authorized(self)):
            reason = ('跳过重案回顾，尚未适配编队' if target == '永恒与瞬息'
                      else '已跳过，请选择分类和副本，并允许消耗精力领奖')
            self.info_set('历练', reason)
            title = f'历练 · {target}' if target in training_run.TARGETS else '历练'
            self._build_skips.append(ModuleResult(DailyTraining.module_id, ModuleStatus.NOT_AUTHORIZED,
                                                  title, DailyTraining.evidence_level,
                                                  note=reason.removeprefix('已跳过，')))
            target = training_run.OFF
        return daily_order.apply([
            EstateModule(),
            estate_assist.EstateAssistModule(),
            MailModule(profiles.get('mail')),
            *([DailyTraining(target)] if target != training_run.OFF else []),
            gift.GiftModule(),  # 足迹里有「向任意角色送出1份礼物」，先送再领
            RoamModule(profiles.get('roam')),
            DetectiveModule(profiles.get('detective')),
        ], config)

    def check_exit_policy(self):
        if self.executor.exit_event.is_set():
            raise FinishedException()
        if (getattr(self, 'exit_after_task', False) or getattr(self.executor, 'exit_after_task', False)
                or getattr(self, 'config', {}).get('Exit After Task')):
            self.log_warning('一键日常不允许完成后退出游戏，请先关闭该设置。', screenshot=False)
            raise TaskDisabledException()
        gateway = getattr(self, '_training_gateway', None)
        if gateway is not None and gateway.expired():
            raise RuntimeError('一键日常总超时，停止历练')

    def check_runtime(self):
        self.check_exit_policy()
        self.executor.check_enabled()

    def prepare_daily(self, lease, journal):
        self._daily_simple_confirmed = False
        if not battle_mode.available():
            self.info_set('操作模式', '缺少设置模板，未切换')
            return
        self.check_runtime()
        journal.assert_clear()
        native = self.executor.interaction.foreground_input()
        try:
            battle_mode.ensure_simple(self, native, lease, journal)
            self._daily_simple_confirmed = True
        finally:
            if native in native.hwnd_window.visible_monitors:
                native.hwnd_window.visible_monitors.remove(native)

    def recover_daily(self, next_module, lease, gateway):
        # 不按键。用下一项的原生识别器确认入口；有待核验记录时不试图恢复。
        from src.daily_flow.modules.pc_ui import ENTRY
        from src.daily_flow.modules.reward_ui import HOME, MENU, PC, NativeReader, NativeRewardDriver, Profile
        self.check_runtime()
        gateway.journal.assert_clear()
        mode = getattr(next_module, 'mode', 'roam')
        if mode not in ENTRY:
            return None
        native = self.executor.interaction.foreground_input()
        try:
            driver = NativeRewardDriver(native, self, lease, gateway, allowed_actions=())
            read = NativeReader(self, driver, Profile(execution_scope=PC), mode)
            previous = None
            # 首轮加三轮只读复核，保留同一窗口和独立新帧检查。
            from src.daily_flow.window_retry import INTERRUPTIONS
            for index in range(24):
                if INTERRUPTIONS.hard_stop is not None or INTERRUPTIONS.blocked is not None:
                    return None
                if index and index % 6 == 0:
                    self.info_set('返回复核', f'{index // 6}/3')
                gateway.journal.assert_clear()
                if gateway.expired():
                    return None
                view = read()
                confirmed = ('home' if view.page == HOME else 'menu' if
                             view.page == MENU and getattr(next_module, 'supports_menu', False)
                             and view.target(ENTRY[mode]) is not None else None)
                if confirmed and previous == view:
                    return confirmed
                previous = view if confirmed else None
                self.sleep(.15)
            return None
        finally:
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)

    def wait_window_ready(self, lease, gateway):
        """弹窗或失焦后只读等待：不切前台、不发送输入。窗口连续 2 秒可用才继续。"""
        from time import monotonic
        from src.estate_live import window_ready
        from src.daily_flow.window_retry import wait_until_ready

        def check():
            self.check_runtime()
            lease.assert_valid()
            if gateway.journal.has_pending() or gateway.expired():
                raise RuntimeError('有待核验记录或已超时，不再等待')

        try:
            return wait_until_ready(window_ready, check=check, sleep=self.sleep, clock=monotonic,
                                    timeout=RESUME_WAIT_SECONDS)
        except RuntimeError as error:
            self.info_set('窗口打断', f'停止等待：{error}')
            return False

    def run(self):
        config = dict(getattr(self, 'config', None) or self.default_config)
        # 一次性手动任务。显式禁用始终优先，旧设置无需迁移。
        config.setdefault('自动执行授权', True)
        config.setdefault('侦探行令', False)
        config.setdefault(gift_plan.ENABLED, False)
        config.setdefault(estate_assist.ENABLED, False)
        self.check_runtime()
        self._daily_simple_confirmed = False
        journal = ActionJournal()
        gateway = ActionGateway(self, journal)
        self.clear_results()
        modules = self.build_modules()
        orchestrator = DailyOrchestrator(
            self, modules, gateway, config=config,
            propagate_exceptions=(FinishedException, TaskDisabledException))
        report = orchestrator.run()
        orders = {module.module_id: getattr(module, 'order', 0) for module in modules}
        for skipped in getattr(self, '_build_skips', ()):
            order = daily_order.place(training_run.training_options.AUTO, config, DailyTraining.order)
            insert_skipped(report, skipped, order, orders)
        more = extras.chosen(config)
        if more and extras.run(self, report, more):
            self.claim_again(config, report)
        self.show_results(report)
        try:
            if config.get('保存执行报告', True):
                try:
                    path = report.save()
                    self.info_set('执行报告', str(path))
                except OSError as error:
                    report.notes.append(f'报告保存失败：{type(error).__name__}')
                    self.log_warning(f'执行报告写入失败：{type(error).__name__}', screenshot=False)
        finally:
            self.info_set('任务结果', report.summary())
            og.my_app.ready.emit(None, report.to_observation())

    def claim_again(self, config, report):
        """接着跑的任务也会推进足迹和行令，最后再领一次。没有新的可领时，保留前面那次的结果；没领成时两次都写明。"""
        modules = [module for module in self.build_modules() if module.module_id in ('roam', 'detective')
                   and config.get(daily_order.MODULES[module.module_id]) is True]
        if not modules:
            return
        with daily_order.aside(self):
            again = DailyOrchestrator(self, modules, ActionGateway(self, ActionJournal()), config=config,
                                      propagate_exceptions=(FinishedException, TaskDisabledException)).run()
        fine = ModuleStatus.COMPLETED, ModuleStatus.SKIPPED_NO_WORK
        earlier = {module.module_id for module in report.modules if module.status in fine}
        for module in again.modules:
            if module.status not in (*fine, ModuleStatus.UNCERTAIN) and module.module_id in earlier:
                module.status, module.note = ModuleStatus.PARTIAL, f'前面已经领过，最后再领一次没有做成：{display_reason(module)}'
        report.modules += [module for module in again.modules if module.status is not ModuleStatus.SKIPPED_NO_WORK]
        report.notes += again.notes
        report.action_count += again.action_count
        report.verified_count += again.verified_count
        report.returned_home, report.returned_menu = again.returned_home, again.returned_menu
        report.pending = report.pending or again.pending
        status = report.overall_status
        if again.pending:
            status = again.overall_status
        elif status == 'completed' and again.overall_status != 'completed':
            status = 'not_returned' if again.overall_status == 'not_returned' else 'partial'
        report.finish(status)

    def clear_results(self):
        """去掉上一轮的逐项结果，避免本轮未出现的项目残留。"""
        info = getattr(self, 'info', None)
        if isinstance(info, dict):
            for key in [key for key in info if key in (HEADLINE, RESULT_COUNTS, PENDING_ROW, *estate_assist.RESULTS)
                        or str(key).startswith(RESULT_PREFIX)]:
                del info[key]
        daily_order.forget(self)

    def show_results(self, report):
        # 逐项写入任务信息，保存报告关闭或失败时也能在任务页查看。
        try:
            line = report_failure(report).headline()
        except Exception as error:  # 说明出错时退回原来的摘要，照常显示、保存和弹出结果
            line = report.summary()
            self.log_warning(f'结论未能生成：{type(error).__name__}', screenshot=False)
        self.info_set(HEADLINE, line)
        for key, value in result_rows(report):
            self.info_set(key, value)
