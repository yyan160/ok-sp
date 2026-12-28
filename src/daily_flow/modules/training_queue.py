"""独立「自动历练」的多目标队列：按顺序执行，各项共用一个本轮预算。

只做编排。识别、导航、战斗、领取回执和余额核对都复用 training_run / training_nav / training_return，
不另写识别。未配置队列（键缺失或空列表）时独立入口沿用原单目标流程。
"""
from dataclasses import dataclass, field, replace
from types import SimpleNamespace

from src.daily_flow.modules import training_return, training_run
from src.daily_flow.modules.training_catalog import GROUPS
from src.daily_flow.modules.training_run import (
    ALLOW, RATE, RUNS, CostEstimate, NotFromList, RunPolicy, TargetUnavailable, TrainingReceipt, TrainingSkip,
    authorized, cost)
from src.daily_flow.modules.training_targets import TARGET

ENABLE = '启用历练队列'
QUEUE = '历练队列'
PLAN = '历练队列计划'
RESULT = '历练队列结果'
PROGRESS = '历练队列进度'
MAX_ITEMS = 8
MAX_ROUNDS = 8  # 与「连续挑战上限」相同
SCROLLED = '腐化实验'  # 需下翻列表；输入驱动每次运行只允许下翻一次（estate_live / child_session）


def label(group, target, rounds):
    return f'{group} · {target} · {rounds} 场'


# 原生列表编辑器只能从这些选项中添加，避免手写格式；重案回顾需编队，不进入队列。
OPTIONS = {label(group, target, rounds): (group, target, rounds)
           for group, names in GROUPS.items() if group != '重案回顾'
           for target in names for rounds in range(1, MAX_ROUNDS+1)}


class QueueError(ValueError):
    """队列设置无法唯一解析。任务不做任何输入。"""


@dataclass(frozen=True)
class QueueItem:
    group: str
    target: str
    rounds: int

    def text(self):
        return f'{self.group}·{self.target}'


def configure(task):
    task.default_config[ENABLE] = False
    task.default_config[QUEUE] = []
    task.config_type[QUEUE] = {'options_available': list(OPTIONS), 'allow_duplication': True}
    if hasattr(task, 'config_description'):
        task.config_description[ENABLE] = ('默认关闭，只打上方所选副本，行为与原来相同。开启后按下方队列执行；'
                                           '队列为空或有无法识别的条目时不启动，不会改打上方副本。')
        task.config_description[QUEUE] = (
            f'开启「{ENABLE}」后生效。点「修改」从列表添加「分类 · 副本 · 场数」，可删除和上移下移，最多 {MAX_ITEMS} 项。'
            f'{SCROLLED}需下翻列表，每次运行只能出现在一处（相邻多项可以）。按顺序执行，忽略上方副本和「连续挑战上限」；'
            '倍率、授权、本轮精力预算和预留精力对整个队列共用，切换副本不重置预算，预算不足一场时不再开新场。'
            '每项都从历练列表核对目标名称和「快速移动」直达按钮；只有点击本项后读到前往、追踪或最近图钉提示，'
            '并确认回到大世界或主菜单，才跳过该项继续。点击无响应、来源不明的地图、超时、读数冲突、领取结果不明、'
            '失焦、手动停止或显示计划后改设置时整个队列停止，不重复领取。'
            f'总超时按每项分别计算（每项最长 900 秒，{MAX_ITEMS} 项最坏约 2 小时）。')


