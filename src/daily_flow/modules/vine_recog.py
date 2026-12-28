"""红藤手牌、点选与取消的画面核验。输入是 OK 归一化后的 BGR 客户区。

移植自 silverpalace-auto/recog.py，cb9afc49b2a3a82a46810cbf821d21b014a68244。
Copyright (c) 2026 Gloaming02. MIT，见 licenses/silverpalace-auto-MIT.txt。
只使用本项目清单内的牌角；普通、抬起各有一套实测尺寸，无需学习或生成模板。
"""
from functools import lru_cache
from hashlib import sha256
from itertools import combinations
from pathlib import Path

from src.daily_flow.modules.vine_rules import HAND_COUNTS, LIVE_HAND_COUNTS, MASKED, RANKS


# 两个槽读到同一牌面时的核对（#196），见 _twin_conflict。清单内 26 份实机牌角的墨色、纸色中位数相差不超过 3；
# 按实机尺寸合成的牌在 720p～4K 归一化后相差不超过 11，悬停倾斜 6° 时偏移不超过 7。
TWIN_SHIFT = 10     # 两处牌角相对各自牌位的偏移之差（像素）
TWIN_LEVEL = 20     # 两处牌角墨色、纸色之差（0～255）
TWIN_DIM = 30       # 墨色与纸色同向变化（整张牌变暗或变亮）时纸色之差的上限；重影透出底色时两者反向
# 牌顶被上方亮底连成一片时，改由牌角、牌身和牌底判断（#198），见 _rest_state。只在牌顶已超出容差时使用。
# 实机启用 #198 规则（_rest_state 和 CORNER_LIMIT）的手牌数。只收牌底位置有实机画面依据的张数：
# 十一张来自上游 before/raised 两张实机图；八张来自 4K 实机录像和 #337 的停机图，抬起、落下和移动中的牌都核对过。
# 九、十张的亮底复核只在 vine-table 离线试算，实机牌顶超出容差仍拒绝。
LIVE_REST_COUNTS = frozenset({8, 11})
RAISED_TOP, LOWERED_TOP = 742, 809
REST_SHIFT = 4      # 牌角离停稳位置的纵向偏移（像素），比牌顶的 10 像素容差更严；移动中的牌会超出
CORNER_LIMIT = 10   # 牌顶正常时牌角的纵向偏移上限，与牌顶容差相同
REST_PAPER, REST_INK = 225, 90      # 牌角纸色下限、墨色上限，排除半透明重影
# 八张牌里相邻两张都抬起时，压在上面的那张会盖住另一张的牌角（#337），见 _shown_ranks：左邻盖住左上角、
# 右邻盖住右下角，各盖住字形左侧 18 列（右下角倒过来看）。只比余下部分时改用灰度，下限比整块牌角的 .80 高。
HIDDEN_COLUMNS = 18
SHOWN_SCORE, SHOWN_LEAD = .90, .08


def _slot_x(count, i):
    if count < 8:
        # 劳伦 5/8，手牌中心 969，牌距 113.6。点选位置在牌角右侧 35 像素。
        return round(934 + (i - (count-1)/2)*113.6)
    if count == 11:
        # 上游 v1.0.20 的 before/raised 两张实机图；本项目自有模板复读。
        return round(534 + 80.1*i)
    if count == 10:
        # 尔阁 10/10 的 16 张实机图已核对这组牌位（#193）。牌角横偏 -7～+1 像素，-7 只出现在抬起的牌上。
        return round(534 + 88.1*i)
    return 546 + 110*i if count == 8 else 534 + 98*i


def card_center_x(count, i):
    return _slot_x(count, i)+35


def _layout(band, count):
    """按亮带估计重叠间距。牌数以当前牌桌的完整读数为准，不从上一手继承。"""
    import numpy as np

    if count not in HAND_COUNTS:
        # 张数只看文字。两端紧邻的牌位也有牌时，不能把一长排的中间几张当成整手。
        if any(_card_top(band, _slot_x(count, i)-16) is not None for i in (-1, count)):
            return ()
        return [_card_top(band, _slot_x(count, i)-16) for i in range(count)]
    columns = np.flatnonzero((band[:, 300:1700] > 215).sum(axis=0) > 60) + 300
    if not len(columns):
        return ()
    span = int(columns[-1] - columns[0]) + 1
    pitch = 110 if abs(span - count*110) <= 10 else (span - 110) / (count - 1)
    lefts = [round(int(columns[0]) + i*pitch) for i in range(count)]
    # 首尾灰纹截短亮带，背景亮块也可能拉宽亮带。此时逐格按本地布局找牌头，
    # 不能把剩下的可见牌挪到其他格，也不能改变点击坐标。
    anchors = [_slot_x(count, i)-16 for i in range(count)]
    if any(abs(left-base) > 12 for left, base in zip(lefts, anchors)):
        lefts = anchors
    return [_card_top(band, left) for left in lefts]


