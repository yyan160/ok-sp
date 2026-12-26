"""离线路线录制器、编辑会话状态机与合成定位序列（#388）。

直接消费 #188 的定位结果（locate.Fix / Tracker），不自行开发导航器，不发送任何游戏输入。
定位丢失、画面冻结、楼层不明、加载或长距离跳变时暂停采样并阻断跨缺口连线，绝不把缺失轨迹直接连成可走路线。
"""
from dataclasses import dataclass, replace
from math import atan2, degrees, hypot, isfinite
from typing import Iterable

from src.daily_flow.modules.exploration.route import (
    DEFAULT_CONNECT_TOLERANCE_PX,
    DEFAULT_COORD_VERSION,
    DEFAULT_MAX_STEP_PX,
    GROUND_FLOOR,
    MapResourceRef,
    Route,
    RouteDiagnostic,
    RouteError,
    RouteLink,
    RoutePoint,
    RouteSegment,
    RouteStop,
    RouteStore,
    append_segment,
    check_continuity,
    diagnose_route,
    is_traversable,
    point_distance,
    remove_stop,
    replace_segment,
    upsert_stop,
)

PAUSE_REASONS = {
    'loading': '画面加载中，暂停采样',
    'floor': '楼层不明或非地面层，暂停采样',
    'frozen': '定位画面冻结或时间戳停滞，暂停采样',
    'stale': '重复或过期画面，跳过采样',
    'invalid': '定位数据无效，暂停采样',
    'gap': '定位间隔过长，暂停采样',
    'confirming': '等待连续新帧核实，暂不采样',
    'flat': '黑屏或无纹理画面，暂停采样',
    'no_match': '与地图对不上（菜单、遮挡或界外），暂停采样',
    'covered': '小地图局部被遮挡，暂停采样',
    'ambiguous': '相似街区无法区分，暂停采样',
    'edge': '贴近地图边缘无法核对，暂停采样',
    'jump': '位置突变，禁止直接连线',
    'external': '定位已重置，等待重新确认',
    'localization_gap': '定位失效期间存在位移缺口，不可直接连成可走路线',
    'epoch_changed': '重定位轮次切换且偏离原位置，不可直接连线',
}


@dataclass(frozen=True)
class SyntheticFix:
    """与 locate.Fix 字段完全对齐的轻量定位结果，便于无 OpenCV 环境离线构造合成序列。"""
    confirmed: bool
    reason: str
    stamp: float | None
    epoch: int
    position: tuple[float, float] | None = None
    map_rotation: float | None = None
    camera_heading: float | None = None
    character_heading: float | None = None
    confidence: float = 0.0
    candidate: tuple[float, float] | None = None


@dataclass(frozen=True)
class GapEvent:
    """定位失效或跳变导致无法续连的缺口记录。"""
    from_point: tuple[float, float]
    to_point: tuple[float, float]
    gap_px: float
    reason: str
    stamp: float | None = None


@dataclass(frozen=True)
class RecordStep:
    """喂入一帧定位后的采样结果。"""
    status: str  # 'sampled' | 'skipped_close' | 'paused' | 'gap_blocked'
    reason: str
    point: RoutePoint | None = None
    gap: GapEvent | None = None


@dataclass(frozen=True)
class PreviewFrame:
    """离线预览的单个展示节点。broken=True 表示此处存在断口，不可视为可走轨迹。"""
    index: int
    segment_id: str | None
    point_index: int | None
    u: float
    v: float
    heading: float | None
    label: str
    broken: bool = False
    gap_px: float = 0.0
    stop_names: tuple[str, ...] = ()


def _heading_from_fix(fix) -> float | None:
    for attr in ('character_heading', 'camera_heading', 'map_rotation'):
        value = getattr(fix, attr, None)
        if value is not None and not isinstance(value, bool) and isinstance(value, (int, float)) and isfinite(value):
            return float(value) % 360.0
    return None


def _heading_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    """地图正上方（-v）为 0 度、顺时针增加的方向角，对齐 geo.py。"""
    dx, dy = b[0] - a[0], b[1] - a[1]
    return (degrees(atan2(dx, -dy))) % 360.0


