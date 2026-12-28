"""小地图定位的离线检查和回放（#188）。只读本机文件，不连接游戏、任务或输入。

  python -I tools/explore_replay.py check 数据包目录
  python -I tools/explore_replay.py synth --scale 1.5 --outer 50 --inner 6 [--pack 数据包目录]
  python -I tools/explore_replay.py run 录像.mp4 --pack 数据包目录 --client 0 0 1920 1080 \\
      --center X Y --scale S --outer R --inner r --assume-ground [--truth 参考点.csv]

  python -I tools/explore_replay.py calibrate 录像.mp4 --pack 数据包目录 --client 0 0 1920 1080 --near X Y

calibrate 由录像测出小地图的中心、半径、比例和是否转动，测不清的写「无法判断」。
小地图的位置和 scale、outer、inner、是否转动须由录像测得，没有默认值。
"""
import argparse
import csv
import json
import math
from pathlib import Path
import sys

import cv2

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.daily_flow.modules.exploration import calibrate, locate, pack as packs, replay  # noqa: E402
from tools.offline_replay import ReplayError, open_material, select  # noqa: E402

SYNTHETIC = '合成小地图由同一张地图裁出，只反映算法，不代表游戏内的定位效果'
UNCHECKED = '小地图参数由使用者给出；没有参考点时，已确认只表示与地图吻合，不能说明位置正确'
CALIBRATED = '各项由录像与大地图比对得出，写明依据；无法判断的项不给猜测值。只说明小地图的样子，不是移动许可'
MATCH_SECONDS = 0.05
CALIBRATE_SECONDS = 0.2   # 校准时相邻两张画面至少相隔多久
CALIBRATE_FRAMES = 400


def read_truth(path):
    """参考点 CSV：t_s,u,v,rotation（地图像素、度）。u、v 留空表示该时刻不应确认位置。"""
    rows = []
    try:
        with open(path, encoding='utf-8-sig', newline='') as stream:
            table = csv.DictReader(stream)
            if not {'t_s', 'u', 'v'} <= set(table.fieldnames or ()):  # 缺列不能当成「留空」
                raise ValueError
            for row in table:
                if row['u'] is None or row['v'] is None:
                    raise ValueError
                u, v, turn = ((row.get(k) or '').strip() for k in ('u', 'v', 'rotation'))
                truth = (float(u), float(v), float(turn) if turn else None) if u or v else None
                numbers = [float(row['t_s']), *(n for n in truth or () if n is not None)]
                if not all(map(math.isfinite, numbers)):
                    raise ValueError
                rows.append((numbers[0], truth))
    except (OSError, UnicodeDecodeError, csv.Error, KeyError, TypeError, ValueError):
        raise ReplayError('参考点 CSV 须含 t_s,u,v 列且为有效数值') from None
    if not rows:
        raise ReplayError('参考点 CSV 没有内容')
    return rows


def material_samples(frames, center, outer, truth, floor):
    """把 1920×1080 客户区画面裁成以小地图中心为中心的正方形。"""
    half = math.ceil(outer) + 2
    x, y = center
    if not (half <= x < 1920 - half and half <= y < 1080 - half):
        raise ReplayError('小地图区域超出画面')
    for _, stamp, frame in frames:
        crop = frame[y - half:y + half + 1, x - half:x + half + 1].copy()
        near = min(truth, key=lambda row: abs(row[0] - stamp)) if truth else None
        known = near is not None and abs(near[0] - stamp) <= MATCH_SECONDS
        # 捕获时间须为正数，素材从 0 秒开始，所以整体加 1 秒。
        yield replay.Sample(stamp + 1, crop, '有参考' if known else '无参考',
                            near[1] if known else None, floor, known)


def calibration_samples(frames, near, within):
    """裁出大致位置附近的灰度方块，贴边时整体移回画面内。返回 (左上角, [(时间, 裁图)])。"""
    size = 2 * within + 1
    if not 40 <= within <= 400:
        raise ReplayError('--within 须为 40～400')
    if not (0 <= near[0] < 1920 and 0 <= near[1] < 1080):
        raise ReplayError('--near 超出画面')
    x, y = min(max(near[0] - within, 0), 1920 - size), min(max(near[1] - within, 0), 1080 - size)
    samples = []
    for _, stamp, frame in frames:
        if samples and stamp - samples[-1][0] < CALIBRATE_SECONDS - 1e-6:
            continue
        crop = frame[y:y + size, x:x + size]
        samples.append((stamp, cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY) if crop.ndim == 3 else crop.copy()))
        if len(samples) > CALIBRATE_FRAMES:
            raise ReplayError('素材过长，请用 --start、--end 选出一分钟以内')
    return (x, y), samples