@lru_cache(maxsize=1)
def _templates():
    """仅缓存二值牌角，以及抬起牌角右侧的灰度（shown，只供 _shown_ranks）。缺失任一点数时，不能用最相近的其他点数替代。"""
    import cv2
    import numpy as np

    assets = Path(__file__).resolve().parents[3] / 'assets'
    templates = {'r': {}, 's': {}, 'shown': {}}
    try:
        for line in (assets / 'templates.sha256').read_text(encoding='utf8').splitlines():
            digest, name = line.split()
            key = name.removeprefix('sp_auto_vine_').split('_')[0]
            if (not name.startswith('sp_auto_vine_') or len(key) != 2
                    or key[0] not in templates or key[1] not in RANKS):
                continue
            raw = (assets / 'templates' / name).read_bytes()
            if sha256(raw).hexdigest() != digest:
                return None
            gray = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE)
            if gray is None or gray.shape != ((31, 32) if key[0] == 'r' else (36, 37)):
                return None
            glyph = (gray < 110).astype(np.uint8)
            if glyph.min() == glyph.max():
                return None
            templates[key[0]][key[1]] = glyph
            if key[0] == 's':       # 右边补四列纸色，留出左右滑动的余量
                templates['shown'][key[1]] = cv2.copyMakeBorder(
                    gray[:, HIDDEN_COLUMNS:], 0, 0, 0, 4, cv2.BORDER_CONSTANT, value=246)
    except (OSError, ValueError, cv2.error):
        return None
    if all(len(group) == len(RANKS) for group in templates.values()):
        return templates


# 「弃牌」两字的局部复核（#187）。按钮半透明，角色的亮色袖口会透过来，整块模板得分随底色下降。
# 这里只比较笔画边缘的方向和位置：缓变的底色几乎没有梯度，不影响结果；两字分别核对，取较差的一个，
# 所以同样含「牌」字的「出牌」不能顶替。合成对照见 tasks/187-vine-discard/HANDOFF.md。
DISCARD_AT = (650, 675)              # 模板原位置，也是 1080p 下的按钮文字位置
DISCARD_ROWS = (4, 28)               # 模板内两字所在的行
DISCARD_COLUMNS = ((5, 28), (27, 50))  # 「弃」「牌」各自的列
DISCARD_SHIFT = 3                    # 允许的位移（像素）；两字的位移还须一致（相差不超过 1）
DISCARD_EDGE = .55                   # 边缘相关度下限。合成「出牌」等反例最高约 .42；个别复杂背景下真按钮也会低于此值而不认
DISCARD_CONTRAST = .15               # 笔画对比度相对模板的下限，排除几乎看不见的字
# 弃牌次数在同一按钮上，亮底盖到数字时整块数字模板同样读不出。按同一办法与 0～4 全部比较，
# 既要达到下限，又要明显领先第二名；读数还须等于上次确认的次数才采用，见 vine.Player._review_table。
DIGIT_AT = (704, 678)
DIGIT_ROWS = (3, 24)
DIGIT_COLUMNS = (3, 17)              # 只取括号以内
DIGIT_SHIFT = 2
DIGIT_EDGE = .60
DIGIT_MARGIN = .20


def _edges(image):
    import cv2

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.merge([cv2.Sobel(gray, cv2.CV_32F, 1, 0), cv2.Sobel(gray, cv2.CV_32F, 0, 1)])


def template_image(key, at, shape):
    """清单内的模板图。文件缺失、尺寸或校验不符时返回 None，局部复核随之不成立。"""
    import cv2
    import numpy as np

    assets = Path(__file__).resolve().parents[3] / 'assets'
    name = f'sp_auto_vine_{key}_1920x1080_{at[0]}_{at[1]}.png'
    try:
        raw = (assets / 'templates' / name).read_bytes()
        if f'{sha256(raw).hexdigest()}  {name}' not in (
                assets / 'templates.sha256').read_text(encoding='utf8').splitlines():
            return None
        image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        return image if image is not None and image.shape == shape else None
    except (OSError, ValueError, cv2.error):
        return None


def _button_edges(key, at, shape):
    image = template_image(key, at, shape)
    return None if image is None else _edges(image)


