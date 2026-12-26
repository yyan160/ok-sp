"""离线路线录制器、编辑会话与合成定位异常测试（#388）。"""
import importlib.util
from pathlib import Path
import tempfile
import unittest

from src.daily_flow.modules.exploration.route import (
    GROUND_FLOOR,
    RouteError,
    RouteStore,
    check_continuity,
    route_has_backtrack,
    segment_has_backtrack,
)
from src.daily_flow.modules.exploration.route_recorder import (
    RouteEditorSession,
    SegmentRecorder,
    SyntheticFix,
    interpolate_fixes,
    synthetic_backtrack_scenario,
    synthetic_fixes_from_tracker,
)


class RouteRecorderSessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = RouteStore(Path(tmp.name) / 'routes')
        self.scenario = synthetic_backtrack_scenario()

    def _build_three_segment_session(self) -> RouteEditorSession:
        session = RouteEditorSession(
            self.store,
            expected_coord_version=self.scenario.resource.coord_version,
            expected_resource_id=self.scenario.resource.resource_id,
        )
        session.new_route('临河三段折返', self.scenario.resource, self.scenario.start, route_id='linhe_3seg')
        for label, fixes in self.scenario.segment_sequences:
            session.begin_record_next(name=label)
            session.feed_fixes(fixes)
            session.finish_record()
        for stop in self.scenario.default_stops:
            session.add_stop(
                stop.name, stop.action, stop.u, stop.v,
                stop_id=stop.stop_id, segment_id=stop.segment_id,
                point_index=stop.point_index, note=stop.note,
            )
        return session

    def test_capabilities_keep_offline_isolation_and_no_game_input(self):
        caps = RouteEditorSession.capabilities()
        self.assertTrue(caps['offline_edit'])
        self.assertTrue(caps['offline_preview'])
        self.assertTrue(caps['synthetic_record'])
        self.assertFalse(caps['live_record'])
        self.assertFalse(caps['single_segment_trial'])
        self.assertFalse(caps['sends_game_input'])

    def test_three_segment_backtrack_save_reopen_preview_and_rerecord_mid(self):
        session = self._build_three_segment_session()
        self.assertEqual(len(session.route.segments), 3)
        self.assertTrue(segment_has_backtrack(session.route.segments[1]))
        self.assertTrue(route_has_backtrack(session.route))
        self.assertTrue(session.traversable())
        self.assertTrue(all(lk.connected for lk in session.links()))

        # 离线预览遍历正常帧且无断口帧
        frames = session.start_preview()
        self.assertGreater(len(frames), 10)
        self.assertFalse(any(f.broken for f in frames))
        second = session.step_preview(1)
        self.assertEqual(second.index, 1)
        session.stop_preview()

        # 保存与重新打开
        saved_name = session.save()
        reopened = session.reopen()
        self.assertEqual(saved_name, 'linhe_3seg.json')
        self.assertEqual(len(reopened.segments), 3)
        self.assertTrue(route_has_backtrack(reopened))
        self.assertTrue(session.traversable())

        # 重录中段（前后连续）
        session.begin_rerecord_segment(1)
        session.feed_fixes(self.scenario.rerecord_mid_connected)
        seg, links, diags = session.finish_record()
        self.assertFalse(seg.interrupted)
        self.assertTrue(all(lk.connected for lk in links))
        self.assertEqual(diags, ())
        self.assertTrue(session.traversable())
        self.assertTrue(segment_has_backtrack(session.route.segments[1]))

        # 重录中段（后端断开）必须立即检出 seg_2 -> seg_3 断开
        session.begin_rerecord_segment(1)
        session.feed_fixes(self.scenario.rerecord_mid_disconnected_after)
        _, links_after, diags_after = session.finish_record()
        self.assertFalse(session.traversable())
        self.assertTrue(any(not lk.connected and lk.from_segment_id == 'seg_2' and lk.to_segment_id == 'seg_3'
                            for lk in links_after))
        self.assertTrue(any(d.code == 'segment_disconnected' for d in diags_after))
        preview_broken = session.preview_frames()
        self.assertTrue(any(f.broken for f in preview_broken))

        # 重录中段（前端断开）必须立即检出 seg_1 -> seg_2 断开
        session.begin_rerecord_segment(1)
        session.feed_fixes(self.scenario.rerecord_mid_disconnected_before)
        _, links_before, _ = session.finish_record()
        self.assertFalse(session.traversable())
        self.assertTrue(any(not lk.connected and lk.from_segment_id == 'seg_1' and lk.to_segment_id == 'seg_2'
                            for lk in links_before))

    def test_cancel_never_corrupts_original_route(self):
        session = self._build_three_segment_session()
        session.save()
        original = session.route

        # 录制下一段途中取消
        session.begin_record_next(name='临时段')
        session.feed_fixes(interpolate_fixes([(310, 240), (330, 240)], start_stamp=100.0))
        session.cancel()
        self.assertEqual(session.mode, 'idle')
        self.assertEqual(session.route, original)

        # 单段重录（哪怕中途出现定位中断）后取消，原中段与连接完整保留
        session.begin_rerecord_segment(1)
        session.feed_fixes(self.scenario.rerecord_mid_with_loc_failure)
        self.assertTrue(session.active_recorder.interrupted)
        session.cancel()
        self.assertEqual(session.mode, 'idle')
        self.assertEqual(session.route, original)
        self.assertTrue(session.traversable())

        # 提交了断段后但未保存，再点击取消恢复到上次保存版本
        session.begin_rerecord_segment(1)
        session.feed_fixes(self.scenario.rerecord_mid_disconnected_after)
        session.finish_record()
        self.assertFalse(session.traversable())
        session.cancel()
        self.assertEqual(session.route, original)
        self.assertTrue(session.traversable())

    def test_localization_failures_never_bridge_gap_into_walkable_segment(self):
        cases = (
            ('遮挡与黑屏后位移缺口', [
                (SyntheticFix(False, 'covered', 2.0, 2), {}),
                (SyntheticFix(False, 'flat', 2.3, 2), {}),
            ], 'flat'),
            ('楼层不明后位移缺口', [
                (SyntheticFix(True, 'ok', 2.0, 1, (140.0, 100.0), confidence=0.9), {'floor': None}),
                (SyntheticFix(True, 'ok', 2.3, 1, (160.0, 100.0), confidence=0.9), {'floor': 'upper'}),
            ], 'floor'),
            ('加载画面后位移缺口', [
                (SyntheticFix(True, 'ok', 2.0, 1, (140.0, 100.0), confidence=0.9), {'loading': True}),
                (SyntheticFix(True, 'ok', 2.3, 1, (160.0, 100.0), confidence=0.9), {'loading': True}),
            ], 'loading'),
            ('画面冻结后位移缺口', [
                (SyntheticFix(False, 'stale', 2.0, 1), {}),
                (SyntheticFix(False, 'stale', 2.2, 1), {}),
                (SyntheticFix(False, 'stale', 2.4, 1), {}),
            ], 'frozen'),
        )
        for label, faults, expected_reason in cases:
            with self.subTest(label=label):
                rec = SegmentRecorder('seg_fault', name=label)
                # 正常起步 3 点到达 (116, 100)
                for fix in interpolate_fixes([(100, 100), (116, 100)], step_px=8.0, start_stamp=1.0, epoch=1):
                    rec.feed(fix)
                pre_count = len(rec.points)
                self.assertEqual(pre_count, 3)

                for fix, kw in faults:
                    step = rec.feed(fix, **kw)
                    self.assertEqual(step.status, 'paused')
                self.assertEqual(rec.paused_reason, expected_reason)

                # 失效期间移动了 44 px 到 (160, 100) 后才重新确认：必须阻断，绝不能把 (116,100)->(160,100) 连成可走段
                after = rec.feed(SyntheticFix(True, 'ok', 3.0, 2, (160.0, 100.0), confidence=0.95))
                self.assertEqual(after.status, 'gap_blocked')
                self.assertTrue(rec.interrupted)
                self.assertEqual(len(rec.points), pre_count)
                self.assertEqual(len(rec.gap_events), 1)
                self.assertGreater(rec.gap_events[0].gap_px, 40.0)

                # 后续点也不允许绕过缺口继续拼接进该段
                later = rec.feed(SyntheticFix(True, 'ok', 3.3, 2, (168.0, 100.0), confidence=0.95))
                self.assertEqual(later.status, 'gap_blocked')
                self.assertEqual(len(rec.points), pre_count)

                seg = rec.build()
                self.assertTrue(seg.interrupted)
                self.assertEqual(seg.points[-1].xy, (116.0, 100.0))

    def test_sudden_jump_and_stationary_brief_occlusion(self):
        # 1. 无预先暂停的突然大跳变同样阻断
        rec = SegmentRecorder('seg_jump')
        rec.feed(SyntheticFix(True, 'ok', 1.0, 1, (100.0, 100.0), confidence=0.9))
        rec.feed(SyntheticFix(True, 'ok', 1.2, 1, (108.0, 100.0), confidence=0.9))
        jumped = rec.feed(SyntheticFix(True, 'ok', 1.4, 1, (160.0, 100.0), confidence=0.9))
        self.assertEqual(jumped.status, 'gap_blocked')
        self.assertEqual(jumped.reason, 'jump')
        self.assertTrue(rec.interrupted)
        self.assertEqual(len(rec.points), 2)

        # 2. 原地短时遮挡后在容差内恢复（未跨缺口移动），允许安全续录
        rec2 = SegmentRecorder('seg_resume')
        rec2.feed(SyntheticFix(True, 'ok', 1.0, 1, (100.0, 100.0), confidence=0.9))
        rec2.feed(SyntheticFix(True, 'ok', 1.2, 1, (108.0, 100.0), confidence=0.9))
        p = rec2.feed(SyntheticFix(False, 'covered', 1.4, 2))
        self.assertEqual(p.status, 'paused')
        resumed = rec2.feed(SyntheticFix(True, 'ok', 1.8, 2, (110.0, 100.5), confidence=0.92))
        self.assertEqual(resumed.status, 'skipped_close')
        next_pt = rec2.feed(SyntheticFix(True, 'ok', 2.0, 2, (118.0, 100.5), confidence=0.92))
        self.assertEqual(next_pt.status, 'sampled')
        self.assertFalse(rec2.interrupted)
        self.assertEqual(len(rec2.points), 3)

    def test_finish_empty_recording_raises_without_damaging_route(self):
        session = self._build_three_segment_session()
        before = session.route
        session.begin_record_next()
        session.feed_fix(SyntheticFix(False, 'flat', 99.0, 2))
        with self.assertRaises(RouteError):
            session.finish_record()
        self.assertEqual(session.route, before)
        session.cancel()
        self.assertEqual(session.route, before)

    @unittest.skipUnless(importlib.util.find_spec('cv2') and importlib.util.find_spec('numpy'),
                         '需要 cv2 与 numpy 以运行 #188 Tracker 联调合成序列')
    def test_real_tracker_synthetic_sequence_and_blackout_gap_blocking(self):
        from src.daily_flow.modules.exploration.locate import Fix

        # 1. 连续折返路线通过真实 #188 Matcher + Tracker 产出真实 Fix 并成功录制
        waypoints = [(160.0, 180.0), (220.0, 180.0), (260.0, 160.0), (210.0, 190.0)]
        fixes, ground = synthetic_fixes_from_tracker(waypoints, seed=7, step_px=5.0)
        self.assertTrue(all(isinstance(f, Fix) for f in fixes))
        rec = SegmentRecorder('seg_tracker', name='真实Tracker合成段', min_sample_step_px=3.0)
        for fix in fixes:
            rec.feed(fix)
        seg = rec.build()
        self.assertFalse(seg.interrupted)
        self.assertGreaterEqual(len(seg.points), 6)
        self.assertTrue(segment_has_backtrack(seg))

        # 2. 中途黑屏期间继续移动产生大位移，Tracker 失锁后重定位，录制器绝不跨缺口连线
        fault_fixes, _ = synthetic_fixes_from_tracker(
            [(160.0, 180.0), (310.0, 180.0)],
            ground=ground,
            seed=7,
            step_px=5.0,
            fault_slice=(8, 22, 'blackout'),
        )
        rec_fault = SegmentRecorder('seg_tracker_gap', name='黑屏中断段', min_sample_step_px=3.0)
        steps = [rec_fault.feed(fix) for fix in fault_fixes]
        self.assertTrue(any(s.status == 'paused' for s in steps))
        self.assertTrue(any(s.status == 'gap_blocked' for s in steps))
        self.assertTrue(rec_fault.interrupted)
        built = rec_fault.build()
        # 确认已记录点内部不存在跨越黑屏缺口的长步长
        for a, b in zip(built.points, built.points[1:]):
            self.assertLessEqual(((a.u - b.u) ** 2 + (a.v - b.v) ** 2) ** 0.5, rec_fault.max_step_px)


if __name__ == '__main__':
    unittest.main()
