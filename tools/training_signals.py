"""历练寻敌的离线信号统计：逐帧分开记录候选信号，再和人工标注对照。

只读录像，不发输入，也不接入任何任务。识别只用几何和亮度，不含游戏图块。
分数只说明这段录像里信号是否可量，不代表别的敌人、场景或分辨率。

用法：python -m tools.training_signals VIDEO --labels LABELS.csv --output SCORES.json [--rows ROWS.csv]
"""
import argparse
import csv
import json
from pathlib import Path

import cv2
import numpy as np

from src.daily_flow.modules.training_combat_nav import FRONT_BAND
from tools.combat_replay import CLIENT_SIZE, _decoded

WIDTH, HEIGHT = CLIENT_SIZE
# 锁定标记（含义为推测，录像里没有锁定键操作）：白点（半径约 4）、暗圈（约 7）、两段会旋转的白弧（约 11）。
HALO_R, ARC_R, OUTER_R = 7.5, (10, 11, 12), 14
_ANGLES = np.linspace(0, 2*np.pi, 24, endpoint=False)
SCENE = (0, 100, WIDTH, 930)
# 固定 HUD 里也有「圆点加圆圈」：右侧「简化模式」图标、倒计时图标，另有小地图、目标行、左下头像和技能键。
# 这些区域不找标记，敌人走到这里会漏检。
HUD = ((1680, 480, 1920, 720), (860, 150, 1060, 210), (60, 100, 260, 235), (30, 235, 400, 310),
       (0, 700, 360, 930), (1740, 820, 1920, 930))
# 首领血条：左半段在公开录像里被遮挡，只能读 x≥826 的部分。
BAR_X = (826, 1240)
MATCH = 20           # 检出位置与人工标注相差不超过这么多像素才算命中
HIT_WINDOW = 30      # 伤害数字停留约 1 秒，条的变化在这段帧数内都算同一次受击
MIN_CHANGE = 2       # 条的边缘至少变化这么多像素
FIELDS = ('frame', 't_s', 'lock_x', 'lock_y', 'dot_x', 'dot_y', 'bar', 'hp_edge', 'gauge_edge')


