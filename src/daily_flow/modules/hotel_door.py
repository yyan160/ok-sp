"""读旅馆左上角的房号、难度和选门提示。找门和走路在 hotel_sight、hotel_walk。"""
import re
from os.path import commonprefix
from unicodedata import normalize

from src.daily_flow.modules.hotel_difficulty import LEVELS, level_in, two_bars
from src.daily_flow.ocr import read as _read_scaled, read_region_words as _read

_NAMES = '|'.join(LEVELS)
_HARD = re.compile(rf'(?:{_NAMES})层级难度(III|II|IV|V)(?![IV])')
_IV_NOISE = re.compile(rf'(?:{_NAMES})层级难度(?:IIV|I{{1,2}}V|IV\S*)')
_CHAR = 22  # 左上角那一行一个字多宽（1080p 22，2K 21.75，4K 21.5）
_SPECKS = '·•・.,:;-_ '  # 半透明 HUD 背景亮点常被 OCR 误识别为前导圆点（如 ·进度 / ·5/8）
PROMPT = '选择一扇门进入下一房间'
_REWARD_OPTIONAL_PROMPT = '消耗精力换取奖励'
_DOOR_NAMES = '战斗', '精英战斗', '菁英战斗', '首领战斗', '补给商店', '随机事件'


def whole(words):
    """房号常被拆成「6」「/12」或「6/」「/12」两截读出来，接回一个词。"""
    out = []
    for word in words:
        both = (out[-1]+word).replace('//', '/') if out and '/' in (out[-1][-1:], word[:1]) else ''
        if re.fullmatch(r'(?:进度)?[1-9]\d?/[1-9]\d?', both):
            out[-1] = both
        else:
            out.append(word)
    return out


def parse_progress(words):
    """Read exactly one consistent hotel counter; enemy objectives are not counters."""
    if not level_in(''.join(words)):
        return None
    cleaned = whole(w.strip(_SPECKS) for w in words)
    # 原生 OCR 可能先返回数值，也可能先返回「进度」。不把远处的目标计数配给它。
    values = set()
    for i, word in enumerate(cleaned):
        match = re.fullmatch(r'(?:进度)?([1-9][0-9]*)/([1-9][0-9]*)', word)
        if not match:
            continue
        if not word.startswith('进度') and '进度' not in cleaned[max(i-1, 0):i+2]:
            return None
        values.add(tuple(map(int, match.groups())))
    if len(values) != 1:
        return None
    current, total = values.pop()
    return (current, total) if current <= total else None


def _slash_as_one(frame, task, text):
    """斜杠挨着数字，放大两倍有时读成 1：「进度3/8」成了「进度318」。画面不动就一直错。

    这时换 1.5 倍单独再读一遍房号，两遍只差斜杠这一笔才算。"""
    if not re.search(r'进度[1-9]\d?1[1-9]', text):
        return None
    again = ''.join(word for word, _ in _read_scaled(frame, task, (40, 110, 162, 217), scale=1.5))
    match = re.fullmatch(r'进度([1-9]\d?)/([1-9]\d?)', again)
    if match and f'进度{match[1]}1{match[2]}' in text and int(match[1]) <= int(match[2]):
        return int(match[1]), int(match[2])
    return None


def room_level(frame, task):
    """左上角写着的层级。"""
    if getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return None
    return level_in(''.join(_read(frame, task, 30, 108, 395, 281)))


def _tier_band(frame, width, dx):
    """难度数字和前面「辉煌岁月层级 难度」同色。画面被 HDR 或滤镜压暗时，按那行字换算回来，正常画面不动。"""
    import numpy as np
    line = frame[246:268, 56:232+dx, :3].reshape(-1, 3)
    scale = line[np.argsort(line[:, 1])[-60:]].mean(axis=0) / (167, 229, 241)
    band = frame[248:265, 236+dx:236+width+dx, :3]
    if scale.min() < .6 or scale.min() >= .96:
        return band
    scale[scale >= .96] = 1
    return np.minimum(band/scale, 255)


