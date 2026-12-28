"""自定义路线格式、版本兼容、连续性检查与异常边界测试（#388）。"""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.daily_flow.modules.exploration.geo import MapGrid
from src.daily_flow.modules.exploration.pack import SUPPORTED_VERSION
from src.daily_flow.modules.exploration.route import (
    COORD_SYSTEM_MAP_PX,
    DEFAULT_COORD_VERSION,
    GROUND_FLOOR,
    ROUTE_SCHEMA_VERSION,
    MapResourceRef,
    Route,
    RouteError,
    RoutePoint,
    RouteSegment,
    RouteStop,
    RouteStore,
    check_continuity,
    diagnose_route,
    dumps_route,
    is_traversable,
    loads_route,
    remove_stop,
    replace_segment,
    route_from_dict,
    route_has_backtrack,
    route_to_dict,
    segment_has_backtrack,
    upsert_stop,
)


def _sample_three_segment_route() -> Route:
    res = MapResourceRef(
        resource_id='synth:linhe_ground_v1',
        coord_version=SUPPORTED_VERSION,
        region_id='linhe',
        floor=GROUND_FLOOR,
        map_id='main',
        units_per_px=39.0625,
    )
    seg1 = RouteSegment(
        'seg_1',
        (
            RoutePoint(120.0, 200.0, heading=90.0, stamp=1.0, epoch=1),
            RoutePoint(140.0, 200.0, heading=90.0, stamp=1.5, epoch=1),
            RoutePoint(152.0, 193.0, heading=55.0, stamp=1.8, epoch=1),
            RoutePoint(160.0, 185.0, heading=45.0, stamp=2.0, epoch=1),
        ),
        name='东行转北',
        recorded_from_epoch=1,
    )
    # 中段包含明确折返：先向东到 (200, 185)，再掉头向西回到 (165, 192)
    seg2 = RouteSegment(
        'seg_2',
        (
            RoutePoint(160.0, 185.0, heading=90.0, stamp=3.0, epoch=1),
            RoutePoint(180.0, 185.0, heading=90.0, stamp=3.5, epoch=1),
            RoutePoint(200.0, 185.0, heading=90.0, stamp=4.0, epoch=1),
            RoutePoint(182.0, 189.0, heading=258.0, stamp=4.5, epoch=1),
            RoutePoint(165.0, 192.0, heading=260.0, stamp=5.0, epoch=1),
        ),
        name='支巷折返',
        recorded_from_epoch=1,
    )
    seg3 = RouteSegment(
        'seg_3',
        (
            RoutePoint(165.0, 192.0, heading=135.0, stamp=6.0, epoch=1),
            RoutePoint(180.0, 208.0, heading=135.0, stamp=6.5, epoch=1),
            RoutePoint(195.0, 224.0, heading=135.0, stamp=7.0, epoch=1),
        ),
        name='东南终点',
        recorded_from_epoch=1,
    )
    stops = (
        RouteStop('stop_1', '支巷宝箱', 'chest_interact', 200.0, 185.0, segment_id='seg_2', point_index=2),
        RouteStop('stop_2', '终点确认', 'observe', 195.0, 224.0, segment_id='seg_3', point_index=2),
    )
    return Route(
        name='临河三段折返路线',
        resource=res,
        start=RoutePoint(120.0, 200.0, heading=90.0, stamp=1.0, epoch=1),
        segments=(seg1, seg2, seg3),
        stops=stops,
        route_id='linhe_backtrack_demo',
    )