@lru_cache(maxsize=1)
def _discard_glyphs():
    edges = _button_edges('discard', DISCARD_AT, (35, 52, 3))
    if edges is not None:
        return tuple(edges[slice(*DISCARD_ROWS), slice(*columns)].copy() for columns in DISCARD_COLUMNS)


@lru_cache(maxsize=1)
def _digit_glyphs():
    """0～4 缺一不可：少一个时不能用剩下最像的数字代替。"""
    edges = [_button_edges(f'd{n}', DIGIT_AT, (27, 20, 3)) for n in range(5)]
    if all(e is not None for e in edges):
        return tuple(e[slice(*DIGIT_ROWS), slice(*DIGIT_COLUMNS)].copy() for e in edges)


def _compare(frame, at, rows, columns, shift, glyph):
    """在 at 附近 shift 像素内找 glyph，返回 (相关度, 相对对比度, x 位移, y 位移)。"""
    import cv2

    (left, top), pad = at, shift+1      # 多取一像素，Sobel 的边界外推不进入比较
    area = _edges(frame[top+rows[0]-pad:top+rows[1]+pad, left+columns[0]-pad:left+columns[1]+pad, :3])[1:-1, 1:-1]
    _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, glyph, cv2.TM_CCOEFF_NORMED))
    patch = area[y:y+glyph.shape[0], x:x+glyph.shape[1]]
    return score, float((patch*glyph).sum() / (glyph*glyph).sum()), x, y


def _full_frame(frame):
    import numpy as np

    return (isinstance(frame, np.ndarray) and frame.shape in ((1080, 1920, 3), (1080, 1920, 4))
            and frame.dtype == np.uint8)


def discard_lettering(frame):
    """返回 (边缘相关度, 相对对比度)，均取两字中较差者；画面或模板不可用、两字错位时返回 None。"""
    glyphs = _discard_glyphs() if _full_frame(frame) else None
    if not glyphs:
        return None
    one, two = (_compare(frame, DISCARD_AT, DISCARD_ROWS, columns, DISCARD_SHIFT, glyph)
                for columns, glyph in zip(DISCARD_COLUMNS, glyphs))
    if abs(one[2]-two[2]) > 1 or abs(one[3]-two[3]) > 1:
        return None
    return min(one[0], two[0]), min(one[1], two[1])


def discard_confirmed(frame) -> bool:
    seen = discard_lettering(frame)
    return seen is not None and seen[0] >= DISCARD_EDGE and seen[1] >= DISCARD_CONTRAST


def discard_digit(frame):
    """返回 (最像的次数, 相关度, 领先第二名, 相对对比度)；画面或模板不可用时返回 None。"""
    glyphs = _digit_glyphs() if _full_frame(frame) else None
    if not glyphs:
        return None
    found = sorted(((*_compare(frame, DIGIT_AT, DIGIT_ROWS, DIGIT_COLUMNS, DIGIT_SHIFT, glyph)[:2], n)
                    for n, glyph in enumerate(glyphs)), reverse=True)
    score, contrast, n = found[0]
    return n, score, score-found[1][0], contrast


def discard_count(frame):
    """按笔画边缘读弃牌次数；不够清楚或与其他数字接近时返回 None。"""
    seen = discard_digit(frame)
    if seen and seen[1] >= DIGIT_EDGE and seen[2] >= DIGIT_MARGIN and seen[3] >= DISCARD_CONTRAST:
        return seen[0]


@lru_cache(maxsize=3)
def _counter_glyphs(prefix):
    import cv2

    at = DIGIT_AT if prefix == 'd' else (1240, 678)
    glyphs = {}
    for n in range(0 if prefix == 'd' else 1, 5):
        key = 'p1_clear' if prefix == 'p' and n == 1 else f'{prefix}{n}'
        image = template_image(key, at, (27, 20, 3))
        if image is None:
            return None
        digit = image[slice(*DIGIT_ROWS), slice(*DIGIT_COLUMNS)]
        glyphs[n] = cv2.cvtColor(digit, cv2.COLOR_BGR2GRAY)
    return glyphs


def button_digit(frame, prefix):
    """小窗里括号会偏移。只比括号内的数字，须唯一且与整句文字相符。"""
    import cv2

    glyphs = _counter_glyphs(prefix)
    if not glyphs:
        return None
    x = DIGIT_AT[0] if prefix == 'd' else 1240
    area = cv2.cvtColor(frame[672:710, x-6:x+26, :3], cv2.COLOR_BGR2GRAY)
    found = {n for n, glyph in glyphs.items() if cv2.matchTemplate(area, glyph, cv2.TM_CCOEFF_NORMED).max() >= .78}
    if prefix == 'd':
        edge = discard_count(frame)
        if edge is not None:
            found.add(edge)
    return found.pop() if len(found) == 1 else None