class SegmentRecorder:
    """单段离线轨迹录制器。只读定位流，不发送任何输入，严禁把缺口直接连成可走路线。"""

    def __init__(
        self,
        segment_id: str,
        *,
        name: str = '',
        min_sample_step_px: float = 3.0,
        max_step_px: float = DEFAULT_MAX_STEP_PX,
        connect_tolerance_px: float = DEFAULT_CONNECT_TOLERANCE_PX,
        max_gap_seconds: float = 1.5,
        freeze_repeat_limit: int = 3,
        grid=None,
    ):
        self.segment_id = segment_id
        self.name = name
        self.min_sample_step_px = float(min_sample_step_px)
        self.max_step_px = float(max_step_px)
        self.connect_tolerance_px = float(connect_tolerance_px)
        self.max_gap_seconds = float(max_gap_seconds)
        self.freeze_repeat_limit = max(2, int(freeze_repeat_limit))
        self.grid = grid

        self.points: list[RoutePoint] = []
        self.gap_events: list[GapEvent] = []
        self.paused: bool = False
        self.paused_reason: str = ''
        self.interrupted: bool = False
        self.interrupt_reason: str = ''
        self.recorded_from_epoch: int | None = None
        self.paused_frames: int = 0

        self._had_pause: bool = False
        self._pause_cause: str = ''
        self._last_stamp: float | None = None
        self._stale_streak: int = 0

    def _pause(self, reason: str) -> RecordStep:
        self.paused = True
        self.paused_reason = reason
        self._had_pause = True
        if not self._pause_cause or reason not in ('stale', 'confirming'):
            self._pause_cause = reason
        self.paused_frames += 1
        return RecordStep('paused', reason)

    def _block_gap(self, last: RoutePoint, pos: tuple[float, float], gap_px: float, reason: str,
                   stamp: float | None) -> RecordStep:
        self.interrupted = True
        self.interrupt_reason = reason
        self.paused = True
        self.paused_reason = reason
        event = GapEvent(last.xy, pos, round(gap_px, 3), reason, stamp)
        self.gap_events.append(event)
        return RecordStep('gap_blocked', reason, gap=event)

    def _make_point(self, fix, u: float, v: float) -> RoutePoint:
        world_pos = self.grid.map_to_world(u, v) if self.grid is not None else None
        raw_conf = getattr(fix, 'confidence', 1.0)
        conf = float(raw_conf) if (isinstance(raw_conf, (int, float)) and not isinstance(raw_conf, bool)
                                   and isfinite(raw_conf)) else 0.0
        conf = max(0.0, min(1.0, conf))
        epoch = getattr(fix, 'epoch', 0)
        epoch = epoch if (isinstance(epoch, int) and not isinstance(epoch, bool) and epoch >= 0) else 0
        stamp = getattr(fix, 'stamp', None)
        stamp = float(stamp) if (isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                                 and isfinite(stamp) and stamp >= 0) else None
        return RoutePoint(
            u=u,
            v=v,
            heading=_heading_from_fix(fix),
            stamp=stamp,
            confidence=conf,
            epoch=epoch,
            world_pos=world_pos,
        )

    def feed(self, fix, *, floor: str | None = GROUND_FLOOR, loading: bool = False, frozen: bool = False) -> RecordStep:
        """处理一帧定位结果。定位无效或出现跨缺口位移时绝不直接连线。"""
        if self.interrupted:
            self.paused_frames += 1
            return RecordStep('gap_blocked', self.interrupt_reason)
        if loading:
            self._stale_streak = 0
            return self._pause('loading')
        if floor != GROUND_FLOOR:
            self._stale_streak = 0
            return self._pause('floor')
        if frozen:
            self._stale_streak += 1
            return self._pause('frozen')
        if fix is None:
            self._stale_streak = 0
            return self._pause('invalid')

        confirmed = bool(getattr(fix, 'confirmed', False))
        reason = str(getattr(fix, 'reason', '') or ('ok' if confirmed else 'invalid'))
        pos = getattr(fix, 'position', None)
        if not confirmed or pos is None:
            if reason == 'stale':
                self._stale_streak += 1
                return self._pause('frozen' if self._stale_streak >= self.freeze_repeat_limit else 'stale')
            self._stale_streak = 0
            return self._pause(reason)

        if not (isinstance(pos, (tuple, list)) and len(pos) == 2):
            return self._pause('invalid')
        u_raw, v_raw = pos
        if (isinstance(u_raw, bool) or isinstance(v_raw, bool)
                or not isinstance(u_raw, (int, float)) or not isinstance(v_raw, (int, float))
                or not (isfinite(u_raw) and isfinite(v_raw))):
            return self._pause('invalid')
        u, v = float(u_raw), float(v_raw)

        stamp = getattr(fix, 'stamp', None)
        if stamp is not None:
            if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not isfinite(stamp) or stamp < 0:
                return self._pause('invalid')
            stamp = float(stamp)
            if self._last_stamp is not None and stamp <= self._last_stamp:
                self._stale_streak += 1
                return self._pause('frozen' if self._stale_streak >= self.freeze_repeat_limit else 'stale')

        self._stale_streak = 0
        point = self._make_point(fix, u, v)

        if not self.points:
            self.points.append(point)
            self.recorded_from_epoch = point.epoch
            self._last_stamp = stamp
            self.paused = False
            self.paused_reason = ''
            self._had_pause = False
            self._pause_cause = ''
            return RecordStep('sampled', 'ok', point=point)

        last = self.points[-1]
        dist = point_distance(last, point)
        time_gap = (
            stamp is not None
            and self._last_stamp is not None
            and (stamp - self._last_stamp) > self.max_gap_seconds
        )
        epoch_changed = point.epoch != last.epoch

        if dist > self.max_step_px:
            cause = self._pause_cause if self._had_pause and self._pause_cause else 'jump'
            return self._block_gap(last, (u, v), dist, cause, stamp)

        if (self._had_pause or epoch_changed or time_gap) and dist > self.connect_tolerance_px:
            if self._had_pause and self._pause_cause:
                cause = self._pause_cause
            elif time_gap:
                cause = 'gap'
            else:
                cause = 'epoch_changed'
            return self._block_gap(last, (u, v), dist, cause, stamp)

        self._last_stamp = stamp
        self.paused = False
        self.paused_reason = ''
        self._had_pause = False
        self._pause_cause = ''

        if dist < self.min_sample_step_px:
            return RecordStep('skipped_close', 'ok')

        self.points.append(point)
        return RecordStep('sampled', 'ok', point=point)

    def build(self) -> RouteSegment:
        return RouteSegment(
            segment_id=self.segment_id,
            points=tuple(self.points),
            name=self.name,
            interrupted=self.interrupted,
            interrupt_reason=self.interrupt_reason,
            recorded_from_epoch=self.recorded_from_epoch,
        )


