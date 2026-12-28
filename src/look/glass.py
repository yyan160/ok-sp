"""四套底色和玻璃。纯黑、纯白，加夜里和白天两套渐变；影子、边光只算一次，之后按九宫格贴。"""
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from math import hypot

PLAIN, BLEND = '纯色', '渐变'
SETS = (('纯黑', PLAIN, True), ('纯白', PLAIN, False), ('夜色渐变', BLEND, True), ('晴空渐变', BLEND, False))

# 渐变从上到下的颜色，和四团柔光 (横, 竖, 宽, 高, 颜色, 强度)，按 1200×800 的窗口写
SKY = {
    True: ([(0, '#050916'), (.30, '#0a1731'), (.56, '#12294e'), (.80, '#22436b'), (1, '#3f668f')],
           [(960, 60, 450, 330, '#b9ccf4', .26), (70, 440, 400, 420, '#17809a', .24),
            (1080, 860, 560, 240, '#f3d2ac', .24), (560, 640, 440, 270, '#3f5fb4', .20)]),
    False: ([(0, '#8db8ec'), (.30, '#b0cef3'), (.56, '#d3e2f6'), (.80, '#eef0f1'), (1, '#fbeedd')],
            [(960, 60, 470, 330, '#fffdf4', .90), (70, 440, 440, 430, '#7fb4ee', .45),
             (1000, 840, 620, 330, '#ffd3a0', .55), (520, 620, 430, 280, '#c3d4f8', .40)])}
FLAT = {True: '#000000', False: '#ffffff'}

# body 玻璃本身的颜色，tint 有多浓，lift 把背后提亮多少，lamp/lit 勾上时的亮光，
# rim 边光颜色，edge 左上、右下、顶上、一圈各有多亮，shade 影子的颜色
LOOK = {
    (PLAIN, True): dict(body=(.150, .160, .195), tint=2.2, lift=0, lamp=(1, .965, .91), lit=.17, rim=(1, .985, .955),
                        edge=(.52, .30, .045, .085), shade=(0, 0, 0), dark=1, gold=(.93, .68, .34)),
    (PLAIN, False): dict(body=(.905, .920, .955), tint=2.3, lift=0, lamp=(1, 1, 1), lit=.88, rim=(.74, .785, .885),
                         edge=(.16, .62, .30, .40), shade=(.25, .30, .50), dark=.40, gold=(.36, .42, .86)),
    (BLEND, True): dict(body=(.075, .095, .19), tint=1, lift=.055, lamp=(1, .965, .91), lit=.25, rim=(1, .985, .955),
                        edge=(.80, .56, .105, .080), shade=(.004, .008, .03), dark=1, gold=(.93, .68, .34)),
    (BLEND, False): dict(body=(.985, .99, 1), tint=.62, lift=0, lamp=(1, 1, 1), lit=.38, rim=(1, 1, 1),
                         edge=(1, .95, .26, .30), shade=(.26, .29, .56), dark=.50, gold=(.36, .42, .86))}
# 圆角、边有多厚、多浓、影子多深
KIND = dict(panel=(30, 22, .34, .46), tile=(24, 16, .26, .34), card=(26, 17, .28, .34), pill=(22, 12, .26, .26),
            window=(25, 16, .36, .62))
MARGIN, LIFTED = 52, 98
state = {'set': PLAIN}


def dark():
    from ok.ui.qt.kit import theme
    return theme.is_dark()


def look():
    return LOOK[state['set'], dark()]


def _rgb(color):
    return tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))


def color(rgb, alpha=1.):
    from PySide6.QtGui import QColor
    return QColor.fromRgbF(*(max(0., min(1., c)) for c in rgb), max(0., min(1., alpha)))


def _image(w, h, opaque=False):
    """一张新图和它的像素数组：直接往图里写，不再多抄一遍。"""
    import numpy as np
    from PySide6.QtGui import QImage
    image = QImage(w, h, QImage.Format_RGB32 if opaque else QImage.Format_ARGB32_Premultiplied)
    return image, np.frombuffer(image.bits(), np.uint8).reshape(h, w, 4)


