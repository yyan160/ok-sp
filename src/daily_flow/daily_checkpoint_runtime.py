"""一键日常实际运行时的断点进度落盘器（Part of #376）。

边界与约定：
- 复用 daily_resume.py（#408）的 from_daily_report / CheckpointStore / compute_config_digest，
  不另写预算、脱敏或待核规则，不重复实现任务队列。
- 纯流程层独立模块，不导入 OK、Qt、pywin32、任务入口或界面代码，与开放中的 #435 / #448 / #449 零冲突。
- 仅在真正取得执行运行权后才允许写入；未取得运行权、并发重复启动、过期轮次回调和原子写失败绝不覆盖有效旧断点。
- 与「保存执行报告」开关解耦；绝不落盘原始说明、账号明文、UID、完整配置、截图或本机绝对路径；绝不清除或归档待核记录。
- 账号、刷新周期或共享预算缺少可靠依据时保持未知状态（不可续跑、阻断消费、不自动恢复输入）。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from math import isfinite
from pathlib import Path
from threading import Lock
from typing import Callable, Iterable

from src.daily_flow import daily_order
from src.daily_flow.contracts import ModuleResult, ModuleStatus
from src.daily_flow.daily_resume import (
    CheckpointError,
    CheckpointStore,
    DEFAULT_CHECKPOINT_PATH,
    DailyCheckpoint,
    compute_config_digest,
    from_daily_report,
)
from src.daily_flow.journal import (
    ActionJournal,
    DEFAULT_PENDING_PATH,
    LEGACY_ESTATE_PENDING_PATH,
)
from src.daily_flow import roam_topup
from src.daily_flow.report import DailyReport
from src.daily_flow.resume_budget import (
    SHARED_BUDGET_ENABLED_KEY, SHARED_BUDGET_LIMIT_KEYS, BudgetSnapshot, snapshot_shared_budget,
)
from src.daily_flow.window_retry import INTERRUPTIONS

# 基础日常与历练配置摘要白名单键（不含账号、UID、凭据或自由文本）
DIGEST_OPTION_KEYS = (
    '自动历练', '历练目标', '日常筹备', '潜质探索', '行装整顿', '手法积累', '重案回顾',
    '领取倍率', '本轮精力预算（0仅单场）', '预留精力（0不预留）', '体力药上限（每次运行，0不用）',
    '保存执行报告', '总超时（秒）', roam_topup.ENABLED_KEY, roam_topup.WOLF, roam_topup.HOTEL,
)

# 主任务消费授权与跨任务共享预算白名单键（对齐 gift_plan / training_run / #435 reward_budget）
SPENDING_DIGEST_OPTION_KEYS = (
    '允许消耗精力领奖', roam_topup.IDLE, roam_topup.ENERGY,
    '每日送礼', '每天送几个人', '每人送几件', '礼物不够就去买', '先买哪种',
    '古董币至少留多少', '最多花多少古董币', '只送给这些人', '不送这些人', '不喜欢的也送',
    '跨任务共享预算', '共享精力上限', '共享精力预留', '共享空闲行程上限', '共享空闲行程预留',
)

# 已选追加玩法中影响消费、领奖、印章与倍率的按模块白名单键（未勾选玩法的设置不纳入本轮摘要）
EXTRA_SPENDING_KEYS_BY_MODULE: dict[str, tuple[str, ...]] = {
    'extra_hotel': ('刷取次数', '自动领取宝箱奖励', '领奖倍率', '四层速刷', '自动点会员特权'),
    'extra_coffee': ('领取次数',),
    'extra_idle': ('消耗模式', '部分领取次数'),
    'extra_vine': ('领取次数',),
    'extra_street': ('领取次数', '抓几个就停'),
}

# 追加玩法白名单总键集合（向后兼容旧常量导入）
EXTRA_SPEND_KEYS = tuple(dict.fromkeys(
    key for keys in EXTRA_SPENDING_KEYS_BY_MODULE.values() for key in keys
))

_ACTIVE_RUN_LOCK = Lock()
_ACTIVE_RUN_TOKEN: object | None = None


def _safe_digest_value(value: object) -> tuple[bool, object]:
    """仅提取可稳定序列化且不含复杂对象的白名单配置值（只参与单向哈希，绝不落盘原文）。"""
    if value is None or isinstance(value, (bool, int, str)):
        return True, value
    if isinstance(value, float):
        return (True, value) if isfinite(value) else (False, None)
    if isinstance(value, (list, tuple)):
        items = []
        for item in value:
            if item is None or isinstance(item, (bool, int, str)):
                items.append(item)
            elif isinstance(item, float) and isfinite(item):
                items.append(item)
        return True, items
    return False, None


def checkpoint_path_for(config_file: Path | str | None = None, *, config_folder: Path | str | None = None) -> Path:
    """根据配置目录或配置文件路径解析同目录断点文件路径（默认 configs/daily-resume.json）。"""
    if config_folder is not None:
        return Path(config_folder) / DEFAULT_CHECKPOINT_PATH.name
    if config_file:
        return Path(config_file).with_name(DEFAULT_CHECKPOINT_PATH.name)
    return DEFAULT_CHECKPOINT_PATH


def extra_spending_options(
    daily,
    config: Mapping | None,
    *,
    extra_configs: Mapping[str, Mapping] | None = None,
    ordered_ids: Iterable[str] | None = None,
) -> dict[str, object]:
    """只读采集当前已勾选追加玩法的消费/领奖设置白名单值，不落盘完整配置或自由文本。

    仅采集已勾选追加玩法自身对应的白名单键；未勾选玩法的设置变化不影响本轮摘要。
    显式传入 extra_configs 时优先覆盖对应模块，其余已勾选模块从 daily.executor.onetime_tasks 读取。
    """
    if not isinstance(config, Mapping):
        return {}
    from src.daily_flow import extras  # 局部导入，避免包级循环依赖

    selected_ids: list[str] = []
    if ordered_ids is not None:
        for mod_id in ordered_ids:
            if mod_id in daily_order.EXTRAS and mod_id not in selected_ids:
                selected_ids.append(mod_id)
    else:
        for label in extras.chosen(config):
            mod_id = extras.IDS.get(label)
            if mod_id and mod_id not in selected_ids:
                selected_ids.append(mod_id)
        for mod_id, label in daily_order.EXTRAS.items():
            if config.get(label) is True and mod_id not in selected_ids:
                selected_ids.append(mod_id)

    if not selected_ids:
        return {}

    executor = getattr(daily, 'executor', None) if daily is not None else None
    has_tasks = bool(getattr(executor, 'onetime_tasks', None))
    collected: dict[str, object] = {}

    for mod_id in sorted(selected_ids):
        allowed_keys = EXTRA_SPENDING_KEYS_BY_MODULE.get(mod_id, ())
        if not allowed_keys:
            continue
        other_cfg = None
        if isinstance(extra_configs, Mapping) and mod_id in extra_configs:
            candidate = extra_configs.get(mod_id)
            if isinstance(candidate, Mapping):
                other_cfg = candidate
        elif has_tasks:
            label = daily_order.EXTRAS.get(mod_id)
            if label and label in extras.TASKS:
                other = extras.task_of(daily, label)
                candidate = getattr(other, 'config', None)
                if isinstance(candidate, Mapping):
                    other_cfg = candidate
        if not isinstance(other_cfg, Mapping):
            continue
        for key in allowed_keys:
            if key not in other_cfg:
                continue
            ok, safe_val = _safe_digest_value(other_cfg.get(key))
            if ok:
                collected[f'extra:{mod_id}:{key}'] = safe_val
    return collected


# 历练精力消耗计划（#488）：计划生效时，模式、次数消耗/全部消耗清单（含目标顺序）与「领取倍率」
# 共同决定本轮实际授权与扣费，任一项改变都必须让旧断点失效。只在计划真正生效时追加；「旧版预算」
# 与旧式普通设置继续由上面的旧预算/预留/授权/倍率/旧目标键描述，不因升级新增的默认键（全部消耗
# + 两份空清单）而失效；畸形清单也按原值入摘要，绝不放宽为可执行。
def training_plan_digest_options(config: Mapping | None) -> dict[str, object]:
    """按生效中的历练消耗计划提取模式、两份清单（保持配置顺序）与倍率，供保存与预览共用摘要。"""
    if not isinstance(config, Mapping):
        return {}
    from src.daily_flow import consumption_plan as plan
    options: dict[str, object] = {}
    if config.get(plan.AUTO) is True and config.get(plan.GOAL) is True:
        options.update({plan.GOAL: True, plan.ONLY: config.get(plan.ONLY) is True})
    # 只开足迹补满时也要核对手选清单，但不启用日常历练的培养选项。
    if roam_topup.ENERGY in roam_topup.allowed(config):
        config = {**config, plan.AUTO: True}
    if not plan.new_plan_active(config):
        return options
    options[plan.TRAIN_MODE_KEY] = config.get(plan.TRAIN_MODE_KEY)
    entries = plan.training_count_entries_from_config(config)
    if entries is None:
        options[plan.TRAIN_COUNT_PLAN_KEY] = str(config.get(plan.TRAIN_COUNT_PLAN_KEY, ''))
    else:
        # 列表顺序就是执行顺序：副本与对应预计消耗任何变化都要改变摘要。
        options[plan.TRAIN_COUNT_PLAN_KEY] = [[target, energy] for target, energy in entries]
    targets = plan.training_all_targets_from_config(config)
    if targets is None:
        options[plan.TRAIN_ALL_PLAN_KEY] = str(config.get(plan.TRAIN_ALL_PLAN_KEY, ''))
    else:
        options[plan.TRAIN_ALL_PLAN_KEY] = list(targets)
    ok, rate = _safe_digest_value(config.get(plan.RATE_KEY))
    if ok:
        options[plan.RATE_KEY] = rate
    return options


# 重案回顾（每周）的新消耗计划：只有真正会执行时，开关/模式/生效次数/阶段才代表
# 本轮授权。默认关闭、未选择消耗方式或清单无效时整项不追加，保证旧断点（包括升级后
# 才补上的 False/「未选择」/0 次默认键）摘要不因新增默认值而失效；一旦开始生效，
# 任一生效值改动都必须让旧授权失效，与历练计划共用这套保存/预览摘要。
_WEEKLY_TOGGLE_KEY = '自动重案回顾'
_WEEKLY_STAGE_KEY = '重案回顾阶段'


def weekly_plan_digest_options(config: Mapping | None) -> dict[str, object]:
    """按生效中的重案回顾计划提取开关、方式、实际次数/顺序与阶段，供断点摘要使用。"""
    if not isinstance(config, Mapping):
        return {}
    from src.daily_flow import consumption_plan as plan
    toggle_present = _WEEKLY_TOGGLE_KEY in config
    if toggle_present and config.get(_WEEKLY_TOGGLE_KEY) is not True:
        return {}
    weekly = plan.weekly_plan(config)
    if not weekly.ok:
        return {}
    # weekly_plan 已按实际优先级选用旧逐行清单或界面上的两个次数；摘要也只看
    # 这份生效结果，被覆盖的闲置次数改动不会无谓地让有效断点失效。
    allocations = tuple((str(dungeon), int(count)) for dungeon, count in weekly.allocations)
    options: dict[str, object] = {plan.WEEK_MODE_KEY: config.get(plan.WEEK_MODE_KEY)}
    if toggle_present:
        options[_WEEKLY_TOGGLE_KEY] = True
    for dungeon, key in plan.WEEK_COUNT_KEYS.items():
        options[key] = sum(count for target, count in allocations if target == dungeon)
    options[plan.WEEK_COUNT_PLAN_KEY] = [[target, count] for target, count in allocations if count > 0]
    options[_WEEKLY_STAGE_KEY] = config.get(_WEEKLY_STAGE_KEY, '最高已解锁')
    return options


def plan_order_and_digest(
    config: Mapping | None,
    *,
    daily=None,
    extra_configs: Mapping[str, Mapping] | None = None,
    fallback_order: Iterable[str] = (),
    include_spending_keys: bool = True,
) -> tuple[tuple[str, ...], str]:
    """按 daily_order.arranged(config) 提取本轮有序模块标识及稳定配置摘要（保存端与预览端共用）。

    默认包含主任务消费授权、跨任务共享预算以及已选追加玩法的消费与倍率设置，
    确保任一消费授权变动都会改变摘要，旧授权不得静默沿用。
    """
    if not isinstance(config, Mapping):
        ordered = tuple(dict.fromkeys(str(m) for m in fallback_order if m))
        return ordered, compute_config_digest(ordered)

    arranged_labels = daily_order.arranged(config)
    label_to_id = {label: mod_id for mod_id, label in daily_order.KEYS.items()}
    ordered_ids: list[str] = []
    for label in arranged_labels:
        mod_id = label_to_id.get(label)
        if mod_id and config.get(label) is True and mod_id not in ordered_ids:
            ordered_ids.append(mod_id)
    for mod_id, label in daily_order.EXTRAS.items():
        if config.get(label) is True and mod_id not in ordered_ids:
            ordered_ids.append(mod_id)
    if not ordered_ids:
        for mod_id in fallback_order:
            text = str(mod_id)
            if text and text not in ordered_ids:
                ordered_ids.append(text)

    ordered = tuple(ordered_ids)
    keys = (*DIGEST_OPTION_KEYS, *SPENDING_DIGEST_OPTION_KEYS) if include_spending_keys else DIGEST_OPTION_KEYS
    options: dict[str, object] = {}
    for key in keys:
        # 旧设置补入默认值后，关闭补满的断点仍可沿用。
        if key in roam_topup.DEFAULTS and not roam_topup.enabled(config):
            continue
        if key not in config:
            continue
        ok, safe_val = _safe_digest_value(config.get(key))
        if ok:
            options[key] = safe_val
    if include_spending_keys:
        options.update(extra_spending_options(
            daily, config, extra_configs=extra_configs, ordered_ids=ordered,
        ))
        options.update(training_plan_digest_options(config))
        options.update(weekly_plan_digest_options(config))

    return ordered, compute_config_digest(ordered, options)


def stop_reason_for(
    report: DailyReport | None,
    *,
    exc: BaseException | None = None,
    hard_stop: str | None = None,
) -> str:
    """将退出异常、硬停原因或报告状态归类为固定短标识（绝不携带原始异常文本、路径或隐私信息）。"""
    if exc is not None:
        name = type(exc).__name__
        if name == 'FinishedException':
            return 'exiting'
        if name == 'TaskDisabledException':
            return 'task_disabled'
        return 'interrupted'
    stop_text = hard_stop if hard_stop is not None else INTERRUPTIONS.hard_stop
    if stop_text:
        return 'f10' if 'F10' in str(stop_text).upper() else 'manual_stop'
    if report is not None:
        if report.pending:
            return 'pending_locked'
        notes = getattr(report, 'notes', None) or ()
        if any('窗口未恢复' in str(n) or '窗口遮挡或失焦' in str(n) for n in notes):
            return 'window_not_recovered'
        if report.overall_status:
            status = str(report.overall_status)
            if status in ('completed', 'partial', 'timed_out', 'not_returned', 'failed', 'unconfirmed', 'uncertain',
                          'not_authorized', 'busy', 'no_work'):
                return status
    return 'interrupted'


def _snapshot_report(report: DailyReport, extra_modules: Iterable[ModuleResult] = ()) -> DailyReport:
    """构造供 from_daily_report 使用的最小快照。

    - 不落盘任何模块原始 note（避免 OCR 原文、未标注名字或本机路径进入断点）；
    - 区分「已点击」与「已核验」：若已产生动作（actions > 0）却零核验（verified_actions <= 0），
      即使状态为 COMPLETED 也降级为 UNCONFIRMED，绝不记成已完成；
    - 将 SKIPPED_PENDING 归入待核验态（UNCERTAIN -> pending），与 #448 一致；
    - 锁文件名只保留基名，不含本机目录路径。
    """
    existing_ids = {m.module_id for m in report.modules}
    sanitized: list[ModuleResult] = []
    for mod in (*extra_modules, *report.modules):
        if mod in extra_modules and mod.module_id in existing_ids:
            continue
        status = mod.status
        if status is ModuleStatus.SKIPPED_PENDING:
            status = ModuleStatus.UNCERTAIN
        elif status is ModuleStatus.COMPLETED and mod.actions > 0 and mod.verified_actions <= 0:
            status = ModuleStatus.UNCONFIRMED
        sanitized.append(replace(mod, status=status, note=''))
    safe_locks = {}
    for name in (report.locks or {}):
        base = Path(str(name)).name
        if base and base not in ('.', '..'):
            safe_locks[base] = ''
    return DailyReport(
        run_id=report.run_id,
        started_at=report.started_at,
        finished_at=report.finished_at,
        overall_status=report.overall_status,
        modules=sanitized,
        action_count=report.action_count,
        verified_count=report.verified_count,
        returned_home=report.returned_home,
        returned_menu=report.returned_menu,
        pending=report.pending,
        initial_locks=report.initial_locks,
        notes=[],
        locks=safe_locks,
    )


def _checkpoint_signature(cp: DailyCheckpoint) -> tuple:
    """不含 saved_at 的业务内容签名，用于避免重复写盘。"""
    budget = None if cp.budget is None else (
        cp.budget.enabled,
        cp.budget.confirmed,
        cp.budget.energy_used,
        cp.budget.energy_remaining,
        cp.budget.idle_trip_used,
        cp.budget.idle_trip_remaining,
        cp.budget.locked,
        cp.budget.source,
    )
    items = tuple((i.module_id, i.title, i.state, i.verified_actions, i.remaining_units) for i in cp.items)
    return (
        cp.run_id,
        cp.cycle_key,
        cp.account_digest,
        cp.config_digest,
        cp.order,
        items,
        budget,
        cp.pending_lock_files,
        cp.stop_reason,
    )


def _extract_partial_remaining(report: DailyReport) -> dict[str, int | None]:
    """仅当模块结果显式携带非负整数 remaining_units 时才读取；未知保持 None，绝不猜测。"""
    out: dict[str, int | None] = {}
    for mod in report.modules:
        if mod.status is ModuleStatus.PARTIAL:
            val = getattr(mod, 'remaining_units', None)
            if type(val) is int and val >= 0:
                out[mod.module_id] = val
    return out


def _extract_budget_config(config: Mapping | None) -> dict[str, object] | None:
    """只提取白名单中的共享预算开关、上限与预留键值，不持有完整配置。"""
    if not isinstance(config, Mapping):
        return None
    out: dict[str, object] = {}
    for key in (SHARED_BUDGET_ENABLED_KEY, *SHARED_BUDGET_LIMIT_KEYS):
        if key in config:
            out[key] = config.get(key)
    return out


class RuntimeCheckpointRecorder:
    """管理一轮一键日常的断点保存生命周期。

    保障：
    1. 并发重复启动时 try_begin() 返回 False，不触碰旧断点；
    2. 未取得运行权（activated=False）时拒绝写入，避免 not_authorized / LeaseBusy / 预检待核阻断覆盖有效旧断点；
    3. 轮次结束或被新轮次替代后拒绝过期回调回写；
    4. 相同进度签名不重复写盘；
    5. 写入失败仅上报告警，不抛出破坏主流程，原子写保障不覆盖原有有效旧断点；
    6. 缺少可靠账号、刷新周期或共享预算依据时保留未知状态，绝不伪造值。
    """

    def __init__(
        self,
        store: CheckpointStore,
        order: Iterable[str],
        config_digest: str,
        *,
        cycle_key: str = '',
        account_digest: str = '',
        budget_supplier: Callable[[], object] | None = None,
        budget_config: Mapping | None = None,
        journal_supplier: Callable[[], ActionJournal | None] | None = None,
        extra_modules_supplier: Callable[[], Iterable[ModuleResult]] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        persist: bool = True,
    ):
        self.store = store
        self.order = tuple(dict.fromkeys(str(m) for m in order if m))
        self.config_digest = str(config_digest)
        self.cycle_key = str(cycle_key or '')
        self.account_digest = str(account_digest or '')
        self._budget_supplier = budget_supplier
        self._budget_config = _extract_budget_config(budget_config)
        self._journal_supplier = journal_supplier
        self._extra_modules_supplier = extra_modules_supplier
        self._on_error = on_error
        # 独立入口（如单独运行重案回顾周本）仍可取得共享轮次权、执行待核预检，
        # 但不得写入或改动一键日常的 daily-resume.json。
        self.persist = persist is True
        self._token = object()
        self._owns_run = False
        self._activated = False
        self._closed = False
        self._last_signature: tuple | None = None
        self._last_budget: BudgetSnapshot | None = None
        self.save_count = 0

    @property
    def activated(self) -> bool:
        return self._activated

    @property
    def closed(self) -> bool:
        return self._closed

    def try_begin(self) -> bool:
        """非阻塞获取一键日常轮次权；已有运行中的一键日常时返回 False。"""
        global _ACTIVE_RUN_TOKEN
        if self._closed or self._owns_run:
            return False
        if not _ACTIVE_RUN_LOCK.acquire(blocking=False):
            return False
        self._owns_run = True
        _ACTIVE_RUN_TOKEN = self._token
        return True

    def activate(self) -> None:
        """确认本轮已真正取得执行运行权后，才开放断点写入。"""
        if self._owns_run and not self._closed and _ACTIVE_RUN_TOKEN is self._token:
            self._activated = True

    def on_progress(
        self,
        report: DailyReport,
        *,
        activated: bool = False,
        stop_reason: str = '',
        exc: BaseException | None = None,
    ) -> bool:
        """供编排器与追加任务调用的进度回调。"""
        if activated:
            self.activate()
        return self.save(report, stop_reason=stop_reason, exc=exc)

    def _current_budget(self) -> BudgetSnapshot:
        raw = self._budget_supplier() if callable(self._budget_supplier) else None
        journal = self._journal_supplier() if callable(self._journal_supplier) else None
        return snapshot_shared_budget(
            raw,
            config=self._budget_config,
            journal=journal,
            checkpoint_budget=self._last_budget,
        )

    def save(
        self,
        report: DailyReport | None,
        *,
        stop_reason: str = '',
        exc: BaseException | None = None,
    ) -> bool:
        """原子保存当前最少必要进度。未授权、已关闭、无变化或保存失败时安全返回 False。"""
        if (
            not self.persist
            or
            not self._owns_run
            or self._closed
            or _ACTIVE_RUN_TOKEN is not self._token
            or not self._activated
            or report is None
            or not self.order
        ):
            return False
        try:
            extra_mods = tuple(self._extra_modules_supplier()) if callable(self._extra_modules_supplier) else ()
            snapshot = _snapshot_report(report, extra_modules=extra_mods)
            reason = stop_reason or stop_reason_for(report, exc=exc)
            checkpoint = from_daily_report(
                snapshot,
                self.order,
                cycle_key=self.cycle_key,
                account_digest=self.account_digest,
                config_digest=self.config_digest,
                budget=self._current_budget(),
                partial_remaining=_extract_partial_remaining(report),
                stop_reason=reason,
            )
            sig = _checkpoint_signature(checkpoint)
            if sig == self._last_signature:
                return False
            self.store.save(checkpoint)
            self._last_signature = sig
            self._last_budget = checkpoint.budget
            self.save_count += 1
            return True
        except (CheckpointError, OSError, ValueError) as error:
            if callable(self._on_error):
                self._on_error(error)
            return False

    def close(self) -> None:
        """结束本轮并释放轮次权，此后任何过期回调都不会再回写断点。"""
        global _ACTIVE_RUN_TOKEN
        self._closed = True
        if self._owns_run:
            self._owns_run = False
            if _ACTIVE_RUN_TOKEN is self._token:
                _ACTIVE_RUN_TOKEN = None
            _ACTIVE_RUN_LOCK.release()


def create_recorder_for_task(
    task,
    config: Mapping | None,
    *,
    fallback_order: Iterable[str] = (),
    extra_configs: Mapping[str, Mapping] | None = None,
    store: CheckpointStore | None = None,
    journal: ActionJournal | None = None,
    cycle_key: str = '',
    account_digest: str = '',
    include_spending_keys: bool = True,
    persist: bool = True,
) -> RuntimeCheckpointRecorder:
    """按任务配置构造与同配置目录绑定的运行时断点记录器，缺可靠依据时保持未知。"""
    active_store = store or getattr(task, 'checkpoint_store', None)
    if active_store is None:
        cfg_file = getattr(getattr(task, 'config', None), 'config_file', None)
        active_store = CheckpointStore(checkpoint_path_for(cfg_file))
    order, digest = plan_order_and_digest(
        config,
        daily=task,
        extra_configs=extra_configs,
        fallback_order=fallback_order,
        include_spending_keys=include_spending_keys,
    )

    def _warn(err: Exception) -> None:
        log_warning = getattr(task, 'log_warning', None)
        if callable(log_warning):
            log_warning(f'断点进度写入失败（已保留原有记录）：{type(err).__name__}', screenshot=False)

    def _resolve_journal() -> ActionJournal | None:
        if journal is not None:
            return journal
        attached = getattr(task, 'checkpoint_journal', None)
        if attached is not None:
            return attached
        folder = active_store.path.parent
        return ActionJournal(
            folder / DEFAULT_PENDING_PATH.name,
            legacy_path=folder / LEGACY_ESTATE_PENDING_PATH.name,
        )

    def _extra_modules():
        yield from getattr(task, '_build_skips', ())
        # 模块还没有结果时也保留本轮选好的目标。已有结果时由快照优先取结果。
        for module in getattr(task, '_planned_modules', ()):
            yield ModuleResult(module.module_id, ModuleStatus.PENDING, module.title)

    return RuntimeCheckpointRecorder(
        active_store,
        order,
        digest,
        cycle_key=cycle_key,
        account_digest=account_digest,
        budget_supplier=lambda: getattr(task, 'shared_budget', None),
        budget_config=config,
        journal_supplier=_resolve_journal,
        extra_modules_supplier=_extra_modules,
        on_error=_warn,
        persist=persist,
    )