class RouteFormatTests(unittest.TestCase):
    def test_round_trip_three_segment_backtrack_route_and_coord_alignment(self):
        self.assertEqual(DEFAULT_COORD_VERSION, SUPPORTED_VERSION)
        route = _sample_three_segment_route()
        self.assertTrue(segment_has_backtrack(route.segments[1]))
        self.assertTrue(route_has_backtrack(route))
        self.assertTrue(is_traversable(route, expected_coord_version=SUPPORTED_VERSION,
                                       expected_resource_id='synth:linhe_ground_v1'))

        # 对齐 geo.MapGrid 换算世界坐标，不写死常量
        grid = MapGrid((64, 64), 4, 4, (1000.0, 2000.0), 39.0625, {(1, 1): 1, (1, 2): 2, (2, 1): 3, (2, 2): 4})
        wx, wy = grid.map_to_world(route.start.u, route.start.v)
        route_with_world = replace(route, start=replace(route.start, world_pos=(wx, wy)))

        text = dumps_route(route_with_world)
        reloaded = loads_route(text)
        self.assertEqual(reloaded.schema_version, ROUTE_SCHEMA_VERSION)
        self.assertEqual(reloaded.resource.coord_system, COORD_SYSTEM_MAP_PX)
        self.assertEqual(reloaded.resource.coord_version, SUPPORTED_VERSION)
        self.assertEqual(len(reloaded.segments), 3)
        self.assertEqual(len(reloaded.stops), 2)
        self.assertIsNotNone(reloaded.start.world_pos)
        self.assertAlmostEqual(reloaded.start.world_pos[0], wx, places=3)
        self.assertTrue(is_traversable(reloaded))

    def test_replace_middle_segment_checks_before_and_after_links(self):
        route = _sample_three_segment_route()

        # 1. 前后都衔接的新中段
        good_mid = RouteSegment(
            'seg_2',
            (
                RoutePoint(161.0, 186.0, stamp=10.0, epoch=2),
                RoutePoint(182.0, 178.0, stamp=10.5, epoch=2),
                RoutePoint(201.0, 185.0, stamp=11.0, epoch=2),
                RoutePoint(180.0, 190.0, stamp=11.5, epoch=2),
                RoutePoint(166.0, 191.0, stamp=12.0, epoch=2),
            ),
            name='支巷折返（重录）',
            recorded_from_epoch=2,
        )
        updated, links, diags = replace_segment(route, 1, good_mid)
        self.assertTrue(all(lk.connected for lk in links))
        self.assertEqual(diags, ())
        self.assertTrue(is_traversable(updated))

        # 2. 后端与第 3 段断开
        bad_after = RouteSegment(
            'seg_2',
            (
                RoutePoint(160.0, 185.0, stamp=10.0, epoch=2),
                RoutePoint(180.0, 185.0, stamp=10.5, epoch=2),
                RoutePoint(196.0, 172.0, stamp=11.0, epoch=2),
            ),
            name='后端断开',
        )
        updated_after, links_after, diags_after = replace_segment(route, 1, bad_after)
        broken_after = [lk for lk in links_after if not lk.connected]
        self.assertEqual(len(broken_after), 1)
        self.assertEqual((broken_after[0].from_segment_id, broken_after[0].to_segment_id), ('seg_2', 'seg_3'))
        self.assertFalse(is_traversable(updated_after))
        self.assertTrue(any(d.code == 'segment_disconnected' for d in diags_after))

        # 3. 前端与第 1 段断开
        bad_before = RouteSegment(
            'seg_2',
            (
                RoutePoint(120.0, 140.0, stamp=10.0, epoch=2),
                RoutePoint(142.0, 160.0, stamp=10.5, epoch=2),
                RoutePoint(164.0, 190.0, stamp=11.0, epoch=2),
            ),
            name='前端断开',
        )
        updated_before, links_before, diags_before = replace_segment(route, 1, bad_before)
        broken_before = [lk for lk in links_before if not lk.connected]
        self.assertTrue(any(lk.from_segment_id == 'seg_1' and lk.to_segment_id == 'seg_2' for lk in broken_before))
        self.assertFalse(is_traversable(updated_before))
        self.assertTrue(any(d.code == 'stop_detached' and d.severity == 'warning' for d in diags_before))

    def test_internal_gap_and_epoch_jump_are_flagged_non_traversable(self):
        route = _sample_three_segment_route()
        # 单步超过 max_step_px (24)
        jumped_seg = RouteSegment(
            'seg_2',
            (
                RoutePoint(160.0, 185.0, stamp=3.0, epoch=1),
                RoutePoint(210.0, 185.0, stamp=4.0, epoch=1),
                RoutePoint(190.0, 190.0, stamp=4.5, epoch=1),
                RoutePoint(168.0, 192.0, stamp=5.0, epoch=1),
            ),
        )
        bad_route, links, diags = replace_segment(route, 1, jumped_seg)
        self.assertTrue(any(lk.kind == 'internal_gap' and not lk.connected for lk in links))
        self.assertTrue(any(d.code == 'internal_gap' for d in diags))
        self.assertFalse(is_traversable(bad_route))

        # epoch 变化且跨过连接容差 (12 < 18 <= 24)
        epoch_seg = RouteSegment(
            'seg_2',
            (
                RoutePoint(160.0, 185.0, stamp=3.0, epoch=1),
                RoutePoint(178.0, 185.0, stamp=4.0, epoch=2),
                RoutePoint(165.0, 192.0, stamp=4.5, epoch=2),
            ),
        )
        bad_epoch, links2, _ = replace_segment(route, 1, epoch_seg)
        self.assertTrue(any(lk.reason == 'epoch_changed_across_gap' for lk in links2))
        self.assertFalse(is_traversable(bad_epoch))

    def test_compatibility_diagnostics_keep_route_readable_but_block_traversal(self):
        route = _sample_three_segment_route()
        # 坐标版本、资源标识、地图标识、区域或比例不匹配时仍可读取预览，但禁止试走
        diags = diagnose_route(
            route,
            expected_coord_version='20270101_000000',
            expected_resource_id='pack:other_v2',
            expected_map_id='dungeon_1',
            expected_region_id='shouguan',
            expected_units_per_px=40.0,
        )
        codes = {d.code for d in diags}
        self.assertEqual(
            codes,
            {'coord_version', 'resource_mismatch', 'map_mismatch', 'region_mismatch', 'scale_mismatch'},
        )
        self.assertFalse(is_traversable(route, expected_coord_version='20270101_000000'))
        self.assertFalse(is_traversable(route, expected_map_id='dungeon_1'))

        # MapResourceRef 序列化/反序列化与禁止内嵌底图字段对齐 #389
        ref_dict = route.resource.to_dict()
        self.assertEqual(MapResourceRef.from_dict(ref_dict), route.resource)
        for asset_key in ('tiles', 'image_base64', 'ground_png'):
            with self.subTest(asset_key=asset_key), self.assertRaises(RouteError) as ctx:
                MapResourceRef.from_dict({**ref_dict, asset_key: []})
            self.assertEqual(ctx.exception.code, 'invalid')

        # 非地面楼层阻断
        upper = replace(route, resource=replace(route.resource, floor='upper_1'))
        self.assertFalse(is_traversable(upper))
        self.assertTrue(any(d.code == 'floor_unsupported' for d in diagnose_route(upper)))

    def test_format_validation_and_security_exceptions(self):
        base = route_to_dict(_sample_three_segment_route())

        # 不支持的 schema_version
        for bad_ver in (0, 99, '1', True, None):
            payload = dict(base, schema_version=bad_ver)
            with self.subTest(bad_ver=bad_ver), self.assertRaises(RouteError) as ctx:
                route_from_dict(payload)
            self.assertEqual(ctx.exception.code, 'version')

        # 禁止混入个人运行进度或原始键鼠序列
        for forbidden in ('progress', 'completed_stops', 'player_uid', 'raw_inputs', 'key_events', 'macro'):
            payload = dict(base)
            payload[forbidden] = []
            with self.subTest(forbidden=forbidden), self.assertRaises(RouteError) as ctx:
                route_from_dict(payload)
            self.assertEqual(ctx.exception.code, 'invalid')

        # 不支持的停靠点动作
        bad_stop = dict(base)
        bad_stop['stops'] = [{'stop_id': 's1', 'name': '非法', 'action': 'send_key_f', 'u': 10, 'v': 20}]
        with self.assertRaises(RouteError) as ctx:
            route_from_dict(bad_stop)
        self.assertEqual(ctx.exception.code, 'invalid')

        # 坐标非有限数值 / 布尔值
        for bad_coord in (float('nan'), float('inf'), True, '100'):
            with self.subTest(bad_coord=bad_coord), self.assertRaises(RouteError):
                RoutePoint(bad_coord, 10.0)

        # 重复 JSON 键拒绝
        with self.assertRaises(RouteError) as ctx:
            loads_route('{"schema_version": 1, "schema_version": 1}')
        self.assertEqual(ctx.exception.code, 'invalid')

        # 资源标识与备注不得包含本机绝对路径
        for leak in (r'C:\Users\Alice\pack', '/Users/alice/map', r'\\server\share\pack', '../escape'):
            with self.subTest(leak=leak), self.assertRaises(RouteError) as ctx:
                MapResourceRef(resource_id=leak)
            self.assertEqual(ctx.exception.code, 'unsafe')

    def test_stop_crud_and_route_store_isolation(self):
        route = _sample_three_segment_route()
        added = upsert_stop(route, RouteStop('stop_3', '路口驻停', 'pause', 160.0, 185.0, segment_id='seg_1', point_index=2))
        self.assertEqual(len(added.stops), 3)
        updated = upsert_stop(added, RouteStop('stop_3', '路口驻停改', 'waypoint', 160.0, 185.0, segment_id='seg_1', point_index=2))
        self.assertEqual(len(updated.stops), 3)
        self.assertEqual(updated.stops[2].action, 'waypoint')
        removed = remove_stop(updated, 'stop_3')
        self.assertEqual(len(removed.stops), 2)

        with tempfile.TemporaryDirectory() as tmp:
            store = RouteStore(Path(tmp) / 'routes')
            saved = store.save(route)
            self.assertEqual(saved, 'linhe_backtrack_demo.json')
            self.assertEqual(store.list_files(), ('linhe_backtrack_demo.json',))

            # 另存不允许覆盖已有文件
            with self.assertRaises(RouteError) as ctx:
                store.save_as(route, 'linhe_backtrack_demo')
            self.assertEqual(ctx.exception.code, 'invalid')
            copy_name = store.save_as(route, 'linhe_copy')
            self.assertEqual(copy_name, 'linhe_copy.json')

            # 重新打开保持完整
            loaded = store.load(saved)
            self.assertEqual(loaded, route)
            raw_json = json.loads((Path(tmp) / 'routes' / saved).read_text(encoding='utf-8'))
            self.assertNotIn('progress', raw_json)
            self.assertNotIn('completed_stops', raw_json)

            # 路径越界、系统保留名、缺文件与无路径泄露的读写报错
            for bad_name in ('../outside', 'sub/route', r'a\b', 'CON', ''):
                with self.subTest(bad_name=bad_name), self.assertRaises(RouteError) as ctx:
                    store.load(bad_name)
                self.assertEqual(ctx.exception.code, 'unsafe')

            with self.assertRaises(RouteError) as ctx:
                store.load('missing_route')
            self.assertEqual(ctx.exception.code, 'missing')

            with patch.object(Path, 'open', side_effect=PermissionError(13, 'denied', tmp)):
                with self.assertRaises(RouteError) as ctx:
                    store.load(saved)
                self.assertEqual(ctx.exception.code, 'unreadable')
                self.assertNotIn(tmp, str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
