"""剧情界面识别。输入为归一化后的 1920×1080 帧。

右上角两个白色图标按形状识别（先二值化再比形状），不依赖背景，也不受 1080p 与 4K 间
±3% 的 UI 尺寸差影响。跳过后的「剧情梗概」确认框用 OCR 读按钮文字。
坐标取自 4K 实录（未入库）。"""
import re
from functools import lru_cache
from pathlib import Path

import numpy as np

# 「跳过」图标（▷▷）在 1080p 下的二值形状，40×32。
_SKIP_ROWS = (
    '#............#..........................',
    '##...........##.........................',
    '####.........###........................',
    '######.......###........................',
    '########.....##.........................',
    '#########....##.....##..................',
    '###########..##......###................',
    '###..##########.......####..............',
    '###....########.........####............',
    '###.....########..........###...........',
    '###.......########.........####.........',
    '####........########.........####.......',
    '#####........########..........####.....',
    '#######........########.........####....',
    '#########........########.........####..',
    '###########.......#########.........####',
    '############........#######.........####',
    '##############........###.........####..',
    '################................####....',
    '#################..............####.....',
    '###################..........####.......',
    '##################.........####.........',
    '################.........####...........',
    '###############.........####............',
    '###############.......####..............',
    '###########..##.....####................',
    '#########....##....###..................',
    '########.....##..####...................',
    '######.......######.....................',
    '####.........####.......................',
    '##...........##.........................',
    '#............#..........................',
)
SKIP_MASK = np.array([[c == '#' for c in row] for row in _SKIP_ROWS], np.uint8) * 255
SKIP_AREA = (1770, 35, 1915, 120)
AUTO_AREA = (1680, 35, 1790, 120)
SKIP_SCORE = .7  # 实录约 1000 帧×4 种分辨率：有图标最低 0.80，无图标最高约 0.55
# 实录 1080p 坐标：标题 (873-1027, 277-323)，按钮文字 (1206-1302, 828-861)，各留 ±3% 余量。
SUMMARY_TITLE = (830, 255, 1090, 345)
SUMMARY_BUTTON = (1160, 805, 1350, 885)


def _white_blobs(frame, area):
    import cv2
    x0, y0, x1, y1 = area
    mask = (frame[y0:y1, x0:x1, :3].min(axis=2) > 200).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    for i in range(1, n):
        x, y, w, h = stats[i, :4]
        yield (labels[y:y+h, x:x+w] == i), int(x) + x0, int(y) + y0