class RouteEditorSession:
    """离线路线编辑器会话状态机，供单测与界面共用。"""

    def __init__(
        self,
        store: RouteStore | None = None,
        *,
        expected_coord_version: str | None = None,
        expected_resource_id: str | None = None,
        expected_region_id: str | None = None,
        expected_units_per_px: float | None = None,
    ):
        self.store = store or RouteStore()
        self.expected_coord_version = expected_coord_version
        self.expected_resource_id = expected_resource_id
        self.expected_region_id = expected_region_id
        self.expected_units_per_px = expected_units_per_px

        self.route: Route | None = None
        self.saved_route: Route | None = None
        self.current_file: str | None = None
        self.mode: str = 'idle'  # 'idle' | 'recording_next' | 'rerecording_segment' | 'previewing'
        self.rerecord_index: int | None = None
        self.active_recorder: SegmentRecorder | None = None
        self.preview_index: int = 0
        self.last_status: str = '就绪（离线合成模式）'

        self._snapshot: Route | None = None
        self._next_seg_seq: int = 1
        self._next_stop_seq: int = 1

    @staticmethod
    def capabilities() -> dict:
        """显式声明前置能力边界：首版仅开放离线编辑与合成回放，不发送输入，不开放实时录制和试走。"""
        return {
            'offline_edit': True,
            'offline_preview': True,
            'synthetic_record': True,
            'live_record': False,
            'single_segment_trial': False,
            'sends_game_input': False,
            'reason': '实时定位校准（#188）与单区跟线（#190）尚未接通，当前仅开放离线编辑与合成定位回放',
        }

    @property
    def dirty(self) -> bool:
        return self.route != self.saved_route

    @property
    def recording(self) -> bool:
        return self.mode in ('recording_next', 'rerecording_segment')

    def _sync_counters(self, route: Route):
        self._next_seg_seq = len(route.segments) + 1
        self._next_stop_seq = len(route.stops) + 1

    def _fresh_segment_id(self) -> str:
        existing = {s.segment_id for s in self.route.segments} if self.route else set()
        while f'seg_{self._next_seg_seq}' in existing:
            self._next_seg_seq += 1
        seg_id = f'seg_{self._next_seg_seq}'
        self._next_seg_seq += 1
        return seg_id

    def _fresh_stop_id(self) -> str:
        existing = {s.stop_id for s in self.route.stops} if self.route else set()
        while f'stop_{self._next_stop_seq}' in existing:
            self._next_stop_seq += 1
        stop_id = f'stop_{self._next_stop_seq}'
        self._next_stop_seq += 1
        return stop_id

    def _ensure_route(self) -> Route:
        if self.route is None:
            raise RouteError('invalid', '请先新建或打开一条路线')
        return self.route

    def new_route(
        self,
        name: str,
        resource: MapResourceRef,
        start: RoutePoint,
        *,
        route_id: str = 'route_1',
        note: str = '',
        connect_tolerance_px: float = DEFAULT_CONNECT_TOLERANCE_PX,
        max_step_px: float = DEFAULT_MAX_STEP_PX,
    ) -> Route:
        if self.recording:
            self.cancel()
        route = Route(
            name=name,
            resource=resource,
            start=start,
            segments=(),
            stops=(),
            route_id=route_id,
            connect_tolerance_px=connect_tolerance_px,
            max_step_px=max_step_px,
            note=note,
        )
        self.route = route
        self.saved_route = None
        self.current_file = None
        self.mode = 'idle'
        self.preview_index = 0
        self._snapshot = None
        self._sync_counters(route)
        self.last_status = f'已新建路线「{route.name}」'
        return route

    def begin_record_next(
        self,
        *,
        segment_id: str | None = None,
        name: str = '',
        min_sample_step_px: float = 3.0,
        grid=None,
    ) -> SegmentRecorder:
        route = self._ensure_route()
        if self.recording:
            raise RouteError('invalid', '当前已在录制中，请先结束或取消本次录制')
        seg_id = segment_id or self._fresh_segment_id()
        seg_name = name or f'第 {len(route.segments) + 1} 段'
        self._snapshot = route
        self.mode = 'recording_next'
        self.rerecord_index = None
        self.active_recorder = SegmentRecorder(
            seg_id,
            name=seg_name,
            min_sample_step_px=min_sample_step_px,
            max_step_px=route.max_step_px,
            connect_tolerance_px=route.connect_tolerance_px,
            grid=grid,
        )
        self.last_status = f'开始录制下一段：{seg_name}'
        return self.active_recorder

    def begin_rerecord_segment(
        self,
        index: int,
        *,
        name: str | None = None,
        min_sample_step_px: float = 3.0,
        grid=None,
    ) -> SegmentRecorder:
        route = self._ensure_route()
        if self.recording:
            raise RouteError('invalid', '当前已在录制中，请先结束或取消本次录制')
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(route.segments):
            raise RouteError('invalid', f'轨迹段序号越界：{index}')
        old = route.segments[index]
        self._snapshot = route
        self.mode = 'rerecording_segment'
        self.rerecord_index = index
        self.active_recorder = SegmentRecorder(
            old.segment_id,
            name=old.name if name is None else name,
            min_sample_step_px=min_sample_step_px,
            max_step_px=route.max_step_px,
            connect_tolerance_px=route.connect_tolerance_px,
            grid=grid,
        )
        self.last_status = f'开始重录第 {index + 1} 段：{old.name or old.segment_id}'
        return self.active_recorder

    def feed_fix(
        self,
        fix,
        *,
        floor: str | None = GROUND_FLOOR,
        loading: bool = False,
        frozen: bool = False,
    ) -> RecordStep:
        if not self.recording or self.active_recorder is None:
            raise RouteError('invalid', '当前未处于录制状态')
        step = self.active_recorder.feed(fix, floor=floor, loading=loading, frozen=frozen)
        if step.status == 'paused':
            self.last_status = PAUSE_REASONS.get(step.reason, f'定位暂停：{step.reason}')
        elif step.status == 'gap_blocked':
            self.last_status = PAUSE_REASONS.get(step.reason, f'检测到不可跨越缺口：{step.reason}')
        elif step.status == 'sampled':
            self.last_status = f'录制中：已采 {len(self.active_recorder.points)} 点'
        return step

    def feed_fixes(self, items: Iterable) -> list[RecordStep]:
        """批量喂入合成定位序列。每项可以是 Fix，或 (Fix, kwargs) 二元组。"""
        results = []
        for item in items:
            if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], dict):
                results.append(self.feed_fix(item[0], **item[1]))
            else:
                results.append(self.feed_fix(item))
        return results

    def finish_record(self) -> tuple[RouteSegment, tuple[RouteLink, ...], tuple[RouteDiagnostic, ...]]:
        route = self._ensure_route()
        if not self.recording or self.active_recorder is None:
            raise RouteError('invalid', '当前没有正在进行的录制')
        segment = self.active_recorder.build()
        if not segment.points:
            raise RouteError('invalid', '本次录制未采到任何有效定位点，请继续采样或点击取消')
        if self.mode == 'recording_next':
            updated, links, _ = append_segment(route, segment)
        else:
            updated, links, _ = replace_segment(route, self.rerecord_index, segment)
        self.route = updated
        self.mode = 'idle'
        self.rerecord_index = None
        self.active_recorder = None
        self._snapshot = None
        diags = self.diagnostics()
        if segment.interrupted:
            self.last_status = f'已保留中断轨迹段 {segment.name or segment.segment_id}（需重录补齐缺口）'
        elif any(d.severity == 'error' for d in diags):
            self.last_status = f'已更新 {segment.name or segment.segment_id}，检测到断段或兼容问题'
        else:
            self.last_status = f'已完成 {segment.name or segment.segment_id}（{len(segment.points)} 点）'
        return segment, links, diags

    def cancel(self) -> Route | None:
        """取消当前录制或未保存改动，不破坏原路线。"""
        if self.recording:
            self.route = self._snapshot
            self._snapshot = None
            self.active_recorder = None
            self.rerecord_index = None
            self.mode = 'idle'
            self.last_status = '已取消录制，原路线未受影响'
            return self.route
        if self.mode == 'previewing':
            self.mode = 'idle'
            self.preview_index = 0
            self.last_status = '已退出预览'
            return self.route
        if self.saved_route is not None:
            self.route = self.saved_route
            self._sync_counters(self.saved_route)
            self.last_status = '已取消未保存的编辑，恢复上次保存状态'
        return self.route

    def add_stop(
        self,
        name: str,
        action: str,
        u: float,
        v: float,
        *,
        stop_id: str | None = None,
        segment_id: str | None = None,
        point_index: int | None = None,
        heading: float | None = None,
        note: str = '',
    ) -> RouteStop:
        route = self._ensure_route()
        stop = RouteStop(
            stop_id=stop_id or self._fresh_stop_id(),
            name=name,
            action=action,
            u=u,
            v=v,
            segment_id=segment_id,
            point_index=point_index,
            heading=heading,
            note=note,
        )
        self.route = upsert_stop(route, stop)
        self.last_status = f'已添加停靠点「{stop.name}」'
        return stop

    def update_stop(self, stop_id: str, **changes) -> RouteStop:
        route = self._ensure_route()
        existing = next((s for s in route.stops if s.stop_id == stop_id), None)
        if existing is None:
            raise RouteError('invalid', f'找不到停靠点：{stop_id}')
        updated = replace(existing, **changes)
        self.route = upsert_stop(route, updated)
        self.last_status = f'已更新停靠点「{updated.name}」'
        return updated

    def delete_stop(self, stop_id: str) -> None:
        route = self._ensure_route()
        self.route = remove_stop(route, stop_id)
        self.last_status = f'已删除停靠点 {stop_id}'

    def links(self) -> tuple[RouteLink, ...]:
        if self.route is None:
            return ()
        return check_continuity(self.route)

    def diagnostics(self) -> tuple[RouteDiagnostic, ...]:
        if self.route is None:
            return ()
        return diagnose_route(
            self.route,
            expected_coord_version=self.expected_coord_version,
            expected_resource_id=self.expected_resource_id,
            expected_region_id=self.expected_region_id,
            expected_units_per_px=self.expected_units_per_px,
        )

    def traversable(self) -> bool:
        if self.route is None:
            return False
        return is_traversable(
            self.route,
            expected_coord_version=self.expected_coord_version,
            expected_resource_id=self.expected_resource_id,
            expected_region_id=self.expected_region_id,
            expected_units_per_px=self.expected_units_per_px,
        )

    def preview_frames(self) -> tuple[PreviewFrame, ...]:
        """生成离线预览帧序列。断口显式标记 broken=True，绝不补全直线点。"""
        route = self._ensure_route()
        links = check_continuity(route)
        broken_start = next((lk for lk in links if lk.kind == 'start_to_segment' and not lk.connected), None)
        broken_between = {
            (lk.from_segment_id, lk.to_segment_id): lk
            for lk in links
            if lk.kind == 'segment_to_segment' and not lk.connected
        }
        broken_internal = {
            (lk.from_segment_id, lk.point_index): lk
            for lk in links
            if lk.kind == 'internal_gap' and not lk.connected
        }
        stops_by_point: dict[tuple[str, int], list[str]] = {}
        for stop in route.stops:
            if stop.segment_id is not None and stop.point_index is not None:
                stops_by_point.setdefault((stop.segment_id, stop.point_index), []).append(stop.name)

        frames: list[PreviewFrame] = [
            PreviewFrame(0, None, None, route.start.u, route.start.v, route.start.heading, '起点')
        ]
        if broken_start is not None:
            frames.append(PreviewFrame(
                len(frames), broken_start.to_segment_id, None,
                route.start.u, route.start.v, None,
                f'起点断开（{broken_start.gap_px:.1f} px）',
                broken=True, gap_px=broken_start.gap_px,
            ))

        for seg_idx, seg in enumerate(route.segments):
            if seg_idx > 0:
                prev_seg = route.segments[seg_idx - 1]
                link = broken_between.get((prev_seg.segment_id, seg.segment_id))
                if link is not None:
                    frames.append(PreviewFrame(
                        len(frames), seg.segment_id, None,
                        link.from_point[0], link.from_point[1], None,
                        f'路段断开：{prev_seg.name or prev_seg.segment_id} → {seg.name or seg.segment_id}（{link.gap_px:.1f} px）',
                        broken=True, gap_px=link.gap_px,
                    ))
            for pt_idx, pt in enumerate(seg.points):
                if pt_idx > 0:
                    gap = broken_internal.get((seg.segment_id, pt_idx - 1))
                    if gap is not None:
                        frames.append(PreviewFrame(
                            len(frames), seg.segment_id, pt_idx,
                            pt.u, pt.v, pt.heading,
                            f'段内缺口：{seg.name or seg.segment_id}（{gap.gap_px:.1f} px）',
                            broken=True, gap_px=gap.gap_px,
                        ))
                stop_names = tuple(stops_by_point.get((seg.segment_id, pt_idx), ()))
                tag = f'{seg.name or seg.segment_id} #{pt_idx + 1}'
                if stop_names:
                    tag += f' · 停靠：{"、".join(stop_names)}'
                frames.append(PreviewFrame(
                    len(frames), seg.segment_id, pt_idx,
                    pt.u, pt.v, pt.heading, tag, stop_names=stop_names,
                ))
        return tuple(frames)

    def start_preview(self) -> tuple[PreviewFrame, ...]:
        if self.recording:
            raise RouteError('invalid', '录制中无法预览，请先结束或取消录制')
        frames = self.preview_frames()
        self.mode = 'previewing'
        self.preview_index = 0
        self.last_status = f'预览中：1 / {len(frames)}（{frames[0].label}）'
        return frames

    def step_preview(self, delta: int = 1) -> PreviewFrame:
        frames = self.preview_frames()
        if self.mode != 'previewing':
            self.mode = 'previewing'
            self.preview_index = 0
        else:
            self.preview_index = max(0, min(len(frames) - 1, self.preview_index + delta))
        frame = frames[self.preview_index]
        self.last_status = f'预览中：{self.preview_index + 1} / {len(frames)}（{frame.label}）'
        return frame

    def stop_preview(self) -> None:
        if self.mode == 'previewing':
            self.mode = 'idle'
            self.preview_index = 0
            self.last_status = '已停止预览'

    def save(self, filename: str | None = None) -> str:
        route = self._ensure_route()
        if self.recording:
            raise RouteError('invalid', '请先结束或取消当前录制后再保存')
        target = filename or self.current_file or route.route_id
        saved_name = self.store.save(route, target, overwrite=True)
        self.current_file = saved_name
        self.saved_route = route
        self.last_status = f'已保存路线：{saved_name}'
        return saved_name

    def save_as(self, filename: str) -> str:
        route = self._ensure_route()
        if self.recording:
            raise RouteError('invalid', '请先结束或取消当前录制后再另存')
        saved_name = self.store.save_as(route, filename)
        self.current_file = saved_name
        self.saved_route = route
        self.last_status = f'已另存为：{saved_name}'
        return saved_name

    def open_route(self, filename: str) -> Route:
        if self.recording:
            self.cancel()
        loaded = self.store.load(filename)
        self.route = loaded
        self.saved_route = loaded
        self.current_file = filename if filename.lower().endswith('.json') else f'{filename}.json'
        self.mode = 'idle'
        self.preview_index = 0
        self._snapshot = None
        self._sync_counters(loaded)
        diags = self.diagnostics()
        if any(d.severity == 'error' for d in diags):
            self.last_status = f'已打开路线「{loaded.name}」（存在 {sum(d.severity == "error" for d in diags)} 项警告/错误，不可试走）'
        else:
            self.last_status = f'已打开路线「{loaded.name}」（{len(loaded.segments)} 段）'
        return loaded

    def reopen(self) -> Route:
        if not self.current_file:
            raise RouteError('missing', '当前路线尚未保存，无法重新打开')
        return self.open_route(self.current_file)