def single_tier_bar(frame, dx=0):
    """dx 是难度比「辉煌岁月层级」那一行靠右多少：层级名多一个字，后面的都往右挪一个字。"""
    import numpy as np
    band = _tier_band(frame, 52, dx)
    low, green = band.min(axis=2), band[:,:,1]
    # 半透明 HUD 后的亮柱会产生竖线。保留浅金色字形及白色高光。
    bright = (low > 145) & (green >= 205)
    columns = np.flatnonzero(bright.sum(axis=0) >= 11)
    # 字距随窗口大小变：这一竖 1080p 在第 252 列，2K 第 249 列，4K 第 246 列。
    if not (1 <= len(columns) <= 5 and columns[-1]-columns[0] < 5 and 244 <= 236+columns.mean() <= 255):
        return False
    # II、III、IV 也有一竖会落在这里，但旁边还有别的笔画，缩放后可能暗一些。
    strokes = (bright | (low > 120) & (green >= 165) & (green-low >= 35)).sum(axis=0)
    beside = *strokes[max(0, columns[0]-9):max(0, columns[0]-1)], *strokes[columns[-1]+2:columns[-1]+10]
    return max(beside) < 5 and bool((bright[:, 24:].sum(axis=0) < 5).all())


def double_tier_bar(frame, dx=0):
    band = _tier_band(frame, 54, dx)
    # 缩放会压暗细线。较暗的笔画还要有浅金色，避免把灰墙算进去。
    low, green = band.min(axis=2), band[:,:,1]
    bright = (low > 145) & (green >= 205)
    gold = (low > 120) & (green >= 165) & (green-low >= 35)
    return two_bars((bright | gold).sum(axis=0))


def _matches_iv_mask(mask):
    import numpy as np
    cols = mask.sum(axis=0)
    tall = np.flatnonzero(cols[:14] >= 13)
    if tall.size == 0:
        return False
    splits = np.where(np.diff(tall) > 1)[0] + 1
    runs = np.split(tall, splits)
    if len(runs) != 1:
        return False
    start, end = int(runs[0][0]), int(runs[0][-1])
    width = end - start + 1
    if not (2 <= start <= 10 and 1 <= width <= 4):
        return False
    gap_end = end + 1
    while gap_end < len(cols) and cols[gap_end] <= 2 and gap_end - (end + 1) < 4:
        gap_end += 1
    if not (1 <= gap_end - (end + 1) <= 4):
        return False
    v_cols = cols[gap_end:gap_end + 16]
    return bool(v_cols.size >= 8 and int(v_cols.max()) <= 12 and int((v_cols >= 6).sum()) >= 6)


def _iv_glyph(frame, dx=0):
    """核对房间难度行 `IV` 字形：优先暖金色通道抗白色背景图标遮挡，低饱和画面再退回对比度掩码。"""
    import numpy as np
    if frame is None or getattr(frame, 'shape', ())[:2] != (1080, 1920):
        return False
    band = frame[245:268, 232+dx:266+dx, :3]
    b = band[:, :, 0].astype(np.int16)
    g = band[:, :, 1].astype(np.int16)
    r = band[:, :, 2].astype(np.int16)
    gold = (r - b >= 18) & (g - b >= 10) & (r >= 120) & (g >= 110)
    if _matches_iv_mask(gold):
        return True
    if int(gold.sum()) >= 40:
        return False
    bg = np.median(g)
    rel = (
        ((g - bg >= 20) & (r >= b + 8) & (g >= 55))
        | ((band.min(axis=2) >= 170) & (g >= 188))
    )
    return _matches_iv_mask(rel)


def _read_gold_tier(frame, task):
    import numpy as np
    crop = frame[235:280, 26:410, :3]
    b = crop[:, :, 0].astype(np.int16)
    g = crop[:, :, 1].astype(np.int16)
    r = crop[:, :, 2].astype(np.int16)
    mask = (r - b >= 14) & (g - b >= 8) & (r >= 90) & (g >= 80)
    if int(mask.sum()) < 80:
        return ''
    cleaned = np.zeros((280, 410, 3), dtype=frame.dtype)
    cleaned[235:280, 26:410, :3] = np.where(mask[:, :, None], crop, 0)
    return ''.join(_read(cleaned, task, 26, 235, 410, 280))


