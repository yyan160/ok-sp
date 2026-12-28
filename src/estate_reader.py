"""公测简中 16:9 客户区。仅处理地产相关区域，模板使用 OK FeatureSet。"""
import re
from unicodedata import normalize

import cv2
from ok import Box
from ok.feature.FeatureSet import TemplateFormatError

from src.estate import View, CITY, ESTATE, HOME, MENU, EMPTY, UNKNOWN
from src.estate_run import REJECT, TITLE_MISSING, ENTRY_MISSING, MARKER, DIM, INCOME_STATE, CONFLICT, MILESTONE, PLAN, RATE, FRAME

# 名称、参考像素搜索区。模板可选，使用者本机保存。
CROPS = {
    'estate_hud': ('地产导航 · 主界面 H 图标', (243, 10, 370, 110)),
    'estate_menu': ('地产导航 · 主菜单城中动向', (260, 485, 545, 663)),
    'estate_city': ('地产导航 · 动向页地产入口', (353, 510, 701, 666)),
    'sp_estate': ('城市地产', (10, 15, 280, 110)),
    'sp_income_ready': ('地产 · 当前可领取', (239, 84, 470, 150)),
    'estate_milestone': ('地产 · 里程碑标题', (22, 235, 220, 311)),
    'estate_plan': ('地产 · 计划阶段标题', (870, 118, 1050, 195)),
}


def client(frame):
    # 录屏含 52 像素窗头及 2 像素外框。WGC 客户区无需此裁切。
    if frame.shape[:2] == (1134, 1924):
        frame = frame[52:1132, 2:1922]
    h, w = frame.shape[:2]
    if abs(w / h - 16/9) > .015:
        return None
    return cv2.resize(frame[:, :, :3], (1920, 1080), interpolation=cv2.INTER_CUBIC)


def unique(items):
    return items[0] if len(items) == 1 else None


def _income_flying(image, ready_label):
    if (image[165:187, 48:210].min(axis=2) > 214).sum() > 340:
        return True
    right = image[165:190, 267:424].min(axis=2) > 214
    count = int(right.sum())
    if count <= 210:
        return False
    # 普通可领页的滚动箭头只占进度条内部九行。下沿溢光或冷却时仍按原门槛拦截。
    if not ready_label or right[16:].any():
        return True
    bar = right[7:16]
    # 只扣除沿“>”轮廓逐行确认的五个亮点，箭尾中心必须是暗色，不能把实心光斑当作箭头。
    strokes = (bar[0, :-5] & bar[2, 3:-2] & bar[4, 5:] & bar[6, 3:-2] & bar[8, :-5]
               & ~bar[4, :-5])
    matched = int(strokes.sum())
    return matched < 6 or count - 5*matched > 210


def numbers(words, left, top, right, bottom):
    return unique([int(b.name.replace(',', '')) for b in words
                   if left < b.x+b.width/2 < right and top < b.y+b.height/2 < bottom
                   and re.fullmatch(r'\d{1,3}(?:,\d{3})+|\d{1,9}', b.name)])


def read_estate(task, frame, threshold):
    """用调用方的 OK 模板和 OCR 读取一帧，不加载任务类或发出输入。"""
    return inspect(frame, task.executor.feature_set,
                   lambda img: task.ocr(frame=img, threshold=threshold),
                   lambda line: task.executor.ocr_lib('default').ocr(line, det=False)[0])