def _card_top(band, left):
    """检测连续亮边和牌身。只查两个已知牌位附近，排除上方亮按钮。"""
    import numpy as np

    rows = (band[:100, left+52:left+83] > 215).mean(axis=1) > .8
    runs = rows[:-3] & rows[1:-2] & rows[2:-1] & rows[3:]
    for y in np.flatnonzero(runs):
        if (band[y:y+150, left+8:left+100] > 200).mean() > .5:
            # 背景亮线不能代替白色牌头。假亮边之后仍需找到真实牌面。
            if (band[y:y+40, left+8:left+83] > 200).mean() >= .7:
                return 720 + int(y)


def _rank_scores(gray, templates):
    import cv2
    import numpy as np

    glyph = (gray < 110).astype(np.uint8)
    return sorted(((cv2.matchTemplate(glyph, t, cv2.TM_CCOEFF_NORMED).max(), r)
                   for r, t in templates.items()), reverse=True)


def _rank(frame, x, y, templates):
    """按本地牌角尺寸留出偏移余量，复核最高分与次高分的间隔。"""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(frame[y-28:y+29, x-33:x+32, :3], cv2.COLOR_BGR2GRAY)
    scores = _rank_scores(gray, templates)
    score, rank = scores[0]
    gap = score - scores[1][0]
    if gap >= .15 and score >= .65:
        score = max(score, .85)
    if score >= .8 and scores[1][0] < .8:
        return rank
    # 鼠标悬停会使未选牌略微倾斜。只按可见白边估计一次角度，不遍历角度猜点数。
    if y != 827 or score < .70 or gap < .05 or scores[1][0] >= .8:
        return None
    edge = frame[793:820,x:x+72,:3].min(axis=2) > 215
    heights = edge.argmax(axis=0)
    valid = (heights >= 5) & (heights <= 25)
    if valid.sum() < 66:
        return None
    slope = (np.median(heights[-12:])-np.median(heights[:12])) / 60
    intercepts = heights - slope*np.arange(72)
    if not .03 <= abs(slope) <= .16 or np.std(intercepts[valid]) > 1.4:
        return None
    rotation = cv2.getRotationMatrix2D((33,28), round(np.degrees(np.arctan(slope))), 1)
    upright = cv2.warpAffine(gray, rotation, (65,57), borderMode=cv2.BORDER_REPLICATE)
    corrected = _rank_scores(upright, templates)
    if (corrected[0][1] == rank and corrected[0][0] >= .78 and corrected[0][0] > score
            and corrected[1][0] < .8 and corrected[0][0] - corrected[1][0] >= .08):
        return rank


def _shown_ranks(frame, i, glyphs):
    """抬起的牌左上、右下两处牌角露出的部分各读成什么点数，不够清楚的为 None（#337）。只用于八张牌。

    取样处在两张邻牌都压上来时仍然露着，不必判断谁在上面。"""
    import cv2

    x = _slot_x(8, i) + round(.37*i)        # 实际牌距约 110.4
    face = cv2.cvtColor(frame[746:929, x-6:x+81, :3], cv2.COLOR_BGR2GRAY)      # 四边与牌面中心等距
    ranks = []
    for corner in (face, cv2.rotate(face, cv2.ROTATE_180)):
        best, second = sorted(((cv2.matchTemplate(glyph, corner[1:35, :19], cv2.TM_CCOEFF_NORMED).max(), rank)
                               for rank, glyph in glyphs.items()), reverse=True)[:2]
        ranks.append(best[1] if best[0] >= SHOWN_SCORE and best[0]-second[0] >= SHOWN_LEAD else None)
    return ranks


