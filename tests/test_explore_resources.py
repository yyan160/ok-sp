"""大世界地图定位资源适配与校验离线测试（#389）。

只使用纯代码合成资源与临时目录，不依赖开发机资料库，不连接游戏，不发送输入。
"""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from src.config import build_config
from src.daily_flow.modules.exploration import pack as dev_pack
from src.daily_flow.modules.exploration.resources import (
    COORD_SYSTEM_MAP_PX,
    DEFAULT_COORD_VERSION,
    GROUND_FLOOR,
    MANIFEST_NAME,
    MapResourceManager,
    ResourceError,
    ResourceReference,
    check_resource_compatibility,
    check_route_compatibility,
    load_manifest,
    load_resource_ground,
    verify_reference_points,
    verify_resource_dir,
    write_synthetic_resource_pack,
)
from src.daily_flow.modules.exploration.route import (
    MapResourceRef,
    Route,
    RoutePoint,
    RouteSegment,
    route_to_dict,
)
from tools import map_resource as cli


def _build_valid_route(
    *,
    resource_id: str = 'synth:linhe_ground_v1',
    coord_version: str = DEFAULT_COORD_VERSION,
    region_id: str = 'linhe',
    floor: str = GROUND_FLOOR,
    map_id: str = 'main',
    coord_system: str = COORD_SYSTEM_MAP_PX,
    units_per_px: float | None = 39.0625,
    route_id: str = 'synth_valid_route',
) -> Route:
    """构造一条落在 256x256 合成图内、三段连续含折返的完整有效路线。"""
    ref = MapResourceRef(
        resource_id=resource_id,
        coord_version=coord_version,
        region_id=region_id,
        floor=floor,
        map_id=map_id,
        coord_system=coord_system,
        units_per_px=units_per_px,
    )
    seg1 = RouteSegment(
        'seg_1',
        (
            RoutePoint(40.0, 60.0, heading=90.0, stamp=1.0, epoch=1),
            RoutePoint(60.0, 60.0, heading=90.0, stamp=1.5, epoch=1),
            RoutePoint(80.0, 60.0, heading=90.0, stamp=2.0, epoch=1),
        ),
        name='第一段东行',
        recorded_from_epoch=1,
    )
    seg2 = RouteSegment(
        'seg_2',
        (
            RoutePoint(80.0, 60.0, heading=90.0, stamp=2.5, epoch=1),
            RoutePoint(100.0, 60.0, heading=90.0, stamp=3.0, epoch=1),
            RoutePoint(116.0, 64.0, heading=105.0, stamp=3.5, epoch=1),
            RoutePoint(98.0, 72.0, heading=250.0, stamp=4.0, epoch=1),
            RoutePoint(82.0, 76.0, heading=255.0, stamp=4.5, epoch=1),
        ),
        name='第二段折返',
        recorded_from_epoch=1,
    )
    seg3 = RouteSegment(
        'seg_3',
        (
            RoutePoint(82.0, 76.0, heading=180.0, stamp=5.0, epoch=1),
            RoutePoint(82.0, 96.0, heading=180.0, stamp=5.5, epoch=1),
            RoutePoint(82.0, 114.0, heading=180.0, stamp=6.0, epoch=1),
        ),
        name='第三段南行',
        recorded_from_epoch=1,
    )
    return Route(
        name='合成三段完整有效路线',
        resource=ref,
        start=RoutePoint(40.0, 60.0, heading=90.0, stamp=1.0, epoch=1),
        segments=(seg1, seg2, seg3),
        route_id=route_id,
    )


class _DummyTracker:
    """无 OpenCV 环境下验证失锁联动保护的最小替身。"""

    def __init__(self):
        self.locked = True
        self.epoch = 1
        self.lost_reasons = []

    def lose(self, reason='external'):
        if self.locked:
            self.epoch += 1
        self.locked = False
        self.lost_reasons.append(reason)


class PortableResourceLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.store = self.tmp / 'portable_app' / 'configs' / 'map_resources'

    def test_clean_portable_dir_import_restart_rollback_remove_and_other_tasks_unaffected(self):
        # 1. 全新干净目录：未装地图资源时 status 清晰报 missing，且其他任务正常配置注册
        mgr = MapResourceManager(self.store)
        st0 = mgr.status()
        self.assertFalse(st0.ready)
        self.assertEqual(st0.code, 'missing')
        self.assertIn('不受影响', st0.message)

        cfg = build_config('test.exe')
        task_names = [name for _, name in cfg['onetime_tasks']]
        self.assertIn('DailyUnifiedTask', task_names)
        self.assertIn('HotelTask', task_names)

        # 2. 导入合法合成资源包
        src_pack = write_synthetic_resource_pack(
            self.tmp / 'incoming_v1',
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=True,
        )
        loaded = mgr.import_pack(src_pack)
        self.assertEqual(loaded.manifest.resource_id, 'synth:linhe_ground_v1')
        self.assertEqual(loaded.grid.size, (256, 256))

        # 索引与清单不得写入本机绝对路径
        index_text = (self.store / 'index.json').read_text(encoding='utf-8')
        self.assertNotIn(str(self.tmp), index_text)
        self.assertNotIn(self.tmp.name, index_text)

        # 3. 模拟重启：新建 MapResourceManager 实例，自动识别并加载已激活资源
        restarted = MapResourceManager(self.store)
        st1 = restarted.status(expected_coord_version=DEFAULT_COORD_VERSION)
        self.assertTrue(st1.ready)
        self.assertEqual(st1.active_resource_id, 'synth:linhe_ground_v1')
        self.assertEqual(st1.supported_regions, ('linhe',))
        active = restarted.load_active(region_id='linhe', require_supported_region=True)
        self.assertEqual(active.grid.units_per_px, 39.0625)

        # 4. 失败回退：导入损坏包（篡改分块摘要）必须拒绝且保留原可用资源
        bad_pack = write_synthetic_resource_pack(
            self.tmp / 'incoming_bad',
            resource_id='synth:linhe_ground_v1',
            seed=9,
        )
        first_tile = next((bad_pack / 'tiles').glob('*.png'))
        first_tile.write_bytes(first_tile.read_bytes() + b'corrupt')
        with self.assertRaises(ResourceError) as ctx:
            restarted.import_pack(bad_pack)
        self.assertEqual(ctx.exception.code, 'corrupt')
        self.assertTrue(restarted.status().ready)
        self.assertEqual(restarted.load_active().manifest.resource_id, 'synth:linhe_ground_v1')

        # 5. 移除后恢复干净未安装状态，且同步作废旧定位
        tracker = _DummyTracker()
        self.assertTrue(restarted.remove('synth:linhe_ground_v1', tracker=tracker))
        self.assertFalse(tracker.locked)
        self.assertEqual(tracker.lost_reasons, ['external'])
        st2 = MapResourceManager(self.store).status()
        self.assertFalse(st2.ready)
        self.assertEqual(st2.code, 'missing')

    def test_error_matrix_missing_digest_traversal_region_unverified_and_version_mismatch(self):
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'base_pack',
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=False,  # 默认未实测区域不可标为支持
        )
        loaded = verify_resource_dir(pack_dir)
        self.assertEqual(loaded.manifest.supported_regions, ())

        # 未验证区域：完整路线基础信息可查看，但严格阻止移动并作废定位
        valid_route = _build_valid_route(
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            floor=GROUND_FLOOR,
            units_per_px=39.0625,
        )
        ref = ResourceReference(
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            floor=GROUND_FLOOR,
            units_per_px=39.0625,
        )
        t1 = _DummyTracker()
        rep_unverified = check_route_compatibility(valid_route, loaded, require_supported_region=True, tracker=t1)
        self.assertFalse(rep_unverified.compatible)
        self.assertFalse(rep_unverified.resource_compatible)
        self.assertTrue(rep_unverified.route_valid)
        self.assertFalse(rep_unverified.region_verified)
        self.assertFalse(rep_unverified.can_move)
        self.assertTrue(rep_unverified.can_view_route)
        self.assertEqual(rep_unverified.code, 'unverified_region')
        self.assertFalse(t1.locked)

        # 原有纯资源引用查询接口保留相同错误原因，且无路线本体时 can_view_route=False、can_move=False
        t1_ref = _DummyTracker()
        rep_ref_unv = check_route_compatibility(ref, loaded, require_supported_region=True, tracker=t1_ref)
        self.assertFalse(rep_ref_unv.compatible)
        self.assertFalse(rep_ref_unv.can_move)
        self.assertFalse(rep_ref_unv.can_view_route)
        self.assertFalse(rep_ref_unv.route_valid)
        self.assertEqual(rep_ref_unv.code, 'unverified_region')
        self.assertFalse(t1_ref.locked)

        # 错误分区、坐标版本不匹配、资源标识不匹配、比例不匹配、地图标识不匹配、非地面楼层均阻断移动但保留完整路线可读
        for label, bad_kw, expected_code in (
            ('错误分区', {'region_id': 'unknown_region'}, 'region'),
            ('坐标版本不匹配', {'coord_version': '20250101_000000'}, 'version'),
            ('资源标识不匹配', {'resource_id': 'synth:other_v2'}, 'resource_mismatch'),
            ('比例不匹配', {'units_per_px': 50.0}, 'scale_mismatch'),
            ('地图标识不匹配', {'map_id': 'dungeon_2'}, 'version'),
            ('非地面楼层', {'floor': 'upper_1'}, 'floor'),
        ):
            with self.subTest(label=label):
                bad_route = _build_valid_route(**bad_kw)
                tr = _DummyTracker()
                rep = check_route_compatibility(bad_route, loaded, require_supported_region=False, tracker=tr)
                self.assertFalse(rep.compatible)
                self.assertFalse(rep.can_move)
                self.assertTrue(rep.can_view_route)
                self.assertEqual(rep.code, expected_code)
                self.assertFalse(tr.locked)
                self.assertTrue(rep.fix_hint)

                # 纯资源查询接口同样保留相同错误原因并作废定位
                tr_ref = _DummyTracker()
                rep_only = check_resource_compatibility(bad_route.resource, loaded, require_supported_region=False, tracker=tr_ref)
                self.assertFalse(rep_only.compatible)
                self.assertFalse(rep_only.can_move)
                self.assertFalse(rep_only.can_view_route)
                self.assertEqual(rep_only.code, expected_code)
                self.assertFalse(tr_ref.locked)

        # 缺失资源时仍允许查看完整路线基础信息，但阻止移动
        t_miss = _DummyTracker()
        rep_miss = check_route_compatibility(valid_route, None, tracker=t_miss)
        self.assertFalse(rep_miss.compatible)
        self.assertFalse(rep_miss.can_move)
        self.assertTrue(rep_miss.can_view_route)
        self.assertTrue(rep_miss.route_valid)
        self.assertEqual(rep_miss.code, 'missing')
        self.assertFalse(t_miss.locked)

        # 路线引用不得夹带底图或本机路径
        with self.assertRaises(ResourceError) as ctx:
            ResourceReference.from_dict({'resource_id': 'a', 'coord_version': 'v1', 'region_id': 'r1', 'tiles': []})
        self.assertEqual(ctx.exception.code, 'invalid')
        for bad_id in (r'C:\dev\pack', '/Users/test/pack', '../escape'):
            with self.subTest(bad_id=bad_id), self.assertRaises(ResourceError) as ctx:
                ResourceReference(bad_id, DEFAULT_COORD_VERSION, 'linhe')
            self.assertEqual(ctx.exception.code, 'unsafe')

        # 路径越界（../）与重复 JSON 键拒绝
        raw = json.loads((pack_dir / MANIFEST_NAME).read_text(encoding='utf-8'))
        traversal_dir = self.tmp / 'traversal_pack'
        traversal_dir.mkdir()
        raw_bad = json.loads(json.dumps(raw))
        raw_bad['tiles'][0]['file'] = '../escape.png'
        (traversal_dir / MANIFEST_NAME).write_text(json.dumps(raw_bad), encoding='utf-8')
        with self.assertRaises(ResourceError) as ctx:
            load_manifest(traversal_dir)
        self.assertEqual(ctx.exception.code, 'unsafe')

        dup_dir = self.tmp / 'dup_pack'
        dup_dir.mkdir()
        (dup_dir / MANIFEST_NAME).write_text('{"manifest_version": 1, "manifest_version": 1}', encoding='utf-8')
        with self.assertRaises(ResourceError) as ctx:
            load_manifest(dup_dir)
        self.assertEqual(ctx.exception.code, 'corrupt')

        # 缺分块文件
        missing_tile_dir = write_synthetic_resource_pack(self.tmp / 'missing_tile_pack')
        next((missing_tile_dir / 'tiles').glob('*.png')).unlink()
        with self.assertRaises(ResourceError) as ctx:
            verify_resource_dir(missing_tile_dir)
        self.assertEqual(ctx.exception.code, 'incomplete')

        # 不支持的清单版本
        ver_dir = write_synthetic_resource_pack(self.tmp / 'bad_ver_pack')
        m_ver = json.loads((ver_dir / MANIFEST_NAME).read_text(encoding='utf-8'))
        m_ver['manifest_version'] = 99
        (ver_dir / MANIFEST_NAME).write_text(json.dumps(m_ver), encoding='utf-8')
        with self.assertRaises(ResourceError) as ctx:
            load_manifest(ver_dir)
        self.assertEqual(ctx.exception.code, 'version')

    def test_reference_points_coordinate_consistency(self):
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'ref_pack',
            resource_id='synth:ref_v1',
            region_id='linhe',
            supported=True,
            tile_size=(128, 128),
            rows=2,
            cols=2,
            units_per_px=39.0625,
            center_world=(95852.190247, 75424.949745),
        )
        loaded = verify_resource_dir(pack_dir)
        grid = loaded.grid
        # 覆盖中心、分块接缝与各象限参考点
        uv_samples = [(128.0, 128.0), (64.0, 64.0), (128.0, 64.0), (192.5, 192.5), (10.0, 245.0)]
        refs = []
        for u, v in uv_samples:
            wx, wy = grid.map_to_world(u, v)
            refs.append({'world_x': wx, 'world_y': wy, 'expected_u': u, 'expected_v': v, 'region_id': 'linhe'})
        summary = verify_reference_points(loaded, refs, tolerance_px=0.01)
        self.assertTrue(summary['passed'])
        self.assertEqual((summary['total'], summary['in_region'], summary['within_tolerance']), (5, 5, 5))
        self.assertEqual(summary['max_error_px'], 0.0)

        # 错位参考点必须失败
        bad_refs = [dict(refs[0], expected_u=refs[0]['expected_u'] + 5.0)]
        self.assertFalse(verify_reference_points(loaded, bad_refs, tolerance_px=1.0)['passed'])

    @unittest.skipUnless(importlib.util.find_spec('cv2') and importlib.util.find_spec('numpy'),
                         '需要 cv2 与 numpy 以运行灰度拼图与 #188 定位回放校验')
    def test_ground_loading_tamper_protection_real_tracker_and_dev_pack_export(self):
        import cv2
        import numpy as np
        from src.daily_flow.modules.exploration.locate import GROUND, Matcher, MinimapSpec, Rules, Tracker
        from src.daily_flow.modules.exploration.replay import Look, render

        # 1. 导入合成资源并用 #188 真实 Matcher + Tracker 回放定位
        mgr = MapResourceManager(self.store)
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'tracker_pack',
            resource_id='synth:tracker_v1',
            region_id='linhe',
            supported=True,
            seed=19,
            tile_size=(128, 128),
            rows=2,
            cols=2,
        )
        loaded = mgr.import_pack(pack_dir)
        ground = load_resource_ground(loaded)
        self.assertEqual(ground.shape, (256, 256))

        spec = MinimapSpec(scale=1.0, outer=36.0, inner=4.0, rotates=False)
        matcher = Matcher(ground, spec, Rules(confirm_frames=2))
        tracker = Tracker(matcher)
        rng = np.random.default_rng(3)
        truth = (128.0, 128.0, 0.0)
        fix = None
        for i in range(3):
            crop = render(ground, spec, truth, Look(noise=2.0, blur=0.3, icons=2), rng=rng)
            fix = tracker.observe(crop, 1.0 + i * 0.2, floor=GROUND)
        self.assertTrue(fix.confirmed)
        self.assertTrue(tracker.is_current(fix, 1.45))
        err = ((fix.position[0] - truth[0]) ** 2 + (fix.position[1] - truth[1]) ** 2) ** 0.5
        self.assertLess(err, 2.0)

        # 2. 导入后磁盘分块被篡改：load_resource_ground 报错并立即作废真实 Tracker 的旧位置
        any_tile = next(iter(loaded.tile_paths.values()))
        any_tile.write_bytes(any_tile.read_bytes() + b'tampered')
        with self.assertRaises(ResourceError) as ctx:
            load_resource_ground(loaded, tracker=tracker)
        self.assertEqual(ctx.exception.code, 'corrupt')
        self.assertFalse(tracker.locked)
        self.assertFalse(tracker.is_current(fix, 1.45))

        # 3. 模拟本机开发资料包（纯合成 PNG）离线导出为标准资源包，验证默认全部未标为支持且无路径泄露
        dev_root = self.tmp / f'资料_{DEFAULT_COORD_VERSION}'
        tables = dev_root.joinpath(*dev_pack.TABLES)
        images = dev_root.joinpath(*dev_pack.IMAGES)
        tables.mkdir(parents=True)
        images.mkdir(parents=True)
        (tables / 'c_maptable__0a1b_0.json').write_text(json.dumps({
            'Rows': {
                '1': {
                    'TileSheetName': 'c_maptile_sp',
                    'MapImagePath': '/Game/Map/Part_%d.Part_%d',
                    'TileSize': ['FVector2D', '64', '64'],
                    'MapCenterPosInWorld': ['FVector', '1000', '2000', '0'],
                    'PixelSizeRate': '39.0625',
                    'TileRowNum': '4',
                    'TileColNum': '4',
                }
            }
        }), encoding='utf-8')
        (tables / 'c_maptile_sp__0a1b_0.json').write_text(json.dumps({
            'Rows': {
                '1': {'ID': 1, 'ID_1': [11], 'ID_2': [12]},
                '2': {'ID': 2, 'ID_1': [21], 'ID_2': [22]},
            }
        }), encoding='utf-8')
        (tables / 'c_mapregioninfo_sp__0a1b_0.json').write_text(json.dumps({
            'Rows': {
                '100001001001': {'ID': 100001001001, 'TileIDList': [11, 12, 21, 22]},
            }
        }), encoding='utf-8')
        for tid in (11, 12, 21, 22):
            img = np.full((64, 64, 3), tid * 5, dtype=np.uint8)
            (images / f'Part_{tid}__0a1b_0.png').write_bytes(cv2.imencode('.png', img)[1].tobytes())

        mgr2 = MapResourceManager(self.tmp / 'dev_export_store')
        exported = mgr2.import_from_dev_pack(dev_root, region_ids=('100001001001',))
        self.assertFalse(exported.manifest.redistributable)
        self.assertEqual(exported.manifest.supported_regions, ())  # 未实测区域默认不可标为支持
        self.assertEqual(exported.grid.size, (128, 128))
        manifest_text = (exported.root / MANIFEST_NAME).read_text(encoding='utf-8')
        self.assertNotIn(str(self.tmp), manifest_text)
        self.assertNotIn(self.tmp.name, manifest_text)

    def test_cli_end_to_end_and_error_redaction(self):
        def run_cli(*args):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(['--store', str(self.store), *[str(a) for a in args]])
            return code, out.getvalue(), err.getvalue()

        code, out, err = run_cli('status')
        self.assertEqual((code, err), (0, ''))
        self.assertEqual(json.loads(out)['code'], 'missing')

        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'cli_pack',
            resource_id='synth:cli_v1',
            region_id='linhe',
            supported=True,
        )
        code, out, _ = run_cli('verify', pack_dir)
        self.assertEqual((code, json.loads(out)['valid']), (0, True))

        code, out, _ = run_cli('import', pack_dir)
        self.assertEqual((code, json.loads(out)['imported']), (0, True))
        self.assertNotIn(str(self.tmp), out)

        # 1. 仅含资源引用、没有有效路线段的文件：资源兼容但绝不允许移动
        ref_only_file = self.tmp / 'ref_only_route.json'
        ref_only_file.write_text(json.dumps({
            'schema_version': 1,
            'resource': {
                'resource_id': 'synth:cli_v1',
                'coord_version': DEFAULT_COORD_VERSION,
                'coord_system': COORD_SYSTEM_MAP_PX,
                'map_id': 'main',
                'region_id': 'linhe',
                'floor': GROUND_FLOOR,
            },
        }), encoding='utf-8')
        code, out, _ = run_cli('check-route', ref_only_file)
        rep_only = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(rep_only['compatible'])
        self.assertTrue(rep_only['resource_compatible'])
        self.assertFalse(rep_only['route_valid'])
        self.assertFalse(rep_only['can_view_route'])
        self.assertFalse(rep_only['can_move'])
        self.assertEqual(rep_only['code'], 'missing_route')

        # 2. 完整有效路线正例：资源兼容 + 路线有效 + 已核验分区 -> 允许移动
        valid_route = _build_valid_route(resource_id='synth:cli_v1', region_id='linhe')
        route_file = self.tmp / 'sample_route.json'
        route_file.write_text(json.dumps(route_to_dict(valid_route), ensure_ascii=False), encoding='utf-8')
        code, out, _ = run_cli('check-route', route_file)
        rep = json.loads(out)
        self.assertEqual(
            (code, rep['compatible'], rep['resource_compatible'], rep['route_valid'],
             rep['region_verified'], rep['can_view_route'], rep['can_move'], rep['code']),
            (0, True, True, True, True, True, True, 'ok'),
        )

        # 3. 导入第二份未核验资源并 activate 切换后复查：--allow-unverified-region 仅诊断，绝不放行移动
        unv_pack = write_synthetic_resource_pack(
            self.tmp / 'cli_pack_unv',
            resource_id='synth:cli_unv_v1',
            region_id='linhe',
            supported=False,
        )
        code, out, _ = run_cli('import', '--no-activate', unv_pack)
        self.assertEqual((code, json.loads(out)['imported']), (0, True))
        code, out, _ = run_cli('activate', 'synth:cli_unv_v1')
        self.assertEqual((code, json.loads(out)['activated']), (0, True))
        unv_route_file = self.tmp / 'unv_route.json'
        unv_route_file.write_text(
            json.dumps(route_to_dict(_build_valid_route(resource_id='synth:cli_unv_v1', region_id='linhe'))),
            encoding='utf-8',
        )
        code, out, _ = run_cli('check-route', '--allow-unverified-region', unv_route_file)
        rep_diag = json.loads(out)
        self.assertEqual(
            (code, rep_diag['compatible'], rep_diag['route_valid'],
             rep_diag['region_verified'], rep_diag['can_view_route'], rep_diag['can_move'], rep_diag['code']),
            (0, True, True, False, True, False, 'unverified_region'),
        )

        # 4. 重复 JSON 键的坏路线文件被拒绝且不泄露路径
        dup_route_file = self.tmp / 'dup_route.json'
        dup_route_file.write_text('{"schema_version": 1, "schema_version": 1}', encoding='utf-8')
        code, out, err = run_cli('check-route', dup_route_file)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('[corrupt]', err)
        self.assertNotIn(self.tmp.name, err)

        code, out, _ = run_cli('remove', 'synth:cli_unv_v1')
        self.assertEqual((code, json.loads(out)['removed']), (0, True))
        code, out, _ = run_cli('remove', 'synth:cli_v1')
        self.assertEqual((code, json.loads(out)['removed']), (0, True))

        # 异常时不泄露本机路径
        with patch.object(cli.res, 'verify_resource_dir', side_effect=PermissionError(13, 'denied', str(self.tmp))):
            code, out, err = run_cli('verify', pack_dir)
        self.assertEqual((code, out), (2, ''))
        self.assertIn('意外错误', err)
        self.assertNotIn(self.tmp.name, err)

    def test_import_pack_rollback_when_write_index_fails_after_directory_replace(self):
        # 1. 更新已有资源：新目录已替换 final_dir 后 _write_index 失败 -> 必须恢复原目录与原索引，且无备份残留
        mgr = MapResourceManager(self.store)
        v1_pack = write_synthetic_resource_pack(
            self.tmp / 'rollback_v1',
            resource_id='synth:linhe_ground_v1',
            name='旧版临河底图',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=True,
            seed=1,
        )
        loaded_v1 = mgr.import_pack(v1_pack)
        old_index = (self.store / 'index.json').read_text(encoding='utf-8')
        old_root = loaded_v1.root
        old_manifest = (old_root / MANIFEST_NAME).read_text(encoding='utf-8')
        old_digests = dict(loaded_v1.tile_digests)

        v2_pack = write_synthetic_resource_pack(
            self.tmp / 'rollback_v2',
            resource_id='synth:linhe_ground_v1',
            name='新版临河底图',
            coord_version='20261231_000000',
            region_id='linhe',
            supported=True,
            seed=77,
        )
        saw_replaced_new = []

        def fail_update_index(_data):
            # 确认此时新目录已经替换进 final_dir
            cur_manifest = json.loads((old_root / MANIFEST_NAME).read_text(encoding='utf-8'))
            saw_replaced_new.append(cur_manifest['name'])
            raise ResourceError('unreadable', '模拟更新写索引失败')

        with patch.object(mgr, '_write_index', side_effect=fail_update_index):
            with self.assertRaises(ResourceError) as ctx:
                mgr.import_pack(v2_pack)
        self.assertEqual(ctx.exception.code, 'unreadable')
        self.assertEqual(saw_replaced_new, ['新版临河底图'])
        self.assertEqual((self.store / 'index.json').read_text(encoding='utf-8'), old_index)
        self.assertEqual((old_root / MANIFEST_NAME).read_text(encoding='utf-8'), old_manifest)
        self.assertEqual(sorted(p.name for p in (self.store / 'packs').iterdir()), [old_root.name])
        restored = mgr.load_active(region_id='linhe', require_supported_region=True)
        self.assertEqual(restored.manifest.name, '旧版临河底图')
        self.assertEqual(restored.manifest.coord_version, DEFAULT_COORD_VERSION)
        self.assertEqual(restored.tile_digests, old_digests)
        self.assertTrue(mgr.status(expected_coord_version=DEFAULT_COORD_VERSION).ready)

        # 2. 已有资源 A 时首次导入另一资源 B，新目录写入后写索引失败 -> 清理未登记的 B 目录，保留 A 与原索引
        before_packs = sorted(p.name for p in (self.store / 'packs').iterdir())
        pack_b = write_synthetic_resource_pack(
            self.tmp / 'rollback_second_pack',
            resource_id='synth:second_pack_v1',
            name='第二份资源',
            seed=33,
        )
        saw_second_dir = []

        def fail_second_index(_data):
            saw_second_dir.append(len(list((self.store / 'packs').iterdir())))
            raise ResourceError('unreadable', '模拟追加写索引失败')

        with patch.object(mgr, '_write_index', side_effect=fail_second_index):
            with self.assertRaises(ResourceError):
                mgr.import_pack(pack_b)
        self.assertEqual(saw_second_dir, [2])
        self.assertEqual(sorted(p.name for p in (self.store / 'packs').iterdir()), before_packs)
        self.assertEqual((self.store / 'index.json').read_text(encoding='utf-8'), old_index)
        self.assertEqual(mgr.status().active_resource_id, 'synth:linhe_ground_v1')

        # 3. 干净目录首次导入：新目录落位后 _write_index 失败 -> 不留下未登记的新目录
        fresh_store = self.tmp / 'fresh_fail_store'
        mgr_fresh = MapResourceManager(fresh_store)
        first_pack = write_synthetic_resource_pack(
            self.tmp / 'rollback_first_only',
            resource_id='synth:first_only_v1',
            name='首次导入资源',
            seed=12,
        )
        saw_first_dir = []

        def fail_first_index(_data):
            saw_first_dir.append(sorted(p.name for p in (fresh_store / 'packs').iterdir()))
            raise OSError('模拟首次写索引磁盘错误')

        with patch.object(mgr_fresh, '_write_index', side_effect=fail_first_index):
            with self.assertRaises(OSError):
                mgr_fresh.import_pack(first_pack)
        self.assertEqual(len(saw_first_dir), 1)
        self.assertEqual(len(saw_first_dir[0]), 1)
        self.assertEqual(list((fresh_store / 'packs').iterdir()), [])
        self.assertFalse((fresh_store / 'index.json').exists())
        st_fresh = mgr_fresh.status()
        self.assertFalse(st_fresh.ready)
        self.assertEqual(st_fresh.code, 'missing')
        self.assertEqual(mgr_fresh.list_installed(), ())

    def test_integration_with_401_three_column_resource_and_backtrack_route(self):
        from src.daily_flow.modules.exploration.route import (
            RouteStore,
            is_traversable,
            route_has_backtrack,
            route_to_dict,
        )
        from src.daily_flow.modules.exploration.route_recorder import (
            RouteEditorSession,
            synthetic_backtrack_scenario,
        )

        # 按真实便携包结构 data/apps/ok-sp/working/configs/ 模拟存放资源与路线
        working_dir = self.tmp / 'ok-sp' / 'data' / 'apps' / 'ok-sp' / 'working'
        portable_store = working_dir / 'configs' / 'map_resources'
        route_store = RouteStore(working_dir / 'configs' / 'routes')

        scenario = synthetic_backtrack_scenario()
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'three_col_pack',
            resource_id=scenario.resource.resource_id,
            coord_version=scenario.resource.coord_version,
            region_id=scenario.resource.region_id,
            supported=True,
            tile_size=(128, 128),
            rows=2,
            cols=3,
            units_per_px=scenario.resource.units_per_px,
            seed=23,
        )
        mgr = MapResourceManager(portable_store)
        loaded = mgr.import_pack(pack_dir)
        self.assertEqual(loaded.grid.size, (384, 256))
        self.assertEqual(len(loaded.manifest.tiles), 6)

        # 用 #401 路线编辑器会话录制三段含折返路线并保存
        session = RouteEditorSession(
            route_store,
            expected_coord_version=loaded.manifest.coord_version,
            expected_resource_id=loaded.manifest.resource_id,
            expected_region_id=scenario.resource.region_id,
            expected_units_per_px=loaded.manifest.units_per_px,
        )
        session.new_route('临河三列联调折返路线', scenario.resource, scenario.start, route_id='linhe_3col_demo')
        for label, fixes in scenario.segment_sequences:
            session.begin_record_next(name=label, grid=loaded.grid)
            session.feed_fixes(fixes)
            session.finish_record()
        for stop in scenario.default_stops:
            session.add_stop(
                stop.name, stop.action, stop.u, stop.v,
                stop_id=stop.stop_id, segment_id=stop.segment_id,
                point_index=stop.point_index, note=stop.note,
            )
        saved_name = session.save()
        reopened = session.reopen()

        self.assertTrue(route_has_backtrack(reopened))
        self.assertTrue(is_traversable(
            reopened,
            expected_coord_version=loaded.manifest.coord_version,
            expected_resource_id=loaded.manifest.resource_id,
            expected_region_id=scenario.resource.region_id,
            expected_units_per_px=loaded.manifest.units_per_px,
        ))

        # 核对全路线起点、轨迹点与停靠点全部落在 3 列地图有效范围内，且横跨 0/1/2 三列
        region_tiles = set(loaded.manifest.regions[scenario.resource.region_id].tile_ids)
        touched_cols = set()
        refs = []
        coords = [(reopened.start.u, reopened.start.v)]
        coords.extend((pt.u, pt.v) for seg in reopened.segments for pt in seg.points)
        coords.extend((st.u, st.v) for st in reopened.stops)
        for u, v in coords:
            hit = loaded.grid.map_to_tile(u, v)
            self.assertIsNotNone(hit, f'路线坐标 ({u}, {v}) 超出三列地图范围')
            row, col, _, _ = hit
            self.assertIn(loaded.grid.tiles[(row, col)], region_tiles)
            touched_cols.add(col)
            wx, wy = loaded.grid.map_to_world(u, v)
            refs.append({
                'world_x': wx,
                'world_y': wy,
                'expected_u': u,
                'expected_v': v,
                'region_id': scenario.resource.region_id,
            })
        self.assertEqual(touched_cols, {0, 1, 2})
        summary = verify_reference_points(loaded, refs, tolerance_px=0.01)
        self.assertTrue(summary['passed'])
        self.assertEqual(summary['max_error_px'], 0.0)

        # #389 与 #401 路线字典及 CLI check-route 双向兼容校验
        rep = mgr.check_route(route_to_dict(reopened), require_supported_region=True)
        self.assertTrue((rep.compatible, rep.can_move, rep.can_view_route) == (True, True, True))
        self.assertEqual(rep.code, 'ok')

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(['--store', str(portable_store), 'check-route', str(route_store.root / saved_name)])
        self.assertEqual((code, err.getvalue()), (0, ''))
        cli_rep = json.loads(out.getvalue())
        self.assertTrue(cli_rep['compatible'])
        self.assertTrue(cli_rep['can_move'])

        # 切换到未核验分区的三列资源时：禁止移动，保留查看并作废定位
        unverified_pack = write_synthetic_resource_pack(
            self.tmp / 'three_col_unverified',
            resource_id=scenario.resource.resource_id,
            coord_version=scenario.resource.coord_version,
            region_id=scenario.resource.region_id,
            supported=False,
            tile_size=(128, 128),
            rows=2,
            cols=3,
            units_per_px=scenario.resource.units_per_px,
            seed=23,
        )
        mgr.import_pack(unverified_pack)
        tr = _DummyTracker()
        rep_block = mgr.check_route(route_to_dict(reopened), require_supported_region=True, tracker=tr)
        self.assertFalse(rep_block.can_move)
        self.assertTrue(rep_block.can_view_route)
        self.assertEqual(rep_block.code, 'unverified_region')
        self.assertFalse(tr.locked)

    @unittest.skipUnless(importlib.util.find_spec('cv2') and importlib.util.find_spec('numpy'),
                         '需要 cv2 与 numpy 以运行三列灰度拼图与 #401/#188 Tracker 联调')
    def test_integration_with_401_three_column_ground_and_real_tracker(self):
        from src.daily_flow.modules.exploration.route import segment_has_backtrack
        from src.daily_flow.modules.exploration.route_recorder import (
            SegmentRecorder,
            synthetic_fixes_from_tracker,
        )

        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'three_col_tracker_pack',
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=True,
            tile_size=(128, 128),
            rows=2,
            cols=3,
            seed=29,
        )
        mgr = MapResourceManager(self.store)
        loaded = mgr.import_pack(pack_dir)
        ground = load_resource_ground(loaded)
        self.assertEqual(ground.shape, (256, 384))

        waypoints = [(110.0, 160.0), (220.0, 150.0), (295.0, 150.0), (225.0, 165.0)]
        fixes, _ = synthetic_fixes_from_tracker(waypoints, ground=ground, seed=29, step_px=5.0)
        rec = SegmentRecorder('seg_3col', name='三列底图真实Tracker折返段', min_sample_step_px=3.0, grid=loaded.grid)
        for fix in fixes:
            rec.feed(fix)
        seg = rec.build()
        self.assertFalse(seg.interrupted)
        self.assertTrue(segment_has_backtrack(seg))
        cols_hit = {loaded.grid.map_to_tile(pt.u, pt.v)[1] for pt in seg.points}
        self.assertEqual(cols_hit, {0, 1, 2})

    def test_resource_only_and_broken_routes_never_allow_move_and_invalidate_tracker(self):
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'guard_ok_pack',
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=True,
        )
        loaded = verify_resource_dir(pack_dir)
        valid_route = _build_valid_route()

        # 1. 仅资源引用（无有效路线段）：资源兼容但不可预览、结构无效、禁止移动且必须作废旧定位
        ref_only_cases = [
            ('ResourceReference', ResourceReference('synth:linhe_ground_v1', DEFAULT_COORD_VERSION, 'linhe', GROUND_FLOOR, units_per_px=39.0625)),
            ('MapResourceRef', valid_route.resource),
            ('纯引用 dict', valid_route.resource.to_dict()),
            ('仅 schema_version+resource 无段', {'schema_version': 1, 'resource': valid_route.resource.to_dict()}),
        ]
        for label, payload in ref_only_cases:
            with self.subTest(label=label):
                tr = _DummyTracker()
                rep = check_route_compatibility(payload, loaded, tracker=tr)
                self.assertTrue(rep.compatible)
                self.assertTrue(rep.resource_compatible)
                self.assertTrue(rep.region_verified)
                self.assertFalse(rep.route_valid)
                self.assertFalse(rep.can_view_route)
                self.assertFalse(rep.can_move)
                self.assertEqual(rep.code, 'missing_route')
                self.assertFalse(tr.locked)
                self.assertEqual(tr.lost_reasons, ['external'])

        # 2. 空路线、断段、中断段、单段过短、坐标越界：可预览用于修复，但严禁移动并作废旧定位
        empty_route = Route(
            name='空草稿',
            resource=valid_route.resource,
            start=valid_route.start,
            segments=(),
            route_id='empty_demo',
        )
        interrupted_seg = RouteSegment(
            'seg_1',
            (RoutePoint(40.0, 60.0, stamp=1.0), RoutePoint(60.0, 60.0, stamp=1.5)),
            name='中断段',
            interrupted=True,
            interrupt_reason='no_match',
        )
        interrupted_route = Route(
            name='中断路线',
            resource=valid_route.resource,
            start=valid_route.start,
            segments=(interrupted_seg,),
            route_id='interrupted_demo',
        )
        disconnected_route = Route(
            name='断段路线',
            resource=valid_route.resource,
            start=valid_route.start,
            segments=(
                valid_route.segments[0],
                RouteSegment('seg_far', (RoutePoint(160.0, 160.0, stamp=3.0), RoutePoint(175.0, 160.0, stamp=3.5))),
            ),
            route_id='disconnected_demo',
        )
        short_route = Route(
            name='单点段路线',
            resource=valid_route.resource,
            start=valid_route.start,
            segments=(RouteSegment('seg_one', (RoutePoint(40.0, 60.0, stamp=1.0),)),),
            route_id='short_demo',
        )
        oob_route = Route(
            name='越界路线',
            resource=valid_route.resource,
            start=RoutePoint(40.0, 60.0, stamp=1.0),
            segments=(
                RouteSegment(
                    'seg_oob',
                    (
                        RoutePoint(40.0, 60.0, stamp=1.0),
                        RoutePoint(60.0, 60.0, stamp=1.5),
                    ),
                ),
            ),
            route_id='oob_demo',
        )
        oob_dict = route_to_dict(oob_route)
        oob_dict['start'] = {'u': 400.0, 'v': 60.0}
        oob_dict['segments'][0]['points'] = [{'u': 400.0, 'v': 60.0}, {'u': 410.0, 'v': 60.0}]

        for label, payload, expected_code in (
            ('空路线', route_to_dict(empty_route), 'empty_route'),
            ('中断段路线', route_to_dict(interrupted_route), 'segment_interrupted'),
            ('断段路线', route_to_dict(disconnected_route), 'segment_disconnected'),
            ('单点段路线', route_to_dict(short_route), 'segment_too_short'),
            ('坐标越界路线', oob_dict, 'route_out_of_region'),
        ):
            with self.subTest(label=label):
                tr = _DummyTracker()
                rep = check_route_compatibility(payload, loaded, tracker=tr)
                self.assertTrue(rep.compatible)
                self.assertTrue(rep.can_view_route)
                self.assertFalse(rep.route_valid)
                self.assertFalse(rep.can_move)
                self.assertEqual(rep.code, expected_code)
                self.assertFalse(tr.locked)

        # 3. 路线本体格式损坏（如含 raw_inputs 或不支持的 schema_version）：资源兼容但路线不可预览且禁止移动
        bad_ver_dict = dict(route_to_dict(valid_route), schema_version=99)
        tr_ver = _DummyTracker()
        rep_ver = check_route_compatibility(bad_ver_dict, loaded, tracker=tr_ver)
        self.assertTrue(rep_ver.compatible)
        self.assertFalse(rep_ver.can_view_route)
        self.assertFalse(rep_ver.route_valid)
        self.assertFalse(rep_ver.can_move)
        self.assertEqual(rep_ver.code, 'route_version')
        self.assertFalse(tr_ver.locked)

        raw_input_dict = dict(route_to_dict(valid_route), raw_inputs=['W'])
        tr_raw = _DummyTracker()
        rep_raw = check_route_compatibility(raw_input_dict, loaded, tracker=tr_raw)
        self.assertTrue(rep_raw.compatible)
        self.assertFalse(rep_raw.can_view_route)
        self.assertFalse(rep_raw.route_valid)
        self.assertFalse(rep_raw.can_move)
        self.assertEqual(rep_raw.code, 'route_invalid')
        self.assertFalse(tr_raw.locked)

    def test_bad_reference_parse_failure_always_invalidates_tracker(self):
        mgr = MapResourceManager(self.store)
        pack_dir = write_synthetic_resource_pack(
            self.tmp / 'bad_ref_pack',
            resource_id='synth:linhe_ground_v1',
            region_id='linhe',
            supported=True,
        )
        loaded = mgr.import_pack(pack_dir)

        bad_inputs = [
            ('非对象 int', 123, 'invalid'),
            ('None', None, 'invalid'),
            ('空字典', {}, 'invalid'),
            ('resource 非对象', {'schema_version': 1, 'resource': 'bad'}, 'invalid'),
            ('内嵌 tiles', {'resource_id': 'synth:linhe_ground_v1', 'coord_version': DEFAULT_COORD_VERSION, 'region_id': 'linhe', 'tiles': []}, 'invalid'),
            ('顶层内嵌 image_base64', {'schema_version': 1, 'image_base64': 'abc', 'resource': _build_valid_route().resource.to_dict()}, 'invalid'),
            ('绝对路径 resource_id', {'resource_id': r'C:\dev\pack', 'coord_version': DEFAULT_COORD_VERSION, 'region_id': 'linhe'}, 'unsafe'),
            ('路径穿越 region_id', {'resource_id': 'synth:linhe_ground_v1', 'coord_version': DEFAULT_COORD_VERSION, 'region_id': '../linhe'}, 'unsafe'),
            ('非法比例', {'resource_id': 'synth:linhe_ground_v1', 'coord_version': DEFAULT_COORD_VERSION, 'region_id': 'linhe', 'units_per_px': -5.0}, 'invalid'),
        ]
        for label, bad, expected_code in bad_inputs:
            with self.subTest(direct=label):
                tr = _DummyTracker()
                with self.assertRaises(ResourceError) as ctx:
                    check_route_compatibility(bad, loaded, tracker=tr)
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertFalse(tr.locked)
                self.assertEqual(tr.lost_reasons, ['external'])

            with self.subTest(manager=label):
                tr_mgr = _DummyTracker()
                with self.assertRaises(ResourceError) as ctx:
                    mgr.check_route(bad, tracker=tr_mgr)
                self.assertEqual(ctx.exception.code, expected_code)
                self.assertFalse(tr_mgr.locked)
                self.assertEqual(tr_mgr.lost_reasons, ['external'])

        # 未安装地图资源时，坏引用同样先作废旧定位并拒绝
        empty_mgr = MapResourceManager(self.tmp / 'empty_store')
        tr_empty = _DummyTracker()
        with self.assertRaises(ResourceError) as ctx:
            empty_mgr.check_route({'resource_id': 'x', 'tiles': []}, tracker=tr_empty)
        self.assertEqual(ctx.exception.code, 'invalid')
        self.assertFalse(tr_empty.locked)

    def test_diagnostic_mode_unverified_region_never_allows_move_and_switch_recheck(self):
        mgr = MapResourceManager(self.store)
        pack_v1 = write_synthetic_resource_pack(
            self.tmp / 'pack_verified_v1',
            resource_id='synth:linhe_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=True,
            seed=5,
        )
        pack_unverified = write_synthetic_resource_pack(
            self.tmp / 'pack_unverified_v1',
            resource_id='synth:linhe_unv',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            supported=False,
            seed=6,
        )
        pack_v2 = write_synthetic_resource_pack(
            self.tmp / 'pack_verified_v2',
            resource_id='synth:linhe_v1',
            coord_version='20270101_000000',
            region_id='linhe',
            supported=True,
            seed=7,
        )

        # 1. 导入已核验 v1 -> 完整有效路线正例允许移动，且不误作废已确认定位
        mgr.import_pack(pack_v1)
        valid_v1 = _build_valid_route(resource_id='synth:linhe_v1', region_id='linhe')
        tr_ok = _DummyTracker()
        rep_ok = mgr.check_route(route_to_dict(valid_v1), require_supported_region=True, tracker=tr_ok)
        self.assertEqual(
            (rep_ok.compatible, rep_ok.resource_compatible, rep_ok.route_valid,
             rep_ok.region_verified, rep_ok.can_view_route, rep_ok.can_move, rep_ok.code),
            (True, True, True, True, True, True, 'ok'),
        )
        self.assertTrue(tr_ok.locked)

        # 2. 导入未核验资源（先不激活）不影响当前已激活 v1；随后 set_active 切换必须作废旧定位
        mgr.import_pack(pack_unverified, activate=False)
        self.assertTrue(mgr.check_route(valid_v1).can_move)

        tr_switch = _DummyTracker()
        mgr.set_active('synth:linhe_unv', tracker=tr_switch)
        self.assertFalse(tr_switch.locked)

        # 3. 切换后复查原 v1 路线：资源标识不匹配，禁止移动并作废定位，但路线仍可预览
        tr_mismatch = _DummyTracker()
        rep_mismatch = mgr.check_route(valid_v1, tracker=tr_mismatch)
        self.assertFalse(rep_mismatch.compatible)
        self.assertTrue(rep_mismatch.can_view_route)
        self.assertFalse(rep_mismatch.can_move)
        self.assertEqual(rep_mismatch.code, 'resource_mismatch')
        self.assertFalse(tr_mismatch.locked)

        # 4. 诊断模式（require_supported_region=False）检查匹配未核验分区的完整有效路线：
        #    资源兼容且路线有效、可预览，但绝不能放行移动且必须作废旧定位
        valid_unv = _build_valid_route(resource_id='synth:linhe_unv', region_id='linhe')
        tr_diag = _DummyTracker()
        rep_diag = mgr.check_route(valid_unv, require_supported_region=False, tracker=tr_diag)
        self.assertTrue(rep_diag.compatible)
        self.assertTrue(rep_diag.resource_compatible)
        self.assertTrue(rep_diag.route_valid)
        self.assertFalse(rep_diag.region_verified)
        self.assertTrue(rep_diag.can_view_route)
        self.assertFalse(rep_diag.can_move)
        self.assertEqual(rep_diag.code, 'unverified_region')
        self.assertFalse(tr_diag.locked)

        # 诊断模式下仅传资源引用（缺路线段）：同样绝不能放行移动
        tr_diag_ref = _DummyTracker()
        rep_diag_ref = mgr.check_route(valid_unv.resource, require_supported_region=False, tracker=tr_diag_ref)
        self.assertTrue(rep_diag_ref.compatible)
        self.assertFalse(rep_diag_ref.route_valid)
        self.assertFalse(rep_diag_ref.region_verified)
        self.assertFalse(rep_diag_ref.can_move)
        self.assertFalse(tr_diag_ref.locked)

        # 5. 切回 synth:linhe_v1 并覆盖导入新坐标版本 v2 后复查：版本不匹配，禁止沿用旧定位移动
        tr_back = _DummyTracker()
        mgr.set_active('synth:linhe_v1', tracker=tr_back)
        self.assertFalse(tr_back.locked)
        self.assertTrue(mgr.check_route(valid_v1).can_move)

        tr_upgrade = _DummyTracker()
        mgr.import_pack(pack_v2, tracker=tr_upgrade)
        self.assertFalse(tr_upgrade.locked)

        tr_ver = _DummyTracker()
        rep_ver = mgr.check_route(valid_v1, tracker=tr_ver)
        self.assertFalse(rep_ver.compatible)
        self.assertTrue(rep_ver.can_view_route)
        self.assertFalse(rep_ver.can_move)
        self.assertEqual(rep_ver.code, 'version')
        self.assertFalse(tr_ver.locked)

        # 匹配新版本 v2 的完整有效路线恢复允许移动
        valid_v2 = _build_valid_route(resource_id='synth:linhe_v1', coord_version='20270101_000000', region_id='linhe')
        tr_v2 = _DummyTracker()
        rep_v2 = mgr.check_route(valid_v2, tracker=tr_v2)
        self.assertTrue(rep_v2.can_move)
        self.assertEqual(rep_v2.code, 'ok')
        self.assertTrue(tr_v2.locked)

    @unittest.skipUnless(importlib.util.find_spec('cv2') and importlib.util.find_spec('numpy'),
                         '需要 cv2 与 numpy 以验证真实 Tracker 失锁联动')
    def test_real_tracker_invalidated_on_bad_ref_missing_segments_and_diagnostic_unverified(self):
        import numpy as np
        from src.daily_flow.modules.exploration.locate import GROUND, Matcher, MinimapSpec, Rules, Tracker
        from src.daily_flow.modules.exploration.replay import Look, render

        def lock_tracker(loaded_res):
            ground = load_resource_ground(loaded_res)
            spec = MinimapSpec(scale=1.0, outer=36.0, inner=4.0, rotates=False)
            tracker = Tracker(Matcher(ground, spec, Rules(confirm_frames=2)))
            rng = np.random.default_rng(11)
            fix = None
            for i in range(3):
                crop = render(ground, spec, (128.0, 128.0, 0.0), Look(noise=1.5, blur=0.2, icons=1), rng=rng)
                fix = tracker.observe(crop, 1.0 + i * 0.2, floor=GROUND)
            self.assertTrue(fix.confirmed)
            self.assertTrue(tracker.is_current(fix, 1.45))
            return tracker, fix

        pack_ok = write_synthetic_resource_pack(self.tmp / 'real_tr_ok', resource_id='synth:tr_ok', supported=True, seed=31)
        loaded_ok = verify_resource_dir(pack_ok)

        # 坏引用抛错 -> 真实 Tracker 立即失锁、epoch 递增、旧 fix 不再有效
        tr1, fix1 = lock_tracker(loaded_ok)
        old_epoch1 = tr1.epoch
        with self.assertRaises(ResourceError):
            check_route_compatibility({'resource_id': 'synth:tr_ok', 'tiles': []}, loaded_ok, tracker=tr1)
        self.assertFalse(tr1.locked)
        self.assertFalse(tr1.is_current(fix1, 1.45))
        self.assertGreater(tr1.epoch, old_epoch1)

        # 只有资源引用无路线段 -> 真实 Tracker 失锁
        tr2, fix2 = lock_tracker(loaded_ok)
        rep2 = check_route_compatibility({'schema_version': 1, 'resource': _build_valid_route(resource_id='synth:tr_ok').resource.to_dict()}, loaded_ok, tracker=tr2)
        self.assertFalse(rep2.can_move)
        self.assertFalse(tr2.locked)
        self.assertFalse(tr2.is_current(fix2, 1.45))

        # 诊断模式未核验区域 -> 真实 Tracker 失锁
        pack_unv = write_synthetic_resource_pack(self.tmp / 'real_tr_unv', resource_id='synth:tr_unv', supported=False, seed=32)
        loaded_unv = verify_resource_dir(pack_unv)
        tr3, fix3 = lock_tracker(loaded_unv)
        rep3 = check_route_compatibility(
            _build_valid_route(resource_id='synth:tr_unv'),
            loaded_unv,
            require_supported_region=False,
            tracker=tr3,
        )
        self.assertFalse(rep3.can_move)
        self.assertFalse(tr3.locked)
        self.assertFalse(tr3.is_current(fix3, 1.45))

        # 完整有效路线 + 已核验支持资源 -> 真实 Tracker 保持有效
        tr4, fix4 = lock_tracker(loaded_ok)
        rep4 = check_route_compatibility(_build_valid_route(resource_id='synth:tr_ok'), loaded_ok, tracker=tr4)
        self.assertTrue(rep4.can_move)
        self.assertTrue(tr4.locked)
        self.assertTrue(tr4.is_current(fix4, 1.45))


if __name__ == '__main__':
    unittest.main()
