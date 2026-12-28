"""一键日常的足迹设置、补法选择和总览建议。"""
from dataclasses import dataclass
import re

from src.daily import DONE as OBS_DONE, READY as OBS_READY, ROAM as OBS_ROAM, TODO as OBS_TODO, UNKNOWN as OBS_UNKNOWN
from src.daily_flow.daily_plan import TIERS

ENABLED_KEY = '足迹自动补满'
WOLF, HOTEL, IDLE, ENERGY = '补满可刷狼人', '补满可打旅馆', '补满可用空闲行程', '补满可用精力'
DEFAULTS = {ENABLED_KEY: False, WOLF: True, HOTEL: True, IDLE: False, ENERGY: False}
LABELS = {WOLF: '自动刷狼人', HOTEL: '希尔伯特旅馆', IDLE: '速清空闲行程', ENERGY: '自动历练'}
DESCRIPTIONS = {
    ENABLED_KEY: '日常都做完后再补，足迹达到 100 就停。',
    WOLF: '抓到一个就停，不领奖。',
    HOTEL: '完整打一次，不花精力开宝箱。',
    IDLE: '只速清一次，消耗 20 点空闲行程。',
    ENERGY: '按缺口历练，需选副本并允许精力领奖，不用药。',
}
NAMES = {
    WOLF: r'揭发并击败敌人([1-9][0-9]*)次',
    HOTEL: r'通关([1-9][0-9]*)次希尔伯特旅馆',
    IDLE: r'累计消耗([1-9][0-9]*)点空闲行程',
    ENERGY: r'累计消耗([1-9][0-9]*)点精力',
}
TARGET_POINTS = max(TIERS)


def enabled(config):
    return config.get('城中漫游/足迹') is True and config.get(ENABLED_KEY) is True


def allowed(config):
    return {key for key in LABELS if enabled(config) and config.get(key, DEFAULTS[key]) is True}