def room_evidence(frame, task):
    if frame is None or frame.shape[:2] != (1080, 1920):
        return None, None
    words = _read(frame, task, 30, 108, 395, 281)
    name = level_in(''.join(words))
    if name is None:
        # 商人头上的「补给商店」会飘到层级名后面，把那一行读花。房号单独读得出来就照样算，难度留空。
        return _counter_alone(frame, task, words) if '层级' in ''.join(words) else None, None
    dx = _CHAR*(len(name)-4)
    progress, tier = _room_evidence(frame, task, words, name, dx)
    # 深色木板房里 OCR 会把「难度 II」多读一条成 III，以画面上的竖线条数为准。
    return progress, 'II' if tier == 'III' and double_tier_bar(frame, dx) else tier


def _room_evidence(frame, task, words, name, dx):
    progress = parse_progress(words) or _counter_alone(frame, task, words)
    if progress is None:
        # 背景亮线可使宽裁区丢失分子。只补缺失值，不覆盖冲突的完整计数。
        text = ''.join(words)
        if ('进度' not in text or text.count('/') > 1
                or any(re.search(r'\d+/\d+', word) for word in words)):
            return None, None
        detail = _read(frame, task, 38,108,329,278)
        progress = parse_progress(detail)
        if not progress:
            return None, None
        counter = whole(_read(frame, task, 40,110,162,217))
        expected = f'{progress[0]}/{progress[1]}'
        if sorted(counter) != sorted(('进度',expected)) and tuple(counter) != ('进度'+expected,):
            return None, None
        for word in words:
            if '/' in word:
                left,right = word.removeprefix('进度').split('/')
                if (left and left!=str(progress[0])) or (right and right!=str(progress[1])):
                    return None, None
        detail_text = ''.join(detail)
        if (hard := _HARD.search(detail_text)) and hard[1] != 'V':
            return progress, hard[1]
    else:
        detail_text = ''

    def resolve_hard(tier, *texts):
        if tier != 'V':
            return tier
        if any((m := _HARD.search(t)) and m[1] == 'IV' for t in texts):
            return 'IV'
        has_iv_noise = any(_IV_NOISE.search(t) for t in texts)
        if _iv_glyph(frame, dx):
            if has_iv_noise:
                return 'IV'
            gold_text = _read_gold_tier(frame, task)
            if ((m := _HARD.search(gold_text)) and m[1] == 'IV') or _IV_NOISE.search(gold_text):
                return 'IV'
            return None
        if has_iv_noise:
            return None
        return 'V'

    # 强制保留明确的高难度；不能因后面有其他文字而降为局部残缺读数 I。
    wide = ''.join(words)
    if (hard := _HARD.search(wide)) and hard[1] != 'V':
        return progress, hard[1]
    line = ''.join(_read(frame, task, 28, 235, 410, 280))
    if (hard := _HARD.search(line)) and hard[1] != 'V':
        return progress, hard[1]
    # 靠近门时两处宽裁区都可能只读到「难度」。窄裁区仅用于拦截，不能授权。
    tight = ''.join(_read(frame, task, 30, 240, 290+dx, 275))
    if (hard := _HARD.fullmatch(tight)) and hard[1] != 'V':
        return progress, hard[1]
    texts = (detail_text, wide, line, tight) if detail_text else (wide, line, tight)
    if (any((m := _HARD.search(t)) and m[1] == 'V' for t in texts[:-1])
            or ((m := _HARD.fullmatch(tight)) and m[1] == 'V')):
        return progress, resolve_hard('V', *texts)
    if any(_IV_NOISE.search(t) for t in texts) and _iv_glyph(frame, dx):
        return progress, 'IV'
    # 720p 时 OCR 经常漏掉孤立的 I。两处完整标题加独立竖线及两侧空白复核。
    easy = name+'层级难度I'
    easy_reads = tuple(easy[:-1]+end for end in ('I', '', '1', '|', '「', '!'))
    if (line in easy_reads and tight in easy_reads
            and wide.endswith(easy_reads) and single_tier_bar(frame, dx)):
        return progress, 'I'
    # I 可能是 III 的残缺读数。只有两处明确为 I 且大块读数无冲突才允许接手。
    if line == easy and (wide.endswith(easy) or (
            wide.endswith((easy[:-3], easy[:-1]))
            and ''.join(_read(frame, task, 50, 238, 370, 276)) == easy)):
        return progress, 'I'
    return progress, None


