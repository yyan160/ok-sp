"""历练与周本精力消耗计划、离线试算（纯逻辑，不读游戏、不发输入）。

这一层只描述用户的选择：次数消耗清单或全部消耗清单。真正的执行器仍须在每场
结算后重新核对游戏里的次数与精力，不能把这里的预计值当成已花费。
「领取倍率」「体力药上限」「预留精力」「允许消耗精力领奖」沿用官方已有键。
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from src.daily_flow.modules import weekly_review
from src.daily_flow.modules.training_catalog import GROUPS
from src.daily_flow.modules.training_options import AUTO, GOAL, ONLY

# Keep this pure planning layer free of imports from the training runner.
# The strings are the public configuration key/value contract shared with it.
ALLOW = '允许消耗精力领奖'
BUDGET = '本轮精力预算（0仅单场）'
RESERVE = '预留精力（0不预留）'
RUNS = '连续挑战上限（场）'
RATE = '领取倍率'
SINGLE = '单倍（30精力）'
DOUBLE = '双倍（60精力）'
TARGET = '历练目标'


MODE_NONE = '未选择'
MODE_COUNT = '次数消耗'
MODE_ALL = '全部消耗'
# 旧版已有自己的一整套预算/倍率/预留/授权设置。旧配置迁移后标记为「旧版预算」：
# 原有字段与语义原样保留、继续按官方旧策略执行，不会被强制改成新清单或清空预算。
MODE_LEGACY = '旧版预算'
MODES = (MODE_NONE, MODE_COUNT, MODE_ALL, MODE_LEGACY)

TRAIN_MODE_KEY = '历练精力消耗'
WEEK_MODE_KEY = '重案回顾精力消耗'
LEGACY_WEEK_MODE_KEY = '周本精力消耗'
RATE_KEY = '领取倍率'
LEGACY_WEEK_EXPECTED_KEY = '周本预计消耗'
LEGACY_PLAN_KEY = '_周本刷取清单'
TRAIN_COUNT_PLAN_KEY = '_历练次数消耗清单'
TRAIN_ALL_PLAN_KEY = '_历练全部消耗清单'
EDIT_TRAIN_PLAN_KEY = '设置历练目标'
TRAIN_PREVIEW_KEY = '查看历练试算'
WEEK_COUNT_PLAN_KEY = '_周本次数消耗清单'
WEEK_COUNT_EDIT_KEY = '设置周本次数'
# 上一版单目标字段只用于迁移清理，不再出现在界面或新配置里。
WEEK_COUNT_TARGET_KEY = '周本次数目标'
WEEK_COUNT_VALUE_KEY = '周本次数'
WEEK_PREVIEW_KEY = '查看重案回顾试算'
LEGACY_WEEK_PREVIEW_KEY = '查看周本试算'

RATE_AUTO = '自动选择'
RATE_OPTIONS = (SINGLE, DOUBLE, RATE_AUTO)

# 实测面板：周本一次固定 60 精力；日常历练每场 30（双倍 60）。
WEEKLY_COST = 60
WEEKLY_MAX_COUNT = 3  # 本周可收取次数硬上限；两个周本填写的次数合计不得超过它
DAILY_UNIT = 30
MAX_PLANNED_COUNT = 99
MAX_DAILY_BUDGET = 9990

BUDGET_KEY = BUDGET

# 日常历练可直接选择的副本（不含尚未适配的重案回顾编队目标）。
TRAINING_GROUPS = tuple((group, tuple(names)) for group, names in GROUPS.items() if group != '重案回顾')
TRAIN_TARGETS = tuple(name for _, names in TRAINING_GROUPS for name in names)
WEEK_COUNT_KEYS = {dungeon: f'{dungeon}次数' for dungeon in weekly_review.DUNGEONS}

@dataclass(frozen=True)
class Plan:
    ok: bool
    title: str
    lines: tuple[str, ...] = ()
    error: str = ''
    allocations: tuple[tuple[str, int], ...] = ()

    @property
    def text(self) -> str:
        if not self.ok:
            return self.error
        return '\n'.join((self.title, *self.lines))


def _whole(value: Any) -> int | None:
    return value if type(value) is int else None


def _yes(title, *lines, allocations=()):
    return Plan(True, title, tuple(lines), allocations=tuple(allocations))


def _no(message):
    return Plan(False, '', error=message)


def training_category(target: str) -> str:
    for group, names in TRAINING_GROUPS:
        if target in names:
            return group
    return ''


def training_targets_in(category: str) -> tuple[str, ...]:
    return dict(TRAINING_GROUPS).get(category, ())


def _read_list(value):
    try:
        raw = json.loads(value) if isinstance(value, str) else value
    except (TypeError, ValueError):
        return None
    return raw if isinstance(raw, list) else None


def training_count_entries_from_config(config) -> tuple[tuple[str, int], ...] | None:
    """每次配置：副本及该副本的预计消耗精力。"""
    raw = _read_list(config.get(TRAIN_COUNT_PLAN_KEY, '[]'))
    if raw is None:
        return None
    entries = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        name, energy = item.get('target'), _whole(item.get('energy'))
        if name not in TRAIN_TARGETS or energy is None:
            return None
        entries.append((name, energy))
    return tuple(entries)


def training_all_targets_from_config(config) -> tuple[str, ...] | None:
    """全部消耗配置只有「分类-副本」，没有逐目标次数。"""
    raw = _read_list(config.get(TRAIN_ALL_PLAN_KEY, '[]'))
    if raw is None:
        return None
    targets = []
    for item in raw:
        # 全部消耗只授权副本，不授权次数；旧原型残留的 count 不能静默带入。
        if (not isinstance(item, dict) or set(item) != {'target'}
                or item.get('target') not in TRAIN_TARGETS):
            return None
        targets.append(item['target'])
    return tuple(targets)


def listed(config):
    """玩家自己列过清单的返回消耗方式，照清单打。默认的「全部消耗」没填清单不算。"""
    mode = config.get(TRAIN_MODE_KEY)
    if mode == MODE_COUNT or mode == MODE_ALL and training_all_targets_from_config(config):
        return mode


def training_count_to_config(entries) -> str:
    rows = []
    for target, energy in entries:
        if type(energy) is not int:
            raise ValueError('预计消耗必须是整数')
        rows.append({'target': target, 'energy': energy})
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':'))


def training_all_to_config(targets) -> str:
    return json.dumps([{'target': target} for target in targets], ensure_ascii=False, separators=(',', ':'))


def validate_training_count_entries(entries, rate=RATE_AUTO) -> str | None:
    entries = tuple(entries)
    if rate not in RATE_OPTIONS:
        return f'未知的领取倍率：{rate!r}'
    if not entries:
        return '尚未设置副本。请在历练清单内点「添加副本」，逐行选择分类、副本并填写预计消耗。'
    seen = set()
    for target, energy in entries:
        if target not in TRAIN_TARGETS:
            return f'未知的日常历练副本：{target!r}'
        if target in seen:
            return f'副本「{target}」重复；同一副本的预计消耗合并写在一行即可。'
        seen.add(target)
        if type(energy) is not int or not DAILY_UNIT <= energy <= MAX_DAILY_BUDGET or energy % DAILY_UNIT:
            return f'「{target}」的预计消耗须为 {DAILY_UNIT}–{MAX_DAILY_BUDGET} 之间、{DAILY_UNIT} 的倍数。'
        if rate == DOUBLE and energy % 60:
            return f'「{target}」固定双倍每场 60 精力，预计消耗须为 60 的倍数。'
    return None


def validate_training_all_targets(targets) -> str | None:
    targets = tuple(targets)
    if not targets:
        return '尚未选择副本。请在历练清单内点「添加副本」，逐行选择分类和副本。'
    seen = set()
    for target in targets:
        if target not in TRAIN_TARGETS:
            return f'未知的日常历练副本：{target!r}'
        if target in seen:
            return f'副本「{target}」重复；全部消耗的同一副本只需选一行。'
        seen.add(target)
    return None


def training_auto_charges(energy: int) -> tuple[int, ...]:
    """自动倍率下，按每次领奖页实读余额会实际扣除的精力序列。

    余额≥60时游戏选双倍并扣60；余额30–59只能选单倍扣30；低于30停止。
    因此不能再按 ``energy // 30`` 预估场数：例如102会先扣60再扣30，只剩12。
    """
    if type(energy) is not int or energy < 0:
        raise ValueError('实际精力必须是非负整数')
    charges = []
    left = energy
    while left >= 30:
        charge = 60 if left >= 60 else 30
        charges.append(charge)
        left -= charge
    return tuple(charges)


def split_training_runs(targets, energy: int) -> tuple[tuple[str, int], ...]:
    """把自动倍率下实际能支付的全部场次按所选顺序尽量平分。

    场次由 ``training_auto_charges`` 决定（双倍60、单倍30交替取决于余额），
    余下不足30的精力不计；除不尽的场次从前往后各多一场。
    """
    targets = tuple(targets)
    if not targets or len(set(targets)) != len(targets):
        raise ValueError('分配目标不能为空或重复')
    if type(energy) is not int or energy < 0:
        raise ValueError('实际精力必须是非负整数')
    total, extra = divmod(energy // 30, len(targets))
    return tuple((target, total + (1 if index < extra else 0)) for index, target in enumerate(targets))


def grouped_training_runs(targets, energy: int) -> tuple[str, ...]:
    """把每份「单倍等效次数」按 2 次并 1 次双倍折算后的实际场次分组。

    先按 ``energy // 30`` 平分给副本；某副本得到 n 份，则打 n//2 次双倍，
    n 为奇数再补 1 次单倍（n=2→1次双倍；n=3→1次双倍+1次单倍；n=5→2次双倍+1次单倍）。
    例如精力170→5份，选[A,B] → A得3份(双倍+单倍)、B得2份(双倍) → A,A,B。
    不在一键日常里逐场来回切副本，也不在每场之间重新检查操作模式。
    """
    schedule = []
    for target, units in split_training_runs(targets, energy):
        count = (units + 1) // 2
        if count:
            schedule.extend([target] * count)
    return tuple(schedule)


def _lists_blank(config) -> bool:
    """两种新清单都能解析且为空；畸形清单不算空，避免误回退旧路径。"""
    for key in (TRAIN_COUNT_PLAN_KEY, TRAIN_ALL_PLAN_KEY):
        raw = _read_list(config.get(key, '[]'))
        if raw is None or raw:
            return False
    return True


def new_plan_active(config) -> bool:
    """「一键日常」当前是否由新的消耗计划（次数消耗 / 全部消耗）接管历练。

    与执行端 `training_run.new_plan_active` 共用这一判定，断点摘要等纯逻辑也按它取证：
    - 「自动历练」未开启、或配置里没有「历练精力消耗」键：仍走旧路径；
    - 「未选择」「旧版预算」及未知值：不是新计划（旧版预算继续按原预算/倍率/预留/授权）；
    - 兼容尚未迁移的旧式普通设置（或旧版本保存的配置）：选择「全部消耗」(新默认)但两种
      新清单都为空、仍选中旧单一目标时，继续按旧倍率/预算/预留/授权执行。"""
    from src.daily_flow.modules import training_options
    from src.daily_flow.modules.training_targets import TARGETS
    if config.get(training_options.AUTO) is not True or TRAIN_MODE_KEY not in config:
        return False
    mode = config.get(TRAIN_MODE_KEY)
    if mode not in (MODE_COUNT, MODE_ALL, MODE_NONE):
        return False
    if (mode == MODE_ALL and _lists_blank(config)
            and training_options.selected(config, daily=True) in TARGETS):
        return False
    return True


def training_plan(config, energy: int | None = None) -> Plan:
    """预览或按已知实际精力计算。全部消耗只在提供 energy 时给出具体场数。"""
    mode = config.get(TRAIN_MODE_KEY, MODE_NONE)
    goal = config.get(GOAL) is True
    if goal and mode == MODE_ALL and config.get(AUTO) is True and not new_plan_active(config):
        mode = MODE_LEGACY
    if mode == MODE_NONE:
        return _no('尚未选择历练的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会自动历练。')
    if mode == MODE_LEGACY:
        # Keep legacy preview in this dependency-light module. Importing the
        # training runner here would close a cycle back into consumption_plan.
        from src.daily_flow.modules import training_options
        from src.daily_flow.modules.training_targets import OFF, TARGETS
        target = training_options.selected(config, daily=True)
        if target == OFF:
            return _no('历练未启用')
        if target not in TARGETS and not (goal and target is None):
            return _no('重案回顾目前不自动进入编队' if target == '永恒与瞬息' else '未选择可执行的分类和副本')
        if config.get(ALLOW) is not True:
            return _no('未授权消耗精力（「允许消耗精力领奖」未开启）')
        rate = config.get(RATE)
        if rate not in (SINGLE, DOUBLE):
            return _no('领取倍率无效，请重新选择')
        fee = 30 if rate == SINGLE else 60
        budget = config.get(BUDGET, 180)
        if type(budget) is not int or not 0 <= budget <= 480:
            return _no('本轮精力预算设置无效')
        reserve = config.get(RESERVE, 0)
        if type(reserve) is not int or not 0 <= reserve <= 240:
            return _no('预留精力设置无效（应为 0～240）')
        if not budget:
            rounds, budget = 1, fee
        else:
            rounds = budget // fee
        if not rounds:
            return _no('本轮精力预算低于单场费用，不入场')
        label = '单倍' if rate == SINGLE else '双倍'
        return _yes(
            ('按培养目标 · ' if goal else '') + f'旧版预算 · {label} · 预计最多 {rounds} 场、{rounds * fee} 精力',
            '没有可打目标时才用原副本。' if goal else '沿用原「领取倍率」「本轮精力预算」「预留精力」「允许消耗精力领奖」与旧目标设置。',
            f'每场 {fee} 精力；预算 {budget}；预留 {reserve} 精力。',
            '实际以逐场结算核验为准；预算、余额、预留不足或结果不明时停止。')

    if mode == MODE_COUNT:
        rate = config.get(RATE_KEY, RATE_AUTO)
        entries = training_count_entries_from_config(config)
        problem = validate_training_count_entries(entries if entries is not None else (), rate)
        if problem:
            return _no(problem if entries is not None else '次数消耗清单格式无效，请在设置页内重新填写。')
        lines, allocations = [], []
        for index, (target, budget) in enumerate(entries, 1):
            if rate == SINGLE:
                runs, detail = budget // 30, f'单倍 {budget // 30} 场'
            elif rate == DOUBLE:
                runs, detail = budget // 60, f'双倍 {budget // 60} 场'
            else:
                doubles, rem = divmod(budget, 60)
                singles = bool(rem)
                runs = doubles + int(singles)
                parts = [piece for piece in ((f'双倍 {doubles} 场' if doubles else ''),
                                             ('单倍 1 场' if singles else '')) if piece]
                detail = ' + '.join(parts)
            allocations.append((target, runs))
            lines.append(f'{index}. {training_category(target)} · {target}：预计 {budget} 精力 → {detail}')
        total_energy, total_runs = sum(x[1] for x in entries), sum(x[1] for x in allocations)
        if goal:
            return _yes(f'按培养目标 · 次数消耗 · 预计 {total_energy} 精力、共 {total_runs} 场',
                        f'领取倍率：{rate}。整轮打同一个副本，没有可打目标时按原清单执行。',
                        allocations=(('按培养目标', total_runs),))
        lines.append(f'合计 {len(entries)} 个副本，预计消耗 {total_energy} 精力、共 {total_runs} 场。')
        if rate == RATE_AUTO:
            lines.append('每场按当时余额重新选择能支付的倍率；实际场次以逐场结算为准。')
        else:
            lines.append('按所选固定倍率逐场核验；实际场次以逐场结算为准。')
        lines.append('余额不足、次数耗尽或上次结果不明即停；未执行的部分不计入消耗。')
        return _yes(f'次数消耗 · {len(entries)} 个副本 · 预计 {total_energy} 精力', *lines,
                    allocations=allocations)

    if mode != MODE_ALL:
        return _no(f'未知的消耗方式：{mode!r}')
    targets = training_all_targets_from_config(config)
    problem = validate_training_all_targets(targets if targets is not None else ())
    if problem and not (goal and targets == ()):
        return _no(problem if targets is not None else '全部消耗清单格式无效，请在设置页内重新选择副本。')
    if goal:
        if energy is None:
            return _yes('按培养目标 · 全部消耗', '按可用精力打同一个副本，优先双倍。没有可打目标时按原清单执行。')
        targets = ('按培养目标',)
    if energy is None:
        rows = [f'{index}. {training_category(target)} · {target}' for index, target in enumerate(targets, 1)]
        lines = rows + [
            '进入历练、开始任务时读取当时实际精力，先算单倍等效次数：每30精力记1次，不足30不计。',
            f'把单倍等效次数按以上顺序尽量平分给 {len(targets)} 个副本；每个副本拿到 n 次后：偶数 n → 领 n/2 次双倍；奇数 n → 领 (n-1)/2 次双倍 + 1 次单倍。',
            '同副本场次连续成组执行；每场仍按实读余额核对扣费，结果不明即停。',
            '当前仅展示分配规则；实际执行仍须逐场核对精力、入场次数和结算结果。',
        ]
        return _yes(f'全部消耗 · 已选 {len(targets)} 个副本', *lines)
    if type(energy) is not int or energy < 0:
        return _no('实际精力必须是非负整数。')
    units = split_training_runs(targets, energy)
    allocations = tuple((target, (count + 1) // 2) for target, count in units)
    total_units = sum(count for _, count in units)
    total_runs = sum(count for _, count in allocations)
    lines = []
    for index, ((target, count), (_name, count_units)) in enumerate(zip(allocations, units), 1):
        if count_units == 0:
            detail = '0 场'
        elif count_units % 2 == 0:
            detail = f'×{count} 场（{count_units // 2} 次双倍）'
        else:
            detail = f'×{count} 场（{count_units // 2} 次双倍 + 1 次单倍）'
        lines.append(f'按培养目标 {detail}' if goal else f'{index}. {training_category(target)} · {target} {detail}')
    base, extra = divmod(total_units, len(targets))
    if total_units == 0:
        lines.append(f'当前精力 {energy}，不足 30，本次不执行任何场次。')
    else:
        lines.append(f'当前精力 {energy} → {total_units} 份单倍等效次数 → 共 {total_runs} 场（不足 30 的 {energy % 30} 精力不计）。')
        if len(targets) == 1:
            lines.append(f'全部 {total_units} 份次数分给唯一选中的副本；按奇偶折算为双倍/单倍场次。')
        elif extra:
            lines.append(f'按所选顺序平分次数：前 {extra} 个副本各 {base + 1} 份，其余各 {base} 份。')
        else:
            lines.append(f'按所选顺序平分次数：每个副本各 {base} 份。')
    lines.append('这是按开始任务时精力计算的计划；逐场结算后核对消耗、次数与结果，不足或结果不明即停。')
    return _yes(('按培养目标 · ' if goal else '') + f'全部消耗 · 当前精力 {energy} → {total_runs} 场 · {len(targets)} 个副本', *lines,
                allocations=allocations)


def execution_reason_for_training(config) -> str | None:
    """新计划尚未接多副本执行器时一律拒绝，避免旧单目标循环忽略清单。"""
    plan = training_plan(config)
    if not plan.ok:
        return plan.error
    if config.get(TRAIN_MODE_KEY) in (MODE_COUNT, MODE_ALL):
        return None  # 两种模式都已接入一键日常：次数消耗逐副本按预算执行；全部消耗按实读精力轮转扣费。
    return '未知的历练消耗方式。'


def migrate_training(raw, config) -> list[str]:
    """保留旧官方一键日常配置的预算/倍率/预留/授权语义，只补一个「旧版预算」标记。

    - 只在旧设置上补充新键，不改写、不删除已有授权/倍率/预算/预留/目标，也不生成新清单；
    - 迁移后「历练精力消耗」=「旧版预算」，继续走官方旧预算路径（预算 0 只打一场、
      预留、授权、固定倍率的校验方式都与旧版一致，不会放宽上限）；
    - 全新/与历练无关的配置不迁移：保留新默认「全部消耗」，自动历练总开关仍默认关闭；
    - 已经有「历练精力消耗」键的配置不再迁移。
    """
    if not isinstance(raw, dict) or TRAIN_MODE_KEY in raw:
        return []
    from src.daily_flow.modules import training_options
    legacy_keys = (training_options.AUTO, TARGET, ALLOW, RATE, RUNS, BUDGET, RESERVE, *training_options.GROUPS)
    if not any(key in raw for key in legacy_keys):
        return []
    dict.__setitem__(config, TRAIN_MODE_KEY, MODE_LEGACY)
    return ['保留旧版历练的预算、倍率、预留与授权；「历练精力消耗」设为「旧版预算」，可在设置页改选新方式']


# ---- 周本（重案回顾·每周）精力消耗计划 ----


def _weekly_counts(config) -> tuple[tuple[str, int], ...] | None:
    entries = []
    for dungeon, key in WEEK_COUNT_KEYS.items():
        count = _whole(config.get(key, 0))
        if count is None or not 0 <= count <= WEEKLY_MAX_COUNT:
            return None
        entries.append((dungeon, count))
    return tuple(entries)


def weekly_plan(config) -> Plan:
    """周本试算：次数消耗逐行选择周本与次数；全部消耗直接读两个次数。"""
    mode = config.get(WEEK_MODE_KEY, MODE_NONE)
    if mode == MODE_NONE:
        return _no('尚未选择重案回顾的消耗方式。请选择「次数消耗」或「全部消耗」；未选择时不会挑战重案回顾。')
    dungeons = tuple(weekly_review.DUNGEONS)
    if mode == MODE_COUNT:
        legacy = weekly_count_entries_from_config(config)
        if legacy is None:
            return _no('重案回顾次数配置格式无效，请在设置页重新填写两个重案回顾副本的次数。')
        # 新界面直接编辑两个内嵌次数；保留旧逐行清单的只读兼容供试算迁移。
        counts = _weekly_counts(config) or ()
        entries = legacy or tuple((dungeon, count) for dungeon, count in counts if count > 0)
        problem = validate_weekly_count_entries(entries)
        if problem:
            return _no(problem)
        total = sum(count for _, count in entries)
        lines = [f'{index}. {target} ×{count} 次（最多 {count * WEEKLY_COST} 精力）'
                 for index, (target, count) in enumerate(entries, 1)]
        lines += [
            f'合计 {total} 次，每次固定 {WEEKLY_COST} 精力，计划最多消耗 {total * WEEKLY_COST} 精力。',
            '按以上顺序执行；每个重案回顾副本达到所填次数、本周可用次数用尽或余额不足即停，'
            '不自动增加次数或改打未选择的重案回顾副本。',
        ]
        return _yes(f'次数消耗 · {len(entries)} 个重案回顾副本 · 共 {total} 次 · 最多 {total * WEEKLY_COST} 精力', *lines,
                    allocations=entries)
    if mode != MODE_ALL:
        return _no(f'未知的消耗方式：{mode!r}')
    if len(dungeons) != 2:
        return _no('重案回顾副本列表与预期不符，停止试算。')
    entries = _weekly_counts(config)
    if entries is None:
        return _no(f'每周最多 {WEEKLY_MAX_COUNT} 次；「{dungeons[0]}次数」和「{dungeons[1]}次数」须为 0–{WEEKLY_MAX_COUNT} 的整数。')
    problem = validate_weekly_count_entries(tuple((dungeon, count) for dungeon, count in entries if count > 0))
    if problem:
        return _no(problem)
    total = sum(count for _, count in entries)
    lines = [f'{dungeon}：{count} 次（最多 {count * WEEKLY_COST} 精力）' for dungeon, count in entries]
    lines.append(f'合计 {total} 次，计划最多消耗 {total * WEEKLY_COST} 精力。')
    lines.append('按以上顺序执行；每个重案回顾副本达到所填次数、本周可用次数用尽或余额不足即停止，不自行把次数加到另一个重案回顾副本。')
    return _yes('全部消耗 · 每周刷取次数', *lines, allocations=tuple(entries))


def weekly_count_entries_from_config(config) -> tuple[tuple[str, int], ...] | None:
    """次数消耗：按顺序保存的 (周本, 次数) 行（旧逐行清单的只读兼容）。"""
    raw = _read_list(config.get(WEEK_COUNT_PLAN_KEY, '[]'))
    if raw is None:
        return None
    entries = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {'target', 'count'}:
            return None
        target, count = item.get('target'), _whole(item.get('count'))
        if target not in weekly_review.DUNGEONS or count is None or not 1 <= count <= MAX_PLANNED_COUNT:
            return None
        entries.append((target, count))
    return tuple(entries)


def weekly_count_to_config(entries) -> str:
    rows = []
    for target, count in entries:
        if type(count) is not int:
            raise ValueError('重案回顾次数必须是整数')
        rows.append({'target': target, 'count': count})
    return json.dumps(rows, ensure_ascii=False, separators=(',', ':'))


def validate_weekly_count_entries(entries) -> str | None:
    entries = tuple(entries)
    if not entries:
        return '尚未选择重案回顾副本。请直接在设置页填写「永恒与瞬息次数」「告别与焚毁次数」；填 0 表示不打。'
    seen = set()
    for target, count in entries:
        if target not in weekly_review.DUNGEONS:
            return f'未知的重案回顾副本：{target!r}'
        if target in seen:
            return f'重案回顾副本「{target}」重复；同一副本的次数合并写在一行即可。'
        seen.add(target)
        if type(count) is not int or not 1 <= count <= WEEKLY_MAX_COUNT:
            return f'「{target}」的次数须为 1–{WEEKLY_MAX_COUNT} 的整数。'
    total = sum(count for _, count in entries)
    if total > WEEKLY_MAX_COUNT:
        return f'每周可收取次数上限为 {WEEKLY_MAX_COUNT} 次，当前合计填写 {total} 次；请减少次数后再试算。'
    return None


def execution_reason_for_weekly(config) -> str | None:
    """周本新授权已接入 WeeklyPlanModule；只返回未通过计划校验的原因。"""
    plan = weekly_plan(config)
    if not plan.ok:
        return plan.error
    return None


def migrate_weekly(raw, config) -> list[str]:
    """迁移旧周本原型清单与单目标预算；新界面直接填两个次数，旧预算不再作为授权。"""
    notes = []
    old = raw.get(LEGACY_PLAN_KEY, config.get(LEGACY_PLAN_KEY))
    if old is not None:
        try:
            items = json.loads(old) if isinstance(old, str) else old
        except (TypeError, ValueError):
            items = None
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict):
                    continue
                dungeon, count = item.get('dungeon'), _whole(item.get('count'))
                key = WEEK_COUNT_KEYS.get(dungeon)
                if key and count is not None and 0 <= count <= WEEKLY_MAX_COUNT and key not in raw:
                    dict.__setitem__(config, key, count)
                    notes.append(f'已将重案回顾旧清单的「{dungeon}」次数 {count} 搬到「{key}」')

    old_weekly_mode = raw.get(WEEK_MODE_KEY, config.get(WEEK_MODE_KEY))
    legacy_markers = (LEGACY_WEEK_EXPECTED_KEY, LEGACY_PLAN_KEY, '分配方式', '编辑刷取清单', '编辑周本清单',
                      WEEK_COUNT_TARGET_KEY, WEEK_COUNT_VALUE_KEY, WEEK_COUNT_EDIT_KEY)
    has_legacy_shape = any(key in raw for key in legacy_markers)
    # 旧版只有一个目标与次数预算；只有确认是旧结构（无旧清单、无新逐项次数）才重置为未选择。
    # 新界面保存的「次数消耗」+ 两个直接次数没有任何旧字段，必须原样保留。
    if (old_weekly_mode == MODE_COUNT and WEEK_COUNT_PLAN_KEY not in raw and has_legacy_shape
            and not any(key in raw for key in WEEK_COUNT_KEYS.values())):
        dict.__setitem__(config, WEEK_MODE_KEY, MODE_NONE)
        notes.append('旧版单目标重案回顾次数设置已取消，已恢复为「未选择」，请重新选择各重案回顾副本和次数')
    for key in (LEGACY_WEEK_EXPECTED_KEY, LEGACY_PLAN_KEY, '分配方式', '编辑刷取清单', '编辑周本清单',
                WEEK_COUNT_TARGET_KEY, WEEK_COUNT_VALUE_KEY, WEEK_COUNT_EDIT_KEY):
        raw.pop(key, None)
        config.pop(key, None)
    return notes
