"""用当前日常的窗口租约、超时和待核记录执行所选历练。"""
from dataclasses import dataclass, field
from src.daily_flow.menu import TODO_LOCKED
from src.daily_flow import battle_mode, consumption_plan as consumption, reward_budget
from src.daily_flow.actions import check_task_runtime
from src.daily_flow.contracts import EvidenceLevel, ModuleResult, ModuleStatus
from src.daily_flow.frame_gate import FrameGate, read_frame
from src.daily_flow.loading import Loading, loading_percent
from src.daily_flow.modules import training_goal, training_nav, training_return, training_run
from src.daily_flow.window_retry import INTERRUPTIONS
from src.resolution import supported_size


def _back_in_world(task, native, lease, gateway):
    # 退出历练后可能留在沙漏旁。只读新帧，绝不补按 Esc 或 F。
    gate = FrameGate()
    loader, seen = Loading(task), 0
    stable = 0
    while seen < 12:
        lease.assert_valid()
        check_task_runtime(task)
        gateway.journal.assert_clear()
        native.check()
        frame = read_frame(gate, task, native, lease.assert_valid)
        if (gateway.expired() or frame.shape[:2] != (1080, 1920)
                or not supported_size(native.size)
                or task.executor.method.hwnd_window is not native.hwnd_window
                or native.hwnd_window.hwnd != native.target):
            return False
        if gate.resumed:
            stable = 0
        if loader.wait(loading_percent(frame, task)):
            stable = 0
            continue
        seen += 1
        stable = stable+1 if task.in_world(frame) else 0
        if stable >= 2:
            native.check()
            return True
        task.sleep(.12)
    return False


def _plan_back_guard(task, *, mode, entries=None, targets=None):
    """新消耗计划（次数/全部）未入场后的返回核对。

    新计划不再使用官方「历练目标 → 分类 / 副本」联动下拉框，``training_return.back``
    默认的旧目标核对会让返回直接以「历练目标或授权已变化」失败而无法核实现场。
    这里改为核对新计划本身：消耗方式、有效授权（含清单有效与「允许消耗精力领奖」）
    以及模块持有的清单快照均未变化，才允许继续发送返回输入。
    """
    def guard():
        if task.config.get(consumption.TRAIN_MODE_KEY) != mode or not training_run.authorized(task):
            raise RuntimeError('历练消耗计划或授权已变化')
        if mode == consumption.MODE_COUNT:
            current = tuple(consumption.training_count_entries_from_config(task.config) or ())
            if current != tuple(entries or ()):
                raise RuntimeError('历练次数消耗清单已变化')
        else:
            current = tuple(consumption.training_all_targets_from_config(task.config) or ())
            if current != tuple(targets or ()):
                raise RuntimeError('历练全部消耗清单已变化')
    return guard


@dataclass
class TrainingResult(ModuleResult):
    """历练结果，另带本模块实例至今全部回执的身份（`TrainingReceipt.serial`）。

    - submitted_receipts：已提交领奖的回执序号；verified_receipts：已核验结算的回执序号。
    - 两者是累计集合，不是本次增量：窗口恢复后重进，结果会再次带上中断前的同一批回执。
    - actions / verified_actions 等于两个集合的大小。编排器 `_receipts` 按身份取并集，只计一次；
      没有这两项的普通结果仍按每次运行的计数累加。
    - 只供计数交接，不进保存报告（`as_dict` 不含）和 repr。
    """
    submitted_receipts: frozenset = field(default=frozenset(), repr=False)
    verified_receipts: frozenset = field(default=frozenset(), repr=False)