def inspect(frame, features, read, recognize=None, *, hud_only=False):
    image = client(frame)
    boxes, logs, hits = [], [], set()
    if image is None:
        return View(), boxes, ['请使用完整的 16:9 客户区。', REJECT + FRAME]
    try:
        if features and features.check_size(image):
            for key, (label, (x, y, r, b)) in CROPS.items():
                if hud_only and key != 'estate_hud':
                    continue
                if not features.feature_exists(key):
                    continue
                if features.find_feature(image, key, threshold=.92, x=x/1920, y=y/1080,
                                         to_x=r/1920, to_y=b/1080, limit=1):
                    hits.add(key)
                    logs.append('模板命中 · ' + label)
    except (TemplateFormatError, OSError, ValueError, cv2.error):
        hits.clear()
        logs = ['模板无效，使用 OCR。']

    def scan(x, y, r, b, zoom=2, pad=False):
        part = image[y:b, x:r]
        dx, dy = (10, 5) if pad else (0, 0)
        if pad:
            part = cv2.copyMakeBorder(part, dy, dy, dx, dx, cv2.BORDER_REPLICATE)
        part = cv2.resize(part, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_CUBIC)
        found = []
        for a in read(part) or ():
            text = ''.join(normalize('NFKC', a.name).split())
            found.append(Box(x-dx+a.x/zoom, y-dy+a.y/zoom, a.width/zoom, a.height/zoom, a.confidence, text))
        boxes.extend(found)
        return found

    def names(words):
        return {v.name for v in words}

    def home():
        # 日常模块的回退识别只看两侧按键，避免在未知画面上扫描列表或正文。
        left = (243, 10, 370, 100) if hud_only else (20, 10, 380, 230)
        right = (1780, 77, 1895, 135) if hud_only else (1700, 0, 1915, 150)
        if ('H' in names(scan(*left)) or 'estate_hud' in hits) and names(scan(*right)) & {'Esc', 'Alt'}:
            return View(HOME)
        return View()

    def reject(reason):
        logs.append(REJECT + reason)
        return View()

    def result():
        if hud_only:
            return home()
        panel = scan(16, 32, 490, 251)
        title = names([a for a in panel if a.y < 86])
        if ESTATE not in title and 'sp_estate' not in hits:
            buttons = names(scan(238, 385, 811, 660, 1.4))
            if CITY in title:
                if 'estate_menu' in hits:
                    return reject(MARKER)
                if '地产' in buttons or 'estate_city' in hits:
                    return View(CITY)
                return reject(ENTRY_MISSING)
            if ((CITY in buttons or 'estate_menu' in hits) and '背包' in buttons
                    and buttons & {'待办事项', '城中大事'}):
                return View(MENU)
            found = home()
            return found if found.page != UNKNOWN else reject(TITLE_MISSING)
        if CITY in title or hits & {'estate_hud', 'estate_menu', 'estate_city'}:
            return reject(MARKER)

        def bright(x, y, r, b):
            return int((image[y:b, x:r].min(axis=2) > 214).sum())

        # 暗场时 OCR 仍能读出底层。收益飞行动画会覆盖原本暗色的进度条。
        if bright(107, 42, 227, 88) < 60 or bright(145, 139, 221, 167) < 20:
            return reject(DIM)
        labels = [a.name for a in panel if 94 < a.y+a.height/2 < 131]
        if _income_flying(image, '当前可领取' in labels):
            return reject(DIM)
        timers = [m.groups() for t in labels if (m := re.fullmatch(r'(\d{1,2}):([0-5]\d)后可领取收益', t))]
        ready = '当前可领取' in labels or 'sp_income_ready' in hits
        if len(timers) > 1 or (ready and any('后可' in s or ':' in s for s in labels)):
            return reject(CONFLICT)
        cd = int(timers[0][0])*60 + int(timers[0][1]) if timers else None
        if not ready and cd is None:
            return reject(INCOME_STATE)
        side = scan(22, 246, 482, 512, 1.65)
        plan = scan(810, 10, 1120, 215)
        if '里程碑' not in names(side) and 'estate_milestone' not in hits:
            return reject(MILESTONE)
        if '计划阶段' not in names(plan) and 'estate_plan' not in hits:
            return reject(PLAN)

        def recognize_line(x, y, r, b):
            line = cv2.copyMakeBorder(image[y:b, x:r], 5, 5, 10, 10, cv2.BORDER_REPLICATE)
            line = cv2.resize(line, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            return recognize(line)
        wallet = scan(1420, 25, 1740, 110, 2.5)
        balance = []
        for (x, r), (ix, ir) in [((1460, 1587), (1485, 1580)), ((1612, 1735), (1612, 1735))]:
            value = numbers(wallet, x, 39, r, 82)
            if value is None:
                value = numbers(scan(ix, 39, ir, 82, 3, True), ix, 39, ir, 82)
            if value is None and recognize and bright(ix, 42, ir, 80) > 20:
                rows = recognize_line(ix, 39, ir, 82)
                if len(rows) == 1 and rows[0][1] >= .93:
                    text = ''.join(normalize('NFKC', rows[0][0]).split())
                    if re.fullmatch(r'\d{1,3}(?:,\d{3})+|\d{1,9}', text):
                        boxes.append(Box(ix, 39, ir-ix, 43, rows[0][1], text))
                        value = int(text.replace(',', ''))
            balance.append(value)
        balance = tuple(balance)
        amounts, rates = [], []
        for x, r in [(78, 230), (300, 437)]:
            value = numbers(panel, x, 135, r, 171)
            if value is None:
                value = numbers(scan(x, 133, r, 170, 3, True), x, 135, r, 171)
            # NPU 文本检测偶尔漏掉单个 0。将整栏数字交给同一引擎的单行识别，
            # 保留前导位，绝不按冷却状态或空白区域补零。
            if (value is None and recognize and bright(x, 138, r, 168) > 20
                    and bright(x, 138, r-35, 168) < 12):
                rows = recognize_line(x, 133, r, 170)
                if len(rows) == 1 and rows[0][0] == '0' and rows[0][1] >= .93:
                    boxes.append(Box(x, 133, r-x, 37, rows[0][1], '0'))
                    value = 0
            amounts.append(value)
            rates.append(unique([int(m[1]) for a in panel if x < a.x+a.width/2 < r and a.y > 171
                                 and (m := re.fullmatch(r'\+?(\d{1,6})/分钟', a.name))]))
        rewards = EMPTY
        claim = None
        preview = unique([a for a in side if a.name == '可获得奖励'])
        if not preview and not any(a.y > 286 for a in side):
            return reject(MILESTONE)  # 里程碑面板正在重排
        if preview:
            x, y = preview.center()
            rewards = tuple(numbers(side, x, y+26, r, y+66) for x, r in [(183, 296), (319, 453)])
            # 只检查里程碑预览旁的红点和本行金色高亮。顶部计划阶段有自己的红点。
            if 350 < y < 460 and 90 < x < 155:
                patch = image[y-15:y+15, 177:221]
                dots = cv2.countNonZero(cv2.inRange(patch, (0, 0, 175), (100, 110, 255)))
                band = image[y+14:y+31, 78:335].astype('int16')
                gold = ((band[:, :, 2] > 130) & (band[:, :, 2] - band[:, :, 0] > 23)).mean()
                if dots > 60 and gold > .06 and None not in rewards and any(rewards):
                    claim = True
                elif dots < 6 and gold < .03:
                    claim = False
        dot = image[51:89, 964:1008]
        red = int(((dot[:, :, 2] > 190) & (dot[:, :, 1] < 90) & (dot[:, :, 0] < 95)).sum()) > 40
        if cd is not None and None in rates:
            return reject(RATE)  # 飞行图标仍可能遮挡速率
        stage = numbers(plan, 918, 40, 1000, 120)
        if stage is None:
            stage = numbers(scan(918, 40, 1000, 120, 3, True), 918, 40, 1000, 120)
        if stage is None and recognize and bright(930, 45, 990, 115) > 20:
            rows = recognize_line(930, 45, 990, 115)
            if len(rows) == 1 and rows[0][1] >= .93:
                text = ''.join(normalize('NFKC', rows[0][0]).split())
                if re.fullmatch(r'\d{1,2}', text):
                    boxes.append(Box(930, 45, 60, 70, rows[0][1], text))
                    stage = int(text)
        return View(ESTATE, tuple(amounts), tuple(rates), balance, ready, cd, rewards,
                    stage, red, claim)

    return result(), boxes, logs
