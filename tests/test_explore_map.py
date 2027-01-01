"""自动探索的坐标换算与数据包读取（#188）。全部使用用例内构造的数据，不含游戏资料。"""
import ast
import json
import os
from pathlib import Path
import random
import re
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from src.daily_flow.modules.exploration import pack as packs
from src.daily_flow.modules.exploration.geo import MapGrid, angle_diff, map_to_minimap, minimap_to_map
from src.daily_flow.modules.exploration.pack import PackError, check_axes, load_ground, load_pack

ROOT = Path(__file__).resolve().parents[1]
VERSION = packs.SUPPORTED_VERSION


def grid(**kw):
    # 网格 4 行 6 列，只有第 1～2 行、第 1～3 列有图；块宽高不同，便于发现行列弄反。
    values = dict(tile_size=(64, 32), grid_rows=4, grid_cols=6, center_world=(1000.0, -500.0), units_per_px=2.5,
                  tiles={(r, c): 10 * r + c for r in (1, 2) for c in (1, 2, 3)})
    return MapGrid(**{**values, **kw})


class GridTest(unittest.TestCase):
    def test_center_edges_axes_and_scale(self):
        g = grid()
        self.assertEqual(g.size, (192, 64))
        self.assertEqual(g.center_px, (128, 32))  # 整张网格的正中，不是有图区域的正中 (96, 32)
        self.assertEqual(g.world_to_map(1000, -500), (128, 32))
        self.assertEqual(g.world_to_map(1002.5, -500), (129, 32))  # X 增大向右
        self.assertEqual(g.world_to_map(1000, -497.5), (128, 33))  # Y 增大向下
        self.assertEqual(g.map_to_world(0, 0), (680, -580))
        self.assertEqual(g.map_to_world(192, 64), (1160, -420))
        self.assertEqual(grid(units_per_px=5.0).world_to_map(1005, -500), (129, 32))

    def test_seams_belong_to_the_next_tile_and_outside_is_rejected(self):
        g = grid()
        self.assertEqual(g.map_to_tile(0, 0), (1, 1, 0, 0))
        self.assertEqual(g.map_to_tile(63.999, 31.999)[:2], (1, 1))
        self.assertEqual(g.map_to_tile(64, 31.5), (1, 2, 0, 31.5))
        self.assertEqual(g.map_to_tile(63.5, 32), (2, 1, 63.5, 0))
        self.assertEqual(g.map_to_tile(191.999, 63.999)[:2], (2, 3))
        for outside in ((192, 10), (10, 64), (-0.001, 10), (10, -0.001)):
            self.assertIsNone(g.map_to_tile(*outside))
        self.assertEqual(g.tile_to_map(2, 3, 1, 2), (129, 34))
        with self.assertRaises(ValueError):
            g.tile_to_map(0, 0)

    def test_round_trips(self):
        g, rng = grid(), random.Random(188)
        for _ in range(500):
            x, y = rng.uniform(680, 1160), rng.uniform(-580, -420)
            u, v = g.world_to_map(x, y)
            row, col, px, py = g.map_to_tile(u, v)
            back = g.map_to_world(*g.tile_to_map(row, col, px, py))
            self.assertAlmostEqual(back[0], x, places=8)
            self.assertAlmostEqual(back[1], y, places=8)
            view = (u, v), rng.uniform(0.3, 5), rng.uniform(0, 360)
            dx, dy = rng.uniform(-80, 80), rng.uniform(-80, 80)
            there = map_to_minimap(*minimap_to_map(dx, dy, *view), *view)
            self.assertAlmostEqual(there[0], dx, places=8)
            self.assertAlmostEqual(there[1], dy, places=8)

    def test_minimap_rotation_and_zoom(self):
        # 方向角 90 度：小地图上方是地图右方。比例 2：1 个小地图像素对应 2 个地图像素。
        u, v = minimap_to_map(0, -10, (100, 100), 2, 90)
        self.assertAlmostEqual(u, 120)
        self.assertAlmostEqual(v, 100)
        self.assertEqual(minimap_to_map(3, -4, (100, 100), 2), (106, 92))
        self.assertEqual(angle_diff(350, 10), 20)

    def test_invalid_grids_and_numbers(self):
        for kw in ({'units_per_px': 0}, {'units_per_px': float('nan')}, {'tiles': {}}, {'tiles': {(9, 1): 1}},
                   {'tiles': {(1, 1): 1, (2, 2): 2}}, {'center_world': (True, 0)}):
            with self.subTest(kw), self.assertRaises(ValueError):
                grid(**kw)
        for bad in (float('nan'), float('inf'), None, '1', True):
            with self.assertRaises(ValueError):
                grid().world_to_map(bad, 0)
        with self.assertRaises(ValueError):
            minimap_to_map(0, 0, (0, 0), 0)