def _charges(rate, budget):
    if rate == consumption.SINGLE:
        return (30,) * (budget // 30)
    if rate == consumption.DOUBLE:
        return (60,) * (budget // 60)
    return consumption.training_auto_charges(budget)


class _Training:
    goal = None

    def use_goal(self, config):
        self.goal = training_goal.Selection()
        self.original_title = self.title.removeprefix('历练 · ')
        self.detail = '按培养目标'
        self.title = '历练 · ' + self.detail
        keys = (training_run.training_options.AUTO, training_goal.GOAL, training_goal.ONLY,
                consumption.TRAIN_MODE_KEY, training_run.RATE, training_run.BUDGET, training_run.RESERVE,
                training_run.energy_refill.LIMIT, consumption.TRAIN_COUNT_PLAN_KEY, consumption.TRAIN_ALL_PLAN_KEY,
                training_run.TARGET, config.get(training_run.TARGET))
        self.settings = {key: config.get(key) for key in keys if isinstance(key, str)}

    def _check(self, task):
        if not training_run.authorized(task) or any(task.config.get(k) != v for k, v in self.settings.items()):
            raise RuntimeError('历练目标或授权已变化')
        return self.goal.target

    def _show(self, task, detail):
        self.detail = detail
        self.title = '历练 · ' + detail
        task.info_set('当前模块', self.title)
        notify = getattr(task, '_checkpoint_progress', None)
        if callable(notify):
            notify(task.daily_report, 'target')

    def _play(self, task, native, lease, journal, target, receipt, **options):
        def run(name, **settings):
            return training_run.run_training(task, native, lease, journal, prepare=training_nav.prepare,
                                             target=name, receipt=receipt, direct_only=True, **settings)

        if self.goal is None:
            return target, run(target, **options)
        self._check(task)
        message = None

        def play(name):
            nonlocal message
            self._check(task)
            self._show(task, '按培养目标 · ' + name)
            settings = dict(options, chosen=lambda: self._check(task))
            if options.get('all_plan_targets') is not None:
                settings['all_plan_targets'] = (name,)
            if 'charge_limits' in options:
                settings['charge_limits'] = self.goal_charges
            try:
                message = run(name, **settings)
            except training_run.TargetUnavailable as error:
                if options.get('planned_runs') is None and training_goal.can_retry(error, journal, receipt):
                    self._show(task, '按培养目标')
                    return str(error)
                raise

        self.goal.run(task, native, lease, journal, training_nav.prepare, play)
        if self.goal.fallback is None:
            return self.goal.target, message
        self._check(task)
        if not target:
            raise training_run.TrainingSkip('培养目标里没有可打的副本，也没选备用副本')
        self._show(task, '培养目标里没有能打的副本，改打手选副本 · ' + self.original_title)
        task.info_set(training_goal.RESULT, '培养目标里没有可打的副本，改按原设置打')
        return target, run(target, **options)


class DailyTraining(_Training):
    module_id, config_key, order = 'training', training_run.TARGET, 35
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True  # 接受前一模块的主菜单，完成后仍需确认大世界。

    def __init__(self, target):
        self.target = target
        self.title = '历练 · '+str(target)
        self.receipt = training_run.TrainingReceipt()
        self.potions = []

    def run(self, task, lease, gateway, *, keep_menu=False):
        def result(status, note, home=False, menu=False):
            # 按回执序号去重，不用对象地址：地址在旧回执释放后可能被新回执复用。
            rounds = {r.serial: r for r in self.receipt.rounds}
            submitted = frozenset(key for key, r in rounds.items() if r.submitted)
            verified = frozenset(key for key, r in rounds.items() if r.verified)
            return TrainingResult(self.module_id, status, self.title, self.evidence_level,
                                  actions=len(submitted), verified_actions=len(verified),
                                  returned_home=home, returned_menu=menu, note=note,
                                  submitted_receipts=submitted, verified_receipts=verified)

        lease.assert_valid()
        gateway.journal.assert_clear()
        if (self.target not in training_run.TARGETS and not (self.goal and self.target is None)
                or training_run.training_options.selected(task.config, daily=True) != self.target
                or not training_run.authorized(task)):
            return result(ModuleStatus.NOT_AUTHORIZED, '历练目标或精力授权未确认')
        if self.receipt.submitted or gateway.expired():
            return result(ModuleStatus.FAILED, '本轮已提交或已超时，停止历练')
        simple = getattr(task, '_daily_simple_confirmed', False)
        preparation_error = None
        if not simple and battle_mode.available():
            prepare = getattr(task, 'prepare_daily', None)
            try:
                if not callable(prepare):
                    return result(ModuleStatus.NOT_AUTHORIZED, '缺少简化模式准备入口')
                task._training_gateway = gateway
                prepare(lease, gateway.journal)
                simple = getattr(task, '_daily_simple_confirmed', False)
            except RuntimeError as error:
                if INTERRUPTIONS.hard_stop is not None:
                    raise
                preparation_error = str(error)
            finally:
                task._training_gateway = None
        native = task.executor.interaction.foreground_input()
        task._training_gateway = gateway
        try:
            if preparation_error is not None:
                if gateway.journal.has_pending():
                    return result(ModuleStatus.UNCERTAIN, '操作模式检查后有待核验记录')
                return result(ModuleStatus.FAILED, f'操作模式检查失败：{preparation_error}',
                              home=_back_in_world(task, native, lease, gateway))
            try:
                if not simple:
                    raise training_run.TrainingSkip('缺少简化模式模板')
                _, message = self._play(task, native, lease, gateway.journal, self.target, self.receipt,
                                        **({'potions': self.potions} if self.goal else {}))
            except training_goal.ReturnFailed as error:
                return result(ModuleStatus.NOT_RETURNED, str(error))
            except training_run.TrainingSkip as error:
                if gateway.journal.has_pending() or self.receipt.submitted:
                    return result(ModuleStatus.UNCERTAIN, '已有待核验操作，未执行返回')
                if self.receipt.entered:
                    return result(ModuleStatus.FAILED, '已进入历练，未执行自动返回')
                page = training_return.back(task, native, lease, gateway, self.target,
                                            keep_menu=keep_menu, home_only=not simple,
                                            settings=(lambda: self._check(task)) if self.goal else None)
                if page not in ('world', 'menu'):
                    return result(ModuleStatus.NOT_RETURNED, f'{error}，未确认返回，停止后续日常')
                return result(ModuleStatus.SKIPPED_NO_WORK, f'已跳过历练，{error}',
                              home=page == 'world', menu=page == 'menu')
            rounds = self.receipt.rounds
            if gateway.journal.has_pending() or any(r.submitted and not r.verified for r in rounds):
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，未重试')
            if not (self.receipt.verified and self.receipt.exited) or any(
                    r.entered and not (r.verified and r.exited) for r in rounds):
                return result(ModuleStatus.UNCONFIRMED, message)
            if not _back_in_world(task, native, lease, gateway):
                return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
            completed = sum(r.verified and r.exited for r in rounds)
            # 预算、预计余额或预留不足而停止属于正常结束；其他原因少于计划场数仍记为部分完成。
            if completed < self.receipt.planned_runs and not self.receipt.limit_reached:
                return result(ModuleStatus.PARTIAL,
                              f'已核验 {completed}/{self.receipt.planned_runs} 场；{message}', True)
            return result(ModuleStatus.COMPLETED, message, True)
        except RuntimeError as error:
            if gateway.journal.has_pending():
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，已保留待核记录')
            return result(ModuleStatus.FAILED, str(error))
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)


class DailyTrainingAll(_Training):
    """一键日常「全部消耗」：把精力按每份30拆成单倍等效份数轮转分给所选副本；
    每组的份数按双倍优先领取，奇数份的最后一场强制单倍，直到余下精力不足30。"""
    module_id, config_key, order = 'training', training_run.TARGET, 35
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True

    def __init__(self, targets):
        self.targets = tuple(targets)
        self.title = '历练 · 全部消耗 · ' + ' / '.join(self.targets)
        self.receipts = []
        # 「体力药上限」整轮只用一次：在首轮分组前补到可打更多场；
        # 之后切换分组不再补药，避免重复动背包。
        self.potions = []

    def run(self, task, lease, gateway, *, keep_menu=False):
        def result(status, note, home=False, menu=False):
            rounds = {r.serial: r for receipt in self.receipts for r in [receipt, *receipt.later_rounds]}
            submitted = frozenset(key for key, r in rounds.items() if r.submitted)
            verified = frozenset(key for key, r in rounds.items() if r.verified)
            return TrainingResult(self.module_id, status, self.title, self.evidence_level,
                                  actions=len(submitted), verified_actions=len(verified),
                                  returned_home=home, returned_menu=menu, note=note,
                                  submitted_receipts=submitted, verified_receipts=verified)

        lease.assert_valid()
        gateway.journal.assert_clear()
        plan = consumption.training_plan(task.config)
        if (not plan.ok or task.config.get(consumption.TRAIN_MODE_KEY) != consumption.MODE_ALL
                or self.targets != consumption.training_all_targets_from_config(task.config)
                or not training_run.authorized(task)):
            return result(ModuleStatus.NOT_AUTHORIZED, '历练全部消耗清单或精力授权未确认')
        if any(r.submitted for receipt in self.receipts for r in [receipt, *receipt.later_rounds]) or gateway.expired():
            return result(ModuleStatus.FAILED, '本轮已提交或已超时，停止历练')
        task._daily_all_allocations = None
        task._daily_all_schedule = None
        task._daily_all_battles = None
        native = task.executor.interaction.foreground_input()
        task._training_gateway = gateway
        messages = []
        back_guard = _plan_back_guard(task, mode=consumption.MODE_ALL, targets=self.targets)
        try:
            # 操作模式整套任务只确认一次；后续同副本连战和换副本都不再检查设置。
            from src.daily_flow import battle_mode
            if not getattr(task, '_daily_simple_confirmed', False) and battle_mode.available():
                prepare = getattr(task, 'prepare_daily', None)
                if not callable(prepare):
                    return result(ModuleStatus.NOT_AUTHORIZED, '缺少简化模式准备入口')
                try:
                    prepare(lease, gateway.journal)
                except RuntimeError as error:
                    task.info_set('历练停止', f'{type(error).__name__}: {error}')
                    return result(ModuleStatus.FAILED, f'操作模式检查失败：{error}')
                if not gateway.journal.has_pending() and not getattr(task, '_daily_simple_confirmed', False):
                    task.info_set('历练停止', '操作模式未确认，未开始历练')
                    return result(ModuleStatus.FAILED, '操作模式未确认，未开始历练')
            # 首个副本在真正进入历练后读取精力并生成分组表；同组连续场次在
            # run_rounds 内通过结算页「再来一次」完成，不逐场重查设置或重走菜单。
            groups = None
            group_index = 0
            previous_remaining = None
            while True:
                if groups is None:
                    target = self.targets[0] if self.targets else None
                    planned, all_targets = None, self.targets
                    single_last = False
                else:
                    while group_index < len(groups) and groups[group_index][1] <= 0:
                        group_index += 1
                    if group_index >= len(groups):
                        # 自然恢复或首次读数偏低导致计划实际打完后仍有 ≥30 精力：
                        # 从轮转到的下一个副本起追加一组，继续把可支付场次打完。
                        if previous_remaining is not None and previous_remaining >= 30:
                            extra_target = (self.goal and self.goal.target) or self.targets[len(groups) % len(self.targets)]
                            extra_units = previous_remaining // 30
                            # 末场强制单倍只属于这一组，随组携带，不按目标名写到 task 上复用。
                            groups = groups + ((extra_target, (extra_units + 1) // 2,
                                                bool(extra_units % 2)),)
                            continue
                        # 到这里才结束整轮历练并交回大世界。组间继续下一组时留在
                        # 上一组退出的已知页面，由下一组 prepare 沿安全路径回列表选目标。
                        if not _back_in_world(task, native, lease, gateway):
                            return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
                        break
                    target, planned, single_last = groups[group_index]
                    all_targets = None
                receipt = training_run.TrainingReceipt()
                self.receipts.append(receipt)
                try:
                    first_allocation = groups is None
                    target, message = self._play(
                        task, native, lease, gateway.journal, target, receipt, auto_rate=True,
                        planned_runs=planned, all_plan_targets=all_targets, single_only=False,
                        single_last=single_last,
                        potions=self.potions if first_allocation else None)
                except training_goal.ReturnFailed as error:
                    return result(ModuleStatus.NOT_RETURNED, str(error))
                except training_run.TrainingSkip as error:
                    task.info_set('历练停止', str(error))
                    if gateway.journal.has_pending() or receipt.entered or receipt.submitted:
                        return result(ModuleStatus.UNCERTAIN, '已有待核验操作，未执行返回')
                    # 不论第几组、第几个副本，未入场都要先核实现场并沿已知页面退回：
                    # 上一场结束时的页面不能被沿用来声称此次已回到大世界。
                    page = training_return.back(task, native, lease, gateway, target,
                                                keep_menu=keep_menu, home_only=False, settings=back_guard)
                    if page not in ('world', 'menu'):
                        return result(ModuleStatus.NOT_RETURNED, f'{error}，未确认返回，停止后续日常')
                    if group_index == 0:
                        if str(error) == TODO_LOCKED or (self.goal and not self.goal.target):
                            return result(ModuleStatus.SKIPPED_NO_WORK, str(error),
                                          home=page == 'world', menu=page == 'menu')
                        return result(ModuleStatus.COMPLETED, f'本次历练未执行：{error}',
                                      home=page == 'world', menu=page == 'menu')
                    return result(ModuleStatus.PARTIAL,
                                  f'完成前 {group_index} 组后停止：{target}本轮未入场：{error}',
                                  home=page == 'world', menu=page == 'menu')
                if groups is None:
                    groups = tuple(getattr(task, '_daily_all_battles', None) or ())
                rounds = [receipt, *receipt.later_rounds]
                if gateway.journal.has_pending() or any(r.submitted and not r.verified for r in rounds):
                    return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，未重试')
                if not (receipt.verified and receipt.exited) or any(
                        r.entered and not (r.verified and r.exited) for r in rounds):
                    return result(ModuleStatus.UNCONFIRMED, message)
                completed = sum(r.verified and r.exited for r in rounds)
                messages.append(f'第 {group_index + 1} 组 · {target} ({completed}/{receipt.planned_runs} 场): {message}')
                if completed < receipt.planned_runs and not receipt.limit_reached:
                    if not _back_in_world(task, native, lease, gateway):
                        return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
                    return result(ModuleStatus.PARTIAL, f'已核验 {completed}/{receipt.planned_runs} 场；{message}', True)
                if completed < receipt.planned_runs:
                    # 余额不足等正常上限：全部消耗以实际可支付场数为终点。
                    if not _back_in_world(task, native, lease, gateway):
                        return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
                    break
                last = rounds[-1]
                previous_remaining = None
                if last.charged is not None and last.energy_before is not None:
                    remaining = last.energy_before - last.charged
                    reserve = training_run.RunPolicy.read(task, daily=True).reserve
                    previous_remaining = training_run.available_energy(
                        remaining, reserve, reward_budget.shared_resource(task, 'energy'))
                    task.info_set('历练余额', f'{target} 本组末场领奖前 {last.energy_before}，'
                                             f'本场核验扣费 {last.charged}，剩余 {remaining} 精力')
                    if remaining < 30:
                        task.info_set('历练停止', f'本场结算后仅余 {remaining} 精力，不足单倍 30；'
                                                 '已用完可支付场次，正常结束')
                group_index += 1
            return result(ModuleStatus.COMPLETED, '\n'.join(messages), True)
        except RuntimeError as error:
            task.info_set('历练停止', f'{type(error).__name__}: {error}')
            if gateway.journal.has_pending():
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，已保留待核记录')
            return result(ModuleStatus.FAILED, str(error))
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)


