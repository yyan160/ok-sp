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
    check_route_compatibility,
    load_manifest,
    load_resource_ground,
    verify_reference_points,
    verify_resource_dir,
    write_synthetic_resource_pack,
)
from tools import map_resource as cli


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

        # 未验证区域：路线基础信息可查看，但严格阻止移动并作废定位
        ref = ResourceReference(
            resource_id='synth:linhe_ground_v1',
            coord_version=DEFAULT_COORD_VERSION,
            region_id='linhe',
            floor=GROUND_FLOOR,
            units_per_px=39.0625,
        )
        t1 = _DummyTracker()
        rep_unverified = check_route_compatibility(ref, loaded, require_supported_region=True, tracker=t1)
        self.assertFalse(rep_unverified.compatible)
        self.assertFalse(rep_unverified.can_move)
        self.assertTrue(rep_unverified.can_view_route)
        self.assertEqual(rep_unverified.code, 'unverified_region')
        self.assertFalse(t1.locked)

        # 错误分区、坐标版本不匹配、资源标识不匹配、比例不匹配、非地面楼层均阻断移动但保留路线可读
        for label, bad_ref, expected_code in (
            ('错误分区', ResourceReference('synth:linhe_ground_v1', DEFAULT_COORD_VERSION, 'unknown_region'), 'region'),
            ('坐标版本不匹配', ResourceReference('synth:linhe_ground_v1', '20250101_000000', 'linhe'), 'version'),
            ('资源标识不匹配', ResourceReference('synth:other_v2', DEFAULT_COORD_VERSION, 'linhe'), 'resource_mismatch'),
            ('比例不匹配', ResourceReference('synth:linhe_ground_v1', DEFAULT_COORD_VERSION, 'linhe', units_per_px=50.0), 'scale_mismatch'),
            ('非地面楼层', ResourceReference('synth:linhe_ground_v1', DEFAULT_COORD_VERSION, 'linhe', floor='upper_1'), 'floor'),
        ):
            with self.subTest(label=label):
                tr = _DummyTracker()
                rep = check_route_compatibility(bad_ref, loaded, require_supported_region=False, tracker=tr)
                self.assertFalse(rep.can_move)
                self.assertTrue(rep.can_view_route)
                self.assertEqual(rep.code, expected_code)
                self.assertFalse(tr.locked)
                self.assertTrue(rep.fix_hint)

        # 缺失资源时仍允许查看路线基础信息，但阻止移动
        t_miss = _DummyTracker()
        rep_miss = check_route_compatibility(ref, None, tracker=t_miss)
        self.assertFalse(rep_miss.can_move)
        self.assertTrue(rep_miss.can_view_route)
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

        route_file = self.tmp / 'sample_route.json'
        route_file.write_text(json.dumps({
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
        code, out, _ = run_cli('check-route', route_file)
        rep = json.loads(out)
        self.assertEqual((code, rep['compatible'], rep['can_move']), (0, True, True))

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


if __name__ == '__main__':
    unittest.main()