def _rings(gray, xs, ys, radius):
    """每个候选点一行、每个角度一列的亮度。"""
    return cv2.remap(gray, (xs[:, None] + radius*np.cos(_ANGLES)).astype(np.float32),
                     (ys[:, None] + radius*np.sin(_ANGLES)).astype(np.float32),
                     cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def markers(frame):
    """返回（带弧线的锁定标记, 只有白点的候选），各取得分最高的一个 (x, y)，没有则为 None。"""
    left, top, right, bottom = SCENE
    b, g, r = cv2.split(frame[top:bottom, left:right])
    gray = cv2.min(cv2.min(b, g), r).astype(np.float32)
    # 粗筛：5×5 亮点比 11～17 之间的方环亮；逐角度的形状核对只对筛出的点做。
    dot = cv2.blur(gray, (5, 5))
    around = (cv2.blur(gray, (17, 17))*289 - cv2.blur(gray, (11, 11))*121) / 168
    contrast = dot - around
    contrast[dot < 165] = 0
    for x0, y0, x1, y1 in HUD:
        contrast[max(0, y0-top):max(0, y1-top), x0-left:x1-left] = 0
    peaks = (contrast > 30) & (contrast == cv2.dilate(contrast, np.ones((9, 9), np.uint8)))
    ys, xs = np.divmod(np.flatnonzero(peaks), right-left)
    order = np.argsort(-contrast[ys, xs])[:200]
    xs, ys = xs[order], ys[order]
    if not len(xs):
        return None, None
    core, halo = dot[ys, xs][:, None], _rings(gray, xs, ys, HALO_R)
    round_dot = np.mean(core - halo > 30, axis=1) >= .9
    arc = np.max([_rings(gray, xs, ys, r) for r in ARC_R], axis=0)
    bright = (arc - halo > 25) & (arc - _rings(gray, xs, ys, OUTER_R) > 10)
    share = bright.mean(axis=1)
    # 任一半圈都要有一些亮边，挡掉部分单侧弧；约 160 度以上的单侧长弧仍可能通过。
    half = np.min([np.roll(bright, k, axis=1)[:, :12].mean(axis=1) for k in range(12)], axis=0)
    ringed = round_dot & (share >= .45) & (half >= .2)

    def best(mask, value):
        if not mask.any():
            return None
        i = int(np.argmax(np.where(mask, value, -np.inf)))
        return int(xs[i]) + left, int(ys[i]) + top
    return best(ringed, share + half), best(round_dot & ~ringed, contrast[ys, xs])


def _edge(mask):
    """从左端起连续为真的长度；允许 3 像素以内的缺口。"""
    gap = end = 0
    for i, value in enumerate(mask):
        if value:
            gap, end = 0, i + 1
        else:
            gap += 1
            if gap > 3:
                break
    return end


def boss_bar(frame):
    """返回（条是否可见, 白条右端, 黄条右端）；右端落在遮挡处时为 None。"""
    x0, x1 = BAR_X
    strip = frame[64:104, x0:x1].astype(np.int16)
    low = strip.min(axis=2)
    lines = ((low[8] - low[5] > 15) & (low[28] - low[26] > 15))
    if np.mean(lines) < .6:
        return False, None, None
    white = _edge(low[12:18].mean(axis=0) > 140)
    yellow = strip[31:33].mean(axis=0)
    gold = _edge((yellow[:, 2] > 170) & (yellow[:, 2] - yellow[:, 0] > 40))
    return True, x0 + white if white else None, x0 + gold if gold else None


def sample(capture, box=(0, 0, *CLIENT_SIZE), every=1):
    """逐帧产出一行；不保留画面。"""
    for index, timestamp, client in _decoded(capture, box):
        if index % every:
            continue
        lock, plain = markers(client)
        shown, hp, gauge = boss_bar(client)
        yield dict(frame=index, t_s=timestamp,
                   lock_x=lock and lock[0], lock_y=lock and lock[1],
                   dot_x=plain and plain[0], dot_y=plain and plain[1],
                   bar=shown, hp_edge=hp, gauge_edge=gauge)


def read_labels(path):
    """标注表：每行一帧；带 frame_end 的行表示整段同一标注，段内约每 10 帧看过一帧，不是逐帧看过。"""
    out = []
    with open(path, encoding='utf-8', newline='') as handle:
        for row in csv.DictReader(handle):
            first = int(row['frame'])
            for frame in range(first, int(row['frame_end'] or first) + 1):
                out.append(dict(frame=frame, enemy=row['enemy'], marker=row['marker'],
                                x=int(row['x']) if row['x'] else None,
                                y=int(row['y']) if row['y'] else None,
                                hit=row['hit'], scene=row['scene'], split=row['split']))
    if len({r['frame'] for r in out}) != len(out):
        raise ValueError('同一帧有重复标注')
    return out


def side(x):
    value = (x - WIDTH/2) / (WIDTH/2)
    return 'front' if abs(value) <= FRONT_BAND else ('left' if value < 0 else 'right')


def changed(rows, frame, field, direction):
    """最近 HIT_WINDOW 帧内该条是否朝指定方向变化；全程读不到时返回 None。"""
    values = [rows[i][field] for i in range(max(0, frame-HIT_WINDOW), frame+1)
              if i in rows and rows[i][field] is not None]
    if len(values) < HIT_WINDOW // 2:
        return None
    # 前后各取中位数，避免特效遮挡造成的单帧跳变。
    before, after = float(np.median(values[:5])), float(np.median(values[-5:]))
    return (after - before) * direction >= MIN_CHANGE


def _tally():
    return dict(hits=0, misses=0, false_hits=0, correct_absent=0, unusable=0)


def _count(tally, truth, seen):
    if seen is None:
        tally['unusable'] += 1
    else:
        tally[('hits' if seen else 'misses') if truth else
              ('false_hits' if seen else 'correct_absent')] += 1


def score(rows, labels):
    """每个信号、每种含义分开计数；领奖画面另列，任何敌人信号出现都算误报。

    标注为 unclear 的项不计分。敌人被挡住（hidden）的帧不计入 enemy_seen：标记会隔着物体画出来，
    所以 enemy_seen 不能说明「有标记就看得见敌人」。读不到的条记为 unusable，不算漏也不算未误报。
    """
    rows = {int(r['frame']): r for r in rows}
    out = {}
    for split in sorted({r['split'] for r in labels}):
        table = {}

        def add(signal, meaning, truth, seen):
            _count(table.setdefault(signal, {}).setdefault(meaning, _tally()), truth, seen)

        directions = dict(correct=0, wrong=0, by_side={})
        for label in (r for r in labels if r['split'] == split):
            row = rows.get(label['frame'])
            if row is None:
                raise ValueError(f"录像缺少已标注的第 {label['frame']} 帧")
            for signal, kind, key in (('lock_marker', 'locked', 'lock'), ('plain_dot', 'dot', 'dot')):
                x, y = row[f'{key}_x'], row[f'{key}_y']
                present = x is not None
                near = (present and label['x'] is not None
                        and np.hypot(x-label['x'], y-label['y']) <= MATCH)
                if label['marker'] != 'unclear':
                    if label['marker'] == kind:
                        add(signal, 'marker_itself', True, near)
                        if present and not near:   # 找到了别处：既漏检又误报
                            table[signal]['marker_itself']['false_hits'] += 1
                    else:
                        add(signal, 'marker_itself', False, present)
                if label['enemy'] in ('yes', 'no'):
                    add(signal, 'enemy_seen', label['enemy'] == 'yes',
                        near if label['enemy'] == 'yes' else present)
                if signal == 'lock_marker' and near and label['enemy'] == 'yes':
                    truth = side(label['x'])
                    ok = side(x) == truth
                    directions['correct' if ok else 'wrong'] += 1
                    entry = directions['by_side'].setdefault(truth, [0, 0])
                    entry[0] += ok
                    entry[1] += 1
                if label['scene'] == 'reward':
                    add(signal, 'reward_negative', False, present)
            if label['enemy'] in ('yes', 'no'):
                add('boss_bar', 'enemy_seen', label['enemy'] == 'yes', bool(row['bar']))
            if label['scene'] == 'reward':
                add('boss_bar', 'reward_negative', False, bool(row['bar']))
            if label['hit'] in ('yes', 'no'):
                for signal, field, direction in (('hp_drop', 'hp_edge', -1), ('gauge_rise', 'gauge_edge', 1)):
                    seen = changed(rows, label['frame'], field, direction)
                    add(signal, 'hit_landed', label['hit'] == 'yes', seen)
                    if label['scene'] == 'reward':
                        add(signal, 'reward_negative', False, seen)
        out[split] = dict(signals=table, lock_marker_direction=directions)
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video')
    parser.add_argument('--labels', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--rows', help='可选：逐帧数值，只有坐标，不含画面')
    args = parser.parse_args(argv)
    labels = read_labels(args.labels)
    capture = cv2.VideoCapture(args.video)
    try:
        rows = list(sample(capture))
    finally:
        capture.release()
    if args.rows:
        with open(args.rows, 'w', encoding='utf-8', newline='') as handle:
            writer = csv.DictWriter(handle, FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    report = score(rows, labels)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