def read(config):
    """返回队列项；未启用返回空元组（原单目标流程）。已启用时任何无法唯一解析的值都给出原因，不猜测。"""
    enabled = config.get(ENABLE, False)
    if type(enabled) is not bool:
        raise QueueError(f'「{ENABLE}」设置无效，请重新勾选')
    if not enabled:
        return ()
    value = config.get(QUEUE)
    if not isinstance(value, list):
        raise QueueError('历练队列设置无效（应为列表），请在设置中重新编辑')
    if len(value) > MAX_ITEMS:
        raise QueueError(f'历练队列最多 {MAX_ITEMS} 项，当前 {len(value)} 项')
    items = []
    for index, entry in enumerate(value, 1):
        if not isinstance(entry, str) or entry not in OPTIONS:
            shown = entry if isinstance(entry, str) and len(entry) <= 30 else type(entry).__name__
            raise QueueError(f'历练队列第 {index} 项无法识别（{shown}），请删除后从选项中重新添加')
        items.append(QueueItem(*OPTIONS[entry]))
    if not items:
        raise QueueError(f'已开启「{ENABLE}」，但队列为空（设置界面可能已丢弃无法识别的条目），请重新添加或关闭队列')
    visits = sum(1 for i, entry in enumerate(items)
                 if entry.target == SCROLLED and (i == 0 or items[i-1].target != SCROLLED))
    if visits > 1:
        raise QueueError(f'{SCROLLED}需下翻历练列表，每次运行只能下翻一次；队列中{SCROLLED}只能出现在一处（可相邻多项）')
    return tuple(items)


def policy(config, items):
    """整个队列共用的策略：runs 为各项场数之和，预算与预留按原规则校验。"""
    holder = SimpleNamespace(config=config)
    if not authorized(holder):
        raise TrainingSkip(f'历练队列需先选择领取倍率并开启「{ALLOW}」，未执行')
    total = sum(item.rounds for item in items)
    # 借用原校验：总场数 1 时预算可填 0（按单场费用计），多场须填写总预算。
    probe = SimpleNamespace(config={**config, RUNS: 1 if total == 1 else 2})
    return replace(RunPolicy.read(probe), runs=total)


def allotment(base, items):
    """按顺序把共用预算分给各项，返回每项最多付费场数（不含余额与预留，运行时再按读数限制）。"""
    left, counts = base.budget, []
    for item in items:
        count = 0
        while count < item.rounds and (count+1)*base.cost <= left:
            count += 1
        counts.append(count)
        left -= count*base.cost
    return counts


@dataclass(frozen=True)
class QueueEstimate:
    items: tuple = ()
    counts: tuple = ()
    base: CostEstimate | None = None
    reason: str | None = None
    policy: RunPolicy | None = None  # 计划与执行共用的策略快照

    def text(self):
        if self.reason:
            return f'不消耗精力：{self.reason}'
        return f'队列 {len(self.items)} 项 · ' + self.base.text()

    def plan_text(self):
        # 分项是按顺序分配的预计值，不是上限：前项跳过时剩余预算会递补到后项。只有整队额度（text）称为上限。
        parts = [f'{index}. {item.text()} 计划 {item.rounds} 场，'
                 + (f'预计 {count} 场' if index == 1 else f'前项按计划完成时预计 {count} 场')
                 for index, (item, count) in enumerate(zip(self.items, self.counts), 1)]
        if len(parts) > 1:
            parts.append('若前项跳过，剩余预算可递补到后项')
        return '；'.join(parts)


def estimate(config):
    """运行前展示的计划和消耗上限；只读配置。未配置队列返回 None。"""
    try:
        items = read(config)
    except QueueError as error:
        return QueueEstimate(reason=str(error))
    if not items:
        return None
    try:
        base = policy(config, items)
    except TrainingSkip as error:
        return QueueEstimate(items, reason=str(error))
    counts = tuple(allotment(base, items))
    if not sum(counts):
        return QueueEstimate(items, counts, reason='本轮精力预算低于单场费用，不入场')
    total = sum(counts)
    return QueueEstimate(items, counts, CostEstimate(
        config.get(RATE), base.cost, base.runs, base.budget, total, total*base.cost, reserve=base.reserve),
        policy=base)


@dataclass
class ItemResult:
    item: QueueItem
    receipt: TrainingReceipt = field(default_factory=TrainingReceipt)
    status: str = 'pending'  # pending / done / skipped / stopped
    note: str = ''

    @property
    def verified(self):
        return sum(r.verified for r in self.receipt.rounds)

    def text(self, index):
        head = f'{index}. {self.item.text()}'
        if self.status == 'pending':
            return f'{head}：未开始'
        if self.status == 'skipped':
            return f'{head}：未入场，已跳过（{self.note}）'
        line = f'{head}：已核验 {self.verified}/{self.item.rounds} 场'
        return line if self.status == 'done' else f'{line}，停止：{self.note}'


