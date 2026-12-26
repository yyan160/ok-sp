"""一键日常断点续跑的进度存储、恢复预览与离线决策（#376）。

边界与约定：
- 复用 report.py 的模块状态、daily_order.py 的执行顺序（含 #366 追加任务）和 journal.py 的实时待核验记录。
- 仅保存最少必要的本轮恢复信息，与「保存执行报告」开关解耦；绝不写入截图、账号明文、UID 或完整配置。
- 进度记录不能代替到账证据；本模块不提供清锁或自动归档（归 #143）。
- 急停（F10）、人工接管或重启后绝不自动恢复输入，必须由用户显式发起「继续剩余任务」或「开始新一轮」。
- 与 #374（reward_budget.py）通过 BudgetSnapshot 对接已用与剩余预算；未确认剩余额度时不继续消费。
- 与 #375（daily_presets.py）通过 compute_config_digest 核对方案与配置变化；不修改对方文件。
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Iterable

from src.daily_flow import daily_order
from src.daily_flow.contracts import ModuleStatus
from src.daily_flow.journal import ActionJournal, affects, list_pending_records
from src.daily_flow.journal_parse import BLOCKER, DAILY, LEGACY_ESTATE
from src.daily_flow.report import DailyReport, final_modules

CHECKPOINT_SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = (1,)
DEFAULT_CHECKPOINT_PATH = Path('configs/daily-resume.json')
MAX_CHECKPOINT_BYTES = 512 * 1024

ITEM_STATES = ('done', 'not_started', 'partial', 'pending', 'failed')
STATE_LABELS = {
    'done': '已确认完成',
    'not_started': '尚未开始',
    'partial': '部分完成',
    'pending': '待核验',
    'failed': '失败',
}

# 涉及精力或空闲行程消耗的模块及其资源种类（与 #374 对齐：含历练/周本与咖啡/红藤/速清/狼人）
SPENDING_MODULES = {
    'training': 'energy',
    'weekly': 'energy',
    'extra_coffee': 'idle_trip',
    'extra_vine': 'idle_trip',
    'extra_idle': 'idle_trip',
    'extra_street': 'idle_trip',
}

# 禁止写入断点文件的隐私、截图和完整配置键
FORBIDDEN_CHECKPOINT_KEYS = frozenset({
    'account', 'username', 'uid', 'player_uid', 'password', 'token', 'cookie',
    'screenshot', 'screenshots', 'frame', 'frames', 'image', 'raw_config', 'full_config',
})
_LOCAL_PATH_PATTERNS = (
    re.compile(r'(?:^|[\s"\'])[A-Za-z]:[\\/]'),
    re.compile(r'\\\\[^\\]+\\'),
    re.compile(r'(?:^|[\s"\'])/(?:Users|home|root|etc|var|tmp)/', re.I),
)


class CheckpointError(ValueError):
    """断点文件读取、校验或保存错误（文字不含本机绝对路径）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def _clean_text(value, what: str, *, required: bool = False, max_len: int = 200) -> str:
    if not isinstance(value, str):
        raise CheckpointError('corrupt', f'{what} 须为字符串')
    text = value.strip()
    if required and not text:
        raise CheckpointError('corrupt', f'{what} 不能为空')
    if len(text) > max_len:
        text = text[:max_len]
    for pat in _LOCAL_PATH_PATTERNS:
        if pat.search(text):
            raise CheckpointError('unsafe', f'{what} 不得包含本机绝对路径')
    return text