def skip_button(frame):
    """返回 (分数, 中心点)。把整块区域二值化后滑动比对形状：图标贴着亮背景时连成一片或断开也不影响。"""
    import cv2
    x0, y0, x1, y1 = SKIP_AREA
    mask = (frame[y0:y1, x0:x1, :3].min(axis=2) > 200).astype(np.uint8) * 255
    best = 0., None
    for s in (.92, .96, 1., 1.04, 1.08):
        ref = cv2.resize(SKIP_MASK, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(mask, ref, cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            best = float(score), (x0 + x + ref.shape[1]//2, y0 + y + ref.shape[0]//2)
    return best


def auto_button(frame):
    """返回 ('on'|'off'|None, 中心点)。圆内是 ▶ 为关闭，Ⅱ 为正在自动播放。"""
    import cv2
    found = []
    for blob, x, y in _white_blobs(frame, AUTO_AREA):
        h, w = blob.shape
        if not (24 <= w <= 36 and 24 <= h <= 36 and abs(w - h) <= 3) or blob.sum() < .45 * w * h:
            continue
        flood = np.pad(blob.astype(np.uint8), 1)
        cv2.floodFill(flood, None, (0, 0), 1)
        n, _, stats, _ = cv2.connectedComponentsWithStats((flood == 0).astype(np.uint8))
        holes = sum(1 for i in range(1, n) if stats[i, 4] >= 8)
        if holes in (1, 2):
            found.append(('off' if holes == 1 else 'on', (x + w//2, y + h//2)))
    return found[0] if len(found) == 1 else (None, None)


# 选项框左边的 F 键徽标。复用已有模板 ride_nav_key（真 1080p 截取），裁掉外圈背景。
OPTION_AREA = (1000, 300, 1300, 900)
OPTION_SCORE = .8  # 实录剧情选项 0.91–0.97，无选项帧最高 0.63
_TEMPLATES = Path(__file__).resolve().parents[3] / 'assets/templates'
_KEY_TEMPLATE = _TEMPLATES / 'sp_auto_ride_nav_key_1920x1080_927_546.png'
# 左上角的任务图标或 Esc 键帽：剧情和过场里都没有，回到能操作的画面才有。
CONTROL_MARKS = (('sp_auto_hud_j_1920x1080_50_155.png', (35, 140, 120, 225)),
                 ('sp_auto_hud_esc_1920x1080_1812_92.png', (30, 70, 115, 120)))
CONTROL_SCORE = .7  # 实录 953 张：能操作的画面最低 0.83，剧情、过场、黑屏最高不到 0.5


@lru_cache(maxsize=1)
def _option_key():
    import cv2
    image = cv2.imdecode(np.fromfile(_KEY_TEMPLATE, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError('缺少选项按键模板 ride_nav_key')
    return image[4:32, 4:32]


def option_key(frame):
    """返回 (分数, 中心点)：剧情选项框旁的 F 徽标。选项有多行时徽标跟着当前选中行上下移动。"""
    import cv2
    x0, y0, x1, y1 = OPTION_AREA
    gray = cv2.cvtColor(frame[y0:y1, x0:x1, :3], cv2.COLOR_BGR2GRAY)
    best = 0., None
    for s in (.94, .97, 1., 1.03, 1.06):
        ref = cv2.resize(_option_key(), None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED))
        if score > best[0]:
            best = float(score), (x0 + x + ref.shape[1]//2, y0 + y + ref.shape[0]//2)
    return best


@lru_cache(maxsize=None)
def _control_mark(name):
    import cv2
    image = cv2.imdecode(np.fromfile(_TEMPLATES / name, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError(f'缺少画面模板 {name}')
    return image


def in_control(frame):
    """玩家能操作人物了（大世界、剧情里的自由走动、战斗）。剧情按钮变淡、过场不显示按钮、黑屏时都为 False。"""
    import cv2
    for name, (x0, y0, x1, y1) in CONTROL_MARKS:
        gray = cv2.cvtColor(frame[y0:y1, x0:x1, :3], cv2.COLOR_BGR2GRAY)
        for s in (.96, 1., 1.04):
            ref = cv2.resize(_control_mark(name), None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
            if cv2.minMaxLoc(cv2.matchTemplate(gray, ref, cv2.TM_CCOEFF_NORMED))[1] >= CONTROL_SCORE:
                return True
    return False


def _read(frame, task, area):
    x0, y0, x1, y1 = area
    boxes = task.ocr(frame=frame[y0:y1, x0:x1, :3], threshold=.8, log=False, screenshot=False)
    return [(re.sub(r'\s', '', b.name), b, x0, y0) for b in boxes]


def summary_skip(frame, task):
    """「剧情梗概」确认框里「跳过剧情」按钮的中心；不在此框或目标不唯一时为 None。
    只读按钮和标题两小块（各约 20ms，整框 OCR 约 500ms）。"""
    hits = [(b, x0, y0) for name, b, x0, y0 in _read(frame, task, SUMMARY_BUTTON) if name == '跳过剧情']
    if len(hits) != 1 or not any(name == '剧情梗概' for name, *_ in _read(frame, task, SUMMARY_TITLE)):
        return None
    b, x0, y0 = hits[0]
    return x0 + b.x + b.width // 2, y0 + b.y + b.height // 2