def interpolate_fixes(
    waypoints: Iterable[tuple[float, float]],
    *,
    step_px: float = 8.0,
    start_stamp: float = 1.0,
    dt: float = 0.25,
    epoch: int = 1,
    confidence: float = 0.92,
) -> tuple[SyntheticFix, ...]:
    """按给定折线控制点生成连续的合成已确认定位序列（对齐 geo.py 坐标与方向角）。"""
    pts = list(waypoints)
    if not pts:
        return ()
    sampled: list[tuple[float, float]] = [pts[0]]
    for a, b in zip(pts, pts[1:]):
        dist = hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, int(dist / step_px))
        for i in range(1, steps + 1):
            t = i / steps
            sampled.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    fixes: list[SyntheticFix] = []
    for idx, pos in enumerate(sampled):
        if idx + 1 < len(sampled):
            heading = _heading_between(pos, sampled[idx + 1])
        elif idx > 0:
            heading = _heading_between(sampled[idx - 1], pos)
        else:
            heading = 0.0
        fixes.append(SyntheticFix(
            confirmed=True,
            reason='ok',
            stamp=round(start_stamp + idx * dt, 6),
            epoch=epoch,
            position=(round(pos[0], 3), round(pos[1], 3)),
            map_rotation=round(heading, 2),
            character_heading=round(heading, 2),
            confidence=confidence,
            candidate=(round(pos[0], 3), round(pos[1], 3)),
        ))
    return tuple(fixes)