def _non_neg_int(value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise CheckpointError('corrupt', f'{what} 须为非负整数')
    return value


def _optional_non_neg_int(value, what: str) -> int | None:
    if value is None:
        return None
    return _non_neg_int(value, what)


def _unique_keys(pairs):
    seen = set()
    out = {}
    for k, v in pairs:
        if k in seen:
            raise CheckpointError('corrupt', f'断点文件存在重复键：{k}')
        seen.add(k)
        out[k] = v
    return out


def _check_forbidden(mapping: dict, where: str) -> None:
    for key in mapping:
        if str(key).casefold() in FORBIDDEN_CHECKPOINT_KEYS:
            raise CheckpointError('unsafe', f'{where} 禁止写入敏感或冗余字段：{key}')


def compute_config_digest(order: Iterable[str], options: dict | None = None) -> str:
    """对有序任务标识与允许对比的方案参数生成稳定摘要（只存摘要，不存完整配置，对齐 #375）。"""
    clean_order = [str(item) for item in order]
    clean_opts = {}
    if options:
        for key in sorted(options.keys()):
            if str(key).casefold() in FORBIDDEN_CHECKPOINT_KEYS:
                continue
            val = options[key]
            if isinstance(val, (bool, int, float, str, type(None))):
                clean_opts[str(key)] = val
            elif isinstance(val, (list, tuple)):
                clean_opts[str(key)] = list(val)
    blob = json.dumps({'order': clean_order, 'options': clean_opts}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode('utf-8')).hexdigest()[:16]


@dataclass(frozen=True)
class BudgetSnapshot:
    """本轮已确认消耗与剩余预算快照（只读对接 #374 共享预算状态，不重复实现预算系统）。

    三种状态：
    1. 明确关闭共享预算：enabled=False（沿用各任务独立授权）
    2. 已启用但额度未知或已锁定：enabled=True 且 (not confirmed or locked or remaining is None)
    3. 已启用且已核实剩余额度：enabled=True, confirmed=True, not locked, remaining is not None
    """
    enabled: bool = True
    confirmed: bool = False
    energy_used: int = 0
    energy_remaining: int | None = None
    idle_trip_used: int = 0
    idle_trip_remaining: int | None = None
    locked: bool = False
    source: str = 'unconnected'

    def __post_init__(self):
        if (not isinstance(self.enabled, bool) or not isinstance(self.confirmed, bool)
                or not isinstance(self.locked, bool)):
            raise CheckpointError('corrupt', '预算启用、确认与锁定状态须为布尔值')
        _non_neg_int(self.energy_used, 'energy_used')
        _optional_non_neg_int(self.energy_remaining, 'energy_remaining')
        _non_neg_int(self.idle_trip_used, 'idle_trip_used')
        _optional_non_neg_int(self.idle_trip_remaining, 'idle_trip_remaining')
        object.__setattr__(self, 'source', _clean_text(self.source, '预算来源', required=True, max_len=64))

    @classmethod
    def disabled(cls) -> 'BudgetSnapshot':
        """明确声明共享预算功能已关闭（沿用各任务原有独立授权）。"""
        return cls(enabled=False, confirmed=False, source='disabled')

    def remaining_for(self, resource_kind: str) -> int | None:
        if not self.enabled or not self.confirmed or self.locked:
            return None
        if resource_kind == 'energy':
            return self.energy_remaining
        if resource_kind == 'idle_trip':
            return self.idle_trip_remaining
        return None

    def state_for(self, resource_kind: str) -> tuple[str, int | None]:
        """返回 ('disabled' | 'unconfirmed' | 'verified', remaining)。"""
        if not self.enabled:
            return 'disabled', None
        rem = self.remaining_for(resource_kind)
        if rem is None:
            return 'unconfirmed', None
        return 'verified', rem

    def to_dict(self) -> dict:
        return {
            'enabled': self.enabled,
            'confirmed': self.confirmed,
            'energy_used': self.energy_used,
            'energy_remaining': self.energy_remaining,
            'idle_trip_used': self.idle_trip_used,
            'idle_trip_remaining': self.idle_trip_remaining,
            'locked': self.locked,
            'source': self.source,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'BudgetSnapshot':
        if not isinstance(data, dict):
            raise CheckpointError('corrupt', 'budget 须为对象')
        _check_forbidden(data, 'budget')
        return cls(
            enabled=data.get('enabled', True),
            confirmed=data.get('confirmed', False),
            energy_used=data.get('energy_used', 0),
            energy_remaining=data.get('energy_remaining'),
            idle_trip_used=data.get('idle_trip_used', 0),
            idle_trip_remaining=data.get('idle_trip_remaining'),
            locked=data.get('locked', False),
            source=data.get('source', 'checkpoint'),
        )

    @classmethod
    def from_shared_budget(cls, shared) -> 'BudgetSnapshot':
        """只读适配 #374 共享预算状态对象，不依赖其具体类名或私有实现。"""
        if shared is None:
            return cls(enabled=True, confirmed=False, source='unconnected')
        if isinstance(shared, cls):
            return shared
        if isinstance(shared, dict):
            return cls.from_dict(shared)
        return cls(
            enabled=bool(getattr(shared, 'enabled', True)),
            confirmed=bool(getattr(shared, 'confirmed', False)),
            energy_used=int(getattr(shared, 'energy_used', 0) or 0),
            energy_remaining=getattr(shared, 'energy_remaining', None),
            idle_trip_used=int(getattr(shared, 'idle_trip_used', 0) or 0),
            idle_trip_remaining=getattr(shared, 'idle_trip_remaining', None),
            locked=bool(getattr(shared, 'locked', False)),
            source='shared_budget_374',
        )


@dataclass(frozen=True)
class ResumeItem:
    """断点记录中单个模块的状态摘要。"""
    module_id: str
    title: str
    state: str  # 'done' | 'not_started' | 'partial' | 'pending' | 'failed'
    verified_actions: int = 0
    remaining_units: int | None = None
    note: str = ''

    def __post_init__(self):
        object.__setattr__(self, 'module_id', _clean_text(self.module_id, 'module_id', required=True, max_len=64))
        object.__setattr__(self, 'title', _clean_text(self.title, 'title', required=True, max_len=64))
        if self.state not in ITEM_STATES:
            raise CheckpointError('corrupt', f'无效的模块状态：{self.state!r}')
        _non_neg_int(self.verified_actions, 'verified_actions')
        _optional_non_neg_int(self.remaining_units, 'remaining_units')
        object.__setattr__(self, 'note', _clean_text(self.note, 'note', required=False, max_len=160))

    def to_dict(self) -> dict:
        out = {
            'module_id': self.module_id,
            'title': self.title,
            'state': self.state,
            'verified_actions': self.verified_actions,
        }
        if self.remaining_units is not None:
            out['remaining_units'] = self.remaining_units
        if self.note:
            out['note'] = self.note
        return out

    @classmethod
    def from_dict(cls, data: dict) -> 'ResumeItem':
        if not isinstance(data, dict):
            raise CheckpointError('corrupt', '断点模块项须为对象')
        _check_forbidden(data, 'items')
        return cls(
            module_id=data.get('module_id'),
            title=data.get('title'),
            state=data.get('state'),
            verified_actions=data.get('verified_actions', 0),
            remaining_units=data.get('remaining_units'),
            note=data.get('note', ''),
        )


@dataclass(frozen=True)
class DailyCheckpoint:
    """最少必要的一键日常断点快照（不含截图、账号明文与完整配置）。"""
    run_id: str
    saved_at: str
    cycle_key: str
    account_digest: str
    config_digest: str
    order: tuple[str, ...]
    items: tuple[ResumeItem, ...]
    budget: BudgetSnapshot | None = None
    pending_lock_files: tuple[str, ...] = ()
    stop_reason: str = ''
    schema_version: int = CHECKPOINT_SCHEMA_VERSION
    requires_explicit_start: bool = True

    def __post_init__(self):
        if isinstance(self.schema_version, bool) or self.schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise CheckpointError('version', f'不支持的断点文件版本：{self.schema_version!r}')
        object.__setattr__(self, 'run_id', _clean_text(self.run_id, 'run_id', required=True, max_len=64))
        object.__setattr__(self, 'saved_at', _clean_text(self.saved_at, 'saved_at', required=True, max_len=64))
        object.__setattr__(self, 'cycle_key', _clean_text(self.cycle_key, 'cycle_key', required=False, max_len=64))
        object.__setattr__(self, 'account_digest', _clean_text(self.account_digest, 'account_digest', required=False, max_len=64))
        object.__setattr__(self, 'config_digest', _clean_text(self.config_digest, 'config_digest', required=True, max_len=64))
        order = tuple(_clean_text(m, 'order', required=True, max_len=64) for m in self.order)
        if not order or len(set(order)) != len(order):
            raise CheckpointError('corrupt', 'order 为空或包含重复模块标识')
        items = tuple(self.items)
        if tuple(i.module_id for i in items) != order:
            raise CheckpointError('corrupt', 'items 与 order 不一致')
        if self.budget is not None and not isinstance(self.budget, BudgetSnapshot):
            raise CheckpointError('corrupt', 'budget 类型无效')
        locks = tuple(_clean_text(f, 'pending_lock_files', required=True, max_len=120) for f in self.pending_lock_files)
        object.__setattr__(self, 'order', order)
        object.__setattr__(self, 'items', items)
        object.__setattr__(self, 'pending_lock_files', locks)
        object.__setattr__(self, 'stop_reason', _clean_text(self.stop_reason, 'stop_reason', required=False, max_len=120))
        object.__setattr__(self, 'requires_explicit_start', True)

    def to_dict(self) -> dict:
        return {
            'schema_version': self.schema_version,
            'run_id': self.run_id,
            'saved_at': self.saved_at,
            'cycle_key': self.cycle_key,
            'account_digest': self.account_digest,
            'config_digest': self.config_digest,
            'order': list(self.order),
            'items': [i.to_dict() for i in self.items],
            'budget': self.budget.to_dict() if self.budget is not None else None,
            'pending_lock_files': list(self.pending_lock_files),
            'stop_reason': self.stop_reason,
            'requires_explicit_start': True,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'DailyCheckpoint':
        if not isinstance(data, dict):
            raise CheckpointError('corrupt', '断点文件顶层须为 JSON 对象')
        _check_forbidden(data, 'checkpoint')
        ver = data.get('schema_version')
        if isinstance(ver, bool) or ver not in SUPPORTED_SCHEMA_VERSIONS:
            raise CheckpointError('version', f'断点文件版本不兼容：{ver!r}')
        raw_items = data.get('items')
        raw_order = data.get('order')
        if not isinstance(raw_items, list) or not isinstance(raw_order, list):
            raise CheckpointError('corrupt', '断点文件缺少有效的 order 或 items 列表')
        raw_budget = data.get('budget')
        budget = None if raw_budget is None else BudgetSnapshot.from_dict(raw_budget)
        raw_locks = data.get('pending_lock_files', [])
        if not isinstance(raw_locks, list):
            raise CheckpointError('corrupt', 'pending_lock_files 须为列表')
        return cls(
            schema_version=ver,
            run_id=data.get('run_id'),
            saved_at=data.get('saved_at'),
            cycle_key=data.get('cycle_key', ''),
            account_digest=data.get('account_digest', ''),
            config_digest=data.get('config_digest'),
            order=tuple(raw_order),
            items=tuple(ResumeItem.from_dict(x) for x in raw_items),
            budget=budget,
            pending_lock_files=tuple(raw_locks),
            stop_reason=data.get('stop_reason', ''),
        )


@dataclass(frozen=True)
class ResumeStepDecision:
    """续跑或新一轮中，对单个模块做出的离线决策。"""
    module_id: str
    title: str
    state: str
    action: str  # 'skip_done' | 'run' | 'run_remaining' | 'recheck_partial' | 'block_pending' | 'block_unconfirmed_budget' | 'skip_budget_exhausted'
    reason: str
    remaining_units: int | None = None
    resource_kind: str | None = None
    budget_remaining: int | None = None


@dataclass(frozen=True)
class ResumePreview:
    """打开助手或结果页时展示的续跑预览（只读，绝不自动恢复输入）。"""
    can_resume: bool
    reason_code: str  # 'ok' | 'missing' | 'corrupt' | 'cycle_changed' | 'account_changed' | 'config_changed' | 'already_running'
    message: str
    done: tuple[ResumeItem, ...] = ()
    not_started: tuple[ResumeItem, ...] = ()
    partial: tuple[ResumeItem, ...] = ()
    pending: tuple[ResumeItem, ...] = ()
    failed: tuple[ResumeItem, ...] = ()
    live_pending_files: tuple[str, ...] = ()
    budget: BudgetSnapshot | None = None
    requires_user_action: bool = True


@dataclass(frozen=True)
class ResumePlan:
    """用户明确选择「继续剩余任务」或「开始新一轮」后的离线执行计划。"""
    mode: str  # 'resume' | 'new_round'
    allowed: bool
    reason_code: str
    message: str
    steps: tuple[ResumeStepDecision, ...] = ()
    runnable_module_ids: tuple[str, ...] = ()
    blocked_pending_modules: tuple[str, ...] = ()
    blocked_budget_modules: tuple[str, ...] = ()
    budget: BudgetSnapshot | None = None
    requires_user_action: bool = True


def _status_to_state(status: ModuleStatus) -> str:
    if status in (ModuleStatus.COMPLETED, ModuleStatus.SKIPPED_NO_WORK, ModuleStatus.SKIPPED_COOLDOWN):
        return 'done'
    if status is ModuleStatus.UNCERTAIN:
        return 'pending'
    if status is ModuleStatus.PARTIAL:
        return 'partial'
    if status is ModuleStatus.PENDING:
        return 'not_started'
    return 'failed'


def from_daily_report(
    report: DailyReport,
    order: Iterable[str],
    *,
    cycle_key: str,
    account_digest: str,
    config_digest: str,
    budget=None,
    partial_remaining: dict[str, int | None] | None = None,
    stop_reason: str = '',
) -> DailyCheckpoint:
    """从 DailyReport（含 #366 追加任务结果）提取最少必要的断点记录。"""
    ordered = tuple(order)
    by_id = {m.module_id: m for m in final_modules(report.modules)}
    rem_map = partial_remaining or {}
    items: list[ResumeItem] = []
    for mod_id in ordered:
        mod = by_id.get(mod_id)
        if mod is None:
            items.append(ResumeItem(
                module_id=mod_id,
                title=daily_order.KEYS.get(mod_id, mod_id),
                state='not_started',
            ))
            continue
        state = _status_to_state(mod.status)
        items.append(ResumeItem(
            module_id=mod_id,
            title=mod.display_name() or daily_order.KEYS.get(mod_id, mod_id),
            state=state,
            verified_actions=max(0, int(mod.verified_actions)),
            remaining_units=rem_map.get(mod_id) if state == 'partial' else None,
            note=(mod.note or '')[:140],
        ))
    return DailyCheckpoint(
        run_id=report.run_id,
        saved_at=_now_iso(),
        cycle_key=cycle_key,
        account_digest=account_digest,
        config_digest=config_digest,
        order=ordered,
        items=tuple(items),
        budget=BudgetSnapshot.from_shared_budget(budget) if budget is not None else None,
        pending_lock_files=tuple(sorted(report.locks.keys())),
        stop_reason=stop_reason or report.overall_status,
    )


@contextmanager
def _io_guard(what: str):
    try:
        yield
    except (OSError, RuntimeError):
        raise CheckpointError('unreadable', f'{what} 读写失败，请检查权限或文件占用') from None


class CheckpointStore:
    """独立于「保存执行报告」开关的断点文件存取（原子写入、严格校验）。"""

    def __init__(self, path: Path | str = DEFAULT_CHECKPOINT_PATH):
        self.path = Path(path)

    def exists(self) -> bool:
        return self.path.is_file()

    def save(self, checkpoint: DailyCheckpoint) -> Path:
        payload = (json.dumps(checkpoint.to_dict(), ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        if len(payload) > MAX_CHECKPOINT_BYTES:
            raise CheckpointError('corrupt', '断点数据超出大小上限')
        with _io_guard('断点文件'):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix='.resume_', suffix='.tmp', dir=str(self.path.parent))
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(payload)
                os.replace(tmp_path, self.path)
            except BaseException:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
        return self.path

    def load(self) -> DailyCheckpoint | None:
        if not self.path.exists():
            return None
        with _io_guard('断点文件'):
            if self.path.is_symlink() or not self.path.is_file():
                raise CheckpointError('unsafe', '断点文件不是普通文件，已拒绝读取')
            raw = self.path.read_bytes()
        if len(raw) > MAX_CHECKPOINT_BYTES:
            raise CheckpointError('corrupt', '断点文件超出大小上限')
        try:
            data = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=_unique_keys)
        except CheckpointError:
            raise
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise CheckpointError('corrupt', '断点文件 JSON 损坏，停止沿用旧进度') from None
        return DailyCheckpoint.from_dict(data)

    def clear(self) -> None:
        """只清除进度文件，绝不触碰任何待核验记录文件。"""
        with _io_guard('断点文件'):
            self.path.unlink(missing_ok=True)


def _resolve_pending_records(journal: ActionJournal | None, live_records=None) -> tuple[bool, tuple]:
    """核对实时待核验记录来源：必须显式提供 journal 或已核对的记录集合，缺失绝不等于零笔待核验。"""
    if live_records is not None:
        return True, tuple(live_records)
    if journal is not None:
        return True, tuple(list_pending_records(journal))
    return False, ()


_MODULE_JOURNAL_SCOPE = {
    'weekly': 'weekly',
    'extra_coffee': 'coffee',
    'extra_idle': 'coffee',
    'extra_vine': 'vine',
    'extra_hotel': 'hotel',
    'extra_street': 'street',
    'extra_bounty': 'bounty',
}


def _module_locked_by_pending(module_id: str, records) -> bool:
    scope = _MODULE_JOURNAL_SCOPE.get(module_id, module_id)
    for rec in records:
        kind = getattr(rec, 'kind', rec)
        if kind in (DAILY, BLOCKER):
            return True
        if kind == LEGACY_ESTATE and scope == 'estate':
            return True
        if affects(kind, scope):
            return True
    return False


def _budget_state_for(budget: BudgetSnapshot | None, resource_kind: str) -> tuple[str, int | None]:
    if budget is None:
        return 'unconfirmed', None
    return budget.state_for(resource_kind)


def _decide_step(
    module_id: str,
    title: str,
    state: str,
    *,
    mode: str,
    remaining_units: int | None,
    records: tuple,
    budget: BudgetSnapshot | None,
    free_overrides: frozenset[str],
) -> ResumeStepDecision:
    """续跑与新一轮共用的单模块待核验与共享预算门禁。"""
    locked_now = (mode == 'resume' and state == 'pending') or _module_locked_by_pending(module_id, records)
    if locked_now:
        reason = (
            '存在历史待核验记录，开始新一轮亦不可绕开，请先在待核验记录中核对归档。'
            if mode == 'new_round'
            else '存在待核验记录，续跑绝不重发。'
        )
        return ResumeStepDecision(module_id, title, 'pending', 'block_pending', reason)

    if mode == 'resume' and state == 'done':
        return ResumeStepDecision(module_id, title, 'done', 'skip_done', '上轮已确认完成，跳过不重做。')

    res_kind = None if module_id in free_overrides else SPENDING_MODULES.get(module_id)
    b_state, rem_budget = (_budget_state_for(budget, res_kind) if res_kind is not None else ('not_applicable', None))

    if mode == 'resume' and state == 'partial':
        if remaining_units is None:
            return ResumeStepDecision(
                module_id, title, 'partial', 'recheck_partial',
                '上轮部分完成但剩余次数未核清，禁止整项无条件重放，须先核清剩余步骤。',
                resource_kind=res_kind, budget_remaining=rem_budget,
            )
        if remaining_units == 0:
            return ResumeStepDecision(
                module_id, title, 'partial', 'skip_done',
                '核清剩余次数为 0，无需重复执行。',
                remaining_units=0,
            )

    if res_kind is not None:
        if b_state == 'unconfirmed':
            return ResumeStepDecision(
                module_id, title, state, 'block_unconfirmed_budget',
                '共享预算已启用但剩余额度未核实或已锁定，停止继续消费。',
                remaining_units=remaining_units if (mode == 'resume' and state == 'partial') else None,
                resource_kind=res_kind,
            )
        if b_state == 'verified' and rem_budget <= 0:
            return ResumeStepDecision(
                module_id, title, state, 'skip_budget_exhausted',
                '本轮剩余预算为 0，跳过消费项。',
                remaining_units=remaining_units if (mode == 'resume' and state == 'partial') else None,
                resource_kind=res_kind, budget_remaining=0,
            )

    if mode == 'resume' and state == 'partial':
        suffix = '（共享预算已关闭，沿用独立授权）' if b_state == 'disabled' else ''
        return ResumeStepDecision(
            module_id, title, 'partial', 'run_remaining',
            f'仅继续剩余 {remaining_units} 次/步，不整项重放{suffix}。',
            remaining_units=remaining_units, resource_kind=res_kind, budget_remaining=rem_budget,
        )

    if mode == 'new_round':
        if b_state == 'disabled':
            reason = '共享预算已关闭，按新一轮沿用各任务独立授权执行。'
        elif b_state == 'verified':
            reason = f'按新一轮执行（已核实剩余预算 {rem_budget}）。'
        else:
            reason = '按新一轮执行。'
        return ResumeStepDecision(
            module_id, title, 'not_started', 'run', reason,
            resource_kind=res_kind, budget_remaining=rem_budget,
        )

    reason = (
        '共享预算已关闭，沿用各任务独立授权继续执行。'
        if b_state == 'disabled'
        else '保留原顺序继续执行剩余项。'
    )
    return ResumeStepDecision(
        module_id, title, state, 'run', reason,
        resource_kind=res_kind, budget_remaining=rem_budget,
    )


def preview_resume(
    checkpoint: DailyCheckpoint | None,
    *,
    current_cycle_key: str,
    current_account_digest: str,
    current_config_digest: str,
    current_order: Iterable[str] | None = None,
    journal: ActionJournal | None = None,
    live_pending_records=None,
    in_progress: bool = False,
    load_error: CheckpointError | None = None,
) -> ResumePreview:
    """只读生成续跑预览，区分已完成/未开始/部分完成/待核验/失败，并检查是否可安全沿用旧进度。"""
    pending_verified, records = _resolve_pending_records(journal, live_pending_records)
    lock_files = tuple(sorted({getattr(r, 'file_name', str(r)) for r in records}))

    if load_error is not None:
        return ResumePreview(
            can_resume=False,
            reason_code='corrupt',
            message=f'断点文件无法读取（{load_error}），已停止沿用旧进度，请确认后开始新一轮。',
            live_pending_files=lock_files,
        )
    if checkpoint is None:
        return ResumePreview(
            can_resume=False,
            reason_code='missing',
            message='没有可恢复的上轮进度。',
            live_pending_files=lock_files,
        )

    effective_items: list[ResumeItem] = []
    for item in checkpoint.items:
        if pending_verified and _module_locked_by_pending(item.module_id, records) and item.state != 'pending':
            effective_items.append(replace(
                item, state='pending',
                note='检测到实时待核验记录，不可重发',
            ))
        else:
            effective_items.append(item)

    groups = {state: tuple(i for i in effective_items if i.state == state) for state in ITEM_STATES}

    if not pending_verified:
        return ResumePreview(
            can_resume=False,
            reason_code='pending_unverified',
            message='未提供实时待核验记录来源（journal 或已核对的空锁集合），不能按无锁处理，已停止沿用旧进度。',
            done=groups['done'],
            not_started=groups['not_started'],
            partial=groups['partial'],
            pending=groups['pending'],
            failed=groups['failed'],
            live_pending_files=(),
            budget=checkpoint.budget,
        )

    if in_progress:
        return ResumePreview(
            can_resume=False,
            reason_code='already_running',
            message='本轮任务正在执行或已发起续跑，忽略重复点击。',
            done=groups['done'],
            not_started=groups['not_started'],
            partial=groups['partial'],
            pending=groups['pending'],
            failed=groups['failed'],
            live_pending_files=lock_files,
            budget=checkpoint.budget,
        )
    if not current_cycle_key or not checkpoint.cycle_key or checkpoint.cycle_key != current_cycle_key:
        return ResumePreview(
            can_resume=False,
            reason_code='cycle_changed',
            message='游戏刷新周期已变化或无法确认，已停止自动沿用旧进度。',
            done=groups['done'],
            not_started=groups['not_started'],
            partial=groups['partial'],
            pending=groups['pending'],
            failed=groups['failed'],
            live_pending_files=lock_files,
            budget=checkpoint.budget,
        )
    if not current_account_digest or not checkpoint.account_digest or checkpoint.account_digest != current_account_digest:
        return ResumePreview(
            can_resume=False,
            reason_code='account_changed',
            message='账号无法确认或已切换，已停止自动沿用旧进度。',
            done=groups['done'],
            not_started=groups['not_started'],
            partial=groups['partial'],
            pending=groups['pending'],
            failed=groups['failed'],
            live_pending_files=lock_files,
            budget=checkpoint.budget,
        )
    order_mismatch = current_order is not None and tuple(current_order) != checkpoint.order
    if checkpoint.config_digest != current_config_digest or order_mismatch:
        return ResumePreview(
            can_resume=False,
            reason_code='config_changed',
            message='日常方案、勾选项目或执行顺序已变化，已停止自动沿用旧进度。',
            done=groups['done'],
            not_started=groups['not_started'],
            partial=groups['partial'],
            pending=groups['pending'],
            failed=groups['failed'],
            live_pending_files=lock_files,
            budget=checkpoint.budget,
        )

    msg = (
        f'上轮进度可继续：已完成 {len(groups["done"])} · 未开始 {len(groups["not_started"])} · '
        f'部分完成 {len(groups["partial"])} · 待核验 {len(groups["pending"])} · 失败 {len(groups["failed"])}。'
        '需手动点击「继续剩余任务」或「开始新一轮」。'
    )
    return ResumePreview(
        can_resume=True,
        reason_code='ok',
        message=msg,
        done=groups['done'],
        not_started=groups['not_started'],
        partial=groups['partial'],
        pending=groups['pending'],
        failed=groups['failed'],
        live_pending_files=lock_files,
        budget=checkpoint.budget,
    )


def decide_resume(
    checkpoint: DailyCheckpoint | None,
    *,
    mode: str,
    current_cycle_key: str,
    current_account_digest: str,
    current_config_digest: str,
    current_order: Iterable[str],
    journal: ActionJournal | None = None,
    live_pending_records=None,
    current_budget=None,
    free_override_modules: Iterable[str] = (),
    in_progress: bool = False,
    load_error: CheckpointError | None = None,
) -> ResumePlan:
    """根据用户显式选择（'resume' 或 'new_round'）生成离线执行决策。

    续跑与新一轮共用待核验与三态共享预算门禁：
    - 必须提供真实 journal 或已核对的 live_pending_records（缺失绝不当成零笔待核验）；
    - 已确认完成的不重做；待核验的绝不重发（即使新一轮也不能绕开历史待核验锁）；
    - 区分共享预算明确关闭（沿用独立授权）、已启用但额度未知（阻断消费）与已核实有余额。
    """
    if mode not in ('resume', 'new_round'):
        raise ValueError(f'不支持的恢复模式：{mode!r}')

    if in_progress:
        return ResumePlan(
            mode=mode,
            allowed=False,
            reason_code='already_running',
            message='本轮任务正在执行，已拦截重复点击。',
        )

    pending_verified, records = _resolve_pending_records(journal, live_pending_records)
    if not pending_verified:
        return ResumePlan(
            mode=mode,
            allowed=False,
            reason_code='pending_unverified',
            message='未提供实时待核验记录来源（journal 或已核对的空锁集合），不能按无锁执行。',
        )

    ordered = tuple(current_order)
    free_overrides = frozenset(free_override_modules)

    if mode == 'new_round':
        budget = BudgetSnapshot.from_shared_budget(current_budget) if current_budget is not None else None
        targets = [(mod_id, daily_order.KEYS.get(mod_id, mod_id), 'not_started', None) for mod_id in ordered]
    else:
        preview = preview_resume(
            checkpoint,
            current_cycle_key=current_cycle_key,
            current_account_digest=current_account_digest,
            current_config_digest=current_config_digest,
            current_order=ordered,
            live_pending_records=records,
            in_progress=in_progress,
            load_error=load_error,
        )
        if not preview.can_resume or checkpoint is None:
            return ResumePlan(
                mode='resume',
                allowed=False,
                reason_code=preview.reason_code,
                message=preview.message,
                budget=preview.budget,
            )
        budget = (
            BudgetSnapshot.from_shared_budget(current_budget)
            if current_budget is not None
            else checkpoint.budget
        )
        targets = [(item.module_id, item.title, item.state, item.remaining_units) for item in checkpoint.items]

    steps: list[ResumeStepDecision] = []
    runnable: list[str] = []
    blocked_pending: list[str] = []
    blocked_budget: list[str] = []

    for mod_id, title, state, rem_units in targets:
        decision = _decide_step(
            mod_id,
            title,
            state,
            mode=mode,
            remaining_units=rem_units,
            records=records,
            budget=budget,
            free_overrides=free_overrides,
        )
        steps.append(decision)
        if decision.action in ('run', 'run_remaining'):
            runnable.append(mod_id)
        elif decision.action == 'block_pending':
            blocked_pending.append(mod_id)
        elif decision.action == 'block_unconfirmed_budget':
            blocked_budget.append(mod_id)

    label = '新一轮' if mode == 'new_round' else '续跑'
    msg = (
        f'{label}计划已就绪：待执行 {len(runnable)} 项，待核验阻断 {len(blocked_pending)} 项，'
        f'预算未核实阻断 {len(blocked_budget)} 项。'
    )
    return ResumePlan(
        mode=mode,
        allowed=True,
        reason_code='ok',
        message=msg,
        steps=tuple(steps),
        runnable_module_ids=tuple(runnable),
        blocked_pending_modules=tuple(blocked_pending),
        blocked_budget_modules=tuple(blocked_budget),
        budget=budget,
    )