def read_progress(frame, task):
    return room_evidence(frame, task)[0]


def counter(frame, task):
    """只读左上角的房号，不看难度：走路时要快。斜杠可能被拆开读两遍。"""
    text = ''.join(_read(frame, task, 40,110,162,217))
    match = re.fullmatch(r'进度([1-9]\d?)/{1,2}([1-9]\d?)', text)
    return tuple(map(int, match.groups())) if match else _slash_as_one(frame, task, text)


def _counter_alone(frame, task, words):
    """整块读不出房号时单独读那一小块。整块里写明的分子或分母和它对不上就不算，拆成两截、只剩一半也算写明。"""
    alone = counter(frame, task)
    if not alone or alone[0] > alone[1]:
        return None
    text = ' '.join(whole(w.strip(_SPECKS) for w in words))
    seen = re.findall(r'(\d*)/+(\d*)', text) + [(n, '') for n in re.findall(r'进度 ?([1-9]\d?)(?![\d/])', text)]
    current, total = map(str, alone)
    return alone if all(a in ('', current) and b in ('', total) for a, b in seen) else None


def objective(read, *texts):
    """左上角的目标写的是 texts 里哪一句，都不是就返回空。read(左, 上, 右, 下) 读出一块地方的字。

    「F 钩索」会浮在这一行右边，一起读进来就对不上，再只看字本身那么宽。"""
    line = read(72, 287, 365, 328)
    return next((text for text in texts if line == text
                 or text in line and read(72, 287, 84+21*len(text), 328) == text), '')


def _prompt_text(text):
    """门标的名字会浮在这一行上，盖住一两个字。只允许连着的三个字以内读错，其余须逐字相同。"""
    head = len(commonprefix((text, PROMPT)))
    tail = len(commonprefix((text[head:][::-1], PROMPT[head:][::-1])))
    return head+tail >= len(PROMPT)-3 and abs(len(text)-len(PROMPT)) <= 2


def room_prompt(frame, task, *, progress=None, allow_reward_line=False):
    """Require the current frame's hotel counter and explicit next-room prompt.

    allow_reward_line 仅用于选门寻路和退出补给房的辅助判断，避免战后结算将
    「(可选)消耗精力换取奖励」与 reward_hud_visible 重复计作两份独立证据。
    """
    if frame is None or frame.shape[:2] != (1080, 1920):
        return False
    words = _read(frame, task, 20, 280, 510, 335)
    joined = ''.join(words)
    matched = joined == PROMPT
    if not matched:
        # 门名或浮动的 F 钩索会落进宽裁区。用任务栏本身独立复核，
        # 不把钩索当门标，也不允许单凭钩索开始扫视。
        if PROMPT in joined or any(w in _DOOR_NAMES or _prompt_text(w) for w in words):
            tight = ''.join(_read(frame, task, 65, 284, 340, 332))
            matched = _prompt_text(tight)
            if not matched:
                tight_line = ''.join(_read(frame, task, 65, 284, 340, 322))
                matched = _prompt_text(tight_line)
                if not matched and tight_line.endswith(('F', 'f')):
                    tight_right = ''.join(_read(frame, task, 65, 284, 304, 322))
                    matched = _prompt_text(tight_right)
    if not matched and allow_reward_line:
        second = ''.join(_read(frame, task, 65, 316, 380, 364))
        matched = _REWARD_OPTIONAL_PROMPT in second
    if not matched:
        return False
    progress = progress or read_progress(frame, task)
    return bool(progress and progress[0] < progress[1])