def write_pack(base, name='资料_' + VERSION, *, map_row=None, extra_rows=None, tiles=None, skip=()):
    """按数据包的目录和导出命名写一套极小的合成数据。"""
    root = Path(base) / name
    tables, images, points = (root.joinpath(*p) for p in (packs.TABLES, packs.IMAGES, packs.POINTS))
    for folder in (tables, images, points):
        folder.mkdir(parents=True)

    def table(folder, title, rows):
        if title not in skip:
            text = json.dumps({'Name': title, 'Rows': rows}, ensure_ascii=False)
            (folder / f'{title}__0a1b_0.json').write_text(text, encoding='utf-8-sig')
    row = {'ID': 1, 'TileSize': ['FVector2D', '64', '32'], 'PixelSizeRate': 2.5,
           'MapCenterPosInWorld': ['FVector', '1000', '-500', '0'], 'TileSheetName': 'C_Tiles',
           'TileRowNum': 4, 'TileColNum': 6, 'MapImagePath': '/Game/Map/Part_%d.Part_%d', **(map_row or {})}
    table(tables, 'c_maptable', {'1': row, '2': {**row, 'ID': 2, 'ScaleMin': 1.2}, '3': {'ID': 3}, **(extra_rows or {})})
    table(tables, 'c_tiles', tiles or {
        '0': {'ID': 0}, '1': {'ID': 1, 'ID_1': [11], 'ID_2': [12, 120], 'ID_3': [13]},
        '2': {'ID': 2, 'ID_1': [21], 'ID_2': [22], 'ID_3': [23]}})
    for number in (11, 12, 13, 21, 22, 23):
        if number not in skip:
            data = cv2.imencode('.png', np.full((32, 64, 3), number * 10, np.uint8))[1]
            (images / f'Part_{number}__0a1b_0.png').write_bytes(data.tobytes())
    table(tables, 'c_mapregioninfo_sp', {'7': {'ID': '7', 'TileIDList': [11]}})
    # 换算后在 (10, 5)，属于 11 号块；轴弄反或翻转都会落到别处。
    table(points, 'p_worldcollectobjtable', {
        '1': {'ID': 1, 'BlockID': '7', 'PosX': 705.0, 'PosY': -567.5}, '2': {'ID': 2, 'BlockID': '8'}})
    return root


class PackTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def fails(self, code, root, **kw):
        with self.assertRaises(PackError) as caught:
            load_pack(root, **kw)
        self.assertEqual(caught.exception.code, code)
        self.assertNotIn(str(self.tmp), str(caught.exception))
        return str(caught.exception)

    def test_transform_comes_from_the_tables(self):
        pack = load_pack(write_pack(self.tmp))
        self.assertEqual(pack.version, VERSION)
        self.assertEqual(pack.grid, grid(tiles={(1, 1): 11, (1, 2): 12, (1, 3): 13, (2, 1): 21, (2, 2): 22, (2, 3): 23}))
        ground = load_ground(pack)
        self.assertEqual((ground.shape, ground.dtype), ((64, 192), np.uint8))
        self.assertEqual([int(ground[y, x]) for y, x in ((0, 0), (31, 64), (0, 191), (32, 0), (63, 127), (63, 128))],
                         [110, 120, 130, 210, 220, 230])
        moved = load_pack(write_pack(self.tmp, 'b_' + VERSION, map_row={
            'PixelSizeRate': 5, 'MapCenterPosInWorld': ['FVector', '0', '0', '0']}))
        self.assertEqual(moved.grid.world_to_map(5, -5), (129, 31))

    def test_axis_check_separates_the_eight_orientations(self):
        total, hits = check_axes(load_pack(write_pack(self.tmp)))
        self.assertEqual(total, 1)
        self.assertEqual([name for name, n in hits.items() if n], ['X→右 Y→下'])

    def test_missing_incomplete_and_version(self):
        self.assertIn('没有找到', self.fails('missing', self.tmp / '没有'))
        for bad in (None, 'a\0b', 5):
            self.fails('missing', bad)
        root = write_pack(self.tmp, '资料_20990101_000000')
        self.assertIn('20990101_000000', self.fails('version', root))
        self.assertEqual(load_pack(root, expected_version=None).version, '20990101_000000')
        self.assertIn('未知', self.fails('version', write_pack(self.tmp, '改过名')))
        (self.tmp / VERSION).mkdir()
        self.fails('incomplete', self.tmp / VERSION)
        for i, skip in enumerate(('c_maptable', 'c_tiles', 22)):
            with self.subTest(skip):
                self.fails('incomplete', write_pack(self.tmp, f'{i}_{VERSION}', skip=(skip,)))

    def test_other_tile_size_means_other_version(self):
        self.fails('version', write_pack(self.tmp, map_row={'TileSize': ['FVector2D', '32', '32']}))

    def test_malformed_tables(self):
        cases = {
            **{f'比例 {v!r}': {'map_row': {'PixelSizeRate': v}} for v in
               (0, 'nan', '1_0', '１２', ' 2.5', '0x10', '1e-320', 1e-320, 1e300, 10 ** 400, True, None, [2])},
            '中心过大': {'map_row': {'MapCenterPosInWorld': ['FVector', '1e308', '0', '0']}},
            '中心缺项': {'map_row': {'MapCenterPosInWorld': ['FVector', '1']}},
            '块尺寸为负': {'map_row': {'TileSize': ['FVector2D', '-64', '32']}},
            '块尺寸为小数': {'map_row': {'TileSize': ['FVector2D', '64.5', '32']}},
            '表名带路径': {'map_row': {'TileSheetName': '../../x'}},
            '图片名带路径': {'map_row': {'MapImagePath': '/a/..%d'}},
            '行数过大': {'map_row': {'TileRowNum': 10 ** 9}},
            '两套参数': {'extra_rows': {'9': {'ID': 9, 'TileSize': ['V', '64', '32'], 'PixelSizeRate': 9,
                                              'MapCenterPosInWorld': ['V', '0', '0', '0'], 'TileSheetName': 'C_Tiles',
                                              'TileRowNum': 4, 'TileColNum': 6, 'MapImagePath': '/Part_%d'}}},
            '分块不成矩形': {'tiles': {'1': {'ID': 1, 'ID_1': [11]}, '2': {'ID': 2, 'ID_2': [22]}}},
            '分块编号重复': {'tiles': {'1': {'ID': 1, 'ID_1': [11], 'ID_2': [11]}}},
            '分块编号类型': {'tiles': {'1': {'ID': 1, 'ID_1': ['../11']}}},
            '没有分块': {'tiles': {'1': {'ID': 1}}},
        }
        for i, (name, kw) in enumerate(cases.items()):
            with self.subTest(name):
                self.fails('invalid', write_pack(self.tmp, f'{i}_{VERSION}', **kw))

    def test_odd_files(self):
        root = write_pack(self.tmp)
        table = next(root.joinpath(*packs.TABLES).glob('c_maptable__*'))
        good = table.read_bytes()
        for bad in (b'', b'\xff\xfe', b'[]', b'{"Rows": {}}', b'{"Rows": {"1": 2}}', b'[' * 200_000,
                    good.replace(b'"PixelSizeRate"', b'"PixelSizeRate": 99, "PixelSizeRate"', 1)):
            with self.subTest(bad[:12]):
                table.write_bytes(bad)
                self.fails('invalid', root)
        table.write_bytes(good)
        with patch.object(packs, 'MAX_JSON_BYTES', 10):
            self.assertIn('大小上限', self.fails('invalid', root))
        second = table.with_name('c_maptable__ffff_0.json')
        second.write_bytes(good)
        self.assertIn('2 份', self.fails('invalid', root))
        second.unlink()
        with patch.object(packs, 'MAX_MAP_PIXELS', 100):
            self.fails('invalid', root)
        image = next(root.joinpath(*packs.IMAGES).glob('Part_22__*'))
        head = image.read_bytes()
        image.write_bytes(b'MZ' + head)
        self.fails('invalid', root)
        image.write_bytes(head[:40])  # 文件头正确但内容残缺
        with self.assertRaises(PackError):
            load_ground(load_pack(root))
        image.unlink()
        image.mkdir()
        self.fails('unsafe', root)

    def test_tile_replaced_after_loading_is_rejected_before_decoding(self):
        pack = load_pack(write_pack(self.tmp))
        for image in pack.images.values():
            image.write_bytes(cv2.imencode('.png', np.zeros((33, 64), np.uint8))[1].tobytes())
        with patch.object(cv2, 'imdecode', side_effect=AssertionError('不应解码')), \
                self.assertRaises(PackError) as caught:
            load_ground(pack)
        self.assertEqual(caught.exception.code, 'invalid')

    def test_system_errors_never_show_local_paths(self):
        # 逐一让第 n 次系统调用失败：权限不足，或 Python 3.12 遇到链接循环时的 RuntimeError。
        root = write_pack(self.tmp)
        real = {(packs.os, 'scandir'): os.scandir, **{(Path, n): getattr(Path, n) for n in
                                                      ('resolve', 'is_dir', 'is_file', 'open')}}

        def everything():
            pack = load_pack(root)
            load_ground(pack)
            check_axes(pack)

        for (owner, name), function in real.items():
            for error in (PermissionError(13, 'Permission denied', str(root)), RuntimeError(f'Symlink loop from {root}')):
                for fail_at in range(1, 200):
                    calls = [0]

                    def broken(*args, **kwargs):
                        calls[0] += 1
                        if calls[0] == fail_at:
                            raise error
                        return function(*args, **kwargs)
                    with self.subTest(name=name, error=type(error).__name__, fail_at=fail_at):
                        with patch.object(owner, name, broken):
                            if self.finishes(everything):
                                break
                self.assertGreater(fail_at, 1, f'{name} 没有被调用')

    def finishes(self, action):
        try:
            action()
        except PackError as error:
            self.assertIn(error.code, ('unreadable', 'missing'))
            self.assertNotIn(self.tmp.name, str(error))
            self.assertTrue(error.__suppress_context__ or error.__context__ is None)
            return False
        return True

    def test_links_leaving_the_pack_are_refused(self):
        root = write_pack(self.tmp)
        for parts, pattern in ((packs.TABLES, 'c_maptable__*'), (packs.IMAGES, 'Part_22__*')):
            path = next(root.joinpath(*parts).glob(pattern))
            outside = self.tmp / path.name
            path.rename(outside)
            try:
                os.symlink(outside, path)
            except OSError as error:
                self.skipTest(f'当前系统不允许创建符号链接：{error}')
            self.fails('unsafe', root)
            path.unlink()
            outside.rename(path)
        load_pack(root)