def calibrated(result, origin):
    unknown = '无法判断'
    center = result.center and [round(result.center[0] + origin[0]), round(result.center[1] + origin[1])]
    values = {'center': center, 'outer': result.outer, 'inner': result.inner, 'scale': result.scale,
              'rotates': result.rotates}
    report = {'note': CALIBRATED, 'complete': result.complete, 'frames': result.frames, 'matched_frames': result.matched,
              **{k: unknown if v is None else v for k, v in values.items()}, 'evidence': result.notes}
    if result.missing:
        report['record_next'] = result.missing
    if center is None and result.guess is not None:
        x, y, outer, inner = result.guess
        report['unconfirmed'] = {'note': '看到一个圆，但没有得到核对，可能偏几个像素，只供参考',
                                 'center': [round(x + origin[0]), round(y + origin[1])], 'outer': outer, 'inner': inner}
    if result.complete:
        report['next'] = (f'--center {center[0]} {center[1]} --scale {result.scale} --outer {result.outer:g} '
                          f'--inner {result.inner:g}' + ' --rotates')
    return report


def _parser():
    parser = argparse.ArgumentParser(description='小地图定位离线检查（只读）')
    sub = parser.add_subparsers(dest='command', required=True)
    commands = {name: sub.add_parser(name, help=text) for name, text in (
        ('check', '核对数据包和坐标换算'), ('synth', '合成序列评估'), ('run', '回放本机素材'),
        ('calibrate', '由录像测出小地图参数'))}
    commands['check'].add_argument('pack')
    commands['synth'].add_argument('--pack')
    commands['synth'].add_argument('--seed', type=int, default=1)
    commands['synth'].add_argument('--start', type=float, nargs=2, metavar=('U', 'V'))
    commands['synth'].add_argument('--target', type=float, nargs=2, metavar=('U', 'V'))
    run = commands['run']
    measure = commands['calibrate']
    measure.add_argument('--near', type=int, nargs=2, required=True, metavar=('X', 'Y'), help='小地图的大致中心')
    measure.add_argument('--within', type=int, default=160, help='向四周各看多少像素，须能容下整个小地图')
    run.add_argument('--center', type=int, nargs=2, required=True, metavar=('X', 'Y'))
    run.add_argument('--rotation-means', choices=('unknown', 'camera', 'character'), default='unknown')
    run.add_argument('--truth')
    run.add_argument('--assume-ground', action='store_true', help='由使用者确认整段素材都在地面；不加则一律未确认')
    for command in (run, measure):
        command.add_argument('source')
        command.add_argument('--pack', required=True)
        command.add_argument('--client', type=int, nargs=4, metavar=('X', 'Y', 'W', 'H'))
        command.add_argument('--fps', type=float)
        command.add_argument('--start', type=float, default=0.0)
        command.add_argument('--end', type=float)
        command.add_argument('--every', type=int, default=1)
    for name in ('synth', 'run'):
        for option in ('--scale', '--outer', '--inner'):
            commands[name].add_argument(option, type=float, required=True)
        commands[name].add_argument('--rotates', action='store_true')
    for command in commands.values():
        command.add_argument('--any-version', action='store_true', help='接受未核对过的数据包版本')
    return parser


def _open_pack(path, args):
    return packs.load_pack(path, expected_version=None if args.any_version else packs.SUPPORTED_VERSION)


def run(args):
    if args.command == 'check':
        pack = _open_pack(args.pack, args)
        total, hits = packs.check_axes(pack)
        return {'version': pack.version, 'map_size_px': pack.grid.size, 'tiles': len(pack.images),
                'center_px': pack.grid.center_px, 'world_units_per_px': pack.grid.units_per_px,
                'points': total, 'points_in_listed_tile': hits}
    if args.command == 'calibrate':
        pack = _open_pack(args.pack, args)
        _, frames = open_material(args.source, fps=args.fps, box=args.client)
        origin, samples = calibration_samples(select(frames, args.start, args.end, args.every), args.near, args.within)
        if not samples:
            raise ReplayError('所选时间段没有画面')
        return calibrated(calibrate.calibrate(samples, packs.load_ground(pack)), origin)
    spec = locate.MinimapSpec(args.scale, args.outer, args.inner, args.rotates,
                              getattr(args, 'rotation_means', 'unknown'))
    ground = packs.load_ground(_open_pack(args.pack, args)) if args.pack else replay.synthetic_map(args.seed)
    if args.command == 'synth':
        h, w = ground.shape
        start, target = args.start or (w * 0.4, h * 0.4), args.target or (w * 0.7, h * 0.65)
        samples, note = replay.scenario(ground, spec, start, target, args.seed), SYNTHETIC
    else:
        truth = read_truth(args.truth) if args.truth else None
        _, frames = open_material(args.source, fps=args.fps, box=args.client)
        samples = material_samples(select(frames, args.start, args.end, args.every), args.center, spec.outer,
                                   truth, locate.GROUND if args.assume_ground else None)
        note = UNCHECKED
    return {'note': note, **replay.evaluate(locate.Tracker(locate.Matcher(ground, spec)), samples)}


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = _parser().parse_args(argv)
    try:
        result = run(args)
    except (packs.PackError, ReplayError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2
    except cv2.error:  # 文字可能含本机路径
        print('素材中有无法处理的图片或画面，可能过大或已损坏', file=sys.stderr)
        return 2
    except Exception as error:  # 系统或 OpenCV 异常的文字可能含本机路径，只给出类型
        print(f'意外错误：{type(error).__name__}', file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get('complete', True) else 1


if __name__ == '__main__':
    sys.exit(main())