@dataclass
class QueueReport:
    items: list
    stop: str | None = None

    @classmethod
    def of(cls, items):
        return cls([ItemResult(item) for item in items])

    @property
    def planned(self):
        return sum(entry.item.rounds for entry in self.items)

    @property
    def verified(self):
        return sum(entry.verified for entry in self.items)

    def paid(self):
        # 已提交即计入预算（结果不明时队列已停止），与原 run_rounds 的场数口径一致。
        return sum(r.submitted for entry in self.items for r in entry.receipt.rounds)

    def text(self):
        return '\n'.join(entry.text(index) for index, entry in enumerate(self.items, 1))


def _done(entry, journal):
    rounds = [r for r in entry.receipt.rounds if r.entered or r.submitted]
    return (not journal.has_pending() and len(rounds) == entry.item.rounds
            and all(r.submitted and r.verified and r.exited and r.energy_before is not None for r in rounds))


_PRE_ENTRY = ('prep', 'scroll', 'list', 'difficulty', 'enter')


def _carried(sample, balance, receipt):
    """换副本时核对余额：新项首次入场前，连续两帧确认的历练页读数须等于上次核验后推算的余额。

    稳定判断与导航相同（training_run._same_view：列表等按钮坐标容许 4 像素内抖动，余额须逐帧相同），
    所以在导航认可该画面、发出点击之前就拦下冲突读数。

    不借用入口续战参数（expected_energy 会要求起点是原副本入口）。不符（期间另有消耗或恢复）或读不到时
    抛 TrainingSkip，队列按「未入场、非目标不可用」停止整个队列。balance 为 None（本轮尚无核验场次）时不检查。"""
    if balance is None:
        return sample
    last = [None]

    def checked(reward=False, *, leaving=False):
        view = sample(reward, leaving=leaving)
        if (not reward and not any(r.entered for r in receipt.rounds) and view.page in _PRE_ENTRY
                and training_run._same_view(last[0], view)):
            if view.energy_cap != receipt.energy_cap:
                raise TrainingSkip('精力上限前后不一致，已停止历练')
            if view.energy != balance:
                raise TrainingSkip(f'精力读数 {view.energy if view.energy is not None else "未读到"} '
                                   f'与上次核验后推算的 {balance} 不符（期间另有消耗或恢复），未继续')
        last[0] = view
        return view
    return checked