@dataclass(frozen=True)
class BacktrackScenario:
    """三段含转弯与折返的离线合成场景，覆盖正常录制、中段重录与定位失效。"""
    resource: MapResourceRef
    start: RoutePoint
    segment_sequences: tuple[tuple[str, tuple[SyntheticFix, ...]], ...]
    rerecord_mid_connected: tuple[SyntheticFix, ...]
    rerecord_mid_disconnected_after: tuple[SyntheticFix, ...]
    rerecord_mid_disconnected_before: tuple[SyntheticFix, ...]
    rerecord_mid_with_loc_failure: tuple
    default_stops: tuple[RouteStop, ...]


def synthetic_backtrack_scenario(
    *,
    resource_id: str = 'synth:linhe_ground_v1',
    coord_version: str = DEFAULT_COORD_VERSION,
    region_id: str = 'linhe',
) -> BacktrackScenario:
    """构造三段含折返的合成定位序列：
    - 第 1 段：起点 (120, 200) 向东转北到岔路口 (220, 150)
    - 第 2 段：从岔路口进入支巷到宝箱点 (290, 150)，再原路折返并微移出巷口到 (225, 165)
    - 第 3 段：从巷口 (225, 165) 向东南转弯到终点 (310, 240)
    """
    resource = MapResourceRef(
        resource_id=resource_id,
        coord_version=coord_version,
        region_id=region_id,
        floor=GROUND_FLOOR,
        map_id='main',
        units_per_px=39.0625,
    )
    start = RoutePoint(120.0, 200.0, heading=90.0, stamp=1.0, confidence=0.95, epoch=1)

    seg1 = interpolate_fixes([(120, 200), (190, 200), (220, 150)], start_stamp=1.0, epoch=1)
    # 明确包含折返：向东走到 (290, 150) 后掉头向西回到 (225, 165)
    seg2 = interpolate_fixes([(220, 150), (290, 150), (225, 165)], start_stamp=10.0, epoch=1)
    seg3 = interpolate_fixes([(225, 165), (275, 195), (310, 240)], start_stamp=25.0, epoch=1)

    # 重录中段（仍含折返，前后与第 1 段终点 (220, 150) 及第 3 段起点 (225, 165) 连接良好）
    mid_ok = interpolate_fixes([(220, 150), (260, 136), (295, 150), (255, 162), (225, 165)], start_stamp=40.0, epoch=2)
    # 重录中段（前端连上，但后端停在 (265, 115)，与第 3 段起点断开 > 60 px）
    mid_bad_after = interpolate_fixes([(220, 150), (290, 150), (265, 115)], start_stamp=55.0, epoch=2)
    # 重录中段（前端从 (170, 110) 起步，与第 1 段终点断开 > 60 px，后端连上第 3 段）
    mid_bad_before = interpolate_fixes([(170, 110), (250, 145), (225, 165)], start_stamp=70.0, epoch=2)

    # 重录中段中途发生定位失效（遮挡/黑屏），期间位置移动 65 px 后重新锁定，必须阻断跨缺口连线
    before_loss = interpolate_fixes([(220, 150), (244, 150)], start_stamp=85.0, epoch=2)
    lost_frames = (
        SyntheticFix(False, 'covered', 86.2, epoch=3, position=None, confidence=0.0),
        SyntheticFix(False, 'flat', 86.5, epoch=3, position=None, confidence=0.0),
        SyntheticFix(False, 'confirming', 86.8, epoch=3, position=None, confidence=0.4),
    )
    after_loss = interpolate_fixes([(305, 155), (225, 165)], start_stamp=87.2, epoch=3)
    mid_loc_fail = (*before_loss, *lost_frames, *after_loss)

    stops = (
        RouteStop('stop_1', '支巷宝箱点', 'chest_interact', 290.0, 150.0, segment_id='seg_2', point_index=9, note='折返前交互'),
        RouteStop('stop_2', '终点确认', 'observe', 310.0, 240.0, segment_id='seg_3', point_index=12),
    )

    return BacktrackScenario(
        resource=resource,
        start=start,
        segment_sequences=(
            ('第 1 段 · 东行转北', seg1),
            ('第 2 段 · 支巷折返', seg2),
            ('第 3 段 · 东南终点', seg3),
        ),
        rerecord_mid_connected=mid_ok,
        rerecord_mid_disconnected_after=mid_bad_after,
        rerecord_mid_disconnected_before=mid_bad_before,
        rerecord_mid_with_loc_failure=mid_loc_fail,
        default_stops=stops,
    )