class DailyTrainingCount(_Training):
    """一键日常「次数消耗」：按用户为每个副本填写的精力预算逐场执行。

    每个副本按所选倍率把预算换算成逐场扣费序列（自动选择＝余额≥60先双倍60，
    30–59只能单倍30），一次只授权该序列；领奖页仍按实际余额选择倍率并核对扣费，
    实际余额不足、次数耗尽或结果不明即停，未执行部分不进入下一次计划。
    """
    module_id, config_key, order = 'training', training_run.TARGET, 35
    evidence_level = EvidenceLevel.PC_TEST
    supports_menu = True

    def __init__(self, rate, entries):
        self.rate = rate
        self.entries = tuple(entries)
        self.title = '历练 · 次数消耗 · ' + ' / '.join(target for target, _ in self.entries)
        self.receipts = []
        self.potions = []  # 同一轮次数消耗清单内所有副本共用「体力药上限」，不是每个副本各用一次

    def run(self, task, lease, gateway, *, keep_menu=False):
        def result(status, note, home=False, menu=False):
            rounds = {r.serial: r for receipt in self.receipts for r in [receipt, *receipt.later_rounds]}
            submitted = frozenset(key for key, r in rounds.items() if r.submitted)
            verified = frozenset(key for key, r in rounds.items() if r.verified)
            return TrainingResult(self.module_id, status, self.title, self.evidence_level,
                                  actions=len(submitted), verified_actions=len(verified),
                                  returned_home=home, returned_menu=menu, note=note,
                                  submitted_receipts=submitted, verified_receipts=verified)

        lease.assert_valid()
        gateway.journal.assert_clear()
        plan = consumption.training_plan(task.config)
        if (not plan.ok or task.config.get(consumption.TRAIN_MODE_KEY) != consumption.MODE_COUNT
                or self.entries != consumption.training_count_entries_from_config(task.config)
                or self.rate != task.config.get(consumption.RATE_KEY, consumption.RATE_AUTO)
                or not training_run.authorized(task)):
            return result(ModuleStatus.NOT_AUTHORIZED, '历练次数消耗清单或精力授权未确认')
        if any(r.submitted for receipt in self.receipts for r in [receipt, *receipt.later_rounds]) or gateway.expired():
            return result(ModuleStatus.FAILED, '本轮已提交或已超时，停止历练')
        native = task.executor.interaction.foreground_input()
        task._training_gateway = gateway
        messages = []
        back_guard = _plan_back_guard(task, mode=consumption.MODE_COUNT, entries=self.entries)
        try:
            if self.goal:
                # 先逐行算场数，自动倍率下两行各 30 仍打两场。
                self.goal_charges = tuple(fee for _, budget in self.entries for fee in _charges(self.rate, budget))
            for index, (target, budget) in enumerate(self.entries):
                charges = _charges(self.rate, budget)
                if not charges:
                    continue
                receipt = training_run.TrainingReceipt()
                self.receipts.append(receipt)
                try:
                    target, message = self._play(
                        task, native, lease, gateway.journal, target, receipt, auto_rate=False,
                        charge_limits=charges, potions=self.potions)
                    if self.goal and self.goal.target:
                        charges = self.goal_charges
                        budget = sum(charges)
                except training_goal.ReturnFailed as error:
                    return result(ModuleStatus.NOT_RETURNED, str(error))
                except training_run.TrainingSkip as error:
                    task.info_set('历练停止', str(error))
                    if gateway.journal.has_pending() or receipt.entered or receipt.submitted:
                        return result(ModuleStatus.UNCERTAIN, '已有待核验操作，未执行返回')
                    # 第一场与后续副本一视同仁：先按新计划核对设置并核实现场/退回，
                    # 只有真正确认回到大世界或主菜单时才在结果里报对应交接；否则停止后续日常。
                    page = training_return.back(task, native, lease, gateway, target,
                                                keep_menu=keep_menu, home_only=False, settings=back_guard)
                    if page not in ('world', 'menu'):
                        return result(ModuleStatus.NOT_RETURNED, f'{error}，未确认返回，停止后续日常')
                    if len(self.receipts) == 1:
                        if str(error) == TODO_LOCKED or (self.goal and not self.goal.target):
                            return result(ModuleStatus.SKIPPED_NO_WORK, str(error),
                                          home=page == 'world', menu=page == 'menu')
                        return result(ModuleStatus.COMPLETED, f'本次历练未执行：{error}',
                                      home=page == 'world', menu=page == 'menu')
                    return result(ModuleStatus.PARTIAL,
                                  f'完成前 {len(self.receipts) - 1} 个副本后停止：{target}未入场：{error}',
                                  home=page == 'world', menu=page == 'menu')
                rounds = [receipt, *receipt.later_rounds]
                if gateway.journal.has_pending() or any(r.submitted and not r.verified for r in rounds):
                    return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，未重试')
                if not (receipt.verified and receipt.exited) or any(
                        r.entered and not (r.verified and r.exited) for r in rounds):
                    return result(ModuleStatus.UNCONFIRMED, message)
                completed = sum(r.verified and r.exited for r in rounds)
                messages.append(f'第 {index + 1} 个副本 · {target} ({completed}/{len(charges)} 场): {message}')
                if not _back_in_world(task, native, lease, gateway):
                    return result(ModuleStatus.NOT_RETURNED, '已核对结算，未确认回到大世界')
                spent = sum(r.charged for r in rounds if r.verified)
                if completed < len(charges) or spent < budget:
                    return result(ModuleStatus.PARTIAL,
                                  f'{target} 计划 {len(charges)} 场，已核验 {completed} 场，'
                                  f'消耗 {spent}/{budget} 精力；{message}', True)
                if self.goal and self.goal.target:
                    break
            return result(ModuleStatus.COMPLETED, '\n'.join(messages), True)
        except RuntimeError as error:
            task.info_set('历练停止', f'{type(error).__name__}: {error}')
            if gateway.journal.has_pending():
                return result(ModuleStatus.UNCERTAIN, '历练领取结果不明，已保留待核记录')
            return result(ModuleStatus.FAILED, str(error))
        finally:
            task._training_gateway = None
            monitors = native.hwnd_window.visible_monitors
            if native in monitors:
                monitors.remove(native)