def preview(config):
    """开跑前按本服精力任务从零算上限。执行时只认当次画面的目标和进度。"""
    from src.daily_flow import consumption_plan as plan
    ways = allowed(config)
    energy = trip = 0
    if IDLE in ways and config.get(LABELS[IDLE]) is not True:
        trip = 20
    if ENERGY in ways and config.get('允许消耗精力领奖') is True:
        fee = 60 if config.get(plan.RATE_KEY) == plan.DOUBLE else 30
        budget = config.get(plan.BUDGET, 180)
        if type(budget) is int and 0 <= budget <= 480:
            energy = min((150+fee-1)//fee, budget//fee if budget else 1) * fee
    return energy, trip


def preview_text(config):
    energy, trip = preview(config)
    return f'足迹补满最多另用 {energy} 点精力、{trip} 点空闲行程'


@dataclass(frozen=True)
class Step:
    key: str
    missing: int
    points: int


def step(item):
    if item.state != OBS_TODO:
        return None
    value = re.fullmatch(r'([0-9]+)/([1-9][0-9]*) · 足迹 \+([1-9][0-9]{0,2})', item.value)
    if not value:
        return None
    current, goal, points = map(int, value.groups())
    for key, pattern in NAMES.items():
        match = re.fullmatch(pattern, item.name)
        if match and int(match[1]) == goal and current < goal:
            return Step(key, goal-current, points)


def choose(total, steps):
    """同类中优先一次补够且加分最少的。都不够时先抓狼人，花资源至少要过一档。"""
    gap = TARGET_POINTS - total
    free = [s for s in steps if s.key in (WOLF, HOTEL)]
    if free:
        enough = [s for s in free if s.points >= gap]
        if enough:
            return min(enough, key=lambda s: s.points)
        return next((s for s in free if s.key == WOLF), free[0])
    paid = [s for s in steps if any(total < level <= total+s.points for level in TIERS)]
    return min(paid, key=lambda s: (s.points < gap, s.points), default=None)


@dataclass(frozen=True)
class FootprintResultAdvice:
    status: str  # 'target_reached' | 'claim_ready' | 'gift_ready' | 'deficit_advice' | 'unconfirmed' | 'blocked_pending'
    confirmed: bool
    current_points: int | None
    deficit: int | None
    summary: str
    suggestions: tuple[str, ...] = ()
    note: str = ''


_TIER_NAME_RE = re.compile(r'^足迹\s*(20|40|60|80|100)\s*档$')
_TOTAL_VALUE_RE = re.compile(r'足迹合计\s*(\d{1,3})(?:\s*/\s*100)?')
_PLUS_POINTS_RE = re.compile(r'足迹\s*\+(\d{1,3})')
_DAILY_TOTAL_RE = re.compile(r'足迹\s*(\d+)')
_DAILY_TOTAL_END_RE = re.compile(r'(?:/\s*100\s*)?(?:点\s*)?(?:$|[，。；;、（）()]|,(?!\d)|足迹|距|还差|已达)')
_DAILY_GAP_RE = re.compile(r'还差\s*(\d{1,3})\s*足迹|距\s*100\s*档还差\s*(\d{1,3})')
_DAILY_GIFT_RE = re.compile(r'礼盒已领\s*(\d)/5')

_SWITCH_NOTE = '在一键日常的「城中漫游/足迹」下打开「足迹自动补满」，再选允许的补法。'


def _suggestion(name):
    for key, pattern in NAMES.items():
        if re.fullmatch(pattern, name):
            return f'{LABELS[key]}（打开「{key}」）'
    if '房产证券' in name or '城市地产' in name:
        return '优先免费项：城市地产'
    if '送出' in name and '礼物' in name:
        return '每日送礼（只用库存时关闭自动购买）'


def _advise_from_roam_items(observation, *, pending: bool) -> FootprintResultAdvice | None:
    items = tuple(getattr(observation, 'items', ()) or ())
    tier_items = []
    for item in items:
        m = _TIER_NAME_RE.fullmatch(str(getattr(item, 'name', '')).strip())
        if m and getattr(item, 'group', '') == '奖励':
            tier_items.append((int(m.group(1)), item))

    page = getattr(observation, 'page', '')
    if page != OBS_ROAM and not tier_items:
        return None

    if pending:
        return FootprintResultAdvice(
            status='blocked_pending',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='存在待核验记录，暂不提供足迹补做建议，不推测当前进度。',
            note='请先在游戏内核对并处理待核验记录。',
        )

    if not tier_items:
        note = '当前画面未读到足迹档位与合计数字。'
        obs_note = str(getattr(observation, 'note', '') or '')
        if '奖励档位未可靠读出' in obs_note:
            note = '漫游页奖励档位未可靠读出。'
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='未读到足迹档位与总数，无法确认当前足迹，不推测进度。',
            note=note,
        )

    levels = [lvl for lvl, _ in tier_items]
    if len(set(levels)) != len(levels):
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='足迹档位读数存在重复冲突，无法确认当前足迹，不推测进度。',
            note='请以清晰完整的城中漫游画面为准。',
        )

    totals_seen = set()
    unknown_tiers = []
    ready_gifts = set()
    done_gifts = set()
    for lvl, item in tier_items:
        val_m = _TOTAL_VALUE_RE.fullmatch(str(getattr(item, 'value', '')).strip())
        if not val_m:
            return FootprintResultAdvice(
                status='unconfirmed',
                confirmed=False,
                current_points=None,
                deficit=None,
                summary='足迹总数未读清（显示为 ? 或缺失），无法确认当前足迹，不推测进度。',
                note='请等待数字稳定或核对完整漫游画面。',
            )
        totals_seen.add(int(val_m.group(1)))
        state = getattr(item, 'state', OBS_UNKNOWN)
        if state == OBS_READY:
            ready_gifts.add(lvl)
        elif state == OBS_DONE:
            done_gifts.add(lvl)
        elif state != OBS_TODO:
            unknown_tiers.append(lvl)

    if len(totals_seen) != 1:
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='不同档位读出的足迹总数不一致，无法确认当前足迹，不推测进度。',
            note='请重新查看清晰稳定的漫游画面。',
        )

    missing_levels = sorted(set(TIERS) - set(levels))
    if missing_levels:
        miss_text = '、'.join(str(x) for x in missing_levels)
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary=f'仅读到部分足迹档位（缺少 {miss_text} 档），无法完整确认当前进度，不推测进度。',
            note='需读全 20/40/60/80/100 五个档位后再核算缺口与礼盒状态。',
        )

    if unknown_tiers:
        unk_text = '、'.join(str(x) for x in sorted(unknown_tiers))
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary=f'足迹礼盒状态未确认（{unk_text} 档未读清），无法确认当前进度，不推测进度。',
            note='请核对礼盒亮度与勾选标记后再决定下一步。',
        )

    total = next(iter(totals_seen))
    if (ready_gifts | done_gifts) != {t for t in TIERS if t <= total}:
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='足迹总数与礼盒档位状态存在矛盾，无法确认当前进度，不推测进度。',
            note='请以游戏内最新稳定画面为准。',
        )

    deficit = max(0, TARGET_POINTS - total)
    task_items = [item for item in items if getattr(item, 'group', '') == '任务']
    ready_tasks = [item for item in task_items if getattr(item, 'state', '') == OBS_READY]
    todo_tasks = [item for item in task_items if getattr(item, 'state', '') == OBS_TODO]

    if ready_tasks:
        gain = 0
        for item in ready_tasks:
            pm = _PLUS_POINTS_RE.search(str(getattr(item, 'value', '')))
            if pm:
                gain += int(pm.group(1))
        gain_text = f'（当前可见合计约 +{gain} 足迹）' if gain else ''
        return FootprintResultAdvice(
            status='claim_ready',
            confirmed=True,
            current_points=total,
            deficit=deficit,
            summary=f'当前足迹 {total}/{TARGET_POINTS}（还差 {deficit}），发现 {len(ready_tasks)} 项已完成任务待领取{gain_text}。',
            suggestions=('优先领取已完成任务，领完后以新画面重新核算缺口。',),
            note=_SWITCH_NOTE,
        )

    if ready_gifts:
        tiers_text = '、'.join(f'{t} 档' for t in sorted(ready_gifts, reverse=True))
        return FootprintResultAdvice(
            status='gift_ready',
            confirmed=True,
            current_points=total,
            deficit=deficit,
            summary=f'当前足迹 {total}/{TARGET_POINTS}（还差 {deficit}），已有可领足迹礼盒：{tiers_text}。',
            suggestions=(f'优先领取已亮起礼盒（{tiers_text}）。',),
            note=_SWITCH_NOTE,
        )

    if deficit == 0:
        return FootprintResultAdvice(
            status='target_reached',
            confirmed=True,
            current_points=total,
            deficit=0,
            summary=f'当前足迹已达 {total}/{TARGET_POINTS}，礼盒已领 {len(done_gifts)}/5，无需额外补做。',
            note='已达 100 档，不安排额外补足任务。',
        )

    suggestions = tuple(text for item in todo_tasks if (text := _suggestion(item.name)))
    return FootprintResultAdvice(
        'deficit_advice', True, total, deficit,
        f'当前足迹 {total}/{TARGET_POINTS}，还差 {deficit} 足迹（礼盒已领 {len(done_gifts)}/5）。',
        suggestions, _SWITCH_NOTE)


