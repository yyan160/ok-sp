"""大世界地图定位资源离线管理工具（#389）。

面向便携版用户与离线验证：自动检测、导入、校验、路线兼容检查与移除。
不连接游戏、不发送输入、不访问网络、不修改助手更新渠道；所有输出均不含本机路径。
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.daily_flow.modules.exploration import resources as res  # noqa: E402


def _json_out(payload: dict) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def _cmd_status(args) -> int:
    mgr = res.MapResourceManager(args.store)
    st = mgr.status(expected_coord_version=args.expected_version)
    return _json_out({
        'ready': st.ready,
        'code': st.code,
        'message': st.message,
        'fix_hint': st.fix_hint,
        'active_resource_id': st.active_resource_id,
        'coord_version': st.coord_version,
        'supported_regions': list(st.supported_regions),
        'installed_ids': list(st.installed_ids),
    })


def _cmd_import(args) -> int:
    mgr = res.MapResourceManager(args.store)
    loaded = mgr.import_pack(
        args.source,
        activate=not args.no_activate,
        expected_coord_version=args.expected_version,
    )
    return _json_out({
        'imported': True,
        'resource_id': loaded.manifest.resource_id,
        'name': loaded.manifest.name,
        'coord_version': loaded.manifest.coord_version,
        'map_size_px': list(loaded.grid.size),
        'tile_count': len(loaded.manifest.tiles),
        'supported_regions': list(loaded.manifest.supported_regions),
        'regions': sorted(loaded.manifest.regions.keys()),
    })


def _cmd_import_dev_pack(args) -> int:
    mgr = res.MapResourceManager(args.store)
    regions = tuple(args.region) if args.region else None
    supported = tuple(args.mark_supported) if args.mark_supported else ()
    loaded = mgr.import_from_dev_pack(
        args.dev_pack,
        resource_id=args.resource_id,
        region_ids=regions,
        supported_regions=supported,
        expected_version=None if args.any_version else args.expected_version,
        activate=not args.no_activate,
    )
    return _json_out({
        'imported': True,
        'resource_id': loaded.manifest.resource_id,
        'coord_version': loaded.manifest.coord_version,
        'map_size_px': list(loaded.grid.size),
        'tile_count': len(loaded.manifest.tiles),
        'supported_regions': list(loaded.manifest.supported_regions),
        'regions': sorted(loaded.manifest.regions.keys()),
    })


def _cmd_verify(args) -> int:
    loaded = res.verify_resource_dir(args.target, expected_coord_version=args.expected_version)
    return _json_out({
        'valid': True,
        'resource_id': loaded.manifest.resource_id,
        'coord_version': loaded.manifest.coord_version,
        'coord_system': loaded.manifest.coord_system,
        'floor': loaded.manifest.floor,
        'map_size_px': list(loaded.grid.size),
        'units_per_px': loaded.manifest.units_per_px,
        'tile_count': len(loaded.manifest.tiles),
        'supported_regions': list(loaded.manifest.supported_regions),
        'regions': sorted(loaded.manifest.regions.keys()),
    })


def _cmd_check_route(args) -> int:
    route_path = Path(args.route)
    try:
        if route_path.is_symlink() or not route_path.is_file():
            raise res.ResourceError('missing', '无法读取指定的路线文件')
        raw = route_path.read_bytes()
    except res.ResourceError:
        raise
    except OSError:
        raise res.ResourceError('missing', '无法读取指定的路线文件') from None
    if len(raw) > res.MAX_MANIFEST_BYTES:
        raise res.ResourceError('invalid', '路线文件超过大小上限')
    try:
        parsed = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=res._unique_keys)
    except res.ResourceError:
        raise
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise res.ResourceError('invalid', '路线文件不是有效的 UTF-8 JSON') from None
    mgr = res.MapResourceManager(args.store)
    report = mgr.check_route(parsed, require_supported_region=not args.allow_unverified_region)
    return _json_out({
        'compatible': report.compatible,
        'resource_compatible': report.resource_compatible,
        'route_valid': report.route_valid,
        'region_verified': report.region_verified,
        'can_move': report.can_move,
        'can_view_route': report.can_view_route,
        'code': report.code,
        'message': report.message,
        'fix_hint': report.fix_hint,
        'active_resource_id': report.active_resource_id,
        'active_coord_version': report.active_coord_version,
    })


def _cmd_activate(args) -> int:
    mgr = res.MapResourceManager(args.store)
    loaded = mgr.set_active(args.resource_id)
    return _json_out({
        'activated': True,
        'resource_id': loaded.manifest.resource_id,
        'coord_version': loaded.manifest.coord_version,
        'supported_regions': list(loaded.manifest.supported_regions),
        'regions': sorted(loaded.manifest.regions.keys()),
    })


def _cmd_remove(args) -> int:
    mgr = res.MapResourceManager(args.store)
    removed = mgr.remove(args.resource_id)
    if not removed:
        raise res.ResourceError('missing', f'未找到已安装的地图资源：{args.resource_id}')
    return _json_out({'removed': True, 'resource_id': args.resource_id})


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description='大世界地图定位资源离线管理工具（只读校验与本机库管理）')
    parser.add_argument('--store', default=None, help='地图资源库目录（默认 configs/map_resources）')
    sub = parser.add_subparsers(dest='command', required=True)

    p_status = sub.add_parser('status', help='检测当前地图定位资源是否已安装且完整')
    p_status.add_argument('--expected-version', default=None, help='要求匹配的坐标版本')
    p_status.set_defaults(func=_cmd_status)

    p_imp = sub.add_parser('import', help='校验并导入标准地图定位资源目录')
    p_imp.add_argument('source', help='含 manifest.json 和分块图的资源目录')
    p_imp.add_argument('--expected-version', default=None, help='要求匹配的坐标版本')
    p_imp.add_argument('--no-activate', action='store_true', help='仅导入，不切换为当前激活资源')
    p_imp.set_defaults(func=_cmd_import)

    p_dev = sub.add_parser('import-dev-pack', help='离线将本机资料包转换为紧凑灰度资源并导入（仅限个人本机使用）')
    p_dev.add_argument('dev_pack', help='本地资料包版本目录')
    p_dev.add_argument('--resource-id', default=None, help='自定义资源标识')
    p_dev.add_argument('--region', action='append', help='仅导出指定分区 ID（可重复）')
    p_dev.add_argument('--mark-supported', action='append', help='将已完成实测核对的分区标为支持（默认全部未支持）')
    p_dev.add_argument('--expected-version', default=res.DEFAULT_COORD_VERSION, help='期望的资料包版本号')
    p_dev.add_argument('--any-version', action='store_true', help='允许导入其他版本号的本机资料包')
    p_dev.add_argument('--no-activate', action='store_true', help='仅导入，不切换为当前激活资源')
    p_dev.set_defaults(func=_cmd_import_dev_pack)

    p_ver = sub.add_parser('verify', help='仅校验一个地图资源目录是否完整有效')
    p_ver.add_argument('target', help='待校验的地图资源目录')
    p_ver.add_argument('--expected-version', default=None, help='要求匹配的坐标版本')
    p_ver.set_defaults(func=_cmd_verify)

    p_chk = sub.add_parser('check-route', help='检查路线文件与当前本机地图资源是否兼容')
    p_chk.add_argument('route', help='路线 JSON 文件路径')
    p_chk.add_argument('--allow-unverified-region', action='store_true', help='仅做坐标、分块与路线结构诊断，不要求分区已标为支持（不会放行移动）')
    p_chk.set_defaults(func=_cmd_check_route)

    p_act = sub.add_parser('activate', help='切换当前激活的已安装地图资源')
    p_act.add_argument('resource_id', help='要切换激活的资源标识')
    p_act.set_defaults(func=_cmd_activate)

    p_rm = sub.add_parser('remove', help='从本机移除已安装的地图资源')
    p_rm.add_argument('resource_id', help='要移除的资源标识')
    p_rm.set_defaults(func=_cmd_remove)

    return parser


def main(argv=None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
        return args.func(args)
    except res.ResourceError as error:
        hint = f' 建议：{error.fix_hint}' if error.fix_hint else ''
        print(f'[{error.code}] {error}{hint}', file=sys.stderr)
        return 2
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except Exception as error:
        print(f'意外错误（{type(error).__name__}）', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