def _pixmap(image, dpr):
    from PySide6.QtGui import QPixmap
    pixmap = QPixmap.fromImage(image)
    pixmap.setDevicePixelRatio(dpr)
    return pixmap


@lru_cache(maxsize=1)
def _noise():
    import numpy as np
    return np.random.default_rng(7).random((1024, 1024), dtype=np.float32)


def _grain(h, w):
    """0～1 的细噪点，取整前加上去，免得大片渐变出现一圈圈的色带。"""
    import numpy as np
    noise = _noise()
    if h > 1024 or w > 1024:
        noise = np.tile(noise, (h // 1024 + 1, w // 1024 + 1))
    return noise[:h, :w]


@lru_cache(maxsize=4)
def sky(w, h, dpr, name, night):
    """整个窗口的底。"""
    from PySide6.QtGui import QColor, QPixmap
    if name == PLAIN:
        flat = QPixmap(8, 8)
        flat.fill(QColor(FLAT[night]))
        return flat
    import cv2
    import numpy as np
    base, glow = SKY[night]
    x, y = np.meshgrid((np.arange(240, dtype=np.float32) + .5) * 5, (np.arange(160, dtype=np.float32) + .5) * 5)
    t = y / 800 * .84 + x / 1200 * .16
    weight = [np.exp(-((t - at) / .15) ** 2) for at, _ in base]
    out = sum(k[..., None] * np.float32(_rgb(c)) for k, (_, c) in zip(weight, base)) / sum(weight)[..., None]
    for gx, gy, rx, ry, c, s in glow:
        k = (s * np.exp(-((x - gx) / rx) ** 2 - ((y - gy) / ry) ** 2))[..., None]
        out += (np.float32(_rgb(c)) - out) * k
    w, h = max(1, round(w * dpr)), max(1, round(h * dpr))
    fine = np.full(out.shape[:2] + (4,), 255 * 128, np.uint16)  # 每级再分 128 份，放大后不断层
    fine[..., :3] = np.clip(out[..., ::-1] * 255 * 128, 0, 255 * 128)
    image, view = _image(w, h, True)
    speck = np.uint16((_grain(128, w) * 1.6 + .2) * 128)[..., None].repeat(4, 2)

    def strip(top):  # 一条一条放大、加噪点，几条一起算
        rows = min(128, h - top)
        turn = np.float64([[240 / w, 0, 120 / w - .5], [0, 160 / h, (top + .5) * 160 / h - .5]])
        part = cv2.warpAffine(fine, turn, (w, rows), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_REPLICATE)
        part += speck[:rows]
        part >>= 7
        view[top:top + rows] = np.minimum(part, 255, out=part)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(strip, range(0, h, 128)))
    return _pixmap(image, dpr)


@lru_cache(maxsize=96)
def _plate(w, h, r, kind, up, dpr, name, night):
    """一块玻璃分两层：影子加身子、边光。中间留给勾选时铺开的亮光。

    影子很软，按粗格子算好再放大；身子中间只有一个颜色；真正逐点算的只有四个角，四条边只沿一个方向变。
    """
    import cv2
    import numpy as np
    n = np.float32
    this = LOOK[name, night]
    _, bezel, tint, shadow = KIND[kind]
    tint, lift = min(1., tint * this['tint']), this['lift']
    m, fw, fh = LIFTED if up else MARGIN, w, h
    if kind in ('panel', 'window'):  # 大块的总是拉伸着用：中间压短了画，省一大半
        w, h = min(w, 2 * r + 48), min(h, 2 * r + 48)
    wide, high = round((w + 2 * m) * dpr), round((h + 2 * m) * dpr)
    grain = _grain(high, wide) if (w, h) == (fw, fh) else np.full((high, wide), n(.5))
    sums = np.empty((high, wide), n)
    body, rim = np.zeros((2, 4, high, wide), np.uint8)

    def line(count, half, step=1.):  # 第几格 → 离正中多远
        return (np.arange(count, dtype=n) + n(.5)) * n(step / dpr) - n(m + half)

    def real(at, now, full):  # 压短以后，这一格原来在哪
        return np.where(np.abs(at) < now / 2 - r, at * n((full / 2 - r) / max(now / 2 - r, .001)),
                        at + np.sign(at) * n((full - now) / 2))

    def put(planes, at, colors, alpha):
        """把一块颜色写进四层：加噪点、取整，颜色不超过透明度。"""
        speck, top = grain[at], planes[3][at]
        some = sums[:speck.shape[0], :speck.shape[1]]
        top[...] = np.asarray(alpha * 255 + n(.5), n).astype(np.uint8)
        for plane, c in zip(planes[2::-1], colors):
            np.add(speck, c * 255, out=some)
            np.copyto(plane[at], some, casting='unsafe')
            np.minimum(plane[at], top, out=plane[at])

    def done(planes):
        image, view = _image(wide, high)
        cv2.merge(list(planes), view)
        return _pixmap(image, dpr)

    # 影子
    cols, rows = max(4, round(wide / dpr / 2)), max(4, round(high / dpr / 2))
    sx = np.maximum(np.abs(real(line(cols, w / 2, wide / cols), w, fw)) - n(fw / 2 - r), 0)
    sy = np.maximum(np.abs(real(line(rows, h / 2, high / rows), h, fh) - n(11 + 13 * up)) - n(fh / 2 - r), 0)[:, None]
    away = np.maximum(np.sqrt(sx * sx + sy * sy) - n(r - 9), 0) / n(24 + 20 * up)
    drop = np.exp(-away * away) * n(shadow * this['dark'] * (1 + .35 * up))
    drop = cv2.resize(drop, (wide, high), interpolation=cv2.INTER_CUBIC)
    cv2.convertScaleAbs(drop, dst=body[3], alpha=255)
    for plane, c in zip(body[2::-1], this['shade']):
        if c:
            cv2.addWeighted(drop, c * 255, grain, 1, -.5, dst=plane, dtype=cv2.CV_8U)
            cv2.min(plane, body[3], dst=plane)

    # 横竖各切三段：四角、四边、中间
    px, py, reach = line(wide, w / 2), line(high, h / 2)[:, None], max(r, bezel, 24) + 1

    def cuts(at, half):
        inner = min(reach, half)
        return [int(np.searchsorted(at, edge)) for edge in (-half - 1, inner - half, half - inner, half + 1)]

    across, down = cuts(px, w / 2), cuts(py[:, 0], h / 2)
    bright, low, sheen, ring = this['edge']
    vx, vy = real(px, w, fw), real(py, h, fh)
    y = np.clip((vy + n(fh / 2)) / n(fh * .62), 0, 1)
    sheen = n(sheen) * (1 - y * y * (3 - 2 * y))  # 上半截的微亮，只跟高低有关
    for i in range(3):
        for j in range(3):
            at = slice(down[i], down[i + 1]), slice(across[j], across[j + 1])
            if at[0].start >= at[0].stop or at[1].start >= at[1].stop:
                continue
            x, y, glow = px[at[1]], py[at[0]], sheen[at[0]]
            if i == j == 1:
                put(body, at, [lift * (1 - tint) + c * tint for c in this['body']], lift * (1 - tint) + tint)
                at = slice(at[0].start, at[0].start + np.count_nonzero(glow)), at[1]
                put(rim, at, [sheen[at[0]] * n(c) for c in this['lamp']], sheen[at[0]])
                continue
            gx, gy = x if j != 1 else px[:1] * 0, y if i != 1 else py[:1] * 0  # 直边只看离边多远
            kx, ky = np.abs(gx) - n(w / 2 - r), np.abs(gy) - n(h / 2 - r)
            nx, ny = np.maximum(kx, 0), np.maximum(ky, 0)
            long = np.sqrt(nx * nx + ny * ny)
            s = long + np.minimum(np.maximum(kx, ky), 0) - n(r)  # 离边多远，里面为负
            inside = np.clip(n(.5) - s * n(dpr), 0, 1)
            t = n(tint) * (1 - n(.45) * (1 - np.clip(-s / n(bezel), 0, 1)) ** n(2.2))
            under = (drop[at] if j != 1 else drop[at][:, :1]) * (1 - inside)
            base, t = lift * (1 - t) * inside, t * inside
            put(body, at, [base + t * n(c) + under * n(shade) for c, shade in zip(this['body'], this['shade'])],
                base + t + under)
            # 边光：左上最亮，右下次之，往右下渐渐淡
            flat, unit = long == 0, np.maximum(long, n(1e-6))  # flat：比圆角还靠里，朝着近的那条边
            nx, ny = np.where(flat, kx > ky, nx / unit), np.where(flat, kx <= ky, ny / unit)
            f = np.copysign(nx, gx) * n(-.56) + np.copysign(ny, gy) * n(-.83)
            face = np.maximum(f, 0) ** n(1.5) * n(bright) + np.maximum(-f, 0) ** 2 * n(low) + n(ring)
            x, y = vx[at[1]], vy[at[0]]
            x, y = x if i != 1 else x[[j // 2 * -1]], y if j != 1 else y[[i // 2 * -1]]
            z = np.clip((x * n(.78 / (fw / 2)) + y * n(.22 / (fh / 2)) + n(.9)) / n(1.45), 0, 1)
            face = face * np.where(f >= 0, n(1.15) - n(.73) * z * z * (3 - 2 * z), n(1.15))
            thin = np.clip((n(1.05) - np.abs(s + n(.6))) / n(.9), 0, 1)
            clear = ((1 - np.minimum(face * (thin * thin * (3 - 2 * thin)), 1))
                     * (1 - face * (np.exp(np.minimum(s, 0) / n(4.2)) * n(.18)))) * inside
            glow, edge = glow * clear, inside - clear
            put(rim, at, [glow * n(lamp) + edge * n(c) for lamp, c in zip(this['lamp'], this['rim'])], glow + edge)
    return done(body), done(rim), m


@lru_cache(maxsize=48)
def _whole(w, h, r, kind, dpr, name, night, lit):
    """停着不动的玻璃：几层合成一张，每帧只贴一次。"""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QPainter, QPixmap
    body, rim, m = _plate(w, h, r, kind, 0, dpr, name, night)
    this, whole = LOOK[name, night], QPixmap(body)
    with QPainter(whole) as p:
        if lit:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(Qt.NoPen)
            p.setBrush(color(this['lamp'], this['lit']))
            size = whole.deviceIndependentSize()
            p.drawPath(shape(QRectF(m, m, size.width() - 2 * m, size.height() - 2 * m), r))
        p.drawPixmap(QPointF(0, 0), rim)
    return whole, m


@lru_cache(maxsize=12)
def _band(pixmap, side, high):
    """中间那格左右都一样：竖着拉到 high 个像素存下来，用时横着铺过去，不用每次整块拉伸。"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QPainter, QPixmap
    wide = pixmap.width() - 2 * side
    band = QPixmap(wide, high)
    band.fill(Qt.transparent)
    with QPainter(band) as p:
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(QRectF(0, 0, wide, high), pixmap, QRectF(side, side, wide, pixmap.height() - 2 * side))
    return band


def _nine(p, pixmap, rect, side, skip=0):
    """四角原样，边和中间拉伸。side 是角连影子一共多宽，skip 外圈有多宽是空的。"""
    from PySide6.QtCore import QPointF, QRectF
    x, y, rw, rh = rect.getRect()
    d = pixmap.devicePixelRatio()
    w, h = pixmap.width() / d, pixmap.height() / d
    if abs(rw - w) < .5 and abs(rh - h) < .5:
        p.drawPixmap(QPointF(x + skip, y + skip), pixmap,
                     QRectF(skip * d, skip * d, pixmap.width() - 2 * skip * d, pixmap.height() - 2 * skip * d))
        return
    p.save()
    real = p.deviceTransform()
    exact = abs(real.m11() - d) + abs(real.m22() - d) + abs(real.m12()) + abs(real.m21()) < 1e-6
    if exact:  # 按屏幕的像素对齐：接缝不会两边各盖半个像素留下一条线，没拉伸的几格也不用插值
        p.setWorldTransform(real.inverted()[0] * p.worldTransform())
        x, y, right, bottom = (round(v) for v in real.mapRect(rect).getCoords())
        rw, rh, side, w, h, d = right - x, bottom - y, round(side * d), pixmap.width(), pixmap.height(), 1
    cx, cy = (min(side, long // 2 if exact else long / 2) for long in (rw, rh))
    sx, sy = (0, side, w - side, w), (0, side, h - side, h)
    tx, ty = (x, x + cx, x + rw - cx, x + rw), (y, y + cy, y + rh - cy, y + rh)
    for i in range(3):
        for j in range(3):
            a, b = tx[i + 1] - tx[i], ty[j + 1] - ty[j]
            if exact and i == j == 1 and a * b > 60000:
                p.drawTiledPixmap(QRectF(tx[1], ty[1], a, b), _band(pixmap, side, b))
            elif a > .01 and b > .01:
                fx = cx if i != 1 else sx[2] - sx[1]
                fy = cy if j != 1 else sy[2] - sy[1]
                ox = sx[i] if i != 2 else w - fx
                oy = sy[j] if j != 2 else h - fy
                p.drawPixmap(QRectF(tx[i], ty[j], a, b), pixmap, QRectF(ox * d, oy * d, fx * d, fy * d))
    p.restore()


SIZE = dict(panel=(270, 300), tile=(242, 64), card=(300, 76), pill=(120, 44), window=(316, 240))


def shape(rect, r):
    from PySide6.QtGui import QPainterPath
    path = QPainterPath()
    path.addRoundedRect(rect, r, r)
    return path


def plate(p, rect, kind, dpr, *, lit=0., at=None, spread=1., up=0., go=None, near=None, middle=None, radius=None):
    """画一块玻璃。lit 勾选亮光，at/spread 从哪一点铺开、铺了多少，up 拿起来多少，go 运行进度 (到哪, 多浓)，
    near 鼠标附近的微光，middle 在身子和边光之间再画点什么。"""
    from PySide6.QtCore import QPointF, QRectF, Qt
    from PySide6.QtGui import QLinearGradient, QRadialGradient
    this, name, night = look(), state['set'], dark()
    w, h = SIZE[kind]
    r = radius or KIND[kind][0]
    if rect.height() < 2 * r:
        r = max(1, int(rect.height() / 2))
    if abs(rect.width() - w) > .01 or abs(rect.height() - h) > .01:
        w, h = max(w, 2 * r + 60), max(h if rect.height() > h else round(rect.height()), 2 * r)
        if kind == 'pill':
            h = round(rect.height())
    go, near = go if go and go[1] > .002 else None, near if near and near[2] > .002 else None
    full = lit >= .999 and spread >= 1
    if up <= .01 and not (go or near or middle) and (full or lit <= .002 or spread <= 0):
        whole, m = _whole(w, h, r, kind, dpr, name, night, full)
        _nine(p, whole, rect.adjusted(-m, -m, m, m), m + r)
        return
    parts = [(0, 1.)] if up <= .01 else [(0, 1 - min(up, 1)), (1, min(up, 1))]
    before = p.opacity()
    for which in (0, 1):
        for step, strength in parts:
            if strength <= .003:
                continue
            made = _plate(w, h, r, kind, step, dpr, name, night)
            m = made[2]
            p.setOpacity(before * strength)
            _nine(p, made[which], rect.adjusted(-m, -m, m, m), m + r,
                  (m - 1) // 4 * 4 if which else 0)
        p.setOpacity(before)
        if which:
            break
        path = None
        if lit > .002 and spread > 0:
            path = shape(rect, r)
            cx, cy = at or (0., 0.)
            center = rect.center() + QPointF(cx, cy)
            reach = hypot(rect.width() / 2 + abs(cx), rect.height() / 2 + abs(cy)) + 2
            p.setPen(Qt.NoPen)
            if spread >= 1:
                p.setBrush(color(this['lamp'], this['lit'] * lit))
            else:
                edge = (reach + 54) * spread
                glow = QRadialGradient(center, max(edge, .1))
                glow.setColorAt(max(0., (edge - 54) / max(edge, .1)), color(this['lamp'], this['lit'] * lit))
                glow.setColorAt(1, color(this['lamp'], 0))
                p.setBrush(glow)
            p.drawPath(path)
        if go:
            path = path or shape(rect, r)
            end = max(.02, min(1., go[0]))
            flow = QLinearGradient(rect.left(), 0, rect.right(), 0)
            flow.setColorAt(0, color(this['gold'], go[1] * .55))
            flow.setColorAt(max(0., end - .45), color(this['gold'], go[1] * .55))
            flow.setColorAt(max(0., end - .015), color(this['gold'], go[1]))
            if end < 1:
                flow.setColorAt(min(1., end + .015), color(this['gold'], 0))
            p.setPen(Qt.NoPen)
            p.setBrush(flow)
            p.drawPath(path)
        if near:
            glow = QRadialGradient(QPointF(near[0], near[1]), 210)
            glow.setColorAt(0, color(this['lamp'] if night else this['rim'], .10 * near[2]))
            glow.setColorAt(.5, color(this['lamp'] if night else this['rim'], .035 * near[2]))
            glow.setColorAt(1, color(this['lamp'], 0))
            p.setPen(Qt.NoPen)
            p.setBrush(glow)
            p.drawPath(path or shape(rect, r))
        if middle:
            middle(path or shape(rect, r))


def moving(p, rect, kind, dpr, radius):
    """动着的一块玻璃：大小每帧都在变，拿标准大小的那张拉伸，不逐个重算。"""
    from PySide6.QtGui import QPainter
    whole, m = _whole(*SIZE[kind], radius, kind, dpr, state['set'], dark(), False)
    smooth = bool(p.renderHints() & QPainter.SmoothPixmapTransform)
    p.setRenderHint(QPainter.SmoothPixmapTransform, False)  # 拉伸的都是纯色和直边，不用抹匀
    _nine(p, whole, rect.adjusted(-m, -m, m, m), m + radius)
    p.setRenderHint(QPainter.SmoothPixmapTransform, smooth)


def frost(paint, rect, dpr, radius=13):
    """把底下的东西画得很小、抹匀，再放大，就是毛玻璃透出来的样子。paint(p) 在同一坐标系里画底下的东西。"""
    import cv2
    import numpy as np
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    small = .25
    pad = radius * 2
    area = rect.adjusted(-pad, -pad, pad, pad)
    w, h = max(1, round(area.width() * small)), max(1, round(area.height() * small))
    image = QImage(w, h, QImage.Format_RGB32)
    with QPainter(image) as p:
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.scale(w / area.width(), h / area.height())
        p.translate(-area.x(), -area.y())
        paint(p)
    view = np.frombuffer(image.bits(), np.uint8).reshape(h, image.bytesPerLine() // 4, 4)
    view[:] = cv2.GaussianBlur(view, (0, 0), radius * small)
    source = QRectF(pad * small, pad * small, rect.width() * small, rect.height() * small)
    return image, source


def forget():
    _band.cache_clear()
    _whole.cache_clear()
    _plate.cache_clear()
    sky.cache_clear()