def _daily_total(evidence: str) -> int | None:
    """先取完整数字再看后缀，避免「足迹 100 档」回退成「足迹 10」。"""
    totals = set()
    for match in _DAILY_TOTAL_RE.finditer(evidence):
        tail = evidence[match.end():].lstrip()
        # DailyReport 将换行合并为分号，数字和「档」也可能分行。
        if tail.startswith(('档', '；档')):
            continue
        # 实际足迹可超过 100，沿用读数器的一至三位限制，异常或截断的数字不取前缀。
        if len(match[1]) > 3 or not _DAILY_TOTAL_END_RE.match(tail):
            return None
        totals.add(int(match[1]))
    return next(iter(totals)) if len(totals) == 1 else None


def _advise_from_daily_result(observation, *, pending: bool) -> FootprintResultAdvice:
    items = tuple(getattr(observation, 'items', ()) or ())
    if any(getattr(row, 'group', '') == '记录' and getattr(row, 'value', '') == 'uncertain' for row in items):
        return FootprintResultAdvice(
            status='blocked_pending',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='上轮操作尚未核验，本轮未开始，无法确认当前足迹，不推测进度。',
            note='请先在游戏内核对并归档待核验记录后再查看足迹进度。',
        )

    roam_row = next((row for row in items if getattr(row, 'name', '') == '城中漫游/足迹'), None)
    if roam_row is None or getattr(roam_row, 'value', '') in (
        'not_authorized', 'pending', 'skipped_pending', 'not_implemented'
    ):
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='本轮未执行漫游检查（未启用或未开始），无法确认当前足迹，不推测进度。',
            note=_SWITCH_NOTE,
        )

    roam_status = str(getattr(roam_row, 'value', ''))
    if pending or roam_status == 'uncertain':
        return FootprintResultAdvice(
            status='blocked_pending',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='存在待核验记录，无法确认当前足迹，请先核对后再决定是否补做。',
            note='待核验状态解除前不推测进度，也不执行任何补做或消费。',
        )

    evidence = str(getattr(roam_row, 'evidence', '') or '')
    if roam_status in ('failed', 'unconfirmed', 'not_returned'):
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='本轮漫游检查未完成，无法确认当前足迹，不推测进度。',
            note='请重新查看城中漫游画面后再核算缺口。',
        )

    total = _daily_total(evidence)
    if total is None:
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='本轮漫游结果未包含唯一明确的足迹读数，无法确认当前足迹，不推测进度。',
            note='仅在读出明确足迹数字时才计算缺口。',
        )

    deficit = max(0, TARGET_POINTS - total)
    gap_matches = [int(m.group(1) or m.group(2)) for m in _DAILY_GAP_RE.finditer(evidence)]
    if gap_matches and any(g != deficit for g in gap_matches):
        return FootprintResultAdvice(
            status='unconfirmed',
            confirmed=False,
            current_points=None,
            deficit=None,
            summary='本轮漫游足迹读数与缺口说明不一致，无法确认当前进度，不推测进度。',
            note='请重新核对游戏内城中漫游页。',
        )

    gift_match = _DAILY_GIFT_RE.search(evidence)
    gifts_done = int(gift_match.group(1)) if gift_match else None

    if deficit == 0:
        if gifts_done is not None and gifts_done < len(TIERS):
            return FootprintResultAdvice(
                status='gift_ready',
                confirmed=True,
                current_points=total,
                deficit=0,
                summary=f'当前足迹已达 {total}/{TARGET_POINTS}，礼盒已领 {gifts_done}/5，请先核对并领取剩余礼盒。',
                note='足迹已满 100，无需额外补做任务。',
            )
        gift_text = f'，礼盒已领 {gifts_done}/5' if gifts_done is not None else ''
        return FootprintResultAdvice(
            status='target_reached',
            confirmed=True,
            current_points=total,
            deficit=0,
            summary=f'当前足迹已达 {total}/{TARGET_POINTS}{gift_text}，无需额外补做。',
            note='已达 100 档，不安排额外补足任务。',
        )

    done = {item.name for item in items if item.value in ('completed', 'skipped_no_work')}
    suggestions = [f'{label}（打开「{key}」）' for key, label in LABELS.items() if label not in done]
    suggestions.extend(name for name in ('每日送礼', '城市地产') if name not in done)
    return FootprintResultAdvice('deficit_advice', True, total, deficit,
                                 f'当前足迹 {total}/{TARGET_POINTS}，还差 {deficit} 足迹。',
                                 tuple(suggestions), _SWITCH_NOTE)


def advise_from_observation(observation, *, pending: bool = False) -> FootprintResultAdvice | None:
    """从现有只读结果（一键日常结果或城中漫游/一轮日常总览）派生只读足迹缺口建议。"""
    if observation is None:
        return None
    page = getattr(observation, 'page', '')
    if page == '一键日常':
        return _advise_from_daily_result(observation, pending=pending)
    if page in (OBS_ROAM, '一轮日常'):
        return _advise_from_roam_items(observation, pending=pending)
    return None