def run_queue(task, native, lease, journal, plan, report, *, prepare):
    """按运行前展示的计划 plan（estimate 的结果，含策略快照）逐项执行。

    只有上一项全部场次已核验并退出，或本项列表点击后读到明确的不可直达提示（TargetUnavailable）
    且已确认回到安全页面，才开始下一项；其余情况停止整个队列。"""
    if plan is None or plan.reason or plan.policy is None:
        raise TrainingSkip(plan.reason if plan is not None and plan.reason else '未取得队列计划，未执行')
    items, base = plan.items, plan.policy
    rate = base.cost

    def settings():
        try:
            same = read(task.config) == items and policy(task.config, items) == base
        except (QueueError, TrainingSkip):
            same = False
        if not same or cost(task) != rate:
            raise RuntimeError('历练队列、倍率、授权、预算或预留精力变化，本轮停止')

    try:  # 首次输入前：当前设置须与展示的计划一致
        settings()
    except RuntimeError:
        raise TrainingSkip('显示计划后队列、倍率、授权、预算或预留精力已变化，未执行；请重新运行') from None

    gateway = SimpleNamespace(journal=journal, expired=lambda: False)  # 返回自带 8 秒上限
    previous = None  # 上一项已完成时的 ItemResult；跳过或未执行时为 None
    cap = None
    balance = None   # 最近一场核验后的预计余额（入场前余额减本场费用）；跳过不改变
    skipped = None   # 刚确认不能直达并已安全返回的 (目标, 原因)；只给紧邻的同目标项沿用
    for index, entry in enumerate(report.items):
        item = entry.item
        task.info_set(PROGRESS, f'第 {index+1}/{len(items)} 项：{item.text()} {item.rounds} 场')
        task.info_set(TARGET, item.target)
        if journal.has_pending():
            report.stop = '有待核验的领取记录，队列停止'
            break
        if skipped and skipped[0] == item.target:
            # 同一目标刚确认不能直达且已安全返回：不再导航（腐化实验每次运行只能下翻一次列表），余额与预算不变。
            entry.status = 'skipped'
            entry.note = f'同上：{skipped[1]}'
            continue
        skipped = None
        left = base.budget - report.paid()*base.cost
        current = RunPolicy(base.cost, item.rounds, left, base.reserve)
        if not current.allows(0):
            report.stop = f'本轮预算剩余 {left}，不足一场 {base.cost}，第 {index+1} 项起未开始'
            break
        # 预计值只用来停止；继续时仍以下一场入场前的实际读数为准。
        if balance is not None and not current.keeps_reserve(balance):
            report.stop = (f'预计剩余精力 {balance}（未核实）扣除下一场 {base.cost} 后'
                           + (f'低于预留 {base.reserve}' if base.reserve else '不足') + f'，第 {index+1} 项起未开始')
            break
        same = previous is not None and previous.item.target == item.target
        expected = balance if same else None
        session = training_run.open_session(task, native, lease, target=item.target,
                                            settings=settings, navigable=True)
        entry.status = 'stopped'
        entry.receipt.energy_cap = cap
        # 同一副本接续由 run_rounds 的 expected_energy 在入口核对；换副本（含跳过之后）在列表或入场前核对。
        sample = session.sample if same else _carried(session.sample, balance, entry.receipt)
        try:
            if not same:
                # 换副本：一律回到历练列表，核对目标名称和直达按钮；上一副本入口提示按大世界识别，不再操作。
                try:
                    prepare(task, native, lease, journal, lambda: sample(leaving=True), session.guard)
                except TargetUnavailable as error:
                    # 导航途中出现的地图不是本项列表点击的结果：来源不明，停止，不当作本项不可用。
                    raise TrainingSkip(str(error)) from error
            message = training_run.run_rounds(
                current, task, native, lease, journal, sample, session.guard, target=item.target,
                receipt=entry.receipt, direct_only=True, turn_probe=session.turn_probe,
                measure_turn=session.measure_turn, expected_energy=expected)
        except TrainingSkip as error:
            entered = any(r.entered or r.submitted for r in entry.receipt.rounds)
            if same or entered or journal.has_pending():
                entry.note = str(error)
                report.stop = f'第 {index+1} 项{"已入场" if entered else "接续同一副本"}后停止：{error}'
                break
            if not isinstance(error, TargetUnavailable):
                # 只有「目标不能直达」可跳过；读数冲突、余额或预留不足、超时、模板缺失等停在原处，不再输入。
                entry.note = ('需从历练列表核对直达传送，未接管现场' if isinstance(error, NotFromList)
                              else str(error))
                report.stop = f'第 {index+1} 项未入场，队列停止：{entry.note}'
                break
            try:
                page = training_return.back(task, native, lease, gateway, item.target,
                                            keep_menu=True, settings=settings)
            except Exception as failure:
                entry.note = f'{error}；返回时{failure or type(failure).__name__}'
                report.stop = f'第 {index+1} 项：{entry.note}'
                raise
            if page not in ('world', 'menu'):
                entry.note = f'{error}；未确认回到安全页面'
                report.stop = f'第 {index+1} 项未入场，且未确认回到大世界或主菜单，队列停止'
                break
            entry.status = 'skipped'
            entry.note = f'{error}；已确认回到{"大世界" if page == "world" else "主菜单"}'
            skipped = (item.target, entry.note)
            previous = None
            continue
        except Exception as error:
            entry.note = str(error) or type(error).__name__
            report.stop = f'第 {index+1} 项：{entry.note}'
            raise
        if _done(entry, journal):
            entry.status = 'done'
            previous = entry
            last = entry.receipt.rounds[-1]
            balance, cap = last.energy_before - base.cost, last.energy_cap
            continue
        entry.note = str(message).splitlines()[-1] if message else '未确认本项结算'
        report.stop = f'第 {index+1} 项未打满：{entry.note}'
        break
    return report.text()