def synthetic_fixes_from_tracker(
    waypoints: Iterable[tuple[float, float]],
    *,
    ground=None,
    seed: int = 11,
    fps: float = 10.0,
    step_px: float = 4.0,
    fault_slice: tuple[int, int, str] | None = None,
):
    """使用 #188 真实的 replay.synthetic_map + locate.Matcher + locate.Tracker 生成真实 Fix 序列。

    fault_slice=(start_idx, end_idx, kind) 可在中间注入真实异常：'blackout' | 'floor' | 'jump'。
    """
    import numpy as np
    from src.daily_flow.modules.exploration.locate import GROUND, Matcher, MinimapSpec, Rules, Tracker
    from src.daily_flow.modules.exploration.replay import Look, render, synthetic_map

    ground = synthetic_map(seed=seed, width=512, height=384) if ground is None else ground
    spec = MinimapSpec(scale=1.0, outer=42.0, inner=5.0, rotates=False)
    matcher = Matcher(ground, spec, Rules(confirm_frames=2))
    tracker = Tracker(matcher)
    rng = np.random.default_rng(seed + 101)
    look = Look(noise=2.0, blur=0.3, icons=2)

    pts = list(waypoints)
    path: list[tuple[float, float]] = [pts[0], pts[0], pts[0]]  # 先停留 2 帧完成 Tracker 初始连续确认
    for a, b in zip(pts, pts[1:]):
        dist = hypot(b[0] - a[0], b[1] - a[1])
        steps = max(1, int(dist / step_px))
        for i in range(1, steps + 1):
            t = i / steps
            path.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))

    size = 2 * int(np.ceil(spec.outer)) + 5
    clock = 1.0
    fixes = []
    for idx, (u, v) in enumerate(path):
        clock = round(clock + 1.0 / fps, 6)
        floor = GROUND
        if fault_slice is not None and fault_slice[0] <= idx < fault_slice[1]:
            kind = fault_slice[2]
            if kind == 'blackout':
                crop = np.zeros((size, size), dtype=np.uint8)
            elif kind == 'floor':
                crop = render(ground, spec, (u, v, 0.0), look=look, rng=rng)
                floor = None
            elif kind == 'jump':
                crop = render(ground, spec, (min(ground.shape[1] - 60, u + 90), v, 0.0), look=look, rng=rng)
            else:
                crop = render(ground, spec, (u, v, 0.0), look=look, rng=rng)
        else:
            crop = render(ground, spec, (u, v, 0.0), look=look, rng=rng)
        fixes.append(tracker.observe(crop, clock, floor=floor))
    return tuple(fixes), ground