def _suit(frame, x, y):
    """保留本地颜色票数和领先幅度，并用上游 HSV 分区排除冲突。"""
    import cv2

    area = frame[y+21:y+110, x+5:x+77, :3]
    b, g, r = cv2.split(area.astype('int16'))
    counts = sorted((int(mask.sum()), name) for mask, name in (
        ((r-b > 38) & (r-g > 37), 'R'), ((g-r > 21) & (g-b > 7), 'G'),
        ((b-r > 28) & (b-g > 17), 'B'), ((r-b > 40) & (g-b > 25) & (r-g < 60), 'Y')))
    count, name = counts[-1]
    if count < 400 or count <= 1.4 * counts[-2][0]:
        return None
    h, s, v = cv2.split(cv2.cvtColor(area, cv2.COLOR_BGR2HSV))
    # 国服录像中绿色羽毛饱和度约 70，原版的 S > 90 会滤掉整个图案。
    h = h[(s > 45) & (v > 60)]
    votes = {'R': (h < 8) | (h > 165), 'Y': (h >= 12) & (h <= 32),
             'G': (h >= 40) & (h <= 90), 'B': (h >= 95) & (h <= 130)}
    if h.size >= 40 and votes[name].mean() >= .6:
        return name


def _gray_card(frame, x, y):
    """原有灰纹保护：各段须有连续中灰纹理，排除桌面、纯色遮挡和噪声。"""
    import numpy as np

    area = frame[y-13:y+141, x-10:x+73, :3].astype('int16')
    if area.shape != (154, 83, 3):
        return False
    neutral = np.ptp(area, axis=2) <= 12
    gray = area.mean(axis=2)
    if neutral.mean() < .95 or not 65 <= gray.mean() <= 150 or not 15 <= gray.std() <= 55:
        return False
    for part in np.array_split(gray, 3):
        if ((part > 45) & (part < 192)).mean() < .78 or part.std() < 10:
            return False
    return all(1.5 < np.abs(np.diff(gray, axis=axis)).mean() < 24 for axis in (0, 1))


def _corner(frame, x, y, glyph, hidden=0):
    """牌角字形的实际位置和明暗：(相对本槽的 x 偏移, y 偏移, 墨色, 纸色)。只用于比较同牌面的两张牌。

    hidden 是字形左侧被邻牌盖住的列数，这些列不参与明暗。"""
    import cv2
    import numpy as np

    gray = cv2.cvtColor(frame[y-28:y+29, x-33:x+32, :3], cv2.COLOR_BGR2GRAY)
    _, _, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate((gray < 110).astype(np.uint8), glyph, cv2.TM_CCOEFF_NORMED))
    h, w = glyph.shape
    patch, glyph = gray[top:top+h, left+hidden:left+w], glyph[:, hidden:]
    paper = cv2.dilate(glyph, np.ones((3, 3), np.uint8)) == 0      # 去掉笔画边缘的过渡像素
    return (left + w//2 - 33, top + h//2 - 28,
            int(np.median(patch[glyph == 1])), int(np.median(patch[paper])))


def _twin_conflict(one, other):
    """两个槽读到同一牌面时，核对它们是否像两张各自完整的实体牌（#196）；没有疑点返回空串。

    每槽的取样窗口互不重叠（牌距不小于 80，窗口宽 65），同一处牌角不可能同时支持两个槽。这里再排除
    移动中的重影：真实的两张牌各在自己牌位的同一处、明暗相同；重影的位置或明暗会与原牌不同。"""
    if max(abs(one[0]-other[0]), abs(one[1]-other[1])) > TWIN_SHIFT:
        return '牌角位置不一致'
    ink, paper = one[2]-other[2], one[3]-other[3]
    if abs(ink) > TWIN_LEVEL or abs(paper) > (TWIN_DIM if ink*paper > 0 else TWIN_LEVEL):
        return '牌角明暗不一致'
    return ''


def _bottom(frame, x):
    """牌底位置：落下的牌盖住 955～962 行，抬起的牌已离开。返回 'up'、'down' 或 None（两者都不像）。

    取样与阈值沿用 selection_matches 对十一张牌的下缘核对。"""
    strip = frame[955:963, x+25:x+55, :3]
    white = (strip.min(axis=2) > 200).mean()
    return 'down' if white >= .60 else 'up' if white < .10 else None


def _top_off(top):
    return top is not None and min(abs(top-RAISED_TOP), abs(top-LOWERED_TOP)) > 10


