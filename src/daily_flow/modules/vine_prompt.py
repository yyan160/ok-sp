"""红藤「回合开始」标题、「对手得分」和「点击空白处继续」提示的第二份证据（#241）。

整块彩色模板把字后面的底图一起比较。合成对照里，继续提示的得分大半来自桌面木托盘，底图一换就下降；标题字号差约 2%
也会低于门槛。原图的真正原因待维护者用 vine-prompt 离线命令确认。这里只比较笔画边缘，逐字核对，并允许整行略微缩放。
能区分不同的句子，但不能保证认出每一个形近字（出/击、日/白、外/处、读/续 等个别仍可能通过），
所以只作补充证据，页面本身的标志仍由 vine.Player 按原门槛核对。"""
from dataclasses import dataclass
from functools import lru_cache

from src.daily_flow.modules.vine_recog import _edges, _full_frame, template_image


@dataclass(frozen=True)
class Line:
    text: str
    template: tuple     # 取字样的模板：(名称, 位置, 尺寸)
    rows: tuple
    columns: tuple      # 各字的列范围
    region: tuple       # 查找范围，与整块模板相同
    centre: tuple       # 文字中心应在的位置
    near: float         # 整块模板的下限。低于它说明这里连底图带文字都不像
    edge: float         # 最差一字的笔画边缘相关度下限
    ocr: tuple          # 整行文字复读的范围


# 继续提示整块得分的下限。底图纹理密或对比强时，真提示也会低于它而停手；笔画核对本身不依赖它。
# 维护者用原图核对后，要放宽只需改这一个数（#241）。
PROMPT_FLOOR = .50
# 确认继续提示后点击的位置：模板原位置的中心。两种证据给出同一点，得分在门槛上下跳动时不会当成按钮在移动。
PROMPT_POINT = (962, 972)

# 继续提示的字样取自结算统计页的同一句话：同字体、同字号，底色是平的，不带木托盘。
# 底图是纯色时，整块得分约 .48～.52，下限 PROMPT_FLOOR 按此取。
START = Line('回合开始', ('start', (364, 492), (61, 170, 3)), (10, 50), ((10, 46), (46, 85), (85, 123), (122, 162)),
             (312, 442, 623, 581), (450, 522), .70, .70, (354, 488, 546, 544))
BLANK = Line('点击空白处继续', ('summary_blank', (875, 987), (33, 171, 3)), (5, 30),
             ((7, 29), (30, 51), (52, 74), (75, 95), (96, 118), (118, 140), (140, 163)),
             (800, 911, 1143, 1012), (960, 970), PROMPT_FLOOR, .60, (820, 940, 1104, 1000))
# 胜利页线索栏的标题。玩家的窗口画面里这行字比模板窄约 3%，整块对不齐，只有 .57。两个括号太细，不比。
CLUE = Line('[秘密线索]获得', ('win_clue', (1278, 437), (45, 203, 3)), (7, 38),
            ((14, 43), (43, 70), (70, 98), (97, 126), (137, 165), (165, 192)),
            (1233, 397, 1540, 502), (1381, 459), .40, .70, (1270, 436, 1490, 482))
# 在牌桌里换过窗口大小后，回合开始页的这行字不会跟着重排，比模板窄约 3%，1080p 时整块只有 .70，要求是 .80。
GOAL = Line('对手得分', ('goal', (1266, 507), (46, 139, 3)), (7, 37), ((23, 51), (51, 79), (78, 107), (107, 136)),
            (1190, 467, 1460, 605), (1345, 529), .60, .70, (1270, 500, 1420, 558))
SCALES = (.97, .985, 1., 1.015, 1.03)
CONTRAST = .15      # 笔画对比度相对模板的下限，排除几乎看不见的字（与弃牌字样相同）
OFF = (12, 8)       # 文字中心允许的偏移


@lru_cache(maxsize=None)
def _glyphs(line, scales):
    """每个缩放档的整行宽高和 [(笔画边缘, x 偏移)]。模板缺失或校验不符时为 None。"""
    import cv2
    import numpy as np

    image = template_image(*line.template)
    if image is None:
        return None
    out = []
    for scale in scales:
        size = round(image.shape[1]*scale), round(image.shape[0]*scale)
        edges = _edges(cv2.resize(image, size, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC))
        top, bottom, left, right = (round(v*scale) for v in (*line.rows, line.columns[0][0], line.columns[-1][1]))
        out.append(((right-left, bottom-top), tuple(
            (np.ascontiguousarray(edges[top:bottom, round(a*scale):round(b*scale)]), round(a*scale)-left)
            for a, b in line.columns)))
    return tuple(out)


def lettering(frame, line, scales=None):
    """在 line.region 内找这一行字，返回 (最差一字的边缘相关度, 最差一字的相对对比度, 文字中心)；不可用时为 None。

    scales 供离线诊断换用其他缩放档，默认 SCALES。"""
    import cv2
    import numpy as np

    sizes = _glyphs(line, scales or SCALES) if _full_frame(frame) else None
    if not sizes:
        return None
    x, y, r, b = line.region
    area = _edges(frame[y-1:b+1, x-1:r+1, :3])[1:-1, 1:-1]
    best = None
    for (width, height), glyphs in sizes:
        maps = [cv2.matchTemplate(area, glyph, cv2.TM_CCOEFF_NORMED) for glyph, _ in glyphs]
        span = area.shape[1]-width+1
        # 各字可比整行位置偏 1 像素（取整和字距误差）。
        total = sum(cv2.dilate(m, np.ones((3, 3), np.uint8))[:, at:at+span] for m, (_, at) in zip(maps, glyphs))
        _, value, _, (left, top) = cv2.minMaxLoc(total)
        if best is None or value > best[0]:
            best = value, left, top, width, height, glyphs, maps
    _, left, top, width, height, glyphs, maps = best
    scores, contrasts = [], []
    for m, (glyph, at) in zip(maps, glyphs):
        x0, y0 = max(0, left+at-1), max(0, top-1)
        _, score, _, (dx, dy) = cv2.minMaxLoc(m[y0:top+2, x0:left+at+2])
        patch = area[y0+dy:y0+dy+glyph.shape[0], x0+dx:x0+dx+glyph.shape[1]]
        scores.append(score)
        contrasts.append(float((patch*glyph).sum() / (glyph*glyph).sum()))
    return min(scores), min(contrasts), (x+left+width//2, y+top+height//2)


def lettering_confirmed(frame, line):
    seen = lettering(frame, line)
    return bool(seen and seen[0] >= line.edge and seen[1] >= CONTRAST
                and all(abs(seen[2][i]-line.centre[i]) <= OFF[i] for i in (0, 1)))