class IsolationTest(unittest.TestCase):
    """定位模块本身不引用输入、窗口或任务；禁止其他玩法或启动入口直接引用。

    #388 桌面路线编辑器只允许延迟加载纯离线路线数据模块（route / route_recorder）。
    #687 仅材料采集的只读数据/定位适配器、传送点与采集会话可以直接复用 pack 或 locate；
    不放开旅馆、其他玩法、桌面页面或回放诊断模块。
    """
    PACKAGE = ROOT / 'src/daily_flow/modules/exploration'
    MODULES = ('calibrate', 'geo', 'locate', 'pack', 'replay')
    OFFLINE_ROUTE_MODULES = ('route', 'route_recorder')
    GATHER_READONLY = {
        'src/daily_flow/modules/atlas_points.py': 'pack',
        'src/daily_flow/modules/atlas_travel.py': 'pack',
        'src/daily_flow/modules/harvest_materials.py': 'pack',
        'src/daily_flow/modules/harvest_run.py': 'pack',
        'src/daily_flow/modules/harvest_locate.py': 'locate',
    }
    ALLOWED = {'dataclasses', 'math', 'json', 'os', 'pathlib', 're', 'contextlib', 'struct', 'time', 'cv2', 'numpy',
               'src.daily_flow.frame_gate'}
    ROUTE_TOPLEVEL_ALLOWED = {'contextlib', 'dataclasses', 'json', 'math', 'os', 'pathlib', 're', 'tempfile', 'typing'}

    @staticmethod
    def _imported_targets(tree):
        """返回 [(is_top_level, module_or_target)]。"""
        top_ids = {id(node) for node in tree.body}
        out = []
        for node in ast.walk(tree):
            is_top = id(node) in top_ids
            if isinstance(node, ast.Import):
                for alias in node.names:
                    out.append((is_top, alias.name))
            elif isinstance(node, ast.ImportFrom):
                base = '.' * node.level + (node.module or '')
                out.append((is_top, base))
                for alias in node.names:
                    out.append((is_top, f'{base}.{alias.name}' if base else alias.name))
        return out

    def test_nearby_only_reads(self):
        """#875 常驻入口经 nearby 只能接触画面识别，不能带进输入、窗口、开箱或任务。"""
        inside = 'src.daily_flow.modules.exploration'
        tree = ast.parse((self.PACKAGE / 'nearby.py').read_text(encoding='utf-8'))
        self.assertEqual({name for _, name in self._imported_targets(tree) if name.startswith('src')},
                         {'src.daily_flow', 'src.daily_flow.key_vision', inside, f'{inside}.chest_read',
                          f'{inside}.chest_watch', f'{inside}.step_scene'})

    def test_nothing_else_mentions_the_package(self):
        files = [ROOT / 'main.py', *(ROOT / 'src').rglob('*.py')]
        self.assertGreater(len(files), 80)
        self.assertEqual((self.PACKAGE / '__init__.py').read_bytes(), b'')  # 与其他探索任务共用，保持为空
        inside = 'src.daily_flow.modules.exploration'
        forbidden_loc = {f'{inside}.{name}' for name in self.MODULES}
        allowed_route = {f'{inside}.{name}' for name in self.OFFLINE_ROUTE_MODULES}

        bad_users = []
        for path in files:
            if self.PACKAGE in path.parents:
                continue
            rel = path.relative_to(ROOT).as_posix()
            text = path.read_text(encoding='utf-8')
            if re.search(r'explore_replay', text):
                bad_users.append(f'{rel}: 禁止引用 explore_replay')
            tree = ast.parse(text, filename=rel)
            mentioned_by_regex = bool(re.search(r'modules[./]exploration|import exploration', text))
            if rel == 'src/tasks/ExploreTask.py':
                # #871 仅候选设置可在入口加载。运行时才能引入巡宝协调器。
                targets = [(top, name) for top, name in self._imported_targets(tree)
                           if name == inside or name.startswith(inside + '.')]
                options = f'{inside}.explore_options'
                runner = f'{inside}.explore_run'
                self.assertEqual(targets, [
                    (True, options), (True, options + '.REGIONS'), (True, options + '.availability'),
                    (False, runner), (False, runner + '.run_exploration'),
                ])
                continue
            if rel == 'src/tasks/AssistTask.py':
                # #875 常驻提醒只能用附近宝箱的只读判断，不能引入开箱、走位或巡宝。
                self.assertEqual([(top, name) for top, name in self._imported_targets(tree)
                                  if name == inside or name.startswith(inside + '.')],
                                 [(True, f'{inside}.nearby'), (True, f'{inside}.nearby.Nearby')])
                self.assertEqual(len(re.findall(r'modules[./]exploration|import exploration', text)), 1)
                continue
            if rel in self.GATHER_READONLY:
                module = self.GATHER_READONLY[rel]
                # 仅此文件既有的一条精确导入；不允许另加 replay、geo、资源库或动态包入口。
                mentions = [line.strip() for line in text.splitlines()
                            if re.search(r'modules[./]exploration|import exploration', line)]
                expected = [f'from {inside} import {module}']
                targets = [(top, target) for top, target in self._imported_targets(tree)
                           if target == inside or target.startswith(inside + '.')]
                if mentions != expected or targets != [(True, inside), (True, f'{inside}.{module}')]:
                    bad_users.append(f'{rel}: 只允许既有只读模块 {module}，禁止扩展探索包引用')
                continue
            if rel != 'src/route_editor_page.py':
                if mentioned_by_regex:
                    bad_users.append(f'{rel}: 非白名单文件引用了 exploration 包')
                continue
            # 仅 src/route_editor_page.py 允许在函数体内延迟导入离线路线数据模块，严禁顶层导入或引用定位四模块
            for is_top, target in self._imported_targets(tree):
                if target in forbidden_loc or any(target.startswith(m + '.') for m in forbidden_loc):
                    bad_users.append(f'{rel}: 禁止引用定位模块 {target}')
                if target == inside or target.startswith(inside + '.'):
                    if is_top:
                        bad_users.append(f'{rel}: 禁止在顶层导入 {target}（须延迟加载）')
                    if not any(target == m or target.startswith(m + '.') for m in allowed_route):
                        bad_users.append(f'{rel}: 仅允许延迟导入离线路线模块，禁止导入 {target}')
        self.assertEqual(bad_users, [])

    def test_package_imports_only_pure_modules(self):
        inside = 'src.daily_flow.modules.exploration'
        allowed = self.ALLOWED | {inside} | {f'{inside}.{name}' for name in self.MODULES}
        for path in (self.PACKAGE / f'{name}.py' for name in self.MODULES):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                         else [node.module] if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    self.assertIn(name, allowed, f'{path.name} 引用了 {name}')

    def test_offline_route_modules_toplevel_never_pull_locator_or_input(self):
        """桌面页面延迟加载 route/route_recorder 时，顶层绝不连带拉入 geo/locate/pack/replay、Qt 或输入驱动。"""
        inside = 'src.daily_flow.modules.exploration'
        allowed = self.ROUTE_TOPLEVEL_ALLOWED | {f'{inside}.{name}' for name in self.OFFLINE_ROUTE_MODULES}
        for name in self.OFFLINE_ROUTE_MODULES:
            path = self.PACKAGE / f'{name}.py'
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=path.name)
            for node in tree.body:
                targets = ([a.name for a in node.names] if isinstance(node, ast.Import)
                           else [node.module] if isinstance(node, ast.ImportFrom) else [])
                for target in targets:
                    self.assertIn(target, allowed, f'{path.name} 顶层不应导入 {target}')


if __name__ == '__main__':
    unittest.main()