def _rest_state(frame, x, top, templates):
    """牌顶超出容差时，用不受上方亮底影响的证据判断牌是否停稳（#198）。返回 (是否抬起或 None, 冲突说明)。

    只处理「检测到的牌顶偏高」：亮底接在牌顶上方。牌底先给出抬起或落下，牌角须停在该状态的位置、
    明暗正常，牌头和牌身须从该状态的牌顶开始。任何一项不符都不采用，不参考相邻牌的高度。"""
    side = _bottom(frame, x)
    if side is None:
        return None, '牌顶偏离，牌底位置不明'
    up = side == 'up'
    rest, y, group = ((RAISED_TOP, 764, templates['s']) if up else (LOWERED_TOP, 827, templates['r']))
    if top > rest:
        return None, '牌顶偏低，与牌底不符'
    rank = _rank(frame, x, y, group)
    if not rank:
        return None, '牌顶偏离，牌底对应的位置没有牌角'
    _, shift, ink, paper = _corner(frame, x, y, group[rank])
    if abs(shift) > REST_SHIFT:
        return None, '牌顶偏离，牌角也不在停稳位置'
    if ink > REST_INK or paper < REST_PAPER:
        return None, '牌顶偏离，牌角明暗异常'
    body = frame[rest:rest+150, x-8:x+84, :3].min(axis=2) > 200
    if body[:40, :75].mean() < .7 or body.mean() <= .5:
        return None, '牌顶偏离，牌头或牌身不完整'
    return up, ''


def _read_slot(frame, hit, count, i, top, templates):
    """独立读一个牌位，返回 (牌面, 是否抬起, 未读出的原因)。牌面为 None 时整手不能使用。"""
    x = _slot_x(count, i)
    up = top is not None and top < 809 - 15
    if _top_off(top):
        if count not in LIVE_REST_COUNTS:
            return None, up, '牌顶不在抬起或落下的位置'
        # 发牌、抬起或落下途中，或亮底接在牌顶上方：只有其他证据一致时才继续。
        rest, why = _rest_state(frame, x, top, templates)
        if rest is None:
            return None, up, why
        up = rest
    y, prefix = (764, 's') if up else (827, 'r')
    suit = _suit(frame, x, y)
    if top is None and (suit or frame[753:777, x+29:x+62, :3].mean() > 210
                        or not _gray_card(frame, x, y)):
        return None, up, '没有牌顶，也不是灰纹牌'
    rank = _rank(frame, x, y, templates[prefix])
    read = {rank} - {None}

    def seen(**kw):
        return {r for r in RANKS if hit(prefix+r, x-33, y-28, x+32, y+29, threshold=.825, **kw)}
    # 重新识别放宽的档位只在原阈值读不出时再试，不能把读得出的变成冲突：不是 1080p 的窗口里模板会缩放着比，
    # 放宽以后 3 的牌角上 J 也够分，手里有 3 时每次重新识别都会读不全。
    found = read if hit is None else getattr(hit, 'read_relax', False) and seen(strict=True) or seen()
    one, two = _shown_ranks(frame, i, templates['shown']) if up and count == 8 else (None, None)
    if one and one == two and read | found <= {one}:
        rank = one      # 牌角被邻牌盖住时，两种整块读法可能只有一种够分，也可能都不够
    elif found != read or read and {one, two} - {None, rank}:
        # 邻牌还在移动时会多盖几列，整块读法可能把别的点数都读成 J；露出的部分对不上时不采用。
        return None, up, '牌角两种读法不一致'
    # 复核另一高度，不能把重影、遮挡或双重牌角解释为成功点选。
    if _rank(frame, x, 827 if up else 764, templates['r' if up else 's']):
        return None, up, '上下两处都有牌角'
    if top is None and not rank:
        return MASKED, up, ''
    if not rank or not suit:
        return None, up, '点数或花色未读出'
    if count in LIVE_REST_COUNTS and abs(_corner(frame, x, y, templates[prefix][rank])[1]) > CORNER_LIMIT:
        # 上方亮底可使移动中的牌看起来牌顶到位（#198）：牌角须在同一容差内。
        return None, up, '牌顶与牌角位置不一致'
    return rank+suit, up, ''


def _twin_conflicts(frame, count, slots, templates):
    """slots: {槽: (牌面, 是否抬起)}。逐对核对同牌面的牌位，返回 [(前一槽, 后一槽, 原因)]。没有重复牌面时不做任何事。"""
    def corner(i, up, rank):
        x, y, group = _slot_x(count, i), 764 if up else 827, templates['s' if up else 'r']
        return i, _corner(frame, x, y, group[rank], 0 if _rank(frame, x, y, group) else HIDDEN_COLUMNS)

    groups = {}
    for i, (face, up) in slots.items():
        if face != MASKED:
            groups.setdefault(face, []).append((i, up))
    found = []
    for face, members in groups.items():
        if len(members) < 2:
            continue
        corners = [corner(i, up, face[0]) for i, up in members]
        found += [(a, b, why) for (a, one), (b, other) in combinations(corners, 2)
                  if (why := _twin_conflict(one, other))]
    return found


def _start(frame, count):
    """整手共用的前置检查，返回 (各槽牌顶, 牌角模板) 或 None。"""
    import numpy as np

    if (type(count) is not int or count not in LIVE_HAND_COUNTS or not isinstance(frame, np.ndarray)
            or frame.shape not in ((1080, 1920, 3), (1080, 1920, 4)) or frame.dtype != np.uint8):
        return None
    templates = _templates()
    if not templates:
        return None
    a = frame[720:970]
    band = np.minimum(np.minimum(a[..., 0], a[..., 1]), a[..., 2])
    tops = _layout(band, count)
    return (tops, templates) if tops else None


def _scan(frame, hit, count):
    started = _start(frame, count)
    if not started:
        return None
    tops, templates = started
    cards, raised = [], []
    for i, top in enumerate(tops):
        face, up, _ = _read_slot(frame, hit, count, i, top, templates)
        if face is None:
            return None
        cards.append(face)
        if up:
            raised.append(i)
    if len(raised) > 5 or count - cards.count(MASKED) < min(5, count):
        return None
    # 牌面相同不代表同一张牌（#196）：每个牌位是一张实体牌，只有位置和明暗对不上时才拒绝。
    slots = {i: (face, i in raised) for i, face in enumerate(cards)}
    if len(set(cards)) != len(cards) and _twin_conflicts(frame, count, slots, templates):
        return None
    return tuple(cards), tuple(raised)


def _drift(frame, count, i, templates):
    """在半个牌距内找最像的牌角，返回 (横偏, 纵偏, 得分)；都不像时返回 None。

    只供核对预定牌位与画面相差多少，范围比读牌宽，不用于读牌或点击。"""
    import cv2
    import numpy as np

    x, reach = _slot_x(count, i), (_slot_x(count, 1)-_slot_x(count, 0))//2
    best = None
    for y, prefix in ((764, 's'), (827, 'r')):
        gray = cv2.cvtColor(frame[y-28:y+29, x-16-reach:x+17+reach, :3], cv2.COLOR_BGR2GRAY)
        glyph = (gray < 110).astype(np.uint8)
        for t in templates[prefix].values():
            _, score, _, (left, top) = cv2.minMaxLoc(cv2.matchTemplate(glyph, t, cv2.TM_CCOEFF_NORMED))
            h, w = t.shape
            if score >= .8 and (best is None or score > best[2]):
                best = left+w//2-16-reach, top+h//2-28, round(float(score), 3)
    return best


def corner_row(frame):
    """整排牌角的实际位置，不依赖预定牌位和张数，只供离线核对；不返回牌面。

    「牌角位置」逐个给出牌角中心横坐标、高度和得分；「亮牌行」是牌面亮带的左右边。"""
    import cv2
    import numpy as np

    templates = _templates() if _full_frame(frame) else None
    if not templates:
        return None
    left, found = 300, []
    for name, y, prefix in (('抬起', 764, 's'), ('落下', 827, 'r')):
        gray = cv2.cvtColor(frame[y-28:y+29, left:1700, :3], cv2.COLOR_BGR2GRAY)
        glyph = (gray < 110).astype(np.uint8)
        score = np.max([cv2.matchTemplate(glyph, t, cv2.TM_CCOEFF_NORMED).max(axis=0)
                        for t in templates[prefix].values()], axis=0)
        half = next(iter(templates[prefix].values())).shape[1]//2
        while score.max() >= .8:
            x = int(score.argmax())
            found.append({'x': left+x+half, '高度': name, '得分': round(float(score[x]), 3)})
            score[max(0, x-25):x+26] = -1
    band = frame[720:970, 300:1700, :3].min(axis=2)
    columns = np.flatnonzero((band > 215).sum(axis=0) > 60) + 300
    return {'牌角位置': sorted(found, key=lambda item: item['x']),
            '亮牌行': [int(columns[0]), int(columns[-1])] if len(columns) else None}


def slot_report(frame, count=8, hit=None, measure=False):
    """逐槽诊断，供离线对照；不返回牌面，不授权点击。画面或模板不可用时返回 None。

    hit 与 read_hand 相同；给出时同样核对模板与牌角的两种读法。
    measure 为真时另给「最近牌角」：半个牌距内最像的牌角与预定牌位相差多少，可能是相邻的牌。
    「牌角」是读到的牌角相对停稳位置的偏移和明暗；没有采用的牌位也列出，便于看出是哪项证据不符。"""
    started = _start(frame, count)
    if not started:
        return None
    tops, templates = started
    rows, slots = [], {}
    for i, top in enumerate(tops):
        try:
            face, up, why = _read_slot(frame, hit, count, i, top, templates)
        except RuntimeError as error:       # 同一牌角有多个匹配
            face, up, why = None, False, str(error)
        x = _slot_x(count, i)
        row = {'槽': i+1, '牌顶': top, '牌底': {'up': '抬起', 'down': '落下'}.get(_bottom(frame, x), '不明'),
               '抬起': up if face else None,        # 没有读出的牌位不下结论
               '依据': '未采用' if not face else '牌底、牌角和牌身' if _top_off(top) else '牌顶',
               '结果': '灰纹牌' if face == MASKED else '已读出' if face else why}
        if face and face != MASKED:
            same = next((j for j, seen in slots.items() if seen[0] == face), None)
            if same is not None:
                row['同牌面'] = same+1
        for name, y, prefix in (('抬起', 764, 's'), ('落下', 827, 'r')):
            rank = _rank(frame, x, y, templates[prefix])
            if rank:
                row.setdefault('牌角', {})[name] = dict(zip(
                    ('横偏', '纵偏', '墨色', '纸色'), _corner(frame, x, y, templates[prefix][rank])))
        if measure:
            found = _drift(frame, count, i, templates)
            row['最近牌角'] = dict(zip(('横偏', '纵偏', '得分'), found)) if found else None
        if face:
            slots[i] = face, up
        rows.append(row)
    for a, b, why in _twin_conflicts(frame, count, slots, templates):
        rows[b] |= {'结果': f'与第 {a+1} 槽{why}', '抬起': None, '依据': '未采用'}
    return rows


def unread_reason(frame, count=8, hit=None):
    """手牌未读全时第一个有疑点的牌位和原因，只供停止说明；没有定位到时返回空串。"""
    # 十张手牌读不全时，写明最近的牌角偏差，便于核对牌位。
    for row in slot_report(frame, count, hit, measure=count == 10) or ():
        if row['结果'] not in ('已读出', '灰纹牌'):
            drift = row.get('最近牌角')
            moved = f"，最近的牌角横向相差 {drift['横偏']:+d} 像素" if drift else ''
            return f"第 {row['槽']} 张：{row['结果']}{moved}"
    return ''


def read_hand(frame, hit, count=8):
    """与 Player.step 的 match 回调配套，返回 (牌面, 抬起的零基索引) 或 None。"""
    if callable(hit):
        return _scan(frame, hit, count)


def selection_matches(frame, before, after) -> bool:
    """逐次核验点选；旧状态可已有抬起牌。必须由新画面证实唯一变化。"""
    if not all(isinstance(s, dict) and s.get('page') == 'hand' for s in (before, after)):
        return False
    count = before.get('hand_size')
    cards = before.get('cards')
    if (count not in LIVE_HAND_COUNTS or not isinstance(cards, tuple) or len(cards) != count
            or before.get('action') not in ('play', 'discard')
            or any(type(s.get(k)) is not int for s in (before, after) for k in ('hand_size', 'plays', 'discards'))
            or before.get('plays') not in range(1, 5) or before.get('discards') not in range(5)
            or (before['action'] == 'discard' and not before['discards'])
            or any(before.get(k) != after.get(k)
                   for k in ('cards', 'hand_size', 'plays', 'discards', 'scores', 'action', 'choice', 'limit'))):
        return False
    old, new, choice = before.get('selected'), after.get('selected'), before.get('choice')
    for slots in (old, new, choice):
        if (not isinstance(slots, tuple) or len(slots) > 5
                or any(type(i) is not int or not 0 <= i < count or cards[i] == MASKED for i in slots)
                or len(set(slots)) != len(slots)):
            return False
    changed = set(old) ^ set(new)
    if not choice or len(changed) != 1:
        return False
    i = changed.pop()
    if (i in new) != (i in choice):
        return False
    if before.get('click') != (card_center_x(count, i), 780 if i in old else 965):
        return False
    # after 已通过当前帧的 OK 唯一匹配，再独立重读牌角、花色、灰纹和上下位置。
    if _scan(frame, None, count) != (cards, new):
        return False
    if count >= 10:
        # 和上游的下缘证据交叉验证；不单靠它接受 OCR 冲突或无牌面。
        for j in range(count):
            if cards[j] == MASKED:
                continue
            x = card_center_x(count, j)
            strip = frame[955:963,x-10:x+20,:3]
            white = (strip.min(axis=2)>200).mean()
            if (white >= .10 if j in new else white < .60):
                return False
    return True
